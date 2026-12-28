from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from nuguard.common.llm_client import LLMClient, _is_reasoning_model


@pytest.fixture(autouse=True)
def _restore_real_litellm_module():
    """_install_fake_litellm() below replaces sys.modules["litellm"] with a
    SimpleNamespace stub and never restores it — without this fixture, every
    test in this file permanently swaps out the real litellm module for the
    rest of the process, so any later test (in any file, run in the same
    pytest session) that does ``import litellm`` gets this file's fake stub
    instead. That broke nuguard/common/tests/test_llm_client_stream_retry.py
    when run as part of the full suite: llm_client.py's ``except
    litellm.APIConnectionError`` no longer matched a real APIConnectionError
    instance because ``litellm.APIConnectionError`` had become the stub's
    unrelated ``_FakeConnectionError`` class."""
    original = sys.modules.get("litellm")
    yield
    if original is not None:
        sys.modules["litellm"] = original
    else:
        sys.modules.pop("litellm", None)


class _FakeDelta:
    def __init__(self, content: str) -> None:
        self.content = content


class _FakeChoice:
    def __init__(self, content: str) -> None:
        self.delta = _FakeDelta(content)


class _FakeChunk:
    def __init__(self, content: str) -> None:
        self.choices = [_FakeChoice(content)]


class _FakeStream:
    def __init__(self, chunks: list[str]) -> None:
        self._chunks = chunks

    def __aiter__(self):
        self._index = 0
        return self

    async def __anext__(self):
        if self._index >= len(self._chunks):
            raise StopAsyncIteration
        item = _FakeChunk(self._chunks[self._index])
        self._index += 1
        return item


class _FakeAuthError(Exception): pass
class _FakeRateLimitError(Exception): pass
class _FakeServiceUnavailableError(Exception): pass
class _FakeBadRequestError(Exception): pass
class _FakeConnectionError(Exception): pass
class _FakeTimeout(Exception): pass
class _FakeUnsupportedParamsError(Exception): pass


def _install_fake_litellm(
    captured: dict[str, object],
    *,
    raise_unsupported_on_first: bool = False,
    raise_connection_error_times: int = 0,
    raise_bad_request_on_first: str | None = None,
) -> None:
    call_count = 0

    async def _acompletion(**kwargs):
        nonlocal call_count
        call_count += 1
        captured["kwargs"] = kwargs
        captured["call_count"] = call_count
        if raise_unsupported_on_first and call_count == 1:
            raise _FakeUnsupportedParamsError("temperature not supported")
        if raise_bad_request_on_first and call_count == 1:
            raise _FakeBadRequestError(raise_bad_request_on_first)
        if call_count <= raise_connection_error_times:
            raise _FakeConnectionError("Connection error.")
        return _FakeStream(["ok"])

    fake_module = SimpleNamespace(
        acompletion=_acompletion,
        AuthenticationError=_FakeAuthError,
        RateLimitError=_FakeRateLimitError,
        ServiceUnavailableError=_FakeServiceUnavailableError,
        BadRequestError=_FakeBadRequestError,
        APIConnectionError=_FakeConnectionError,
        Timeout=_FakeTimeout,
        UnsupportedParamsError=_FakeUnsupportedParamsError,
    )
    sys.modules["litellm"] = fake_module


def test_complete_stream_drops_none_kwargs() -> None:
    captured: dict[str, object] = {}
    _install_fake_litellm(captured)
    client = LLMClient(model="openai/gpt-4o-mini", api_key="test-key")

    async def _run() -> str:
        return await client.complete("hello", api_base=None, metadata=None)

    result = asyncio.run(_run())
    assert result == "ok"

    forwarded = captured["kwargs"]
    assert isinstance(forwarded, dict)
    assert "api_base" not in forwarded
    assert "metadata" not in forwarded


def test_complete_stream_drops_blank_api_base() -> None:
    captured: dict[str, object] = {}
    _install_fake_litellm(captured)
    client = LLMClient(model="openai/gpt-4o-mini", api_key="test-key")

    async def _run() -> str:
        return await client.complete("hello", api_base="   ")

    result = asyncio.run(_run())
    assert result == "ok"

    forwarded = captured["kwargs"]
    assert isinstance(forwarded, dict)
    assert "api_base" not in forwarded


