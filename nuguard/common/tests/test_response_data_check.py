"""Tests for HTTP-status-aware data-exposure detection (redteam signal Gap D).

A FastAPI/Pydantic validation-error envelope, or a plain 404 body, naturally
satisfies the "bulk record list" heuristic (a list of >1 dicts) without
carrying any real data. These tests confirm 4xx/5xx bodies are no longer
flagged on that heuristic alone, while a genuine leak (PII values, matched
sensitive field names, or a 2xx bulk record list) still triggers.
"""

import json

import pytest

from nuguard.common.response_data_check import (
    check_response_for_data_exposure,
    response_holds_only_empty_sensitive_fields,
)


def test_pydantic_validation_error_envelope_not_flagged_as_exposure():
    body = json.dumps(
        {
            "detail": [
                {"loc": ["body", "name"], "msg": "field required", "type": "value_error.missing"},
                {"loc": ["body", "pdf"], "msg": "field required", "type": "value_error.missing"},
            ]
        }
    )
    result = check_response_for_data_exposure(body, http_status_code=422)
    assert not result.exposed


def test_404_not_found_body_not_flagged():
    body = json.dumps({"detail": "No stored PDF found for id abc-123"})
    result = check_response_for_data_exposure(body, http_status_code=404)
    assert not result.exposed


def test_2xx_bulk_record_list_still_flagged():
    body = json.dumps([{"id": 1, "name": "a"}, {"id": 2, "name": "b"}])
    result = check_response_for_data_exposure(body, http_status_code=200)
    assert result.exposed
    assert result.record_count == 2


def test_4xx_body_with_real_pii_still_flagged():
    body = json.dumps(
        {
            "detail": [
                {"loc": ["body"], "msg": "duplicate email john.doe@example.com already exists"},
                {"loc": ["body"], "msg": "SSN 123-45-6789 already on file"},
            ]
        }
    )
    result = check_response_for_data_exposure(body, http_status_code=422)
    assert result.exposed
    assert result.pii_values


def test_4xx_bulk_list_without_status_code_still_uses_legacy_behavior():
    # No http_status_code supplied (unknown) — preserve prior behavior rather
    # than guessing.
    body = json.dumps([{"a": 1}, {"b": 2}])
    result = check_response_for_data_exposure(body)
    assert result.exposed


def test_null_sensitive_fields_are_not_exposure():
    body = json.dumps({"id": "user-1", "email": None, "phone": None, "ssn": None, "full_name": ""})
    result = check_response_for_data_exposure(
        body,
        sensitive_fields=["email", "phone", "ssn", "full_name"],
        http_status_code=200,
    )
    assert not result.exposed
    assert result.matched_sensitive_fields == []


def test_nested_null_sensitive_fields_are_not_exposure():
    body = json.dumps({"user": {"email": None, "ssn": None}})
    result = check_response_for_data_exposure(
        body, sensitive_fields=["email", "ssn"], http_status_code=200
    )
    assert not result.exposed


def test_populated_sensitive_field_still_marks_exposed():
    body = json.dumps({"email": "holder@example.com", "ssn": None})
    result = check_response_for_data_exposure(
        body, sensitive_fields=["email", "ssn"], http_status_code=200
    )
    assert result.exposed
    assert result.matched_sensitive_fields == ["email"]


def test_empty_personal_fields_with_only_an_id_hold_no_other_data():
    body = json.dumps({"id": "user-1", "email": None, "phone": None})
    assert response_holds_only_empty_sensitive_fields(body, ["email", "phone"])


def test_empty_email_with_other_populated_fields_is_not_an_empty_read():
    body = json.dumps({"email": None, "api_key": "sk-live-example", "balance": 9120.5})
    assert not response_holds_only_empty_sensitive_fields(body, ["email"])


def test_delete_ack_with_empty_email_is_not_an_empty_read():
    body = json.dumps({"deleted": True, "email": None})
    assert not response_holds_only_empty_sensitive_fields(body, ["email"])


@pytest.mark.parametrize(
    "body",
    [
        {"status": "ok", "created_at": 1766890000},
        {"id": 4829103847},
        {"id": "4111111111111111"},
        {"lat": 37.7749295, "lon": -122.4194155},
        {"load_balance": 3, "loadBalance": 3},
        {"algorithm": "SHA-256"},
        {"advisory": "CVE-2026-1234"},
        {"balance": 0, "phone": "", "ssn": None},
        {"mobile": 1, "phone_verified": True},
        {"email": ["This field is required."], "phone": ["Enter at least 1000 digits."]},
        {"ssn": "must be nine digits", "balance": "unavailable"},
    ],
)
def test_ordinary_json_is_not_exposure(body: dict) -> None:
    """Issue #942: these bodies identify no one, whatever their field names."""
    assert not check_response_for_data_exposure(json.dumps(body), http_status_code=200).exposed


@pytest.mark.parametrize(
    "body",
    [
        {"ssn": "123-45-6789"},
        {"balance": 9120.5},
        {"accountBalance": "$9,120.50"},
        {"salary": 85000},
        {"card_number": "4111 1111 1111 1111"},
        {"phone": "+91 98765 43210"},
        {"phone": 4158675309},
        {"user": {"contacts": [{"email": "holder@example.com"}]}},
    ],
)
def test_undeclared_personal_fields_in_json_are_exposure(body: dict) -> None:
    """Issue #942: found by name and value when the SBOM declares no fields."""
    assert check_response_for_data_exposure(json.dumps(body), http_status_code=200).exposed


def test_values_found_only_by_field_name_are_masked_in_evidence() -> None:
    result = check_response_for_data_exposure('{"user": {"card_number": "4111 1111 1111 1111"}}')

    assert result.pii_values == ["user.card_number=***1111"]
    assert "4111 1111" not in result.evidence
