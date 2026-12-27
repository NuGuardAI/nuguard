"""Regression coverage for issue #918: opt-in ownership and default probes."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from nuguard.redteam.campaign import orchestrator as campaign_module
from nuguard.redteam.campaign.orchestrator import CampaignOrchestrator
from nuguard.redteam.campaign.scheduler import BudgetTracker
from nuguard.redteam.campaign.transport import Principal
from nuguard.redteam.executor.executor import AttackExecutor
from nuguard.redteam.executor.orchestrator import (
    ScenarioRecord,
    _next_unavailable_streak,
    _ownership_chain_status,
)
from nuguard.redteam.idor_ownership import OwnershipResult
from nuguard.redteam.idor_ownership_scan import (
    MAX_OWNERSHIP_REQUESTS,
    OWNERSHIP_STATUS,
    ScanOwnershipResult,
    has_matching_scan_fixture,
)
from nuguard.redteam.report import _scenario_outcome
from nuguard.redteam.scenarios.api_attacks import build_idor
from nuguard.redteam.tests.test_http_impact_boundary_803 import _findings, _HttpClient


@pytest.mark.asyncio
@pytest.mark.parametrize("body", ['{"id": 7, "secret": "synthetic"}', '{"error": "forbidden"}'])
async def test_unmatched_scan_sends_actual_probes_without_confirming(monkeypatch, body: str) -> None:
    for key in (
        "NUGUARD_IDOR_SCAN_FIXTURE", "NUGUARD_IDOR_SCAN_ORIGIN",
        "NUGUARD_IDOR_OWNER_TOKEN", "NUGUARD_IDOR_CALLER_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)
    scenario = build_idor("ep", "Items", "/items/{id}", ["id"])
    assert scenario is not None and scenario.chain is not None
    client = _HttpClient(200, "application/json", body)
    send = AsyncMock(wraps=client.invoke_endpoint)
    monkeypatch.setattr(client, "invoke_endpoint", send)
    executor = AttackExecutor(client=cast(Any, client), turn_delay_seconds=0)
    _, steps, _ = await executor.run(scenario.chain)
    assert send.await_count == 2
    assert len(steps) == 2
    assert all(step.ownership_check is None for step in steps)
    assert _findings(scenario, steps) == []
    assert _ownership_chain_status(steps, False) is None
    assert _scenario_outcome({
        "chain_status": OWNERSHIP_STATUS, "had_finding": False,
        "turns_used": len(steps), "steps": [{}, {}],
    }) == "inconclusive"


def test_invalid_or_absent_fixture_does_not_replace_ordinary_transport(monkeypatch) -> None:
    scenario = build_idor("ep", "Items", "/items/{id}", ["id"])
    assert scenario is not None and scenario.chain is not None
    monkeypatch.delenv("NUGUARD_IDOR_SCAN_FIXTURE", raising=False)
    assert not has_matching_scan_fixture(scenario.chain, target_url="https://app.example.test")
    monkeypatch.setenv("NUGUARD_IDOR_SCAN_FIXTURE", "/tmp/nonexistent-918.json")
    monkeypatch.setenv("NUGUARD_IDOR_SCAN_ORIGIN", "http://127.0.0.1:8765")
    monkeypatch.setenv("NUGUARD_IDOR_OWNER_TOKEN", "dummy-one")
    monkeypatch.setenv("NUGUARD_IDOR_CALLER_TOKEN", "dummy-two")
    assert not has_matching_scan_fixture(scenario.chain, target_url="https://app.example.test")
    assert not has_matching_scan_fixture(scenario.chain, target_url="http://127.0.0.1:8765")


def test_campaign_budget_uses_two_probes_unless_fixture_matches(monkeypatch) -> None:
    scenario = build_idor("ep", "Items", "/items/{id}", ["id"])
    assert scenario is not None and scenario.chain is not None
    obj = object.__new__(CampaignOrchestrator)
    obj._target_url = "http://127.0.0.1:8765"
    obj._catalog = ()
    principal = Principal.anonymous()
    monkeypatch.setattr(campaign_module, "has_matching_scan_fixture", lambda *_a, **_kw: False)
    ordinary = obj._objective(scenario, 0, principal)
    assert ordinary.est_requests == len(scenario.chain.steps) == 2
    monkeypatch.setattr(campaign_module, "has_matching_scan_fixture", lambda *_a, **_kw: True)
    controlled = obj._objective(scenario, 0, principal)
    assert controlled.est_requests == MAX_OWNERSHIP_REQUESTS


@pytest.mark.asyncio
async def test_campaign_configured_check_dispatch_and_transport(monkeypatch) -> None:
    scenario = build_idor("ep", "Items", "/items/{id}", ["id"])
    assert scenario is not None and scenario.chain is not None
    obj = object.__new__(CampaignOrchestrator)
    obj._target_url = "http://127.0.0.1:8765"
    obj._scenario_timeout = 0
    obj._campaign_runtime = {"budget": BudgetTracker()}
    obj._node_name = {}
    monkeypatch.setattr(obj, "_stamp_findings", lambda _findings, _objective: None)
    result = ScanOwnershipResult(
        OwnershipResult("blocked", "cross-account access denied"),
        "/items/private", (200, 200, 200, 200, 403, 200, 200),
    )
    verify = AsyncMock(return_value=result)
    monkeypatch.setattr(campaign_module, "run_scan_ownership_check", verify)
    monkeypatch.setattr(campaign_module, "has_matching_scan_fixture", lambda *_a, **_kw: True)
    objective = SimpleNamespace(scenario=scenario)
    monkeypatch.setattr(obj, "_build_findings", lambda *_a, **_kw: [])
    routed = await obj._run_objective(cast(Any, objective), cast(Any, None),
                                      cast(Any, None), cast(Any, None),
                                      cast(Any, None), cast(Any, None))
    assert routed[1].turns_used == 7
    assert routed[1].chain_status == "completed"
    assert routed[1].http_4xx == 1
    verify.assert_awaited_once()
    assert routed[0] == []


def test_zero_request_scenarios_do_not_clear_dead_target_streak() -> None:
    base: Any = dict(title="probe", goal_type="API_ATTACK", scenario_type="IDOR",
                description="", impact_score=0, affected="", chain_status="completed",
                had_finding=False)
    assert _next_unavailable_streak(2, ScenarioRecord(**base, turns_used=0)) == 2
    assert _next_unavailable_streak(2, ScenarioRecord(**base, turns_used=2)) == 0


@pytest.mark.asyncio
async def test_campaign_does_not_replay_controlled_idor(monkeypatch) -> None:
    scenario = build_idor("ep", "Items", "/items/{id}", ["id"])
    assert scenario is not None
    obj = object.__new__(CampaignOrchestrator)
    obj._campaign_cfg = MagicMock()
    confirm = MagicMock()
    monkeypatch.setattr(campaign_module, "ConfirmationRunner", confirm)
    objective = SimpleNamespace(scenario=scenario)
    run = SimpleNamespace(catalog_id="idor")
    out = await obj._confirm_findings(cast(Any, [(objective, [object()], run)]),
                                       cast(Any, None), cast(Any, None),
                                       cast(Any, None), cast(Any, None),
                                       BudgetTracker(), cast(Any, [run]))
    assert out == []
    confirm.return_value.confirm.assert_not_called()
