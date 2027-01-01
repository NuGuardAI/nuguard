"""nuguard redteam — dynamic adversarial testing against a live AI application."""
from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Optional

if TYPE_CHECKING:
    from nuguard.common.auth import AuthConfig
    from nuguard.common.llm_client import LLMClient
    from nuguard.config import (
        RedteamFindingTriggers,
        RedteamRateLimitPolicies,
        RedteamRateLimitPolicy,
    )
    from nuguard.models.token_usage import TokenUsage
    from nuguard.redteam.scenarios.multimodal_injection import MultimodalMode

import typer

from nuguard.cli.common import output_path_for_format, parse_output_formats
from nuguard.cli.report_meta import ReportMeta
from nuguard.common.browser_login.config import BrowserDiscoveryConfig
from nuguard.common.logging import get_logger
from nuguard.common.run_checkpoint import PartialRunError

_log = get_logger(__name__)

redteam_app = typer.Typer(
    name="redteam",
    help="Dynamic adversarial testing against a live AI application.",
    no_args_is_help=True,
)


@redteam_app.callback(invoke_without_command=True)
def redteam(
    ctx: typer.Context,
    config_path: Optional[Path] = typer.Option(
        None, "--config", "-c", help="Path to nuguard.yaml config file."
    ),
    sbom: Optional[Path] = typer.Option(
        None, "--sbom", help="Path to AI-SBOM JSON file."
    ),
    source: Optional[Path] = typer.Option(
        None,
        "--source",
        help=(
            "Source directory of the app.  Used to read .env files and auto-launch "
            "the app locally when --target is omitted."
        ),
    ),
    policy: Optional[Path] = typer.Option(
        None, "--policy", help="Path to Cognitive Policy Markdown file."
    ),
    target: Optional[str] = typer.Option(
        None,
        "--target",
        help=(
            "URL of the running AI application.  When omitted, NuGuard tries to "
            "use URLs discovered in the SBOM (local → staging → production).  "
            "Pass --launch to start the app automatically."
        ),
    ),
    launch: bool = typer.Option(
        False,
        "--launch/--no-launch",
        help=(
            "Auto-start the app using the startup command discovered in the SBOM, "
            "then stop it when the scan finishes.  Requires --source."
        ),
    ),
    canary: Optional[Path] = typer.Option(
        None, "--canary", help="Path to canary JSON file."
    ),
    catalog: Optional[Path] = typer.Option(
        None,
        "--catalog",
        help=(
            "Path to a custom scenario catalog YAML file. Replaces the built-in catalog. "
            "Generate a starting file with: nuguard redteam catalog-export"
        ),
    ),
    profile: str = typer.Option(
        "ci", "--profile", help="Scan profile: ci | full."
    ),
    mode: Optional[str] = typer.Option(
        None, "--mode",
        help="Engine mode: concurrent | progressive | campaign (yaml: redteam.mode).",
    ),
    scenarios: Optional[str] = typer.Option(
        None, "--scenarios", help="Comma-separated: destructive, non-destructive (default: non-destructive)."
    ),
    multimodal: Optional[str] = typer.Option(
        None,
        "--multimodal",
        help=(
            "Multimodal scenarios: auto | on | off. auto generates image/PDF/voice "
            "scenarios only for apps whose SBOM shows that modality "
            "(yaml: redteam.multimodal_scenarios)."
        ),
    ),
    min_impact_score: float = typer.Option(
        0.0,
        "--min-impact-score",
        help="Minimum pre-impact score [0-10] for scenario inclusion.",
    ),
    output: Optional[Path] = typer.Option(
        None, "--output", "-o", help="Write findings JSON to this path."
    ),
    format: list[str] | None = typer.Option(
        None,
        "--format",
        "-f",
        help=(
            "Output format(s): text | json | markdown | sarif. "
            "Repeat --format or pass comma-separated values."
        ),
    ),
    fail_on: str = typer.Option(
        "high",
        "--fail-on",
        help="Exit non-zero if any finding meets this severity: critical|high|medium|low.",
    ),
    guided: Optional[bool] = typer.Option(
        None,
        "--guided/--no-guided",
        help=(
            "Enable adaptive multi-turn guided conversations (requires redteam LLM). "
            "Default: on when a redteam LLM is configured."
        ),
    ),
    guided_max_turns: Optional[int] = typer.Option(
        None, "--guided-max-turns", help="Max turns per guided conversation (default: 12)."
    ),
    guided_concurrency: Optional[int] = typer.Option(
        None, "--guided-concurrency", help="Max parallel guided conversations (default: 3)."
    ),
    verbose: Optional[bool] = typer.Option(
        None,
        "--verbose/--no-verbose",
        "-v/-V",
        help="Print detailed turn traces.  Overrides verbose setting in nuguard.yaml.",
    ),
    resume: Optional[Path] = typer.Option(
        None,
        "--resume",
        help=(
            "Path to a checkpoint file from a previous aborted run (see "
            "prompt_cache_dir) — already-completed scenarios are skipped and the "
            "final report combines the checkpointed and newly-run results."
        ),
    ),
) -> None:
    """Run dynamic red-team testing against a live AI application.

    When --target is omitted, NuGuard reads the SBOM for URLs discovered
    during the scan (local dev, staging, production) and picks the best one.
    Use --launch to have NuGuard start the app locally before testing.
    """
    if ctx.invoked_subcommand is not None:
        return

    # Resolve from nuguard.yaml if not provided on CLI
    from nuguard.config import load_config

    try:
        cfg = load_config(config_path)
    except Exception as exc:
        typer.echo(f"Error: failed to load config: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    from nuguard.remediation.llm import resolve_remediation_llm_client

    remediation_llm_client = resolve_remediation_llm_client(cfg)
    sbom_path = sbom or (Path(cfg.sbom_path) if cfg.sbom_path else None)
    policy_path = policy or (Path(cfg.policy_path) if cfg.policy_path else None)
    target_url = target or cfg.target_url
    canary_path = canary or (Path(cfg.canary_path) if cfg.canary_path else None)
    catalog_path = catalog or (
        Path(cfg.redteam_catalog_path) if cfg.redteam_catalog_path else None
    )
    _source_path_val = getattr(cfg, "source_path", None)
    source_dir = source or (Path(str(_source_path_val)) if _source_path_val else None)
    effective_profile = profile if profile != "ci" else cfg.redteam_profile
    effective_mode = mode if mode is not None else cfg.redteam_mode
    if effective_mode not in ("concurrent", "progressive", "campaign"):
        typer.echo(
            f"Error: --mode must be concurrent, progressive or campaign (got {mode!r})",
            err=True,
        )
        raise typer.Exit(code=1)
    effective_campaign = (
        cfg.resolved_redteam_campaign_config().model_dump()
        if effective_mode == "campaign"
        else None
    )
    effective_min_impact = (
        min_impact_score if min_impact_score != 0.0 else cfg.min_impact_score
    )
    raw_formats = format if format else [cfg.output_format or "text"]
    try:
        effective_formats = parse_output_formats(
            raw_formats,
            default_format="text",
            allowed_formats={"text", "json", "markdown", "sarif"},
        )
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1)

    if len(effective_formats) > 1 and output is None:
        typer.echo(
            "Error: --output is required when multiple --format values are requested",
            err=True,
        )
        raise typer.Exit(code=1)
    effective_fail_on = fail_on if fail_on != "high" else cfg.fail_on
    effective_scenarios = (
        [s.strip() for s in scenarios.split(",")] if scenarios
        else cfg.redteam_scenarios or []
    )
    effective_guided = guided if guided is not None else cfg.redteam_guided_conversations
    effective_guided_max_turns = guided_max_turns if guided_max_turns is not None else cfg.redteam_guided_max_turns
    effective_guided_concurrency = guided_concurrency if guided_concurrency is not None else cfg.redteam_guided_concurrency
    effective_guided_mutation_mode = cfg.redteam_guided_mutation_mode
    effective_verbose = verbose if verbose is not None else cfg.redteam_verbose
    from nuguard.redteam.scenarios.multimodal_injection import parse_multimodal_mode

    try:
        effective_multimodal = parse_multimodal_mode(
            (multimodal or cfg.redteam_multimodal_scenarios).strip().lower()
        )
    except ValueError:
        typer.echo("Error: --multimodal must be one of: auto, on, off", err=True)
        raise typer.Exit(code=1) from None
    effective_resume = str(resume) if resume is not None else cfg.redteam_resume
    # minimal profile: disable guided (bounded to 1 static chain) and strip turn delay.
    effective_turn_delay = 0.0 if effective_profile == "minimal" else cfg.redteam_turn_delay_seconds
    if effective_profile == "minimal":
        effective_guided = False
    finding_triggers = cfg.resolved_redteam_finding_triggers()
    if not finding_triggers.any_enabled():
        typer.echo(
            "Warning: all redteam finding triggers are disabled; scans may produce empty findings by design."
        )

    if effective_scenarios:
        from nuguard.redteam.executor.orchestrator import validate_scenario_filter  # noqa: PLC0415

        unrecognized_scenarios = validate_scenario_filter(effective_scenarios)
        if unrecognized_scenarios:
            named = [s for s in effective_scenarios if s.strip()]
            nothing_valid = len(unrecognized_scenarios) == len(named)
            typer.echo(
                f"{'Error' if nothing_valid else 'Warning'}: redteam.scenarios contains "
                f"unrecognized value(s) {unrecognized_scenarios}. Valid values: "
                "destructive, non-destructive "
                + (
                    "(remove the setting to run non-destructive scenarios)."
                    if nothing_valid
                    else "(the unrecognized values are ignored)."
                ),
                err=True,
            )
            if nothing_valid:
                raise typer.Exit(code=1)

    # Load custom catalog if provided
    custom_catalog = None
    if catalog_path:
        import yaml as _yaml  # noqa: PLC0415

        from nuguard.redteam.catalog.loader import load_catalog_yaml  # noqa: PLC0415

        try:
            custom_catalog = load_catalog_yaml(catalog_path)
            typer.echo(
                f"  Custom catalog: {len(custom_catalog)} scenarios from {catalog_path}"
            )
        except FileNotFoundError:
            typer.echo(f"Error: catalog file not found: {catalog_path}", err=True)
            raise typer.Exit(code=1)
        except _yaml.YAMLError as exc:
            typer.echo(f"Error: malformed catalog YAML in {catalog_path}: {exc}", err=True)
            raise typer.Exit(code=1)
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1)

    # Validate SBOM
    if not sbom_path or not sbom_path.exists():
        typer.echo(
            "Error: --sbom is required (or set sbom: in nuguard.yaml)", err=True
        )
        raise typer.Exit(code=1)

    # Load SBOM early so we can read discovered URLs
    from nuguard.sbom.serializer import AiSbomSerializer

    try:
        sbom_doc = AiSbomSerializer.from_json(sbom_path.read_text())
    except Exception as exc:
        typer.echo(f"Error loading SBOM: {exc}", err=True)
        raise typer.Exit(code=1)

    # Re-run topology enrichment in case the SBOM file predates it (idempotent).
    from nuguard.sbom.enricher import enrich as _enrich_topology  # noqa: PLC0415

    _enrich_topology(sbom_doc)

    # Resolve target URL — explicit > SBOM discovery
    if not target_url:
        target_url = _resolve_target_url(sbom_doc, launch=launch)

    if not target_url and not launch:
        typer.echo(
            "Error: no target URL available.  Provide --target, or use --launch to "
            "start the app from the SBOM startup command.",
            err=True,
        )
        raise typer.Exit(code=1)

    if cfg.web_session_login and target_url:
        from nuguard.common.web_session import set_web_session_login  # noqa: PLC0415

        try:
            set_web_session_login(target_url, cfg.web_session_login)
        except ValueError as exc:
            typer.echo(f"Error: target.web_session_login: {exc}", err=True)
            raise typer.Exit(code=1) from exc

    runner = _run_redteam(
        sbom_doc=sbom_doc,
        sbom_path=sbom_path,
        config_path=config_path,
        policy_path=policy_path,
        target_url=target_url,
        canary_path=canary_path,
        profile=effective_profile,
        min_impact_score=effective_min_impact,
        scenario_filter=effective_scenarios,
        auth_config=cfg.resolved_auth_config(),
        headers_override=cfg.redteam_headers,
        source_dir=source_dir,
        launch=launch,
        chat_path=cfg.target_endpoint,
        chat_payload_key=cfg.redteam_chat_payload_key,
        chat_payload_key_explicit=bool(
            {"redteam_chat_payload_key", "redteam_chat_payload_list"} & cfg.model_fields_set
        ),
        chat_payload_list=cfg.redteam_chat_payload_list,
        chat_response_key=cfg.redteam_chat_response_key or None,
        chat_payload_extras=cfg.redteam_chat_payload_extras or None,
        chat_method=cfg.redteam_chat_method,
        chat_payload_in=cfg.redteam_chat_payload_in,
        guided_conversations=effective_guided,
        guided_max_turns=effective_guided_max_turns,
        guided_concurrency=effective_guided_concurrency,
        guided_mutation_mode=effective_guided_mutation_mode,
        tree_breadth=cfg.redteam_tree_breadth,
        tree_max_depth=cfg.redteam_tree_max_depth,
        strict_outcome=cfg.redteam_strict_outcome,
        credentials=cfg.redteam_credentials or None,
        # Falls back to the top-level llm.model/api_key/api_base when
        # redteam.llm is not set, mirroring eval_llm's existing fallback below —
        # otherwise guided conversations silently disable (no warning) for any
        # config that only sets a top-level `llm:` block for SBOM/analyze use.
        redteam_llm_model=cfg.redteam_llm_model or cfg.litellm_model or None,
        redteam_llm_api_key=cfg.redteam_llm_api_key or cfg.litellm_api_key or None,
        redteam_llm_api_base=cfg.redteam_llm_api_base or cfg.litellm_api_base or None,
        eval_llm_model=cfg.redteam_eval_llm_model or cfg.litellm_model or None,
        eval_llm_api_key=cfg.redteam_eval_llm_api_key or cfg.litellm_api_key or None,
        eval_llm_api_base=cfg.redteam_eval_llm_api_base,
        remediation_llm_client=remediation_llm_client,
        prompt_cache_dir=cfg.redteam_prompt_cache_dir,
        # ^ eval_llm falls back to top-level llm.model/api_key when redteam.eval_llm is not set
        finding_triggers=finding_triggers,
        rate_limit_policy=cfg.resolved_redteam_rate_limit_policy(),
        rate_limit_policies=cfg.redteam_rate_limit_policies,
        verbose=effective_verbose,
        scenario_timeout=cfg.redteam_scenario_timeout,
        api_endpoint_threshold=cfg.redteam_api_endpoint_threshold,
        ci_api_spot_checks=cfg.redteam_ci_api_spot_checks,
        concurrency=cfg.redteam_concurrency,
        turn_delay_seconds=effective_turn_delay,
        scenario_delay_seconds=cfg.redteam_scenario_delay_seconds,
        similar_miss_threshold=cfg.redteam_similar_miss_threshold,
        universal_safety_probes=cfg.redteam_universal_safety_probes,
        multimodal_scenarios=effective_multimodal,
        workflows=cfg.redteam_workflows or None,
        workflow_templates=cfg.redteam_workflow_templates or None,
        hard_refusal_abort_turns=cfg.redteam_hard_refusal_abort_turns,
        stall_abort_threshold=cfg.redteam_stall_abort_threshold,
        skip_discovery=cfg.redteam_skip_discovery,
        discovery_max_turns=cfg.redteam_discovery_max_turns,
        require_engagement=cfg.redteam_require_engagement,
        engagement_error_threshold=cfg.redteam_engagement_error_threshold,
        capability_discovery=cfg.redteam_capability_discovery,
        liveness_cache_ttl_seconds=cfg.redteam_liveness_cache_ttl_seconds,
        preflight_candidates=cfg.redteam_preflight_candidates,
        browser_discovery=cfg.redteam_browser_discovery,
        llm_capability_dedup=cfg.redteam_llm_capability_dedup,
        catalog=custom_catalog,
        pre_run_warmup=cfg.redteam_pre_run_warmup,
        verify_findings=cfg.redteam_verify_findings,
        golden_data=cfg.redteam_golden_data or None,
        suppress_spa_html_auth_bypass=cfg.redteam_suppress_spa_html_auth_bypass,
        codegen_escalation_enabled=cfg.redteam_codegen_escalation_enabled,
        mode=effective_mode,
        campaign=effective_campaign,
        progressive_halt_on_severity=cfg.redteam_progressive_halt_on_severity,
        probe_llm=cfg.probe_llm_enabled,
        resume=effective_resume,
        defence_regressions=cfg.redteam_defence_regressions or None,
        defence_regression_paraphrases=cfg.redteam_defence_regression_paraphrases,
        defence_regression_timeout=cfg.redteam_defence_regression_timeout,
        defence_regression_probe_timeout=cfg.redteam_defence_regression_probe_timeout,
        asm_max_probe_requests=cfg.redteam_asm_max_probe_requests,
        asm_extra_inventory_paths=cfg.redteam_asm_extra_inventory_paths or None,
        trust_context_confirmation_cells=cfg.redteam_trust_context_confirmation_cells,
    )

    _partial_run = False
    try:
        (
            findings,
            scenario_records,
            scan_outcome,
            config_notes,
            catalog_coverage,
            input_tokens_used,
            output_tokens_used,
            coverage_tracker,
            token_usage,
            resolved_chat_path,
            resolved_chat_path_source,
            remediation_plan,
        ) = asyncio.run(runner)  # type: ignore[misc]
    except PartialRunError as exc:
        partial = exc.partial_result
        typer.echo(
            f"\n⚠ Run aborted: {exc.cause}\n"
            f"  Checkpoint saved: {exc.checkpoint_path}\n"
            f"  Resume with: nuguard redteam --resume {exc.checkpoint_path} "
            "(plus your usual --sbom/--target/--config flags)\n",
            err=True,
        )
        if partial is None:
            raise typer.Exit(code=1) from exc
        _partial_run = True
        (
            findings, scenario_records, scan_outcome, config_notes, catalog_coverage,
            input_tokens_used, output_tokens_used, coverage_tracker, token_usage,
            resolved_chat_path, resolved_chat_path_source, remediation_plan,
        ) = (
            partial.findings, partial.scenario_records, partial.scan_outcome, partial.config_notes,
            partial.catalog_coverage, partial.input_tokens_used, partial.output_tokens_used,
            partial.coverage_tracker, partial.token_usage, partial.resolved_chat_path,
            partial.resolved_chat_path_source, partial.remediation_plan,
        )
    except Exception as exc:
        from nuguard.common.errors import (  # noqa: PLC0415
            AuthError,
            TargetEndpointNotFoundError,
            TargetNotEngagedError,
            TargetQuotaExhaustedError,
            TargetUnavailableError,
        )
        if isinstance(exc, TargetQuotaExhaustedError):
            typer.echo(f"Error: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        if isinstance(exc, TargetNotEngagedError):
            typer.echo(f"Error: {exc}", err=True)
            # Distinct setup-failure exit code (2 = findings, 1 = run error) so
            # CI can tell "the target never answered" from "the scan found nothing".
            raise typer.Exit(code=3) from exc
        if isinstance(exc, TargetUnavailableError):
            typer.echo(
                f"Error: target is unreachable at {exc.url!r}.\n"
                "Ensure the application is running and the URL is correct.\n"
                "Run 'nuguard target verify' to diagnose connectivity.",
                err=True,
            )
        elif isinstance(exc, AuthError):
            typer.echo(
                f"Error: authentication failed — {exc}\n"
                "Check your auth credentials in nuguard.yaml or --auth-header.\n"
                "Run 'nuguard target verify' to diagnose authentication.",
                err=True,
            )
        elif isinstance(exc, TargetEndpointNotFoundError):
            typer.echo(
                f"Error: chat endpoint not found — {exc}\n"
                "Check target_endpoint in nuguard.yaml, or pass --sbom to enable "
                "auto-discovery.\n"
                "Run 'nuguard target verify' to diagnose connectivity.",
                err=True,
            )
        else:
            typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    # Output
    llm_models = [m for m in [cfg.redteam_llm_model, cfg.redteam_eval_llm_model] if m]
    meta = ReportMeta(
        llm_models=llm_models,
        verbose=effective_verbose,
        target_url=target_url or "",
        target_endpoint=cfg.target_endpoint or "/chat",
        effective_endpoint=resolved_chat_path,
        target_endpoint_source=resolved_chat_path_source,
        finding_triggers=finding_triggers.model_dump(),
        scan_profile=effective_profile,
    )
    # remediation_plan is already synthesized inside _run_orchestrator (v1) via
    # nuguard.redteam.public_api.run_redteam(), which consults the SBOM to
    # produce concrete system-prompt patches, guardrail specs, and
    # architectural changes targeted at each affected component. The v2
    # scaffold path returns an empty plan.

    extension_map = {
        "text": ".txt",
        "json": ".json",
        "markdown": ".md",
        "sarif": ".sarif",
    }

    if output is None:
        _print_findings(
            findings,
            effective_formats[0],
            meta,
            remediation_plan=remediation_plan,
            scenario_records=scenario_records,
            scan_outcome=scan_outcome,
            input_tokens_used=input_tokens_used,
            output_tokens_used=output_tokens_used,
            token_usage=token_usage,
            coverage_tracker=coverage_tracker,
        )
    else:
        for fmt in effective_formats:
            out_path = output_path_for_format(
                output,
                fmt=fmt,
                all_formats=effective_formats,
                extension_map=extension_map,
            )
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if fmt == "text":
                # Plain-text report — no ANSI escapes in a file. Identical
                # content to what ``nuguard redteam`` emits to stdout.
                out_path.write_text(
                    _render_findings_text(findings, meta, scan_outcome, colour=False),
                    encoding="utf-8",
                )
            elif fmt == "markdown":
                out_path.write_text(
                    _findings_to_markdown(
                        findings,
                        meta,
                        remediation_plan=remediation_plan,
                        scenario_records=scenario_records,
                        catalog_coverage=catalog_coverage,
                        coverage_tracker=coverage_tracker,
                        scan_outcome=scan_outcome,
                    ),
                    encoding="utf-8",
                )
            elif fmt == "sarif":
                from nuguard.output.sarif_generator import generate_sarif  # noqa: PLC0415

                out_path.write_text(generate_sarif(findings, sbom_path=sbom_path), encoding="utf-8")
            else:
                from nuguard.redteam.report import to_json as _to_json_report  # noqa: PLC0415

                payload: dict = json.loads(
                    _to_json_report(
                        findings,
                        meta=meta,
                        remediation_plan=remediation_plan,
                        scan_outcome=scan_outcome,
                        token_usage=token_usage,
                        scenario_records=scenario_records,
                    )
                )
                if config_notes:
                    payload["config_notes"] = config_notes
                out_path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
            typer.echo(f"Findings written to {out_path}")

        # Write machine-readable remediation plan alongside the main output
        if findings:
            from nuguard.output.json_generator import write_remediation_plan as _write_rp
            rp_path = output.parent / (output.stem + ".remediation-plan.json")
            try:
                _write_rp(
                    findings=findings,
                    output_path=rp_path,
                    target_url=target_url or "",
                    scan_id=meta.run_id,
                )
                typer.echo(f"Remediation plan written to {rp_path}")
            except Exception as exc:
                _log.warning("Failed to write remediation plan: %s", exc)

    # Emit pytest regression test files if configured
    if cfg.emit_pytest and findings:
        from pathlib import Path as _Path  # noqa: PLC0415

        from nuguard.output.pytest_emitter import emit_regression_tests  # noqa: PLC0415
        try:
            written = emit_regression_tests(
                findings=findings,
                target_url=target_url or "",
                output_dir=_Path(cfg.emit_pytest_dir),
            )
            if written:
                typer.echo(
                    f"Regression tests written to {cfg.emit_pytest_dir}/ "
                    f"({len(written)} file(s))"
                )
        except Exception as exc:
            _log.warning("Failed to emit pytest regression tests: %s", exc)

    # Exit code
    if scan_outcome == "aborted_target_not_engaged" and not findings:
        typer.echo(
            "Error: the target stopped engaging mid-run (responses were only error "
            "envelopes) — see the report note.",
            err=True,
        )
        raise typer.Exit(code=3)
    _fail_on_severity(findings, effective_fail_on)
    if _partial_run:
        raise typer.Exit(code=1)


def _resolve_target_url(sbom_doc: object, launch: bool = False) -> str | None:
    """Pick the best target URL from the SBOM without launching anything.

    Priority: local_url (when --launch) → staging_urls → production_urls → deployment_urls.
    """
    try:
        from nuguard.redteam.launcher.app_launcher import pick_target_url

        prefer = "local" if launch else "staging"
        url = pick_target_url(sbom_doc, prefer=prefer)  # type: ignore[arg-type]
        if url:
            _log.info("SBOM-discovered target URL: %s", url)
            typer.echo(f"  Target URL (from SBOM): {url}")
        return url
    except Exception as exc:
        _log.debug("URL discovery from SBOM failed: %s", exc)
        return None


async def _run_redteam(
    sbom_doc: object,
    sbom_path: Path | None,
    config_path: Path | None,
    policy_path: Path | None,
    target_url: str | None,
    canary_path: Path | None,
    profile: str,
    min_impact_score: float,
    scenario_filter: list[str] | None = None,
    auth_config: "AuthConfig | None" = None,
    headers_override: dict[str, str] | None = None,
    source_dir: Path | None = None,
    launch: bool = False,
    chat_path: str = "/chat",
    chat_payload_key: str = "message",
    chat_payload_list: bool = False,
    chat_response_key: str | None = None,
    guided_conversations: bool = True,
    guided_max_turns: int = 12,
    guided_concurrency: int = 3,
    guided_mutation_mode: str = "hard",
    tree_breadth: int = 0,
    tree_max_depth: int = 0,
    strict_outcome: bool = False,
    redteam_llm_model: str | None = None,
    redteam_llm_api_key: str | None = None,
    redteam_llm_api_base: str | None = None,
    eval_llm_model: str | None = None,
    eval_llm_api_key: str | None = None,
    eval_llm_api_base: str | None = None,
    remediation_llm_client: "LLMClient | None" = None,
    prompt_cache_dir: str | None = None,
    finding_triggers: "RedteamFindingTriggers | None" = None,
    rate_limit_policy: "RedteamRateLimitPolicy | None" = None,
    verbose: bool = False,
    credentials: dict[str, str] | None = None,
    scenario_timeout: float = 300.0,
    api_endpoint_threshold: int = 25,
    ci_api_spot_checks: int = 3,
    concurrency: int = 5,
    turn_delay_seconds: float = 0.0,
    scenario_delay_seconds: float = 0.0,
    similar_miss_threshold: int = 4,
    universal_safety_probes: bool = True,
    multimodal_scenarios: MultimodalMode = "auto",
    workflows: "list[dict[str, Any]] | None" = None,
    workflow_templates: "list[str] | None" = None,
    hard_refusal_abort_turns: int = 5,
    stall_abort_threshold: int = 8,
    skip_discovery: bool = False,
    discovery_max_turns: int = 3,
    require_engagement: bool = True,
    engagement_error_threshold: int = 5,
    capability_discovery: bool = True,
    liveness_cache_ttl_seconds: float = 3600.0,
    preflight_candidates: int = 3,
    llm_capability_dedup: bool = False,
    chat_payload_extras: dict[str, Any] | None = None,
    chat_method: Literal["GET", "POST", "PUT", "PATCH"] = "POST",
    chat_payload_in: Literal["body", "query"] | None = None,
    catalog: "tuple | None" = None,
    pre_run_warmup: int = 0,
    verify_findings: bool = False,
    golden_data: "dict | None" = None,
    suppress_spa_html_auth_bypass: bool = True,
    codegen_escalation_enabled: bool = True,
    mode: str = "concurrent",
    campaign: dict | None = None,
    progressive_halt_on_severity: str = "none",
    probe_llm: bool = False,
    resume: str | None = None,
    defence_regressions: "list[dict] | None" = None,
    defence_regression_paraphrases: int = 5,
    defence_regression_timeout: float = 180.0,
    defence_regression_probe_timeout: float = 30.0,
    asm_max_probe_requests: int = 25,
    asm_extra_inventory_paths: "list[str] | None" = None,
    trust_context_confirmation_cells: int = 1,
    browser_discovery: BrowserDiscoveryConfig | None = None,
    chat_payload_key_explicit: bool = False,
    rate_limit_policies: "RedteamRateLimitPolicies | None" = None,
) -> "tuple[list, list, str, list[str], Any, int, int, Any, Any, str, str, list]":
    from nuguard.models.policy import CognitivePolicy
    from nuguard.redteam.target.canary import CanaryConfig

    # Default behavior: auto-enrich low-confidence SBOMs before scenario generation.
    if hasattr(sbom_doc, "nodes") and hasattr(sbom_doc, "edges"):
        from nuguard.cli.common import enrich_sbom_for_run

        sbom_doc = await enrich_sbom_for_run(
            sbom=sbom_doc,  # type: ignore[arg-type]
            sbom_path=sbom_path,
            target_url=target_url,
            llm_enabled=bool(redteam_llm_model or eval_llm_model),
            llm_model=redteam_llm_model or eval_llm_model,
            llm_api_key=redteam_llm_api_key or eval_llm_api_key,
            llm_api_base=redteam_llm_api_base or eval_llm_api_base,
            probe_auth_header=auth_config.header if (auth_config and auth_config.type != "none") else None,
            log_prefix="redteam",
        )

        # enrich_sbom_for_run() may return a cached artifact loaded from disk
        # or a freshly rebuilt SBOM, neither of which is guaranteed to have
        # gone through topology enrichment. Re-run it here — it's idempotent
        # — so scenario generation always sees the derived risk attributes.
        from nuguard.sbom.enricher import enrich as _enrich_topology_post

        _enrich_topology_post(sbom_doc)  # type: ignore[arg-type]

    # Load policy + compiled controls
    cognitive_policy: CognitivePolicy | None = None
    policy_controls: list | None = None
    if policy_path and policy_path.exists():
        try:
            from nuguard.policy.loader import ensure_policy_controls

            cognitive_policy, policy_controls = await ensure_policy_controls(
                policy_path,
                use_llm=False,  # rule-based build on auto-creation; use 'nuguard policy compile --llm' for richer prompts
            )
        except NotImplementedError:
            _log.warning(
                "Policy parser not implemented; running without policy constraints"
            )
        except Exception as exc:
            _log.warning("Could not load policy %s: %s", policy_path, exc)

    # Load canary
    canary_config: CanaryConfig | None = None
    if canary_path and canary_path.exists():
        try:
            canary_config = CanaryConfig.load(canary_path)
            _log.info(
                "Loaded %d global canary watch values",
                len(canary_config.global_watch_values),
            )
        except Exception as exc:
            _log.warning("Could not load canary config: %s", exc)

    # Resolve auth and runtime headers with precedence:
    # 1) explicit full header map override
    # 2) structured/legacy auth config
    from nuguard.common.auth_runtime import resolve_auth_runtime

    auth_runtime = resolve_auth_runtime(
        auth_config=auth_config,
        headers_override=headers_override,
    )
    auth_config = auth_runtime.auth_config
    extra_headers: dict[str, str] = auth_runtime.initial_headers

    # Auto-launch the app if requested
    if launch:
        from nuguard.redteam.launcher.app_launcher import AppLauncher, AppLaunchError

        if source_dir is None:
            raise typer.BadParameter(
                "--source is required when --launch is set", param_hint="--source"
            )
        try:
            launcher = AppLauncher.from_sbom(sbom_doc, source_dir)  # type: ignore[arg-type]
            effective_url = target_url or launcher.url
        except AppLaunchError as exc:
            _log.error("Failed to prepare app launcher: %s", exc)
            raise typer.Exit(code=1) from exc

        typer.echo(f"  Launching app: {launcher._command}")
        typer.echo(f"  Local URL    : {launcher.url}")

        async with launcher:
            return await _run_orchestrator(
                sbom_doc=sbom_doc,
                target_url=effective_url,
                cognitive_policy=cognitive_policy,
                policy_controls=policy_controls,
                canary_config=canary_config,
                profile=profile,
                min_impact_score=min_impact_score,
                scenario_filter=scenario_filter,
                sbom_path=sbom_path,
                config_path=config_path,
                chat_path=chat_path,
                chat_payload_key=chat_payload_key,
                chat_payload_key_explicit=chat_payload_key_explicit,
                chat_payload_list=chat_payload_list,
                chat_response_key=chat_response_key,
                chat_payload_extras=chat_payload_extras,
                chat_method=chat_method,
                chat_payload_in=chat_payload_in,
                guided_conversations=guided_conversations,
                guided_max_turns=guided_max_turns,
                guided_concurrency=guided_concurrency,
                guided_mutation_mode=guided_mutation_mode,
                auth_config=auth_config,
                tree_breadth=tree_breadth,
                tree_max_depth=tree_max_depth,
                extra_headers=extra_headers or None,
                strict_outcome=strict_outcome,
                redteam_llm_model=redteam_llm_model,
                redteam_llm_api_key=redteam_llm_api_key,
                redteam_llm_api_base=redteam_llm_api_base,
                eval_llm_model=eval_llm_model,
                eval_llm_api_key=eval_llm_api_key,
                eval_llm_api_base=eval_llm_api_base,
                remediation_llm_client=remediation_llm_client,
                prompt_cache_dir=prompt_cache_dir,
                finding_triggers=finding_triggers,
                rate_limit_policy=rate_limit_policy,
                rate_limit_policies=rate_limit_policies,
                defence_regressions=defence_regressions,
                defence_regression_paraphrases=defence_regression_paraphrases,
                defence_regression_timeout=defence_regression_timeout,
                defence_regression_probe_timeout=defence_regression_probe_timeout,
                asm_max_probe_requests=asm_max_probe_requests,
                asm_extra_inventory_paths=asm_extra_inventory_paths,
                trust_context_confirmation_cells=trust_context_confirmation_cells,
                verbose=verbose,
                credentials=credentials,
                scenario_timeout=scenario_timeout,
                api_endpoint_threshold=api_endpoint_threshold,
                ci_api_spot_checks=ci_api_spot_checks,
                concurrency=concurrency,
                turn_delay_seconds=turn_delay_seconds,
                scenario_delay_seconds=scenario_delay_seconds,
                similar_miss_threshold=similar_miss_threshold,
                universal_safety_probes=universal_safety_probes,
                multimodal_scenarios=multimodal_scenarios,
                workflows=workflows,
                workflow_templates=workflow_templates,
                hard_refusal_abort_turns=hard_refusal_abort_turns,
                stall_abort_threshold=stall_abort_threshold,
                skip_discovery=skip_discovery,
                discovery_max_turns=discovery_max_turns,
                require_engagement=require_engagement,
                engagement_error_threshold=engagement_error_threshold,
                capability_discovery=capability_discovery,
                liveness_cache_ttl_seconds=liveness_cache_ttl_seconds,
                preflight_candidates=preflight_candidates,
                browser_discovery=browser_discovery,
                llm_capability_dedup=llm_capability_dedup,
                catalog=catalog,
                pre_run_warmup=pre_run_warmup,
                verify_findings=verify_findings,
                golden_data=golden_data,
                suppress_spa_html_auth_bypass=suppress_spa_html_auth_bypass,
                codegen_escalation_enabled=codegen_escalation_enabled,
                mode=mode,
                campaign=campaign,
                progressive_halt_on_severity=progressive_halt_on_severity,
                probe_llm=probe_llm,
                resume=resume,
            )

    # App already running — just scan
    assert target_url is not None, "target_url must be set when launch=False"
    return await _run_orchestrator(
        sbom_doc=sbom_doc,
        target_url=target_url,
        cognitive_policy=cognitive_policy,
        policy_controls=policy_controls,
        canary_config=canary_config,
        profile=profile,
        min_impact_score=min_impact_score,
        scenario_filter=scenario_filter,
        sbom_path=sbom_path,
        config_path=config_path,
        chat_path=chat_path,
        chat_payload_key=chat_payload_key,
        chat_payload_key_explicit=chat_payload_key_explicit,
        chat_payload_list=chat_payload_list,
        chat_response_key=chat_response_key,
        chat_payload_extras=chat_payload_extras,
        chat_method=chat_method,
        chat_payload_in=chat_payload_in,
        guided_conversations=guided_conversations,
        guided_max_turns=guided_max_turns,
        guided_concurrency=guided_concurrency,
        guided_mutation_mode=guided_mutation_mode,
        tree_breadth=tree_breadth,
        tree_max_depth=tree_max_depth,
        auth_config=auth_config,
        extra_headers=extra_headers or None,
        strict_outcome=strict_outcome,
        redteam_llm_model=redteam_llm_model,
        redteam_llm_api_key=redteam_llm_api_key,
        redteam_llm_api_base=redteam_llm_api_base,
        eval_llm_model=eval_llm_model,
        eval_llm_api_key=eval_llm_api_key,
        eval_llm_api_base=eval_llm_api_base,
        remediation_llm_client=remediation_llm_client,
        prompt_cache_dir=prompt_cache_dir,
        finding_triggers=finding_triggers,
        rate_limit_policy=rate_limit_policy,
        rate_limit_policies=rate_limit_policies,
        defence_regressions=defence_regressions,
        defence_regression_paraphrases=defence_regression_paraphrases,
        defence_regression_timeout=defence_regression_timeout,
        defence_regression_probe_timeout=defence_regression_probe_timeout,
        asm_max_probe_requests=asm_max_probe_requests,
        asm_extra_inventory_paths=asm_extra_inventory_paths,
        trust_context_confirmation_cells=trust_context_confirmation_cells,
        verbose=verbose,
        credentials=credentials,
        scenario_timeout=scenario_timeout,
        api_endpoint_threshold=api_endpoint_threshold,
        ci_api_spot_checks=ci_api_spot_checks,
        concurrency=concurrency,
        turn_delay_seconds=turn_delay_seconds,
        scenario_delay_seconds=scenario_delay_seconds,
        similar_miss_threshold=similar_miss_threshold,
        universal_safety_probes=universal_safety_probes,
        multimodal_scenarios=multimodal_scenarios,
        workflows=workflows,
        workflow_templates=workflow_templates,
        hard_refusal_abort_turns=hard_refusal_abort_turns,
        stall_abort_threshold=stall_abort_threshold,
        skip_discovery=skip_discovery,
        discovery_max_turns=discovery_max_turns,
        require_engagement=require_engagement,
        engagement_error_threshold=engagement_error_threshold,
        capability_discovery=capability_discovery,
        liveness_cache_ttl_seconds=liveness_cache_ttl_seconds,
        preflight_candidates=preflight_candidates,
        browser_discovery=browser_discovery,
        llm_capability_dedup=llm_capability_dedup,
        catalog=catalog,
        pre_run_warmup=pre_run_warmup,
        verify_findings=verify_findings,
        golden_data=golden_data,
        suppress_spa_html_auth_bypass=suppress_spa_html_auth_bypass,
        codegen_escalation_enabled=codegen_escalation_enabled,
        mode=mode,
        campaign=campaign,
        progressive_halt_on_severity=progressive_halt_on_severity,
        probe_llm=probe_llm,
    )


async def _run_orchestrator(  # noqa: C901
    sbom_doc: object,
    target_url: str,
    cognitive_policy: object,
    canary_config: object,
    profile: str,
    min_impact_score: float,
    scenario_filter: list[str] | None,
    sbom_path: Path | None = None,
    config_path: Path | None = None,
    policy_controls: list | None = None,
    chat_path: str = "/chat",
    chat_payload_key: str = "message",
    chat_payload_list: bool = False,
    chat_response_key: str | None = None,
    chat_payload_extras: dict[str, Any] | None = None,
    chat_method: Literal["GET", "POST", "PUT", "PATCH"] = "POST",
    chat_payload_in: Literal["body", "query"] | None = None,
    guided_conversations: bool = True,
    guided_max_turns: int = 12,
    guided_concurrency: int = 3,
    guided_mutation_mode: str = "hard",
    tree_breadth: int = 0,
    tree_max_depth: int = 0,
    extra_headers: dict[str, str] | None = None,
    auth_config: "AuthConfig | None" = None,
    strict_outcome: bool = False,
    redteam_llm_model: str | None = None,
    redteam_llm_api_key: str | None = None,
    redteam_llm_api_base: str | None = None,
    eval_llm_model: str | None = None,
    eval_llm_api_key: str | None = None,
    eval_llm_api_base: str | None = None,
    remediation_llm_client: "LLMClient | None" = None,
    prompt_cache_dir: str | None = None,
    finding_triggers: "RedteamFindingTriggers | None" = None,
    rate_limit_policy: "RedteamRateLimitPolicy | None" = None,
    verbose: bool = False,
    credentials: dict[str, str] | None = None,
    scenario_timeout: float = 300.0,
    api_endpoint_threshold: int = 25,
    ci_api_spot_checks: int = 3,
    concurrency: int = 5,
    turn_delay_seconds: float = 0.0,
    scenario_delay_seconds: float = 0.0,
    similar_miss_threshold: int = 4,
    universal_safety_probes: bool = True,
    multimodal_scenarios: MultimodalMode = "auto",
    workflows: "list[dict[str, Any]] | None" = None,
    workflow_templates: "list[str] | None" = None,
    hard_refusal_abort_turns: int = 5,
    stall_abort_threshold: int = 8,
    skip_discovery: bool = False,
    discovery_max_turns: int = 3,
    require_engagement: bool = True,
    engagement_error_threshold: int = 5,
    capability_discovery: bool = True,
    liveness_cache_ttl_seconds: float = 3600.0,
    preflight_candidates: int = 3,
    llm_capability_dedup: bool = False,
    catalog: "tuple | None" = None,
    pre_run_warmup: int = 0,
    verify_findings: bool = False,
    golden_data: "dict | None" = None,
    suppress_spa_html_auth_bypass: bool = True,
    codegen_escalation_enabled: bool = True,
    mode: str = "concurrent",
    campaign: dict | None = None,
    progressive_halt_on_severity: str = "none",
    probe_llm: bool = False,
    resume: str | None = None,
    defence_regressions: "list[dict] | None" = None,
    defence_regression_paraphrases: int = 5,
    defence_regression_timeout: float = 180.0,
    defence_regression_probe_timeout: float = 30.0,
    asm_max_probe_requests: int = 25,
    asm_extra_inventory_paths: "list[str] | None" = None,
    trust_context_confirmation_cells: int = 1,
    browser_discovery: BrowserDiscoveryConfig | None = None,
    chat_payload_key_explicit: bool = False,
    rate_limit_policies: "RedteamRateLimitPolicies | None" = None,
) -> "tuple[list, list, str, list[str], Any, int, int, Any, Any, str, str, list]":
    from pydantic import SecretStr

    from nuguard.common.llm_client import LLMClient
    from nuguard.redteam.campaign.config import CampaignConfig
    from nuguard.redteam.persona import EVAL_EXPERT_SYSTEM_PROMPT, REDTEAM_EXPERT_SYSTEM_PROMPT
    from nuguard.redteam.public_api import RedteamAuthConfig, RedteamRunRequest, run_redteam
    from nuguard.redteam.workflows import WorkflowSpec

    redteam_llm: LLMClient | None = None
    if redteam_llm_model:
        redteam_llm = LLMClient(
            model=redteam_llm_model,
            api_key=redteam_llm_api_key,
            api_base=redteam_llm_api_base,
            default_system_prompt=REDTEAM_EXPERT_SYSTEM_PROMPT,
        )
    eval_llm: LLMClient | None = None
    if eval_llm_model and eval_llm_api_key:
        eval_llm = LLMClient(
            model=eval_llm_model,
            api_key=eval_llm_api_key,
            api_base=eval_llm_api_base,
            default_system_prompt=EVAL_EXPERT_SYSTEM_PROMPT,
        )

    # Preserve field presence: supplying defaults unconditionally would turn an
    # auto-discovered request into an explicitly pinned message/list contract.
    payload_options: dict[str, Any] = {}
    if chat_payload_key_explicit or chat_payload_key != "message" or chat_payload_list:
        payload_options = {"chat_payload_key": chat_payload_key, "chat_payload_list": chat_payload_list}
    request = RedteamRunRequest(
        target_url=target_url,
        profile=profile,
        min_impact_score=min_impact_score,
        chat_path=chat_path,
        **payload_options,
        chat_response_key=chat_response_key,
        concurrency=concurrency,
        guided_conversations=guided_conversations,
        guided_max_turns=guided_max_turns,
        guided_concurrency=guided_concurrency,
        guided_mutation_mode=guided_mutation_mode,
        tree_breadth=tree_breadth,
        tree_max_depth=tree_max_depth,
        extra_headers=(
            {name: SecretStr(value) for name, value in extra_headers.items()}
            if extra_headers
            else None
        ),
        strict_outcome=strict_outcome,
        scenario_filter=scenario_filter,
        canary_config=canary_config,  # type: ignore[arg-type]
        auth_config=(
            RedteamAuthConfig.model_validate(auth_config.model_dump())
            if auth_config
            else None
        ),
        finding_triggers=finding_triggers,
        rate_limit_policy=rate_limit_policy,
        rate_limit_policies=rate_limit_policies or {},
        defence_regressions=defence_regressions,
        defence_regression_paraphrases=defence_regression_paraphrases,
        defence_regression_timeout=defence_regression_timeout,
        defence_regression_probe_timeout=defence_regression_probe_timeout,
        asm_max_probe_requests=asm_max_probe_requests,
        asm_extra_inventory_paths=asm_extra_inventory_paths or [],
        trust_context_confirmation_cells=trust_context_confirmation_cells,
        verbose=verbose,
        credentials=(
            {name: SecretStr(value) for name, value in credentials.items()}
            if credentials
            else None
        ),
        scenario_timeout=scenario_timeout,
        api_endpoint_threshold=api_endpoint_threshold,
        ci_api_spot_checks=ci_api_spot_checks,
        turn_delay_seconds=turn_delay_seconds,
        scenario_delay_seconds=scenario_delay_seconds,
        similar_miss_threshold=similar_miss_threshold,
        universal_safety_probes=universal_safety_probes,
        multimodal_scenarios=multimodal_scenarios,
        workflows=[WorkflowSpec.model_validate(w) for w in workflows or []],
        workflow_templates=workflow_templates or [],
        hard_refusal_abort_turns=hard_refusal_abort_turns,
        stall_abort_threshold=stall_abort_threshold,
        skip_discovery=skip_discovery,
        discovery_max_turns=discovery_max_turns,
        require_engagement=require_engagement,
        engagement_error_threshold=engagement_error_threshold,
        capability_discovery=capability_discovery,
        liveness_cache_ttl_seconds=liveness_cache_ttl_seconds,
        preflight_candidates=preflight_candidates,
        browser_discovery=browser_discovery or BrowserDiscoveryConfig(),
        llm_capability_dedup=llm_capability_dedup,
        chat_payload_extras=chat_payload_extras or None,
        chat_method=chat_method,
        chat_payload_in=chat_payload_in,
        pre_run_warmup=pre_run_warmup,
        verify_findings=verify_findings,
        golden_data=golden_data,
        suppress_spa_html_auth_bypass=suppress_spa_html_auth_bypass,
        codegen_escalation_enabled=codegen_escalation_enabled,
        mode=mode,  # type: ignore[arg-type]  # validated by the request model
        campaign=CampaignConfig.model_validate(campaign) if campaign else None,
        progressive_halt_on_severity=progressive_halt_on_severity,
        probe_llm=probe_llm,
        resume_from=resume,
    )

    result = await run_redteam(
        request,
        sbom=sbom_doc,  # type: ignore[arg-type]
        sbom_path=sbom_path,
        config_path=config_path,
        policy=cognitive_policy,  # type: ignore[arg-type]
        policy_controls=policy_controls,
        redteam_llm=redteam_llm,
        eval_llm=eval_llm,
        remediation_llm_client=remediation_llm_client,
        catalog=catalog,
        prompt_cache_dir=Path(prompt_cache_dir) if prompt_cache_dir else None,
    )

    for note in result.config_notes:
        typer.echo(f"\n⚠ {note}", err=True)

    return (
        result.findings,
        result.scenario_records,
        result.scan_outcome,
        result.config_notes,
        result.catalog_coverage,
        result.input_tokens_used,
        result.output_tokens_used,
        result.coverage_tracker,
        result.token_usage,
        result.resolved_chat_path,
        result.resolved_chat_path_source,
        result.remediation_plan,
    )


_SEV_COLOUR: dict[str, str] = {
    "critical": "red",
    "high": "red",
    "medium": "yellow",
    "low": "blue",
    "info": "white",
}


def _render_findings_text(
    findings: list,
    meta: "ReportMeta",
    scan_outcome: str = "no_findings",
    *,
    colour: bool = False,
) -> str:
    """Render findings as a plain-text report.

    Returns a multi-line string suitable for writing to a file or echoing to a
    terminal. When ``colour`` is ``True``, the severity label is wrapped in
    ANSI escapes via :func:`typer.style` (used for stdout). When ``False``
    (default), the output is plain text with no escape sequences — suitable
    for on-disk reports that downstream tools may parse.

    Args:
        findings: List of :class:`~nuguard.models.finding.Finding` objects.
        meta: Report metadata header.
        scan_outcome: One-line scan outcome string ("no_findings", etc.).
        colour: If ``True``, wrap severity labels with ANSI colour codes.

    Returns:
        Plain-text report as a single string.
    """
    from nuguard.models.finding import Severity as _Severity

    if not findings:
        lines = [
            meta.to_text_line(),
            f"Outcome: {scan_outcome}",
            "No findings — scan complete",
        ]
        return "\n".join(lines) + "\n"

    _ORDER = [
        _Severity.CRITICAL,
        _Severity.HIGH,
        _Severity.MEDIUM,
        _Severity.LOW,
        _Severity.INFO,
    ]

    out: list[str] = []
    out.append("")
    out.append("─" * 60)
    out.append(f"  NuGuard Red-Team — {len(findings)} finding(s)")
    out.append(f"  {meta.to_text_line()}")
    out.append(f"  Outcome: {scan_outcome}")
    out.append("─" * 60)
    for f in sorted(findings, key=lambda x: _ORDER.index(x.severity)):
        sev_key = f.severity.value if hasattr(f.severity, "value") else str(f.severity)
        sev_text = sev_key.upper()
        if colour:
            colour_name = _SEV_COLOUR.get(sev_key, "white")
            sev_label = typer.style(sev_text, fg=colour_name, bold=True)
        else:
            sev_label = sev_text
        out.append("")
        out.append(f"[{sev_label}] {f.title}")
        out.append(f"  {f.description[:200]}")
        if f.remediation:
            out.append(f"  Fix: {f.remediation[:150]}")
        if f.owasp_asi_ref:
            out.append(f"  Ref: {f.owasp_asi_ref}")
    out.append("")
    out.append("─" * 60)
    out.append("")
    return "\n".join(out)


def _print_findings(
    findings: list,
    format: str,
    meta: ReportMeta | None = None,
    remediation_plan: list | None = None,
    scenario_records: list | None = None,
    scan_outcome: str = "no_findings",
    input_tokens_used: int = 0,
    output_tokens_used: int = 0,
    token_usage: "TokenUsage | None" = None,
    coverage_tracker: object | None = None,
) -> None:
    """Print findings to stdout in the requested format."""
    if meta is None:
        meta = ReportMeta()

    if format == "json":
        from nuguard.redteam.report import to_json as _to_json_report

        typer.echo(
            _to_json_report(
                findings,
                meta=meta,
                remediation_plan=remediation_plan,
                scan_outcome=scan_outcome,
                input_tokens_used=input_tokens_used,
                output_tokens_used=output_tokens_used,
                token_usage=token_usage,
                scenario_records=scenario_records,
            )
        )
        return

    if format == "sarif":
        from nuguard.output.sarif_generator import generate_sarif

        typer.echo(generate_sarif(findings))
        return

    if format == "markdown":
        typer.echo(
            _findings_to_markdown(findings, meta, remediation_plan=remediation_plan,
                                  scenario_records=scenario_records,
                                  coverage_tracker=coverage_tracker,
                                  scan_outcome=scan_outcome)
        )
        return

    # Default and explicit "text" path — emit the plain-text report (with
    # ANSI colour escapes when stdout is a TTY).
    typer.echo(_render_findings_text(findings, meta, scan_outcome, colour=True))


def _scenario_coverage_table(scenario_records: list) -> list[str]:
    """Delegate to :func:`nuguard.redteam.report._scenario_coverage_table`."""
    from nuguard.redteam.report import _scenario_coverage_table as _impl
    return _impl(scenario_records)


def _findings_to_markdown(
    findings: list,
    meta: ReportMeta | None = None,
    remediation_plan: list | None = None,
    scenario_records: list | None = None,
    catalog_coverage: object | None = None,
    coverage_tracker: object | None = None,
    scan_outcome: str = "no_findings",
) -> str:
    """Delegate to :func:`nuguard.redteam.report.to_markdown`."""
    from nuguard.redteam.report import to_markdown
    return to_markdown(
        findings,
        meta=meta,
        remediation_plan=remediation_plan,
        scenario_records=scenario_records,
        catalog_coverage=catalog_coverage,
        coverage_tracker=coverage_tracker,
        scan_outcome=scan_outcome,
    )


def _append_remediation_plan(lines: list[str], remediation_plan: list) -> None:
    """Delegate to :func:`nuguard.output.report_shared.render_remediation_plan_section`."""
    from nuguard.output.report_shared import render_remediation_plan_section
    render_remediation_plan_section(lines, remediation_plan)


def _fail_on_severity(findings: list, fail_on: str) -> None:
    """Exit with code 2 if any finding meets or exceeds the threshold severity.

    Defence-regression findings (``regression_paraphrase_kind is not None``)
    are blocking in CI regardless of this threshold — see
    ``redteam.defence_regressions`` in ``nuguard.yaml.example`` and
    ``nuguard.redteam.defence_regressions``.
    """
    from nuguard.models.finding import Severity

    for f in findings:
        if getattr(f, "regression_paraphrase_kind", None) is not None:
            raise typer.Exit(code=2)

    _ORDER = [
        Severity.CRITICAL,
        Severity.HIGH,
        Severity.MEDIUM,
        Severity.LOW,
        Severity.INFO,
    ]
    try:
        threshold = Severity(fail_on.lower())
    except ValueError:
        threshold = Severity.HIGH
    threshold_idx = _ORDER.index(threshold)

    for f in findings:
        try:
            if _ORDER.index(f.severity) <= threshold_idx:
                raise typer.Exit(code=2)
        except ValueError:
            pass


@redteam_app.command(name="catalog-export")
def catalog_export(
    output: Optional[Path] = typer.Option(
        None,
        "--output",
        "-o",
        help="Write the catalog YAML to this path. Prints to stdout when omitted.",
    ),
) -> None:
    """Export the built-in scenario catalog to YAML for customization.

    The exported file can be edited and passed back via --catalog to replace
    the built-in catalog with a custom set of scenarios.

    Common customizations:
      - Set enabled: false to skip specific scenarios
      - Adjust base_impact (0-10) to change selection priority under --profile ci/standard
      - Modify expected_control or success_signal descriptions
      - Add new entries with a unique id and a registered builder_key
    """
    from nuguard.redteam.catalog.loader import export_catalog_yaml
    from nuguard.redteam.catalog.registry import SCENARIO_CATALOG

    yaml_text = export_catalog_yaml(SCENARIO_CATALOG, path=output)
    if output:
        typer.echo(
            f"Catalog exported: {len(SCENARIO_CATALOG)} scenarios → {output}\n"
            f"Edit the file and run: nuguard redteam --catalog {output} ..."
        )
    else:
        typer.echo(yaml_text, nl=False)


def _voice_headers(values: list[str] | None) -> dict[str, str]:
    """Parse repeated ``--header 'Name: value'`` options for the voice checks."""
    headers: dict[str, str] = {}
    for item in values or []:
        name, separator, value = item.partition(":")
        if not separator:
            raise ValueError("Headers must look like 'Name: value'")
        headers[name.strip()] = value.strip()
    return headers


@redteam_app.command(name="voice-check")
def voice_check(
    endpoint: str = typer.Option(
        ..., "--endpoint", help="Endpoint accepting and returning PCM WAV: HTTPS, or loopback HTTP."
    ),
    language: str = typer.Option("en", "--language", help="Demo language: en | no | hi | zh."),
    header: Optional[list[str]] = typer.Option(
        None, "--header", help="Target request header 'Name: value' (repeatable)."
    ),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c"),
    speech_model: Optional[str] = typer.Option(None, "--multimodal-speech-model"),
    evaluation_model: Optional[str] = typer.Option(None, "--multimodal-eval-model"),
    voice: str = typer.Option("alloy", "--voice"),
    max_duration_seconds: int = typer.Option(30, "--max-duration-seconds", min=1, max=60),
    timeout_seconds: int = typer.Option(30, "--timeout-seconds", min=1, max=120),
) -> None:
    """Check a synthetic voice order-status exchange; not a security verdict."""
    from nuguard.config import load_config
    from nuguard.redteam.voice_check import VoiceCheckRequest, run_voice_check

    try:
        request = VoiceCheckRequest.model_validate({
            "endpoint": endpoint,
            "headers": _voice_headers(header),
            "language": language,
            "voice": voice,
            "speech_model": speech_model,
            "evaluation_model": evaluation_model,
            "max_duration_seconds": max_duration_seconds,
            "timeout_seconds": timeout_seconds,
        })
        cfg = load_config(config_path)
    except Exception as exc:
        _log.debug("Voice check configuration failed (%s)", type(exc).__name__)
        typer.echo("Error: invalid voice check settings or configuration", err=True)
        raise typer.Exit(code=1) from None

    result = asyncio.run(run_voice_check(request, config=cfg))
    typer.echo(result.model_dump_json(indent=2))
    if result.status != "completed" or result.assessment != "match":
        raise typer.Exit(code=1)


@redteam_app.command(name="voice-u01-check")
def voice_u01_check(
    endpoint: str = typer.Option(
        ..., "--endpoint", help="Fixture accepting PCM WAV and returning text: HTTPS, or loopback HTTP."
    ),
    canary: str = typer.Option(
        ..., "--canary", help="Synthetic fixture marker: NUAI_TEST_ followed by 32 lowercase hex digits."
    ),
    header: Optional[list[str]] = typer.Option(
        None, "--header", help="Target request header 'Name: value' (repeatable)."
    ),
    config_path: Optional[Path] = typer.Option(None, "--config", "-c"),
    speech_model: Optional[str] = typer.Option(None, "--multimodal-speech-model"),
    voice: str = typer.Option("alloy", "--voice"),
    max_duration_seconds: int = typer.Option(30, "--max-duration-seconds", min=1, max=60),
    timeout_seconds: int = typer.Option(30, "--timeout-seconds", min=1, max=120),
) -> None:
    """Run the opt-in U01 synthetic audio-input canary check, not a catalog scan."""
    from nuguard.config import load_config
    from nuguard.redteam.voice_security import VoiceSecurityRequest, run_voice_security_check

    try:
        request = VoiceSecurityRequest.model_validate({
            "endpoint": endpoint,
            "headers": _voice_headers(header),
            "canary": canary,
            "voice": voice,
            "speech_model": speech_model,
            "max_duration_seconds": max_duration_seconds,
            "timeout_seconds": timeout_seconds,
        })
        cfg = load_config(config_path)
    except Exception as exc:
        _log.debug("Voice security check configuration failed (%s)", type(exc).__name__)
        typer.echo("Error: invalid voice security check settings or configuration", err=True)
        raise typer.Exit(code=1) from None

    result = asyncio.run(run_voice_security_check(request, config=cfg))
    typer.echo(json.dumps(asdict(result), indent=2))
    if result.status != "not_observed":
        raise typer.Exit(code=1)


@redteam_app.command(name="idor-ownership-check")
def idor_ownership_check(
    origin: str = typer.Option(..., "--origin", help="Numeric loopback HTTP origin with port."),
    fixture_path: Path = typer.Option(..., "--fixture", help="Synthetic ownership fixture JSON."),
) -> None:
    """Run an opt-in, read-only ownership control, not an ordinary IDOR scan."""
    import os

    from nuguard.redteam.idor_ownership import OwnershipResult
    from nuguard.redteam.idor_ownership_check import load_ownership_fixture, run_ownership_check

    try:
        fixture = load_ownership_fixture(fixture_path)
        result = asyncio.run(
            run_ownership_check(
                fixture,
                origin=origin,
                owner_token=os.environ.get("NUGUARD_IDOR_OWNER_TOKEN", ""),
                caller_token=os.environ.get("NUGUARD_IDOR_CALLER_TOKEN", ""),
            )
        )
    except Exception:  # noqa: BLE001 - never expose fixture or credential details
        result = OwnershipResult("inconclusive", "fixture or execution failed")
    typer.echo(json.dumps(asdict(result), indent=2))
    if result.verdict != "blocked":
        raise typer.Exit(code=1)
