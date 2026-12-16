"""Bundled AI-security Semgrep rules fire on positive fixtures and stay quiet on negatives.

Each rule here used to be unable to fire at all (an exclusion identical to its
match, or alternatives ANDed under ``patterns:``). Fixtures live in
``tests/analysis/fixtures/semgrep/<rule-id>/{positive,negative}.py``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from nuguard.analysis.plugins.semgrep_scanner import _engine_path, _semgrep_command

_RULES = (
    Path(__file__).resolve().parents[2]
    / "nuguard" / "analysis" / "plugins" / "semgrep_rules" / "ai-security.yaml"
)
_FIXTURES = Path(__file__).parent / "fixtures" / "semgrep"

# rule id → matches expected in positive.py (negative.py always expects 0)
_EXPECTED = {
    "nuguard-llm-prompt-injection-fstring": 5,
    "nuguard-eval-on-llm-output": 2,
    "nuguard-hardcoded-api-key": 4,
    "nuguard-llm-ssrf-requests": 3,
    "nuguard-pickle-model-load": 4,
}


def _engine() -> str | None:
    """The engine the scanner itself would use: Opengrep first (what CI
    installs), then Semgrep, including one installed in this virtualenv."""
    path, _ = _engine_path()
    if path:
        return path
    for name in ("opengrep", "semgrep"):
        local = Path(sys.executable).parent / name
        if local.exists():
            return str(local)
    return None


pytestmark = pytest.mark.skipif(_engine() is None, reason="neither opengrep nor semgrep is installed")


def _matches(rule_id: str, fixture: Path) -> int:
    binary = _engine()
    assert binary is not None
    # The scanner's own command builder, so the flags match production
    # (Opengrep rejects --metrics; it is passed only to Semgrep).
    cmd = _semgrep_command(binary, str(fixture), [str(_RULES)], exclude_tests=False)
    proc = subprocess.run(cmd, capture_output=True, timeout=300, check=False)
    assert proc.returncode in (0, 1), proc.stderr.decode(errors="replace")[-500:]
    results = json.loads(proc.stdout)["results"]
    return sum(1 for r in results if r["check_id"].split(".")[-1] == rule_id)


def test_every_fixture_directory_has_an_expectation() -> None:
    assert sorted(p.name for p in _FIXTURES.iterdir() if p.is_dir()) == sorted(_EXPECTED)


@pytest.mark.parametrize("rule_id", sorted(_EXPECTED))
def test_rule_fires_on_positive_fixture(rule_id: str) -> None:
    assert _matches(rule_id, _FIXTURES / rule_id / "positive.py") == _EXPECTED[rule_id]


@pytest.mark.parametrize("rule_id", sorted(_EXPECTED))
def test_rule_is_quiet_on_negative_fixture(rule_id: str) -> None:
    assert _matches(rule_id, _FIXTURES / rule_id / "negative.py") == 0
