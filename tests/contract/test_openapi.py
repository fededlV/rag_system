"""The public contract of the service: the schema and the answers that follow it (S9.2)."""

import json
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import schemathesis
from fastapi import FastAPI
from fastapi.testclient import TestClient
from schemathesis.config import SchemathesisConfig
from schemathesis.engine import events, from_schema

from rag_system.api.app import create_app
from rag_system.api.errors import PROBLEMS
from rag_system.config import load_settings
from rag_system.domain.models import Role
from rag_system.observability.store import EvaluationStore
from rag_system.security.api_keys import ApiKeyStore
from tests.unit.conftest import workdir
from tests.unit.test_evaluation_store import IDENTITY
from tests.unit.test_query_pipeline import ROOT, TRACES, System

__all__ = ["workdir"]  # A fixture of the unit tests.

COMMITTED = ROOT / "docs/openapi.json"
PROBLEM = "application/problem+json"
SEED = 7

PUBLIC = {"413", "500"}
ANY_ROLE = {"401", "413", "422", "429", "500", "503"}
ADMIN = ANY_ROLE | {"403"}
# The error answers of each operation: the codes of S8.1 that it can return.
ERRORS = {
    "GET /health": PUBLIC,
    "GET /ready": PUBLIC | {"503"},
    "POST /v1/query": ANY_ROLE | {"400", "415", "502"},
    "GET /v1/me": ANY_ROLE,
    "POST /v1/ingest": ADMIN | {"409"},
    "GET /v1/ingest": ADMIN,
    "GET /v1/metrics": ADMIN,
    "GET /v1/evals": ADMIN,
    "GET /v1/evals/{run_id}": ADMIN | {"404"},
    "GET /v1/traces": ADMIN,
}


