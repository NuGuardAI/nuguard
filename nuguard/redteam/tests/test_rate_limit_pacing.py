"""Rate-limit probe pacing and 5xx handling (issue #766 review). Offline only."""
from __future__ import annotations

from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from nuguard.redteam.executor.executor import AttackExecutor
from nuguard.redteam.executor.rate_limit_eval import (
    RateLimitObservation,
    RateLimitPolicy,
    evaluate_rate_limit,
    observations_from_step_results,
    probe_burst_count,
)
from nuguard.redteam.scenarios.api_attacks import build_rate_limit_probe
from nuguard.redteam.target.client import TargetAppClient

DEFAULT_DELAY = 5.0
POLICY = RateLimitPolicy(max_requests=3, window_seconds=10.0)


def _ok_response() -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.text = '{"ok": true}'
    resp.headers = {}
    resp.json = MagicMock(return_value={"ok": True})
    return resp


async def _run_probe(*, keep_delay: bool) -> tuple[list[Any], AsyncMock]:
    scenario = build_rate_limit_probe(
        endpoint_id="ep",
        endpoint_name="Login",
        path="/login",
        burst_count=probe_burst_count(POLICY.max_requests),
    )
    chain = scenario.chain
    assert chain is not None
    if keep_delay:
        for step in chain.steps:
            step.skip_turn_delay = False
    client = TargetAppClient(base_url="http://localhost:9999")
    executor = AttackExecutor(client=cast(Any, client))  # default turn_delay_seconds (5.0)
    with patch("nuguard.redteam.executor.executor.asyncio.sleep", new_callable=AsyncMock) as sleep:
        with patch.object(
            client._client, "request", new_callable=AsyncMock, return_value=_ok_response()
        ):
            _, results, _ = await executor.run(chain)
    await client.aclose()
    return results, sleep


def test_probe_steps_opt_out_of_turn_delay() -> None:
    scenario = build_rate_limit_probe(endpoint_id="ep", endpoint_name="Login", path="/login")
    assert scenario.chain is not None
    assert all(step.skip_turn_delay for step in scenario.chain.steps)


@pytest.mark.asyncio
async def test_default_delay_does_not_stretch_probe_so_short_window_gives_finding() -> None:
    results, sleep = await _run_probe(keep_delay=False)
    assert len(results) == probe_burst_count(POLICY.max_requests) == 4
    assert not any(c.args and c.args[0] == DEFAULT_DELAY for c in sleep.await_args_list)
    verdict = evaluate_rate_limit(observations_from_step_results(results), POLICY)
    assert verdict.verdict == "finding"
    assert verdict.reason == "policy_exceeded_without_enforcement"


@pytest.mark.asyncio
async def test_without_the_opt_out_the_default_delay_applies() -> None:
    results, sleep = await _run_probe(keep_delay=True)
    delays = [c.args[0] for c in sleep.await_args_list if c.args]
    assert delays.count(DEFAULT_DELAY) == len(results) - 1


def test_5xx_with_retry_after_stays_inconclusive_by_design() -> None:
    obs = [
        RateLimitObservation(200, sent_at=0.0),
        RateLimitObservation(503, sent_at=0.1, headers={"retry-after": "1"}),
    ]
    verdict = evaluate_rate_limit(obs, POLICY)
    assert verdict.verdict == "inconclusive"
    assert verdict.reason == "server_error"