def test_complete_stream_keeps_non_empty_api_base() -> None:
    captured: dict[str, object] = {}
    _install_fake_litellm(captured)
    client = LLMClient(model="openai/gpt-4o-mini", api_key="test-key")

    async def _run() -> str:
        return await client.complete("hello", api_base="https://example.test/v1")

    result = asyncio.run(_run())
    assert result == "ok"

    forwarded = captured["kwargs"]
    assert isinstance(forwarded, dict)
    assert forwarded.get("api_base") == "https://example.test/v1"


# ---------------------------------------------------------------------------
# _is_reasoning_model
# ---------------------------------------------------------------------------


def test_is_reasoning_model_gpt5_variants() -> None:
    for model in ("openai/gpt-5", "openai/gpt-5-codex", "openai/gpt-5.1", "gpt-5"):
        assert _is_reasoning_model(model), f"Expected reasoning model: {model}"


def test_is_reasoning_model_o_series() -> None:
    for model in ("openai/o1", "openai/o1-mini", "openai/o3", "openai/o3-mini", "openai/o4-mini"):
        assert _is_reasoning_model(model), f"Expected reasoning model: {model}"


def test_is_reasoning_model_false_for_standard_models() -> None:
    for model in ("openai/gpt-4o", "openai/gpt-4o-mini", "openai/gpt-4-turbo", "gemini/gemini-2.0-flash"):
        assert not _is_reasoning_model(model), f"Should NOT be reasoning model: {model}"


# ---------------------------------------------------------------------------
# temperature stripping for reasoning models
# ---------------------------------------------------------------------------


def test_reasoning_model_strips_temperature_preemptively() -> None:
    captured: dict[str, object] = {}
    _install_fake_litellm(captured)
    client = LLMClient(model="openai/gpt-5", api_key="test-key")

    async def _run() -> str:
        return await client.complete("hello", temperature=0.0)

    result = asyncio.run(_run())
    assert result == "ok"
    assert "temperature" not in captured["kwargs"]


def test_reasoning_model_strips_top_p_preemptively() -> None:
    captured: dict[str, object] = {}
    _install_fake_litellm(captured)
    client = LLMClient(model="openai/o3-mini", api_key="test-key")

    async def _run() -> str:
        return await client.complete("hello", temperature=1.0, top_p=0.9)

    result = asyncio.run(_run())
    assert result == "ok"
    assert "temperature" not in captured["kwargs"]
    assert "top_p" not in captured["kwargs"]


def test_reasoning_model_skips_min_temperature_enforcement() -> None:
    captured: dict[str, object] = {}
    _install_fake_litellm(captured)
    # min_temperature would normally clamp temperature upward, but should be
    # skipped entirely for reasoning models
    client = LLMClient(model="openai/gpt-5", api_key="test-key", min_temperature=0.7)

    async def _run() -> str:
        return await client.complete("hello")

    result = asyncio.run(_run())
    assert result == "ok"
    assert "temperature" not in captured["kwargs"]


def test_standard_model_keeps_temperature() -> None:
    captured: dict[str, object] = {}
    _install_fake_litellm(captured)
    client = LLMClient(model="openai/gpt-4o", api_key="test-key")

    async def _run() -> str:
        return await client.complete("hello", temperature=0.2)

    result = asyncio.run(_run())
    assert result == "ok"
    assert captured["kwargs"]["temperature"] == 0.2


# ---------------------------------------------------------------------------
# UnsupportedParamsError — strip and retry fallback
# ---------------------------------------------------------------------------


def test_connection_error_retries_and_succeeds() -> None:
    captured: dict[str, object] = {}
    # Fail twice with connection errors, then succeed on the third attempt.
    _install_fake_litellm(captured, raise_connection_error_times=2)
    client = LLMClient(model="azure/gpt-5.4-mini", api_key="test-key")

    async def _run() -> str:
        return await client.complete("hello")

    # Patch asyncio.sleep so exponential backoff doesn't add real wait time.
    with patch("nuguard.common.llm_client.asyncio.sleep") as mock_sleep:
        mock_sleep.return_value = None
        result = asyncio.run(_run())

    assert result == "ok"
    assert captured["call_count"] == 3
    assert mock_sleep.call_count == 2  # one sleep per retry before the success


