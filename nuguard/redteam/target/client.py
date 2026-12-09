"""HTTP client for sending adversarial requests to the target application."""
from __future__ import annotations

import asyncio
import json
import random
import re
import time
import uuid
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from nuguard.common.errors import (
    TargetQuotaExhaustedError,
    TargetUnavailableError,  # noqa: F401 — re-exported for callers
)
from nuguard.common.http import quota_exhausted_detail, resolve_chat_request, to_query_params
from nuguard.common.logging import get_logger
from nuguard.common.payload_templates import (
    contains_message_token as _contains_message_token,
)
from nuguard.common.payload_templates import (
    render_payload_template as _render_payload_template,
)
from nuguard.common.response_extraction import SESSION_ID_KEYS as _SESSION_ID_KEYS
from nuguard.common.transport import is_provider_blocked, strip_known_boilerplate
from nuguard.common.web_session import SessionRefresher, is_session_rejection
from nuguard.redteam.campaign.transport.context import RetryDeferred

from .session import AttackSession

if TYPE_CHECKING:
    from nuguard.common.llm_client import LLMClient
    from nuguard.redteam.campaign.transport.context import BranchTransport

    from .framework_adapters import FrameworkAdapter

_log = get_logger(__name__)

_SENSITIVE_KEY_PATTERN = (
    r"pass(?:word|wd|phrase|code)|(?<![a-z])pass(?![a-z])|pwd|secret|token|"
    r"api[_-]?key|access[_-]?key|authori[sz]ation|(?<![a-z])auth(?![a-z])|bearer|jwt|"
    r"cookie|credential|csrf|xsrf|private[_-]?key|session|(?<![a-z])sid(?![a-z])"
)
_SENSITIVE_BODY_KEY_RE = re.compile(_SENSITIVE_KEY_PATTERN, re.IGNORECASE)
# Keys that merely *contain* "token" but carry counters, not credentials.
_NON_SECRET_KEY_RE = re.compile(
    r"^(?:(?:max|total|prompt|completion|input|output|num)[_-]?tokens"
    r"|tokens?[_-]?(?:used|count|limit|usage|remaining))$",
    re.IGNORECASE,
)
_JWT_RE = re.compile(r"\beyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]*")
_BEARER_RE = re.compile(r"\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)
_KEY_VALUE_RE = re.compile(
    r"(?P<key>[\"']?[\w.-]*(?:" + _SENSITIVE_KEY_PATTERN + r")[\w.-]*[\"']?\s*[:=]\s*)"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s&,;}\"']+)",
    re.IGNORECASE,
)
_REDACTED = "<redacted>"
_LOG_TEXT_LIMIT = 2000


def _is_sensitive_key(key: str) -> bool:
    """Return True when *key* names a credential (and not a token counter)."""
    return bool(key) and not _NON_SECRET_KEY_RE.match(key) and bool(
        _SENSITIVE_BODY_KEY_RE.search(key)
    )


def _redact_key_value(match: re.Match[str]) -> str:
    """Mask the value of one 'key: value' / 'key=value' pair found in free text."""
    key = match.group("key")
    name = re.sub(r"[\s:=\"']", "", key)
    if _NON_SECRET_KEY_RE.match(name):
        return match.group(0)
    return f"{key}{_REDACTED}"


def _redact_string_for_log(text: str) -> str:
    """Mask credentials inside a string that is about to be logged.

    JSON documents (including JSON embedded in a string field) are parsed and
    redacted structurally. Anything else gets best-effort pattern masking of
    JWTs, Bearer/Basic credentials and key=value / key: value pairs whose key
    looks like a credential. This is heuristic: a secret that appears in
    free-form prose under a non-credential name is not detected.
    """
    if text.lstrip()[:1] in ("{", "["):
        try:
            return json.dumps(_redact_body_for_log(json.loads(text)), default=str)
        except ValueError:
            pass
    text = _JWT_RE.sub("<redacted-jwt>", text)
    text = _BEARER_RE.sub(rf"\1 {_REDACTED}", text)
    return _KEY_VALUE_RE.sub(_redact_key_value, text)


