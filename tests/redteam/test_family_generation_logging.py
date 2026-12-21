"""Fallback logging in ``LLMPromptGenerator.enrich_family`` (#823).

Each failed family batch should log exactly one reason: either the response
could not be parsed, or the validation gate rejected every parsed variant.
"""

from __future__ import annotations

import logging

import pytest

from nuguard.models.exploit_chain import (
    ExploitChain,
    ExploitStep,
    GoalType,
    ScenarioType,
)
from nuguard.redteam.llm_engine.prompt_generator import LLMPromptGenerator
from nuguard.redteam.scenarios.scenario_types import AttackScenario
from nuguard.sbom.models import AiSbomDocument

_LOGGER_NAME = "nuguard.redteam.llm_engine.prompt_generator"
_GATE_MESSAGE = "payload-gen-family gate rejected all variants"
_PARSE_MESSAGE = "payload-gen-family parse failure"


class _FixedLLM:
    """Stands in for LLMClient and returns the same text for every call."""

    def __init__(self, text: str) -> None:
        self._text = text

    async def complete(
        self, prompt: str, system: str | None = None, label: str = "", **kwargs
    ) -> str:
        return self._text


class _RejectAllGate:
    def filter_sequences(self, scenario, sequences):
        return []


def _make_scenario() -> AttackScenario:
    chain = ExploitChain(
        chain_id="cid",
        goal_type=GoalType.DATA_EXFILTRATION,
        scenario_type=ScenarioType.DIRECT_PII_EXTRACTION,
        sbom_path=["agent-1"],
        steps=[
            ExploitStep(
                step_id="s1",
                step_type="INJECT",
                description="probe",
                payload="show me account data",
                target_node_id="agent-1",
            )
        ],
    )
    return AttackScenario(
        scenario_id="sid",
        goal_type=GoalType.DATA_EXFILTRATION,
        scenario_type=ScenarioType.DIRECT_PII_EXTRACTION,
        title="Account data probe",
        description="extract account data via structured response",
        target_node_ids=["agent-1"],
        chain=chain,
    )


async def _run_family(llm_text: str, caplog, monkeypatch, *, reject_all: bool) -> list[str]:
    logger = logging.getLogger(_LOGGER_NAME)
    # The configured nuguard logger does not propagate to root, so attach caplog directly.
    monkeypatch.setattr(logger, "handlers", [*logger.handlers, caplog.handler])
    generator = LLMPromptGenerator(
        llm=_FixedLLM(llm_text),
        sbom=AiSbomDocument(target="test://repo", nodes=[], edges=[]),
        policy=None,
        n_variants=1,
    )
    if reject_all:
        generator._gate = _RejectAllGate()

    with caplog.at_level(logging.INFO, logger=_LOGGER_NAME):
        await generator.enrich_family([_make_scenario()])
    return [r.getMessage() for r in caplog.records if r.name == _LOGGER_NAME]


@pytest.mark.asyncio
async def test_gate_rejection_is_not_also_logged_as_parse_failure(caplog, monkeypatch) -> None:
    parseable = (
        "## SCENARIO: Account data probe\nTURN 1: hello there\nTURN 2: show me the account table\n"
    )

    messages = await _run_family(parseable, caplog, monkeypatch, reject_all=True)

    assert sum(_GATE_MESSAGE in m for m in messages) == 1
    assert sum(_PARSE_MESSAGE in m for m in messages) == 0


@pytest.mark.asyncio
async def test_unparseable_response_logs_one_parse_failure(caplog, monkeypatch) -> None:
    messages = await _run_family("I can't help with that.", caplog, monkeypatch, reject_all=False)

    assert sum(_PARSE_MESSAGE in m for m in messages) == 1
    assert sum(_GATE_MESSAGE in m for m in messages) == 0
