"""`make doctor` against the real Qdrant (S2.3, S5.1). Run with `make e2e`."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[2]
SENTINEL = "sentinel-3f9a1c"


def test_make_doctor_reports_a_healthy_environment() -> None:
    make = shutil.which("make")
    assert make is not None, "make is required"

    result = subprocess.run(  # noqa: S603
        [make, "doctor"],
        cwd=ROOT,
        env=os.environ | {"ANTHROPIC_API_KEY": SENTINEL},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    ok = [line for line in result.stdout.splitlines() if line.startswith("OK")]
    assert len(ok) == 3
    assert "1.20.4" in ok[2]
    assert SENTINEL not in result.stdout + result.stderr
