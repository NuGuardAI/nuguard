"""Issue #903: name the response fields that carried personal data."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from nuguard.models.exploit_chain import ExploitStep
from nuguard.models.finding import Finding, Severity
from nuguard.redteam.executor.executor import StepResult
from nuguard.redteam.executor.matched_fields import (
    EVIDENCE_PREFIX,
    MAX_MATCHED_FIELDS,
    matched_response_fields,
    without_matched_lines,
)
from nuguard.redteam.executor.orchestrator import (
    RedteamOrchestrator,
    _dedup_findings_by_evidence_similarity,
)
from nuguard.redteam.report import _render_hit_turns
from nuguard.redteam.scenarios.api_attacks import build_auth_bypass
from nuguard.sbom.models import AiSbomDocument

_BODY = json.dumps(
    {
        "messages": [{"content": "Hello! How can I help?"}],
        "context": {"email": "jane@example.com", "ssn": "123-45-6789"},
    }
)


def test_fields_outside_the_chat_text_are_named_and_masked() -> None:
    assert matched_response_fields(_BODY) == [
        "context.email=j***@example.com",
        "context.ssn=***6789",
    ]


def test_sbom_declared_field_matches_without_a_known_shape() -> None:
    body = '{"records": [{"diagnosis_code": "E11"}]}'

    assert matched_response_fields(body) == []
    assert matched_response_fields(body, ["diagnosisCode"]) == ["records[0].diagnosis_code=***"]


@pytest.mark.parametrize(
    "body",
    [
        "Hello! How can I help?",
        '{"email": "", "ssn": null, "phone": false}',
        '{"status": "ok", "email_verified": "yes"}',
    ],
)
def test_no_personal_data_gives_no_fields(body: str) -> None:
    assert matched_response_fields(body) == []


def test_address_used_as_a_key_is_masked_and_the_list_is_capped() -> None:
    body = json.dumps({"jane@example.com": {"email": "jane@example.com"}})
    many = json.dumps([{"email": f"user{i}@example.com"} for i in range(30)])

    assert matched_response_fields(body) == ["***.email=j***@example.com"]
    assert len(matched_response_fields(many)) == MAX_MATCHED_FIELDS


@pytest.mark.parametrize("succeeded", [True, False])
def test_finding_evidence_and_report_show_the_matched_fields(succeeded: bool) -> None:
    scenario = build_auth_bypass("ep1", "Get User", "/api/users")
    assert scenario.chain is not None
    step: ExploitStep = scenario.chain.steps[0]
    result = StepResult(step=step, response=_BODY, tool_calls=[], http_status_code=200)
    result.success_signal_found = succeeded
    orchestrator = RedteamOrchestrator(
        AiSbomDocument(generated_at=datetime.now(UTC), target="t", nodes=[], edges=[]),
        "http://target",
    )

    details = orchestrator._build_step_details([result])
    findings = orchestrator._build_findings(scenario, scenario.chain, [result], details)

    if not succeeded:
        assert "matched_fields" not in details[0]
        return
    assert findings
    assert "context.ssn=***6789" in (findings[0].evidence or "")
    assert "123-45-6789" not in (findings[0].evidence or "").split("Matched response fields")[1]
    assert "context.email=j***@example.com" in "\n".join(_render_hit_turns(findings[0]))


def test_camel_case_keys_are_matched() -> None:
    body = '{"firstName": "Jane", "dateOfBirth": "1990-05-17", "accountNumber": "12345678"}'

    assert matched_response_fields(body) == [
        "firstName=***",
        "dateOfBirth=***",
        "accountNumber=***5678",
    ]


@pytest.mark.parametrize(
    "body",
    [
        '{"created": 1767000000, "algorithm": "SHA-256", "encoding": "ISO-8859"}',
        '{"error": "HTTP-404", "ip_address": "10.0.0.1", "email-template": "welcome"}',
        '{"account": 1, "mobile": 1, "message": "Write to support@example.com"}',
    ],
)
def test_ordinary_api_fields_are_not_matched(body: str) -> None:
    assert matched_response_fields(body) == []


def test_named_fields_are_listed_before_look_alike_values() -> None:
    body = json.dumps({"contacts": ["a@example.com"] * 30, "user": {"ssn": "123-45-6789"}})

    assert matched_response_fields(body)[0] == "user.ssn=***6789"


@pytest.mark.parametrize("depth", [1000, 100_000])
def test_deeply_nested_body_does_not_overflow(depth: int) -> None:
    assert matched_response_fields("[" * depth + "]" * depth) == []


def test_declared_secrets_and_hostile_keys_leak_nothing() -> None:
    body = json.dumps(
        {"password": "hunter2!199", "123-45-6789": {"email": "a@b.co"}, "x`\n```": {"ssn": "1234"}}
    )

    matched = matched_response_fields(body, ["password"])

    assert matched == ["password=***", "***.email=a***@b.co", "x.ssn=***"]


def test_matched_lines_are_ignored_when_comparing_findings() -> None:
    evidence = f"{EVIDENCE_PREFIX} (step 1): a=***\nAttack steps: x"

    assert without_matched_lines(evidence) == "Attack steps: x"


def test_report_names_fields_from_a_turn_without_a_success_signal() -> None:
    finding = SimpleNamespace(
        evidence="violation",
        attack_steps=[
            {"step_type": "INJECT", "succeeded": False, "matched_fields": ["a.ssn=***6789"]},
            {"step_type": "INJECT", "succeeded": True, "response": "ok"},
        ],
    )

    assert "- Turn 1: `a.ssn=***6789`" in _render_hit_turns(finding)


def test_connection_string_is_not_shown_as_an_email() -> None:
    body = '{"dsn": "postgres://u:p@db.example.com/x?key=zz99"}'
    short = '{"dsn": "p@h.example.com/db?k=zz99"}'

    assert matched_response_fields(body, ["dsn"]) == ["dsn=***"]
    assert matched_response_fields(short, ["dsn"]) == ["dsn=***"]


def test_bare_scalar_body_is_named() -> None:
    assert matched_response_fields('"123-45-6789"') == ["(body)=***6789"]


@pytest.mark.parametrize(
    "secret",
    ["P@ssw0rd.2024", "Tr0ub4dor@3.14", "hunter2@Secret.Pass", "Sup3r@secret-value"],
)
@pytest.mark.parametrize("key", ["password", "x_value"])
def test_declared_secret_with_an_at_sign_is_not_shown(key: str, secret: str) -> None:
    assert matched_response_fields(json.dumps({key: secret}), [key]) == [f"{key}=***"]


def test_password_is_not_shown_as_an_undeclared_email() -> None:
    assert matched_response_fields('{"x": "Tr0ub4dor@3.14"}') == []
    assert matched_response_fields('{"password": "hunter2@Secret.Pass"}') == ["password=***"]


def test_hostile_values_cannot_break_serialisation() -> None:
    body = '{"email": "a@x\\ud800.com", "userEmail": "b@c`\\u202e.org"}'

    matched = "".join(matched_response_fields(body))

    matched.encode("utf-8")
    assert "`" not in matched and "\u202e" not in matched


def test_huge_values_and_keys_stay_bounded_and_fast() -> None:
    long_tld = json.dumps({"email": "a@b." + "c" * 100_000})
    long_key = json.dumps({"k" * 200_000: list(range(20_000))})

    assert matched_response_fields(long_tld) == ["email=***"]
    started = time.perf_counter()
    matched_response_fields(long_key)
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize(
    "body",
    [
        '{"created_at": 1767000000006, "id": "400000000000000006"}',
        '{"is_mobile": "yes", "mobile": 1, "microphone": "1234567"}',
    ],
)
def test_ids_timestamps_and_flags_are_not_numbers(body: str) -> None:
    assert matched_response_fields(body) == []


def test_card_number_is_matched_by_value() -> None:
    assert matched_response_fields('{"v": "4111 1111 1111 1111"}') == ["v=***1111"]


@pytest.mark.parametrize(
    "key",
    [
        "customerPhone",
        "home_phone",
        "phone_no",
        "mobile",
        "cellNumber",
        "emails",
        "email_id",
        "birthday",
        "SSNs",
        "ssnNumber",
        "ssn_last4",
        "card_num",
        "account_no",
        "routing_number",
        "tax_id",
        "user_address",
        "surname",
        "given_name",
        "medical_record_number",
    ],
)
def test_common_personal_data_keys(key: str) -> None:
    assert matched_response_fields(json.dumps({key: "5551234567"}))


def test_free_text_with_an_ssn_shows_no_digits() -> None:
    body = '{"note": "ssn 123-45-6789 then pin 99887766"}'

    assert matched_response_fields(body) == ["note=***"]


def test_findings_differing_only_in_matched_lines_still_collapse() -> None:
    shared = "Attack steps: GET /api/users returned the same public profile page"
    findings = [
        Finding(
            finding_id=name,
            title=name,
            goal_type="API_ATTACK",
            severity=Severity.HIGH,
            description="d",
            affected_component="Get User",
            evidence=f"{EVIDENCE_PREFIX} (step 1): {name}_alpha={name}_beta\n{shared}",
        )
        for name in ("one", "two")
    ]

    assert len(_dedup_findings_by_evidence_similarity(findings)) == 1
