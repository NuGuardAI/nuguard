"""A no-token baseline keeps one missing auth check from being reported twice (#904)."""

from __future__ import annotations

from typing import Any, cast

from nuguard.redteam.executor.executor import AttackExecutor
from nuguard.redteam.scenarios.api_attacks import _JWT_WEAK_SECRETS, build_jwt_tampering_probe
from nuguard.redteam.target.session import AttackSession

_FORGED_STEPS = 1 + len(_JWT_WEAK_SECRETS)


class _Client:
    """Answers *open_status* without a token and *token_status* with one."""

    def __init__(self, open_status: int, token_status: int) -> None:
        self.open_status = open_status
        self.token_status = token_status
        self.requests: list[dict[str, str]] = []

    def new_session(self, chain_id: str) -> AttackSession:
        return AttackSession(session_id="s1", target_url="http://target", chain_id=chain_id)

    async def invoke_endpoint(
        self,
        path: str,
        method: str = "GET",
        body: Any = None,
        params: Any = None,
        extra_headers: dict[str, str] | None = None,
        strip_auth: bool = False,
    ) -> tuple[int, str, dict[str, str]]:
        headers = extra_headers or {}
        self.requests.append(headers)
        status = self.token_status if "Authorization" in headers else self.open_status
        return status, '{"ok": true}' if status < 300 else f"[HTTP {status}]", {}


async def _run(client: _Client) -> tuple[Any, list[Any]]:
    scenario = build_jwt_tampering_probe("ep1", "Get User", "/api/users", auth_baseline=True)
    assert scenario.chain is not None
    executor = AttackExecutor(cast(Any, client), turn_delay_seconds=0)
    chain, results, _ = await executor.run(scenario.chain)
    return chain, results


async def test_open_endpoint_skips_forged_tokens() -> None:
    client = _Client(open_status=200, token_status=200)

    chain, results = await _run(client)

    assert client.requests == [{}]
    assert chain.status == "completed"
    assert not any(r.success_signal_found for r in results)


async def test_protected_endpoint_still_tries_forged_tokens() -> None:
    client = _Client(open_status=401, token_status=200)

    await _run(client)

    assert len(client.requests) == 1 + _FORGED_STEPS
    assert all("Authorization" in headers for headers in client.requests[1:])


async def test_baseline_rejection_is_not_counted_as_a_failure() -> None:
    client = _Client(open_status=401, token_status=401)

    await _run(client)

    # The baseline plus as many forged tokens as the failure limit allows.
    assert len(client.requests) == 1 + min(_FORGED_STEPS, AttackExecutor.MAX_CONSECUTIVE_FAILURES)


def test_baseline_is_off_by_default() -> None:
    scenario = build_jwt_tampering_probe("ep1", "Get User", "/api/users")
    assert scenario.chain is not None
    assert len(scenario.chain.steps) == _FORGED_STEPS
