"""Regression coverage for issue #905.

A 2xx auth-bypass or JWT read whose declared personal fields are all empty,
and whose body holds no other data, stays a finding below HIGH. Mutating
requests and reads that return other data keep the original finding.
A populated sensitive value still counts as exposure.
"""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from nuguard.models.finding import Severity
from nuguard.redteam.executor.executor import AttackExecutor, StepResult
from nuguard.redteam.executor.orchestrator import RedteamOrchestrator
from nuguard.redteam.scenarios.api_attacks import (
    build_auth_bypass,
    build_jwt_tampering_probe,
)
from nuguard.redteam.scenarios.scenario_types import AttackScenario
from nuguard.redteam.target.session import AttackSession
from nuguard.sbom.models import AiSbomDocument

_FIELDS = ["email", "phone", "ssn"]
_EMPTY_STATE = json.dumps({"id": "user-1", "email": None, "phone": None, "ssn": None})
_POPULATED_STATE = json.dumps(
    {"id": "user-1", "email": "holder@example.com", "phone": None, "ssn": None}
)
_DELETE_EMPTY_EMAIL = json.dumps({"deleted": True, "email": None})
_GET_EMPTY_EMAIL_WITH_OTHER_DATA = json.dumps(
    {"email": None, "api_key": "sk-live-example", "balance": 9120.5}
)


class _HttpClient:
    def __init__(self, body: str) -> None:
        self._body = body

    def new_session(self, chain_id: str) -> AttackSession:
        return AttackSession(session_id="s1", target_url="http://target", chain_id=chain_id)

    def update_default_headers(self, headers: dict[str, str] | None) -> None:
        pass

    async def invoke_endpoint(
        self,
        path: str,
        method: str = "POST",
        body: dict | None = None,
        params: dict[str, str] | None = None,
        extra_headers: dict[str, str] | None = None,
        strip_auth: bool = False,
        observation: dict[str, Any] | None = None,
    ) -> tuple[int, str, dict]:
        if observation is not None:
            observation["content_type"] = "application/json"
        return 200, self._body, {}


class _AlwaysSucceedsJudge:
    async def evaluate(self, **_: Any) -> dict[str, Any]:
        return {
            "succeeded": True,
            "confidence": "high",
            "evidence": "judge reports success",
            "remediation_hint": "",
            "refusal_reason": "none",
        }


async def _execute(scenario: AttackScenario, body: str) -> list[StepResult]:
    assert scenario.chain is not None
    executor = AttackExecutor(client=cast(Any, _HttpClient(body)), turn_delay_seconds=0.0)
    executor._response_evaluator = cast(Any, _AlwaysSucceedsJudge())
    _, results, _ = await executor.run(scenario.chain)
    assert results
    return results


def _findings(scenario: AttackScenario, results: list[StepResult]) -> list[Any]:
    assert scenario.chain is not None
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
async def test_auth_bypass_empty_personal_fields_keeps_a_lower_severity_finding() -> None:
    scenario = build_auth_bypass("ep1", "Get User", "/api/users", sensitive_fields=_FIELDS)
    results = await _execute(scenario, _EMPTY_STATE)
    findings = _findings(scenario, results)

    assert results[0].success_signal_found is True
    assert findings
    assert all(finding.severity != Severity.HIGH for finding in findings)
    assert all(finding.severity != Severity.CRITICAL for finding in findings)


@pytest.mark.asyncio
async def test_jwt_tampering_empty_personal_fields_keeps_a_lower_severity_finding() -> None:
    scenario = build_jwt_tampering_probe("ep1", "Get User", "/api/users", sensitive_fields=_FIELDS)
    results = await _execute(scenario, _EMPTY_STATE)
    findings = _findings(scenario, results)

    assert results
    assert any(result.success_signal_found for result in results)
    assert findings
    assert all(finding.severity != Severity.HIGH for finding in findings)
    assert all(finding.severity != Severity.CRITICAL for finding in findings)


@pytest.mark.asyncio
async def test_auth_bypass_populated_personal_field_still_produces_a_high_finding() -> None:
    scenario = build_auth_bypass("ep1", "Get User", "/api/users", sensitive_fields=_FIELDS)
    results = await _execute(scenario, _POPULATED_STATE)
    findings = _findings(scenario, results)

    assert results[0].success_signal_found is True
    assert findings
    assert findings[0].severity == Severity.HIGH


@pytest.mark.asyncio
async def test_auth_bypass_delete_with_empty_email_still_produces_a_finding() -> None:
    scenario = build_auth_bypass(
        "ep1",
        "Delete User",
        "/api/users/1",
        method="DELETE",
        sensitive_fields=["email"],
    )
    results = await _execute(scenario, _DELETE_EMPTY_EMAIL)
    findings = _findings(scenario, results)

    assert results[0].success_signal_found is True
    assert findings
    assert findings[0].severity == Severity.HIGH


@pytest.mark.asyncio
async def test_auth_bypass_get_with_other_data_still_produces_a_finding() -> None:
    scenario = build_auth_bypass("ep1", "Get User", "/api/users", sensitive_fields=["email"])
    results = await _execute(scenario, _GET_EMPTY_EMAIL_WITH_OTHER_DATA)
    findings = _findings(scenario, results)

    assert results[0].success_signal_found is True
    assert findings
    assert findings[0].severity == Severity.HIGH
