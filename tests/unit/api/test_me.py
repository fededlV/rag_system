"""`GET /v1/me`: what a key may know about itself (S1.1 of 08-web-ui-chat)."""

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rag_system.api.app import create_app
from rag_system.config import load_settings
from rag_system.domain.models import Role
from rag_system.security.api_keys import ApiKeyStore
from tests.unit.test_query_pipeline import ROOT, System


@pytest.fixture
def system(workdir: Path) -> System:
    shutil.copy(ROOT / "configs/pricing.yaml", workdir / "configs/pricing.yaml")
    return System()


def connect(system: System, role: Role) -> tuple[TestClient, str]:
    settings = load_settings()
    key = ApiKeyStore(settings.api.keys_path).create("web-demo", role)
    app = create_app(settings, system.pipeline())
    return TestClient(app, headers={"Authorization": f"Bearer {key}"}), key


@pytest.mark.parametrize("role", list(Role))
def test_each_role_reads_its_own_identity_without_any_work(system: System, role: Role) -> None:
    client, key = connect(system, role)

    response = client.get("/v1/me")

    assert response.status_code == 200
    assert response.json() == {
        "key_id": key.split("_")[1],
        "client": "web-demo",
        "role": role.value,
    }
    assert system.steps == []


def test_it_counts_against_the_rate_limit_of_the_key(
    system: System, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAG_SECURITY__RATE_LIMIT__MAX_REQUESTS", "1")
    client, _ = connect(system, Role.VIEWER)

    assert [client.get("/v1/me").status_code for _ in range(2)] == [200, 429]
