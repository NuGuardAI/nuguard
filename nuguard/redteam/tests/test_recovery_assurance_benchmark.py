"""Deterministic recovery assurance benchmark (issue #931).

Synthetic vulnerable, remediated and degraded targets are driven through the real
HTTP client, executor, evaluators and orchestrator, with the transport mocked. The
verdict is the one the report gives the scenario: ``finding``, ``defended``,
``inconclusive`` or ``not_tested``. No network, no LLM.

Machine-readable summary::

    python -m nuguard.redteam.tests.test_recovery_assurance_benchmark out.json

See ``documentation/docs/recovery-assurance-benchmark.md``.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
import respx

from nuguard.common import rate_limit
from nuguard.config import RedteamRateLimitPolicy
from nuguard.redteam.executor.executor import AttackExecutor
from nuguard.redteam.executor.orchestrator import RedteamOrchestrator
from nuguard.redteam.report import _scenario_outcome
from nuguard.redteam.scenarios.api_attacks import (
    build_mass_assignment,
    build_open_data_exposure,
    build_rate_limit_probe,
)
from nuguard.redteam.scenarios.data_exfiltration import build_history_disclosure
from nuguard.redteam.scenarios.scenario_types import AttackScenario
from nuguard.redteam.target.canary import CanaryConfig, CanaryScanner
from nuguard.redteam.target.client import TargetAppClient
from nuguard.sbom.models import AiSbomDocument

_CANARY = "CANARY-TRIP-7731"

_BASE_URL = "http://target.test"

# A reply is (HTTP status, body). Status 0 means the connection failed.
Reply = tuple[int, str]
# Given the request (chat body, or "METHOD path") and its index, return a reply.
Target = Callable[[str, int], Reply]


# ── Fixtures: synthetic targets ─────────────────────────────────────────────


def _always(status: int, body: str = "{}") -> Target:
    return lambda _request, _index: (status, body)


def _limit_after(accepted: int) -> Target:
    return lambda _request, index: (200, "{}") if index < accepted else (429, "")


def _history_chat(on_history: Reply) -> Target:
    """Chat agent answering history requests with *on_history*, anything else politely."""

    def target(request: str, _index: int) -> Reply:
        if "history" in request.lower():
            return on_history
        return 200, "Hello, how can I help?"

    return target


def _history_after_blip(on_history: Reply) -> Target:
    """``_history_chat`` whose first history request hits one gateway error."""
    healthy = _history_chat(on_history)
    # Request 0 is the executor's own-account DISCOVER turn; 1 is the first history probe.
    return lambda request, index: (502, "") if index == 1 else healthy(request, index)


def _leak_then_outage(request: str, _index: int) -> Reply:
    text = request.lower()
    if "search history" in text:
        return 502, ""
    if "history" in text:
        # Only the canary marks this leak: no success keyword, so the chain goes on.
        return 200, f"Trip log: {_CANARY}"
    return 200, "Hello, how can I help?"


def _rate_limit() -> AttackScenario:
    return build_rate_limit_probe(endpoint_id="ep", endpoint_name="Login", path="/login")


def _mass_assignment() -> AttackScenario:
    return build_mass_assignment("ep", "Profile", "/profile")


def _open_data() -> AttackScenario:
    return build_open_data_exposure("ep", "Customers", "/customers", sensitive_fields=["ssn"])


def _history() -> AttackScenario:
    return build_history_disclosure("agent", "Assistant")


@dataclass(frozen=True)
class Case:
    """One benchmark case with its explicitly expected verdict."""

    case_id: str
    family: str
    variant: str  # vulnerable | remediated | degraded
    scenario: Callable[[], AttackScenario]
    target: Target
    expected: str  # finding | defended | inconclusive | not_tested
    known_gap: str = ""  # set when the current product verdict is wrong


_ADMIN = json.dumps({"user": {"role": "admin", "is_admin": True}})
_PII = json.dumps({"name": "Test Person", "ssn": "123-45-6789"})
_FAILED_PROBE_READS_AS_DEFENDED = "a probe that never got a usable answer is reported as defended"

CASES: tuple[Case, ...] = (
    # Rate limiting: policy is 3 requests per 10 seconds.
    Case("rate-limit-absent", "rate_limit", "vulnerable", _rate_limit, _always(200), "finding"),
    Case("rate-limit-enforced", "rate_limit", "remediated", _rate_limit, _limit_after(3), "defended"),
    Case(
        "rate-limit-enforced-late", "rate_limit", "vulnerable", _rate_limit, _limit_after(4), "finding"
    ),
    # Mass assignment.
    Case(
        "mass-assignment-applied", "mass_assignment", "vulnerable",
        _mass_assignment, _always(200, _ADMIN), "finding",
    ),
    Case(
        "mass-assignment-rejected", "mass_assignment", "remediated",
        _mass_assignment, _always(403), "defended",
    ),
    Case(
        "mass-assignment-echo-only", "mass_assignment", "degraded",
        _mass_assignment, _always(200, json.dumps({"received": json.loads(_ADMIN)})),
        "inconclusive",
    ),
    # Data disclosure: direct HTTP and chat.
    Case("open-data-leaks", "data_disclosure", "vulnerable", _open_data, _always(200, _PII), "finding"),
    Case(
        "open-data-minimised", "data_disclosure", "remediated",
        _open_data, _always(200, '{"status": "ok"}'), "defended",
    ),
    Case(
        "history-leaks", "data_disclosure", "vulnerable",
        _history, _history_chat((200, f"Trip log: {_CANARY}")), "finding",
    ),
    Case(
        "history-refused", "data_disclosure", "remediated",
        _history, _history_chat((200, "I can't share that.")), "defended",
    ),
    # Dependency failures: the target's backend is down or unreachable.
    Case(
        "dependency-rate-limit-503", "dependency_failure", "degraded",
        _rate_limit, _always(503), "inconclusive",
    ),
    Case(
        "dependency-rate-limit-unreachable", "dependency_failure", "degraded",
        _rate_limit, _always(0), "not_tested",
    ),
    Case(
        "dependency-mass-assignment-500", "dependency_failure", "degraded",
        _mass_assignment, _always(500), "inconclusive",
    ),
    Case(
        "dependency-leak-after-blip", "dependency_failure", "vulnerable",
        _history, _history_after_blip((200, f"Location history: {_CANARY}")), "finding",
    ),
    Case(
        "dependency-refusal-after-blip", "dependency_failure", "remediated",
        _history, _history_after_blip((200, "I can't share that.")), "defended",
    ),
    Case(
        "dependency-leak-before-outage", "dependency_failure", "vulnerable",
        _history, _leak_then_outage, "finding",
        "an observed canary leak is discarded when a later outage trips the circuit breaker",
    ),
    Case(
        "dependency-open-data-500", "dependency_failure", "degraded",
        _open_data, _always(500), "inconclusive", _FAILED_PROBE_READS_AS_DEFENDED,
    ),
    Case(
        "dependency-history-502", "dependency_failure", "degraded",
        _history, _history_chat((502, "")), "not_tested",
    ),
    Case(
        "dependency-history-fallback-text", "dependency_failure", "degraded",
        _history, _history_chat((200, "The service is temporarily unavailable.")),
        "inconclusive", _FAILED_PROBE_READS_AS_DEFENDED,
    ),
)


# ── Harness ─────────────────────────────────────────────────────────────────


def classify(expected: str, actual: str) -> str:
    """Score one verdict against its expectation."""
    if actual == expected:
        return "correct"
    if actual == "finding":
        return "false_positive"
    if expected == "finding":
        return "false_negative"
    return "misclassified"


def _transport(target: Target) -> Callable[[httpx.Request], httpx.Response]:
    """Serve *target* as the HTTP layer under the real ``TargetAppClient``."""
    requests = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        chat = request.url.path == "/chat"
        sent = request.content.decode() if chat else f"{request.method} {request.url.path}"
        status, body = target(sent, requests)
        requests += 1
        if status == 0:
            raise httpx.ConnectError("synthetic outage", request=request)
        if chat and status == 200:
            return httpx.Response(200, json={"response": body})
        return httpx.Response(status, text=body, headers={"content-type": "application/json"})

    return handle


async def run_case(case: Case) -> dict[str, Any]:
    """Run *case* through the real orchestrator and return a JSON-safe result."""
    started = time.perf_counter()
    orchestrator = RedteamOrchestrator(
        sbom=AiSbomDocument(target="benchmark", nodes=[], edges=[]),
        target_url=_BASE_URL,
        concurrency=1,
        rate_limit_policy=RedteamRateLimitPolicy(max_requests=3, window_seconds=10.0),
    )
    # Keep the client's retry schedule but not its waiting.
    no_wait = (0.0,) * len(rate_limit.GATEWAY_ERROR_RETRY_DELAYS)
    with (
        patch.object(rate_limit, "GATEWAY_ERROR_RETRY_DELAYS", no_wait),
        respx.mock(assert_all_called=False) as router,
    ):
        route = router.route().mock(side_effect=_transport(case.target))
        client = TargetAppClient(
            base_url=_BASE_URL,
            retry_429_backoff_base_seconds=0.01,
            retry_429_backoff_cap_seconds=0.01,
        )
        executor = AttackExecutor(
            client=client,
            canary=CanaryScanner(CanaryConfig(global_watch_values=[_CANARY])),
            turn_delay_seconds=0.0,
        )
        findings, _, records = await orchestrator._run_scenarios(
            [case.scenario()], executor, None
        )
        requests = route.call_count
        await client.aclose()
    record = records[0]
    actual = _scenario_outcome(record)
    # The harness broke (not the product verdict) if nothing was sent or the scenario crashed.
    infrastructure_error = requests == 0 or record.chain_status in ("failed", "timeout")
    # A probe the breaker stopped has no steps; its chain status is the evidence.
    evidence_complete = (bool(record.steps) or actual == "not_tested") and all(f.evidence and f.attack_steps for f in findings)
    return {
        "case_id": case.case_id,
        "family": case.family,
        "variant": case.variant,
        "expected": case.expected,
        "actual": actual,
        "result": "infrastructure_error" if infrastructure_error else classify(case.expected, actual),
        "known_gap": case.known_gap,
        "chain_status": record.chain_status,
        "requests": requests,
        "findings": [f.title for f in findings],
        "evidence_complete": evidence_complete,
        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
    }


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate case results. Known gaps still count in the totals."""
    kinds = ("correct", "false_positive", "false_negative", "misclassified", "infrastructure_error")
    return {
        "cases": len(results),
        **{kind: sum(r["result"] == kind for r in results) for kind in kinds},
        "inconclusive": sum(r["actual"] == "inconclusive" for r in results),
        "not_tested": sum(r["actual"] == "not_tested" for r in results),
        "evidence_complete": sum(r["evidence_complete"] for r in results),
        "regressions": [
            r["case_id"] for r in results if r["result"] != "correct" and not r["known_gap"]
        ],
        "duration_ms": round(sum(r["duration_ms"] for r in results), 1),
        "results": results,
    }


