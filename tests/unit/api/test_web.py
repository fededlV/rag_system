"""The static files of the web interface, and the headers of every answer (S2 of 08-web-ui-chat)."""

import asyncio
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from rag_system.api.app import create_app
from rag_system.api.middleware import SECURITY_HEADERS
from rag_system.config import load_settings
from tests.unit.api import call, captured_logs, events
from tests.unit.test_query_pipeline import ROOT, System

PAGE = "<!doctype html><title>página</title>"
MARKER = "marker-7c1e"
FILES = {
    "app.js": "text/javascript; charset=utf-8",
    "app.css": "text/css; charset=utf-8",
    "icon.svg": "image/svg+xml",
    "font.woff2": "font/woff2",
}


@pytest.fixture
def site(workdir: Path) -> Path:
    """A build in the default directory."""
    shutil.copy(ROOT / "configs/pricing.yaml", workdir / "configs/pricing.yaml")
    directory = workdir / "web/dist"
    (directory / "assets").mkdir(parents=True)
    (directory / "index.html").write_text(PAGE, encoding="utf-8")
    for name in FILES:
        (directory / "assets" / name).write_bytes(name.encode())
    return directory


def build() -> FastAPI:
    return create_app(load_settings(), System().pipeline())


def warnings(build_app: Callable[[], FastAPI]) -> tuple[FastAPI, list[object]]:
    with captured_logs() as stream:
        app = build_app()
        found = events(stream, "api.web_missing")
    return app, [(line["level"], line.get("fields")) for line in found]


def test_the_page_and_its_files_need_no_key(site: Path) -> None:
    app, found = warnings(build)
    client = TestClient(app)

    page = client.get("/")
    files = {name: client.get(f"/assets/{name}") for name in FILES}

    assert found == []
    assert (page.status_code, page.content.decode("utf-8")) == (200, PAGE)
    assert page.headers["content-type"] == "text/html; charset=utf-8"
    assert {name: answer.headers["content-type"] for name, answer in files.items()} == FILES
    assert all(answer.content == name.encode() for name, answer in files.items())


def test_only_the_files_of_the_start_are_served(site: Path) -> None:
    (site / "secret.js").write_text("x")
    (site / "assets/app.js.map").write_text("x")
    (site / "assets/noextension").write_text("x")
    (site / "assets/folder.js").mkdir()
    (site / "assets/link.js").symlink_to(site / "secret.js")
    client = TestClient(build())
    (site / "assets/late.js").write_text("x")
    (site / "index.html").write_text("changed")

    names = [
        "app.js.map",
        "noextension",
        "folder.js",
        "link.js",
        "late.js",
        "APP.JS",
        "",
        "%2e%2e/secret.js",
        "..%2fsecret.js",
        "..%2findex.html",
        "app.js/",
    ]
    answers = [client.get(f"/assets/{name}") for name in names]

    assert {(answer.status_code, answer.json()["code"]) for answer in answers} == {
        (404, "not_found")
    }
    assert client.get("/").text == PAGE


def test_a_decoded_parent_path_is_not_found(site: Path) -> None:
    (site / "secret.js").write_text("x")

    status, _, _, _ = asyncio.run(call(build(), "/assets/../secret.js", method="GET"))

    assert status == 404


def no_directory(site: Path) -> None:
    shutil.rmtree(site)


def no_index(site: Path) -> None:
    (site / "index.html").unlink()


def linked_index(site: Path) -> None:
    (site / "index.html").rename(site / "other.html")
    (site / "index.html").symlink_to(site / "other.html")


def unreadable_index(site: Path) -> None:
    (site / "index.html").chmod(0)


@pytest.mark.parametrize("damage", [no_directory, no_index, linked_index, unreadable_index])
def test_without_a_page_the_rest_of_the_service_works(
    site: Path, damage: Callable[[Path], None]
) -> None:
    damage(site)

    app, found = warnings(build)
    client = TestClient(app)

    # The warning has no field, so no path either.
    assert found == [("WARNING", None)] or found == [("WARNING", {})]
    assert [client.get(path).status_code for path in ("/", "/assets/app.js")] == [404, 404]
    assert client.get("/health").status_code == 200


def no_assets(site: Path) -> None:
    shutil.rmtree(site / "assets")


def linked_assets(site: Path) -> None:
    (site / "assets").rename(site / "other")
    (site / "assets").symlink_to(site / "other")


def closed_assets(site: Path) -> None:
    (site / "assets").chmod(0)


def unreadable_asset(site: Path) -> None:
    (site / "assets/app.js").chmod(0)


@pytest.mark.parametrize("damage", [no_assets, linked_assets, closed_assets, unreadable_asset])
def test_an_unusable_asset_does_not_prevent_the_start(
    site: Path, damage: Callable[[Path], None]
) -> None:
    damage(site)
    try:
        client = TestClient(build())
    finally:
        if damage is closed_assets:
            (site / "assets").chmod(0o700)

    assert client.get("/").status_code == 200
    assert client.get("/assets/app.js").status_code == 404


def test_every_answer_has_the_security_headers(site: Path) -> None:
    client = TestClient(build())

    answers = [
        client.get("/"),
        client.get("/assets/app.js"),
        client.get("/assets/none.js"),
        client.get("/health"),
        client.get("/none"),
        client.post("/"),
        client.get("/v1/me", headers={"Origin": "http://other.example"}),
    ]

    assert [answer.status_code for answer in answers] == [200, 200, 404, 200, 404, 405, 401]
    expected = {
        "x-content-type-options": "nosniff",
        "referrer-policy": "no-referrer",
        "cross-origin-opener-policy": "same-origin",
        "content-security-policy": (
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
            "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'none'"
        ),
        "cache-control": "no-store",
    }
    for answer in answers:
        assert {name: answer.headers[name] for name in expected} == expected
        assert not [name for name in answer.headers if name.startswith("access-control-")]
    assert len(SECURITY_HEADERS) == len(expected) - 1


def test_the_log_has_the_route_and_not_the_requested_name(site: Path) -> None:
    client = TestClient(build())

    with captured_logs() as stream:
        for path in ("/", "/assets/app.js", f"/assets/{MARKER}.js"):
            client.get(path)

    routes = [line["fields"]["route"] for line in events(stream, "api.request")]
    assert routes == ["/", "/assets/{name}", "/assets/{name}"]
    assert MARKER not in stream.getvalue()


def test_the_routes_are_not_part_of_the_contract(site: Path) -> None:
    assert not {"/", "/assets/{name}"} & set(build().openapi()["paths"])


def test_the_directory_is_a_setting(
    site: Path, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.rename(workdir / "other")
    monkeypatch.setenv("RAG_API__WEB_DIR", str(workdir / "other"))

    assert TestClient(build()).get("/").text == PAGE
