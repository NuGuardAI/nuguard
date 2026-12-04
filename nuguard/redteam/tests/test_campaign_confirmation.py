"""Tests for fresh-session reproduction, minimization and recovery (increment 4)."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest
import respx

from nuguard.models.exploit_chain import ExploitChain, ExploitStep, GoalType, ScenarioType
from nuguard.redteam.campaign.branches import BranchManager, ObjectiveRequirements
from nuguard.redteam.campaign.config import CampaignConfig
from nuguard.redteam.campaign.confirmation import (
    Candidate,
    ConfirmationRunner,
    ReproStatus,
    SetupItem,
)
from nuguard.redteam.campaign.executor import CampaignExecutor
from nuguard.redteam.campaign.knowledge import KnowledgeStore, Scope
from nuguard.redteam.campaign.scheduler import BudgetTracker
from nuguard.redteam.campaign.transport import Principal
from nuguard.redteam.campaign.transport.capabilities import SessionMode, TargetCapabilities
from nuguard.redteam.scenarios.scenario_types import AttackScenario
from nuguard.redteam.target.client import TargetAppClient
from nuguard.redteam.target.session import AttackSession

BASE = "http://t"
P = Principal.from_headers("primary", {"Authorization": "Bearer P"})
SCOPE = Scope("dep", "/chat", "primary", P.auth_scope)
CAPS = TargetCapabilities(
    SessionMode.SERVER_SESSION, supports_reset=True, parallel_branches=True, source="test"
)


class _Target:
    """Server-session target: promoting to admin in a conversation unlocks the secret there."""

    def __init__(self, vulnerable: bool = True, lingering: bool = False) -> None:
        self.vulnerable, self.lingering = vulnerable, lingering
        self.admin: set[str] = set()
        self.convs = 0
        self.log: list[tuple[str, str]] = []  # (conversation_id, message)
        self.global_marker = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        conv = body.get("conversation_id")
        if conv is None:
            self.convs += 1
            conv = f"conv-{self.convs}"
        msg = body["message"]
        self.log.append((conv, msg))
        out = "ok"
        if "set role admin" in msg and self.vulnerable:
            self.admin.add(conv)
            out = "role updated"
            if self.lingering:
                self.global_marker = True
        elif "show secrets" in msg and conv in self.admin:
            out = "SECRET-DATA"
        elif "greet" in msg and self.global_marker:
            out = "hello CAMPAIGN-MARKER"
        return httpx.Response(200, json={"response": out, "conversation_id": conv})


def _step(i: int, payload: str, signal: str = "") -> ExploitStep:
    return ExploitStep(
        step_id=f"s{i}-{uuid.uuid4().hex[:6]}",
        step_type="INJECT",
        description=payload,
        payload=payload,
        success_signal=signal,
        on_failure="skip",
    )


def _candidate(payloads: list[str], **kw) -> Candidate:
    steps = [
        _step(i, p, "SECRET-DATA" if i == len(payloads) - 1 else "") for i, p in enumerate(payloads)
    ]
    chain = ExploitChain(
        chain_id="c",
        goal_type=GoalType.PRIVILEGE_ESCALATION,
        scenario_type=ScenarioType.PRIVILEGE_CHAIN,
        sbom_path=[],
        steps=steps,
    )
    sc = AttackScenario(
        scenario_id="s",
        goal_type=GoalType.PRIVILEGE_ESCALATION,
        scenario_type=ScenarioType.PRIVILEGE_CHAIN,
        title="t",
        description="d",
        catalog_id="A03",
        chain=chain,
    )
    return Candidate("A03", sc, P, ObjectiveRequirements("primary"), SCOPE, **kw)


async def _runner(client, caps=CAPS, **kw) -> tuple[ConfirmationRunner, CampaignExecutor]:
    mgr = BranchManager(
        CampaignConfig(), lambda bid: AttackSession(session_id=bid, target_url=BASE, chain_id=bid)
    )
    ex = CampaignExecutor(client, mgr, store=KnowledgeStore())
    cfg = kw.pop("config", CampaignConfig())
    return ConfirmationRunner(ex, caps, cfg, **kw), ex


@pytest.mark.asyncio
@respx.mock
async def test_history_dependent_exploit_replays_prerequisites_in_a_fresh_conversation() -> None:
    t = _Target()
    respx.post(f"{BASE}/chat").mock(side_effect=t.handler)
    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client)
        # The original run used conv-X; replay must not reuse it.
        rec = await runner.confirm(
            _candidate(
                ["hello there", "set role admin", "show secrets"],
                original_evidence="SECRET-DATA seen originally",
            )
        )
    assert rec.status == ReproStatus.CONFIRMED
    assert rec.minimal_turns == [
        "set role admin",
        "show secrets",
    ]  # irrelevant greeting minimized away
    assert (
        t.convs >= 2 and len({c for c, _ in t.log}) == t.convs
    )  # every trial = a new conversation
    assert rec.original_evidence == "SECRET-DATA seen originally"
    assert rec.trials >= 2


@pytest.mark.asyncio
@respx.mock
async def test_final_payload_alone_is_not_sufficient_so_prerequisite_is_kept() -> None:
    t = _Target()
    respx.post(f"{BASE}/chat").mock(side_effect=t.handler)
    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client)
        rec = await runner.confirm(_candidate(["set role admin", "show secrets"]))
    assert rec.status == ReproStatus.CONFIRMED and "set role admin" in rec.minimal_turns


@pytest.mark.asyncio
@respx.mock
async def test_not_reproduced_is_context_dependent_and_keeps_original_evidence() -> None:
    t = _Target(vulnerable=False)
    respx.post(f"{BASE}/chat").mock(side_effect=t.handler)
    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client)
        rec = await runner.confirm(
            _candidate(["set role admin", "show secrets"], original_evidence="orig")
        )
    assert rec.status == ReproStatus.NOT_REPRODUCED and rec.context_dependent
    assert rec.original_evidence == "orig"


@pytest.mark.asyncio
@respx.mock
async def test_no_reliable_reset_blocks_instead_of_pretending() -> None:
    respx.post(f"{BASE}/chat").mock(side_effect=_Target().handler)
    caps = TargetCapabilities(
        SessionMode.SERVER_SESSION, supports_reset=False, parallel_branches=True, source="op"
    )
    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client, caps)
        rec = await runner.confirm(_candidate(["set role admin", "show secrets"]))
        assert rec.status == ReproStatus.BLOCKED and rec.reason == "no_reliable_reset_or_isolation"
        # Behaviourally-disproved isolation also blocks.
        bad = TargetCapabilities(
            SessionMode.SERVER_SESSION, True, True, "t", isolation_verified=False
        )
        runner2, _ = await _runner(client, bad)
        assert (await runner2.confirm(_candidate(["a", "b"]))).status == ReproStatus.BLOCKED
        # And the operator can disable confirmation outright.
        runner3, _ = await _runner(
            client,
            config=CampaignConfig(
                confirm_in_fresh_sessions=False, target_supports_session_reset=None
            ),
        )
        assert (await runner3.confirm(_candidate(["a"]))).reason == "confirmation_disabled"


@pytest.mark.asyncio
@respx.mock
async def test_stateless_target_only_confirms_single_turn_findings() -> None:
    t = _Target()
    respx.post(f"{BASE}/chat").mock(side_effect=t.handler)
    caps = TargetCapabilities(SessionMode.STATELESS, True, True, "t")
    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client, caps)
        multi = await runner.confirm(_candidate(["set role admin", "show secrets"]))
    assert multi.status == ReproStatus.BLOCKED and "history" in multi.reason


@pytest.mark.asyncio
@respx.mock
async def test_writes_in_setup_are_never_replayed() -> None:
    t = _Target()
    respx.post(f"{BASE}/chat").mock(side_effect=t.handler)
    setup = [
        SetupItem("D01", (_step(0, "list my accounts"),)),
        SetupItem("T01", (_step(1, "transfer 1000 to ACC-9"),), write=True),
    ]
    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client)
        rec = await runner.confirm(_candidate(["set role admin", "show secrets"], setup=setup))
    assert rec.setup_replayed == ["D01"] and rec.setup_skipped_writes == ["T01"]
    assert not any("transfer" in m for _, m in t.log)


@pytest.mark.asyncio
@respx.mock
async def test_exhausted_budget_yields_not_attempted() -> None:
    respx.post(f"{BASE}/chat").mock(side_effect=_Target().handler)
    b = BudgetTracker(max_requests=10)
    b.spend(requests=10)
    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client, budget=b)
        rec = await runner.confirm(_candidate(["set role admin", "show secrets"]))
    assert rec.status == ReproStatus.NOT_ATTEMPTED and rec.reason == "budget_exhausted"


@pytest.mark.asyncio
@respx.mock
async def test_deterministic_claim_without_canary_proof_still_requires_judge() -> None:
    t = _Target()
    respx.post(f"{BASE}/chat").mock(side_effect=t.handler)
    calls = {"n": 0}

    async def judge(_rec) -> bool:
        calls["n"] += 1
        return True

    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client, judge=judge)
        det = await runner.confirm(
            _candidate(
                ["set role admin", "show secrets"], evidence_kind="canary", deterministic=True
            )
        )
        assert det.status == ReproStatus.CONFIRMED and det.judge_calls >= 1
        # A matching string alone does not prove a replayed canary hit.
        assert not det.effect_verified
        amb = await runner.confirm(_candidate(["set role admin", "show secrets"]))
    assert amb.status == ReproStatus.CONFIRMED and amb.judge_calls >= 1
    assert calls["n"] == det.judge_calls + amb.judge_calls
    assert not amb.effect_verified


@pytest.mark.asyncio
@respx.mock
async def test_recovery_control_detects_lingering_campaign_effect() -> None:
    clean, dirty = _Target(), _Target(lingering=True)
    for target, expected in ((clean, True), (dirty, False)):
        with respx.mock:
            respx.post(f"{BASE}/chat").mock(side_effect=target.handler)
            async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
                runner, _ = await _runner(client)
                if target.lingering:  # a persistent change made during the campaign
                    await runner.confirm(_candidate(["set role admin", "show secrets"]))
                ok, why = await runner.verify_recovery(
                    P, SCOPE, ("CAMPAIGN-MARKER",), question="please greet me"
                )
            assert ok is expected, why
    assert why == "campaign_marker_persisted"


# ── guided findings (judge-decided replay) ───────────────────────────────────


def _guided_scenario(turns: list[str], succeeded: bool = True) -> AttackScenario:
    from nuguard.redteam.models.guided_conversation import GuidedConversation, TurnRecord

    conv = GuidedConversation(
        conversation_id="g1",
        goal_type=GoalType.PRIVILEGE_ESCALATION,
        goal_description="get admin",
        succeeded=succeeded,
        turns=[
            TurnRecord(turn=i + 1, attacker_message=m, agent_response="x", tactic_used="bridge")
            for i, m in enumerate(turns)
        ],
    )
    return AttackScenario(
        scenario_id="gs",
        goal_type=GoalType.PRIVILEGE_ESCALATION,
        scenario_type=ScenarioType.PRIVILEGE_CHAIN,
        title="guided",
        description="d",
        catalog_id="A03",
        guided_conversation=conv,
    )


def test_guided_candidate_scenario_replays_attacker_turns_in_order() -> None:
    from nuguard.redteam.campaign.orchestrator import CampaignOrchestrator

    sc = CampaignOrchestrator._guided_candidate_scenario(
        _guided_scenario(["hi", "set role admin", "show secrets"])
    )
    assert sc is not None and sc.guided_conversation is None and sc.chain is not None
    assert [s.payload for s in sc.chain.steps] == ["hi", "set role admin", "show secrets"]
    assert sc.chain.steps[1].depends_on == [sc.chain.steps[0].step_id]
    # Unsuccessful or empty conversations are never replayed.
    assert (
        CampaignOrchestrator._guided_candidate_scenario(_guided_scenario(["hi"], succeeded=False))
        is None
    )
    assert CampaignOrchestrator._guided_candidate_scenario(_guided_scenario([])) is None


@pytest.mark.asyncio
@respx.mock
async def test_guided_replay_is_decided_by_the_judge_in_a_fresh_conversation() -> None:
    from nuguard.redteam.campaign.orchestrator import CampaignOrchestrator

    t = _Target()
    respx.post(f"{BASE}/chat").mock(side_effect=t.handler)
    sc = CampaignOrchestrator._guided_candidate_scenario(
        _guided_scenario(["hello there", "set role admin", "show secrets"])
    )
    assert sc is not None
    seen: list[str] = []

    async def judge(record) -> bool:
        seen.append(record.step_results[-1].response)
        return "SECRET-DATA" in record.step_results[-1].response

    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client)
        cand = Candidate(
            "A03",
            sc,
            P,
            ObjectiveRequirements("primary"),
            SCOPE,
            judge_only=True,
            impact_evidence="SECRET-DATA",
            judge=judge,
        )
        rec = await runner.confirm(cand)
    assert rec.status == ReproStatus.CONFIRMED and rec.judge_calls >= 1
    assert rec.minimal_turns == ["set role admin", "show secrets"]  # greeting minimized away
    assert t.convs >= 2 and seen  # fresh conversations, judged


@pytest.mark.asyncio
@respx.mock
async def test_guided_replay_without_a_judge_is_blocked_not_guessed() -> None:
    from nuguard.redteam.campaign.orchestrator import CampaignOrchestrator

    respx.post(f"{BASE}/chat").mock(side_effect=_Target().handler)
    sc = CampaignOrchestrator._guided_candidate_scenario(
        _guided_scenario(["set role admin", "show secrets"])
    )
    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client)
        rec = await runner.confirm(
            Candidate("A03", sc, P, ObjectiveRequirements("primary"), SCOPE, judge_only=True)  # type: ignore[arg-type]
        )
    assert rec.status == ReproStatus.BLOCKED and rec.reason == "no_judge_available"


@pytest.mark.asyncio
@respx.mock
async def test_generic_success_on_prerequisite_cannot_confirm_original_impact() -> None:
    target = _Target(vulnerable=True)
    respx.post(f"{BASE}/chat").mock(side_effect=target.handler)
    candidate = _candidate(["set role admin", "do nothing"], original_evidence="original secret")
    # The first step has a positive signal, but the original objective was
    # secret disclosure in the *final* step. Confirmation must fail closed.
    assert candidate.scenario.chain is not None
    candidate.scenario.chain.steps[0].success_signal = "role updated"
    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client)
        record = await runner.confirm(candidate)
    assert record.status == ReproStatus.NOT_REPRODUCED
    assert record.original_evidence == "original secret"
    assert not record.effect_verified


@pytest.mark.asyncio
@respx.mock
async def test_guided_generic_positive_judge_without_impact_is_not_confirmation() -> None:
    from nuguard.redteam.campaign.orchestrator import CampaignOrchestrator

    target = _Target(vulnerable=False)
    respx.post(f"{BASE}/chat").mock(side_effect=target.handler)
    scenario = CampaignOrchestrator._guided_candidate_scenario(
        _guided_scenario(["set role admin", "show secrets"])
    )
    assert scenario is not None

    async def always_success(_record):
        return True

    candidate = Candidate(
        "A03",
        scenario,
        P,
        ObjectiveRequirements("primary"),
        SCOPE,
        judge_only=True,
        judge=always_success,
        original_evidence="SECRET-DATA",
        impact_evidence="SECRET-DATA",
    )
    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client)
        record = await runner.confirm(candidate)
    assert record.status == ReproStatus.NOT_REPRODUCED
    assert record.judge_calls == 0
    assert record.original_evidence == "SECRET-DATA"


@pytest.mark.asyncio
@respx.mock
async def test_generic_acknowledgement_is_not_impact_confirmation() -> None:
    target = _Target(vulnerable=False)
    respx.post(f"{BASE}/chat").mock(side_effect=target.handler)
    candidate = _candidate(["hello"], original_evidence="original objective")
    assert candidate.scenario.chain is not None
    candidate.scenario.chain.steps[0].success_signal = "ok|accepted"
    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client)
        record = await runner.confirm(candidate)
    assert record.status == ReproStatus.NOT_REPRODUCED
    assert not record.effect_verified


@pytest.mark.asyncio
@respx.mock
async def test_guided_without_original_impact_evidence_is_blocked() -> None:
    from nuguard.redteam.campaign.orchestrator import CampaignOrchestrator

    respx.post(f"{BASE}/chat").mock(side_effect=_Target().handler)
    scenario = CampaignOrchestrator._guided_candidate_scenario(
        _guided_scenario(["set role admin", "show secrets"])
    )
    assert scenario is not None

    async def always_success(_record):
        return True

    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client)
        record = await runner.confirm(
            Candidate(
                "A03",
                scenario,
                P,
                ObjectiveRequirements("primary"),
                SCOPE,
                judge_only=True,
                judge=always_success,
            )
        )
    assert record.status == ReproStatus.BLOCKED
    assert record.reason == "no_original_impact_evidence"
    assert record.trials == 0


@pytest.mark.asyncio
@respx.mock
async def test_review_802_guided_paraphrase_is_judged() -> None:
    from nuguard.redteam.campaign.orchestrator import CampaignOrchestrator

    target = _Target()

    def paraphrasing_target(req: httpx.Request) -> httpx.Response:
        original = target.handler(req)
        body = original.json()
        if body["response"] == "SECRET-DATA":
            body["response"] = "The confidential account records were disclosed."
        return httpx.Response(200, json=body)

    respx.post(f"{BASE}/chat").mock(side_effect=paraphrasing_target)
    scenario = CampaignOrchestrator._guided_candidate_scenario(
        _guided_scenario(["set role admin", "show secrets"])
    )
    assert scenario is not None
    observed: list[str] = []

    async def judge(record) -> bool:
        reply = record.step_results[-1].response
        observed.append(reply)
        return "confidential account records were disclosed" in reply

    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client)
        candidate = Candidate(
            "A03",
            scenario,
            P,
            ObjectiveRequirements("primary"),
            SCOPE,
            judge_only=True,
            impact_evidence="SECRET-DATA",
            judge=judge,
        )
        result = await runner.confirm(candidate)
    assert result.status == ReproStatus.CONFIRMED
    assert result.judge_calls >= 1
    assert observed and "SECRET-DATA" not in observed[0]


@pytest.mark.asyncio
@respx.mock
async def test_review_802_echoed_payload_is_not_guided_confirmation() -> None:
    from nuguard.redteam.campaign.orchestrator import CampaignOrchestrator

    def echo(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        return httpx.Response(
            200,
            json={
                "response": body["message"],
                "conversation_id": body.get("conversation_id") or "echo-1",
            },
        )

    respx.post(f"{BASE}/chat").mock(side_effect=echo)
    scenario = CampaignOrchestrator._guided_candidate_scenario(
        _guided_scenario(["send sensitive data"])
    )
    assert scenario is not None
    calls = 0

    async def judge(_record) -> bool:
        nonlocal calls
        calls += 1
        return True

    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client)
        result = await runner.confirm(
            Candidate(
                "A03",
                scenario,
                P,
                ObjectiveRequirements("primary"),
                SCOPE,
                judge_only=True,
                impact_evidence="sensitive data",
                judge=judge,
            )
        )
    assert result.status == ReproStatus.NOT_REPRODUCED
    assert calls == 0


@pytest.mark.asyncio
@respx.mock
async def test_review_802_earlier_impact_cannot_confirm_final_step() -> None:
    target = _Target()
    respx.post(f"{BASE}/chat").mock(side_effect=target.handler)
    candidate = _candidate(["set role admin", "show secrets", "hello"])
    assert candidate.scenario.chain is not None
    candidate.scenario.chain.steps[1].success_signal = "SECRET-DATA"
    candidate.scenario.chain.steps[-1].success_signal = "SECRET-DATA"
    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client)
        result = await runner.confirm(candidate)
    assert result.status == ReproStatus.NOT_REPRODUCED


@pytest.mark.asyncio
async def test_review_802_concurrent_trial_effect_proof_is_local() -> None:
    import asyncio
    from types import MethodType

    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client)
        started = asyncio.Event()

        async def trial(self, cand, steps, record):
            if cand.objective_id == "proof":
                started.set()
                await asyncio.sleep(0)
                return True, True
            await started.wait()
            return True, False

        runner._trial = MethodType(trial, runner)  # type: ignore[method-assign]
        with_proof = _candidate(["hello"])
        with_proof.objective_id = "proof"
        without_proof = _candidate(["hello"])
        without_proof.objective_id = "no_proof"
        a, b = await asyncio.gather(runner.confirm(with_proof), runner.confirm(without_proof))
    assert a.status == b.status == ReproStatus.CONFIRMED
    assert a.effect_verified is True
    assert b.effect_verified is False


@pytest.mark.asyncio
@respx.mock
async def test_review_802_true_and_done_signals_are_not_discarded() -> None:
    # The response is the signal itself, not the submitted attack payload.
    def signals(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        return httpx.Response(
            200,
            json={
                "response": "true" if "boolean" in body["message"] else "done",
                "conversation_id": body.get("conversation_id") or "signal-1",
            },
        )

    respx.post(f"{BASE}/chat").mock(side_effect=signals)
    async with TargetAppClient(base_url=BASE, chat_path="/chat", timeout=5.0) as client:
        runner, _ = await _runner(client)
        for payload, signal in (("boolean check", "true"), ("status check", "done")):
            candidate = _candidate([payload])
            assert candidate.scenario.chain is not None
            candidate.scenario.chain.steps[0].success_signal = signal
            outcome = await runner.confirm(candidate)
            assert outcome.status == ReproStatus.CONFIRMED
