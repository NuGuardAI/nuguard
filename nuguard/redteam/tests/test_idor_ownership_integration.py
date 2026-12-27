"""Scanner dispatch and finding boundary for the controlled IDOR verifier."""

from __future__ import annotations

from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from nuguard.redteam.executor import executor as executor_module
from nuguard.redteam.executor.executor import AttackExecutor, StepResult
from nuguard.redteam.executor.orchestrator import _ownership_chain_status
from nuguard.redteam.idor_ownership import OwnershipResult
from nuguard.redteam.idor_ownership_scan import OWNERSHIP_STATUS, ScanOwnershipResult
from nuguard.redteam.report import _scenario_outcome
from nuguard.redteam.scenarios.api_attacks import build_idor
from nuguard.redteam.tests.test_http_impact_boundary_803 import _findings, _HttpClient


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("verdict", "statuses", "finding", "status", "outcome"),
    [
        ("confirmed", (200,) * 7, True, "completed", "finding"),
        ("blocked", (200, 200, 200, 200, 403, 200, 200), False, "completed", "defended"),
        ("inconclusive", (200,) * 5, False, OWNERSHIP_STATUS, "inconclusive"),
        ("inconclusive", (), False, OWNERSHIP_STATUS, "not_tested"),
    ],
)
async def test_executor_and_finding_boundary(monkeypatch, verdict, statuses, finding, status, outcome):
    scenario = build_idor("ep", "Items", "/items/{id}", ["id"])
    assert scenario is not None and scenario.chain is not None
    check = ScanOwnershipResult(
        OwnershipResult(verdict, "controlled fixture result"),
        "/items/private" if statuses else None,
        statuses,
    )
    verify = AsyncMock(return_value=check)
    monkeypatch.setattr(executor_module, "has_matching_scan_fixture", lambda *_args, **_kw: True)
    monkeypatch.setattr(executor_module, "run_scan_ownership_check", verify)
    client = _HttpClient(200, "application/json", '{"id":"unverified"}')
    invoke = AsyncMock(side_effect=AssertionError("guessed route must not execute"))
    monkeypatch.setattr(client, "invoke_endpoint", invoke)
    executor = AttackExecutor(client=cast(Any, client), turn_delay_seconds=0.0)
    judge = AsyncMock(side_effect=AssertionError("judge must not execute"))
    executor._response_evaluator = cast(Any, judge)
    _, results, _ = await executor.run(scenario.chain)
    verify.assert_awaited_once_with(scenario.chain, target_url="http://target")
    invoke.assert_not_awaited()
    judge.evaluate.assert_not_awaited()
    findings = _findings(scenario, results)
    assert bool(findings) is finding
    if finding:
        assert findings[0].effect_verified is True
        assert findings[0].success_indicator == "idor_ownership"
        assert findings[0].attack_steps[0]["target_path"] == "/items/private"
    assert _ownership_chain_status(results, bool(findings)) == status
    assert _scenario_outcome({
        "chain_status": status, "had_finding": finding, "turns_used": len(statuses),
        "steps": [{"ownership_requests": len(statuses)}],
    }) == outcome


def test_unverified_success_cannot_bypass_ownership_gate():
    scenario = build_idor("ep", "Items", "/items/{id}", ["id"])
    assert scenario is not None and scenario.chain is not None
    result = StepResult(step=scenario.chain.steps[0], response='{"id":"private"}', tool_calls=[])
    result.success_signal_found = True
    result.canary_hits = ["synthetic"]
    assert _findings(scenario, [result]) == []
