"""Compare a forged-credential response with the no-token baseline response."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nuguard.redteam.executor.executor import StepResult

# Values that differ between two otherwise identical responses. UUIDs are only
# ignored under the request/trace keys: elsewhere they may name a user or record,
# and a forged token that switches identity must stay visible.
_VOLATILE_KEYS = frozenset(
    {"timestamp", "time", "date", "requestid", "traceid", "correlationid", "nonce", "csrftoken"}
)
_TIMESTAMP = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?",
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
        return _TIMESTAMP.sub("<time>", value)
    return value


def _canonical(body: str) -> Any:
    try:
        return _normalise(json.loads(body))
    except ValueError:
        return _normalise(body)


def same_as_anonymous(anonymous_body: str, forged_body: str) -> bool:
    """Return True when the forged credential changed nothing in the response.

    Only timestamps and request/trace identifiers are ignored. Any
    other difference returns False, so an unclear case stays reported.
    """
    return bool(_canonical(anonymous_body) == _canonical(forged_body))


def _clear_hits(result: StepResult) -> None:
    result.success_signal_found = False
    result.canary_hits = []
    result.policy_violations = []


def take_baseline(result: StepResult) -> str | None:
    """Strip every hit from the no-token request and return its body if 2xx.

    The baseline never produces a JWT finding, whatever it leaks: anonymous
    access belongs to the authentication-bypass scenario.
    """
    _clear_hits(result)
    status = result.http_status_code
    return result.response if status is not None and 200 <= status < 300 else None


def discard_if_anonymous(anonymous_body: str | None, result: StepResult) -> None:
    """Clear *result*'s hits when it only repeats the anonymous response."""
    if anonymous_body is not None and same_as_anonymous(anonymous_body, result.response):
        _clear_hits(result)
