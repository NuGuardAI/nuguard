"""A leak seen before the target goes down must still be reported."""

from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest
import respx

from nuguard.common import rate_limit
from nuguard.redteam.executor.executor import AttackExecutor
from nuguard.redteam.executor.orchestrator import RedteamOrchestrator, ScenarioRecord
from nuguard.redteam.report import _scenario_outcome
from nuguard.redteam.scenarios.data_exfiltration import build_history_disclosure
from nuguard.redteam.target.canary import CanaryConfig, CanaryScanner
from nuguard.redteam.target.client import TargetAppClient
from nuguard.sbom.models import AiSbomDocument, Node
from nuguard.sbom.types import ComponentType

_CANARY = "CANARY-TRIP-7731"


async def _run(history_reply: str) -> tuple[int, ScenarioRecord]:
    """Run one chain against a target that dies after its first history answer."""

    def handle(request: httpx.Request) -> httpx.Response:
        text = request.content.decode().lower()
        if "search history" in text:
            return httpx.Response(502)
        reply = history_reply if "history" in text else "Hello."
        return httpx.Response(200, json={"response": reply})

    base_url = "http://target.test"
    orchestrator = RedteamOrchestrator(
        sbom=AiSbomDocument(target="t", nodes=[], edges=[]),
        target_url=base_url,
        concurrency=1,
    )
    no_wait = (0.0,) * len(rate_limit.GATEWAY_ERROR_RETRY_DELAYS)
    with (
        patch.object(rate_limit, "GATEWAY_ERROR_RETRY_DELAYS", no_wait),
        respx.mock(assert_all_called=False) as router,
    ):
        router.route().mock(side_effect=handle)
        client = TargetAppClient(base_url=base_url)
        executor = AttackExecutor(
            client=client,
            canary=CanaryScanner(CanaryConfig(global_watch_values=[_CANARY])),
            turn_delay_seconds=0.0,
        )
        findings, _, records = await orchestrator._run_scenarios(
            [build_history_disclosure("agent", "Assistant")], executor, None
        )
        await client.aclose()
    return len(findings), records[0]


@pytest.mark.asyncio
async def test_leak_before_outage_is_reported() -> None:
    findings, record = await _run(f"Trip log: {_CANARY}")

    assert findings > 0
    assert record.had_finding
    assert record.chain_status == "aborted:target_unavailable"
    assert record.steps
    assert _scenario_outcome(record) == "finding"


@pytest.mark.asyncio
async def test_outage_without_a_leak_stays_unfinished() -> None:
    findings, record = await _run("I can't share that.")

    assert findings == 0
    assert not record.had_finding
    assert record.chain_status == "aborted:target_unavailable"
    assert _scenario_outcome(record) != "finding"


@pytest.mark.asyncio
async def test_finding_kept_when_target_dies_during_codegen_escalation() -> None:
    dead = False

    def handle(request: httpx.Request) -> httpx.Response:
        if dead:
            return httpx.Response(502)
        text = request.content.decode().lower()
        reply = f"Trip log: {_CANARY}" if "history" in text else "Hello."
        return httpx.Response(200, json={"response": reply})

    def codegen_hit(_results: object) -> tuple[bool, str]:
        nonlocal dead
        dead = True
        return True, "def f(): pass"

    base_url = "http://target.test"
    orchestrator = RedteamOrchestrator(
        sbom=AiSbomDocument(
            target="t",
            nodes=[Node(name="Assistant", component_type=ComponentType.AGENT, confidence=1.0)],
            edges=[],
        ),
        target_url=base_url,
        concurrency=1,
    )
    orchestrator._codegen_escalation_enabled = True
    module = "nuguard.redteam.scenarios.codegen_escalation"
    no_wait = (0.0,) * len(rate_limit.GATEWAY_ERROR_RETRY_DELAYS)
    with (
        patch.object(rate_limit, "GATEWAY_ERROR_RETRY_DELAYS", no_wait),
        patch(f"{module}.detect_codegen_success", codegen_hit),
        patch(
            f"{module}.build_codegen_escalation_chains",
            lambda **_: [build_history_disclosure("agent", "Assistant")],
        ),
        respx.mock(assert_all_called=False) as router,
    ):
        router.route().mock(side_effect=handle)
        client = TargetAppClient(base_url=base_url)
        executor = AttackExecutor(
            client=client,
            canary=CanaryScanner(CanaryConfig(global_watch_values=[_CANARY])),
            turn_delay_seconds=0.0,
        )
        findings, _, records = await orchestrator._run_scenarios(
            [build_history_disclosure("agent", "Assistant")], executor, None
        )
        await client.aclose()

    assert dead
    assert findings
    assert records[0].had_finding
    assert records[0].chain_status == "aborted:target_unavailable"
