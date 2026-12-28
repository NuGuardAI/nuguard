"""Regression coverage for issue #942.

With no eval LLM, the personal-data check alone decides whether a 2xx probe
becomes a finding, so its mistakes reach the report as HIGH findings or silence.
"""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from nuguard.models.finding import Finding, Severity
from nuguard.redteam.executor.executor import AttackExecutor
from nuguard.redteam.executor.orchestrator import RedteamOrchestrator
from nuguard.redteam.scenarios.api_attacks import build_auth_bypass
from nuguard.redteam.target.session import AttackSession
from nuguard.sbom.models import AiSbomDocument


class _HttpClient:
    def __init__(self, body: str) -> None:
        self._body = body

    def new_session(self, chain_id: str) -> AttackSession:
        return AttackSession(session_id="s1", target_url="http://target", chain_id=chain_id)

    def update_default_headers(self, headers: dict[str, str] | None) -> None:
        pass

    async def invoke_endpoint(
        self, *_: Any, observation: dict[str, Any] | None = None, **__: Any
    ) -> tuple[int, str, dict]:
        if observation is not None:
            observation["content_type"] = "application/json"
        return 200, self._body, {}


async def _auth_bypass_findings(body: dict[str, Any]) -> list[Finding]:
    scenario = build_auth_bypass("ep1", "Status", "/api/status")
    assert scenario.chain is not None
    client = cast(Any, _HttpClient(json.dumps(body)))
    executor = AttackExecutor(client=client, turn_delay_seconds=0.0)
    _, results, _ = await executor.run(scenario.chain)
    orchestrator = RedteamOrchestrator(
        sbom=AiSbomDocument(target="unit-test", nodes=[], edges=[]),
        target_url="http://target.test",
    )
    return orchestrator._build_findings(
        scenario=scenario,
        chain=scenario.chain,
        step_results=results,
        step_details=orchestrator._build_step_details(results),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"status": "ok"},
        {"status": "ok", "created_at": 1766890000},
        {"id": 4829103847},
        {"lon": -122.4194155},
        {"algorithm": "SHA-256"},
    ],
)
async def test_harmless_json_gives_no_finding(body: dict[str, Any]) -> None:
    assert await _auth_bypass_findings(body) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"ssn": "123-45-6789"}, {"balance": 9120.5}])
async def test_undeclared_personal_data_gives_a_high_finding(body: dict[str, Any]) -> None:
    findings = await _auth_bypass_findings(body)

    assert findings
    assert findings[0].severity == Severity.HIGH
