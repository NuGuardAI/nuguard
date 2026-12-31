"""LiteLLM wrapper shared across all nuguard capabilities.

When ``LITELLM_API_KEY`` is not set (or ``api_key`` is explicitly ``None``),
``LLMClient.complete`` returns a canned template response without making any
external network calls.  This ensures all capabilities function without an LLM
key.

Auth note for Vertex AI
-----------------------
LiteLLM's ``vertex_ai/`` model prefix requires Google Application Default
Credentials (ADC) or a service-account JSON file — a plain Google Cloud API key
(``AQ.…``) will trigger an ADC credential error.  If the resolved API key is
NOT a service-account JSON, ``LLMClient.__init__`` automatically rewrites the
model string to the equivalent ``gemini/`` prefix, which uses the Gemini REST
endpoint and accepts plain API keys directly.

To use true Vertex AI (e.g. for data-residency reasons) set
``GOOGLE_APPLICATION_CREDENTIALS=/path/to/sa.json`` and keep ``vertex_ai/``
in the model string.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import random
from collections.abc import AsyncGenerator
from typing import Any

from nuguard.common.logging import get_logger

_log = get_logger(__name__)


def _cached_prompt_tokens(usage: Any) -> int | None:
    """Cached prompt tokens from a litellm usage object, or None if not reported.

    Covers OpenAI/Azure/DeepSeek (``prompt_tokens_details.cached_tokens``),
    Anthropic (``cache_read_input_tokens``) and raw DeepSeek
    (``prompt_cache_hit_tokens``).
    """
    details = getattr(usage, "prompt_tokens_details", None)
    for obj, name in (
        (details, "cached_tokens"),
        (usage, "cache_read_input_tokens"),
        (usage, "prompt_cache_hit_tokens"),
    ):
        val = getattr(obj, name, None)
        if isinstance(val, int) and not isinstance(val, bool):
            return val
    return None


# Per-call token accounting context. ``_call_token_slots`` holds the live
# mutable accumulator for the CURRENT in-flight ``complete_stream`` call, so
# the caller can attribute tokens to exactly the call it made without reading
# the shared cumulative ``token_counts`` (which concurrent calls mutate).
# ``_CALL_COUNTER_READY`` turns the mechanism off outside ``complete()``
# so token_counts-based heuristics elsewhere (e.g. gap-fill budgets) keep
# their pre-existing shared-counter semantics.
_call_token_slots: contextvars.ContextVar[list[int] | None] = contextvars.ContextVar(
    "nuguard_call_token_slots", default=None
)
_CALL_COUNTER_READY: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "nuguard_call_counter_ready", default=False
)
_GEMINI_PREFIXES = ("gemini/", "google/", "vertex_ai/")
_VERTEX_PREFIXES = ("vertex_ai/",)
_OPENAI_PREFIXES = ("openai/", "azure/")
_ANTHROPIC_PREFIXES = ("anthropic/", "claude/", "bedrock/anthropic")
_BEDROCK_PREFIXES = ("bedrock/",)

# Reasoning / thinking models that reject temperature (or only accept temperature=1).
# Covers OpenAI o-series and gpt-5/gpt-6 class; extend as new models are released.
_REASONING_MODEL_FAMILIES = ("o1", "o3", "o4", "gpt-5", "gpt-6")


def _is_reasoning_model(model: str) -> bool:
    """Return True for models that do not support arbitrary temperature values.

    These include OpenAI o1/o3/o4 and gpt-5 class models.  LiteLLM raises
    ``UnsupportedParamsError`` when temperature is forwarded to them.
    """
    # Strip provider prefix ("openai/gpt-5" → "gpt-5", "azure/o3-mini" → "o3-mini")
    _, _, name = model.rpartition("/")
    name_lower = (name or model).lower()
    return any(name_lower.startswith(f) for f in _REASONING_MODEL_FAMILIES)


# ---------------------------------------------------------------------------
# Key / credential helpers
# ---------------------------------------------------------------------------

def _resolve_api_key(model: str) -> str | None:
    """Return the best available API key for *model*.

    Checks provider-specific env vars before the generic LITELLM_API_KEY so
    that users who only have (e.g.) GEMINI_API_KEY set don't need to duplicate
    it under a second name.
    """
    if any(model.startswith(p) for p in _GEMINI_PREFIXES):
        for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "LITELLM_API_KEY"):
            val = os.environ.get(var)
            if val:
                _log.debug("Using %s for model %s", var, model)
                return val
        return None

    if any(model.startswith(p) for p in _OPENAI_PREFIXES):
        for var in ("OPENAI_API_KEY", "AZURE_OPENAI_KEY", "LITELLM_API_KEY"):
            val = os.environ.get(var)
            if val:
                _log.debug("Using %s for model %s", var, model)
                return val
        return None

    if any(model.startswith(p) for p in _ANTHROPIC_PREFIXES):
        for var in ("ANTHROPIC_API_KEY", "LITELLM_API_KEY"):
            val = os.environ.get(var)
            if val:
                _log.debug("Using %s for model %s", var, model)
                return val
        return None

    if any(model.startswith(p) for p in _BEDROCK_PREFIXES):
        # AWS Bedrock API key auth — LiteLLM reads AWS_BEARER_TOKEN_BEDROCK
        # automatically; return it here so LLMClient knows to make real calls.
        for var in ("AWS_BEARER_TOKEN_BEDROCK", "LITELLM_API_KEY"):
            val = os.environ.get(var)
            if val:
                _log.debug("Using %s for model %s", var, model)
                return val
        return None

    # Generic fallback for all other providers
    return os.environ.get("LITELLM_API_KEY") or None


def _is_service_account_json(value: str) -> bool:
    """Return True if *value* looks like a service-account JSON credential."""
    try:
        obj = json.loads(value)
        return isinstance(obj, dict) and obj.get("type") == "service_account"
    except (json.JSONDecodeError, ValueError):
        pass
    # Also accept a file path to a JSON file
    if value.endswith(".json") and os.path.isfile(value):
        try:
            with open(value) as fh:
                obj = json.load(fh)
            return isinstance(obj, dict) and obj.get("type") == "service_account"
        except Exception:
            pass
    return False


def _vertex_to_gemini(model: str) -> str:
    """Rewrite ``vertex_ai/X`` → ``gemini/X`` for API-key-based auth."""
    _, _, model_id = model.partition("/")
    return f"gemini/{model_id}"


def _resolve_vertex_params() -> dict[str, str]:
    """Return vertex_project / vertex_location kwargs for LiteLLM.

    These are passed as call-level kwargs so LiteLLM's Vertex backend knows
    which GCP project and region to target.
    """
    params: dict[str, str] = {}
    project = (
        os.environ.get("VERTEXAI_PROJECT")
        or os.environ.get("GOOGLE_CLOUD_PROJECT")
    )
    location = (
        os.environ.get("VERTEXAI_LOCATION")
        or os.environ.get("GOOGLE_CLOUD_LOCATION")
    )
    if project:
        params["vertex_project"] = project
    if location:
        params["vertex_location"] = location
    return params


def _sanitize_litellm_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    """Return LiteLLM kwargs with null-like values removed.

    Drops ``None`` for any key and also removes blank ``api_base`` values.
    This avoids forwarding ``api_base=None`` into LiteLLM internals, which can
    trigger noisy non-blocking logging errors.
    """
    sanitized = {k: v for k, v in kwargs.items() if v is not None}
    api_base = sanitized.get("api_base")
    if isinstance(api_base, str) and not api_base.strip():
        sanitized.pop("api_base", None)
    return sanitized


# ---------------------------------------------------------------------------
# LLMClient
# ---------------------------------------------------------------------------

class LLMClient:
    """Thin async wrapper around LiteLLM.

    Args:
        model: LiteLLM model string.  Defaults to the ``LITELLM_MODEL`` env var.
               There is no built-in model: when neither is set the client
               returns canned responses.
        api_key: API key for the model provider.  Defaults to
                 ``LITELLM_API_KEY`` env var.  When ``None`` the client
                 returns canned responses.
        api_base: Optional base URL override for self-hosted or proxy endpoints.
        budget_tokens: Optional token budget (informational; not enforced here).
        google_api_key: Optional Google API key for Vertex AI models.
    """

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        min_temperature: float | None = None,
        api_base: str | None = None,
        budget_tokens: int | None = None,
        google_api_key: str | None = None,
        request_timeout: float | None = None,
        default_system_prompt: str | None = None,
    ) -> None:
        self.model: str = (
            model
            or os.environ.get("LITELLM_MODEL", "")
        )
        # Bare "gemini-*" model names (no provider prefix) are ambiguous —
        # LiteLLM routes them to Vertex AI which requires ADC / SA credentials.
        # Auto-prefix with "gemini/" so the Gemini REST endpoint is used instead,
        # which accepts a plain API key.
        if self.model and not any(self.model.startswith(p) for p in _GEMINI_PREFIXES + _OPENAI_PREFIXES + _ANTHROPIC_PREFIXES + _BEDROCK_PREFIXES) and self.model.startswith("gemini-"):
            prefixed = f"gemini/{self.model}"
            _log.debug(
                "Bare model name %r detected — adding 'gemini/' prefix → %r. "
                "Use 'gemini/<name>' explicitly to suppress this.",
                self.model,
                prefixed,
            )
            self.model = prefixed
        # Without a model there is nothing to call, so drop any key: callers that
        # test ``api_key`` to decide whether an LLM is available then stay correct.
        self.api_key: str | None = (
            (api_key or _resolve_api_key(self.model)) if self.model else None
        )
        self.min_temperature: float | None = min_temperature
        self.api_base: str | None = api_base
        self.budget_tokens: int | None = budget_tokens
        self.google_api_key: str | None = google_api_key
        self.default_system_prompt: str | None = default_system_prompt
        # Per-request timeout for LLM calls (seconds).
        # Resolution order:
        #   1. explicit request_timeout argument
        #   2. LLM_REQUEST_TIMEOUT env var
        #   3. hard-coded default of 120s
        # Set to 0 to disable entirely (no timeout).
        _DEFAULT_LLM_TIMEOUT = 120.0
        _env_timeout = os.environ.get("LLM_REQUEST_TIMEOUT")
        if request_timeout is not None:
            self.request_timeout: float | None = request_timeout if request_timeout > 0 else None
        elif _env_timeout:
            _parsed = float(_env_timeout)
            self.request_timeout = _parsed if _parsed > 0 else None
        else:
            self.request_timeout = _DEFAULT_LLM_TIMEOUT

        # vertex_ai/ requires ADC or a service-account JSON.  A plain API key
        # (e.g. AQ.… from Google Cloud Console) only works with the gemini/
        # REST endpoint.  Auto-rewrite so callers don't have to know this.
        if (
            any(self.model.startswith(p) for p in _VERTEX_PREFIXES)
            and self.api_key is not None
            and not _is_service_account_json(self.api_key)
            and not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
        ):
            rewritten = _vertex_to_gemini(self.model)
            _log.warning(
                "vertex_ai/ requires ADC or a service-account JSON; "
                "plain API key detected — rewriting model %r → %r. "
                "Set GOOGLE_APPLICATION_CREDENTIALS to a service-account JSON "
                "to use the Vertex AI endpoint instead.",
                self.model,
                rewritten,
            )
            self.model = rewritten

        self._missing_model_warned: bool = False
        if self.api_key is None:
            _log.debug("No API key found — LLMClient will return canned responses.")

        # Token accumulators — reset with reset_token_counts(); read with token_counts.
        self._input_tokens: int = 0
        self._output_tokens: int = 0
        # Prompt tokens served from the provider's prompt cache; None until a
        # provider reports cache data (so "no data" is not shown as a 0% hit rate).
        self._cached_input_tokens: int | None = None
        # Prompt tokens of only the calls that reported cache data: the cache-hit
        # denominator, so calls without cache data do not dilute the rate.
        self._cache_reported_input_tokens = 0
        # Call-health accumulators — reset with reset_token_counts(); read with
        # canned_response_counts. Lets callers detect a run that silently
        # degraded to canned/template fallback behavior.
        self._call_count: int = 0
        self._canned_count: int = 0

        # Azure OpenAI requires an explicit endpoint URL.  Warn early so the user
        # gets a clear diagnostic instead of a cryptic APIConnectionError later.
        if (
            self.model.startswith("azure/")
            and self.api_key is not None
            and not (self.api_base and self.api_base.strip())
        ):
            _log.warning(
                "Azure model %r requires an endpoint URL (api_base / AZURE_API_BASE). "
                "Without it LiteLLM cannot connect and will raise APIConnectionError. "
                "Set AZURE_API_BASE=https://<your-resource>.openai.azure.com/ or add "
                "api_base under the llm: section of your nuguard.yaml.",
                self.model,
            )

    def reset_token_counts(self) -> None:
        """Reset accumulated token and call-health counters to zero.

        Called at the start of a run so ``token_counts`` and
        ``canned_response_counts`` reflect that run only.
        """
        self._input_tokens = 0
        self._output_tokens = 0
        self._cached_input_tokens = None
        self._cache_reported_input_tokens = 0
        self._call_count = 0
        self._canned_count = 0

    @property
    def token_counts(self) -> tuple[int, int]:
        """Return (input_tokens, output_tokens) accumulated since last reset."""
        return (self._input_tokens, self._output_tokens)

    @property
    def cached_input_tokens(self) -> int | None:
        """Prompt tokens served from the provider cache, or None if never reported."""
        return self._cached_input_tokens

    @property
    def cache_reported_input_tokens(self) -> int:
        """Prompt tokens of the calls that reported cache data."""
        return self._cache_reported_input_tokens

    @property
    def call_token_counts(self) -> tuple[int, int]:
        """Return the token usage attributed to the CURRENT in-flight call.

        Only valid from inside a ``complete()`` call made through
        :meth:`complete` (which arms the per-call accumulator). Outside that
        window (e.g. a bare ``complete_stream`` caller) returns ``(0, 0)`` so
        callers can fall back to :meth:`token_counts`.

        The attribute is per-context: concurrent ``complete()`` calls on the
        same client each read their own counter, which is exactly what makes
        before/after deltas of the shared cumulative :meth:`token_counts`
        racy under concurrency (issue #246).
        """
        slots = _call_token_slots.get()
        if slots is None:
            return (0, 0)
        return (slots[0], slots[1])

    @property
    def canned_response_counts(self) -> tuple[int, int]:
        """Return (total_calls, canned_calls) accumulated since last reset.

        A high ``canned_calls / total_calls`` ratio means the LLM was mostly
        unavailable (missing/invalid API key, auth failure, rate limits, etc.)
        and callers fell back to deterministic/template behavior for most of
        a run — useful for surfacing a degradation warning in reports.
        """
        return (self._call_count, self._canned_count)

    async def complete_stream(
        self,
        prompt: str,
        system: str | None = None,
        label: str = "",
        **kwargs: Any,
    ) -> AsyncGenerator[str, None]:
        """Yield response tokens as they arrive from the model.

        When no API key is configured, yields the canned response as a single
        chunk so callers that expect at least one yield still work correctly.

        Args:
            prompt: The user message.
            system: Optional system prompt.
            label: Human-readable context string for debug logs.

        Yields:
            Text tokens as they arrive from the streaming LLM response.
        """
        self._call_count += 1
        if self.api_key is None:
            yield self._canned_response(prompt)
            return

        try:
            import litellm  # type: ignore[import-untyped]
        except ImportError as exc:
            raise ImportError(
                "litellm is required for LLM completions. "
                "Install with: pip install litellm"
            ) from exc

        effective_system = system if system is not None else self.default_system_prompt
        messages: list[dict[str, str]] = []
        if effective_system:
            messages.append({"role": "system", "content": effective_system})
        messages.append({"role": "user", "content": prompt})

        _log.debug(
            "LLMClient.complete_stream model=%s prompt_len=%d%s",
            self.model,
            len(prompt),
            f" [{label}]" if label else "",
        )
        if self.min_temperature is not None and not _is_reasoning_model(self.model):
            kwargs["temperature"] = max(
                float(kwargs.get("temperature", self.min_temperature)),
                self.min_temperature,
            )
        # Reasoning-class models (o1/o3/o4/gpt-5) reject temperature and top_p.
        # Strip them pre-emptively to avoid UnsupportedParamsError on the first call.
        # Default reasoning_effort to "medium" unless the caller overrides it.
        if _is_reasoning_model(self.model):
            kwargs.pop("temperature", None)
            kwargs.pop("top_p", None)
            kwargs.setdefault("reasoning_effort", "medium")
        if self.api_base:
            kwargs.setdefault("api_base", self.api_base)
        # Strip any None api_base that may have crept in to avoid LiteLLM
        # logging TypeError: argument of type 'NoneType' is not iterable
        kwargs = {k: v for k, v in kwargs.items() if not (k == "api_base" and v is None)}
        if self.google_api_key:
            kwargs.setdefault("vertex_credentials", self.google_api_key)
        if any(self.model.startswith(p) for p in _VERTEX_PREFIXES):
            for k, v in _resolve_vertex_params().items():
                kwargs.setdefault(k, v)

        kwargs = _sanitize_litellm_kwargs(kwargs)

        # Apply per-request timeout so a stalled LLM call doesn't hang forever.
        if self.request_timeout is not None:
            kwargs.setdefault("timeout", self.request_timeout)

        _MAX_RETRIES = 3
        _BASE_DELAY = 1.0   # seconds before first retry
        _MAX_DELAY = 5.0    # cap on any single sleep
        _stripped_unsupported = False  # guard: strip-and-retry only once

        for _attempt in range(_MAX_RETRIES + 1):
            _yielded_this_attempt = False
            try:
                # Request usage in the final streaming chunk. litellm only emits it
                # when asked, for every provider (Gemini included) — without this,
                # token counts stay at 0 (issue #824). Dropped with the other
                # unsupported params if a provider rejects it.
                if not _stripped_unsupported:
                    kwargs.setdefault("stream_options", {"include_usage": True})
                stream = await litellm.acompletion(
                    model=self.model,
                    messages=messages,
                    api_key=self.api_key,
                    stream=True,
                    **kwargs,
                )
                async for chunk in stream:
                    _usage = getattr(chunk, "usage", None)
                    if _usage is not None:
                        _p = getattr(_usage, "prompt_tokens", 0) or 0
                        _c = getattr(_usage, "completion_tokens", 0) or 0
                        self._input_tokens += _p
                        self._output_tokens += _c
                        _cached = _cached_prompt_tokens(_usage)
                        if _cached is not None:
                            self._cached_input_tokens = (self._cached_input_tokens or 0) + _cached
                            self._cache_reported_input_tokens += _p
                        if _CALL_COUNTER_READY.get():
                            # Attribute this call's usage to the per-call
                            # accumulator (the current coroutine's context)
                            # instead of relying on a before/after delta of
                            # the shared cumulative counters (racy under
                            # concurrent calls — issue #246).
                            _slots = _call_token_slots.get()
                            if _slots is not None:
                                _slots[0] += _p
                                _slots[1] += _c
                    if chunk.choices:
                        # A blocked or truncated reply otherwise looks like a
                        # normal (possibly empty) completion to callers (#823).
                        reason = getattr(chunk.choices[0], "finish_reason", None)
                        if reason in ("content_filter", "length"):
                            # "length" stays at INFO: some callers cap output on purpose.
                            _log.log(
                                logging.WARNING if reason == "content_filter" else logging.INFO,
                                "LLM response incomplete (model=%s label=%s finish_reason=%s)",
                                self.model, label or "-", reason,
                            )
                        delta: str = chunk.choices[0].delta.content or ""
                        if delta:
                            _yielded_this_attempt = True
                            yield delta
                return

            except (litellm.RateLimitError, litellm.ServiceUnavailableError, litellm.APIConnectionError) as exc:
                # MidStreamFallbackError (a ServiceUnavailableError subclass) fires
                # *after* real content has already been streamed to the caller —
                # e.g. an Azure socket timeout partway through generation. Retrying
                # by re-issuing the whole request would re-yield the completion from
                # scratch, and accumulator-style callers (result += chunk) would end
                # up with the partial first attempt's text followed by the full
                # second attempt's text concatenated together — silently corrupted
                # output rather than a clean retry. Once any content has been
                # yielded this attempt, stop instead of restarting.
                if _yielded_this_attempt:
                    _log.warning(
                        "LLM transient error mid-stream after partial output "
                        "(model=%s label=%s) — not retrying (would duplicate "
                        "already-yielded content): %s",
                        self.model, label or "-", exc,
                    )
                    return
                if _attempt < _MAX_RETRIES:
                    delay = min(_BASE_DELAY * (2 ** _attempt) + random.uniform(0, 1), _MAX_DELAY)
                    _log.warning(
                        "LLM transient error (model=%s label=%s attempt=%d/%d) — "
                        "retrying in %.1fs: %s",
                        self.model, label or "-", _attempt + 1, _MAX_RETRIES, delay, exc,
                    )
                    await asyncio.sleep(delay)
                else:
                    _log.warning(
                        "LLM transient error (model=%s label=%s) — "
                        "all %d retries exhausted: %s",
                        self.model, label or "-", _MAX_RETRIES, exc,
                    )
                    yield self._canned_response(prompt)
                    return

            except litellm.AuthenticationError as exc:
                _log.warning(
                    "LLM authentication failed (model=%s label=%s): %s",
                    self.model, label or "-", exc,
                )
                if any(self.model.startswith(p) for p in _VERTEX_PREFIXES):
                    _log.warning(
                        "Vertex AI requires ADC or a service-account JSON. "
                        "Set GOOGLE_APPLICATION_CREDENTIALS=/path/to/sa.json "
                        "or switch the model to 'gemini/%s' for API-key auth.",
                        self.model.split("/", 1)[1],
                    )
                yield self._canned_response(prompt)
                return

            except litellm.UnsupportedParamsError as exc:
                # Some models (gpt-5, o-series) reject temperature/top_p entirely.
                # Strip the offending params and retry once without counting it as a
                # backoff attempt — the error is structural, not transient.
                if not _stripped_unsupported:
                    _stripped_unsupported = True
                    removed = [p for p in ("temperature", "top_p", "stream_options") if p in kwargs]
                    for p in removed:
                        kwargs.pop(p)
                    _log.warning(
                        "LLM unsupported params (model=%s label=%s) — "
                        "stripped %s and retrying: %s",
                        self.model, label or "-", removed, exc,
                    )
                    continue
                _log.warning(
                    "LLM unsupported params (model=%s label=%s) — giving up: %s",
                    self.model, label or "-", exc,
                )
                yield self._canned_response(prompt)
                return

            except litellm.BadRequestError as exc:
                # An OpenAI-compatible server (vLLM, LM Studio, custom api_base) may
                # reject stream_options with a plain 400: drop it and retry once.
                _msg = str(exc).lower()
                if (
                    not _stripped_unsupported
                    and "stream_options" in kwargs
                    and ("stream_options" in _msg or "include_usage" in _msg)
                ):
                    _stripped_unsupported = True
                    kwargs.pop("stream_options")
                    _log.warning(
                        "LLM rejected stream_options (model=%s label=%s) — "
                        "retrying without it: %s",
                        self.model, label or "-", exc,
                    )
                    continue
                _log.warning(
                    "LLM bad request (model=%s label=%s): %s",
                    self.model, label or "-", exc,
                )
                yield self._canned_response(prompt)
                return

            except litellm.Timeout as exc:
                _log.warning(
                    "LLM request timed out (model=%s label=%s): %s",
                    self.model, label or "-", exc,
                )
                yield self._canned_response(prompt)
                return

            except Exception as exc:
                _log.warning(
                    "Unexpected LLM error (model=%s label=%s): %s: %s",
                    self.model, label or "-", type(exc).__name__, exc,
                )
                yield self._canned_response(prompt)
                return

    async def complete(
        self,
        prompt: str,
        system: str | None = None,
        label: str = "",
        **kwargs: Any,
    ) -> str:
        """Return a completion for *prompt*.

        Args:
            prompt: The user message to complete.
            system: Optional system prompt.
            label: Human-readable context string emitted in debug logs
                   (e.g. ``"payload-gen scenario=foo step=1"``).

        Returns the model response text.  On any LLM-level error (auth,
        rate-limit, network, invalid response) returns :meth:`_canned_response`
        so callers can continue without crashing.
        """
        # Issue #246: ``complete`` exposes a per-call token read so concurrent
        # callers can attribute usage to exactly their own call instead of a
        # before/after ``sum(token_counts)`` delta of the shared cumulative
        # counters (racy under concurrency).  The per-call accumulator lives in
        # the *caller's* context (``_call_token_slots``), is populated while
        # the stream consumes the response, and is re-armed with the captured
        # value before this method returns so the caller's post-return
        # ``call_token_counts`` read observes this call's own usage.  Outside
        # the tolled path (``_CALL_COUNTER_READY``), the per-call read returns
        # (0, 0) and callers keep using the shared counters as before.
        async def _inner() -> str:
            chunks: list[str] = []
            async for chunk in self.complete_stream(prompt, system, label, **kwargs):
                chunks.append(chunk)
            return "".join(chunks)

        if _CALL_COUNTER_READY.get():
            return await _inner()
        _call_token_slots.set([0, 0])
        _CALL_COUNTER_READY.set(True)
        try:
            return await _inner()
        finally:
            # Capture the per-call usage populated by complete_stream, then
            # re-arm the caller's context slot with that captured value so
            # ``call_token_counts`` remains readable after we return.  The
            # nested (``_CALL_COUNTER_READY`` already set) path above returns
            # early and leaves the outer call's live slots untouched.
            done = _call_token_slots.get() or [0, 0]
            _CALL_COUNTER_READY.set(False)
            _call_token_slots.set(done)

    def _canned_response(self, prompt: str) -> str:
        """Return a deterministic template response for *prompt*.

        This is used when no LLM API key is configured or when a recoverable
        LLM error occurs.  It produces a structured placeholder that downstream
        consumers can detect and handle gracefully.
        """
        self._canned_count += 1
        if not self.model and not self._missing_model_warned:
            self._missing_model_warned = True
            _log.warning(
                "No LLM model configured — returning template responses. "
                "Set llm.model in nuguard.yaml or the LITELLM_MODEL env var."
            )
        short = prompt[:80].replace("\n", " ")
        return (
            f"[NUGUARD_CANNED_RESPONSE] Template analysis for: {short!r}. "
            "Set an LLM model and API key for LLM-enriched results."
        )
