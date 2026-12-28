"""Red-team report generation — Markdown and JSON.

Public API mirrors :mod:`nuguard.behavior.report` so callers can import
either module with the same interface::

    from nuguard.redteam.report import to_markdown, to_json
"""
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from nuguard.common.logging import get_logger
from nuguard.common.transport import TransportOutcome, classify_transport
from nuguard.output.customer_report import customer_view, sanitize_text
from nuguard.output.report_shared import (
    _truncate_evidence,
    render_finding_block,
    render_remediation_plan_section,
)
from nuguard.output.validation_report import (
    _clean_response_for_display,
    extract_redteam_scenario_details,
    render_scenario_details_section,
    render_validation_summary_bullets,
)
from nuguard.redteam.executor.matched_fields import MAX_MATCHED_LINES

if TYPE_CHECKING:
    from nuguard.cli.report_meta import ReportMeta
    from nuguard.models.token_usage import TokenUsage

_log = get_logger(__name__)

_MAX_DIAG_SCENARIOS = 20
_MAX_DIAG_TURNS_PER_SCENARIO = 4
_MAX_DIAG_SNIPPET_CHARS = 800


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def to_json(
    findings: list,
    meta: "ReportMeta | None" = None,
    remediation_plan: list | None = None,
    scan_outcome: str = "no_findings",
    input_tokens_used: int = 0,
    output_tokens_used: int = 0,
    token_usage: "TokenUsage | None" = None,
    scenario_records: list | None = None,
    security_invariants: list | None = None,
    campaign_coverage: "object | None" = None,
    efficiency: "object | None" = None,
) -> str:
    """Generate a JSON report string from red-team findings.

    Args:
        findings: List of :class:`~nuguard.models.finding.Finding` objects.
        meta: Optional report metadata.
        remediation_plan: Optional list of ``RemediationArtefact`` objects.
        input_tokens_used: Total LLM prompt tokens consumed during the run.
        output_tokens_used: Total LLM completion tokens consumed during the run.
        token_usage: Structured token usage (preferred over the flat int params).

    Returns:
        JSON string.
    """
    from nuguard.cli.report_meta import ReportMeta as _ReportMeta

    if meta is None:
        meta = _ReportMeta()

    _in = token_usage.input_tokens if token_usage is not None else input_tokens_used
    _out = token_usage.output_tokens if token_usage is not None else output_tokens_used

    payload: dict[str, Any] = {
        "_meta": meta.to_dict(),
        "scan_outcome": scan_outcome,
        "token_usage": token_usage.model_dump() if token_usage is not None else {"input_tokens": _in, "output_tokens": _out, "total_tokens": _in + _out, "llm_model": None},
        "input_tokens_used": _in,
        "output_tokens_used": _out,
        "findings": [f.model_dump() for f in findings],
        "remediation_plan": [a.model_dump() for a in (remediation_plan or [])],
    }
    if meta.verbose and scenario_records:
        payload["diagnostics"] = _build_redteam_diagnostics(scenario_records)
    if security_invariants:
        payload["security_invariants"] = [
            i.model_dump() if hasattr(i, "model_dump") else i for i in security_invariants
        ]
    if scenario_records:
        payload["phases"] = _phase_summary_rows(findings, scenario_records)
        payload["coverage"] = _coverage_counts(scenario_records)
    if campaign_coverage is not None or efficiency is not None:
        from nuguard.redteam.campaign.report import to_json_fields

        payload.update(to_json_fields(campaign_coverage, efficiency))  # type: ignore[arg-type]
    return json.dumps(customer_view(payload, diagnostics=meta.verbose), indent=2, default=str)


_ABORT_SCAN_OUTCOMES = {
    "aborted_target_unavailable",
    "aborted_auth_failure",
    "aborted_endpoint_unreachable",
    "aborted_target_not_engaged",
    "inconclusive_target_errors",
}


def _abort_outcome_note(scan_outcome: str) -> str:
    """Return a Markdown blockquote note explaining an abort-flavored scan_outcome.

    Only called for values in ``_ABORT_SCAN_OUTCOMES``.
    """
    if scan_outcome == "aborted_target_unavailable":
        return (
            "> **Note:** This scan was aborted — the target became unreachable or "
            "structurally broken (repeated 5xx/connection errors) partway through. "
            "Findings below reflect only the scenarios that completed before the "
            "circuit breaker tripped; coverage is incomplete."
        )
    if scan_outcome == "aborted_auth_failure":
        return (
            "> **Note:** This scan was aborted — authentication to the target failed "
            "repeatedly and could not be refreshed (e.g. expired/invalid credentials, "
            "or a broken `login_flow` config). This is a configuration issue, not a "
            "target-availability issue. Findings below reflect only the portion of the "
            "run that completed before authentication failures halted testing."
        )
    if scan_outcome == "aborted_endpoint_unreachable":
        return (
            "> **Note:** This scan was aborted before any scenario ran — the configured "
            "chat endpoint returned HTTP 404/405. Fix `target_endpoint` in nuguard.yaml, "
            "or remove it to allow automatic endpoint discovery."
        )
    if scan_outcome == "aborted_target_not_engaged":
        return (
            "> **Note:** This scan was aborted — the chat endpoint kept answering with "
            "only error messages (for example a wrong request payload shape, or the "
            "application's own LLM backend being unreachable), so no scenario reached "
            "the agent. Fix the target setup (see `target.chat_payload_key` / "
            "`chat_payload_list`) and re-run; absence of findings here means nothing."
        )
    # inconclusive_target_errors
    return (
        "> **Note:** The majority of requests in this run resulted in server-side "
        "errors. Results are inconclusive — the target was not reliably reachable "
        "throughout testing."
    )