@pytest.fixture
def app(workdir: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    """The service, ready and without a rate limit, over fakes."""
    monkeypatch.setenv("RAG_SECURITY__RATE_LIMIT__ENABLED", "false")
    shutil.copy(ROOT / "configs/pricing.yaml", workdir / "configs/pricing.yaml")
    document = workdir / "knowledge-base/products/Carllm.md"
    document.parent.mkdir(parents=True)
    document.write_text("# Carllm\nBasic Tier: $2,000/month\n", encoding="utf-8")
    pipeline = System().pipeline()
    pipeline.load()
    app = create_app(load_settings(), pipeline)
    yield app
    app.state.ingestion.wait(10)


@pytest.fixture
def schema(app: FastAPI) -> dict[str, Any]:
    return app.openapi()


def operations(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        f"{method.upper()} {path}": operation
        for path, item in schema["paths"].items()
        for method, operation in item.items()
    }


# The committed schema


def test_the_committed_schema_is_the_one_of_the_service(app: FastAPI, tmp_path: Path) -> None:
    served = TestClient(app).get("/openapi.json")
    actual = tmp_path / "openapi.json"
    text = json.dumps(served.json(), indent=2, ensure_ascii=False) + "\n"
    actual.write_text(text, encoding="utf-8")

    assert served.status_code == 200
    assert served.json() == app.openapi()
    assert served.json()["openapi"].startswith("3.1.")
    assert served.json()["info"]["version"] == "1.1.0"
    committed = COMMITTED.read_text(encoding="utf-8") if COMMITTED.exists() else ""
    assert committed == text, f"review the change, and then run: cp {actual} docs/openapi.json"


def test_the_schema_is_built_once_when_the_service_starts(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[FastAPI] = []

    def build(target: FastAPI) -> dict[str, Any]:
        built.append(target)
        return {}

    monkeypatch.setattr("rag_system.api.app.build_schema", build)
    with TestClient(app) as client:
        assert built == [app]
        client.get("/openapi.json")
        client.get("/openapi.json")
    assert built == [app]


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/docs/oauth2-redirect"])
def test_there_are_no_documentation_pages(app: FastAPI, path: str) -> None:
    assert TestClient(app).get(path).status_code == 404


# What each operation declares


def test_only_the_protected_operations_need_a_bearer_key(schema: dict[str, Any]) -> None:
    [(name, scheme)] = schema["components"]["securitySchemes"].items()
    assert (scheme["type"], scheme["scheme"]) == ("http", "bearer")
    security = {key: operation.get("security") for key, operation in operations(schema).items()}
    assert security == {key: [{name: []}] if " /v1/" in key else None for key in ERRORS}


def test_every_operation_lists_its_error_answers(schema: dict[str, Any]) -> None:
    declared = {
        name: {status for status in operation["responses"] if status >= "400"}
        for name, operation in operations(schema).items()
    }
    assert declared == ERRORS


def test_error_answers_are_problems_with_the_codes_of_their_status(schema: dict[str, Any]) -> None:
    codes: set[str] = set()
    for name, operation in operations(schema).items():
        for status, response in operation["responses"].items():
            if status < "400" or (name, status) == ("GET /ready", "503"):
                assert list(response["content"]) == ["application/json"]
                continue
            [(media_type, content)] = response["content"].items()
            assert media_type == PROBLEM
            [base, details] = content["schema"]["allOf"]
            assert (
                base["$ref"].removeprefix("#/components/schemas/")
                in schema["components"]["schemas"]
            )
            listed = details["properties"]["code"]["enum"]
            assert {int(PROBLEMS[code]) for code in listed} == {int(status)}
            codes.update(listed)
    # No operation returns this one: it is the answer to a wrong method.
    assert codes == set(PROBLEMS) - {"method_not_allowed"}
    assert "HTTPValidationError" not in schema["components"]["schemas"]


def test_a_query_parameter_is_absent_and_never_null(schema: dict[str, Any]) -> None:
    for operation in operations(schema).values():
        for parameter in operation.get("parameters", []):
            assert "null" not in json.dumps(parameter["schema"])


# Generated requests


def rejects(path: str, *statuses: str) -> dict[str, Any]:
    """Allow these answers to a request that follows the schema."""
    expected = ["2xx", "401", *statuses]
    checks = {"positive_data_acceptance": {"expected-statuses": expected}}
    return {"include-path": path, "checks": checks}


def test_generated_requests_find_no_answer_outside_the_contract(app: FastAPI) -> None:
    store = EvaluationStore(TRACES)
    store.create_run("run", IDENTITY, git_commit=None, git_dirty=False)
    store.set_status("run", "completed")
    key = ApiKeyStore(load_settings().api.keys_path).create("contract", Role.ADMIN)
    config = SchemathesisConfig.from_dict(
        {
            "seed": SEED,
            "headers": {"Authorization": f"Bearer {key}"},
            "generation": {"deterministic": True, "max-examples": 25},
            # Rules that a schema cannot express. Every other check stays as it is.
            "operations": [
                rejects("/v1/query", "400", "413", "422"),  # A blank, long, or blocked question.
                rejects("/v1/evals", "422"),  # A cursor that the service did not create.
                rejects("/v1/traces", "422"),
            ],
        }
    )
    successes: set[str] = set()
    failures: list[str] = []

    engine = from_schema(schemathesis.openapi.from_asgi("/openapi.json", app, config=config))
    for event in engine.execute():
        if isinstance(event, events.NonFatalError | events.FatalError):
            failures.append(repr(event))
        if not isinstance(event, events.ScenarioFinished):
            continue
        recorder = event.recorder
        for case_id, interaction in recorder.interactions.items():
            if interaction.response is not None and interaction.response.status_code < 300:
                successes.add(recorder.cases[case_id].value.operation.label)
        for check in (check for checks in recorder.checks.values() for check in checks):
            if check.failure_info is not None:
                failure = check.failure_info.failure
                failures.append(f"{recorder.label}: {failure.title}: {failure.message}")

    assert failures == []
    # Otherwise, the schemas of the answers were not compared with anything.
    assert successes == set(ERRORS)