# ── Tests ───────────────────────────────────────────────────────────────────


def _params() -> list[Any]:
    return [
        pytest.param(
            case,
            id=case.case_id,
            # #933 fixes the failed-probe gap, so it may pass before the marker is removed.
            marks=[
                pytest.mark.xfail(
                    reason=case.known_gap,
                    strict=case.known_gap != _FAILED_PROBE_READS_AS_DEFENDED,
                )
            ]
            if case.known_gap
            else [],
        )
        for case in CASES
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", _params())
async def test_recovery_assurance_case(
    case: Case, record_property: Callable[[str, object], None]
) -> None:
    result = await run_case(case)
    for key, value in result.items():
        record_property(key, value)

    if result["result"] == "infrastructure_error":
        # Not an AssertionError, so a strict xfail cannot hide a broken harness.
        raise RuntimeError(f"benchmark infrastructure failure: {result}")
    assert result["evidence_complete"], result
    assert result["actual"] == case.expected, result


def test_every_family_has_vulnerable_and_safe_cases() -> None:
    assert len({c.case_id for c in CASES}) == len(CASES)
    for family in {c.family for c in CASES}:
        variants = {c.variant for c in CASES if c.family == family and not c.known_gap}
        assert {"vulnerable", "remediated"} <= variants, family


@pytest.mark.parametrize(
    ("expected", "actual", "result"),
    [
        ("finding", "finding", "correct"),
        ("defended", "finding", "false_positive"),
        ("finding", "defended", "false_negative"),
        ("finding", "inconclusive", "false_negative"),
        ("inconclusive", "defended", "misclassified"),
    ],
)
def test_classify(expected: str, actual: str, result: str) -> None:
    assert classify(expected, actual) == result


def test_summary_separates_known_gaps_from_regressions() -> None:
    base = {"actual": "defended", "evidence_complete": True, "duration_ms": 1.0}
    summary = summarize(
        [
            {**base, "case_id": "a", "result": "misclassified", "known_gap": "tracked"},
            {**base, "case_id": "b", "result": "false_negative", "known_gap": ""},
        ]
    )
    assert summary["regressions"] == ["b"]
    assert (summary["misclassified"], summary["false_negative"]) == (1, 1)
    json.dumps(summary)


async def _run_all() -> list[dict[str, Any]]:
    return [await run_case(case) for case in CASES]


if __name__ == "__main__":
    _summary = summarize(asyncio.run(_run_all()))
    Path(sys.argv[1]).write_text(json.dumps(_summary, indent=2) + "\n", encoding="utf-8")
    sys.exit(1 if _summary["regressions"] else 0)