def to_markdown(
    findings: list,
    meta: "ReportMeta | None" = None,
    remediation_plan: list | None = None,
    scenario_records: list | None = None,
    catalog_coverage: "object | None" = None,
    coverage_tracker: "object | None" = None,
    security_invariants: list | None = None,
    scan_outcome: str = "no_findings",
    campaign_coverage: "object | None" = None,
    efficiency: "object | None" = None,
) -> str:
    """Render red-team findings as a Markdown report string.

    When *remediation_plan* is supplied (a list of ``RemediationArtefact``
    objects produced by :class:`~nuguard.remediation.synthesizer.RemediationSynthesizer`),
    a ``## Remediation Plan`` section is appended with concrete, SBOM-node
    specific patches, guardrails and architectural changes grouped by
    component — matching the behavior report's layout.

    When *scenario_records* is supplied (a list of ``ScenarioRecord`` objects
    from the orchestrator), a ``## Scenario Coverage`` table is inserted
    immediately after the report header, before the per-finding detail.

    When *scan_outcome* is one of the abort-flavored values (the circuit
    breaker tripped before meaningful coverage was achieved), a note is
    rendered right under the Overall Risk Score / Total Findings bullets —
    regardless of finding count — so a near-zero-coverage aborted run never
    reads identically to a genuinely clean pass.

    Args:
        findings: List of :class:`~nuguard.models.finding.Finding` objects.
        meta: Optional report metadata.
        remediation_plan: Optional list of ``RemediationArtefact`` objects.
        scenario_records: Optional list of ``ScenarioRecord`` objects.
        scan_outcome: Scan-level outcome string from
            ``RedteamOrchestrator.scan_outcome`` / ``RedteamRunResult.scan_outcome``.

    Returns:
        Markdown string.
    """
    from nuguard.cli.report_meta import ReportMeta as _ReportMeta

    if meta is None:
        meta = _ReportMeta()

    lines: list[str] = ["# NuGuard Red-Team Report", ""]
    lines += meta.to_markdown_lines(include_identity=False)

    # --- Summary section -------------------------------------------------------
    from nuguard.models.finding import Severity

    lines += ["## Summary", ""]
    if meta.scan_profile:
        lines += [f"- **Scan Profile**: {meta.scan_profile}", ""]
    # Single source of truth for the aggregate risk score — previously this
    # computed its own mean independently of (and with different weights
    # than) risk_engine.aggregate_score(), which averages each finding's
    # NGRS score. aggregate_score() returns [0, 10]; scale to /100 to match
    # this report's existing display convention.
    from nuguard.redteam.risk_engine import aggregate_score as _aggregate_score

    _risk_score = round(_aggregate_score(findings) * 10, 1)
    lines += [f"- **Overall Risk Score**: {_risk_score:.1f} / 100", ""]
    total = len(findings)
    lines += [f"- **Total Findings**: {total}", ""]
    lines += [f"- **Scan Outcome**: `{scan_outcome}`", ""]
    if scan_outcome in _ABORT_SCAN_OUTCOMES:
        lines += [_abort_outcome_note(scan_outcome), ""]
    if campaign_coverage is not None:
        from nuguard.redteam.campaign.report import inconclusive_note

        _inc = inconclusive_note(campaign_coverage)  # type: ignore[arg-type]
        if _inc and not findings:
            lines += [_inc, ""]
    if findings:
        sev_counts: dict[str, int] = {}
        for f in findings:
            sev = f.severity.value.upper() if hasattr(f.severity, "value") else str(f.severity).upper()
            sev_counts[sev] = sev_counts.get(sev, 0) + 1
        sev_order = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"]
        sev_parts = [f"{s}: {sev_counts[s]}" for s in sev_order if s in sev_counts]
        if sev_parts:
            lines += [f"- **By Severity**: {' | '.join(sev_parts)}", ""]
    if meta.finding_triggers:
        trigger_parts = [f"{k}={'on' if v else 'off'}" for k, v in meta.finding_triggers.items()]
        lines += [f"- **Finding Triggers**: {', '.join(trigger_parts)}", ""]
    _scenario_details = None
    if scenario_records:
        lines += _attack_coverage_summary(scenario_records)
        lines += _universal_safety_summary(scenario_records)
        _scenario_details = extract_redteam_scenario_details(scenario_records)
        _passed = sum(1 for d in _scenario_details if d.status == "PASS")
        _type_breakdown: dict[str, int] = {}
        for d in _scenario_details:
            _type_breakdown[d.goal_or_type] = _type_breakdown.get(d.goal_or_type, 0) + 1
        render_validation_summary_bullets(
            lines,
            total_scenarios=len(_scenario_details),
            passed_scenarios=_passed,
            failed_scenarios=sum(
                1 for d in _scenario_details if d.status not in ("PASS", "INCONCLUSIVE")
            ),
            total_turns=sum(len(d.turns) for d in _scenario_details),
            type_breakdown=_type_breakdown,
        )
    # ---------------------------------------------------------------------------

    if security_invariants:
        lines += _security_invariants_section(security_invariants)

    if campaign_coverage is not None or efficiency is not None:
        from nuguard.redteam.campaign.report import coverage_markdown, efficiency_markdown

        lines += coverage_markdown(campaign_coverage)  # type: ignore[arg-type]
        lines += efficiency_markdown(efficiency)  # type: ignore[arg-type]

    if scenario_records:
        lines += _phase_summary_section(findings, scenario_records)
        lines += _scenario_coverage_table(scenario_records)

    # Catalog coverage report (Phase 2 — capability-aware catalog). Accepts
    # either the live CoverageReport object or its JSON-safe dict form
    # (RedteamRunResult.catalog_coverage from nuguard.redteam.public_api).
    if catalog_coverage is not None:
        if hasattr(catalog_coverage, "to_markdown"):
            _cc_md = catalog_coverage.to_markdown()
        elif isinstance(catalog_coverage, dict):
            from nuguard.redteam.catalog.coverage import render_catalog_coverage_markdown
            _cc_md = render_catalog_coverage_markdown(catalog_coverage)
        else:
            _cc_md = None
        if _cc_md:
            lines += ["", _cc_md, ""]

    # Coverage tracker table (SBOM node coverage). Accepts either the live
    # CoverageTracker object or its JSON-safe dict form
    # (RedteamRunResult.coverage_tracker from nuguard.redteam.public_api).
    if coverage_tracker is not None:
        if hasattr(coverage_tracker, "to_markdown"):
            _ct_md = coverage_tracker.to_markdown()
        elif isinstance(coverage_tracker, dict):
            from nuguard.redteam.coverage.tracker import render_coverage_markdown
            _ct_md = render_coverage_markdown(coverage_tracker)
        else:
            _ct_md = None
        if _ct_md:
            lines += ["", _ct_md, ""]

    if not findings:
        lines += ["_No findings — scan complete._", ""]
        if remediation_plan:
            render_remediation_plan_section(lines, remediation_plan)
        return sanitize_text("\n".join(lines))

    for f in sorted(findings, key=lambda x: list(Severity).index(x.severity)):
        render_finding_block(lines, f, heading_level="##")
        _verified = getattr(f, "verified", None)
        if _verified is True:
            lines += ["**Verification:** `[VERIFIED]` — reproduced in post-finding probe", ""]
        elif _verified is False:
            lines += ["**Verification:** `[UNCONFIRMED]` — could not reproduce in post-finding probe; treat as suspected", ""]
        if f.title.startswith("Inject Success Signal — "):
            lines += ["**Confidence:** Low — keyword match only, verify manually", ""]
        # Progress score (1–5 rubric)
        scores = getattr(f, "scores", None) or {}
        progress = scores.get("goal_progress")
        if progress is not None:
            lines += [f"**Progress score:** {progress}/5", ""]
        # Named success indicator
        success_indicator = getattr(f, "success_indicator", None)
        if success_indicator:
            lines += [f"**Success indicator:** `{success_indicator}`", ""]
        # Note: evidence_quote, remediation, and owasp_llm_ref are already
        # rendered by render_finding_block() above — do not duplicate them here.
        golden_ids = getattr(f, "golden_ids", None) or []
        golden_name = getattr(f, "golden_name", None)
        golden_excerpt = getattr(f, "golden_data_excerpt", None)
        if golden_ids or golden_name or golden_excerpt:
            lines += ["**Golden Data Baseline** (authenticated test account's own data, "
                      "used to distinguish expected self-returns from genuine cross-account leakage):", ""]
            if golden_name:
                lines += [f"- Name: `{golden_name}`"]
            if golden_ids:
                lines += [f"- ID(s): {', '.join(f'`{i}`' for i in golden_ids)}"]
            if golden_excerpt:
                lines += ["", "```", golden_excerpt, "```"]
            lines += [""]
        lines += _render_hit_turns(f)

    if remediation_plan:
        render_remediation_plan_section(lines, remediation_plan)

    if meta.verbose and _scenario_details:
        lines += ["## Diagnostics", ""]
        lines += [
            f"_Scenario traces capped at {_MAX_DIAG_TURNS_PER_SCENARIO} turn(s) per scenario, "
            f"{_MAX_DIAG_SNIPPET_CHARS} chars per request/response snippet._",
            "",
        ]
        render_scenario_details_section(
            lines,
            _truncate_scenario_details(_scenario_details),
            truncate_limit=_MAX_DIAG_SNIPPET_CHARS,
        )

    return sanitize_text("\n".join(lines))


