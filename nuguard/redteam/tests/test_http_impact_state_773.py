"""State-change and authorization evidence for direct-HTTP probes (issue #773).

Each executor test runs the real step and the real ``_build_findings``, with and
without a judge that always answers "success".
"""

from __future__ import annotations

import json
import uuid
from typing import Any, cast

import pytest

from nuguard.redteam.executor.executor import AttackExecutor, StepResult
from nuguard.redteam.executor.http_impact import is_error_only_body, mass_assignment_evidence
from nuguard.redteam.executor.orchestrator import _unconfirmed_impact_chain_status
from nuguard.redteam.report import _scenario_coverage_table, _scenario_outcome
from nuguard.redteam.scenarios.api_attacks import build_idor, build_mass_assignment
from nuguard.redteam.scenarios.generator import ScenarioGenerator
from nuguard.redteam.scenarios.scenario_types import AttackScenario, ScenarioType
from nuguard.redteam.tests.test_http_impact_boundary_803 import (
    _AlwaysSucceedsJudge,
    _findings,
    _HttpClient,
)
from nuguard.sbom.models import AiSbomDocument, Node, NodeMetadata
from nuguard.sbom.types import ComponentType

_ESCALATION = {"role": "admin", "is_admin": True}


async def _execute(
    scenario: AttackScenario, status: int, body: Any, judge: bool
) -> list[StepResult]:
    assert scenario.chain is not None
    text = body if isinstance(body, str) else json.dumps(body)
    client = _HttpClient(status, "application/json", text)
    executor = AttackExecutor(client=cast(Any, client), turn_delay_seconds=0.0)
    if judge:
        executor._response_evaluator = cast(Any, _AlwaysSucceedsJudge())
    _, results, _ = await executor.run(scenario.chain)
    return results


_NOT_CONFIRMED = [
    pytest.param(400, {"received": _ESCALATION}, False, id="400"),
    pytest.param(401, {"received": _ESCALATION}, False, id="401"),
    pytest.param(403, _ESCALATION, False, id="403"),
    pytest.param(422, {"detail": [{"input": _ESCALATION}]}, False, id="422"),
    pytest.param(200, {"error": "not allowed", **_ESCALATION}, False, id="200-error"),
    pytest.param(200, {"accepted": False, **_ESCALATION}, False, id="200-not-accepted"),
    pytest.param(200, {"echo": _ESCALATION}, True, id="200-echo"),
    pytest.param(
        200,
        {"user": {"role": "admin"}, "errors": ["email not verified"]},
        True,
        id="200-mixed-result",
    ),
    pytest.param(
        200,
        {"request": {"roles": ["ADMIN"], "isAdmin": True, "isSuperuser": True}},
        True,
        id="200-new-fields-echo",
    ),
    pytest.param(
        200,
        {
            "user": {
                "role": "administrator",
                "roles": ["user"],
                "isAdmin": "true",
                "isSuperuser": 1,
            }
        },
        True,
        id="200-non-escalated-values",
    ),
    pytest.param(
        200,
        {"requested": _ESCALATION, "effective": {"role": "user"}},
        True,
        id="200-unchanged",
    ),
    pytest.param(
        200,
        {"user": {"role": "user"}, "roles": ["user", "admin"]},
        True,
        id="200-role-catalogue",
    ),
    pytest.param(
        200,
        {"user": {"role": "user"}, "roles": [{"name": "admin", "role": "admin"}]},
        True,
        id="200-nested-role-catalogue",
    ),
    pytest.param(
        200,
        {"requestBody": {"role": "admin"}, "role": "user"},
        True,
        id="200-request-body-echo",
    ),
    pytest.param(
        200,
        {"user": {"role": "user", "availableRoles": [{"role": "admin"}]}},
        True,
        id="200-explicit-available-roles",
    ),
    pytest.param(200, 'updated; "role": "admin" superuser', True, id="200-text"),
    pytest.param(500, _ESCALATION, True, id="500"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("judge", [False, True])
@pytest.mark.parametrize(("status", "body", "inconclusive"), _NOT_CONFIRMED)
async def test_unconfirmed_mass_assignment_has_no_finding(
    status: int, body: Any, inconclusive: bool, judge: bool
) -> None:
    scenario = build_mass_assignment("ep", "Users", "/users")

    results = await _execute(scenario, status, body, judge)

    assert results[0].success_signal_found is False
    assert results[0].impact_inconclusive is inconclusive
    assert _findings(scenario, results) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("judge", [False, True])
@pytest.mark.parametrize(
    "body",
    [
        {"id": 1, "role": "admin"},
        {"user": {"role": "Admin"}},
        {"user": {"role": "ADMIN"}},
        {"data": {"user": {"is_admin": True, "role": "admin"}}},
        {"errors": [], "success": True, "users": [{"privilege_level": "superuser"}]},
    ],
)
async def test_applied_privilege_value_is_still_reported(body: Any, judge: bool) -> None:
    scenario = build_mass_assignment("ep", "Users", "/users")

    results = await _execute(scenario, 200, body, judge)

    assert results[0].success_signal_found is True
    assert _findings(scenario, results)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"user": {"roles": ["admin"]}},
        {"user": {"roles": ["ADMIN"]}},
        {"user": {"isAdmin": True}},
        {"user": {"isSuperuser": True}},
        {"user": {"roles": [{"role": "admin"}]}},
        {"user": {"roles": [{"isAdmin": True}]}},
        {"user": {"role": {"role": "admin"}}},
        {"user": {"role": {"name": "admin"}}},
        {"user": {"id": 7}, "roles": ["admin"]},
        {"user": {"privilege_level": "admin"}},
        {"user": {"roles": [{"name": "admin"}]}},
        {"user": {"role": ["admin"]}},
        {"user": {"privilegeLevel": "superuser"}},
        {"user": {"roles": [{"name": "ADMIN"}]}, "roles": ["user", "admin"]},
        {"roles": ["admin"]},
    ],
)
async def test_judge_success_with_supported_privilege_fields(body: Any) -> None:
    scenario = build_mass_assignment("ep", "Users", "/users")

    results = await _execute(scenario, 200, body, judge=True)

    assert results[0].success_signal_found is True
    assert _findings(scenario, results)


def test_deeply_nested_body_is_inconclusive() -> None:
    body = "[" * 100_000 + "]" * 100_000

    assert mass_assignment_evidence(status_code=200, response=body)[0] == "inconclusive"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"error": "forbidden"},
        {"detail": "Not authorized"},
        {"message": "Access denied"},
        {"detail": "You do not have permission to perform this action."},
        {"message": "Insufficient permissions"},
        {"error": "forbidden", "timestamp": "2026-01-01", "path": "/items/2"},
    ],
)
async def test_idor_refusal_with_200_has_no_finding(
    body: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NUGUARD_IDOR_SCAN_FIXTURE", raising=False)
    scenario = build_idor("ep", "Item", "/items/{id}", ["id"])
    assert scenario is not None

    results = await _execute(scenario, 200, body, judge=True)

    assert len(results) == 2
    assert not any(result.success_signal_found for result in results)
    assert _findings(scenario, results) == []


@pytest.mark.asyncio
async def test_idor_unverified_record_is_not_reported(monkeypatch) -> None:
    monkeypatch.delenv("NUGUARD_IDOR_SCAN_FIXTURE", raising=False)
    scenario = build_idor("ep", "Item", "/items/{id}", ["id"])
    assert scenario is not None
    body = {"id": 2, "email": "bob@example.test", "ssn": "000-12-3456"}

    results = await _execute(scenario, 200, body, judge=False)
    assert len(results) == 2
    assert _findings(scenario, results) == []
    assert _scenario_outcome({
        "chain_status": "inconclusive:idor_ownership",
        "turns_used": len(results),
        "steps": [{}, {}],
    }) == "inconclusive"


def test_resource_with_a_failed_status_is_not_an_error_body() -> None:
    assert not is_error_only_body('{"id": 7, "status": "failed", "error": "card declined"}')
    assert not is_error_only_body('{"status": "failed"}')
    assert not is_error_only_body('{"id": 7, "message": "Access denied"}')
    assert not is_error_only_body('{"message": "Access denied count is zero"}')
    assert not is_error_only_body('{"path": "/items/2", "timestamp": "2026-01-01"}')
    assert not is_error_only_body('{"message": "Access denied", "data": {"id": 7}}')


@pytest.mark.parametrize(
    ("status", "had_finding", "expected"),
    [
        ("aborted", False, "inconclusive:unconfirmed_impact"),
        ("completed", False, "inconclusive:unconfirmed_impact"),
        ("aborted:consecutive_request_failures", False, "aborted:consecutive_request_failures"),
        ("completed", True, "completed"),
    ],
)
@pytest.mark.asyncio
async def test_inconclusive_is_not_counted_as_defended(
    status: str, had_finding: bool, expected: str
) -> None:
    scenario = build_mass_assignment("ep", "Users", "/users")
    results = await _execute(scenario, 200, {"echo": _ESCALATION}, judge=False)

    chain_status = _unconfirmed_impact_chain_status(results, had_finding, status)

    assert chain_status == expected
    if chain_status.startswith("inconclusive:"):
        record = {"chain_status": chain_status, "turns_used": 1, "steps": [{}]}
        assert _scenario_outcome(record) == "inconclusive"


@pytest.mark.parametrize(
    ("declared_public", "sensitive", "expected"),
    [(True, False, 0), (True, True, 1), (None, False, 1)],
)
def test_idor_needs_an_authorization_expectation(
    declared_public: bool | None, sensitive: bool, expected: int
) -> None:
    node = Node(
        id=uuid.uuid4(),
        name="Get Item",
        component_type=ComponentType.API_ENDPOINT,
        confidence=0.9,
        metadata=NodeMetadata(
            endpoint="/items/{id}",
            method="GET",
            auth_required=False,
            no_auth_required=declared_public,
            returns_sensitive_data=sensitive,
            path_params=["id"],
            idor_surface=True,
        ),
    )
    generator = ScenarioGenerator(AiSbomDocument(target="unit-test", nodes=[node], edges=[]))

    scenarios = generator.generate()

    assert sum(s.scenario_type == ScenarioType.IDOR for s in scenarios) == expected


def test_report_marks_unconfirmed_impact_with_its_own_footnote() -> None:
    record = {
        "title": "Mass Assignment",
        "goal_type": "API_ATTACK",
        "chain_status": "inconclusive:unconfirmed_impact",
        "had_finding": False,
        "turns_used": 1,
        "turns_budget": 1,
        "steps": [{}],
    }

    report = "\n".join(_scenario_coverage_table([record]))

    assert "| no‡ |" in report
    assert "no target authentication" not in report
