"""Shared token-usage model for all NuGuard check results."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, PrivateAttr, computed_field


class RoleTokenUsage(BaseModel):
    """Token usage of one LLM role (attacker or judge)."""

    model: str | None = None
    prompt_tokens: int = 0
    # None when the provider reported no cache data (distinct from 0 cached).
    cached_prompt_tokens: int | None = None
    completion_tokens: int = 0
    # Prompt tokens of the calls that reported cache data (the hit-rate base).
    # shortcut: private, so it is lost on a dict round-trip and the rate then falls
    # back to all prompt tokens; make it a field if consumers need it after reload.
    _cache_basis_tokens: int | None = PrivateAttr(default=None)

    @computed_field  # type: ignore[misc]
    @property
    def cache_hit_pct(self) -> float | None:
        """Percent of prompt tokens served from cache; None (n/a) without cache data."""
        basis = self._cache_basis_tokens or self.prompt_tokens
        if self.cached_prompt_tokens is None or basis <= 0:
            return None
        return round(100.0 * self.cached_prompt_tokens / basis, 1)


class TokenBreakdown(BaseModel):
    """Attacker (``redteam.llm``) vs judge (``redteam.eval_llm``) token usage."""

    attacker: RoleTokenUsage = RoleTokenUsage()
    judge: RoleTokenUsage = RoleTokenUsage()

    @classmethod
    def from_clients(cls, attacker_llm: Any, judge_llm: Any) -> "TokenBreakdown":
        """Build from two ``LLMClient``-like objects (either may be None).

        A judge that is the same object as the attacker is not metered
        separately, so the judge row stays empty rather than double counting.
        """

        def _role(llm: Any) -> RoleTokenUsage:
            if llm is None:
                return RoleTokenUsage()
            p, c = llm.token_counts
            role = RoleTokenUsage(
                model=getattr(llm, "model", None),
                prompt_tokens=p,
                cached_prompt_tokens=getattr(llm, "cached_input_tokens", None),
                completion_tokens=c,
            )
            basis = getattr(llm, "cache_reported_input_tokens", None)
            role._cache_basis_tokens = basis if isinstance(basis, int) else None
            return role

        return cls(
            attacker=_role(attacker_llm),
            judge=_role(None if judge_llm is attacker_llm else judge_llm),
        )


class TokenUsage(BaseModel):
    """LLM token consumption for a single check run.

    Embedded in AnalysisResult, BehaviorAnalysisResult, PolicyCheckResult,
    and RedteamOrchestrator so every module surfaces the same fields.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    llm_model: str | None = None
    breakdown: TokenBreakdown | None = None

    @computed_field  # type: ignore[misc]
    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def __add__(self, other: "TokenUsage") -> "TokenUsage":
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            llm_model=self.llm_model or other.llm_model,
        )