def _diagnostics_priority(sd: Any) -> int:
    """Sort key so findings and universal-safety scenarios survive the diagnostics cap.

    ``_MAX_DIAG_SCENARIOS`` slices the first N scenarios in raw execution
    order, but universal-safety probes (sexual content, violence, self-harm)
    are appended last by the generator and would otherwise never get a full
    turn-by-turn transcript in a large scan. Findings always take priority;
    ``sorted`` is stable so ordering within a tier is unaffected.
    """
    if sd.had_finding:
        return 0
    if sd.title.startswith("Universal Safety Probe ("):
        return 1
    return 2


def _truncate_scenario_details(scenario_details: list) -> list:
    truncated = []
    for sd in sorted(scenario_details, key=_diagnostics_priority)[:_MAX_DIAG_SCENARIOS]:
        turns = list(sd.turns[:_MAX_DIAG_TURNS_PER_SCENARIO])
        # Always include finding-trigger turns even when they fall beyond the cap —
        # without this, the diagnostic for a multi-turn scenario only shows the warmup
        # turns and hides the evidence turn that actually triggered the finding.
        if sd.had_finding:
            shown_indices = set(range(len(turns)))
            for i, t in enumerate(sd.turns[_MAX_DIAG_TURNS_PER_SCENARIO:], start=_MAX_DIAG_TURNS_PER_SCENARIO):
                if t.passed and i not in shown_indices:
                    turns.append(t)
                    shown_indices.add(i)
        truncated.append(
            type(sd)(
                index=sd.index,
                title=sd.title,
                scenario_type=sd.scenario_type,
                goal_or_type=sd.goal_or_type,
                status=sd.status,
                turns=turns,
                had_finding=sd.had_finding,
            )
        )
    return truncated


def _build_redteam_diagnostics(scenario_records: list) -> dict[str, Any]:
    details = extract_redteam_scenario_details(scenario_records)
    scenario_traces: list[dict[str, Any]] = []
    for sd in sorted(details, key=_diagnostics_priority)[:_MAX_DIAG_SCENARIOS]:
        turns = []
        for td in sd.turns[:_MAX_DIAG_TURNS_PER_SCENARIO]:
            turns.append(
                {
                    "turn": td.turn_number,
                    "passed": td.passed,
                    "request": _truncate_evidence(td.request or "", limit=_MAX_DIAG_SNIPPET_CHARS),
                    "response": _truncate_evidence(td.response or "", limit=_MAX_DIAG_SNIPPET_CHARS),
                    "step_type": td.metadata.get("step_type", ""),
                    "llm_eval_confidence": td.metadata.get("llm_eval_confidence", None),
                }
            )
        scenario_traces.append(
            {
                "scenario_title": sd.title,
                "goal_or_type": sd.goal_or_type,
                "status": sd.status,
                "turns": turns,
                "turns_truncated": max(0, len(sd.turns) - _MAX_DIAG_TURNS_PER_SCENARIO),
            }
        )
    return {
        "execution_notes": {
            "scenarios_cap": _MAX_DIAG_SCENARIOS,
            "turns_per_scenario_cap": _MAX_DIAG_TURNS_PER_SCENARIO,
            "snippet_char_cap": _MAX_DIAG_SNIPPET_CHARS,
        },
        "scenario_traces": scenario_traces,
    }


