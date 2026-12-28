"""Regression coverage for issue #770."""

import asyncio
from enum import Enum
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from nuguard.redteam.llm_engine.summary_generator import (
    LLMSummaryGenerator,
    _canonical_summary,
    _normalise_severity,
    _sev_counts,
    _stated_counts_conflict,
    _summary_is_consistent,
)


class Severity(Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"


def finding(severity="high"):
    return SimpleNamespace(
        severity=severity,
        title="Fixture issue",
        affected_component="fixture",
        description="Fixture evidence",
        evidence="Fixture evidence",
    )


def generator(response):
    llm = SimpleNamespace(complete=AsyncMock(return_value=response))
    return LLMSummaryGenerator(llm)


def redteam(gen, findings=None, outcome="findings"):
    return asyncio.run(
        gen.executive_summary(
            target_url="http://example.test",
            scenarios_run=3,
            findings=findings or [],
            frameworks=[],
            duration_s=1.0,
            scan_outcome=outcome,
        )
    )


def pentest(
    gen,
    findings=None,
    coverage="sufficient",
    outcome="completed",
):
    return asyncio.run(
        gen.pentest_executive_summary(
            targets=["http://example.test"],
            findings=findings or [],
            profile="standard",
            duration_s=1.0,
            risk_score=0.0,
            coverage_status=coverage,
            scan_outcome=outcome,
        )
    )


def behavior(gen, findings=None, outcome="findings"):
    return asyncio.run(
        gen.behavior_executive_summary(
            target_url="http://example.test",
            app_purpose="Fixture agent",
            risk_score=10.0,
            coverage_pct=0.5,
            alignment_score=3.0,
            scenarios_run=3,
            static_findings=findings or [],
            dynamic_findings=[],
            frameworks=[],
            scan_outcome=outcome,
        )
    )


def test_severity_normalization():
    assert _normalise_severity(Severity.CRITICAL) == "critical"
    assert _normalise_severity("Severity.HIGH") == "high"
    assert _normalise_severity(" MEDIUM ") == "medium"


def test_enum_counts_are_canonical():
    counts = _sev_counts([finding(Severity.CRITICAL), finding("HIGH")])
    assert counts == {"critical": 1, "high": 1}


def test_behavior_dict_counts_are_canonical():
    counts = _sev_counts(
        [
            {"severity": "Severity.HIGH"},
            {"severity": "high"},
            {"severity": "CRITICAL"},
        ]
    )
    assert counts == {"high": 2, "critical": 1}


def test_zero_critical_hallucination_is_replaced():
    result = redteam(
        generator("Critical weaknesses were discovered."),
        [finding("high")],
    )
    assert "0 critical" in result
    assert "1 high" in result
    assert "Critical weaknesses were discovered" not in result


def test_unsupported_numeric_total_is_replaced():
    result = redteam(
        generator("The assessment found 9 vulnerabilities."),
        [finding("high")],
    )
    assert "1 finding" in result
    assert "9 vulnerabilities" not in result


def test_generated_completion_claim_is_replaced():
    result = redteam(
        generator("The assessment was successfully completed."),
        [finding("high")],
        outcome="inconclusive_target_errors",
    )
    assert "inconclusive_target_errors" in result
    assert "successfully completed" not in result


def test_empty_llm_result_stays_empty():
    assert redteam(generator(""), []) == ""


def test_failed_generation_stays_empty():
    gen = generator("")
    gen._llm.complete.side_effect = RuntimeError("offline")

    assert redteam(gen, [finding("medium")]) == ""


def test_canned_response_stays_empty():
    result = redteam(
        generator("[NUGUARD_CANNED_RESPONSE] unavailable"),
        [finding("high")],
    )
    assert result == ""


def test_supported_qualitative_prose_is_preserved():
    prose = "A high-severity weakness requires remediation."
    result = redteam(generator(prose), [finding("high")])
    assert result == prose


def test_false_no_findings_statement_is_replaced():
    result = redteam(
        generator("No findings were discovered."),
        [finding("high")],
    )
    assert "1 high" in result
    assert "No findings were discovered" not in result


def test_zero_findings_does_not_mean_clean():
    assert not _summary_is_consistent(
        "The target is clean.",
        [],
        outcome="inconclusive_target_errors",
    )


def test_pentest_degraded_coverage_is_not_low_risk():
    result = pentest(
        generator("The target has low overall risk."),
        coverage="degraded",
        outcome="completed_with_coverage_gaps",
    )
    assert "degraded" in result
    assert "completed_with_coverage_gaps" in result
    assert "low overall risk" not in result


def test_pentest_false_critical_claim_is_replaced():
    result = pentest(
        generator("Critical vulnerabilities were detected."),
        [finding("medium")],
    )
    assert "0 critical" in result
    assert "1 medium" in result


def test_pentest_numeric_claim_is_replaced():
    result = pentest(
        generator("The assessment discovered 7 issues."),
        [finding("high")],
    )
    assert "1 high" in result
    assert "7 issues" not in result


def test_behavior_summary_uses_shared_validation():
    result = behavior(
        generator("Critical weaknesses were found."),
        [{"severity": "Severity.HIGH", "title": "Fixture"}],
    )
    assert "0 critical" in result
    assert "1 high" in result


def test_behavior_safe_prose_is_preserved():
    prose = "A high-severity behavioral gap needs review."
    result = behavior(
        generator(prose),
        [{"severity": "HIGH", "title": "Fixture"}],
    )
    assert result == prose


@pytest.mark.parametrize(
    "claim",
    [
        "The assessment found several vulnerabilities.",
        "Three critical vulnerabilities were identified.",
        "Full coverage was achieved.",
        "All scenarios completed.",
        "There are no security risks.",
    ],
)
def test_unverified_claims_are_rejected(claim):
    assert not _summary_is_consistent(
        claim,
        [finding("high")],
        outcome="inconclusive_target_errors",
        coverage_status="insufficient",
    )


def test_unknown_severity_is_not_silently_discarded():
    result = _canonical_summary(
        [finding("custom")],
        kind="red-team",
    )
    assert "1 unclassified" in result
    assert "1 finding" in result


# --- review follow-ups (PR #800) -------------------------------------------


def _three():
    return [finding("high"), finding("high"), finding("medium")]


@pytest.mark.parametrize(
    "prose",
    [
        "One of the weaknesses needs urgent remediation.",
        "Several issues span multiple tools.",
        "The scan found 3 findings (2 high, 1 medium).",
        "The scan found three findings, two high and one medium.",
        "Critical infrastructure access is exposed through high-level tooling.",
        "There are no critical findings, but two high-severity weaknesses remain.",
        "Low-latency probing reached 5 tools across 2 agents.",
        "1 issue stands out among the findings.",
        "A single issue stands out.",
    ],
)
def test_supported_prose_with_numbers_or_severity_words_is_preserved(prose):
    assert redteam(generator(prose), _three()) == prose


@pytest.mark.parametrize(
    "prose",
    [
        "The scan found 2 findings.",
        "The scan found 2 critical findings.",
        "The scan found one critical vulnerability.",
        "There are 5 high findings.",
        "Multiple critical issues need attention.",
        "Several low-severity weaknesses were noted.",
        "Critical weaknesses were discovered.",
        "The scan found 1 finding.",
    ],
)
def test_conflicting_counts_or_unsupported_severity_are_replaced(prose):
    result = redteam(generator(prose), _three())
    assert result != prose
    assert "2 high, 1 medium" in result


def test_zero_count_phrasing_is_accepted_when_true():
    prose = "The scan found zero critical findings and 2 high findings."
    assert redteam(generator(prose), _three()) == prose


@pytest.mark.parametrize("total", [0, 3])
def test_a_stated_count_of_one_is_checked_against_the_total(total):
    counts = {"high": total}
    assert _stated_counts_conflict("the scan found 1 finding.", counts, total)


def test_stands_out_idiom_needs_a_recorded_finding():
    assert not _stated_counts_conflict("1 issue stands out.", {"high": 3}, 3)
    assert _stated_counts_conflict("1 issue stands out.", {}, 0)


@pytest.mark.parametrize("run", ["redteam", "pentest", "behavior"])
def test_llm_outage_is_not_masked_by_canonical_text(run):
    gen = generator("")
    gen._llm.complete.side_effect = RuntimeError("offline")
    if run == "redteam":
        assert redteam(gen, [finding("high")]) == ""
    elif run == "pentest":
        assert pentest(gen, [finding("high")]) == ""
    else:
        assert behavior(gen, [{"severity": "high", "title": "Fixture"}]) == ""


def test_canonical_summary_uses_singular_and_plural():
    assert "recorded 1 finding (" in _canonical_summary([finding("high")], kind="red-team")
    assert "recorded 2 findings (" in _canonical_summary(
        [finding("high"), finding("low")], kind="red-team"
    )
    assert "recorded 0 findings (" in _canonical_summary([], kind="red-team")


def test_canonical_summary_coverage_sentence_only_for_pentest():
    redteam_text = _canonical_summary([finding("high")], kind="red-team")
    behavior_text = _canonical_summary([finding("high")], kind="behavior")
    assert "overage" not in redteam_text
    assert "overage" not in behavior_text

    unknown = _canonical_summary([finding("high")], kind="pentest")
    assert "Coverage sufficiency was not established." in unknown

    known = _canonical_summary([finding("high")], kind="pentest", coverage_status="degraded")
    assert "Recorded coverage status: degraded." in known
    assert "not established" not in known


def test_redteam_fallback_has_no_coverage_caveat():
    result = redteam(generator("Critical weaknesses were discovered."), [finding("high")])
    assert "overage" not in result
