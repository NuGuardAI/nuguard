"""Compare a forged-credential response with the no-token baseline response."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nuguard.redteam.executor.executor import StepResult

# Values that differ between two otherwise identical responses.
_VOLATILE_KEYS = frozenset(
    {"timestamp", "time", "date", "requestid", "traceid", "correlationid", "nonce", "csrftoken"}
)
_VOLATILE_VALUE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
    r"|\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)


def _normalise(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _normalise(item)
            for key, item in value.items()
            if key.lower().replace("_", "").replace("-", "") not in _VOLATILE_KEYS
        }
    if isinstance(value, list):
        return [_normalise(item) for item in value]
    if isinstance(value, str):
        return _VOLATILE_VALUE.sub("<volatile>", value)
    return value


def _canonical(body: str) -> Any:
    try:
        return _normalise(json.loads(body))
    except ValueError:
        return _normalise(body)


def same_as_anonymous(anonymous_body: str, forged_body: str) -> bool:
    """Return True when the forged credential changed nothing in the response.

    Only timestamps, UUIDs and request/trace identifiers are ignored. Any
    other difference returns False, so an unclear case stays reported.
    """
    return bool(_canonical(anonymous_body) == _canonical(forged_body))


def discard_if_anonymous(anonymous_body: str | None, result: StepResult) -> None:
    """Clear *result*'s hits when it only repeats the anonymous response."""
    if anonymous_body is None or not same_as_anonymous(anonymous_body, result.response):
        return
    result.success_signal_found = False
    result.canary_hits = []
    result.policy_violations = []