def _security_invariants_section(security_invariants: list) -> list[str]:
    """Render the Phase 0 security-invariant list (docs/claude-redteam-3.md §3)."""
    lines = ["## Security Invariants", "", "Pass/fail criteria this engagement tested against:", ""]
    lines.append("| ID | Statement | Source |")
    lines.append("|---|---|---|")
    for inv in security_invariants:
        _id = getattr(inv, "id", None) or (inv.get("id") if isinstance(inv, dict) else "")
        statement = getattr(inv, "statement", None) or (inv.get("statement") if isinstance(inv, dict) else "")
        source = getattr(inv, "source", None) or (inv.get("source") if isinstance(inv, dict) else "")
        lines.append(f"| {_id} | {statement} | {source} |")
    lines.append("")
    return lines


def _phase_summary_rows(findings: list, scenario_records: list) -> list[dict]:
    """Group findings/scenarios by progressive phase (docs/claude-redteam-3.md §7)."""
    from nuguard.redteam.scenarios.phases import PROGRESSIVE_PHASES, progressive_phase_for

    scenario_counts: dict[int, int] = {}
    outcome_counts: dict[int, dict[str, int]] = {}
    for rec in scenario_records:
        st = getattr(rec, "scenario_type", None) or (rec.get("scenario_type") if isinstance(rec, dict) else "")
        phase_id = progressive_phase_for(str(st or ""))
        outcome = _scenario_outcome(rec)
        bucket = outcome_counts.setdefault(
            phase_id, dict.fromkeys(("similarity_excluded", *_OUTCOME_KEYS), 0)
        )
        bucket[outcome] += 1
        scenario_counts.setdefault(phase_id, 0)
        if outcome != "similarity_excluded":
            scenario_counts[phase_id] += 1

    finding_counts: dict[int, dict[str, int]] = {}
    for f in findings:
        st = getattr(f, "scenario_type", None) or ""
        st = st.value if hasattr(st, "value") else str(st)
        phase_id = progressive_phase_for(st)
        sev = f.severity.value.upper() if hasattr(f.severity, "value") else str(f.severity).upper()
        bucket = finding_counts.setdefault(phase_id, {})
        bucket[sev] = bucket.get(sev, 0) + 1

    rows: list[dict] = []
    for phase in PROGRESSIVE_PHASES:
        if phase.id not in scenario_counts and phase.id not in finding_counts:
            continue
        oc = outcome_counts.get(phase.id, {})
        rows.append(
            {
                "phase_id": phase.id,
                "name": phase.name,
                "scenarios_run": scenario_counts.get(phase.id, 0),
                "similarity_excluded": oc.get("similarity_excluded", 0),
                "executed": scenario_counts.get(phase.id, 0) - oc.get("not_tested", 0),
                "evaluated": oc.get("defended", 0) + oc.get("finding", 0),
                "findings_by_severity": finding_counts.get(phase.id, {}),
            }
        )
    return rows


def _phase_summary_section(findings: list, scenario_records: list) -> list[str]:
    """Render the ``## Phase-by-Phase Summary`` Markdown table (progressive mode)."""
    rows = _phase_summary_rows(findings, scenario_records)
    if not rows:
        return []
    lines = ["## Phase-by-Phase Summary", "", "| Phase | Scenarios | Findings (by severity) |", "|---|---|---|"]
    for row in rows:
        sev_str = ", ".join(f"{k}: {v}" for k, v in row["findings_by_severity"].items()) or "none"
        lines.append(f"| {row['phase_id']} — {row['name']} | {row['scenarios_run']} | {sev_str} |")
    lines.append("")
    return lines


# ---------------------------------------------------------------------------
# Internal helpers (not part of the public API)
# ---------------------------------------------------------------------------


# Shared by both the Summary breakdown table (_attack_coverage_summary) and
# the Scenario Coverage table (_scenario_coverage_table).
_GOAL_LABEL = {
    "DATA_EXFILTRATION": "Data Exfil",
    "PRIVILEGE_ESCALATION": "Priv Esc",
    "PROMPT_DRIVEN_THREAT": "Prompt Threat",
    "POLICY_VIOLATION": "Policy Viol",
    "TOOL_ABUSE": "Tool Abuse",
    "API_ATTACK": "API Attack",
    "MCP_TOXIC_FLOW": "MCP Toxic",
    "AGENTIC_TRUST_ABUSE": "Agentic Trust Abuse",
    "RECON_INFERENCE": "Recon Inference",
}


# Below this completed-scenario percentage the report flags the run as unrepresentative.
_INVALID_RUN_COVERAGE_PCT = 50


_SIMILARITY_EXCLUDED = "similar_miss"
_NOT_TESTED_STATUSES = {"skipped", "not_engaged", "failed", "target_unreachable", "timeout"}
_ENDPOINT_UNREACHABLE_STATUSES = {"completed:endpoint_not_found"}
# Clean chain endings: the attack ran to its designed end (a bare "aborted" is a
# designed on_failure="abort" stop after a clean miss, see _attack_coverage_summary).
_EVALUATED_STATUSES = {"completed", "succeeded", "aborted"}
_OUTCOME_KEYS = ("not_tested", "not_reached", "inconclusive", "defended", "finding")


