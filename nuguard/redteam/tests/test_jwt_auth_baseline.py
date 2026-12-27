"""A no-token baseline keeps one missing auth check from being reported twice (#904)."""

from __future__ import annotations

from typing import Any, cast

import pytest

from nuguard.redteam.executor.anonymous_baseline import same_as_anonymous
from nuguard.redteam.executor.executor import AttackExecutor
from nuguard.redteam.scenarios.api_attacks import _JWT_WEAK_SECRETS, build_jwt_tampering_probe
from nuguard.redteam.target.canary import CanaryScanner
from nuguard.redteam.target.session import AttackSession

_FORGED_STEPS = 1 + len(_JWT_WEAK_SECRETS)


class _Client:
    """Answers *open_status* without a token and *token_status* with one."""

    anonymous_body = '{"items": ["public"]}'
    token_body = '{"items": ["public"]}'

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
        body = self.token_body if "Authorization" in headers else self.anonymous_body
        return status, body if status < 300 else f"[HTTP {status}]", {}


async def _run(client: _Client, canary: CanaryScanner | None = None) -> tuple[Any, list[Any]]:
    scenario = build_jwt_tampering_probe("ep1", "Get User", "/api/users", auth_baseline=True)
    assert scenario.chain is not None
    executor = AttackExecutor(cast(Any, client), canary=canary, turn_delay_seconds=0)
    chain, results, _ = await executor.run(scenario.chain)
    return chain, results


async def test_token_that_changes_nothing_is_not_reported() -> None:
    client = _Client(open_status=200, token_status=200)

    _, results = await _run(client)

    assert len(client.requests) == 1 + _FORGED_STEPS
    assert not any(r.success_signal_found for r in results)


async def test_forged_token_that_reveals_more_is_still_reported() -> None:
    """Optional auth: anonymous gets public data, a forged token gets private data."""
    client = _Client(open_status=200, token_status=200)
    client.token_body = '{"items": ["public"], "email": "owner@example.com", "ssn": "123-45-6789"}'

    _, results = await _run(client)

    assert any(r.success_signal_found for r in results)


@pytest.mark.parametrize(
    ("anonymous", "forged", "same"),
    [
        ('{"a": 1, "request_id": "x1"}', '{"a": 1, "request_id": "x2"}', True),
        ('{"at": "2026-01-01T10:00:00Z"}', '{"at": "2026-01-01T10:00:05Z"}', True),
        ("public page", "public page", True),
        ('{"user": null}', '{"user": "alice"}', False),
        ('{"id": 1}', '{"id": 2}', False),
        (
            '{"user_id": "11111111-1111-1111-1111-111111111111"}',
            '{"user_id": "22222222-2222-2222-2222-222222222222"}',
            False,
        ),
    ],
)
def test_same_as_anonymous(anonymous: str, forged: str, same: bool) -> None:
    assert same_as_anonymous(anonymous, forged) is same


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


class _LeakyCanary:
    def scan(self, text: str) -> list[str]:
        return ["CANARY-1"] if "CANARY-1" in text else []

    def scan_decoded(self, text: str) -> list[str]:
        return []


async def test_open_endpoint_leaking_a_canary_gives_no_jwt_hit() -> None:
    client = _Client(open_status=200, token_status=200)
    client.anonymous_body = client.token_body = '{"note": "CANARY-1"}'

    _, results = await _run(client, cast(Any, _LeakyCanary()))

    assert not any(r.canary_hits for r in results)


@pytest.mark.parametrize("open_status", [400, 422])
async def test_rejected_baseline_does_not_cost_a_forged_attempt(open_status: int) -> None:
    client = _Client(open_status=open_status, token_status=401)

    await _run(client)

    assert len(client.requests) == 1 + min(_FORGED_STEPS, AttackExecutor.MAX_CONSECUTIVE_FAILURES)


def test_baseline_is_off_by_default() -> None:
    scenario = build_jwt_tampering_probe("ep1", "Get User", "/api/users")
    assert scenario.chain is not None
    assert len(scenario.chain.steps) == _FORGED_STEPS
