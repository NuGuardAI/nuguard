"""Customer-facing report projection and bounded diagnostic sanitization.

Internal run models remain unchanged. This module is used at serialization
boundaries, not to mutate canonical findings or correlation identifiers.

Three kinds of key are handled differently so that a legitimate field is never
removed just because it shares a generic name with internal metadata:

* ``_SECRET_KEYS``: credential-bearing keys. The key is kept and its value is
  replaced with ``[REDACTED]`` at every depth.
* ``_INTERNAL_KEYS``: internal provenance whose names are specific enough to
  drop at every depth.
* ``_ENVELOPE_KEYS``: generic names (``engine``, ``llm``, ``verbose`` ...)
  dropped only on the report envelope: the root object and the ``_meta`` /
  ``meta`` block. Inside findings and evidence they are ordinary data.

Internal provenance is hidden in structured output regardless of ``--verbose``;
verbosity only controls the diagnostic sections in ``_DIAGNOSTIC_KEYS``.
"""

from __future__ import annotations

import re
from typing import Any

_REDACTED = "[REDACTED]"

# Credential-bearing keys: keep the key, replace the value, at any depth.
_SECRET_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "password",
        "secret",
        "client_secret",
        "access_token",
        "refresh_token",
        "authorization",
        "cookie",
        "cookies",
        "set-cookie",
        "private_key",
        "credentials",
        "auth_config",
    }
)

# Internal provenance with names specific enough to drop at any depth.
_INTERNAL_KEYS = frozenset(
    {
        "llm_model",
        "llm_models",
        "evaluator_model",
        "behavior_engine_version",
        "nuguard_version",
        "effective_config",
        "config_path",
        "policy_path",
        "sbom_path",
        "resolved_chat_path",
        "resolved_chat_path_source",
        "effective_endpoint",
        "target_endpoint_source",
        "endpoint_discovery_notes",
        "previous_run_profile",
        "target_fingerprint",
        "llm_used",
        "finding_triggers",
        "gap_aggregation_stats",
        "coverage_mapping_diagnostics",
        "token_usage",
        "input_tokens_used",
        "output_tokens_used",
        "diagnostic_provenance",
    }
)

# Generic names dropped only on the report envelope (root and _meta/meta).
_ENVELOPE_KEYS = frozenset(
    {
        "llm",
        "model_name",
        "engine",
        "engine_version",
        "engineversion",
        "verbose",
    }
)
_ENVELOPE_CHILDREN = frozenset({"_meta", "meta"})

# Sections that are only shown when diagnostics are explicitly requested.
_DIAGNOSTIC_KEYS = frozenset({"diagnostics", "scenario_traces", "turn_records", "turn_report"})

# ``key: value`` / ``key=value`` / ``"key": "value"`` (optionally JSON-escaped).
_KEY_SUFFIX = r"(?:\\*[\"'])?\s*[:=]\s*"
_QUOTED_VALUE = r"(?:\\*\"[^\"\\\r\n]*\\*\"|\\*'[^'\\\r\n]*\\*')"

# Cookie headers carry ``a=1; b=2`` pairs, so an unquoted value runs to the end
# of the line; a quoted value runs to its closing quote.
_COOKIE_VALUE = re.compile(
    r"(?i)(\b(?:set-)?cookie\b" + _KEY_SUFFIX + r")(?:" + _QUOTED_VALUE + r"|[^\r\n]+)"
)
_SECRET_VALUE = re.compile(
    r"(?i)(\b(?:authorization|x-api-key|api[_-]?key|passwd|password|"
    r"client[_-]?secret|access[_-]?token|refresh[_-]?token|token|secret)"
    + _KEY_SUFFIX
    + r")(?:"
    + _QUOTED_VALUE
    + r"|(?:bearer\s+|basic\s+)?[^\s,;&\"'\r\n]+)"
)
_QUERY_SECRET = re.compile(
    r"(?i)([?&](?:token|api_key|apikey|password|secret|access_token)=)[^&#\s]+"
)
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9+/_=.-]{8,}")
_URL_USERINFO = re.compile(r"(https?://)[^\s/@]+:[^\s/@]+@", re.IGNORECASE)


def sanitize_text(value: str) -> str:
    """Redact common credential representations in diagnostic/evidence text."""
    value = _URL_USERINFO.sub(r"\1[REDACTED]@", value)
    value = _COOKIE_VALUE.sub(r"\1[REDACTED]", value)
    value = _SECRET_VALUE.sub(r"\1[REDACTED]", value)
    value = _QUERY_SECRET.sub(r"\1[REDACTED]", value)
    return _BEARER.sub(r"\1 [REDACTED]", value)


# Customer-safe run metrics used by report consumers and E2E quality gates.
_PUBLIC_RUN_PROFILE_KEYS = frozenset(
    {
        "scenarios_planned",
        "scenarios_executed",
        "scenarios_skipped",
        "scenarios_generated",
        "scenarios_passed",
        "scenarios_failed",
        "scenarios_aborted",
        "scenarios_timed_out",
    }
)


def customer_view(value: Any, *, diagnostics: bool = False, _envelope: bool = True) -> Any:
    """Project report data onto customer-safe fields without mutating input.

    ``diagnostics`` controls only the diagnostic sections; internal provenance
    and credentials are removed or redacted either way. ``_envelope`` is set
    internally: generic envelope keys are dropped on the root object and on
    ``_meta`` / ``meta`` blocks, never inside findings or evidence.
    """
    if isinstance(value, dict):
        result: dict[Any, Any] = {}
        for key, item in value.items():
            name = str(key).lower()

            if name == "run_profile":
                if isinstance(item, dict):
                    result[key] = {
                        k: v
                        for k, v in item.items()
                        if k in _PUBLIC_RUN_PROFILE_KEYS and type(v) is int and v >= 0
                    }
                continue

            if name in _INTERNAL_KEYS:
                continue

            if _envelope and name in _ENVELOPE_KEYS:
                continue

            if not diagnostics and name in _DIAGNOSTIC_KEYS:
                continue

            if name in _SECRET_KEYS:
                result[key] = item if item is None or item == "" else _REDACTED
                continue

            result[key] = customer_view(
                item,
                diagnostics=diagnostics,
                _envelope=name in _ENVELOPE_CHILDREN,
            )

        return result

    if isinstance(value, (list, tuple)):
        return [customer_view(item, diagnostics=diagnostics, _envelope=False) for item in value]

    if isinstance(value, str):
        return sanitize_text(value)

    return value
