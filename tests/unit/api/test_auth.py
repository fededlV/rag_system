"""Authentication, route matrix, and the role of each request (S2.3, S2.4, S3.1, S3.2)."""

import asyncio
import json
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

import pytest
from fastapi import APIRouter, FastAPI, Query
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from pydantic import BaseModel

from rag_system.api.app import create_app
from rag_system.api.middleware import ServiceRoute
from rag_system.config import load_settings
from rag_system.domain.models import Role
from rag_system.security.api_keys import ApiKeyStore
from tests.unit.api import JSON, call, captured_logs, events
from tests.unit.test_query_pipeline import ROOT, System

type Access = Literal["public", "any_role", "admin"]
type Endpoint = tuple[str, str]

# The table of S3.1. Each task that registers a route adds its entry here.
MATRIX: dict[Endpoint, Access] = {
    ("GET", "/health"): "public",
    ("GET", "/ready"): "public",
    ("GET", "/openapi.json"): "public",
    ("GET", "/"): "public",
    ("GET", "/assets/{name}"): "public",
    ("POST", "/v1/query"): "any_role",
    ("GET", "/v1/me"): "any_role",
    ("POST", "/v1/ingest"): "admin",
    ("GET", "/v1/ingest"): "admin",
    ("GET", "/v1/metrics"): "admin",
    ("GET", "/v1/evals"): "admin",
    ("GET", "/v1/evals/{run_id}"): "admin",
    ("GET", "/v1/traces"): "admin",
}
# Stand-ins for the rules that no registered route uses yet.
TEST_MATRIX: dict[Endpoint, Access] = {
    ("GET", "/v1/test/{item}"): "admin",
}
ROLES: dict[Access, set[Role | None]] = {
    "public": {None, *Role},
    "any_role": set(Role),
    "admin": {Role.ADMIN},
}


class Parameters(BaseModel):
    limit: int = 50


@pytest.fixture
def keys(workdir: Path) -> ApiKeyStore:
    return ApiKeyStore(load_settings().api.keys_path)


@pytest.fixture
def service(workdir: Path) -> FastAPI:
    """The service with every route, over fakes."""
    shutil.copy(ROOT / "configs/pricing.yaml", workdir / "configs/pricing.yaml")
    return create_app(load_settings(), System().pipeline())


@pytest.fixture
def app(service: FastAPI) -> FastAPI:
    """The service with one route for each rule of the matrix."""
    router = APIRouter(prefix="/v1", route_class=ServiceRoute)

    @router.get("/test/{item}")
    def admin(item: str, parameters: Annotated[Parameters, Query()]) -> dict[str, int]:
        return {"limit": parameters.limit}

    service.include_router(router)
    return service


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def ask(app: FastAPI, key: str) -> int:
    response = TestClient(app).post("/v1/query", json={"question": "a"}, headers=bearer(key))
    return response.status_code


def registered(app: FastAPI) -> set[Endpoint]:
    endpoints: set[Endpoint] = set()
    for route in iter_route_contexts(app.routes):
        assert route.path is not None
        # A route without methods, such as a mount, never has an entry.
        endpoints |= {(method, route.path) for method in route.methods or {"*"}}
    return endpoints


# Authentication


def altered(key: str) -> str:
    return key[:-1] + ("A" if key[-1] != "A" else "B")


@pytest.mark.parametrize(
    "values",
    [
        lambda key: [],
        lambda key: [f"Bearer {key}", f"Bearer {key}"],
        lambda key: [f"Basic {key}"],
        lambda key: [key],
        lambda key: ["Bearer"],
        lambda key: ["Bearer "],
        lambda key: [""],
        lambda key: [f"Bearer {key} {key}"],
        lambda key: [f"Bearer {key}\xff"],
        lambda key: [f"Bearer{' ' * 256}{key}"],
        lambda key: [f"Bearer {'a' * 300}"],
        lambda key: [f"Bearer rag_00000000_{'a' * 43}"],
        lambda key: [f"Bearer {altered(key)}"],
        lambda key: [f"Bearer {key.upper()}"],
    ],
    ids=[
        "absent",
        "repeated",
        "basic",
        "no-scheme",
        "no-key",
        "blank-key",
        "empty",
        "two-keys",
        "not-ascii",
        "valid-key-over-256-bytes",
        "too-long",
        "unknown",
        "altered",
        "upper-case",
    ],
)
def test_an_invalid_credential_gets_the_same_401(
    app: FastAPI, keys: ApiKeyStore, values: Callable[[str], list[str]]
) -> None:
    key = keys.create("web", Role.ADMIN)
    headers = [(b"authorization", value.encode("latin-1")) for value in values(key)]

    # The body is invalid and has no content type: the key is checked first.
    status, answer, body, read = asyncio.run(
        call(app, "/v1/query", headers=headers, chunks=[b"{"] * 3)
    )

    assert (status, answer["www-authenticate"], read) == (401, "Bearer", 0)
    problem = json.loads(body)
    assert problem.pop("request_id") == answer["x-request-id"]
    assert problem == {
        "type": "about:blank",
        "title": "Unauthorized",
        "status": 401,
        "code": "unauthorized",
    }


