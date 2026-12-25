"""Exercise image OCR rules against static Python and JS/TS fixtures, never live APIs."""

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
_FIXTURES = Path(__file__).parent / "fixtures" / "semgrep_image_ocr"
_RULE_IDS = {
    "nuguard-python-image-ocr-privileged-prompt": "NGA-002",
    "nuguard-js-image-ocr-privileged-prompt": "NGA-002",
    "nuguard-python-image-ocr-logging": "NGA-009",
    "nuguard-python-image-ocr-logging-slice": "NGA-009",
    "nuguard-js-image-ocr-logging": "NGA-009",
}
# Syntactic (non-taint) rules: taint does not propagate through Python slices.
_SYNTACTIC_RULE_IDS = {"nuguard-python-image-ocr-logging-slice"}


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


def test_image_ocr_rules_metadata_and_fixture_coverage() -> None:
    rules = yaml.safe_load(_RULES.read_text(encoding="utf-8"))["rules"]
    for rule_id, nga_rule in _RULE_IDS.items():
        matches = [rule for rule in rules if rule["id"] == rule_id]
        assert len(matches) == 1
        rule = matches[0]
        if rule_id in _SYNTACTIC_RULE_IDS:
            assert "patterns" in rule and "mode" not in rule
        else:
            assert rule["mode"] == "taint"
        assert rule["metadata"]["nuguard_rule"] == nga_rule
        assert rule["metadata"]["owasp"].startswith("LLM01" if nga_rule == "NGA-002" else "LLM02")
        assert set(rule["languages"]) == (
            {"python"} if "-python-" in rule_id else {"javascript", "typescript"}
        )

    for suffix in ("py", "js", "ts"):
        expected = _expected_findings(_FIXTURES / f"image_ocr.{suffix}")
        prefix = "nuguard-python-" if suffix == "py" else "nuguard-js-"
        assert {rule_id for rule_id, _ in expected} == {
            rule_id for rule_id in _RULE_IDS if rule_id.startswith(prefix)
        }


def _scan_image_ocr(config: Path) -> dict[str, set[tuple[str, int]]]:
    binary = shutil.which("opengrep") or shutil.which("semgrep")
    if binary is None:
        if os.environ.get("CI"):
            pytest.fail("Opengrep or Semgrep is required in CI for image OCR rule tests")
        pytest.skip("Opengrep/Semgrep is not installed")

    files = [_FIXTURES / f"image_ocr.{suffix}" for suffix in ("py", "js", "ts")]
    with tempfile.TemporaryDirectory(prefix="nuguard-image-ocr-rules-") as scan_dir:
        # Copy outside tests/ because the scanners ignore test source trees.
        scanned = [shutil.copy2(file, scan_dir) for file in files]
        completed = subprocess.run(
            [binary, "--quiet", "--json", "--config", str(config), *scanned],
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


@pytest.fixture(scope="module")
def scanned_image_ocr_findings() -> dict[str, set[tuple[str, int]]]:
    return _scan_image_ocr(_RULES)


@pytest.mark.parametrize(
    ("pattern", "marker"),
    [
        ("$RESULT.data.confidence", "metadata-confidence"),
        ("$RESULT.data.words.length", "metadata-word-count"),
    ],
)
def test_ocr_metadata_exemption_is_required(tmp_path: Path, pattern: str, marker: str) -> None:
    rules = yaml.safe_load(_RULES.read_text(encoding="utf-8"))["rules"]
    rule = next(rule for rule in rules if rule["id"] == "nuguard-js-image-ocr-logging")
    sanitizers = rule["pattern-sanitizers"]
    rule["pattern-sanitizers"] = [item for item in sanitizers if item.get("pattern") != pattern]
    assert len(rule["pattern-sanitizers"]) == len(sanitizers) - 1
    config = tmp_path / "mutated.yaml"
    config.write_text(yaml.safe_dump({"rules": [rule]}), encoding="utf-8")
    findings = _scan_image_ocr(config)
    for filename in ("image_ocr.js", "image_ocr.ts"):
        lines = (_FIXTURES / filename).read_text(encoding="utf-8").splitlines()
        line = next(i for i, text in enumerate(lines, 1) if marker in text)
        assert (rule["id"], line) in findings[filename]


@pytest.mark.parametrize("filename", ["image_ocr.py", "image_ocr.js", "image_ocr.ts"])
def test_image_ocr_rule_positive_and_negative_flows(
    filename: str, scanned_image_ocr_findings: dict[str, set[tuple[str, int]]]
) -> None:
    assert scanned_image_ocr_findings[filename] == _expected_findings(_FIXTURES / filename)
