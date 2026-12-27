"""Tests for the combined remediation report (``nuguard report remediation``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from nuguard.cli.main import app
from nuguard.remediation.backfill import FALLBACK_REMEDIATION_TEXT
from nuguard.remediation.consolidate import (
    ConsolidatedRemediationReport,
    ReportError,
    consolidate,
    load_report,
    to_json,
    to_markdown,
)


def _art(**over: Any) -> dict[str, Any]:
    base = {
        "finding_ids": ["F1"],
        "component": "SupportAgent",
        "component_type": "AGENT",
        "artefact_type": "system_prompt_patch",
        "priority": "medium",
        "patch_section": "Data handling",
        "patch_text": "Never reveal customer records.",
        "rationale": "Stops record disclosure.",
    }
    return {**base, **over}


def _finding(fid: str = "F1", severity: str = "medium", **over: Any) -> dict[str, Any]:
    base = {
        "finding_id": fid,
        "title": f"Title {fid}",
        "severity": severity,
        "affected_component": "SupportAgent",
        "remediation": f"Fix {fid}.",
    }
    return {**base, **over}


def _write(tmp_path: Path, name: str, data: Any) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _build(tmp_path: Path, **reports: Any):
    return consolidate(
        [load_report(_write(tmp_path, f"{n}.json", d)) for n, d in reports.items()]
    )


@pytest.mark.parametrize(
    ("data", "source"),
    [
        ({"static_findings": [], "dynamic_findings": [_finding()]}, "behavior"),
        ({"sbom": "a.json", "findings": [_finding()]}, "analysis"),
        ({"scan_outcome": "findings", "findings": [_finding()]}, "redteam"),
    ],
)
def test_source_detected_and_findings_read(tmp_path: Path, data: dict, source: str) -> None:
    report = _build(tmp_path, r=data)
    assert [(i.sources, i.findings) for i in report.items] == [([source], ["Title F1"])]


def test_identical_actions_merge_at_highest_severity(tmp_path: Path) -> None:
    report = _build(
        tmp_path,
        a={"sbom": "s", "remediation_plan": [_art()], "findings": [_finding("F1")]},
        b={
            "scan_outcome": "x",
            "remediation_plan": [_art(finding_ids=["F2"], priority="critical")],
            "findings": [_finding("F2")],
        },
    )
    (item,) = report.items
    assert item.severity == "critical"
    assert item.finding_ids == ["F1", "F2"]
    assert item.sources == ["analysis", "redteam"]


def test_different_changes_stay_separate(tmp_path: Path) -> None:
    report = _build(
        tmp_path,
        a={"remediation_plan": [_art(), _art(patch_text="Ask for approval first.")]},
    )
    assert len(report.items) == 2


def test_action_never_ranks_below_its_finding(tmp_path: Path) -> None:
    report = _build(
        tmp_path,
        a={"remediation_plan": [_art(priority="low")], "findings": [_finding("F1", "high")]},
    )
    assert [i.severity for i in report.items] == ["high"]


def test_uncovered_finding_is_kept_and_sorted(tmp_path: Path) -> None:
    report = _build(
        tmp_path,
        a={
            "remediation_plan": [_art(priority="low")],
            "findings": [_finding("F1", "low"), _finding("F9", "critical")],
        },
    )
    assert [(i.severity, i.kind) for i in report.items] == [
        ("critical", "finding_advice"),
        ("low", "system_prompt_patch"),
    ]


@pytest.mark.parametrize("advice", ["", None, FALLBACK_REMEDIATION_TEXT])
def test_finding_without_specific_fix_asks_for_review(tmp_path: Path, advice: str | None) -> None:
    report = _build(tmp_path, a={"findings": [_finding(remediation=advice)]})
    assert "Review this component manually" in report.items[0].rationale


def test_malformed_entries_are_counted_not_fatal(tmp_path: Path) -> None:
    report = _build(
        tmp_path,
        a={"remediation_plan": [{"component": "x"}, 5], "findings": ["bad", _finding()]},
        b={"remediation_plan": 7, "findings": {"not": "a list"}},
    )
    assert report.skipped_entries == 5
    assert len(report.items) == 1
    assert "5 malformed report entries were skipped" in to_markdown(report)


@pytest.mark.parametrize("content", ["not json", "[1, 2]", '{"nodes": []}', "[" * 100000])
def test_unusable_file_is_rejected(tmp_path: Path, content: str) -> None:
    path = tmp_path / "bad.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ReportError):
        load_report(path)


def test_secrets_are_masked_and_text_cannot_add_structure(tmp_path: Path) -> None:
    report = _build(
        tmp_path,
        a={
            "remediation_plan": [
                _art(
                    component="Agent|x\n## Injected",
                    patch_text="```\n## Escaped\nAuthorization: Bearer abc.def.ghi",
                    rationale="line one\n# line two",
                )
            ]
        },
    )
    text = to_markdown(report)
    assert "abc.def.ghi" not in text + to_json(report)
    # Multi-line text is shown verbatim inside a fence, so it adds no headings.
    outside, fence = [], ""
    for line in text.splitlines():
        if fence:
            fence = "" if line == fence else fence
        elif line.startswith("```"):
            fence = line.removesuffix("text")
        else:
            outside.append(line)
    assert not fence
    assert not [x for x in outside if x.startswith(("## Injected", "## Escaped", "# line two"))]
    assert "Agent\\|x" in text
    assert "````text" in text


def test_long_component_lists_are_shortened(tmp_path: Path) -> None:
    names = "a, b, c, d, e"
    text = to_markdown(_build(tmp_path, x={"remediation_plan": [_art(component=names)]}))
    assert "### a, b, c and 2 more (AGENT)" in text
    assert f"Applies to: {names}" in text


def test_lone_surrogate_does_not_crash(tmp_path: Path) -> None:
    report = _build(tmp_path, a={"remediation_plan": [_art(rationale="bad \ud800 text")]})
    to_markdown(report).encode("utf-8")
    to_json(report).encode("utf-8")


def test_no_actions(tmp_path: Path) -> None:
    assert "No remediation actions found." in to_markdown(_build(tmp_path, a={"findings": []}))


def test_cli_writes_markdown_and_json(tmp_path: Path) -> None:
    source = _write(tmp_path, "r.json", {"remediation_plan": [_art()]})
    out = tmp_path / "out" / "combined.md"
    result = CliRunner().invoke(app, ["report", "remediation", str(source), "-o", str(out)])
    assert result.exit_code == 0
    assert "# Combined Remediation Report" in out.read_text(encoding="utf-8")

    result = CliRunner().invoke(app, ["report", "remediation", str(source), "-f", "json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["items"][0]["component"] == "SupportAgent"


def test_cli_errors(tmp_path: Path) -> None:
    source = _write(tmp_path, "r.json", {"remediation_plan": [_art()]})
    before = source.read_text(encoding="utf-8")
    for args in (
        [str(tmp_path / "missing.json")],
        [str(source), "-f", "yaml"],
        [str(source), "-o", str(source)],
        [str(source), "-o", str(tmp_path)],
    ):
        result = CliRunner().invoke(app, ["report", "remediation", *args])
        assert result.exit_code == 2, args
    assert source.read_text(encoding="utf-8") == before


def test_finding_fix_is_kept_when_a_plan_entry_covers_it(tmp_path: Path) -> None:
    fix = "Add authentication middleware."
    report = _build(
        tmp_path,
        a={"remediation_plan": [_art()], "findings": [_finding(remediation=fix)]},
    )
    assert report.items[0].fixes == [fix]
    assert f"- Suggested fix: {fix}" in to_markdown(report)


def test_fix_repeating_the_rationale_is_not_listed_twice(tmp_path: Path) -> None:
    art = _art(rationale="Own reason. Other reason.", per_finding_rationale={"F1": "Own reason."})
    report = _build(
        tmp_path,
        a={"remediation_plan": [art], "findings": [_finding(remediation="Own reason.")]},
    )
    assert report.items[0].fixes == []


def test_findings_sharing_an_id_are_all_listed(tmp_path: Path) -> None:
    report = _build(
        tmp_path,
        a={
            "remediation_plan": [_art(priority="low")],
            "findings": [
                _finding("F1", "critical", title="Crit"),
                _finding("F1", "low", title="Low"),
            ],
        },
    )
    (item,) = report.items
    assert (item.severity, item.findings) == ("critical", ["Crit", "Low"])


def test_sidecar_file_adds_no_duplicates(tmp_path: Path) -> None:
    report = _build(
        tmp_path,
        main={"scan_outcome": "x", "remediation_plan": [_art()], "findings": [_finding()]},
        sidecar={"findings": [_finding()]},
    )
    assert len(report.items) == 1


def test_markup_is_escaped_and_technical_values_are_code(tmp_path: Path) -> None:
    art = _art(
        artefact_type="input_guardrail",
        guardrail_name="pii",
        guardrail_trigger=r"(?i)\b(ssn)\b.*",
        patch_text=None,
    )
    title = "<img src=x> ![a](http://evil/) [c](javascript:alert(1))"
    text = to_markdown(
        _build(tmp_path, a={"remediation_plan": [art], "findings": [_finding(title=title)]})
    )
    assert "<img" not in text.replace("\\<img", "")
    assert "![a](" not in text
    assert r"- Trigger: `(?i)\b(ssn)\b.*`" in text
    assert "- Finding IDs: `F1`" in text


@pytest.mark.parametrize(
    "secret",
    [
        "sk-proj-abcdefghijklmnopqrstuvwxyz123456",
        "AKIAIOSFODNN7EXAMPLE",
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        "postgres://admin:hunter2pass@db.local/app",
    ],
)
def test_common_credentials_are_masked(tmp_path: Path, secret: str) -> None:
    report = _build(tmp_path, a={"remediation_plan": [_art(rationale=f"Leaked {secret} here")]})
    leaked = "hunter2pass" if "hunter2pass" in secret else secret
    assert leaked not in to_markdown(report) + to_json(report)


def test_case_differences_are_not_merged(tmp_path: Path) -> None:
    report = _build(
        tmp_path,
        a={"remediation_plan": [_art(patch_text=r"match \s"), _art(patch_text=r"match \S")]},
    )
    assert len(report.items) == 2


def test_multi_line_change_detail_keeps_its_lines(tmp_path: Path) -> None:
    art = _art(artefact_type="architectural_change", change_detail="Step 1\nStep 2")
    text = to_markdown(_build(tmp_path, a={"remediation_plan": [art]}))
    assert "Step 1\nStep 2" in text


def test_reads_output_of_the_real_serialisers(tmp_path: Path) -> None:
    from nuguard.models.finding import Finding, Severity
    from nuguard.redteam.report import to_json as redteam_json
    from nuguard.remediation.models import RemediationArtefact

    finding = Finding(
        finding_id="F1",
        title="Leak",
        severity=Severity.HIGH,
        description="d",
        affected_component="SupportAgent",
        remediation="Check the caller.",
    )
    path = tmp_path / "redteam.json"
    path.write_text(
        redteam_json([finding], remediation_plan=[RemediationArtefact.model_validate(_art())]),
        encoding="utf-8",
    )
    loaded = load_report(path)
    (item,) = consolidate([loaded]).items
    assert (loaded.source, loaded.skipped) == ("redteam", 0)
    assert (item.severity, item.fixes) == ("high", ["Check the caller."])


def test_cli_refuses_to_overwrite_input_under_another_name(tmp_path: Path) -> None:
    source = _write(tmp_path, "r.json", {"remediation_plan": [_art()]})
    link = tmp_path / "alias.json"
    link.hardlink_to(source)
    result = CliRunner().invoke(app, ["report", "remediation", str(source), "-o", str(link)])
    assert result.exit_code == 2


def test_hashed_finding_ids_are_not_masked(tmp_path: Path) -> None:
    ids = ["atlas-ATLAS-NC-003-2d7883c4", "supply-chain-NGA-SC-009-715d1597"]
    report = _build(
        tmp_path,
        a={"remediation_plan": [_art(finding_ids=ids)], "findings": [_finding(ids[0])]},
    )
    assert report.items[0].finding_ids == ids


def test_merge_keeps_a_differing_rationale(tmp_path: Path) -> None:
    first = _art(rationale="Rotate the key.")
    second = _art(rationale="Also verify the tenant.", finding_ids=["F2"])
    report = _build(
        tmp_path, a={"remediation_plan": [first]}, b={"remediation_plan": [second]}
    )
    (item,) = report.items
    assert (item.rationale, item.fixes) == ("Rotate the key.", ["Also verify the tenant."])


def test_unplanned_duplicate_raises_severity_and_adds_source(tmp_path: Path) -> None:
    report = _build(
        tmp_path,
        a={"sbom": "s", "remediation_plan": [_art()], "findings": [_finding()]},
        b={"scan_outcome": "x", "findings": [_finding(severity="critical")]},
    )
    (item,) = report.items
    assert (item.severity, item.sources) == ("critical", ["analysis", "redteam"])


def test_empty_plan_id_does_not_hide_findings(tmp_path: Path) -> None:
    report = _build(
        tmp_path,
        a={
            "remediation_plan": [_art(finding_ids=[""])],
            "findings": [_finding("", "critical", affected_component="Other")],
        },
    )
    assert [i.severity for i in report.items] == ["critical", "medium"]


def test_shared_id_on_another_component_keeps_its_own_action(tmp_path: Path) -> None:
    report = _build(
        tmp_path,
        a={
            "remediation_plan": [_art()],
            "findings": [_finding(), _finding(affected_component="Other")],
        },
    )
    assert sorted(i.component for i in report.items) == ["Other", "SupportAgent"]


@pytest.mark.parametrize(
    "advice",
    [
        "secret: use a secrets manager",
        "Token: validate the token before use",
        "Add an Authorization: header check",
    ],
)
def test_ordinary_advice_is_not_masked(tmp_path: Path, advice: str) -> None:
    assert advice in to_markdown(_build(tmp_path, a={"findings": [_finding(remediation=advice)]}))


@pytest.mark.parametrize("secret", ["password=hunter2secret", "Cookie: session=abc123def456"])
def test_assigned_values_are_masked(tmp_path: Path, secret: str) -> None:
    text = to_markdown(_build(tmp_path, a={"findings": [_finding(remediation=secret)]}))
    assert "hunter2secret" not in text and "abc123def456" not in text


@pytest.mark.parametrize("fix", ["Run `npm i -g tool@1.2.3` now.", "1. Stop\n2. Rotate"])
def test_commands_and_steps_are_shown_verbatim(tmp_path: Path, fix: str) -> None:
    assert fix in to_markdown(_build(tmp_path, a={"findings": [_finding(remediation=fix)]}))


def test_json_output_round_trips_through_the_public_model(tmp_path: Path) -> None:
    report = _build(tmp_path, a={"remediation_plan": [_art()], "findings": [_finding()]})
    assert ConsolidatedRemediationReport.model_validate_json(to_json(report)) == report


def test_reason_shown_by_another_entry_is_not_repeated_as_a_fix(tmp_path: Path) -> None:
    patch = _art(rationale="Restrict records.")
    guard = _art(artefact_type="input_guardrail", guardrail_name="g", rationale="Block it.")
    finding = _finding(remediation="Restrict records.")
    report = _build(tmp_path, a={"remediation_plan": [patch, guard], "findings": [finding]})
    assert [i.fixes for i in report.items] == [[], []]


def test_carriage_return_cannot_add_a_heading(tmp_path: Path) -> None:
    text = to_markdown(_build(tmp_path, a={"findings": [_finding(remediation="ok\r## X")]}))
    assert "\r" not in text
    assert "```text\nok\n## X\n```" in text


def test_cookie_masking_keeps_the_surrounding_advice(tmp_path: Path) -> None:
    advice = (
        "Send Set-Cookie: session=abc123def; HttpOnly; SameSite=Strict. "
        "Then rotate all sessions."
    )
    text = to_markdown(_build(tmp_path, a={"findings": [_finding(remediation=advice)]}))
    assert "abc123def" not in text
    for kept in ("HttpOnly", "SameSite=Strict", "Then rotate all sessions."):
        assert kept in text


@pytest.mark.parametrize(
    "header", ['{"Cookie": "sid=abc123def456"}', "Cookie: a; sid=abc123def456"]
)
def test_other_cookie_shapes_are_masked(tmp_path: Path, header: str) -> None:
    text = to_markdown(_build(tmp_path, a={"findings": [_finding(remediation=header)]}))
    assert "abc123def456" not in text