def test_a_revoked_key_is_rejected_and_a_new_one_accepted_without_a_restart(
    app: FastAPI, keys: ApiKeyStore
) -> None:
    old = keys.create("web", Role.VIEWER)
    assert ask(app, old) == 200

    keys.revoke(old.split("_")[1])
    new = keys.create("web", Role.VIEWER)

    assert ask(app, old) == 401
    assert ask(app, new) == 200


def test_the_scheme_ignores_case(app: FastAPI, keys: ApiKeyStore) -> None:
    key = keys.create("web", Role.VIEWER)
    headers = [*JSON, (b"authorization", f"bearer {key}".encode())]

    status, _, _, _ = asyncio.run(
        call(app, "/v1/query", headers=headers, chunks=[b'{"question": "a"}'])
    )

    assert status == 200


def test_the_log_has_the_identity_and_never_the_key(app: FastAPI, keys: ApiKeyStore) -> None:
    key = keys.create("web", Role.HR)
    key_id, secret = key.split("_", 2)[1:]

    with captured_logs() as stream:
        statuses = [ask(app, key), ask(app, altered(key))]

    assert statuses == [200, 401]
    fields = [line["fields"] for line in events(stream, "api.request")]
    assert [(item["role"], item["key_id"]) for item in fields] == [("hr", key_id), (None, None)]
    assert secret[:-1] not in stream.getvalue()


# Damaged key file (S2.4)


def damage_json(path: Path) -> None:
    path.write_text("{")


def damage_role(path: Path) -> None:
    path.write_text(path.read_text().replace('"viewer"', '"root"'))


def damage_ids(path: Path) -> None:
    path.write_text(json.dumps(json.loads(path.read_text()) * 2))


def damage_mode(path: Path) -> None:
    path.chmod(0o640)


def damage_access(path: Path) -> None:
    path.unlink()
    path.mkdir()


@pytest.mark.parametrize(
    "damage", [damage_json, damage_role, damage_ids, damage_mode, damage_access]
)
@pytest.mark.parametrize("with_key", [True, False])
def test_a_damaged_key_file_closes_the_service(
    app: FastAPI, keys: ApiKeyStore, damage: Callable[[Path], None], with_key: bool
) -> None:
    key = keys.create("web", Role.VIEWER)
    damage(keys.path)

    response = TestClient(app).post(
        "/v1/query", json={"question": "a"}, headers=bearer(key) if with_key else {}
    )

    assert (response.status_code, response.json()["code"]) == (503, "auth_unavailable")
    assert keys.path.name not in response.text
    assert TestClient(app).get("/openapi.json").status_code == 200


def test_a_missing_key_file_means_that_no_key_exists(app: FastAPI, keys: ApiKeyStore) -> None:
    assert ask(app, f"rag_00000000_{'a' * 43}") == 401
    assert not keys.path.exists()


# Route matrix


def test_every_registered_route_has_an_entry(service: FastAPI) -> None:
    assert registered(service) == set(MATRIX)


def test_a_route_without_an_entry_is_found(app: FastAPI) -> None:
    assert registered(app) - set(MATRIX) == set(TEST_MATRIX)


@pytest.mark.parametrize("role", [None, *Role])
@pytest.mark.parametrize("endpoint", [*MATRIX, *TEST_MATRIX], ids=" ".join)
def test_the_route_matrix(
    app: FastAPI, keys: ApiKeyStore, endpoint: Endpoint, role: Role | None
) -> None:
    method, template = endpoint
    access = (MATRIX | TEST_MATRIX)[endpoint]
    path = re.sub(r"\{\w+\}", "a", template)
    headers = bearer(keys.create("web", role)) if role else {}
    # An unknown parameter stops a permitted request after the access check, before any work.
    parameters = {} if access == "public" else {"unknown": "admin"}

    response = TestClient(app).request(method, path, params=parameters, headers=headers)

    if role not in ROLES[access]:
        expected = (401, "unauthorized") if role is None else (403, "forbidden")
        assert (response.status_code, response.json()["code"]) == expected
    elif access == "public":
        assert response.status_code not in {401, 403}
    else:
        assert response.status_code == 422
        assert response.json()["errors"] == [
            {"location": ["query", "<unknown>"], "reason": "extra_forbidden"}
        ]


# The role comes only from the key (S3.2)


def test_the_client_cannot_set_the_role(app: FastAPI, keys: ApiKeyStore) -> None:
    client = TestClient(app, headers=bearer(keys.create("web", Role.VIEWER)))
    question = {"question": "a"}

    header = client.post("/v1/query", json=question, headers={"X-Role": "admin", "Role": "admin"})
    body = client.post("/v1/query", json={**question, "role": "admin"})
    query = client.post("/v1/query?role=admin", json=question)
    blank = client.post("/v1/query?role", json=question)

    assert (header.status_code, header.json()["role"]) == (200, "viewer")
    assert [body.status_code, query.status_code, blank.status_code] == [422, 422, 422]


def test_only_declared_query_parameters_are_accepted(app: FastAPI, keys: ApiKeyStore) -> None:
    client = TestClient(app, headers=bearer(keys.create("web", Role.ADMIN)))

    assert client.get("/v1/test/a?limit=2").json() == {"limit": 2}
    # The name of a path parameter is not a query parameter.
    for query in ("limit=2&other=1", "item=b", "parameters=1"):
        assert client.get(f"/v1/test/a?{query}").status_code == 422
