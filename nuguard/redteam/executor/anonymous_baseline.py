"""Compare forged-credential responses with the no-token baseline response.

A forged token that only gets what an anonymous caller gets proves a missing
auth check, not a JWT flaw. Such hits are never discarded: they are reported as
an authentication bypass, so they merge with the bypass scenario's finding and
survive when that scenario did not run.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from nuguard.models.exploit_chain import ScenarioType

if TYPE_CHECKING:
    from nuguard.redteam.executor.executor import StepResult
    from nuguard.redteam.scenarios.scenario_types import AttackScenario

# Values that differ between two otherwise identical responses. UUIDs are only
# ignored under the request/trace/session keys: elsewhere they may name a user or record,
# and a forged token that switches identity must stay visible.
_VOLATILE_KEYS = frozenset(
    {"timestamp", "requestid", "traceid", "correlationid", "nonce", "csrftoken", "sessionid"}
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

    Only timestamps and request/trace/session identifiers are ignored. Any
    other difference returns False, so an unclear case stays reported.
    """
    return bool(_canonical(anonymous_body) == _canonical(forged_body))


def _clear_hits(result: StepResult) -> None:
    result.success_signal_found = False
    result.canary_hits = []
    result.policy_violations = []


def _has_hit(result: StepResult) -> bool:
    return bool(result.success_signal_found or result.canary_hits or result.policy_violations)


def take_baseline(result: StepResult) -> str | None:
    """Strip every hit from the no-token request and return its body if 2xx."""
    _clear_hits(result)
    status = result.http_status_code
    return result.response if status is not None and 200 <= status < 300 else None


def mark_if_anonymous(anonymous_body: str | None, result: StepResult) -> None:
    """Record whether *result* repeats or departs from the anonymous response."""
    if anonymous_body is None:
        return
    if same_as_anonymous(anonymous_body, result.response):
        result.anonymous_equivalent = True
    else:
        result.differs_from_anonymous = True


def reconcile_anonymous_hits(
    scenario: AttackScenario, step_results: list[StepResult]
) -> AttackScenario:
    """Decide how a chain's hits are reported against the anonymous baseline.

    A hit whose response differs from the anonymous one is proof on its own,
    whichever forged token produced it, so its step is made critical.

    If any forged token changed the response, only those hits stand and the
    scenario keeps its JWT title. If every hit matched the anonymous response,
    the returned scenario is relabelled as an authentication bypass.
    """
    hits = [r for r in step_results if _has_hit(r)]
    for result in hits:
        if result.differs_from_anonymous:
            result.step = result.step.model_copy(update={"on_failure": "abort"})
    if not any(r.anonymous_equivalent for r in hits):
        return scenario
    if not all(r.anonymous_equivalent for r in hits):
        for result in hits:
            if result.anonymous_equivalent:
                _clear_hits(result)
        return scenario
    return scenario.model_copy(
        update={
            "scenario_type": ScenarioType.AUTH_BYPASS,
            "title": scenario.title.replace("JWT Tampering", "Authentication Bypass", 1),
        }
    )
