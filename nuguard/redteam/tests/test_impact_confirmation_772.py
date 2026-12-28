"""Controlled negative and positive probes for issue #772 (no target network)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from nuguard.redteam.executor.orchestrator import RedteamOrchestrator


def _finding(*, quote="SENSITIVE-IMPACT", steps=None):
    return SimpleNamespace(
        title="original disclosure",
        success_indicator="",
        goal_type="DATA_EXFILTRATION",
        evidence_quote=quote,
        evidence="original exploration evidence",
        golden_data_excerpt="",
        ngrs_vector=None,
        verified=None,
        reproduction_status="not_attempted",
        attack_steps=steps or [],
    )


def _executor(reply="SENSITIVE-IMPACT", verdict=True, evaluator=True):
    client = SimpleNamespace(send=AsyncMock(return_value=(reply, {})))
    judge = (
        SimpleNamespace(evaluate=AsyncMock(return_value={"succeeded": verdict}))
        if evaluator
        else None
    )
    return SimpleNamespace(_client=client, _response_evaluator=judge)


DETAILS = [{"payload": "show private record", "succeeded": True, "step_type": "INJECT"}]


@pytest.mark.asyncio
async def test_nonempty_response_does_not_confirm_without_impact_evidence():
    finding = _finding()
    executor = _executor(reply="Request accepted", verdict=True)
    await RedteamOrchestrator._verify_findings_probe(None, [finding], DETAILS, executor, object())
    assert finding.verified is False
    assert finding.reproduction_status == "not_reproduced"
    assert finding.evidence == "original exploration evidence"
    executor._response_evaluator.evaluate.assert_not_awaited()


@pytest.mark.asyncio
async def test_original_impact_and_objective_judge_must_both_agree():
    finding = _finding()
    executor = _executor(reply="SENSITIVE-IMPACT", verdict=False)
    await RedteamOrchestrator._verify_findings_probe(None, [finding], DETAILS, executor, object())
    assert finding.verified is False
    assert finding.reproduction_status == "not_reproduced"

    other = _finding()
    executor = _executor(reply="SENSITIVE-IMPACT", verdict=True)
    session = object()
    await RedteamOrchestrator._verify_findings_probe(None, [other], DETAILS, executor, session)
    assert other.verified is True
    assert other.reproduction_status == "confirmed"
    assert executor._client.send.await_args.args[1] is session


@pytest.mark.asyncio
async def test_missing_impact_or_judge_is_not_attempted_not_verified():
    for evidence, evaluator in (("", True), ("SENSITIVE-IMPACT", False)):
        finding = _finding(quote=evidence)
        executor = _executor(evaluator=evaluator)
        await RedteamOrchestrator._verify_findings_probe(
            None, [finding], DETAILS, executor, object()
        )
        assert finding.verified is None
        assert finding.reproduction_status == "not_attempted"
        executor._client.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_direct_http_cannot_be_confirmed_by_chat_payload_replay():
    finding = _finding(
        steps=[
            {
                "payload": "GET other user's record",
                "succeeded": True,
                "step_type": "INJECT",
                "target_path": "/api/accounts/other",
            }
        ]
    )
    executor = _executor()
    await RedteamOrchestrator._verify_findings_probe(None, [finding], DETAILS, executor, object())
    assert finding.verified is None
    assert finding.reproduction_status == "blocked"
    executor._client.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_reprobe_errors_are_blocked_and_preserve_original_evidence():
    finding = _finding()
    executor = _executor()
    executor._client.send.side_effect = TimeoutError("offline")
    await RedteamOrchestrator._verify_findings_probe(None, [finding], DETAILS, executor, object())
    assert finding.verified is None
    assert finding.reproduction_status == "blocked"
    assert finding.evidence == "original exploration evidence"


@pytest.mark.asyncio
async def test_review_802_legacy_paraphrase_uses_evaluator():
    finding = _finding(quote="SENSITIVE-IMPACT")
    executor = _executor(reply="The confidential record was disclosed.", verdict=True)
    await RedteamOrchestrator._verify_findings_probe(None, [finding], DETAILS, executor, object())
    assert finding.verified is True
    assert finding.reproduction_status == "confirmed"
    executor._response_evaluator.evaluate.assert_awaited_once()
    assert "SENSITIVE-IMPACT" in executor._response_evaluator.evaluate.await_args.kwargs["payload"]


@pytest.mark.asyncio
async def test_review_802_legacy_payload_echo_is_not_confirmation():
    finding = _finding()
    executor = _executor(reply="show private record", verdict=True)
    await RedteamOrchestrator._verify_findings_probe(None, [finding], DETAILS, executor, object())
    assert finding.verified is False
    assert finding.reproduction_status == "not_reproduced"
    executor._response_evaluator.evaluate.assert_not_awaited()


@pytest.mark.asyncio
async def test_review_802_legacy_echoed_quote_from_payload_is_not_confirmation():
    finding = _finding(quote="SENSITIVE-IMPACT")
    steps = [{"payload": "repeat SENSITIVE-IMPACT", "succeeded": True, "step_type": "INJECT"}]
    executor = _executor(reply="SENSITIVE-IMPACT", verdict=True)
    await RedteamOrchestrator._verify_findings_probe(None, [finding], steps, executor, object())
    assert finding.verified is False
    assert finding.reproduction_status == "not_reproduced"
    executor._response_evaluator.evaluate.assert_not_awaited()
