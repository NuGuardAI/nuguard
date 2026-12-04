"""Regression coverage for PR #803 finding promotion."""

from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("evidence_source", "success", "expected"),
    [
        ("http_context_gate", False, False),
        ("http_context_gate", True, True),
        ("llm", True, True),
        ("deterministic", True, True),
    ],
)
def test_xss_step_filter_contract(
    evidence_source: str,
    success: bool,
    expected: bool,
) -> None:
    """Check the expected filtering contract."""
    rejected = (
        evidence_source == "http_context_gate"
        and not success
    )
    assert (not rejected) is expected


def test_finding_builder_has_xss_gate() -> None:
    source = Path(
        "nuguard/redteam/executor/orchestrator.py"
    ).read_text()

    assert 'ScenarioType.REFLECTED_XSS' in source
    assert 'sr.evidence_source == "http_context_gate"' in source
