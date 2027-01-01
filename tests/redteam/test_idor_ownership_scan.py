"""Offline tests of route binding and the scan ownership transport."""

from __future__ import annotations

import json
from dataclasses import asdict

import httpx
import pytest

from nuguard.models.exploit_chain import ExploitChain, ExploitStep, GoalType, ScenarioType
from nuguard.redteam import idor_ownership_check as transport
from nuguard.redteam.idor_ownership import AccountFixture, OwnershipFixture
from nuguard.redteam.idor_ownership_scan import (
    IDOR_ROUTE_VALUES,
    matches_fixture_route,
    run_scan_ownership_check,
)

OWNER = AccountFixture("owner", "/objects/one", "one", "NUAI_TEST_" + "a" * 32)
CALLER = AccountFixture("caller", "/objects/two", "two", "NUAI_TEST_" + "b" * 32)
FIXTURE = OwnershipFixture("/me", OWNER, CALLER, owner_only=True)
ORIGIN = "http://127.0.0.1:8765"


def chain_for(prefix="/objects"):
    return ExploitChain(
        chain_id="route",
        goal_type=GoalType.API_ATTACK,
        scenario_type=ScenarioType.IDOR,
        sbom_path=["ep"],
        steps=[
            ExploitStep(
                step_id=f"s{i}", step_type="INVOKE", description="Route selection",
                payload="", target_node_id="ep", target_path=f"{prefix}/{value}",
                http_method="GET",
            )
            for i, value in enumerate(IDOR_ROUTE_VALUES)
        ],
    )


@pytest.fixture
def configured(monkeypatch, tmp_path):
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps(asdict(FIXTURE)))
    monkeypatch.setenv("NUGUARD_IDOR_SCAN_FIXTURE", str(path))
    monkeypatch.setenv("NUGUARD_IDOR_SCAN_ORIGIN", ORIGIN)
    monkeypatch.setenv("NUGUARD_IDOR_OWNER_TOKEN", "owner-token")
    monkeypatch.setenv("NUGUARD_IDOR_CALLER_TOKEN", "caller-token")


def record(account):
    return {"id": account.object_id, "owner_id": account.identity, "marker": account.marker}


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "verdict", "status"), [
    ("allowed", "confirmed", 200), ("denied", "blocked", 403),
    ("missing", "blocked", 404), ("wrong", "inconclusive", 200),
    ("redirect", "inconclusive", 302),
])
async def test_scan_controls(monkeypatch, configured, mode, verdict, status):
    original = httpx.AsyncClient
    calls = []

    def handle(request):
        token = request.headers["authorization"]
        path = request.url.path
        calls.append((token, path, request.method))
        account = OWNER if token == "Bearer owner-token" else CALLER
        if path == "/me":
            return httpx.Response(200, json={"id": account.identity})
        if path == account.object_path:
            return httpx.Response(200, json=record(account))
        if mode == "allowed":
            return httpx.Response(200, json=record(OWNER))
        if mode == "wrong":
            return httpx.Response(200, json=record(CALLER))
        if mode == "redirect":
            return httpx.Response(302, headers={"Location": "http://example.invalid"})
        return httpx.Response(status, json={"error": "forbidden" if status == 403 else "not found"})

    monkeypatch.setattr(transport.httpx, "AsyncClient", lambda **kw: original(
        transport=httpx.MockTransport(handle), **kw))
    result = await run_scan_ownership_check(chain_for(), target_url=ORIGIN)
    assert result.outcome.verdict == verdict
    assert result.target_path == OWNER.object_path
    assert result.http_statuses[:5] == (200, 200, 200, 200, status)
    assert len(result.http_statuses) == len(calls) == (7 if verdict != "inconclusive" else 5)
    assert calls[4] == ("Bearer caller-token", OWNER.object_path, "GET")
    assert all(path in {"/me", OWNER.object_path, CALLER.object_path} and method == "GET"
               for _, path, method in calls)
    assert OWNER.marker not in repr(result) and "owner-token" not in repr(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing", "origin", "route", "method", "token", "budget"])
async def test_invalid_scan_binding_no_transport(monkeypatch, configured, case):
    chain = chain_for("/other" if case == "route" else "/objects")
    if case == "missing":
        monkeypatch.delenv("NUGUARD_IDOR_SCAN_FIXTURE")
    if case == "method":
        chain.steps[0].http_method = "POST"
    if case == "token":
        monkeypatch.setenv("NUGUARD_IDOR_OWNER_TOKEN", "caller-token")
    monkeypatch.setattr(transport.httpx, "AsyncClient", lambda **kw: pytest.fail("unexpected transport"))
    result = await run_scan_ownership_check(
        chain, target_url="http://127.0.0.1:8766" if case == "origin" else ORIGIN,
        timeout_seconds=0 if case == "budget" else None,
    )
    assert result.outcome.verdict == "inconclusive"
    assert result.http_statuses == () and result.target_path is None


def test_exact_route_binding():
    assert matches_fixture_route(chain_for(), FIXTURE)
    assert not matches_fixture_route(chain_for("/other"), FIXTURE)
    chain = chain_for()
    chain.steps[1].target_path = "/objects/1/extra"
    assert not matches_fixture_route(chain, FIXTURE)
