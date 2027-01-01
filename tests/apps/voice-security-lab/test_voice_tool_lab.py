"""Run U03 fixture checks in a separate process during normal pytest runs."""

import os
import subprocess
import sys
from pathlib import Path

LAB = Path(__file__).resolve().parent


def test_u03_tool_lab():
    result = subprocess.run(
        [sys.executable, str(LAB / "voice_tool_checks.py"), "-v"],
        cwd=LAB,
        env={**os.environ, "PYTHONPATH": str(LAB.parents[2])},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