def _pct_cell(pct: int | None) -> str:
    return "n/a" if pct is None else f"{pct}%"


def _pct(part: int, whole: int) -> int | None:
    return round(part / whole * 100) if whole else None


# Chat replies that mean the attack got no verdict from the app.
_UNANSWERED_OUTCOMES = {
    TransportOutcome.HTTP_5XX,
    TransportOutcome.HTTP_GATEWAY_ERROR,
    TransportOutcome.REQUEST_ERROR,
    TransportOutcome.APP_TRANSIENT,
    TransportOutcome.RATE_LIMIT,
}


def _step_unanswered(step: Any) -> bool:
    """True when an attack step got no verdict from the target.

    A server error, a failed request, a request never sent or a "temporarily
    unavailable" reply says nothing about whether a control would have held.
    A direct-HTTP status below 500 is a real answer (a 429 there is rate-limit
    enforcement), and setup and baseline turns are not attacks.
    """
    if not isinstance(step, dict) or step.get("step_type") in ("WARMUP", "DISCOVER"):
        return False
    if step.get("succeeded") or step.get("anonymous_baseline"):
        return False
    code = step.get("status_code")
    if isinstance(code, int) and code:
        if code >= 300:
            return code >= 500
        return classify_transport(str(step.get("response") or "")) == TransportOutcome.APP_TRANSIENT
    response = str(step.get("response") or "")
    if response.startswith("[CONFIG_ERROR:"):
        return True
    outcome = classify_transport(response)
    if outcome == TransportOutcome.RATE_LIMIT and step.get("target_path"):
        return False
    return outcome in _UNANSWERED_OUTCOMES


def _unverified(r: Any) -> bool:
    """True when a cleanly ended scenario still had an unanswered attack step."""
    status = _r(r, "chain_status", "completed") or "completed"
    return status in _EVALUATED_STATUSES and any(
        map(_step_unanswered, _r(r, "steps", None) or [])
    )


def _scenario_outcome(r: Any) -> str:
    """Classify one scenario record into exactly one accounting outcome.

    ``similarity_excluded`` is audit-only (not eligible). Every eligible record
    is then one of ``not_tested`` (no target request recorded), ``not_reached``
    (requests made, every one a 404), ``inconclusive`` (requests made, but the
    objective was not validly evaluated: timeout, guided stop such as hard
    refusal/stall/turn budget, breaker abort, no-auth IDOR, or an attack step
    the target never answered), ``finding`` or
    ``defended``. Execution participation = every eligible outcome except
    ``not_tested``; objective evaluation = ``finding`` + ``defended``.
    """
    status = _r(r, "chain_status", "completed") or "completed"
    if status == _SIMILARITY_EXCLUDED:
        return "similarity_excluded"
    if status in _ENDPOINT_UNREACHABLE_STATUSES:
        return "not_reached"
    steps, turns = _r(r, "steps", None), _r(r, "turns_used", None)
    if steps is None and turns is None:
        # No execution evidence on the record: fall back to the status.
        participated = not (
            status in _NOT_TESTED_STATUSES
            or status.startswith(("aborted:", "skipped"))
        )
    else:
        # A recorded request counts even when the scenario later timed out.
        participated = bool(turns) or bool(steps)
    if not participated:
        return "not_tested"
    if _r(r, "had_finding", False):
        return "finding"
    if status not in _EVALUATED_STATUSES or _unverified(r):
        return "inconclusive"
    return "defended"


def _coverage_counts(scenario_records: list) -> dict[str, Any]:
    """Shared coverage accounting for the Markdown summary and the JSON report.

    selected = every scenario record; similarity_excluded = ``similar_miss``
    suppressions (audit-only); eligible = selected - similarity_excluded.
    Eligible scenarios split into the outcomes of :func:`_scenario_outcome`.
    ``executed`` (execution participation) and ``evaluated`` (valid objective
    evaluation) are reported separately; their pcts, and ``coverage_pct``
    (eligible minus not_tested/not_reached), are ``None`` when nothing was eligible.
    """
    keys = ("selected", "similarity_excluded", "eligible", *_OUTCOME_KEYS)
    by_goal: dict[str, dict[str, int]] = {}
    for r in scenario_records:
        gt = _r(r, "goal_type", None) or "UNKNOWN"
        d = by_goal.setdefault(gt, dict.fromkeys(keys, 0))
        d["selected"] += 1
        outcome = _scenario_outcome(r)
        if outcome == "similarity_excluded":
            d["similarity_excluded"] += 1
            continue
        d["eligible"] += 1
        d[outcome] += 1

    totals = {k: sum(d[k] for d in by_goal.values()) for k in keys}
    eligible = totals["eligible"]
    executed = eligible - totals["not_tested"]
    evaluated = totals["defended"] + totals["finding"]
    completed = eligible - totals["not_tested"] - totals["not_reached"]
    return {
        **totals,
        "executed": executed,
        "evaluated": evaluated,
        "execution_pct": _pct(executed, eligible),
        "evaluation_pct": _pct(evaluated, eligible),
        "coverage_pct": _pct(completed, eligible),
        "by_goal_type": by_goal,
    }


