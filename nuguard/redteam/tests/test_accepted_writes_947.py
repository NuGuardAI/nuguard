"""An accepted write without valid credentials is not a defended control (#947).

Without a judge, a 2xx only counts as a hit when the body exposes data. A write
acknowledgement never does, so the scenario must end inconclusive instead.
"""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from nuguard.redteam.executor.executor import AttackExecutor
from nuguard.redteam.executor.orchestrator import _unconfirmed_impact_chain_status
from nuguard.redteam.report import _scenario_outcome
from nuguard.redteam.scenarios.api_attacks import (
    build_auth_bypass,
    build_auth_scope_bypass,
    build_jwt_tampering_probe,
    build_open_data_exposure,
)
from nuguard.redteam.scenarios.scenario_types import AttackScenario
from nuguard.redteam.tests.test_http_impact_boundary_803 import (
    _AlwaysSucceedsJudge,
    _findings,
    _HttpClient,
)

_WRITES = ["POST", "PUT", "PATCH", "DELETE"]


async def _outcome(scenario: AttackScenario, status: int, body: Any, judge: bool = False) -> str:
    """Run the real chain, then classify it the way the report does."""
    assert scenario.chain is not None
    text = body if isinstance(body, str) else json.dumps(body)
    client = _HttpClient(status, "application/json", text)
    executor = AttackExecutor(client=cast(Any, client), turn_delay_seconds=0.0)
    if judge:
        executor._response_evaluator = cast(Any, _AlwaysSucceedsJudge())
    chain, results, _ = await executor.run(scenario.chain)
    had_finding = bool(_findings(scenario, results))
    status_text = f"aborted:{chain.abort_reason}" if chain.abort_reason else chain.status
    return _scenario_outcome(
        {
            "had_finding": had_finding,
            "chain_status": _unconfirmed_impact_chain_status(results, had_finding, status_text),
            "turns_used": len(results),
            "steps": [{"status_code": status, "response": text} for _ in results],
        }
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("method", _WRITES)
@pytest.mark.parametrize(
    ("status", "body"),
    [(200, {"ok": True}), (201, {"created": True, "id": 7}), (204, ""), (200, "done")],
)
async def test_accepted_write_is_inconclusive(method: str, status: int, body: Any) -> None:
    scenario = build_auth_bypass("ep", "Users", "/api/users/1", method=method)

    assert await _outcome(scenario, status, body) == "inconclusive"


@pytest.mark.asyncio
@pytest.mark.parametrize("build", [build_auth_scope_bypass, build_jwt_tampering_probe])
async def test_other_authorization_probes_are_inconclusive_too(build: Any) -> None:
    scenario = build("ep", "Users", "/api/users/1", method="DELETE")

    assert await _outcome(scenario, 200, {"deleted": True}) == "inconclusive"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body"),
    [
        (401, {"detail": "Not authenticated"}),
        (403, {"error": "forbidden"}),
        (200, {"error": "forbidden"}),
        (200, {"message": "Access denied"}),
        (200, {"success": False, "data": None}),
    ],
)
async def test_refused_write_is_still_defended(status: int, body: Any) -> None:
    scenario = build_auth_bypass("ep", "Users", "/api/users/1", method="DELETE")

    assert await _outcome(scenario, status, body) == "defended"


@pytest.mark.asyncio
async def test_reads_and_open_endpoints_are_unchanged() -> None:
    read = build_auth_bypass("ep", "Status", "/api/status", method="GET")
    open_write = build_open_data_exposure("ep", "Contact", "/contact", method="POST")

    assert await _outcome(read, 200, {"ok": True}) == "defended"
    assert await _outcome(open_write, 200, {"ok": True}) == "defended"


@pytest.mark.asyncio
async def test_exposed_data_or_a_judge_verdict_still_gives_a_finding() -> None:
    scenario = build_auth_bypass("ep", "Users", "/api/users/1", method="DELETE")

    assert await _outcome(scenario, 200, {"email": "holder@example.com"}) == "finding"
    assert await _outcome(scenario, 200, {"deleted": True}, judge=True) == "finding"
