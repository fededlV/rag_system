"""Static contract of the local Qdrant (S3.2) and of `make e2e` without Docker (S3.4)."""

import os
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.contract.conftest import RunMake

ROOT = Path(__file__).resolve().parents[2]
IMAGE_DIGEST = "sha256:da8c67842e3d12bf4c553f43187e5777a23eaa73a40ed9014a14f6d7198a048c"


@pytest.fixture
def compose() -> dict[str, Any]:
    content = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert isinstance(content, dict)
    return content


@pytest.fixture
def qdrant(compose: dict[str, Any]) -> dict[str, Any]:
    service = compose["services"]["qdrant"]
    assert isinstance(service, dict)
    return service


def test_project_name_is_fixed(compose: dict[str, Any]) -> None:
    # Otherwise each worktree or clone would start its own Qdrant on the same port.
    assert compose["name"] == "rag-system"


def test_image_is_pinned_by_digest(qdrant: dict[str, Any]) -> None:
    assert qdrant["image"].endswith(f"@{IMAGE_DIGEST}")


def test_every_published_port_is_loopback_only(compose: dict[str, Any]) -> None:
    ports = [port for service in compose["services"].values() for port in service.get("ports", [])]

    assert ports
    assert all(str(port).startswith("127.0.0.1:") for port in ports)
    assert all("network_mode" not in service for service in compose["services"].values())


def test_container_is_hardened(qdrant: dict[str, Any]) -> None:
    assert qdrant["environment"]["QDRANT__TELEMETRY_DISABLED"] == "true"
    assert "no-new-privileges:true" in qdrant["security_opt"]
    assert qdrant["cap_drop"] == ["ALL"]
    assert "cap_add" not in qdrant
    assert "privileged" not in qdrant
    assert qdrant["mem_limit"]


def test_storage_uses_a_named_volume(compose: dict[str, Any], qdrant: dict[str, Any]) -> None:
    [volume] = [item for item in qdrant["volumes"] if item.endswith(":/qdrant/storage")]

    assert volume.split(":")[0] in compose["volumes"]


def test_e2e_fails_without_running_tests_when_docker_is_unavailable(
    run_make: RunMake, tmp_path: Path
) -> None:
    calls = tmp_path / "calls"
    docker = tmp_path / "bin" / "docker"
    docker.parent.mkdir()
    docker.write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\nexit 1\n', encoding="utf-8")
    docker.chmod(0o755)

    result = run_make("e2e", PATH=f"{docker.parent}{os.pathsep}{os.environ['PATH']}")

    assert result.returncode != 0
    assert "compose up" in calls.read_text(encoding="utf-8")
    assert "pytest" not in result.stdout