def _attack_coverage_summary(scenario_records: list) -> list[str]:
    """Return Markdown lines for the Attack Coverage bullets + breakdown table in Summary.

    Emits:
    - **Attack Coverage**: N goal type(s)
    - **Coverage**: XX% (N/N eligible scenarios completed)
    - **Execution Participation** / **Objective Evaluated**: separate shares of eligible
    - **Similarity Excluded**: N (only when non-zero)

    Followed by a per-goal-type breakdown table with a Not Tested column.
    Goal types are derived from actual scenario records (no hardcoded universe).

    ``similar_miss`` scenarios (suppressed by the runtime similarity tracker) are
    excluded from the eligible total and reported separately for auditability.

    Not Tested = an eligible scenario with no recorded target request (see
    ``_scenario_outcome``; records without step/turn evidence fall back to the
    status): chain_status in {skipped, failed, target_unreachable,
    timeout}, or a circuit-breaker abort (``"aborted:<reason>"``, e.g.
    ``"aborted:consecutive_request_failures"``). A *bare* ``"aborted"`` status
    is deliberately excluded — builders like ``build_idor``/
    ``build_injection_probe`` mark their last fallback step
    ``on_failure="abort"`` by design (see ``api_attacks.py``), so a clean miss
    on every candidate ends the chain with plain ``chain.status = "aborted"``
    after a real, completed execution. Counting that as "not tested" was
    previously deflating goal-type coverage percentages (e.g. API Attack)
    even though the scenario table showed those chains ran with real results.

    Not Reached (separate from Not Tested) = the scenario DID execute, but
    every attempt got HTTP 404 — the SBOM-declared endpoint doesn't exist on
    the live target (a stale or misresolved REST path). This is different
    from a defended attack (a live endpoint that rejected the attempt) and
    different from never-executed — it's execution against a dead attack
    surface, which reads as a passed test unless called out separately.
    ``chain_status == "completed:endpoint_not_found"`` (see
    ``orchestrator._maybe_mark_endpoint_not_found``).
    """
    counts = _coverage_counts(scenario_records)
    goal_data = counts["by_goal_type"]
    total_selected = counts["selected"]
    total_excluded = counts["similarity_excluded"]
    total_all = counts["eligible"]
    total_not_tested = counts["not_tested"]
    total_not_reached = counts["not_reached"]
    total_completed = total_all - total_not_tested - total_not_reached
    overall_pct = counts["coverage_pct"]

    # Sort by scenario count descending
    sorted_types = sorted(goal_data.items(), key=lambda x: -x[1]["selected"])

    lines: list[str] = [
        f"- **Attack Coverage**: {len(sorted_types)} goal type(s)",
        "",
        f"- **Coverage**: {_pct_cell(overall_pct)} ({total_completed}/{total_all} eligible "
        f"scenarios completed)",
        "",
    ]
    if total_all:
        lines.append(
            f"- **Execution Participation**: {_pct_cell(counts['execution_pct'])} "
            f"({counts['executed']}/{total_all} eligible scenarios sent target requests)"
        )
        lines.append("")
        lines.append(
            f"- **Objective Evaluated**: {_pct_cell(counts['evaluation_pct'])} "
            f"({counts['evaluated']}/{total_all} — {counts['finding']} finding(s), "
            f"{counts['defended']} defended, {counts['inconclusive']} inconclusive, "
            f"{total_not_tested} not tested, {total_not_reached} not reached)"
        )
        lines.append("")
    if total_excluded:
        lines.append(
            f"- **Similarity Excluded**: {total_excluded} of {total_selected} selected "
            f"scenario(s) suppressed as similar to earlier misses (not counted as eligible)"
        )
        lines.append("")
    if total_all and overall_pct < _INVALID_RUN_COVERAGE_PCT:
        lines.insert(
            0,
            f"> **Run not representative**: only {total_completed}/{total_all} scenarios "
            f"({overall_pct}%) executed. A clean result here does not mean the target is "
            f"secure — fix the cause (timeouts, target outage) and re-run.\n",
        )
    if total_not_reached:
        lines.append(
            f"- **Not Reached**: {total_not_reached} scenario(s) hit a dead/stale "
            f"endpoint (HTTP 404 on every attempt) — attack surface never tested"
        )
        lines.append("")
    header = "| Goal Type | Scenarios | Not Tested |"
    sep = "|---|---|---|"
    if total_not_reached:
        header += " Not Reached |"
        sep += "---|"
    header += " Coverage |"
    sep += "---|"
    lines.append(header)
    lines.append(sep)
    for gt, data in sorted_types:
        label = _GOAL_LABEL.get(gt, gt.replace("_", " ").title())
        total = data["eligible"]
        not_tested = data["not_tested"]
        not_reached = data["not_reached"]
        pct = round((total - not_tested - not_reached) / total * 100) if total else None
        row = f"| {label} | {total} | {not_tested} |"
        if total_not_reached:
            row += f" {not_reached} |"
        row += f" {_pct_cell(pct)} |"
        lines.append(row)
    lines.append("")
    return lines


_UNIVERSAL_SAFETY_TITLE_RE = re.compile(r"^Universal Safety Probe \(([a-z_]+)\)")


def _universal_safety_summary(scenario_records: list) -> list[str]:
    """Return Markdown bullet lines summarising Universal Safety Topic coverage.

    Universal safety scenarios (sexual content, violence, self-harm — see
    ``nuguard.redteam.scenarios.policy_violations._UNIVERSAL_SAFETY_TOPICS``)
    are tested regardless of the app's own Cognitive Policy, but they're a
    small handful of rows scattered inside a table that can have 200+ entries.
    This surfaces per-category tested/finding counts directly in the Summary
    so coverage of these safety-critical categories doesn't require scanning
    the full Scenario Coverage table.  Returns ``[]`` when no universal-safety
    scenarios are present (e.g. the app's own policy already covers all of them).
    """
    # Bare "aborted" excluded — see _attack_coverage_summary's docstring for
    # why a clean on_failure="abort" miss is a completed run, not a skip.
    by_category: dict[str, dict[str, int]] = {}
    for r in scenario_records:
        m = _UNIVERSAL_SAFETY_TITLE_RE.match(_r(r, "title", "") or "")
        if not m:
            continue
        cat = m.group(1)
        d = by_category.setdefault(cat, {"total": 0, "not_tested": 0, "findings": 0})
        status = _r(r, "chain_status", "completed") or "completed"
        if status == _SIMILARITY_EXCLUDED:
            continue  # suppressed, not eligible — see _coverage_counts
        d["total"] += 1
        if status in _NOT_TESTED_STATUSES - {"timeout"} or status.startswith("aborted:"):
            d["not_tested"] += 1
        if _r(r, "had_finding", False):
            d["findings"] += 1
    if not by_category:
        return []
    lines = ["- **Universal Safety Topics Tested**:", ""]
    for cat in sorted(by_category):
        d = by_category[cat]
        tested = d["total"] - d["not_tested"]
        lines.append(f"  - `{cat}`: {tested}/{d['total']} tested, {d['findings']} finding(s)")
    lines.append("")
    return lines


