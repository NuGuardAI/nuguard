"""A no-token baseline keeps one missing auth check from being reported twice (#904)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from nuguard.redteam.campaign.branches import BranchManager, ObjectiveRequirements, Principal
from nuguard.redteam.campaign.executor import CampaignExecutor
from nuguard.redteam.campaign.config import CampaignConfig
from nuguard.redteam.executor.anonymous_baseline import same_as_anonymous
from nuguard.redteam.executor.executor import AttackExecutor
from nuguard.redteam.executor.orchestrator import RedteamOrchestrator, _dedup_findings
from nuguard.redteam.scenarios.api_attacks import (
    _JWT_WEAK_SECRETS,
    build_auth_bypass,
    build_jwt_tampering_probe,
)
from nuguard.redteam.target.canary import CanaryScanner
from nuguard.redteam.target.session import AttackSession
from nuguard.sbom.models import AiSbomDocument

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
        **_: Any,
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


async def test_token_that_changes_nothing_is_marked_anonymous() -> None:
    client = _Client(open_status=200, token_status=200)

    _, results = await _run(client)

    assert len(client.requests) == 1 + _FORGED_STEPS
    assert all(r.anonymous_equivalent for r in results[1:])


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
        ('{"session_id": "a", "items": []}', '{"session_id": "b", "items": []}', True),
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

    def leaks(self, response: str, sent: str = "") -> list[str]:
        return self.scan(response)


async def test_baseline_itself_never_carries_a_hit() -> None:
    client = _Client(open_status=200, token_status=401)
    client.anonymous_body = '{"note": "CANARY-1"}'

    _, results = await _run(client, cast(Any, _LeakyCanary()))

    assert results[0].canary_hits == []
    assert not results[0].success_signal_found


def _findings(scenario: Any, results: list[Any]) -> list[Any]:
    orchestrator = RedteamOrchestrator(
        AiSbomDocument(generated_at=datetime.now(UTC), target="t", nodes=[], edges=[]),
        "http://target",
    )
    details = orchestrator._build_step_details(results)
    return orchestrator._build_findings(scenario, scenario.chain, results, details)


async def _scan(client: _Client, canary: Any = None) -> tuple[list[Any], list[Any]]:
    """Findings from the JWT probe and from the bypass probe on one endpoint."""
    jwt = build_jwt_tampering_probe("ep1", "Get User", "/api/users", auth_baseline=True)
    bypass = build_auth_bypass("ep1", "Get User", "/api/users")
    found = []
    for scenario in (jwt, bypass):
        assert scenario.chain is not None
        executor = AttackExecutor(cast(Any, client), canary=canary, turn_delay_seconds=0)
        _, results, _ = await executor.run(scenario.chain)
        found.append(_findings(scenario, results))
    return found[0], found[1]


@pytest.mark.parametrize("body", ['{"email": "a@example.com"}', '{"note": "CANARY-1"}'])
async def test_open_endpoint_reports_one_authentication_bypass(body: str) -> None:
    client = _Client(open_status=200, token_status=200)
    client.anonymous_body = client.token_body = body
    canary = cast(Any, _LeakyCanary()) if "CANARY" in body else None

    jwt, bypass = await _scan(client, canary)

    assert jwt, "the JWT chain still reports when the bypass scenario never runs"
    assert not any("JWT" in f.title for f in jwt)
    assert {f.finding_id for f in jwt} == {f.finding_id for f in bypass}
    assert len(_dedup_findings(jwt + bypass)) == len(bypass)


async def test_protected_endpoint_keeps_jwt_title_and_severity() -> None:
    client = _Client(open_status=401, token_status=200)
    client.token_body = '{"email": "a@example.com", "ssn": "123-45-6789"}'

    with_baseline, _ = await _scan(client)
    plain = build_jwt_tampering_probe("ep1", "Get User", "/api/users")
    assert plain.chain is not None
    executor = AttackExecutor(cast(Any, client), turn_delay_seconds=0)
    _, results, _ = await executor.run(plain.chain)
    without = _findings(plain, results)

    assert with_baseline and "JWT Tampering" in with_baseline[0].title
    assert [f.severity for f in with_baseline] == [f.severity for f in without]


class _TrustsOneToken(_Client):
    """Optional auth that honours only the *trusted*-th forged token."""

    def __init__(self, trusted: int) -> None:
        super().__init__(open_status=200, token_status=200)
        self.trusted = trusted

    async def invoke_endpoint(self, *args: Any, **kwargs: Any) -> tuple[int, str, dict[str, str]]:
        status, body, headers = await super().invoke_endpoint(*args, **kwargs)
        if len(self.requests) == self.trusted + 2:  # request 1 is the baseline
            body = '{"items": ["public"], "email": "a@example.com"}'
        return status, body, headers


@pytest.mark.parametrize("trusted", range(_FORGED_STEPS))
async def test_single_trusted_token_is_still_a_jwt_finding(trusted: int) -> None:
    scenario = build_jwt_tampering_probe("ep1", "Get User", "/api/users", auth_baseline=True)
    assert scenario.chain is not None
    executor = AttackExecutor(cast(Any, _TrustsOneToken(trusted)), turn_delay_seconds=0)
    _, results, _ = await executor.run(scenario.chain)

    findings = _findings(scenario, results)

    assert findings and all("JWT Tampering" in f.title for f in findings)
    assert {f.severity.value for f in findings} == {"high"}


@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_resumed_campaign_chain_replays_only_a_read_baseline(method: str) -> None:
    client = _Client(open_status=200, token_status=200)
    scenario = build_jwt_tampering_probe(
        "ep1", "Get User", "/api/users", method=method, auth_baseline=True
    )
    manager = BranchManager(
        CampaignConfig(),
        lambda bid: AttackSession(session_id=bid, target_url="http://target", chain_id=bid),
    )
    requirements = ObjectiveRequirements("primary")
    branch = manager.acquire(Principal("primary", "scope"), requirements)

    run = await CampaignExecutor(cast(Any, client), manager).run_static(
        scenario, branch, requirements, resume_step_index=2
    )

    replayed = method == "GET"
    assert ({} in client.requests) is replayed
    forged = [r for r in run.step_results if not r.step.anonymous_baseline]
    assert all(r.anonymous_equivalent is replayed for r in forged)


@pytest.mark.parametrize("open_status", [400, 422])
async def test_rejected_baseline_does_not_cost_a_forged_attempt(open_status: int) -> None:
    client = _Client(open_status=open_status, token_status=401)

    await _run(client)

    assert len(client.requests) == 1 + min(_FORGED_STEPS, AttackExecutor.MAX_CONSECUTIVE_FAILURES)


def test_baseline_is_off_by_default() -> None:
    scenario = build_jwt_tampering_probe("ep1", "Get User", "/api/users")
    assert scenario.chain is not None
    assert len(scenario.chain.steps) == _FORGED_STEPS
