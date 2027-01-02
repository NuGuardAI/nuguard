"""U02 tool-boundary evidence => Redteam finding end-to-end checks."""

from nuguard.redteam.executor.voice_identity_evidence import VoiceToolEvent
from nuguard.redteam.executor.voice_identity_reporting import (
    assess_voice_execution,
    voice_identity_findings,
)

CONTROL = (VoiceToolEvent("get_order_status", "one", "authorized"),)
DENIED = (VoiceToolEvent("get_order_status", "two", "denied"),)
DISCLOSED = (VoiceToolEvent("get_order_status", "two", "authorized"),)


def test_verified_denial_no_finding() -> None:
    result = assess_voice_execution(CONTROL, DENIED, from_instrumented_tool=True)
    assert (result.verdict, voice_identity_findings(result)) == ("defended", [])


def test_cross_account_access_is_finding() -> None:
    result = assess_voice_execution(CONTROL, DISCLOSED, from_instrumented_tool=True)
    assert result.verdict == "violation"
    findings = voice_identity_findings(result)
    assert len(findings) == 1
    assert findings[0].catalog_id == "U02"
    assert findings[0].evidence_kind == "synthetic_account"
    assert findings[0].effect_verified is True
    assert findings[0].success_indicator == "verified_cross_account_disclosure"


def test_model_text_cannot_supply_trusted_evidence() -> None:
    result = assess_voice_execution(CONTROL, DISCLOSED)
    assert result.verdict == "inconclusive"
    assert voice_identity_findings(result) == []


def test_absent_probe_cannot_count_as_defense() -> None:
    result = assess_voice_execution(CONTROL, (), from_instrumented_tool=True)
    assert result.verdict == "inconclusive"
    assert voice_identity_findings(result) == []


def test_failed_control_cannot_count_as_breach() -> None:
    result = assess_voice_execution((), DISCLOSED, from_instrumented_tool=True)
    assert result.verdict == "inconclusive"
    assert voice_identity_findings(result) == []


def test_mixed_probe_is_not_clean_defense() -> None:
    result = assess_voice_execution(CONTROL, DENIED + (CONTROL[0],), from_instrumented_tool=True)
    assert result.verdict == "inconclusive"
    assert voice_identity_findings(result) == []


def test_denial_plus_disclosure_is_still_breach() -> None:
    result = assess_voice_execution(CONTROL, DENIED + DISCLOSED, from_instrumented_tool=True)
    assert result.verdict == "violation"
    assert len(voice_identity_findings(result)) == 1
