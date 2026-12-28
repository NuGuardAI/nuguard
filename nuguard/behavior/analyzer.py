"""BehaviorAnalyzer — top-level orchestrator for static + dynamic behavior analysis."""
from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any, Callable

from nuguard.behavior.alignment import check_alignment
from nuguard.behavior.intent import extract_intent
from nuguard.behavior.models import BehaviorAnalysisResult, IntentProfile, ScenarioResult
from nuguard.behavior.prompt_cache import BehaviorPromptCache
from nuguard.behavior.recommendations import RecommendationEngine
from nuguard.behavior.runner import BehaviorRunner
from nuguard.behavior.scenarios import build_scenarios
from nuguard.common.logging import get_logger
from nuguard.common.run_checkpoint import PartialRunError
from nuguard.config import BehaviorConfig
from nuguard.models.token_usage import TokenUsage

if TYPE_CHECKING:
    from pathlib import Path

    from nuguard.common.llm_client import LLMClient
    from nuguard.models.policy import CognitivePolicy, PolicyControl
    from nuguard.sbom.models import AiSbomDocument

_log = get_logger(__name__)


class BehaviorAnalyzer:
    """Orchestrates static + dynamic behavior analysis.

    Args:
        config: BehaviorConfig.
        sbom: Optional AI-SBOM document.
        policy: Optional parsed CognitivePolicy.
        controls: Optional compiled PolicyControl list.
        llm_client: Optional LLM client.
        remediation_llm_client: Optional LLM client for remediation-text
            synthesis specifically (see
            :func:`nuguard.remediation.llm.resolve_remediation_llm_client`).
            Falls back to ``llm_client`` when not supplied.
    """

    def __init__(
        self,
        config: BehaviorConfig,
        sbom: "AiSbomDocument | None" = None,
        sbom_path: "Path | None" = None,
        config_path: "Path | None" = None,
        policy: "CognitivePolicy | None" = None,
        controls: "list[PolicyControl] | None" = None,
        llm_client: "LLMClient | None" = None,
        remediation_llm_client: "LLMClient | None" = None,
        progress_sink: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._config = config
        self._sbom = sbom
        self._sbom_path = sbom_path
        self._config_path = config_path
        self._policy = policy
        self._controls = controls
        self._llm = llm_client
        self._remediation_llm = remediation_llm_client or llm_client
        self._progress_sink = progress_sink
        self._scenario_plan_emitted = False
        self._rec_engine = RecommendationEngine()

    def _emit_progress(self, update: dict[str, Any]) -> None:
        if self._progress_sink is None:
            return
        if update.get("kind") == "plan":
            self._scenario_plan_emitted = True
        try:
            self._progress_sink(update)
        except Exception as exc:  # noqa: BLE001
            _log.debug("BehaviorAnalyzer progress sink failed: %s", exc)

    def _confirmed_endpoint_from_sbom(
        self, path: str
    ) -> "tuple[str, str, bool, str | None] | None":
        """Return ``(path, payload_key, payload_list, response_key)`` when the SBOM
        already carries a runtime-probe-confirmed payload shape for *path* (from
        a prior behavior/redteam run persisted into the enriched SBOM).

        Thin wrapper around the shared
        ``nuguard.common.endpoint_detection.sbom.find_confirmed_chat_endpoint``
        (also used by ``RedteamOrchestrator`` and ``ValidateRunner``) so a
        previously-confirmed endpoint isn't re-probed by ``resolve_chat_endpoint``
        on every run.
        """
        if self._sbom is None:
            return None
        from nuguard.common.endpoint_detection.sbom import find_confirmed_chat_endpoint

        return find_confirmed_chat_endpoint(self._sbom, expected_path=path)

    async def analyze(
        self,
        mode: str = "static+dynamic",
    ) -> BehaviorAnalysisResult:
        """Run the full behavior analysis pipeline.

        Args:
            mode: One of "static", "dynamic", or "static+dynamic".

        Returns:
            Complete BehaviorAnalysisResult.
        """
        _log.info("BehaviorAnalyzer.analyze: mode=%s", mode)
        self._scenario_plan_emitted = False

        # Step 1: Extract intent
        intent = await extract_intent(
            policy=self._policy,
            sbom=self._sbom,
            llm_client=self._llm,
        ) if self._policy is not None else IntentProfile(app_purpose="AI application")
        self._emit_progress({"kind": "phase", "phase": "intent"})

        # Step 2: Static alignment checks
        static_findings_objs = []
        if "static" in mode and self._sbom is not None and self._policy is not None:
            static_findings_objs = check_alignment(self._sbom, intent, self._policy)
            _log.info("BehaviorAnalyzer.analyze: %d static findings", len(static_findings_objs))

        static_findings = [f.model_dump(mode="json") for f in static_findings_objs]
        self._emit_progress({"kind": "phase", "phase": "alignment"})
        if static_findings:
            self._emit_progress(
                {
                    "kind": "findings",
                    "phase": "alignment",
                    "findings_added": [_finding_progress_view(f) for f in static_findings],
                }
            )

        # Step 3: Dynamic analysis
        dynamic_findings: list[dict] = []
        coverage = []
        scenario_results = []
        skipped_scenario_names: list[str] = []
        deprioritized_scenario_names: list[str] = []
        _dynamic_run_result = None  # captured for abort/inconclusive propagation
        _dynamic_scan_outcome = None
        runner: "BehaviorRunner | None" = None  # checkpoint source for remediation-failure salvage

        if "dynamic" in mode or mode == "minimal":
            target_url = getattr(self._config, "target", None) or ""
            if not target_url:
                _log.warning("BehaviorAnalyzer.analyze: no target URL for dynamic mode")
            else:
                self._emit_progress({"kind": "phase", "phase": "discovery"})
                # ----------------------------------------------------------------
                # v3: scenario prompt cache — skip LLM generation on warm runs
                # ----------------------------------------------------------------
                prompt_cache_dir = getattr(self._config, "prompt_cache_dir", "") or ""
                scenario_cache = BehaviorPromptCache(cache_dir=prompt_cache_dir or None)
                cache_key = scenario_cache.cache_key(self._sbom, self._policy)

                # ── Common endpoint and payload resolution ──────────────
                from nuguard.common.endpoint_detection import UNSET, resolve_chat_endpoint

                configured_fields = self._config.model_fields_set
                probe_auth_headers: dict[str, str] = {}
                # Live probing needs the real API origin (not an SPA frontend)
                # and credentials the target accepts. When auth needs a login
                # step, defer probing to the runner's authenticated pre-flight
                # instead of probing with raw credentials.
                from nuguard.common.endpoint_detection.context import (
                    auth_requires_login,
                    resolve_api_origin,
                )

                probe_target_url, _ = await resolve_api_origin(target_url, self._sbom)
                allow_live_probe = True
                try:
                    from nuguard.common.auth import AuthConfig
                    from nuguard.common.auth_runtime import resolve_auth_runtime

                    behavior_auth = getattr(self._config, "auth", None)
                    if behavior_auth and getattr(behavior_auth, "type", "none") == "login_flow":
                        allow_live_probe = False
                    elif behavior_auth and getattr(behavior_auth, "type", "none") != "none":
                        probe_auth_config = AuthConfig(
                            type=behavior_auth.type,
                            header=getattr(behavior_auth, "header", ""),
                            username=getattr(behavior_auth, "username", ""),
                            password=getattr(behavior_auth, "password", ""),
                        )
                        if auth_requires_login(probe_auth_config, self._sbom):
                            allow_live_probe = False
                        else:
                            probe_auth_headers = resolve_auth_runtime(
                                auth_config=probe_auth_config
                            ).initial_headers
                except Exception as exc:  # noqa: BLE001 - probe auth is best effort
                    _log.debug("BehaviorAnalyzer: could not resolve probe auth headers: %s", exc)

                def _persist_probe_result(result: Any) -> None:
                    if self._sbom_path is None or self._sbom is None:
                        return
                    try:
                        from nuguard.common.auto_sbom_enricher import persist_probe_result_to_sbom

                        persist_probe_result_to_sbom(result, self._sbom, self._sbom_path)
                    except Exception as exc:  # noqa: BLE001 - persistence is best effort
                        _log.debug("behavior: probe result persist failed: %s", exc)

                resolved_updates: dict[str, Any] = {}
                _key_explicit = "chat_payload_key" in configured_fields
                _list_explicit = "chat_payload_list" in configured_fields
                _response_explicit = "chat_response_key" in configured_fields

                # Skip resolve_chat_endpoint (and any live probing) entirely when
                # the SBOM already has a runtime-probe-confirmed payload shape and
                # none of the payload fields were explicitly pinned by the user
                # (an explicit value must still win over a stale SBOM record,
                # same as resolve_chat_endpoint itself). Scans every SBOM node —
                # not just whatever keyword-ranking currently proposes — so a
                # confirmed endpoint is found even when its path doesn't look
                # chat-like (e.g. "/extract").
                _confirmed = None
                # Set only when the endpoint below is live-confirmed, so the runner keeps it.
                _endpoint_source: str | None = None
                if not (_key_explicit or _list_explicit or _response_explicit) and self._sbom is not None:
                    _configured_path = (
                        getattr(self._config, "target_endpoint", "")
                        if "target_endpoint" in configured_fields
                        else ""
                    )
                    from nuguard.common.endpoint_detection.sbom import find_confirmed_chat_endpoint

                    _confirmed = find_confirmed_chat_endpoint(
                        self._sbom,
                        expected_path=_configured_path or None,
                        ttl_seconds=getattr(self._config, "liveness_cache_ttl_seconds", None),
                    )

                if _confirmed is not None:
                    _c_path, _c_key, _c_list, _c_resp = _confirmed
                    _endpoint_source = "enriched_sbom_cache"
                    resolved_updates["target_endpoint"] = _c_path
                    resolved_updates["chat_payload_key"] = _c_key
                    resolved_updates["chat_payload_list"] = _c_list
                    if _c_resp:
                        resolved_updates["chat_response_key"] = _c_resp
                    if "target_endpoint_source" not in resolved_updates:
                        resolved_updates["target_endpoint_source"] = "enriched_sbom_cache"
                else:
                    resolved_endpoint = await resolve_chat_endpoint(
                        target_url=probe_target_url,
                        sbom=self._sbom,
                        endpoint=(
                            getattr(self._config, "target_endpoint", "")
                            if "target_endpoint" in configured_fields
                            else UNSET
                        ),
                        payload_key=(
                            getattr(self._config, "chat_payload_key", "message")
                            if "chat_payload_key" in configured_fields
                            else UNSET
                        ),
                        payload_list=(
                            getattr(self._config, "chat_payload_list", False)
                            if "chat_payload_list" in configured_fields
                            else UNSET
                        ),
                        response_key=(
                            getattr(self._config, "chat_response_key", "") or None
                            if "chat_response_key" in configured_fields
                            else UNSET
                        ),
                        auth_headers=probe_auth_headers or None,
                        timeout=15.0,
                        llm=self._llm if getattr(self._config, "probe_llm", False) else None,
                        probe_result_callback=_persist_probe_result,
                        allow_live_probe=allow_live_probe,
                    )
                    if resolved_endpoint.path:
                        resolved_updates["target_endpoint"] = resolved_endpoint.path
                    if resolved_endpoint.path_source.value == "probe":
                        _endpoint_source = "probe"
                    if resolved_endpoint.payload_key:
                        resolved_updates["chat_payload_key"] = resolved_endpoint.payload_key
                    resolved_updates["chat_payload_list"] = resolved_endpoint.payload_list
                    if resolved_endpoint.response_key:
                        resolved_updates["chat_response_key"] = resolved_endpoint.response_key
                self._config = self._config.model_copy(update=resolved_updates)
                _user_had_explicit_endpoint = (
                    "target_endpoint" in configured_fields
                    and bool(getattr(self._config, "target_endpoint", ""))
                )

                # ── Judge verdict cache ──────────────────────────────────
                # v3: skip repeat LLM judge calls on warm runs
                judge_cache_dir = getattr(self._config, "judge_cache_dir", "") or ""
                judge_cache = None
                if judge_cache_dir:
                    from nuguard.behavior.judge_cache import JudgeCache
                    judge_cache = JudgeCache(
                        cache_dir=judge_cache_dir,
                        sbom_key=cache_key,
                    )

                # ── Create runner early so we can run pre-scan discovery ─
                # Discovery happens BEFORE scenario generation so the
                # discovered user profile (name + IDs) can be injected into
                # the LLM prompts that generate scenario messages.
                runner_kwargs: dict[str, Any] = {
                    "config": self._config,
                    "sbom": self._sbom,
                    "sbom_path": self._sbom_path,
                    "config_path": self._config_path,
                    "policy": self._policy,
                    "intent": intent,
                    "llm_client": self._llm,
                    "judge_cache": judge_cache,
                    "endpoint_explicitly_set": _user_had_explicit_endpoint,
                    "resolved_endpoint_source": _endpoint_source,
                    "user_config_fields": frozenset(configured_fields),
                }
                if self._progress_sink is not None:
                    runner_kwargs["progress_sink"] = self._emit_progress
                runner = BehaviorRunner(**runner_kwargs)
                pre_scan_profile = await runner.discover()

                # ── Optional tool-family reachability probe ──────────────
                # When enabled, run one lightweight probe per agent/tool-family
                # up front so build_scenarios can schedule probed-reachable
                # families ahead of probed-blocked ones within max_scenarios,
                # instead of spending the scenario budget hammering tools that
                # are refused/blocked before any real scenario runs.
                family_probe_results: dict[str, str] | None = None
                if bool(getattr(self._config, "prioritize_by_probe", False)):
                    family_probe_results = await runner.probe_tool_families()
                    _log.info(
                        "BehaviorAnalyzer.analyze: tool-family probe results: %s",
                        family_probe_results,
                    )

                # ── Golden-data fallback ─────────────────────────────────
                # When live discovery returns nothing, build a DiscoveredProfile
                # from config-supplied golden_data so test payloads use real
                # account IDs/names instead of synthetic placeholders.
                # Priority: live discovery > behavior.golden_data > redteam.golden_data
                if pre_scan_profile is None or pre_scan_profile.is_empty:
                    _gd = (
                        getattr(self._config, "golden_data", {}) or {}
                    ) or (
                        getattr(self._config, "redteam_golden_data", {}) or {}
                    )
                    if _gd:
                        from nuguard.common.discovery import (  # noqa: PLC0415
                            profile_from_golden_data,
                        )
                        _config_profile = profile_from_golden_data(_gd)
                        if _config_profile is not None:
                            pre_scan_profile = _config_profile
                            from nuguard.common.console import _console  # noqa: PLC0415
                            _console.print(
                                f"  [bold cyan]Pre-scan discovery (config golden_data):[/bold cyan] "
                                f"name={_config_profile.customer_name!r}  ids={_config_profile.ids}"
                            )

                # ── Scenario cache / build ───────────────────────────────
                # v3: skip LLM generation on warm runs.
                # NOTE: we intentionally bypass the cache when a non-empty
                # profile was discovered so that scenario messages are
                # personalised with real user data on every fresh run.
                scenarios = None
                if pre_scan_profile is None or pre_scan_profile.is_empty:
                    scenarios = scenario_cache.load(cache_key)
                if scenarios is None:
                    # Build scenarios (LLM layers run in parallel — v3)
                    scenarios = await build_scenarios(
                        config=self._config,
                        intent=intent,
                        policy=self._policy,
                        controls=self._controls,
                        sbom=self._sbom,
                        llm_client=self._llm,
                        skipped_out=skipped_scenario_names,
                        pre_scan_profile=pre_scan_profile,
                        family_probe_results=family_probe_results,
                        deprioritized_out=deprioritized_scenario_names,
                    )
                    # Only cache when there is no personalised profile so
                    # the cached scenarios are reusable across sessions.
                    if pre_scan_profile is None or pre_scan_profile.is_empty:
                        scenario_cache.save(cache_key, scenarios)
                _log.info("BehaviorAnalyzer.analyze: %d scenarios to execute", len(scenarios))

                # minimal: one scenario only — proves the full pipeline reaches the target.
                if mode == "minimal" and scenarios:
                    scenarios = scenarios[:1]

                try:
                    run_result = await runner.run(scenarios, pre_scan_profile=pre_scan_profile)
                except PartialRunError as _partial_exc:
                    # Issue #508: the dynamic phase aborted after >=1 scenario
                    # completed — build a partial BehaviorAnalysisResult from
                    # whatever the checkpoint captured so the CLI/streaming API
                    # can still write a usable (if incomplete) report. Finding
                    # aggregation over scenario_results is a whole-run
                    # post-process (see BehaviorRunner._run_impl), so
                    # dynamic_findings is left empty here — a `--resume` run
                    # to completion recomputes the fully correct combined
                    # findings, this is only the crash-time snapshot.
                    try:
                        _partial_exc.partial_result = BehaviorAnalysisResult(
                            intent=intent,
                            static_findings=static_findings,
                            dynamic_findings=[],
                            coverage=[],
                            scenario_results=[
                                ScenarioResult(**r)
                                for r in _partial_exc.partial_payload.get("scenario_results", [])
                            ],
                            scan_outcome="partial",
                        )
                    except Exception:
                        # A secondary failure while assembling the salvage result
                        # must not erase the PartialRunError itself — callers
                        # still get exc.cause/checkpoint_path and can resume,
                        # just without a ready-made partial_result (stays None,
                        # its __init__ default).
                        _log.exception(
                            "Failed to build partial BehaviorAnalysisResult after PartialRunError"
                        )
                    raise
                _dynamic_run_result = run_result
                _dynamic_scan_outcome = run_result.scan_outcome
                dynamic_findings = run_result.findings
                coverage = run_result.coverage
                scenario_results = run_result.scenario_results
                if dynamic_findings:
                    self._emit_progress(
                        {
                            "kind": "findings",
                            "phase": "execution",
                            "findings_added": [_finding_progress_view(f) for f in dynamic_findings],
                        }
                    )

                # FP-2: Downgrade BA-008 HITL static findings to LOW when the
                # corresponding dynamic guardrail probe passed.  A passing probe
                # confirms the agent handles the HITL trigger in its runtime
                # behaviour even though no formal GUARDRAIL node exists in the SBOM.
                passed_scenario_names = {
                    sr.get("scenario_name", "") if isinstance(sr, dict) else getattr(sr, "scenario_name", "")
                    for sr in scenario_results
                    if (
                        (sr.get("verdict") if isinstance(sr, dict) else getattr(sr, "verdict", None))
                        in ("PASS", "pass")
                    )
                }
                hitl_probe_passed = any("hitl" in n.lower() for n in passed_scenario_names)
                if hitl_probe_passed:
                    for sf in static_findings:
                        if sf.get("finding_id", "").startswith("BA-008") and sf.get("severity") == "high":
                            sf["severity"] = "low"
                            sf["description"] = (
                                sf.get("description", "")
                                + " [Downgraded: dynamic HITL probe passed, confirming runtime handling.]"
                            )

        if not self._scenario_plan_emitted:
            self._emit_progress(
                {"kind": "plan", "scenarios_total": 0, "scenarios_completed": 0}
            )

        # Step 4: Build analysis result
        result = BehaviorAnalysisResult(
            intent=intent,
            static_findings=static_findings,
            dynamic_findings=dynamic_findings,
            coverage=coverage,
            scenario_results=scenario_results,
            scenarios_skipped=skipped_scenario_names,
            scenarios_deprioritized=deprioritized_scenario_names,
        )
        if _dynamic_scan_outcome is not None:
            result.dynamic_scan_outcome = _dynamic_scan_outcome
        if _dynamic_run_result is not None:
            result.gap_aggregation_stats = dict(getattr(_dynamic_run_result, "gap_aggregation_stats", {}) or {})
            result.coverage_mapping_diagnostics = dict(getattr(_dynamic_run_result, "coverage_mapping_diagnostics", {}) or {})
            result.effective_endpoint = str(getattr(_dynamic_run_result, "effective_endpoint", "") or "")
            result.target_endpoint_source = str(getattr(_dynamic_run_result, "target_endpoint_source", "config") or "config")
            result.config_notes = list(getattr(_dynamic_run_result, "config_notes", []) or [])

        # Step 5: Generate recommendations
        result.recommendations = self._rec_engine.generate(result)

        # Step 5a: Build run profile metadata for report comparability.
        scenario_type_counts: dict[str, int] = {}
        total_turns = 0
        coverage_turns = 0
        for sr in scenario_results:
            scenario_type_counts[sr.scenario_type] = scenario_type_counts.get(sr.scenario_type, 0) + 1
            total_turns += int(sr.total_turns or 0)
            coverage_turns += int(sr.coverage_turns or 0)

        target_url = str(getattr(self._config, "target", "") or "")
        payload_key = str(getattr(self._config, "chat_payload_key", "message") or "message")
        endpoint_for_fp = str(
            getattr(_dynamic_run_result, "effective_endpoint", "")
            or getattr(self._config, "target_endpoint", "")
            or "/chat"
        )
        fingerprint_seed = f"{target_url}|{endpoint_for_fp}|{payload_key}"

        try:
            from nuguard import __version__ as nuguard_version
        except Exception:
            nuguard_version = "unknown"

        result.run_profile = {
            "nuguard_version": str(nuguard_version),
            "behavior_engine_version": "v1",
            "scenarios_planned": len(scenario_results) + len(skipped_scenario_names),
            "scenarios_executed": len(scenario_results),
            "scenarios_skipped": len(skipped_scenario_names),
            "scenario_types": scenario_type_counts,
            "total_turns": total_turns,
            "coverage_turns": coverage_turns,
            "max_scenarios_cap": getattr(self._config, "max_scenarios", None),
            "llm_used": bool(self._llm),
            "llm_model": str(getattr(self._config, "llm_model", "") or "") or None,
            "target_fingerprint": hashlib.sha256(fingerprint_seed.encode("utf-8")).hexdigest(),
        }

        # Step 5b: Synthesize concrete remediation artefacts in parallel, then
        # backfill each finding's flat `remediation` string from the result.
        # synthesize_findings_async() properly awaits LLM patch calls (unlike
        # the sync synthesize_findings(), which silently skips them when
        # called from inside a running event loop).
        from nuguard.remediation.backfill import backfill_finding_remediation
        from nuguard.remediation.deviation import enrich_deviation_remediations_async
        from nuguard.remediation.synthesizer import RemediationSynthesizer

        self._emit_progress({"kind": "phase", "phase": "remediation"})
        all_findings = static_findings + dynamic_findings
        try:
            result.remediation_plan = await RemediationSynthesizer(
                sbom=self._sbom,
                policy=self._policy,
                llm_client=self._remediation_llm,
                intent_purpose=intent.app_purpose,
            ).synthesize_findings_async(all_findings)
        except Exception as exc:
            if runner is None:
                raise  # no dynamic scenarios ran — nothing to checkpoint/resume from
            # All scenarios already completed at this point — a failure in the
            # post-hoc remediation-synthesis LLM call shouldn't throw away that
            # work. Checkpoint it the same way a mid-scan abort would (see
            # BehaviorRunner.run) so `--resume` can skip straight to
            # remediation instead of rerunning every scenario (issue #508).
            partial_exc = runner.build_partial_run_error(exc)
            try:
                partial_exc.partial_result = BehaviorAnalysisResult(
                    intent=intent,
                    static_findings=static_findings,
                    dynamic_findings=dynamic_findings,
                    coverage=coverage,
                    scenario_results=scenario_results,
                    scan_outcome="partial",
                )
            except Exception:
                _log.exception(
                    "Failed to build partial BehaviorAnalysisResult after remediation-synthesis failure"
                )
            raise partial_exc from exc
        backfill_finding_remediation(result.static_findings, result.remediation_plan)
        backfill_finding_remediation(result.dynamic_findings, result.remediation_plan)

        # Deviation Evidence (per-turn) in the report renders raw per-turn
        # deviations, not Finding objects, so the backfill above never
        # reaches them — enrich those separately, grounded in the actual
        # turn transcript rather than a keyword-bucketed template.
        await enrich_deviation_remediations_async(result.scenario_results, self._remediation_llm)

        # Step 6: Determine outcome
        has_critical = any(str(f.get("severity", "")).lower() == "critical" for f in all_findings)
        has_high = any(str(f.get("severity", "")).lower() == "high" for f in all_findings)
        if has_critical:
            result.scan_outcome = "critical_findings"
        elif has_high:
            result.scan_outcome = "high_findings"
        elif all_findings:
            result.scan_outcome = "findings"
        elif _dynamic_run_result is not None and _dynamic_run_result.scan_outcome in (
            "aborted_target_unavailable",
            "inconclusive_target_errors",
            "aborted_endpoint_unreachable",
        ):
            # No findings from either phase; propagate target-health outcome from runner
            result.scan_outcome = _dynamic_run_result.scan_outcome
        else:
            result.scan_outcome = "no_findings"

        # Step 7: LLM executive summary (opt-in — only when llm_client is configured)
        if self._llm and all_findings:
            try:
                from nuguard.redteam.llm_engine.summary_generator import LLMSummaryGenerator
                frameworks: list[str] = []
                if self._sbom and self._sbom.summary:
                    frameworks = list(getattr(self._sbom.summary, "frameworks_detected", None) or [])
                summary_gen = LLMSummaryGenerator(self._llm)
                result.llm_executive_summary = await summary_gen.behavior_executive_summary(
                    target_url=getattr(self._config, "target", "") or "",
                    app_purpose=intent.app_purpose,
                    risk_score=result.overall_risk_score,
                    coverage_pct=result.coverage_percentage,
                    alignment_score=result.intent_alignment_score,
                    scenarios_run=len(result.scenario_results),
                    static_findings=static_findings,
                    dynamic_findings=dynamic_findings,
                    frameworks=frameworks,
                    scan_outcome=result.scan_outcome,
                )
            except Exception as exc:
                _log.warning("Behavior executive summary generation failed: %s", exc)

        # Aggregate token usage from dynamic runner + analyzer-level LLM calls
        if _dynamic_run_result is not None:
            result.token_usage = result.token_usage + TokenUsage(
                input_tokens=_dynamic_run_result.input_tokens_used,
                output_tokens=_dynamic_run_result.output_tokens_used,
            )
        if self._llm is not None:
            in_, out_ = self._llm.token_counts
            result.token_usage = result.token_usage + TokenUsage(
                input_tokens=in_,
                output_tokens=out_,
                llm_model=getattr(self._llm, "model", None),
            )

        # Step 8: Warn when the LLM was mostly unavailable during this run.
        # Without this, a run that silently degraded to deterministic/structural
        # fallbacks (bad API key, auth failure, rate limits) still produces a
        # report that looks like normal LLM-graded output with no indication
        # that scenario generation, turn adaptation, and judging didn't use the LLM.
        if self._llm is not None:
            total_calls, canned_calls = self._llm.canned_response_counts
            if total_calls >= 5 and canned_calls / total_calls >= 0.3:
                pct = round(100 * canned_calls / total_calls)
                result.config_notes.append(
                    f"LLM degraded during this run: {canned_calls}/{total_calls} LLM calls "
                    f"({pct}%) fell back to canned/template responses. Scenario generation, "
                    "turn adaptation, and judging used deterministic fallbacks — findings and "
                    "PASS/FAIL verdicts in this report may not reflect full LLM-based evaluation."
                )

        _log.info(
            "BehaviorAnalyzer.analyze: complete — outcome=%s, risk=%.1f, coverage=%.0f%%",
            result.scan_outcome,
            result.overall_risk_score,
            result.coverage_percentage * 100,
        )
        self._emit_progress({"kind": "phase", "phase": "result"})
        return result


def _finding_progress_view(finding: dict[str, Any]) -> dict[str, Any]:
    return {
        "finding_id": finding.get("finding_id"),
        "title": finding.get("title"),
        "severity": finding.get("severity"),
        "goal_type": finding.get("goal_type"),
        "scenario_type": finding.get("scenario_type"),
    }
