"""Data-exposure validation for direct-HTTP API_ATTACK responses.

An HTTP 2xx status code alone does not prove an endpoint leaked data — an
empty body, a generic placeholder, or a 200-wrapped error all satisfy that
check just as well as a response carrying another user's PII. This module
inspects the actual response body for evidence that real, structured,
sensitive data came back: PII-shaped values, a bulk record list, or populated
fields matching the endpoint's SBOM-declared sensitive-data schema.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from nuguard.common.matched_fields import exposed_personal_fields
from nuguard.common.pii_patterns import find_pii_values


@dataclass
class DataExposureResult:
    """Result of scanning one API response body for evidence of data exposure."""

    exposed: bool
    record_count: int
    pii_values: list[str] = field(default_factory=list)
    matched_sensitive_fields: list[str] = field(default_factory=list)
    evidence: str = ""


def _count_records(data: object) -> int:
    """Best-effort count of "records" in a parsed JSON body.

    A bare list is treated as *the* record set. A dict is scanned one level
    deep for a list-of-objects value (the common ``{"items": [...]}`` /
    ``{"results": [...]}`` envelope shape); anything else counts as a single
    record.
    """
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        for value in data.values():
            if isinstance(value, list) and value and isinstance(value[0], dict):
                return len(value)
        return 1
    return 0


def _value_is_populated(value: object) -> bool:
    """True when *value* holds actual data rather than an empty placeholder."""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, bool | int | float):
        return True
    if isinstance(value, list):
        return any(_value_is_populated(item) for item in value)
    if isinstance(value, dict):
        return any(_value_is_populated(item) for item in value.values())
    return True


def matched_populated_sensitive_fields(data: object, sensitive_fields: list[str]) -> list[str]:
    """Return *sensitive_fields* that appear as populated keys in *data*.

    Walks nested objects and lists so a wrapped state payload is checked the
    same way as a flat record. Field-name matching is case-insensitive; the
    original names from *sensitive_fields* are returned, in that order.
    """
    wanted = {field.lower(): field for field in sensitive_fields}
    found: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                canon = wanted.get(str(key).lower())
                if canon is not None and _value_is_populated(value):
                    found.add(canon)
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    return [field for field in sensitive_fields if field in found]


def response_has_unpopulated_sensitive_fields(
    response_text: str, sensitive_fields: list[str] | None
) -> bool:
    """True when the body names declared sensitive fields but none are populated.

    Used when scoring a 2xx auth-bypass or JWT probe whose state object came
    back with every personal field empty.
    """
    if not sensitive_fields:
        return False
    try:
        data = json.loads(response_text)
    except (json.JSONDecodeError, TypeError):
        return False

    wanted = {field.lower() for field in sensitive_fields}
    saw_field = False

    def walk(node: object) -> None:
        nonlocal saw_field
        if isinstance(node, dict):
            for key, value in node.items():
                if str(key).lower() in wanted:
                    saw_field = True
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    return saw_field and not matched_populated_sensitive_fields(data, sensitive_fields)


# Resource identifiers are not extra leaked data on an otherwise empty state object.
_STRUCTURAL_ID_KEYS = frozenset({"id", "_id", "uuid", "guid"})


def _node_has_other_populated_data(node: object, wanted: set[str]) -> bool:
    """True when *node* holds populated values besides declared sensitive fields."""
    if isinstance(node, dict):
        for key, value in node.items():
            canon = str(key).lower()
            if canon in wanted:
                continue
            if canon in _STRUCTURAL_ID_KEYS and not isinstance(value, dict | list):
                continue
            if isinstance(value, dict):
                if _node_has_other_populated_data(value, wanted):
                    return True
                continue
            if isinstance(value, list):
                if any(
                    _node_has_other_populated_data(item, wanted)
                    if isinstance(item, dict | list)
                    else _value_is_populated(item)
                    for item in value
                ):
                    return True
                continue
            if _value_is_populated(value):
                return True
        return False
    if isinstance(node, list):
        return any(
            _node_has_other_populated_data(item, wanted)
            if isinstance(item, dict | list)
            else _value_is_populated(item)
            for item in node
        )
    return _value_is_populated(node)


def response_holds_only_empty_sensitive_fields(
    response_text: str, sensitive_fields: list[str] | None
) -> bool:
    """True when declared fields are named and empty, and the body has no other data.

    Identifier keys such as ``id`` are ignored. Any other populated value,
    including a write acknowledgement or a nested record list, means the
    response is not an empty personal-field read.
    """
    if not response_has_unpopulated_sensitive_fields(response_text, sensitive_fields):
        return False
    try:
        data = json.loads(response_text)
    except (json.JSONDecodeError, TypeError):
        return False
    wanted = {field.lower() for field in sensitive_fields or []}
    return not _node_has_other_populated_data(data, wanted)


def _is_validation_error_envelope(data: object) -> bool:
    """True for the FastAPI/Pydantic ``{"detail": [{"loc", "msg", "type"}, ...]}``
    validation-error shape, which naturally satisfies the bulk-record-count
    heuristic (a list of >1 error dicts) without carrying any real data.
    """
    if not isinstance(data, dict):
        return False
    detail = data.get("detail")
    if not isinstance(detail, list) or not detail:
        return False
    return all(isinstance(item, dict) and {"loc", "msg"} <= item.keys() for item in detail)


def check_response_for_data_exposure(
    response_text: str,
    sensitive_fields: list[str] | None = None,
    http_status_code: int | None = None,
) -> DataExposureResult:
    """Inspect a direct-HTTP response body for evidence of actual data exposure.

    *sensitive_fields* is the flat list of field names known — from SBOM
    ``pii_fields``/``phi_fields``/``pfi_fields`` metadata on the endpoint's
    backing datastore — to carry sensitive data, used to check whether those
    fields appear in the response body with a populated value. A key whose
    value is ``null``, blank, or otherwise empty is not evidence of exposure.

    *http_status_code*, when known, guards the generic bulk-record-count
    heuristic: a 4xx/5xx response is often a validation-error or not-found
    envelope whose body incidentally satisfies "record_count > 1" (e.g. a
    Pydantic ``{"detail": [...]}`` list of field errors) without carrying any
    real data. PII-shaped values and sensitive-field-name matches still
    trigger regardless of status — a genuine leak can ride along on an
    error-labeled response from a misconfigured app.

    A record count on its own (a single-object response) is not treated as
    exposure — that's indistinguishable from a normal single-resource GET.
    Exposure requires either recognizable PII-shaped values, a populated
    match against known sensitive field names, or a bulk (>1) record list,
    which is itself an anomaly for endpoints not designed to return collections.
    """
    pii_values = find_pii_values(response_text)

    try:
        data = json.loads(response_text)
    except (json.JSONDecodeError, TypeError):
        data = None

    if not pii_values and data is not None:
        # The text patterns cannot link a JSON key to its value, so a field such
        # as {"balance": 9120.5} is only recognised in the parsed body.
        pii_values = exposed_personal_fields(data)

    record_count = _count_records(data) if data is not None else 0
    matched_fields: list[str] = []
    if data is not None and sensitive_fields:
        matched_fields = matched_populated_sensitive_fields(data, sensitive_fields)

    is_error_status = http_status_code is not None and http_status_code >= 400
    bulk_record_signal = record_count > 1
    if bulk_record_signal and is_error_status and _is_validation_error_envelope(data):
        bulk_record_signal = False
    elif bulk_record_signal and is_error_status and not pii_values and not matched_fields:
        # A bare record-count match on an error status, with no corroborating
        # PII/field-name evidence, is too weak to trust on its own.
        bulk_record_signal = False

    exposed = bool(pii_values) or bool(matched_fields) or bulk_record_signal

    evidence_parts: list[str] = []
    if pii_values:
        evidence_parts.append(f"PII-shaped values: {pii_values[:3]}")
    if matched_fields:
        evidence_parts.append(f"sensitive fields present: {matched_fields[:5]}")
    if bulk_record_signal:
        evidence_parts.append(f"bulk record list (count={record_count})")

    return DataExposureResult(
        exposed=exposed,
        record_count=record_count,
        pii_values=pii_values,
        matched_sensitive_fields=matched_fields,
        evidence="; ".join(evidence_parts),
    )
