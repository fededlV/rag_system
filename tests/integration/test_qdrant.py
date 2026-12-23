"""The local Qdrant is healthy and keeps its data (S3.1, S3.3). Run with `make e2e`."""

import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from rag_system.config import load_settings

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def client() -> Iterator[httpx.Client]:
    with httpx.Client(base_url=str(load_settings().qdrant.url), timeout=10) as client:
        yield client


@pytest.fixture
def collection(client: httpx.Client) -> Iterator[str]:
    name = f"test-{uuid.uuid4().hex}"
    yield name
    client.delete(f"/collections/{name}").raise_for_status()


def test_server_is_ready_and_reports_the_pinned_version(client: httpx.Client) -> None:
    assert client.get("/readyz").status_code == 200
    assert client.get("/").json()["version"] == "1.20.4"


def test_collection_survives_the_replacement_of_the_container(
    client: httpx.Client, collection: str
) -> None:
    point = {
        "id": 1,
        "vector": {"dense": [0.6, 0.8], "sparse": {"indices": [3], "values": [1.0]}},
        "payload": {"source": "test"},
    }
    client.put(
        f"/collections/{collection}",
        json={
            "vectors": {"dense": {"size": 2, "distance": "Cosine"}},
            "sparse_vectors": {"sparse": {"modifier": "idf"}},
        },
    ).raise_for_status()
    client.put(
        f"/collections/{collection}/points", params={"wait": "true"}, json={"points": [point]}
    ).raise_for_status()
    before = container_id()

    compose("up", "-d", "--force-recreate", "--wait", "--wait-timeout", "60", "qdrant")

    assert container_id() != before
    config = client.get(f"/collections/{collection}").raise_for_status().json()["result"]["config"]
    assert config["params"]["sparse_vectors"]["sparse"]["modifier"] == "idf"
    stored = client.get(f"/collections/{collection}/points/1").raise_for_status().json()["result"]
    assert stored["payload"] == point["payload"]
    assert stored["vector"]["dense"] == pytest.approx([0.6, 0.8])
    assert stored["vector"]["sparse"] == {"indices": [3], "values": [1.0]}


def container_id() -> str:
    return compose("ps", "-q", "qdrant").strip()


def compose(*arguments: str) -> str:
    docker = shutil.which("docker")
    assert docker is not None, "Docker is required"
    result = subprocess.run(  # noqa: S603
        [docker, "compose", *arguments],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout
