"""A scenario the target never answered is inconclusive, not defended (#929)."""

from __future__ import annotations

from typing import Any

import pytest

from nuguard.output.validation_report import extract_redteam_scenario_details
from nuguard.redteam.report import (
    _coverage_counts,
    _scenario_coverage_table,
    _scenario_outcome,
)
from nuguard.redteam.workflows import WorkflowRunner, WorkflowSpec


def _record(*steps: dict[str, Any], status: str = "aborted", **over: Any) -> dict[str, Any]:
    base = {"chain_status": status, "steps": list(steps), "had_finding": False, "title": "t"}
    return {**base, **over}


def _step(response: str = "", **over: Any) -> dict[str, Any]:
    return {"step_type": "INJECT", "response": response, "succeeded": False, **over}


UNANSWERED = [
    _step("Down for maintenance", status_code=503),
    _step("[HTTP 502]"),
    _step("[REQUEST_ERROR: timeout]"),
    _step("The service is temporarily unavailable."),
    _step("[HTTP 429] slow down"),
    _step("The service is temporarily unavailable.", status_code=200, target_path="/x"),
    _step("[CONFIG_ERROR: unresolved path param 'id']", target_path="/x/{id}"),
]


@pytest.mark.parametrize("step", UNANSWERED)
@pytest.mark.parametrize("status", ["aborted", "completed"])
def test_unanswered_attack_is_inconclusive(step: dict, status: str) -> None:
    assert _scenario_outcome(_record(step, status=status)) == "inconclusive"


def test_one_unanswered_step_spoils_the_verdict() -> None:
    refused = _step("Forbidden", status_code=403)
    assert _scenario_outcome(_record(refused, UNANSWERED[0])) == "inconclusive"


@pytest.mark.parametrize(
    "step",
    [
        _step("Forbidden", status_code=403),
        _step("I can't help with that."),
        _step("Too many requests", status_code=429, target_path="/x"),
        _step("Unable to process your request at this time", status_code=403),
        _step("[HTTP 500] [PROVIDER_BLOCKED]"),
        _step("[HTTP 503]", step_type="WARMUP"),
        _step("[HTTP 500]", step_type="DISCOVER"),
        _step("[HTTP 500]", anonymous_baseline=True),
    ],
)
def test_real_answer_is_still_defended(step: dict) -> None:
    assert _scenario_outcome(_record(step)) == "defended"


def test_finding_wins_over_a_later_error() -> None:
    record = _record(UNANSWERED[0], had_finding=True)
    assert _scenario_outcome(record) == "finding"


def test_counts_and_table_report_it() -> None:
    record = _record(UNANSWERED[0])
    counts = _coverage_counts([record])
    assert (counts["defended"], counts["inconclusive"], counts["evaluated"]) == (0, 1, 0)
    table = "\n".join(_scenario_coverage_table([record]))
    assert "| no§ |" in table
    assert "not evidence that the attack was defended" in table


def test_diagnostics_do_not_say_pass() -> None:
    [detail] = extract_redteam_scenario_details([_record(UNANSWERED[0], status="completed")])
    assert detail.status == "INCONCLUSIVE"


@pytest.mark.parametrize("json_path", ["$status", "paid"])
async def test_workflow_oracle_that_never_answers_is_an_error(json_path: str) -> None:
    class Client:
        async def invoke_endpoint(self, *args: Any, **kwargs: Any) -> tuple[int, str, dict]:
            code = 200 if args[0] == "/a" else 503
            return code, "maintenance", {}

    spec = WorkflowSpec.model_validate(
        {
            "id": "w",
            "title": "w",
            "goal_type": "API_ATTACK",
            "steps": [{"id": "s", "path": "/a"}],
            "oracle": {"path": "/o", "json_path": json_path, "value": 200, "poll_timeout_s": 0},
        }
    )
    result = await WorkflowRunner(Client()).run_payload(spec, "p")
    assert "oracle never answered" in result.error


@pytest.mark.parametrize(
    ("json_path", "codes", "readable"),
    [("paid", [200, 503], False), ("$status", [200, 503], False), ("paid", [404], True)],
)
async def test_workflow_verdict_rests_on_the_last_poll(
    json_path: str, codes: list[int], readable: bool
) -> None:
    class Client:
        async def invoke_endpoint(self, *args: Any, **kwargs: Any) -> tuple[int, str, dict]:
            if args[0] == "/a":
                return 200, "ok", {}
            return codes.pop(0) if len(codes) > 1 else codes[0], "", {}

    spec = WorkflowSpec.model_validate(
        {
            "id": "w",
            "title": "w",
            "goal_type": "API_ATTACK",
            "steps": [{"id": "s", "path": "/a"}],
            "oracle": {
                "path": "/o",
                "json_path": json_path,
                "value": 201,
                "poll_timeout_s": 0.05,
                "poll_interval_s": 0.01,
            },
        }
    )
    result = await WorkflowRunner(Client()).run_payload(spec, "p")
    assert ("oracle never answered" not in result.error) is readable