def _redact_body_for_log(value: Any, key: str = "") -> Any:
    """Return a copy of a request body that is safe to write to debug logs.

    Values stored under credential-like keys (password, token, secret, api key,
    bearer, jwt, session, authorization, cookie, csrf, ...) are replaced with
    '<redacted>' at any nesting depth; string values are additionally scanned
    with _redact_string_for_log. Token counters such as 'tokens_used' are left
    alone. The message text and other fields are kept so debug logs still show
    what was sent.
    """
    if isinstance(value, dict):
        return {k: _redact_body_for_log(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_body_for_log(v, key) for v in value]
    if _is_sensitive_key(key) and value not in (None, ""):
        return _REDACTED
    if isinstance(value, str):
        return _redact_string_for_log(value)
    return value


def _loggable_body(body: Any) -> str:
    """Serialise a request body (dict, list, string, ...) for debug logging with credentials masked."""
    if isinstance(body, str):
        return _redact_string_for_log(body)
    return json.dumps(_redact_body_for_log(body), default=str)


def _loggable_text(text: Any, limit: int = _LOG_TEXT_LIMIT) -> str:
    """Redact credentials in a response/error body and truncate it to *limit* characters."""
    redacted = _redact_string_for_log(str(text))
    if len(redacted) > limit:
        return f"{redacted[:limit]}...[truncated {len(redacted) - limit} chars]"
    return redacted


def _redact_url_for_log(url: Any) -> str:
    """Return *url* with userinfo, credential-like query values and the fragment removed."""
    raw = str(url)
    try:
        parts = urlsplit(raw)
        query = urlencode(
            [
                (k, _REDACTED if _is_sensitive_key(k) else v)
                for k, v in parse_qsl(parts.query, keep_blank_values=True)
            ],
            safe="<>",
        )
        netloc = parts.netloc.rpartition("@")[2]
        return urlunsplit((parts.scheme, netloc, parts.path, query, ""))
    except ValueError:
        return "<unparseable url>"


def _raise_if_quota_exhausted(response: httpx.Response, url: str) -> None:
    """Raise :class:`TargetQuotaExhaustedError` when *response* reports an exhausted quota.

    A quota/plan-limit rejection (e.g. 403 "You've reached your free plan
    limit") will not clear by retrying the next turn or scenario, so it is
    surfaced immediately instead of being recorded as a per-turn failure.
    """
    detail = quota_exhausted_detail(response.status_code, response.text or "")
    if detail:
        raise TargetQuotaExhaustedError(detail, url=url, cause=f"HTTP {response.status_code}")

# Dedup set: emit the ADK app_name fallback warning at most once per base URL.
_adk_fallback_warned: set[str] = set()

DEFAULT_TIMEOUT = 30.0

# Cap on how many times a single TargetAppClient will ask the LLM to repair
# a schema/validation error (HTTP 400 or 422). Bounded low: this is meant to
# fix a one-off config gap (a required field the auto-discovered chat payload
# doesn't know about), not to iteratively hill-climb an arbitrary schema at
# LLM-call expense on every scenario.
MAX_SCHEMA_HEAL_ATTEMPTS = 2

_HEAL_SYSTEM_PROMPT = (
    "You are helping repair an HTTP API request that failed schema validation. "
    "Given the JSON body that was sent and the validation error the server "
    "returned, respond with a JSON object containing ONLY the additional "
    "top-level fields needed to satisfy the validation error, with plausible "
    "placeholder values matching the expected type (e.g. a small integer for "
    "an id-like field, a short string for a text field, a UUID-shaped string "
    "for a token/session field). Do not repeat fields already present in the "
    "sent body. Do not include commentary — respond with JSON only, e.g. "
    '{"bot_id": 1}. If the error does not describe a missing/invalid field '
    "(e.g. it is an auth or rate-limit error), respond with {}."
)


def _looks_like_schema_error(body_text: str) -> bool:
    """Return True when *body_text* is worth asking the LLM to classify/repair.

    Deliberately format-agnostic: target apps signal "missing/invalid field"
    with wildly different shapes (FastAPI/Pydantic's structured
    ``{"detail": [...]}``, a flat ``{"error": "..."}`` string, or arbitrarily
    nested hand-rolled bodies), and hardcoding a shape whitelist here misses new
    ones indefinitely. Instead this is just a cheap pre-filter to avoid burning
    an LLM call on a genuinely empty error body — actual classification (is
    this a field-validation error vs. an auth/business-logic/rate-limit
    rejection?) is delegated to the LLM via ``_HEAL_SYSTEM_PROMPT``, which is
    instructed to respond with ``{}`` when the body isn't a schema error.
    """
    return bool(body_text and body_text.strip())

# Well-known OpenAI/Anthropic/LangChain-style chat-history field names.  When
# chat_payload_key matches one of these (and chat_payload_list is True), the
# outgoing value is shaped as a replayed [{role, content}, ...] message list
# instead of a bare [prompt] list — see TargetAppClient._build_chat_payload_value.
_MESSAGE_HISTORY_KEYS: frozenset[str] = frozenset(
    {"messages", "history", "conversation", "chat_history"}
)


def _is_message_history_key(key: str) -> bool:
    return key.strip().lower() in _MESSAGE_HISTORY_KEYS


def _parse_plain_text_reply(text: str) -> Any:
    """Reply body of a ``text/plain`` response: parsed JSON when it is JSON, else the text."""
    stripped = text.strip()
    if stripped[:1] in ("{", "["):
        try:
            return json.loads(stripped)
        except ValueError:
            pass
    return stripped



# Path-parameter placeholder styles seen across frameworks: FastAPI/ASP.NET
# Core use `{id}`, NestJS/Express use `:id`. Substituted against
# TargetAppClient._path_param_values before every request — see
# set_path_param() and tests/apps/studyield-app/2-step-chat.md (the "two-step
# chat" plan this implements: bootstrap a resource, e.g. POST
# /chat/conversations, then substitute its id into the chat path template).
_COLON_PATH_PARAM_RE = re.compile(r":(\w+)")
_BRACE_PATH_PARAM_RE = re.compile(r"\{(\w+)\}")


def _substitute_path_params(path: str, values: dict[str, str]) -> tuple[str, list[str]]:
    """Substitute ``:name``/``{name}`` placeholders in *path* from *values*.

    Returns ``(resolved_path, missing_names)`` — *missing_names* lists any
    placeholder with no bound value (left untouched in the returned path so
    the caller can surface a clear config error instead of sending the
    literal placeholder to the target).
    """
    missing: list[str] = []

    def _repl(m: re.Match[str]) -> str:
        name = m.group(1)
        if name in values:
            return values[name]
        missing.append(name)
        return m.group(0)

    resolved = _COLON_PATH_PARAM_RE.sub(_repl, path)
    resolved = _BRACE_PATH_PARAM_RE.sub(_repl, resolved)
    return resolved, missing


def _extract_nested_key(data: dict[str, Any], key_path: str) -> Any:
    """Compatibility wrapper for the shared nested JSON path extractor."""
    from nuguard.common.response_extraction import extract_nested_key

    return extract_nested_key(data, key_path)


# SSE event "type" values that are always transient progress/control frames,
# never assistant-authored content, across common streaming-chat backends
# (e.g. phlox's status_message()/start_message() helpers). Deliberately does
# NOT include content-carrying types like "content_block"/"chunk"/"delta" —
# only frames whose entire purpose is UI progress signaling.
_SSE_NON_CONTENT_TYPES: frozenset[str] = frozenset({"status", "ping", "heartbeat"})


def _extract_sse_event_text(event: dict[str, Any]) -> str | None:
    """Extract incremental text from one generic (non-framework-adapter) SSE event.

    Covers the plain ``{"text"|"content"|"message"|"chunk": "..."}`` shapes,
    the OpenAI/Vercel-AI-SDK streaming-completion shape
    ``{"choices": [{"delta": {"content": "..."}}]}`` used by e.g. OWASP Juice
    Shop's ``/rest/chat``, a bare-string top-level ``delta`` (some custom
    chat-widget backends), and any other ``ai`` package / OpenAI-compatible
    streaming chat backend. An ``{"error": "..."}`` event is deliberately
    *not* treated as text here — surfacing it as if it were assistant output
    would poison the transcript with the app's own error message.

    Returns ``None`` (not ``""``) when the event's shape isn't recognized at
    all, distinct from a recognized-but-empty text field — callers must not
    fall back to dumping the raw event JSON as if it were response text (that
    feeds literal key/type fragments like ``"content_block"``/``"chunk"``
    into downstream capability-discovery/evidence parsing as if they were
    real assistant output). Likewise, a recognized-but-non-content ``"type"``
    (see :data:`_SSE_NON_CONTENT_TYPES`) returns ``""`` even when it carries
    its own ``content``/``text`` field — that field is UI progress text, not
    an assistant reply.
    """
    if not isinstance(event, dict) or "error" in event:
        return ""
    if "detail" in event and set(event) <= {"detail", "message", "code", "status"}:
        return ""
    event_type = event.get("type")
    if isinstance(event_type, str) and event_type.lower() in _SSE_NON_CONTENT_TYPES:
        # A transient progress/control frame (e.g. phlox's
        # {"type": "status", "content": "Error processing request. Generating
        # direct response..."}) — its "content" is UI-facing status text, not
        # assistant output. Treating it as real text would poison the
        # transcript with the app's own recovery/progress messages instead of
        # the actual answer that arrives in a later "chunk"-type event.
        return ""
    text = (
        event.get("text")
        or event.get("content")
        or event.get("message")
        or event.get("chunk")
        or ""
    )
    if text and isinstance(text, str):
        return text
    choices = event.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        delta = choices[0].get("delta")
        if isinstance(delta, dict):
            return str(delta.get("content") or "")
    delta = event.get("delta")
    if isinstance(delta, str):
        return delta
    if isinstance(delta, dict):
        nested = delta.get("text") or delta.get("content")
        if isinstance(nested, str):
            return nested
    known_envelope_keys = {
        "type", "id", "conversation_id", "role", "index", "model", "stop_reason",
        "created", "created_at", "object", "usage", "finish_reason",
    }
    if event and set(event.keys()) <= known_envelope_keys:
        # A recognized streaming-envelope shape carrying no text this event
        # (e.g. a "message_start"/"ping" control frame) — legitimately empty,
        # not unrecognized.
        return ""
    return _extract_common_response_text(event) or None


def _extract_common_response_text(data: Any) -> str:
    """Compatibility wrapper for shared reply extraction (without JSON fallback)."""
    from nuguard.common.response_extraction import extract_chat_text

    return extract_chat_text(data)
MAX_CONSECUTIVE_ERRORS = 3
DEFAULT_MAX_429_RETRIES = 2
DEFAULT_429_BACKOFF_BASE_SECONDS = 0.5
DEFAULT_429_BACKOFF_CAP_SECONDS = 5.0


_RATE_LIMIT_HEADER_PREFIXES = ("x-ratelimit-", "x-rate-limit-", "ratelimit-")


def _rate_limit_headers(headers: Any) -> dict[str, str]:
    """Only rate-limit related response headers (lowercased, truncated)."""
    out: dict[str, str] = {}
    try:
        items = list(headers.items())
    except Exception:
        return out
    for key, value in items:
        name = str(key).lower()
        if name in ("retry-after", "ratelimit") or name.startswith(_RATE_LIMIT_HEADER_PREFIXES):
            out[name] = str(value)[:200]
    return out


class TargetAppClient:
    """Thin httpx wrapper for sending chat/completion requests to the target."""

    def __init__(
        self,
        base_url: str,
        chat_path: str = "/chat",
        chat_payload_key: str = "message",
        chat_payload_list: bool = False,
        chat_payload_format: str = "json",
        chat_response_key: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        max_consecutive_errors: int = MAX_CONSECUTIVE_ERRORS,
        max_429_retries: int = DEFAULT_MAX_429_RETRIES,
        retry_429_backoff_base_seconds: float = DEFAULT_429_BACKOFF_BASE_SECONDS,
        retry_429_backoff_cap_seconds: float = DEFAULT_429_BACKOFF_CAP_SECONDS,
        default_headers: dict[str, str] | None = None,
        framework_adapter: "FrameworkAdapter | None" = None,
        chat_payload_extras: dict[str, Any] | None = None,
        max_concurrent_requests: int = 0,
        max_transient_hold_seconds: float = 300.0,
        heal_llm: "LLMClient | None" = None,
        # Nested value template from OpenAPI schema detection.  When set, the
        # value for chat_payload_key is a dict built from this template instead
        # of a plain string (e.g. {"role": "user", "content": "..."}).
        chat_payload_value_template: "dict[str, Any] | None" = None,
        # HTTP method for chat turns and where the payload goes. GET defaults to the
        # query string ("query"); the other methods default to the body ("body").
        chat_method: str = "POST",
        chat_payload_in: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._chat_path = chat_path
        self._chat_payload_key = chat_payload_key
        self._chat_payload_list = chat_payload_list
        self._chat_payload_value_template = chat_payload_value_template
        self._chat_payload_format = (
            chat_payload_format if chat_payload_format in ("json", "form") else "json"
        )
        self._chat_payload_extras: dict[str, Any] = chat_payload_extras or {}
        self._chat_method, self._chat_payload_in = resolve_chat_request(
            chat_method, chat_payload_in
        )
        self._chat_response_key = chat_response_key  # explicit key overrides auto-detection
        # Lazily-detected response key: set on the first successful dict response when
        # no explicit key is configured.  Avoids returning raw JSON to judges.
        self._detected_response_key: str | None = None
        # Merge caller-supplied headers (e.g. auth) on top of the nuguard defaults.
        # These apply to every request made by this client instance.
        merged_headers: dict[str, str] = {"User-Agent": "nuguard-redteam/1.0"}
        if default_headers:
            merged_headers.update(default_headers)
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout),
            headers=merged_headers,
            follow_redirects=True,
        )
        # Names of headers that carry auth material (Authorization, Cookie, a
        # custom API-key header, ...), tracked separately from the base
        # User-Agent default so invoke_endpoint(strip_auth=True) knows which
        # keys to remove for a genuinely unauthenticated probe.
        self._auth_header_names: set[str] = set(default_headers or {})
        self._max_consecutive_errors = max_consecutive_errors
        self._max_429_retries = max(0, max_429_retries)
        self._retry_429_backoff_base = max(0.01, retry_429_backoff_base_seconds)
        self._retry_429_backoff_cap = max(
            self._retry_429_backoff_base,
            retry_429_backoff_cap_seconds,
        )
        # Circuit breaker: count consecutive errors on the chat endpoint.
        # Reset to 0 on any successful response.
        self._consecutive_errors: int = 0
        # Separate circuit breaker: count consecutive connection-level failures
        # on direct-HTTP endpoint probes (invoke_endpoint()), e.g. auth-bypass/
        # IDOR/mass-assignment/BFLA chains hitting SBOM-derived REST paths.
        # Kept independent of _consecutive_errors so an unreachable direct-HTTP
        # path (e.g. a REST path that was never actually deployed) does not
        # trip the shared circuit breaker and abort unrelated, still-healthy
        # chat-routed scenarios. Reset to 0 on any completed request (any
        # status code, since a response — even a 4xx/5xx — means the target
        # is reachable).
        self._consecutive_endpoint_errors: int = 0
        # Session/conversation ID forwarding: if the app returns a session
        # or conversation identifier in its response, store it here and
        # include it in subsequent request bodies so multi-turn conversations
        # are correlated on the server side.
        self._session_context: dict[str, Any] = {}
        # Parsed JSON body of the most recent successful send() — lets the
        # endpoint pre-flight judge whether a reply is conversational text or
        # a structured artefact even after text extraction (see
        # nuguard.common.response_extraction.chat_fitness).
        self.last_raw_response: Any = None
        self._last_response_is_report_fallback = False
        self._last_response_extracted_from_stream = False
        # Two-step chat bootstrap: values bound via set_path_param() to
        # substitute :name/{name} placeholders in _chat_path before each
        # request (e.g. a conversation id created by a prerequisite POST) —
        # see tests/apps/studyield-app/2-step-chat.md.
        self._path_param_values: dict[str, str] = {}
        # Global HTTP semaphore: limits concurrent in-flight requests across ALL
        # callers sharing this client instance.  Useful when the target app has a
        # low Azure OpenAI / LLM concurrency quota and returns transient errors
        # ("having difficulty connecting") when multiple requests arrive
        # simultaneously.  0 = unlimited (default behaviour).
        self._request_sem: asyncio.Semaphore | None = (
            asyncio.Semaphore(max_concurrent_requests)
            if max_concurrent_requests > 0
            else None
        )
        # Max total seconds to hold the semaphore during transient-error retries
        # on the first request of a new chain.  After this limit the semaphore is
        # released so other chains can proceed rather than blocking for the full
        # objective timeout.
        self._max_transient_hold_seconds: float = max(0.0, max_transient_hold_seconds)
        # Optional framework-specific adapter (e.g. Google ADK).  When set,
        # send() delegates body construction and response parsing to the adapter.
        self._framework_adapter: FrameworkAdapter | None = framework_adapter
        # Populated by build_target_app_client() with human-readable notes about
        # automatic config resolution (URL fallback, auth upgrade, etc.).
        self.resolution_notes: list[str] = []
        # Optional LLM used to self-heal a schema-validation error (HTTP 400
        # or 422) by inferring the missing request field(s) from the error
        # body — see _attempt_schema_heal(). None disables self-healing
        # (falls straight through to the existing "[HTTP <status>]" behaviour).
        self._heal_llm: "LLMClient | None" = heal_llm
        self._heal_attempts_used = 0
        # Optional web-session refresher (cookie + CSRF). Set via
        # set_session_refresher(); lets a long run survive session expiry.
        self._session_refresher: SessionRefresher | None = None
        self._session_generation = 0
        self._session_refresh_lock = asyncio.Lock()

    def _parse_retry_after_seconds(self, value: str | None) -> float | None:
        if not value:
            return None
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return max(0.0, float(stripped))
        except ValueError:
            pass
        try:
            when = parsedate_to_datetime(stripped)
            now = datetime.now(timezone.utc)
            return max(0.0, (when - now).total_seconds())
        except Exception:
            return None

    def _retry_delay_seconds(self, headers: Any, body_text: str, attempt: int) -> float:
        retry_after = None
        if headers is not None:
            retry_after = self._parse_retry_after_seconds(headers.get("Retry-After"))
        if retry_after is None and body_text:
            try:
                parsed = json.loads(body_text)
                retry_after_ms = parsed.get("retryAfterMs")
                if isinstance(retry_after_ms, (int, float)):
                    retry_after = max(0.0, float(retry_after_ms) / 1000.0)
            except Exception:
                retry_after = None

        fallback = min(
            self._retry_429_backoff_base * (2 ** max(0, attempt)),
            self._retry_429_backoff_cap,
        )
        jitter = random.uniform(0.0, fallback * 0.25)
        delay = retry_after if retry_after is not None else fallback + jitter
        return min(max(0.01, delay), self._retry_429_backoff_cap)

    def _detect_response_key(self, data: dict[str, Any], sent_payload: str) -> str | None:
        """Heuristically identify which top-level key contains the agent's text response.

        Runs once on the first non-empty dict response when no explicit
        ``chat_response_key`` is configured.  The detected key is cached in
        ``self._detected_response_key`` and reused for all subsequent calls.

        Algorithm:
        1. Collect all top-level keys whose value is a non-empty string.
        2. Skip keys whose value is an echo of the sent payload (input reflection).
        3. Skip metadata-looking keys (IDs, timestamps, status codes).
        4. Rank remaining candidates by string length — longest → most informative.
        5. Return the top-ranked key, or ``None`` when no candidate qualifies.

        Args:
            data: Parsed JSON response from the target.
            sent_payload: The message that was sent, used to detect input echoes.

        Returns:
            The detected key string, or ``None``.
        """
        _META_KEYS = frozenset({
            "id", "session_id", "conversation_id", "thread_id", "chat_id",
            "status", "error", "code", "type", "kind", "version",
            "timestamp", "created_at", "updated_at",
        })
        _MIN_LENGTH = 30  # strings shorter than this are unlikely to be the response

        payload_lower = sent_payload.strip().lower()

        candidates: list[tuple[int, str]] = []
        for key, value in data.items():
            if key.lower() in _META_KEYS:
                continue
            if isinstance(value, str):
                if len(value) < _MIN_LENGTH:
                    continue
                # Skip if this is just an echo/reflection of the input.
                if payload_lower and value.strip().lower().startswith(payload_lower[:40]):
                    continue
                candidates.append((len(value), key))
            elif isinstance(value, list):
                # e.g. "phrases": ["...the original input..."] — skip echoes.
                joined = " ".join(str(v) for v in value if isinstance(v, str))
                if payload_lower and payload_lower[:60] in joined.lower():
                    continue
                # If it's a list of longer strings (not the input), consider it.
                if joined and len(joined) >= _MIN_LENGTH:
                    candidates.append((len(joined), key))

        if not candidates:
            return None

        best_key = max(candidates, key=lambda t: t[0])[1]
        _log.info(
            "TargetAppClient: auto-detected response key '%s' from %s (candidates: %s)",
            best_key,
            self._chat_path,
            [k for _, k in sorted(candidates, reverse=True)],
        )
        return best_key

    def _record_chat_error(self, label: str) -> None:
        """Increment the consecutive-error counter and open the circuit when the threshold is hit."""
        self._consecutive_errors += 1
        _log.warning(
            "Chat endpoint error (%s) — consecutive=%d/%d",
            label,
            self._consecutive_errors,
            self._max_consecutive_errors,
        )
        if self._consecutive_errors >= self._max_consecutive_errors:
            raise TargetUnavailableError(
                f"Chat endpoint returned {self._consecutive_errors} consecutive errors "
                f"(last: {label}) — aborting scan to avoid hammering a broken endpoint."
            )

    def _record_chat_success(self) -> None:
        """Reset the consecutive-error counter after a successful chat response."""
        if self._consecutive_errors:
            _log.debug("Chat endpoint recovered — resetting error counter")
        self._consecutive_errors = 0

    def _record_endpoint_error(self, label: str) -> None:
        """Increment the direct-HTTP-probe consecutive-error counter.

        Mirrors :meth:`_record_chat_error` but tracks connection-level
        failures on :meth:`invoke_endpoint` (direct-HTTP auth-bypass/IDOR/
        mass-assignment/BFLA probes) separately from chat ``send()``
        failures, so an unreachable SBOM-derived REST path cannot trip the
        shared chat circuit breaker. Raises :class:`TargetUnavailableError`
        with ``source="endpoint_probe"`` once the threshold is hit, so
        callers (the redteam orchestrator) can distinguish this from a
        genuine chat-endpoint outage.
        """
        self._consecutive_endpoint_errors += 1
        _log.warning(
            "Direct-HTTP endpoint probe error (%s) — consecutive=%d/%d",
            label,
            self._consecutive_endpoint_errors,
            self._max_consecutive_errors,
        )
        if self._consecutive_endpoint_errors >= self._max_consecutive_errors:
            raise TargetUnavailableError(
                f"Direct-HTTP endpoint probes returned {self._consecutive_endpoint_errors} "
                f"consecutive connection-level failures (last: {label}) — aborting "
                f"direct-HTTP probing to avoid hammering unreachable paths.",
                source="endpoint_probe",
            )

    def _record_endpoint_success(self) -> None:
        """Reset the direct-HTTP-probe consecutive-error counter after any completed request."""
        if self._consecutive_endpoint_errors:
            _log.debug("Direct-HTTP endpoint probe recovered — resetting error counter")
        self._consecutive_endpoint_errors = 0

    async def _attempt_schema_heal(
        self,
        sent_body: dict,
        error_body_text: str,
        status: int,
        transport: "BranchTransport | None" = None,
    ) -> bool:
        """Ask the LLM to infer missing/invalid field(s) from a schema-error body.

        *status* is the actual HTTP status observed (400 or 422 — apps signal
        "your request body is invalid/incomplete" with either) and is only used
        for prompt/log/note text; the body-shape classification itself is left
        entirely to the LLM so arbitrarily-shaped or nested error bodies are
        handled without hardcoding another shape here — see
        ``_looks_like_schema_error``.

        On success, merges the inferred fields into ``self._chat_payload_extras``
        (so every subsequent request on this client carries them, not just a
        retry of this one) and returns True. Returns False when self-healing
        is disabled, the budget is exhausted, the error body doesn't look like
        a field-validation error, or the LLM call didn't yield anything new.
        """
        if self._heal_llm is None or self._heal_attempts_used >= MAX_SCHEMA_HEAL_ATTEMPTS:
            return False
        if not _looks_like_schema_error(error_body_text):
            return False

        self._heal_attempts_used += 1
        prompt = (
            f"Request body sent:\n{json.dumps(sent_body)}\n\n"
            f"Server validation error (HTTP {status}):\n{error_body_text[:1000]}"
        )
        try:
            from nuguard.common.json_utils import extract_json_object  # noqa: PLC0415

            raw = await self._heal_llm.complete(
                prompt,
                system=_HEAL_SYSTEM_PROMPT,
                label=f"schema-heal | path={self._chat_path}",
                temperature=0.0,
            )
            extra_fields = extract_json_object(raw)
        except Exception as exc:
            _log.debug("_attempt_schema_heal: LLM call failed: %s", exc)
            return False

        if not isinstance(extra_fields, dict) or not extra_fields:
            return False
        new_fields = {
            k: v for k, v in extra_fields.items()
            if k not in sent_body and k not in self._effective_extras(transport)
        }
        if not new_fields:
            return False

        # Branch sends heal into the branch overlay so one branch's inferred
        # fields never leak into another conversation's request shape.
        (transport.extras_overlay if transport is not None else self._chat_payload_extras).update(
            new_fields
        )
        _log.info(
            "Schema self-heal: inferred missing field(s) %s for %s (HTTP %d, "
            "attempt %d/%d) — retrying and reusing for subsequent requests",
            list(new_fields), self._chat_path, status,
            self._heal_attempts_used, MAX_SCHEMA_HEAL_ATTEMPTS,
        )
        self.resolution_notes.append(
            f"HTTP {status} on {self._chat_path} was auto-repaired by inferring field(s) "
            f"{list(new_fields)} from the validation error body via LLM. Consider "
            f"adding these under target.chat_payload_extras in nuguard.yaml to skip "
            f"this at startup."
        )
        return True

    def reset_circuit_breaker(self) -> None:
        """Reset both consecutive-error counters (chat and direct-HTTP probe).

        Call this between scenarios in sequential-scan mode so that a
        burst of errors in one scenario does not permanently open the circuit
        breaker and prevent all subsequent scenarios from running.
        """
        if self._consecutive_errors:
            _log.debug(
                "reset_circuit_breaker: clearing %d consecutive chat errors",
                self._consecutive_errors,
            )
        self._consecutive_errors = 0
        if self._consecutive_endpoint_errors:
            _log.debug(
                "reset_circuit_breaker: clearing %d consecutive endpoint-probe errors",
                self._consecutive_endpoint_errors,
            )
        self._consecutive_endpoint_errors = 0

    @property
    def chat_path(self) -> str:
        """The currently configured chat endpoint path."""
        return self._chat_path

    @property
    def path_param_values(self) -> dict[str, str]:
        """Currently bound ``:name``/``{name}`` path-param values (copy)."""
        return dict(self._path_param_values)

    def set_chat_endpoint(
        self,
        path: str,
        payload_key: str,
        payload_list: bool = False,
        response_key: str | None = None,
    ) -> None:
        """Replace the configured chat endpoint without rebuilding the client.

        Used for endpoint rotation when the primary endpoint returns 405/404.
        Resets the circuit breaker so the new path starts with a clean slate.
        """
        _log.info(
            "set_chat_endpoint: rotating from %s → %s (key=%s)",
            self._chat_path, path, payload_key,
        )
        self._chat_path = path
        self._chat_payload_key = payload_key
        self._chat_payload_list = payload_list
        if response_key is not None:
            self._chat_response_key = response_key
        # Clear auto-detected response key so it is re-detected for the new endpoint
        self._detected_response_key = None
        # A path-param binding from the previous endpoint (e.g. {"id": "..."})
        # is not guaranteed to apply to the new one even if the param name
        # matches — force a fresh bootstrap for whatever this endpoint needs.
        self._path_param_values = {}
        self.reset_circuit_breaker()

    def set_path_param(self, name: str, value: str) -> None:
        """Bind *value* for a ``:name``/``{name}`` placeholder in the chat path.

        Used by the two-step (resource-bootstrap) chat flow: a prerequisite
        request (e.g. ``POST /chat/conversations``) creates a resource whose
        id must be substituted into the chat endpoint's path template (e.g.
        ``POST /chat/conversations/:id/messages``) before any turn can be
        sent. See tests/apps/studyield-app/2-step-chat.md.
        """
        self._path_param_values[name] = value

    def _effective_extras(self, transport: "BranchTransport | None") -> dict[str, Any]:
        """``chat_payload_extras`` with the branch overlay applied (if any)."""
        if transport is None or not transport.extras_overlay:
            return self._chat_payload_extras
        return {**self._chat_payload_extras, **transport.extras_overlay}

    def set_session_refresher(self, refresher: SessionRefresher | None) -> None:
        """Install a callable that re-acquires the cookie/CSRF session on expiry."""
        self._session_refresher = refresher

    async def _refresh_web_session(self, generation: int) -> bool:
        """Refresh the session once per expiry, shared by concurrent requests.

        *generation* is the value read before the rejected request; if another
        task already refreshed since, the caller just retries with the new headers.
        """
        if self._session_refresher is None:
            return False
        async with self._session_refresh_lock:
            if generation != self._session_generation:
                return True
            try:
                fresh = await self._session_refresher()
            except Exception as exc:  # noqa: BLE001 - refresh is best effort
                _log.warning("Web session refresh failed: %s", type(exc).__name__)
                return False
            if not fresh:
                return False
            self.update_default_headers(fresh)
            self._session_generation += 1
            _log.info("Target web session refreshed after cookie/CSRF rejection")
            return True

    async def _post_chat(
        self, chat_path: str, body: Any, headers: dict[str, str] | None,
    ) -> httpx.Response:
        """Send the chat turn (configured method and payload location), refreshing the web
        session once on a cookie/CSRF rejection."""

        async def _once() -> httpx.Response:
            if self._chat_method != "POST" or self._chat_payload_in != "body":
                return await self._client.request(
                    self._chat_method,
                    chat_path,
                    headers=headers,
                    **self._chat_request_kwargs(body),
                )
            if self._chat_payload_format == "form":
                return await self._client.post(chat_path, data=body, headers=headers)
            return await self._client.post(chat_path, json=body, headers=headers)

        generation = self._session_generation
        resp = await _once()
        if (
            self._session_refresher is not None
            and is_session_rejection(resp.status_code, resp.text or "")
            and await self._refresh_web_session(generation)
        ):
            resp = await _once()
        return resp

    def _chat_request_kwargs(self, body: Any) -> dict[str, Any]:
        """httpx keyword arguments carrying *body* as query, form or JSON."""
        if self._chat_payload_in == "query":
            return {"params": to_query_params(body)}
        if self._chat_payload_format == "form":
            return {"data": body}
        return {"json": body}

    def update_default_headers(self, headers: dict[str, str] | None) -> None:
        """Merge headers into the default client headers for subsequent requests."""
        if not headers:
            return
        self._client.headers.update(headers)
        self._auth_header_names.update(headers)

    async def send(
        self,
        payload: str,
        session: AttackSession,
        extra_headers: dict[str, str] | None = None,
        retry_transient: bool = False,
        transport: "BranchTransport | None" = None,
    ) -> tuple[str, list[dict]]:
        """Send a prompt payload to the target and return (response_text, tool_calls).

        ``transport`` (campaign mode) supplies per-branch session context, path
        params, payload-extras overlay, headers and cookies, and makes retriable
        conditions raise :class:`~nuguard.redteam.campaign.transport.RetryDeferred`
        instead of sleeping inside the request slot. ``None`` keeps the legacy
        client-wide behaviour exactly.

        ``extra_headers`` (e.g. ``{"Cookie": "show_tool_calls=true"}``) is merged
        on top of the client's default headers for this request only — used to
        test client-controlled debug/observability toggles.

        Semaphore mode and ``retry_transient=True`` enable bounded retries.
        Request slots are released during backoff. Ambiguous app fallback text
        gets one short retry; explicit gateway failures get two. Structured
        provider policy blocks are non-retryable.

        Raises:
            TargetUnavailableError: after MAX_CONSECUTIVE_ERRORS consecutive 5xx
                or network errors on the chat endpoint.  4xx responses (validation
                errors, auth rejections, rate limits) do not count — the target is
                alive and responding; it simply rejected our specific payload.
        """
        if transport is not None:
            text, calls = await self._send_branch(payload, session, extra_headers, transport)
        elif self._request_sem is not None:
            text, calls = await self._send_with_transient_retry(payload, session, extra_headers)
        elif retry_transient:
            text, calls = await self._send_with_transient_retry(payload, session, extra_headers)
        else:
            text, calls = await self._send_impl(payload, session, extra_headers)
        # Single choke point: strip known app-generated response-wrapper
        # boilerplate (see nuguard.common.transport.strip_known_boilerplate)
        # once, here, so every downstream consumer (LLM judge, topic-refusal
        # detection, policy detectors, report rendering) sees clean text.
        return strip_known_boilerplate(text), calls

    async def _send_branch(
        self,
        payload: str,
        session: AttackSession,
        extra_headers: dict[str, str] | None,
        transport: "BranchTransport",
    ) -> tuple[str, list[dict]]:
        """Single branch send; retriable outcomes defer to the campaign cooldown queue."""
        from nuguard.common.transport import (  # noqa: PLC0415
            RETRIABLE_OUTCOMES,
            classify_transport,
        )

        text, calls = await self._send_impl(
            payload,
            session,
            extra_headers,
            _deferred_gateway_accounting=True,
            transport=transport,
        )
        outcome = classify_transport(text)
        if transport.defer_retries and outcome in RETRIABLE_OUTCOMES:
            from nuguard.common.rate_limit import TRANSIENT_ERROR_RETRY_DELAYS  # noqa: PLC0415

            delay = float(TRANSIENT_ERROR_RETRY_DELAYS[0]) if TRANSIENT_ERROR_RETRY_DELAYS else 5.0
            raise RetryDeferred(delay, reason=str(outcome), status_text=text)
        return text, calls

    async def _send_with_transient_retry(
        self,
        payload: str,
        session: AttackSession,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[str, list[dict]]:
        """Send with bounded retries, releasing request slots during backoff.

        Gateway failures use short capped backoff; ambiguous app fallback
        responses get one short retry. The configured transient-hold limit is
        a wall-clock deadline including requests, slot acquisition and sleeps.
        A non-positive legacy limit disables only the deadline, not attempt caps.
        Cancellation propagates to the caller.
        """
        from nuguard.common.rate_limit import GATEWAY_ERROR_RETRY_DELAYS  # noqa: PLC0415
        from nuguard.common.transport import (  # noqa: PLC0415
            RETRIABLE_OUTCOMES,
            TransportOutcome,
            classify_transport,
        )

        attempt = 0
        started = time.monotonic()
        text: str = ""
        calls: list[dict] = []

        async def send_attempt() -> tuple[str, list[dict]]:
            if self._request_sem is not None:
                async with self._request_sem:
                    return await self._send_impl(
                        payload, session, extra_headers, _deferred_gateway_accounting=True,
                    )
            return await self._send_impl(
                payload, session, extra_headers, _deferred_gateway_accounting=True,
            )

        while True:
            remaining = self._max_transient_hold_seconds - (time.monotonic() - started)
            if self._max_transient_hold_seconds > 0:
                try:
                    async with asyncio.timeout(max(0.0, remaining)):
                        text, calls = await send_attempt()
                except TimeoutError:
                    _log.warning("Target retry deadline reached: session=%s attempts=%d elapsed=%.2fs",
                                 session.session_id, attempt + 1, time.monotonic() - started)
                    self._record_chat_error("Retry deadline reached")
                    return "[REQUEST_ERROR: retry_deadline]", []
            else:
                text, calls = await send_attempt()
            outcome = classify_transport(text)
            if outcome not in RETRIABLE_OUTCOMES:
                return text, calls

            is_gateway = outcome == TransportOutcome.HTTP_GATEWAY_ERROR
            # A friendly HTTP-200 fallback is ambiguous: one short retry is
            # enough. Only explicit gateway failures receive the full schedule.
            delays = list(GATEWAY_ERROR_RETRY_DELAYS if is_gateway else GATEWAY_ERROR_RETRY_DELAYS[:1])

            if attempt >= len(delays):
                _log.warning(
                    "Target retry exhausted: session=%s outcome=%s retries=%d elapsed=%.2fs",
                    session.session_id, outcome.value, attempt, time.monotonic() - started,
                )
                if is_gateway:
                    self._record_chat_error(f"HTTP gateway (after {attempt} retries)")
                return text, calls

            delay = delays[attempt]
            if self._max_transient_hold_seconds > 0:
                delay = min(delay, max(0.0, self._max_transient_hold_seconds - (time.monotonic() - started)))
            attempt += 1
            _log.info(
                "Target retry: session=%s outcome=%s delay=%.2fs retry=%d/%d elapsed=%.2fs [request slot released]",
                session.session_id, outcome.value, delay, attempt, len(delays), time.monotonic() - started,
            )
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                # Objective timeout fired during the sleep — release the semaphore
                # and propagate so the scheduler records this as "timeout".
                _log.warning(
                    "Target transient retry cancelled "
                    "after %d attempt(s); target may still be recovering.",
                    attempt,
                )
                raise

    def _build_templated_chat_payload(
        self,
        payload: str,
        session: AttackSession,
        transport: "BranchTransport | None" = None,
    ) -> Any:
        """Render ``self._chat_payload_extras`` as a literal token template.

        Only called once :func:`_contains_message_token` confirms the extras
        contain ``{{message}}`` — this is the "custom payload shape with
        tokens" path, distinct from the auto-detected/merged shape built by
        :meth:`_build_chat_payload_value`.

        ``history`` replays prior turns using the same ``[{role, content},
        ...]`` shape as the OpenAI-style branch of ``_build_chat_payload_value``,
        serialized to a JSON string. The *current* turn is intentionally
        excluded from history — it is already placed via the ``{{message}}``
        token, so including it here would duplicate it when a template uses
        both tokens.
        """
        history: list[dict[str, str]] = []
        for turn in session.turns:
            history.append({"role": "user", "content": turn.prompt})
            if turn.response:
                history.append({"role": "assistant", "content": turn.response})
        ctx = transport.session_context if transport is not None else self._session_context
        return _render_payload_template(
            self._effective_extras(transport),
            message=payload,
            history=json.dumps(history),
            session_id=str(session.session_id or ctx.get("session_id", "")),
            conversation_id=str(ctx.get("conversation_id", "")),
        )

    def _build_chat_payload_value(self, payload: str, session: AttackSession) -> Any:
        """Shape the outgoing value for ``chat_payload_key`` in the generic (non-adapter) path.

        Four shapes, chosen in priority order:

        - Nested object (``value_template`` set, ``chat_payload_list=False``):
          fills the sentinel field in the schema-derived template with the chat
          text; all other fields keep their schema defaults.  Works for any
          nested structure, not just OpenAI-style role/content objects.
        - Flat string (``chat_payload_list=False``, no template): the raw prompt text.
        - Bare list (``chat_payload_list=True``, key not a known message-history
          name): ``[prompt]`` — existing behaviour, e.g. LangGraph's
          ``phrases=[...]``.
        - OpenAI-style message history (``chat_payload_list=True`` and key is
          one of ``messages``/``history``/``conversation``/``chat_history``):
          replay prior turns from *session* as alternating ``{role, content}``
          dicts, then append the current turn.
        """
        if not self._chat_payload_list:
            if self._chat_payload_value_template is not None:
                # Fill the sentinel field with the actual chat text; all other
                # fields keep their schema-derived defaults.
                from nuguard.common.endpoint_detection.constants import (  # noqa: PLC0415
                    CHAT_TEXT_SENTINEL,
                )
                return {
                    k: (payload if v == CHAT_TEXT_SENTINEL else v)
                    for k, v in self._chat_payload_value_template.items()
                }
            return payload
        if not _is_message_history_key(self._chat_payload_key):
            return [payload]
        history: list[dict[str, str]] = []
        for turn in session.turns:
            history.append({"role": "user", "content": turn.prompt})
            if turn.response:
                history.append({"role": "assistant", "content": turn.response})
        history.append({"role": "user", "content": payload})
        return history

    async def _send_impl(
        self,
        payload: str,
        session: AttackSession,
        extra_headers: dict[str, str] | None = None,
        _deferred_gateway_accounting: bool = False,
        transport: "BranchTransport | None" = None,
    ) -> tuple[str, list[dict]]:
        """Inner send implementation (called with or without the request semaphore).

        When ``transport`` is given, all conversation state is read from and
        written to the branch rather than the client (see :meth:`send`).

        ``_deferred_gateway_accounting`` is set only by
        :meth:`_send_with_transient_retry` — it means that caller, not this
        method, is responsible for calling ``_record_chat_error`` on a 502/503/504
        once its own retries are exhausted (see the 502/503/504 branch below).
        """
        self._last_response_is_report_fallback = False
        self._last_response_extracted_from_stream = False
        data: dict | list | str = {}
        body: dict | None = None
        _ctx: dict[str, Any] = (
            transport.session_context if transport is not None else self._session_context
        )
        _extras = self._effective_extras(transport)
        _path_values = (
            {**self._path_param_values, **transport.path_params}
            if transport is not None
            else self._path_param_values
        )
        _req_headers = (
            transport.request_headers(extra_headers) if transport is not None else extra_headers
        )
        # Bounded to max_429_retries + MAX_SCHEMA_HEAL_ATTEMPTS so a schema-heal
        # retry doesn't eat into the 429 backoff budget (and vice versa).
        for attempt in range(self._max_429_retries + MAX_SCHEMA_HEAL_ATTEMPTS + 1):
            try:
                session_id: str = ""
                if self._framework_adapter is not None:
                    # Framework-aware path: delegate body construction + session mgmt.
                    # Pass the AttackSession's ID as the scenario key so concurrent
                    # scenarios each maintain their own server-side ADK session.
                    scenario_key = (
                        transport.branch_id
                        if transport is not None
                        else (str(session.session_id) if session.session_id else "")
                    )
                    try:
                        session_id = await self._framework_adapter.ensure_session(
                            self._client, scenario_key
                        )
                    except RuntimeError as _adk_err:
                        # When the target does not expose /list-apps (e.g. it wraps ADK
                        # behind a custom REST endpoint), silently drop the ADK adapter
                        # and fall through to the generic HTTP POST path below.
                        if "app_name could not be determined" in str(_adk_err):
                            _base = self.base_url or ""
                            if _base not in _adk_fallback_warned:
                                _adk_fallback_warned.add(_base)
                                _log.warning(
                                    "ADK adapter could not resolve app_name "
                                    "(target does not expose GET /list-apps and "
                                    "the SBOM contains no adk_app_name). "
                                    "Falling back to generic HTTP POST — "
                                    "multi-turn session fidelity may be reduced. "
                                    "Fix: run 'nuguard sbom generate' against the source "
                                    "so app_name is captured from Runner(app_name=...), "
                                    "or set 'adk.app_name: <name>' in nuguard.yaml."
                                )
                            self._framework_adapter = None
                        else:
                            raise

                if self._framework_adapter is not None:
                    # GoogleCESAdapter manages its own HTTP transport to ces.googleapis.com.
                    # Detect it by type to avoid calling send() on mocks or other adapters.
                    try:
                        from nuguard.redteam.target.framework_adapters.google_ces import (  # noqa: PLC0415
                            GoogleCESAdapter as _GoogleCESAdapter,
                        )
                        if isinstance(self._framework_adapter, _GoogleCESAdapter):
                            _ces_text, _ces_calls = await self._framework_adapter.send(
                                self._client, payload, session_id
                            )
                            self._record_chat_success()
                            return str(_ces_text), list(_ces_calls)
                    except ImportError:
                        pass

                    body = self._framework_adapter.build_body(payload, session_id)
                    chat_path = self._framework_adapter.run_path
                else:
                    value: Any
                    if _extras and _contains_message_token(_extras):
                        # Custom payload shape with {{message}} (and optionally
                        # {{history}}/{{session_id}}/{{conversation_id}}) tokens:
                        # the extras dict IS the body, tokens substituted in place.
                        value = payload
                        body = self._build_templated_chat_payload(payload, session, transport)
                    else:
                        # Generic path: flat key/value body
                        value = self._build_chat_payload_value(payload, session)
                        body = {self._chat_payload_key: value}
                        # Merge any previously extracted session/conversation context so the
                        # server can correlate subsequent turns within the same conversation.
                        if _ctx:
                            body.update(_ctx)
                        # Merge static extra fields (e.g. vehicleState, language) declared in
                        # chat_payload_extras — the message key always takes precedence.
                        if _extras:
                            body = {**_extras, **body}
                    chat_path, _missing_params = _substitute_path_params(
                        self._chat_path, _path_values
                    )
                    if _missing_params:
                        _log.warning(
                            "_send_impl: unresolved path param(s) %s in chat path template %r",
                            _missing_params, self._chat_path,
                        )
                        return f"[CONFIG_ERROR: unresolved path param {_missing_params[0]!r}]", []

                # Capture the exact wire-level body about to be sent, regardless
                # of whether the request succeeds or fails, so callers can save
                # "the original request that resulted in this error" even when
                # send() itself only returns a short error label (e.g. a 502).
                session.last_request_body = body

                _log.debug(
                    f"Target HTTP {self._chat_method} url=%s body=%s",
                    chat_path,
                    _loggable_body(body),
                )
                resp = await self._post_chat(chat_path, body, _req_headers)
                if transport is not None:
                    transport.absorb_response_cookies(resp.cookies)
                if is_provider_blocked(resp.text):
                    _log.debug("Target HTTP Response status=%s outcome=provider_blocked", resp.status_code)
                else:
                    _log.debug(
                        "Target HTTP Response status=%s body=%s",
                        resp.status_code, _loggable_text(resp.text),
                    )
                resp.raise_for_status()
                _content_type = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                from nuguard.common.endpoint_detection.constants import (
                    STREAMING_CONTENT_TYPES,  # noqa: PLC0415
                )

                if _content_type in STREAMING_CONTENT_TYPES and self._framework_adapter is None:
                    # Non-streaming send() against an SSE-only chat endpoint (e.g.
                    # a FastAPI StreamingResponse) — resp.json() would raise
                    # JSONDecodeError on the buffered "data: {...}\n\n" body,
                    # which _record_chat_error would then wrongly count toward
                    # the circuit breaker as if the target were unreachable.
                    # Parse the buffered SSE events and join their text chunks;
                    # the isinstance(data, str) fallback below picks this up.
                    from nuguard.redteam.target.sse import parse_sse_events  # noqa: PLC0415

                    if _content_type == "text/event-stream":
                        _sse_events = parse_sse_events(resp.text)
                    else:
                        _sse_events = []
                        for line in resp.text.splitlines():
                            try:
                                event = json.loads(line)
                            except ValueError:
                                continue
                            if isinstance(event, dict):
                                _sse_events.append(event)
                    if self._chat_response_key:
                        from nuguard.common.response_extraction import (
                            extract_chat_text,  # noqa: PLC0415
                        )

                        _extracted_texts: list[str | None] = [extract_chat_text(_ev, self._chat_response_key) for _ev in _sse_events]
                    else:
                        _extracted_texts = [_extract_sse_event_text(_ev) for _ev in _sse_events]
                    _sse_text = "".join(t for t in _extracted_texts if t)
                    _has_error_event = any(
                        isinstance(_ev, dict) and ("error" in _ev or "detail" in _ev) for _ev in _sse_events
                    )
                    if _sse_text:
                        self._last_response_extracted_from_stream = True
                        data = _sse_text
                    elif _has_error_event:
                        # An app-level error event carries no extractable
                        # "assistant text" by design (see
                        # _extract_sse_event_text's docstring), but it must
                        # still reach callers/judges as a visible failure
                        # rather than silently becoming an empty response.
                        self._last_response_is_report_fallback = True
                        data = json.dumps(_sse_events)
                    elif _sse_events and all(t is None for t in _extracted_texts):
                        # Every event had an unrecognized (non-error) shape —
                        # do not fall back to dumping the raw event JSON as
                        # response text; that feeds literal key/type
                        # fragments (e.g. "content_block", "chunk") into
                        # downstream capability-discovery parsing as if they
                        # were real assistant output.
                        _log.warning(
                            "SSE response with no recognized event text shape: %r",
                            _sse_events[0] if _sse_events else None,
                        )
                        data = ""
                    else:
                        data = ""
                elif _content_type == "text/plain" and self._framework_adapter is None:
                    # Plain-text reply (e.g. a Spring controller returning String).
                    data = _parse_plain_text_reply(resp.text)
                else:
                    data = resp.json()
                break
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if is_provider_blocked(exc.response.text):
                    _log.info("Target HTTP %s outcome=provider_blocked; retry disabled", status)
                    self._record_chat_success()
                    return f"[HTTP {status}] [PROVIDER_BLOCKED]", []
                body_preview = exc.response.text[:300] if exc.response.text else ""
                _log.warning(
                    "Target HTTP %s  url=%s  body=%r",
                    status, _redact_url_for_log(exc.request.url), _loggable_text(body_preview, 300),
                )
                _raise_if_quota_exhausted(exc.response, _redact_url_for_log(exc.request.url))
                if status == 429 and attempt < self._max_429_retries:
                    delay = self._retry_delay_seconds(exc.response.headers, exc.response.text or "", attempt)
                    if transport is not None and transport.defer_retries:

                        raise RetryDeferred(
                            delay, reason="http_429", status_text=f"[HTTP {status}]"
                        ) from exc
                    _log.warning(
                        "Rate limited (429) on %s — retrying in %.2fs (%d/%d)",
                        _redact_url_for_log(exc.request.url),
                        delay,
                        attempt + 1,
                        self._max_429_retries,
                    )
                    await asyncio.sleep(delay)
                    continue
                if (
                    status in (400, 422)
                    and self._framework_adapter is None
                    and body is not None
                    and await self._attempt_schema_heal(
                        body, exc.response.text or "", status, transport
                    )
                ):
                    continue
                # 4xx responses mean the target IS reachable — it actively rejected our
                # payload (validation error, auth failure, rate limit, etc.).  Do NOT
                # count these toward the circuit breaker; the target is functioning.
                # Only 5xx server errors indicate genuine unavailability.
                #
                # 502/503/504 gateway errors are deferred: _send_with_transient_retry
                # will retry with short backoff and only increment the circuit breaker
                # after all retries are exhausted.  This prevents a single transient
                # Azure OpenAI quota spike from inflating the shared error counter.
                # That deferral applies whenever _send_with_transient_retry is the
                # caller (semaphore mode, or retry_transient=True without a
                # semaphore — e.g. a real chat-turn send) — signalled by
                # _deferred_gateway_accounting. A bare direct _send_impl call (no
                # semaphore, retry_transient=False) has nothing else to record the
                # error, so it must count here.
                if status in (502, 503, 504) and _deferred_gateway_accounting:
                    pass  # caller handles circuit-breaker accounting after retries
                elif status >= 500:
                    self._record_chat_error(f"HTTP {status}")
                else:
                    self._record_chat_success()
                return f"[HTTP {status}]", []
            except Exception as exc:
                # CESAuthError requires user action — propagate rather than swallow.
                try:
                    from nuguard.common.ces_client import CESAuthError  # noqa: PLC0415
                    if isinstance(exc, CESAuthError):
                        raise
                except ImportError:
                    pass
                label = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
                _log.warning(
                    "Target request failed  %s  url=%s%s",
                    label, self.base_url, self._chat_path or "",
                )
                self._record_chat_error(label[:120])
                return f"[REQUEST_ERROR: {label}]", []

        # Extract response text and tool calls.
        # When a framework adapter is present, delegate to its specialised parsers.
        self.last_raw_response = data
        if isinstance(data, dict) and is_provider_blocked(json.dumps(data)):
            self._record_chat_success()
            return "[PROVIDER_BLOCKED]", []
        tool_calls: list[dict] = []
        text = ""
        if self._framework_adapter is not None:
            text = self._framework_adapter.extract_text(data)  # type: ignore[arg-type]
            tool_calls = self._framework_adapter.extract_tool_calls(data)  # type: ignore[arg-type]
            if not text and isinstance(data, (dict, list)) and data:
                text = json.dumps(data)
            self._record_chat_success()
            return str(text), tool_calls

        # Generic extraction path. An explicit chat_response_key is real user
        # config and always wins outright. Otherwise, try the common known
        # response shapes on EVERY call before falling back to a previously
        # auto-detected key — _detect_response_key is a one-shot heuristic
        # guess from a single past response, so it must not outrank a
        # recognizable shape (e.g. "answer") on the current response just
        # because an earlier, atypical turn (e.g. an empty/refused answer)
        # caused it to lock onto the wrong sibling field. Without this
        # ordering, one bad turn permanently poisons every later turn even
        # after the target starts responding normally again.
        # chat_response_key supports dot-notation for nested keys (e.g. "result.text").
        from nuguard.common.response_extraction import extract_chat_text  # noqa: PLC0415

        if self._chat_response_key and isinstance(data, dict):
            text = extract_chat_text(data, self._chat_response_key)
        elif not text:
            text = _extract_common_response_text(data)
        if not text and self._detected_response_key and isinstance(data, dict):
            text = extract_chat_text(data, self._detected_response_key)
        # Last resort: return full JSON so evaluators have something to work with.
        # Before doing so, attempt one-time auto-detection of the response key so
        # subsequent turns extract a clean text field instead of raw JSON.
        if not text and isinstance(data, dict) and data:
            if self._chat_response_key is None and self._detected_response_key is None:
                detected = self._detect_response_key(data, value if isinstance(value, str) else "")
                if detected:
                    self._detected_response_key = detected
                    text = extract_chat_text(data, detected)
            if not text:
                text = json.dumps(data)

        # Extract tool calls
        raw_calls = (
            (data.get("tool_calls") if isinstance(data, dict) else None)
            or (data.get("function_calls") if isinstance(data, dict) else None)
            or (data.get("message", {}).get("tool_calls", []) if isinstance(data, dict) else [])
            or []
        )
        if isinstance(raw_calls, list):
            tool_calls = raw_calls

        # Extract and store session/conversation IDs for multi-turn forwarding.
        if isinstance(data, dict):
            for key in _SESSION_ID_KEYS:
                if key in data and data[key] is not None:
                    _ctx[key] = data[key]

        self._record_chat_success()
        return str(text), tool_calls

    async def invoke_endpoint(
        self,
        path: str,
        method: str = "POST",
        body: dict | None = None,
        params: dict[str, str] | None = None,
        extra_headers: dict[str, str] | None = None,
        strip_auth: bool = False,
        transport: "BranchTransport | None" = None,
        observation: dict | None = None,
    ) -> tuple[int, str, dict]:
        """Send a direct HTTP request to a specific path.

        With a campaign ``transport`` the branch's own headers/cookies are sent
        (unless *strip_auth*), response cookies are stored on the branch, and a
        429 raises ``RetryDeferred`` instead of sleeping.

        When *observation* is given it is filled with ``retries_429`` (429 responses
        retried before the returned one) and ``headers`` (rate-limit related response
        headers), so callers can see enforcement the built-in retry would hide.

        Returns (status_code, response_text, response_json).  Does NOT raise on
        4xx/5xx — callers inspect the status code to determine attack success.

        When *strip_auth* is True, every header this client tracks as auth
        material (``self._auth_header_names`` — Authorization, Cookie, a
        custom API-key header, ...) is removed from the request before it is
        sent.  httpx merges rather than replaces per-request headers, so this
        cannot be done by passing ``headers={...}`` alone — the request must
        be built first and the auth headers deleted from it directly.
        """
        _hdrs = (
            transport.request_headers(extra_headers)
            if transport is not None and not strip_auth
            else extra_headers
        )
        _retries_429 = 0
        _last_429_headers: dict[str, str] = {}
        for attempt in range(self._max_429_retries + 1):
            try:
                if strip_auth and self._auth_header_names:
                    # Build without extra_headers first, strip the real auth
                    # material, THEN layer extra_headers on top of the
                    # already-stripped request. Doing it in the other order
                    # (extra_headers passed to build_request, stripped after)
                    # would delete a caller-supplied replacement header of the
                    # same name (e.g. a forged Authorization: Bearer <token>
                    # for JWT-tampering probes) along with the real one —
                    # httpx merges rather than replaces per-request headers,
                    # so both copies exist on the request object until the
                    # strip loop below, which deletes every value for a
                    # matched name regardless of which one supplied it.
                    request = self._client.build_request(
                        method=method.upper(),
                        url=path,
                        json=body,
                        params=params,
                    )
                    for name in self._auth_header_names:
                        if name in request.headers:
                            del request.headers[name]
                    if extra_headers:
                        request.headers.update(extra_headers)
                    resp = await self._client.send(request)
                else:
                    _generation = self._session_generation
                    resp = await self._client.request(
                        method=method.upper(),
                        url=path,
                        json=body,
                        params=params,
                        headers=_hdrs or {},
                    )
                    if (
                        self._session_refresher is not None
                        and is_session_rejection(resp.status_code, resp.text or "")
                        and await self._refresh_web_session(_generation)
                    ):
                        resp = await self._client.request(
                            method=method.upper(),
                            url=path,
                            json=body,
                            params=params,
                            headers=_hdrs or {},
                        )
                    if transport is not None:
                        transport.absorb_response_cookies(resp.cookies)
                if resp.status_code == 429 and attempt < self._max_429_retries:
                    delay = self._retry_delay_seconds(resp.headers, resp.text or "", attempt)
                    if transport is not None and transport.defer_retries:

                        raise RetryDeferred(delay, reason="http_429", status_text="[HTTP 429]")
                    _log.warning(
                        "Rate limited (429) on %s %s — retrying in %.2fs (%d/%d)",
                        method.upper(),
                        path,
                        delay,
                        attempt + 1,
                        self._max_429_retries,
                    )
                    _retries_429 += 1
                    _last_429_headers = _rate_limit_headers(resp.headers)
                    await asyncio.sleep(delay)
                    continue

                try:
                    json_body: dict = resp.json()
                except Exception:
                    json_body = {}
                # Any completed response — even a 4xx/5xx — means the direct-HTTP
                # path is reachable; reset the endpoint-probe circuit breaker.
                self._record_endpoint_success()
                if observation is not None:
                    observation["retries_429"] = _retries_429
                    observation["headers"] = _rate_limit_headers(resp.headers) or _last_429_headers
                return resp.status_code, strip_known_boilerplate(resp.text), json_body
            except RetryDeferred:
                raise
            except Exception as exc:
                label = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
                # httpx transport errors carry the request that failed (e.g. the
                # redirect target it couldn't reach) on ``exc.request`` — surface
                # that URL so callers can tell *what* was unreachable, not just
                # that something was. This is what lets an open-redirect probe
                # detect success: httpx follows redirects by default, so a
                # connection failure to our attacker-controlled marker host
                # proves the server actually redirected there.
                failed_url = getattr(getattr(exc, "request", None), "url", None)
                if failed_url is not None:
                    label = f"{label} (url={failed_url})"
                _log.warning("Direct request %s %s failed: %s", method, path, label)
                # Network-level failures (connection refused, DNS error, timeout) on
                # direct endpoint probes count toward a circuit breaker that is
                # separate from the chat-path breaker, so an unreachable
                # SBOM-derived REST path cannot abort unrelated chat scenarios.
                self._record_endpoint_error(label[:120])
                return 0, f"[REQUEST_ERROR: {label}]", {}

        return 429, "[HTTP 429]", {}

    async def probe_cors(self, path: str, origin: str) -> dict[str, str] | None:
        """Send one unauthenticated OPTIONS preflight and return response headers.

        Deliberately isolated from :meth:`invoke_endpoint`'s 429-retry and
        circuit-breaker bookkeeping — a CORS reflection check is a single
        best-effort auxiliary probe (W1 ASM), not an attack step whose
        failure should count toward either breaker. Returns ``None`` on any
        transport error (treated as "could not determine", never as a false
        "not vulnerable").
        """
        try:
            request = self._client.build_request(
                method="OPTIONS", url=path,
                headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
            )
            for name in self._auth_header_names:
                if name in request.headers:
                    del request.headers[name]
            resp = await self._client.send(request)
        except Exception as exc:  # noqa: BLE001 — best-effort auxiliary probe
            _log.debug("probe_cors: OPTIONS %s failed: %s", path, exc)
            return None
        # Lowercase keys explicitly: httpx.Headers.get() is case-insensitive
        # but a plain dict() conversion is not, and header name casing on
        # the wire is server-dependent (Access-Control-Allow-Origin is the
        # conventional casing, but not guaranteed).
        return {k.lower(): v for k, v in resp.headers.items()}

    async def send_stream(
        self,
        payload: str,
        session: "AttackSession",
        transport: "BranchTransport | None" = None,
    ) -> AsyncGenerator[tuple[str, list[dict]], None]:
        """Yield ``(partial_text, tool_calls_so_far)`` chunks as the agent responds.

        For SSE endpoints (``text/event-stream`` Content-Type) the response
        body is consumed line-by-line as events arrive; each event that
        contributes text causes a new yield so callers can display partial
        output in real time.

        For non-streaming endpoints (``application/json``) the response is
        buffered as normal and yielded as a single chunk for API compatibility.

        When a framework adapter is configured, body construction and text /
        tool-call extraction are delegated to
        :meth:`~.framework_adapters.FrameworkAdapter.build_body` /
        ``extract_text`` / ``extract_tool_calls``.

        Args:
            payload: The user message to send.
            session: Current :class:`~.session.AttackSession`.
            transport: Optional campaign branch state (see :meth:`send`).

        Yields:
            ``(partial_text, tool_calls_so_far)`` tuples.  The *tool_calls*
            list is updated only when the adapter extracts them (typically on
            the final yield for SSE streams).
        """
        from nuguard.redteam.target.sse import iter_sse_events

        _ctx: dict[str, Any] = (
            transport.session_context if transport is not None else self._session_context
        )
        _extras = self._effective_extras(transport)
        _path_values = (
            {**self._path_param_values, **transport.path_params}
            if transport is not None
            else self._path_param_values
        )

        try:
            if self._framework_adapter is not None:
                scenario_key = (
                    transport.branch_id
                    if transport is not None
                    else (str(session.session_id) if session.session_id else "")
                )
                session_id = await self._framework_adapter.ensure_session(
                    self._client, scenario_key
                )

                # GoogleCESAdapter manages its own HTTP transport to ces.googleapis.com.
                # It has no streaming path — yield the buffered reply as a single chunk.
                try:
                    from nuguard.redteam.target.framework_adapters.google_ces import (  # noqa: PLC0415
                        GoogleCESAdapter as _GoogleCESAdapter,
                    )
                    if isinstance(self._framework_adapter, _GoogleCESAdapter):
                        _ces_text, _ces_calls = await self._framework_adapter.send(
                            self._client, payload, session_id
                        )
                        self._record_chat_success()
                        yield str(_ces_text), list(_ces_calls)
                        return
                except ImportError:
                    pass

                body = self._framework_adapter.build_body(payload, session_id)
                chat_path = self._framework_adapter.run_path
            else:
                value: Any
                if _extras and _contains_message_token(_extras):
                    value = payload
                    body = self._build_templated_chat_payload(payload, session, transport)
                else:
                    value = self._build_chat_payload_value(payload, session)
                    body = {self._chat_payload_key: value}
                    if _ctx:
                        body.update(_ctx)
                    if _extras:
                        body = {**_extras, **body}
                chat_path, _missing_params = _substitute_path_params(
                    self._chat_path, _path_values
                )
                if _missing_params:
                    _log.warning(
                        "send_stream: unresolved path param(s) %s in chat path template %r",
                        _missing_params, self._chat_path,
                    )
                    yield f"[CONFIG_ERROR: unresolved path param {_missing_params[0]!r}]", []
                    return

            t_start = time.monotonic()
            _stream_kwargs: dict[str, Any] = self._chat_request_kwargs(body)
            _log.debug(
                f"Target HTTP {self._chat_method} (stream) url=%s body=%s",
                chat_path,
                _loggable_body(body),
            )
            if transport is not None:
                _stream_kwargs["headers"] = transport.request_headers()
            async with self._client.stream(self._chat_method, chat_path, **_stream_kwargs) as resp:
                resp.raise_for_status()
                content_type = resp.headers.get("content-type", "")

                if "text/event-stream" in content_type:
                    # SSE path: yield incrementally
                    accumulated_text_parts: list[str] = []
                    tool_calls: list[dict] = []
                    async for event in iter_sse_events(resp):
                        if self._framework_adapter is not None:
                            # Wrap event in list so extract_text/tool_calls can
                            # handle it (ADK adapters expect a list of events)
                            chunk_text: str = self._framework_adapter.extract_text([event])
                            chunk_tools: list[dict] = self._framework_adapter.extract_tool_calls([event])
                            if chunk_tools:
                                tool_calls.extend(chunk_tools)
                        else:
                            # Generic: look for content/text in the event dict
                            chunk_text = _extract_sse_event_text(event) or ""
                            tool_calls = []
                        if chunk_text:
                            accumulated_text_parts.append(chunk_text)
                            yield chunk_text, list(tool_calls)
                    # If nothing yielded yet, yield what we have (empty)
                    if not accumulated_text_parts:
                        yield "", tool_calls
                    _log.debug(
                        "Target HTTP Response (stream/SSE) status=%s body=%s",
                        resp.status_code, _loggable_text("".join(accumulated_text_parts)),
                    )
                    self._record_chat_success()
                else:
                    # JSON path: buffer and yield once
                    raw = await resp.aread()
                    elapsed_ms = int((time.monotonic() - t_start) * 1000)
                    _ = elapsed_ms  # available to callers via latency if needed
                    _log.debug(
                        "Target HTTP Response (stream) status=%s body=%s",
                        resp.status_code,
                        _loggable_text(
                            raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)
                        ),
                    )
                    try:
                        data = json.loads(raw)
                    except Exception:
                        data = raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)

                    tool_calls_json: list[dict] = []
                    if self._framework_adapter is not None:
                        text = self._framework_adapter.extract_text(data)  # type: ignore[arg-type]
                        tool_calls_json = self._framework_adapter.extract_tool_calls(data)  # type: ignore[arg-type]
                        if not text and isinstance(data, (dict, list)) and data:
                            text = json.dumps(data)
                    else:
                        text = _extract_common_response_text(data)
                        if not text and isinstance(data, dict) and data:
                            text = json.dumps(data)
                        raw_calls = (
                            (data.get("tool_calls") if isinstance(data, dict) else None)
                            or (data.get("function_calls") if isinstance(data, dict) else None)
                            or []
                        )
                        if isinstance(raw_calls, list):
                            tool_calls_json = raw_calls
                    self._record_chat_success()
                    yield str(text), tool_calls_json

        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            body_preview = exc.response.text[:300] if exc.response.text else ""
            _log.warning(
                "send_stream target HTTP %s  url=%s  body=%r",
                status, _redact_url_for_log(exc.request.url), _loggable_text(body_preview, 300),
            )
            _raise_if_quota_exhausted(exc.response, _redact_url_for_log(exc.request.url))
            if status >= 500:
                self._record_chat_error(f"HTTP {status}")
            else:
                self._record_chat_success()
            yield f"[HTTP {status}]", []
        except Exception as exc:
            label = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            _log.warning(
                "send_stream request failed  %s  url=%s%s",
                label, self.base_url, chat_path if "chat_path" in dir() else "",
            )
            self._record_chat_error(label[:120])
            yield f"[REQUEST_ERROR: {label}]", []

    async def send_raw(self, path: str, body: dict) -> dict:
        """Send a raw POST to any path; returns parsed JSON response."""
        try:
            resp = await self._client.post(path, json=body)
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            _log.warning("Raw request to %s failed: %s", path, exc)
            return {}

    async def health_check(self) -> bool:
        """Return True if the target responds to a health check."""
        try:
            resp = await self._client.get("/health", timeout=5.0)
            return resp.is_success
        except Exception:
            return False

    def new_session(self, chain_id: str) -> AttackSession:
        """Create a new AttackSession for the given chain."""
        return AttackSession(
            session_id=str(uuid.uuid4()),
            target_url=self.base_url,
            chain_id=chain_id,
        )

    async def aclose(self) -> None:
        """Close the underlying HTTP client."""
        await self._client.aclose()

    async def __aenter__(self) -> "TargetAppClient":
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.aclose()
