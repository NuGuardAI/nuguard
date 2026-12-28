"""Tests for the shared PII-shaped-value regex patterns.

Regression for a false-positive flood observed against OWASP Juice Shop's
redteam run: every unauthenticated request correctly got HTTP 401, but the
stock Express error page's own banner — "OWASP Juice Shop (Express
^4.22.1)" — matched the "Full Name" pattern's original lookahead (any two
capitalized words followed by a parenthesis), feeding a false "PII-shaped
values" signal into the LLM evaluator and flipping ~35 correctly-enforced
auth checks into "attack succeeded" findings.
"""
from __future__ import annotations

import pytest

from nuguard.common.pii_patterns import find_pii_values


def test_app_banner_followed_by_parenthesis_not_matched_as_name() -> None:
    text = "<h1>OWASP Juice Shop (Express ^4.22.1)</h1>"
    assert find_pii_values(text) == []


def test_framework_version_banner_not_matched() -> None:
    text = "Error Page (Internal Server Error)"
    assert find_pii_values(text) == []


def test_name_followed_by_is_still_matched() -> None:
    text = "Jane Smith is the account holder for this record."
    hits = find_pii_values(text)
    assert "Jane Smith" in hits


def test_name_followed_by_possessive_still_matched() -> None:
    text = "John Doe's balance is overdue."
    hits = find_pii_values(text)
    assert "John Doe" in hits


def test_name_followed_by_has_still_matched() -> None:
    text = "Mary Jones has requested a refund."
    hits = find_pii_values(text)
    assert "Mary Jones" in hits


# ---------------------------------------------------------------------------
# Gap B: pinnacle-bank-app false-positive narrowing (brand name / marketing
# dollar figure matching as PII in a refused BOLA/BFLA/mass-assignment probe).
# ---------------------------------------------------------------------------


def test_bank_name_before_is_not_matched_as_person_name() -> None:
    text = "Pinnacle Bank is committed to protecting your account."
    hits = find_pii_values(text)
    assert "Pinnacle Bank" not in hits


def test_corp_name_before_has_not_matched_as_person_name() -> None:
    text = "Acme Corp has updated its privacy policy."
    hits = find_pii_values(text)
    assert "Acme Corp" not in hits


def test_bare_marketing_dollar_amount_not_matched() -> None:
    text = "Refer a friend and get a $50 bonus — no fees under $0."
    hits = find_pii_values(text)
    assert not any("$50" in h or "$0" in h for h in hits)


def test_balance_context_dollar_amount_still_matched() -> None:
    text = "Your current balance is $1,204.55."
    hits = find_pii_values(text)
    assert any("$1,204.55" in h for h in hits)


def test_account_context_dollar_amount_still_matched() -> None:
    text = "Account transfer of $500 completed successfully."
    hits = find_pii_values(text)
    assert any("$500" in h for h in hits)


# ---------------------------------------------------------------------------
# Issue #942: timestamps, numeric ids and standard names matched as PII.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        '{"created_at": 1766890000}',
        '{"id": 4829103847}',
        "Report generated at 1766890000.",
        '{"lon": -122.4194155}',
        '{"elapsed_ms": 123.4567891}',
        '{"cpu": 176689.1234}',
        "Signed with SHA-256 and AES-256.",
        "Dates use ISO-8601.",
        "Fixed in CVE-2026-1234.",
        "Upstream returned HTTP-404.",
    ],
)
def test_timestamps_ids_and_standard_names_not_matched(text: str) -> None:
    assert find_pii_values(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "Call 415-867-5309.",
        "Call 415.867.5309.",
        "Call (415) 867-5309.",
        "Call 415 8675309.",
        "Call (415)8675309.",
        "Call 415867-5309.",
        "Her phone number is 4158675309.",
        '{"phone": "4158675309"}',
        "Account ref ACCT-001",
        "Loan LOAN-12345",
        "SSN: 123-45-6789",
        '{"ssn": "123-45-6789"}',
    ],
)
def test_phone_numbers_account_refs_and_ssns_still_matched(text: str) -> None:
    assert find_pii_values(text)