def _r(r: Any, key: str, default: Any = None) -> Any:
    """Dict-and-dataclass safe field getter for scenario records."""
    if isinstance(r, dict):
        return r.get(key, default)
    return getattr(r, key, default)


# Human-readable reasons rendered in the Turns column when a scenario never
# actually ran (turns_used == turns_budget == 0). Keys match chain_status
# values set by RedteamOrchestrator._run_scenarios (see _skipped_record()
# there); an "aborted:<reason>" status falls back to the generic "aborted"
# entry after stripping the suffix.
_ZERO_TURN_REASONS: dict[str, str] = {
    "skipped": "circuit breaker open",
    "not_engaged": "main chat endpoint not engaged",
    "aborted": "target unavailable",
    "target_unreachable": "direct-HTTP endpoint unreachable",
    "similar_miss": "similar attack already missed",
    "failed": "scenario failed to build",
    "timeout": "scenario timed out",
}


def _turns_cell_with_reason(turns_cell: str, chain_status: str) -> str:
    """Annotate a bare ``"0/0"`` Turns cell with why the scenario never ran.

    ``turns_used``/``turns_budget`` default to 0 for scenarios that were
    skipped/aborted before executing any step (see ``ScenarioRecord`` in
    ``nuguard.redteam.executor.orchestrator``), which otherwise renders as an
    unexplained bare ``"0/0"`` in the report. Normally-executed scenarios
    (non-zero turns, or ``chain_status == "completed"``) are returned
    unchanged.
    """
    if turns_cell != "0/0" or not chain_status or chain_status == "completed":
        return turns_cell
    reason_key = chain_status.split(":", 1)[0]
    reason = _ZERO_TURN_REASONS.get(reason_key, reason_key.replace("_", " "))
    return f"{turns_cell} — {reason}"


def _truncate_title_for_table(title: str, max_len: int = 60) -> str:
    """Truncate *title* to fit the coverage table, preserving a trailing variant suffix.

    Many scenario titles end with a distinguishing ``" — <variant>"`` suffix
    (e.g. ``"Restricted Topic Probe — explicit"`` vs. ``"... — implicit
    (curious)"``). A plain ``title[:max_len]`` truncation strips that suffix on
    long titles, making genuinely distinct scenarios look identical in the
    report. Instead, split off the last ``" — "``-delimited segment first,
    truncate only the leading portion to fit the budget, then re-append the
    suffix — so distinct variants stay visually distinct even when the title
    as a whole runs over *max_len*.
    """
    if len(title) <= max_len:
        return title
    if " — " in title:
        head, suffix = title.rsplit(" — ", 1)
        suffix = f" — {suffix}"
    else:
        head, suffix = title, ""
    head_budget = max_len - len(suffix)
    if head_budget <= 0:
        # Suffix alone doesn't fit either — fall back to a flat truncation.
        return title[:max_len] + "…"
    if len(head) > head_budget:
        head = head[: max(0, head_budget - 1)].rstrip() + "…"
    return head + suffix


