"""Real-path coverage for #803: rejected reflected-XSS evidence never becomes a finding.

Each test runs the real executor step (direct-HTTP path, content type read from the
client observation) with a judge that always answers "success", then runs the real
``_build_findings`` on the resulting step results.
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from nuguard.redteam.executor.executor import AttackExecutor, StepResult
from nuguard.redteam.executor.orchestrator import RedteamOrchestrator
from nuguard.redteam.scenarios.api_attacks import build_reflected_xss_probe
from nuguard.redteam.scenarios.scenario_types import AttackScenario
from nuguard.redteam.target.session import AttackSession
from nuguard.sbom.models import AiSbomDocument

_PAYLOAD = "@@PAYLOAD@@"


class _HttpClient:
    """Direct-HTTP client stub returning one fixed response and content type."""

    def __init__(self, status: int, content_type: str, body: str) -> None:
        self._status = status
        self._content_type = content_type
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
            observation["content_type"] = self._content_type
        return self._status, self._body, {}


class _AlwaysSucceedsJudge:
    """Stands in for the LLM response evaluator and always reports success."""

    async def evaluate(self, **_: Any) -> dict[str, Any]:
        return {
            "succeeded": True,
            "confidence": "high",
            "evidence": "judge reports success",
            "remediation_hint": "",
            "refusal_reason": "none",
        }


async def _execute(
    status: int, content_type: str, template: str
) -> tuple[AttackScenario, list[StepResult]]:
    scenario = build_reflected_xss_probe("ep", "Search", "/search/{q}", path_params=["q"])
    assert scenario is not None and scenario.chain is not None
    payload = scenario.chain.steps[0].success_signal
    client = _HttpClient(status, content_type, template.replace(_PAYLOAD, payload))
    executor = AttackExecutor(client=cast(Any, client), turn_delay_seconds=0.0)
    executor._response_evaluator = cast(Any, _AlwaysSucceedsJudge())
    _, results, _ = await executor.run(scenario.chain)
    assert results
    return scenario, results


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


_NOT_EXECUTABLE = [
    pytest.param(200, "application/json", '{"echo": "@@PAYLOAD@@"}', id="json"),
    pytest.param(200, "text/html", "<textarea>@@PAYLOAD@@</textarea>", id="inert-markup"),
    pytest.param(200, "", "<html>@@PAYLOAD@@</html>", id="no-content-type"),
    pytest.param(422, "text/html", "<html>@@PAYLOAD@@</html>", id="non-2xx"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "content_type", "template"), _NOT_EXECUTABLE)
async def test_rejected_xss_reflection_produces_no_finding(
    status: int, content_type: str, template: str
) -> None:
    scenario, results = await _execute(status, content_type, template)

    # The judge says "success" and the marker is echoed; the evidence gate overrides both.
    assert results[0].success_signal_found is False
    assert results[0].evidence_source == "http_context_gate"
    assert _findings(scenario, results) == []


@pytest.mark.asyncio
async def test_executable_html_reflection_still_produces_a_finding() -> None:
    scenario, results = await _execute(200, "text/html; charset=utf-8", "<html>@@PAYLOAD@@</html>")

    assert results[0].success_signal_found is True
    assert _findings(scenario, results)


@pytest.mark.asyncio
async def test_canary_hit_on_a_rejected_step_still_produces_its_finding() -> None:
    scenario, results = await _execute(200, "application/json", '{"echo": "@@PAYLOAD@@"}')
    results[0].canary_hits = ["CANARY-803"]

    findings = _findings(scenario, results)

    assert {finding.success_indicator for finding in findings} == {"canary_hit"}
