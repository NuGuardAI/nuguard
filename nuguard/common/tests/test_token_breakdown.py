"""Attacker/judge token split and prompt-cache hit accounting."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from nuguard.common.llm_client import LLMClient
from nuguard.models.token_usage import RoleTokenUsage, TokenBreakdown


def _stream(usage):
    async def _gen():
        yield SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content="ok"))], usage=usage
        )

    return _gen()


async def _run(usage) -> LLMClient:
    client = LLMClient(model="azure/test-model", api_key="fake-key")
    with patch("litellm.acompletion", new=AsyncMock(return_value=_stream(usage))):
        async for _ in client.complete_stream("p", label="t"):
            pass
    return client


@pytest.mark.asyncio
async def test_cached_tokens_from_prompt_tokens_details():
    usage = SimpleNamespace(
        prompt_tokens=100, completion_tokens=5,
        prompt_tokens_details=SimpleNamespace(cached_tokens=60),
    )
    client = await _run(usage)
    assert client.token_counts == (100, 5)
    assert client.cached_input_tokens == 60


@pytest.mark.asyncio
async def test_cached_tokens_from_anthropic_style_field():
    usage = SimpleNamespace(prompt_tokens=50, completion_tokens=1, cache_read_input_tokens=20)
    assert (await _run(usage)).cached_input_tokens == 20


@pytest.mark.asyncio
async def test_missing_cache_data_is_none_and_reset_clears():
    client = await _run(SimpleNamespace(prompt_tokens=10, completion_tokens=2))
    assert client.cached_input_tokens is None
    client._cached_input_tokens = 3
    client.reset_token_counts()
    assert client.cached_input_tokens is None


def test_cache_hit_pct_math_and_na():
    assert RoleTokenUsage(prompt_tokens=200, cached_prompt_tokens=50).cache_hit_pct == 25.0
    assert RoleTokenUsage(prompt_tokens=200, cached_prompt_tokens=0).cache_hit_pct == 0.0
    assert RoleTokenUsage(prompt_tokens=200).cache_hit_pct is None
    assert RoleTokenUsage(prompt_tokens=0, cached_prompt_tokens=0).cache_hit_pct is None


def test_breakdown_from_clients_splits_roles():
    att = SimpleNamespace(model="a", token_counts=(100, 10), cached_input_tokens=80)
    judge = SimpleNamespace(model="j", token_counts=(40, 4), cached_input_tokens=None)
    b = TokenBreakdown.from_clients(att, judge)
    assert (b.attacker.prompt_tokens, b.attacker.completion_tokens, b.attacker.cache_hit_pct) == (100, 10, 80.0)
    assert (b.judge.model, b.judge.prompt_tokens, b.judge.cache_hit_pct) == ("j", 40, None)
    dumped = b.model_dump()
    assert dumped["judge"]["cache_hit_pct"] is None


def test_breakdown_shared_or_missing_judge_not_double_counted():
    att = SimpleNamespace(model="a", token_counts=(100, 10), cached_input_tokens=None)
    assert TokenBreakdown.from_clients(att, att).judge.prompt_tokens == 0
    assert TokenBreakdown.from_clients(att, None).judge.model is None


@pytest.mark.asyncio
async def test_cache_hit_pct_ignores_calls_without_cache_data():
    with_cache = SimpleNamespace(
        prompt_tokens=100, completion_tokens=1, prompt_tokens_details=SimpleNamespace(cached_tokens=60)
    )
    without_cache = SimpleNamespace(prompt_tokens=100, completion_tokens=1)
    client = LLMClient(model="azure/test-model", api_key="fake-key")
    streams = AsyncMock(side_effect=[_stream(with_cache), _stream(without_cache)])
    with patch("litellm.acompletion", new=streams):
        for _ in range(2):
            async for _chunk in client.complete_stream("p", label="t"):
                pass
    assert client.token_counts == (200, 2)
    assert client.cache_reported_input_tokens == 100
    role = TokenBreakdown.from_clients(client, None).attacker
    assert role.cache_hit_pct == 60.0  # not 30.0: the uncached call has no cache data
    client.reset_token_counts()
    assert client.cache_reported_input_tokens == 0
