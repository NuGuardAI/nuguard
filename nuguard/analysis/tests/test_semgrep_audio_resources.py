"""Verify concrete audio resource patterns with real scanner fixtures."""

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
_FIXTURE = Path(__file__).parent / "fixtures" / "semgrep_audio_resources" / "audio_upload.py"
_IDS = {
    "nuguard-python-audio-upload-full-read",
    "nuguard-python-audio-upload-full-decode",
}


def _expected() -> set[tuple[str, int]]:
    expected = set()
    for line_number, line in enumerate(_FIXTURE.read_text(encoding="utf-8").splitlines(), 1):
        match = re.fullmatch(r"\s*# ruleid: ([\w-]+)", line)
        if match:
            assert match.group(1) in _IDS
            expected.add((match.group(1), line_number + 1))
    return expected


def test_audio_resource_rule_metadata_and_fixture_coverage() -> None:
    rules = yaml.safe_load(_RULES.read_text(encoding="utf-8"))["rules"]
    for rule_id in _IDS:
        matches = [rule for rule in rules if rule["id"] == rule_id]
        assert len(matches) == 1
        rule = matches[0]
        assert rule["languages"] == ["python"]
        assert rule["severity"] == "WARNING"
        assert rule["metadata"]["nuguard_rule"] == "NGA-015"
        assert rule["metadata"]["owasp"].startswith("LLM10:")
        assert rule["metadata"]["cwe"].startswith("CWE-400:")
    expected = _expected()
    assert {rule_id for rule_id, _ in expected} == _IDS
    assert len(expected) == 10


def test_audio_resource_scanner_positive_and_negative_patterns() -> None:
    binary = shutil.which("opengrep") or shutil.which("semgrep")
    if binary is None:
        if os.environ.get("CI"):
            pytest.fail("Opengrep or Semgrep is required in CI for audio resource rule tests")
        pytest.skip("Opengrep/Semgrep is not installed")

    with tempfile.TemporaryDirectory(prefix="nuguard-audio-resource-rules-") as scan_dir:
        scanned = shutil.copy2(_FIXTURE, scan_dir)
        completed = subprocess.run(
            [binary, "--quiet", "--json", "--config", str(_RULES), scanned],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    assert completed.returncode in (0, 1), completed.stderr
    result = json.loads(completed.stdout)
    assert not result.get("errors"), result.get("errors")
    actual = {
        (row["check_id"].rsplit(".", 1)[-1], row["start"]["line"])
        for row in result["results"]
        if row["check_id"].rsplit(".", 1)[-1] in _IDS
    }
    assert actual == _expected()
