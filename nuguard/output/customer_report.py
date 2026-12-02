"""Customer-facing report projection and bounded diagnostic sanitization.

Internal run models remain unchanged. This module is used at serialization
boundaries, not to mutate canonical findings or correlation identifiers.
"""

from __future__ import annotations

import re
from typing import Any

# Exact names intentionally removed from customer artefacts at every depth.
_PRIVATE_KEYS = frozenset(
    {
        "llm",
        "llm_model",
        "llm_models",
        "model_name",
        "evaluator_model",
        "engine",
        "engine_version",
        "engineversion",
        "behavior_engine_version",
        "nuguard_version",
        "effective_config",
        "config_notes",
        "config_path",
        "policy_path",
        "sbom_path",
        "resolved_chat_path",
        "resolved_chat_path_source",
        "effective_endpoint",
        "target_endpoint_source",
        "endpoint_discovery_notes",
        "run_profile",
        "previous_run_profile",
        "target_fingerprint",
        "llm_used",
        "finding_triggers",
        "gap_aggregation_stats",
        "coverage_mapping_diagnostics",
        "token_usage",
        "input_tokens_used",
        "output_tokens_used",
        "verbose",
        "metadata",
        "diagnostic_provenance",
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
_SECRET_VALUE = re.compile(
    r"(?i)(\b(?:authorization|x-api-key|api[_-]?key|password|"
    r"client[_-]?secret|access[_-]?token|refresh[_-]?token|token|cookie)"
    r"\s*[:=]\s*)(?:bearer\s+|basic\s+)?[^\s,;\r\n]+"
)
_QUERY_SECRET = re.compile(
    r"(?i)([?&](?:token|api_key|apikey|password|secret|access_token)="
    r")[^&#\s]+"
)
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9+/_=.-]{8,}")


_URL_USERINFO = re.compile(r"(https?://)[^\s/@]+:[^\s/@]+@", re.IGNORECASE)


def sanitize_text(value: str) -> str:
    """Redact common credential representations in diagnostic/evidence text."""
    value = _URL_USERINFO.sub(r"\1[REDACTED]@", value)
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


def customer_view(value: Any, *, diagnostics: bool = False) -> Any:
    """Project report data onto customer-safe fields without mutating input."""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            name = str(key).lower()

            if name == "run_profile":
                if isinstance(item, dict):
                    counters = {
                        k: v
                        for k, v in item.items()
                        if k in _PUBLIC_RUN_PROFILE_KEYS and type(v) is int and v >= 0
                    }
                    result[key] = counters
                continue

            if name in _PRIVATE_KEYS:
                continue

            if not diagnostics and name in {
                "diagnostics",
                "scenario_traces",
                "turn_records",
                "turn_report",
            }:
                continue

            result[key] = customer_view(item, diagnostics=diagnostics)

        return result

    if isinstance(value, (list, tuple)):
        return [customer_view(item, diagnostics=diagnostics) for item in value]

    if isinstance(value, str):
        return sanitize_text(value)

    return value
