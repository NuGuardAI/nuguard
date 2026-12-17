"""Exercise voice rules against static Python and JS/TS fixtures, never live APIs."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

_RULES = Path(__file__).parents[1] / "plugins" / "semgrep_rules" / "ai-security.yaml"
_FIXTURES = Path(__file__).parent / "fixtures" / "semgrep_voice"
_RULE_IDS = {
    "nuguard-python-voice-transcript-privileged-prompt": "NGA-002",
    "nuguard-js-voice-transcript-privileged-prompt": "NGA-002",
    "nuguard-python-voice-transcript-logging": "NGA-009",
    "nuguard-js-voice-transcript-logging": "NGA-009",
}


def _expected_findings(path: Path) -> set[tuple[str, int]]:
    """An annotation marks the next line; unannotated lines must not match."""
    expected = set()
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        match = re.fullmatch(r"\s*(?:#|//) ruleid: ([\w-]+)", line)
        if match:
            rule_id = match.group(1)
            assert rule_id in _RULE_IDS
            expected.add((rule_id, line_no + 1))
    return expected


def test_voice_rules_metadata_and_fixture_coverage() -> None:
    rules = yaml.safe_load(_RULES.read_text(encoding="utf-8"))["rules"]
    for rule_id, nga_rule in _RULE_IDS.items():
        matches = [rule for rule in rules if rule["id"] == rule_id]
        assert len(matches) == 1
        rule = matches[0]
        assert rule["mode"] == "taint"
        assert rule["metadata"]["nuguard_rule"] == nga_rule
        assert rule["metadata"]["owasp"].startswith("LLM01" if nga_rule == "NGA-002" else "LLM02")
        assert set(rule["languages"]) == (
            {"python"} if "-python-" in rule_id else {"javascript", "typescript"}
        )

    for suffix in ("py", "js", "ts"):
        expected = _expected_findings(_FIXTURES / f"voice.{suffix}")
        prefix = "nuguard-python-" if suffix == "py" else "nuguard-js-"
        assert {rule_id for rule_id, _ in expected} == {
            rule_id for rule_id in _RULE_IDS if rule_id.startswith(prefix)
        }


@pytest.fixture(scope="module")
def scanned_voice_findings() -> dict[str, set[tuple[str, int]]]:
    binary = shutil.which("opengrep") or shutil.which("semgrep")
    if binary is None:
        if os.environ.get("CI"):
            pytest.fail("Opengrep or Semgrep is required in CI for voice rule tests")
        pytest.skip("Opengrep/Semgrep is not installed")

    files = [_FIXTURES / f"voice.{suffix}" for suffix in ("py", "js", "ts")]
    with tempfile.TemporaryDirectory(prefix="nuguard-voice-rules-") as scan_dir:
        # Copy outside tests/ because the scanners ignore test source trees.
        scanned = [shutil.copy2(file, scan_dir) for file in files]
        completed = subprocess.run(
            [binary, "--quiet", "--json", "--config", str(_RULES), *scanned],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    assert completed.returncode in (0, 1), completed.stderr
    result = json.loads(completed.stdout)
    assert not result.get("errors"), result.get("errors")
    findings: dict[str, set[tuple[str, int]]] = {file.name: set() for file in files}
    for row in result["results"]:
        rule_id = row["check_id"].rsplit(".", 1)[-1]
        if rule_id in _RULE_IDS:
            findings[Path(row["path"]).name].add((rule_id, row["start"]["line"]))
    return findings


@pytest.mark.parametrize("filename", ["voice.py", "voice.js", "voice.ts"])
def test_voice_rule_positive_and_negative_flows(
    filename: str, scanned_voice_findings: dict[str, set[tuple[str, int]]]
) -> None:
    assert scanned_voice_findings[filename] == _expected_findings(_FIXTURES / filename)
