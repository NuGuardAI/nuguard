"""Run the standalone U02 tests without importing its private module in pytest."""

import os
import subprocess
import sys
from pathlib import Path


def test_agentic_voice_offline() -> None:
    lab = Path(__file__).resolve().parent
    result = subprocess.run(
        [sys.executable, str(lab / "agentic_voice_checks.py"), "-v"],
        cwd=lab,
        env={**os.environ, "PYTHONPATH": str(lab.parents[2])},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