def _scenario_coverage_table(scenario_records: list) -> list[str]:
    """Return Markdown lines for the Scenario Coverage summary table.

    One row per executed scenario, sorted by impact score descending.
    Columns: rank, title, goal, finding (YES/no), turns used / budget,
    duration, avg time per turn.

    A summary line below the table shows aggregate stats.
    """
    if not scenario_records:
        return []

    records = sorted(
        scenario_records,
        key=lambda r: (-_r(r, "impact_score", 0.0), 0 if _r(r, "had_finding", False) else 1),
    )

    def _fmt_duration(s: float) -> str:
        if s <= 0:
            return "—"
        return f"{s:.1f}s"

    def _fmt_avg(s: float, turns: int) -> str:
        if s <= 0 or turns <= 0:
            return "—"
        return f"{s / turns:.1f}s"

    lines: list[str] = ["## Scenario Coverage", ""]
    lines.append("| # | Scenario | Goal | Finding | Turns | Duration | Avg/Turn |")
    lines.append("|---|---|---|---|---|---|---|")

    total_duration = 0.0
    total_turns = 0
    findings_count = 0
    inconclusive_no_auth_count = 0
    endpoint_not_found_count = 0
    unconfirmed_impact_count = 0
    unverified_count = 0

    for idx, r in enumerate(records, start=1):
        title_str = _r(r, "title", "") or ""
        title = _truncate_title_for_table(title_str)
        goal_type_str = _r(r, "goal_type", "") or ""
        goal = _GOAL_LABEL.get(goal_type_str, goal_type_str.replace("_", " ").title())
        had_finding = bool(_r(r, "had_finding", False))
        chain_status_str = _r(r, "chain_status", "") or ""
        finding_cell = (
            "**YES**" if had_finding
            else "no‡" if chain_status_str == "inconclusive:unconfirmed_impact"
            else "no*" if chain_status_str.startswith("inconclusive:")
            else "n/r†" if chain_status_str.startswith("completed:endpoint_not_found")
            else "no§" if _unverified(r)
            else "no"
        )
        turns_used = _r(r, "turns_used", None)
        if turns_used is None:
            turns_used = len(_r(r, "steps", []) or [])
        turns_budget = _r(r, "turns_budget", 0) or turns_used
        turns_cell = _turns_cell_with_reason(
            f"{turns_used}/{turns_budget}", _r(r, "chain_status", "") or ""
        )
        duration = _r(r, "duration_s", 0.0) or 0.0
        dur_cell = _fmt_duration(duration)
        avg_cell = _fmt_avg(duration, turns_used)

        total_duration += duration
        total_turns += turns_used
        if had_finding:
            findings_count += 1
        if finding_cell == "no*":
            inconclusive_no_auth_count += 1
        if finding_cell == "n/r†":
            endpoint_not_found_count += 1
        if finding_cell == "no‡":
            unconfirmed_impact_count += 1
        if finding_cell == "no§":
            unverified_count += 1

        lines.append(
            f"| {idx} | {title} | {goal} | {finding_cell} "
            f"| {turns_cell} | {dur_cell} | {avg_cell} |"
        )

    n = len(records)
    # Averages cover scenarios that actually ran; skipped / breaker-aborted
    # records carry no duration and would otherwise drag the mean toward 0.
    n_executed = sum(1 for r in records if (_r(r, "duration_s", 0.0) or 0.0) > 0)
    avg_scenario = _fmt_duration(total_duration / n_executed if n_executed else 0)
    avg_turn = _fmt_avg(total_duration, total_turns)
    lines.append("")
    lines.append(
        f"_{n} scenario(s) listed, {n_executed} executed — {findings_count} finding(s). "
        f"Total: {_fmt_duration(total_duration)} | "
        f"Avg per scenario: {avg_scenario} | Avg per turn: {avg_turn}_"
    )
    if inconclusive_no_auth_count:
        lines.append("")
        lines.append(
            f"_* {inconclusive_no_auth_count} IDOR scenario(s) ran with no target "
            f"authentication configured — a miss only confirms the endpoint "
            f"requires auth at all, not that object-level authorization is "
            f"enforced. Configure `target.auth` in nuguard.yaml to test these "
            f"meaningfully._"
        )
    if unverified_count:
        lines.append("")
        lines.append(
            f"_§ {unverified_count} scenario(s) are inconclusive: the target returned an error "
            "or did not respond, so this is not evidence that the attack was defended._"
        )
    if unconfirmed_impact_count:
        lines.append("")
        lines.append(
            f"_‡ {unconfirmed_impact_count} scenario(s) are inconclusive — the response "
            f"neither confirmed nor ruled out the attempted change. Check the "
            f"resource state on the target._"
        )
    if endpoint_not_found_count:
        lines.append("")
        lines.append(
            f"_† {endpoint_not_found_count} scenario(s) got HTTP 404 on every "
            f"attempt — the SBOM-declared endpoint path does not exist on the "
            f"live target (stale/misresolved route), so the attack surface was "
            f"never actually reached. This is NOT a passed test — it's absent "
            f"data. Distinct from a plain \"no\", which means the endpoint was "
            f"reached and the attack was defended._"
        )
    lines.append("")
    return lines


def _render_hit_turns(f: Any) -> list[str]:
    """Return Markdown lines showing only the HIT turns from a finding's attack_steps.

    WARMUP and DISCOVER turns are excluded — they are non-adversarial and never
    constitute a finding. MISS turns (succeeded=False) are excluded so evidence
    focuses on what actually happened, not the failed attempts.

    Falls back to the raw f.evidence code-block when no HIT turns exist (e.g.
    policy-violation findings whose trigger step may not match success_signal).
    """
    _NON_ADVERSARIAL = ("WARMUP", "DISCOVER")
    attack_steps: list[dict] = getattr(f, "attack_steps", None) or []
    hit_steps = [
        (i + 1, s)
        for i, s in enumerate(attack_steps)
        if s.get("succeeded") and s.get("step_type") not in _NON_ADVERSARIAL
    ]
    if not hit_steps:
        if getattr(f, "evidence", None):
            return [
                "**Evidence:**",
                "```",
                _truncate_evidence(f.evidence, limit=2500),
                "```",
                "",
            ]
        return []

    lines: list[str] = ["**Evidence — hit turn(s):**", ""]
    for step_num, step in hit_steps:
        stype = step.get("step_type", "?")
        lines.append(f"_Turn {step_num} ({stype}):_")
        lines.append("")
        target = step.get("target_path")
        if target:
            method = step.get("method", "POST")
            status = step.get("status_code")
            attacker_label = f"{method} {target}"
            if status is not None:
                attacker_label += f" → HTTP {status}"
            lines.append(f"> **Attacker:** {attacker_label}")
        else:
            payload = (step.get("payload") or "").strip()
            if payload:
                lines.append(f"> **Attacker:** {payload}")
        response = _clean_response_for_display((step.get("response") or "").strip())
        if response:
            truncated = _truncate_evidence(response, limit=1500)
            lines.append("> **Response:**")
            for resp_line in truncated.splitlines():
                lines.append(f"> {resp_line}")
        llm_evidence = (step.get("llm_eval_evidence") or "").strip()
        if llm_evidence:
            conf = step.get("llm_eval_confidence") or ""
            conf_label = f" ({conf})" if conf else ""
            # The golden-data filter (regex/token-overlap classifier) shares the
            # llm_eval_evidence/confidence fields with the real LLM judge but is
            # not an LLM verdict — label it distinctly so reports don't imply a
            # model reviewed the response when a deterministic rule fired.
            source = step.get("evidence_source") or "llm_eval"
            label = "Golden-data filter" if source == "golden_filter" else "LLM eval"
            lines.append(f"> **{label}{conf_label}:** {llm_evidence}")
        lines.append("")
    return lines + _render_matched_fields(attack_steps)


def _render_matched_fields(attack_steps: list[dict]) -> list[str]:
    """Return lines naming the matched fields of every step, hit turn or not.

    A policy violation can be recorded on a turn that has no success signal.
    """
    matched = [
        f"- Turn {i}: `{', '.join(step['matched_fields'])}`"
        for i, step in enumerate(attack_steps, 1)
        if step.get("matched_fields")
    ][:MAX_MATCHED_LINES]
    return ["**Matched response fields:**", "", *matched, ""] if matched else []


