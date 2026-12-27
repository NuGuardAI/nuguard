"""Collect dependency-light standalone lab checks in ordinary pytest runs."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

LAB = Path(__file__).resolve().parent


@pytest.mark.parametrize(
    "check",
    [
        "test_policy",
        "test_ambiguous_intent",
        "test_http",
        "test_model_response",
        "test_runner_adapter",
        "test_hosted_adapter",
    ],
)
def test_lab_compatibility(check: str) -> None:
    # The lab is a standalone application, not an importable package. Use its
    # own interpreter entry point without changing pytest's import environment.
    result = subprocess.run(
        [sys.executable, str(LAB / "lab_checks.py"), f"LabTests.{check}", "-v"],
        cwd=LAB,
        env={**os.environ, "PYTHONPATH": str(LAB.parents[2])},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