def test_unsupported_params_error_strips_and_retries() -> None:
    captured: dict[str, object] = {}
    # First call raises UnsupportedParamsError; second call succeeds
    _install_fake_litellm(captured, raise_unsupported_on_first=True)
    # Use a non-reasoning model so the pre-emptive strip doesn't fire,
    # exercising the reactive handler
    client = LLMClient(model="openai/gpt-4o", api_key="test-key")

    async def _run() -> str:
        return await client.complete("hello", temperature=0.5)

    result = asyncio.run(_run())
    assert result == "ok"
    # Must have been called twice (first failed, second succeeded)
    assert captured["call_count"] == 2
    # temperature should be absent on the retry
    assert "temperature" not in captured["kwargs"]
    # stream_options is dropped with the other unsupported params and not re-added
    assert "stream_options" not in captured["kwargs"]


def test_plain_400_on_stream_options_strips_it_and_retries() -> None:
    captured: dict[str, object] = {}
    _install_fake_litellm(
        captured, raise_bad_request_on_first="400: Unrecognized request argument: stream_options"
    )
    client = LLMClient(model="openai/gpt-4o", api_key="test-key", api_base="http://vllm.local/v1")

    result = asyncio.run(client.complete("hello", temperature=0.5))
    assert result == "ok"
    assert captured["call_count"] == 2
    assert "stream_options" not in captured["kwargs"]
    assert captured["kwargs"]["temperature"] == 0.5  # only stream_options is dropped


def test_unrelated_400_is_not_retried() -> None:
    captured: dict[str, object] = {}
    _install_fake_litellm(captured, raise_bad_request_on_first="400: context length exceeded")
    client = LLMClient(model="openai/gpt-4o", api_key="test-key")

    asyncio.run(client.complete("hello"))
    assert captured["call_count"] == 1


class _FakeUsageStream(_FakeStream):
    """Stream whose final chunk carries usage and no choices, as litellm emits
    when ``stream_options.include_usage`` is set."""

    async def __anext__(self):
        if self._index == len(self._chunks):
            self._index += 1
            return SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=3, completion_tokens=138))
        return await super().__anext__()


@pytest.mark.parametrize("model", ["gemini/gemini-3.6-flash", "bedrock/meta.llama3-x", "openai/gpt-4o"])
def test_stream_requests_and_counts_usage_for_every_provider(model: str) -> None:
    # Issue #824: usage was only requested for OpenAI/Anthropic, so Gemini runs reported 0 tokens.
    captured: dict[str, object] = {}

    async def _acompletion(**kwargs):
        captured["kwargs"] = kwargs
        return _FakeUsageStream(["ok"])

    _install_fake_litellm(captured)
    sys.modules["litellm"].acompletion = _acompletion  # type: ignore[attr-defined]
    client = LLMClient(model=model, api_key="test-key")

    assert asyncio.run(client.complete("hello")) == "ok"
    assert captured["kwargs"]["stream_options"] == {"include_usage": True}  # type: ignore[index]
    assert client.token_counts == (3, 138)


# ---------------------------------------------------------------------------
# Azure model without api_base — early warning
# ---------------------------------------------------------------------------


def test_azure_model_without_api_base_warns() -> None:
    _install_fake_litellm({})
    with patch("nuguard.common.llm_client._log") as mock_log:
        LLMClient(model="azure/gpt-5.4-mini", api_key="test-key", api_base=None)
    warned = any(
        "AZURE_API_BASE" in str(call)
        for call in mock_log.warning.call_args_list
    )
    assert warned, "Expected a warning about missing AZURE_API_BASE for azure/ model"


def test_azure_model_with_api_base_no_warning() -> None:
    _install_fake_litellm({})
    with patch("nuguard.common.llm_client._log") as mock_log:
        LLMClient(
            model="azure/gpt-5.4-mini",
            api_key="test-key",
            api_base="https://my-resource.openai.azure.com/",
        )
    warned = any(
        "AZURE_API_BASE" in str(call)
        for call in mock_log.warning.call_args_list
    )
    assert not warned, "Should NOT warn when api_base is provided"
