"""Regression coverage for customer-facing report metadata boundaries (#771)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from nuguard.behavior.models import BehaviorAnalysisResult, BehaviorRunResult, IntentProfile
from nuguard.behavior.report import to_json as behavior_json
from nuguard.behavior.report import to_markdown as behavior_markdown
from nuguard.cli.report_meta import ReportMeta
from nuguard.output.customer_report import customer_view, sanitize_text
from nuguard.output.public_api import BehaviorReportRenderRequest, render_behavior_report
from nuguard.pentest.models import PentestReport, ReportFormat
from nuguard.pentest.reporting import render_report
from nuguard.redteam.report import to_json as redteam_json
from nuguard.redteam.report import to_markdown as redteam_markdown


def test_metadata_contract_keeps_correlation_without_llm_provenance():
    meta = ReportMeta(
        run_id="run-771",
        llm_models=["internal-evaluator-771"],
        target_url="https://example.test",
        target_endpoint="/chat",
        endpoint_discovery_notes=["api_key=DO_NOT_LEAK_771"],
        finding_triggers={"internal": True},
    )

    # Internal metadata remains available to existing API consumers.
    assert meta.to_dict()["run_id"] == "run-771"

    # Customer projection excludes internal identities and provenance.
    public = customer_view(meta.to_dict())
    assert public["run_id"] == "run-771"

    serialized = json.dumps(public)
    assert "internal-evaluator-771" not in serialized
    assert "DO_NOT_LEAK_771" not in serialized
    assert "finding_triggers" not in public
    assert "endpoint_discovery_notes" not in public


def test_redteam_json_preserves_finding_evidence_and_run_id():
    finding = SimpleNamespace(
        model_dump=lambda: {
            "finding_id": "RT-771",
            "severity": "high",
            "title": "Fixture",
            "description": "Evidence: token=DO_NOT_LEAK_771",
            "evidence_quote": "Authorization: Bearer SECRETEXAMPLE000000",
        }
    )
    result = json.loads(redteam_json([finding], ReportMeta(run_id="run-771")))
    assert result["_meta"]["run_id"] == "run-771"
    assert result["findings"][0]["finding_id"] == "RT-771"
    assert "DO_NOT_LEAK_771" not in json.dumps(result)
    assert "SECRETEXAMPLE000000" not in json.dumps(result)
    assert "token_usage" not in result


def test_behavior_json_suppresses_internal_fields_even_in_verbose_mode():
    result = BehaviorAnalysisResult(
        intent=IntentProfile(app_purpose="Fixture"),
        static_findings=[
            {
                "finding_id": "BF-771",
                "severity": "high",
                "title": "Fixture",
                "evidence": "proof",
                "effective_config": "private config",
            }
        ],
        run_profile={"behavior_engine_version": "private-771", "llm_model": "private-model"},
        config_notes=["Authorization: Bearer SECRETEXAMPLE000000"],
    )
    for verbose in (False, True):
        value = json.loads(behavior_json(result, meta=ReportMeta(verbose=verbose)))
        assert value["static_findings"][0]["finding_id"] == "BF-771"
        assert value["static_findings"][0]["evidence"] == "proof"
        assert value["run_profile"] == {}
        assert "token_usage" not in value
        assert len(value["config_notes"]) == 1
        assert "effective_config" not in value["static_findings"][0]
        assert "SECRETEXAMPLE000000" not in json.dumps(value)
        if not verbose:
            assert "diagnostics" not in value
    markdown = behavior_markdown(result, meta=ReportMeta())
    assert "private-771" not in markdown
    assert "private-model" not in markdown


def test_public_behavior_run_json_is_not_a_full_model_dump():
    result = BehaviorRunResult(
        run_id="run-771",
        findings=[{"finding_id": "F-771", "evidence": "proof"}],
        config_notes=["token=DO_NOT_LEAK_771"],
        coverage_mapping_diagnostics={"engine_version": "secret"},
        effective_endpoint="/internal",
    )
    response = asyncio.run(
        render_behavior_report(
            BehaviorReportRenderRequest(run_id="run-771"),
            run_result=result,
        )
    )
    assert response.json_summary is not None
    assert response.json_summary["run_id"] == "run-771"
    assert response.json_summary["findings"][0]["finding_id"] == "F-771"
    assert response.json_summary["config_notes"] == ["token=[REDACTED]"]
    for key in (
        "effective_endpoint",
        "coverage_mapping_diagnostics",
        "input_tokens_used",
        "output_tokens_used",
    ):
        assert key not in response.json_summary


def test_pentest_customer_json_suppresses_engine_identifiers():
    report = PentestReport(
        engine="internal-engine-771",
        engine_version="private-version-771",
        profile="standard",
        started_at="2026-01-01",
        finished_at="2026-01-02",
        duration_seconds=1,
        targets=("https://example.test",),
        scan_id="scan-771",
        llm_models=("private-model-771",),
    )
    serialized = render_report(report, ReportFormat.JSON)
    data = json.loads(serialized)
    assert data["scan_id"] == "scan-771"
    assert "engine" not in data
    assert "engine_version" not in data
    assert "llm_models" not in data
    assert "internal-engine-771" not in serialized
    assert "private-model-771" not in render_report(report, ReportFormat.MARKDOWN)
    assert "private-version-771" not in render_report(report, ReportFormat.TEXT)
    assert "engineVersion" not in render_report(report, ReportFormat.SARIF)


def test_explicit_verbose_diagnostics_are_redacted():
    details = {
        "diagnostics": {
            "scenario_traces": [
                {
                    "response": "Authorization: Bearer SECRETEXAMPLE000000",
                    "finding_id": "F-771",
                    "password": "nope",
                }
            ],
        }
    }
    assert customer_view(details) == {}
    verbose = customer_view(details, diagnostics=True)
    assert verbose["diagnostics"]["scenario_traces"][0]["finding_id"] == "F-771"
    assert verbose["diagnostics"]["scenario_traces"][0]["password"] == "[REDACTED]"
    assert "nope" not in json.dumps(verbose)
    assert "SECRETEXAMPLE000000" not in json.dumps(verbose)
    assert sanitize_text("https://example.test/?api_key=NEVERLEAK") == (
        "https://example.test/?api_key=[REDACTED]"
    )


def test_customer_run_profile_preserves_e2e_execution_counts():
    payload = {
        "run_id": "run-771",
        "run_profile": {
            "scenarios_planned": 12,
            "scenarios_executed": 10,
            "scenarios_skipped": 2,
            "behavior_engine_version": "internal-version",
            "llm_model": "internal-evaluator",
            "effective_config": "private-config",
        },
    }

    for verbose in (False, True):
        projected = customer_view(payload, diagnostics=verbose)

        assert projected["run_id"] == "run-771"
        assert projected["run_profile"] == {
            "scenarios_planned": 12,
            "scenarios_executed": 10,
            "scenarios_skipped": 2,
        }
        assert projected["run_profile"]["scenarios_executed"] > 0
        assert "internal-evaluator" not in json.dumps(projected)
        assert "private-config" not in json.dumps(projected)

    # Serialization must not mutate the internal execution model.
    assert payload["run_profile"]["llm_model"] == "internal-evaluator"


def _identity_meta(*, verbose: bool) -> ReportMeta:
    return ReportMeta(
        run_id="run-771",
        llm_models=["internal-evaluator-771"],
        target_url="https://example.test",
        target_endpoint="/chat",
        effective_endpoint="/api/agent-771",
        target_endpoint_source="probe-771",
        endpoint_discovery_notes=["note-771"],
        verbose=verbose,
    )


def test_customer_markdown_headers_omit_llm_and_endpoint_provenance():
    result = BehaviorAnalysisResult(intent=IntentProfile(app_purpose="Fixture"))

    for verbose in (False, True):
        meta = _identity_meta(verbose=verbose)
        for md in (behavior_markdown(result, meta=meta), redteam_markdown([], meta=meta)):
            assert "**Generated:**" in md
            assert "**Target:** `https://example.test/api/agent-771`" in md
            for leaked in (
                "internal-evaluator-771",
                "**LLM:**",
                "**Effective Endpoint:**",
                "probe-771",
                "note-771",
            ):
                assert leaked not in md


def test_report_meta_default_markdown_lines_keep_internal_identity():
    meta = _identity_meta(verbose=False)

    internal = "\n".join(meta.to_markdown_lines())
    assert "**LLM:** internal-evaluator-771" in internal
    assert "**Effective Endpoint:** `/api/agent-771` (source: probe-771)" in internal
    assert "**Endpoint Note:** note-771" in internal

    public = "\n".join(meta.to_markdown_lines(include_identity=False))
    assert "**Generated:**" in public
    assert "**Target:**" in public
    assert "internal-evaluator-771" not in public
    assert "**Effective Endpoint:**" not in public
    assert "note-771" not in public


def test_behavior_comparability_warning_reads_sensibly_when_counts_match():
    result = BehaviorAnalysisResult(
        intent=IntentProfile(app_purpose="Fixture"),
        run_profile={"behavior_engine_version": "v2", "scenarios_executed": 7},
    )
    meta = ReportMeta(
        previous_run_profile={"behavior_engine_version": "v1", "scenarios_executed": 7}
    )

    md = behavior_markdown(result, meta=meta)

    warning = next(line for line in md.splitlines() if "Comparability warning" in line)
    assert "scenario count unchanged at 7" in warning
    assert "changed from 7 to 7" not in warning
    assert "v1" not in warning
    assert "v2" not in warning
