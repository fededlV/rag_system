"""The interface in a real browser, over the service of the API tests and the real build.

The browser tests are in `web/e2e`. Covers S7.3 and S7.4 of `08-web-ui-chat`.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from rag_system.domain.models import Role
from tests.integration.conftest import ROOT, ApiService

pytestmark = pytest.mark.e2e

WEB = ROOT / "web"
TIMEOUT_SECONDS = 240


def test_the_interface_works_in_a_browser(service: ApiService, tmp_path: Path) -> None:
    assert (WEB / "dist/index.html").is_file(), "run `make build` first"
    # Many tests share each key.
    service.restart(
        RAG_API__WEB_DIR=str(WEB / "dist"), RAG_SECURITY__RATE_LIMIT__MAX_REQUESTS="1000"
    )
    keys = {role.value: service.create_key(role) for role in (Role.VIEWER, Role.SALES, Role.HR)}
    environment = {
        **os.environ,
        "E2E_URL": str(service.client().base_url).rstrip("/"),
        "E2E_KEYS": json.dumps(keys),
        "E2E_RAG": str(Path(sys.executable).with_name("rag")),
        "E2E_WORKDIR": str(tmp_path),
    }

    result = subprocess.run(  # noqa: S603 - a fixed command
        [str(WEB / "node_modules/.bin/playwright"), "test"],
        cwd=WEB,
        env=environment,
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
        check=False,
    )

    print(result.stdout)
    assert result.returncode == 0, result.stdout + result.stderr
