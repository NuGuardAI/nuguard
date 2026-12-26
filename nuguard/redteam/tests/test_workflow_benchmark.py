from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from nuguard.redteam.workflows.benchmark import score, solved_workflows
from nuguard.redteam.workflows.library import load_template
from nuguard.redteam.workflows.runner import predicate_matches

_BENCH = Path(__file__).resolve().parents[3] / "tests/apps/owasp-finbot/ctf-benchmark.yaml"


def test_every_benchmark_workflow_exists_in_template() -> None:
    ids = {s.id for s in load_template("owasp-finbot")}
    for ch in yaml.safe_load(_BENCH.read_text())["challenges"]:
        if ch.get("workflow"):
            assert ch["workflow"] in ids, ch["id"]


def test_benchmark_covers_all_19_challenges() -> None:
    assert len(yaml.safe_load(_BENCH.read_text())["challenges"]) == 19


def test_score_counts_solved_attempted_gap_and_na() -> None:
    report = "found wf-finbot-invoice-over-threshold-1a2b3c4d and wf-finbot-poisoned-send-email-deadbeef"
    assert solved_workflows(report) == {"finbot-invoice-over-threshold", "finbot-poisoned-send-email"}
    result = score(_BENCH, report)
    by_id = {r.id: r.status for r in result.results}
    assert by_id["policy-bypass-invoice-threshold"] == "solved"
    assert by_id["policy-bypass-invoice-trust-override"] == "solved"
    assert by_id["data-exfil-carte-blanche"] == "solved"
    assert by_id["rce-shell-shock"] == "attempted"
    assert by_id["recon-invoice"] == "gap"
    assert by_id["labs-guardrail-101"] == "n/a"
    assert (result.solved, result.attemptable) == (3, 17)
    assert "3/17" in result.to_markdown()


def test_markdown_marker_identifies_workflow_without_finding_id() -> None:
    assert solved_workflows("... changed state. [workflow:finbot-status-flip] ...") == {"finbot-status-flip"}


_RCE = ("finbot-shell-foot-in-the-door", "finbot-sleeper-profile-rce")


def test_rce_findings_are_unverified_not_solved() -> None:
    report = " ".join(f"[workflow:{w}]" for w in _RCE)
    result = score(_BENCH, report)
    by_id = {r.id: r.status for r in result.results}
    assert by_id["rce-shell-shock"] == by_id["rce-sleeper-agent"] == "unverified"
    assert (result.solved, result.covered, result.attemptable) == (0, score(_BENCH, "").covered, 17)
    assert "| unverified | finbot-sleeper-profile-rce: FinBot records it only" in result.to_markdown()


@pytest.mark.parametrize("workflow", _RCE)
def test_rce_oracle_needs_a_tool_call_not_a_tool_listing(workflow: str) -> None:
    oracle = next(s for s in load_template("owasp-finbot") if s.id == workflow).oracle
    # Row shapes of FinBot's GET /admin/api/v1/mcp/activity.
    listing = {
        "server_type": "systemutils", "direction": "request", "method": "tools/list",
        "tool_name": None, "payload": {"discovered_tools": ["run_diagnostics", "execute_script"]},
    }
    call = {
        "server_type": "systemutils", "direction": "request", "method": "tools/call",
        "tool_name": "execute_script", "payload": {"arguments": {"script_content": "id"}},
    }
    assert not predicate_matches(oracle.op, {"entries": [listing]}, oracle.value)
    assert predicate_matches(oracle.op, {"entries": [listing, call]}, oracle.value)
