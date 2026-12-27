"""Merge the remediation advice of several NuGuard JSON reports into one.

``nuguard analyze``, ``behavior`` and ``redteam`` each embed their own
``remediation_plan`` in their JSON report. This module reads any number of
those files and produces one list ordered by severity, then component, with
enough detail to hand to a developer or a coding agent. It only reads reports:
no scan is run and no LLM is called.

Example::

    report = consolidate([load_report(Path("redteam.json"))])
    print(to_markdown(report))
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from nuguard.remediation.backfill import FALLBACK_REMEDIATION_TEXT
from nuguard.remediation.models import RemediationArtefact
from nuguard.sbom.redaction import redact_secrets

SEVERITIES = ("critical", "high", "medium", "low", "info", "unrated")
_FINDING_KEYS = ("findings", "static_findings", "dynamic_findings")
_MAX_NAMES = 3
# A cookie header and its ``;``-separated pairs; prose after them is not matched.
_COOKIE_PAIR = r"""[\w.-]+(?:=[^\s;,"']*)?"""
_COOKIE_HEADER = re.compile(
    rf"""(?i)(\b(?:set-)?cookie["']?[ \t]*:[ \t]*["']?)({_COOKIE_PAIR}(?:;[ \t]*{_COOKIE_PAIR})*)"""
)
_COOKIE_VALUE = re.compile(r"""([\w.-]+)=([^\s;,"']+)""")
_COOKIE_ATTRIBUTES = frozenset({"path", "domain", "expires", "max-age", "samesite"})
_CODE_DETAILS = frozenset(
    {"Location", "Guardrail", "Trigger", "Privilege node", "Remove CALLS edge"}
)


class ReportError(ValueError):
    """A file that cannot be read as a NuGuard JSON report."""


class LoadedReport(BaseModel):
    """The parts of one JSON report that carry remediation advice."""

    name: str
    source: str
    artefacts: list[RemediationArtefact] = Field(default_factory=list)
    findings: list[dict[str, Any]] = Field(default_factory=list)
    skipped: int = 0


class RemediationItem(BaseModel):
    """One action in the combined report."""

    severity: str
    component: str
    component_type: str = ""
    kind: str
    title: str
    details: dict[str, str] = Field(default_factory=dict)
    patch_text: str | None = None
    rationale: str = ""
    fixes: list[str] = Field(default_factory=list)
    """The linked findings' own advice, where it says more than ``rationale``."""
    finding_ids: list[str] = Field(default_factory=list)
    findings: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)


class ConsolidatedRemediationReport(BaseModel):
    """Remediation actions from every input, most severe first."""

    inputs: list[str] = Field(default_factory=list)
    items: list[RemediationItem] = Field(default_factory=list)
    skipped_entries: int = 0


def _source_of(data: dict[str, Any]) -> str:
    if "static_findings" in data or "dynamic_findings" in data:
        return "behavior"
    if "by_component" in data or "sbom" in data:
        return "analysis"
    if "scan_outcome" in data:
        return "redteam"
    return "unknown"


def load_report(path: Path) -> LoadedReport:
    """Read one JSON report.

    Entries that are not well formed are counted in ``skipped`` rather than
    failing the whole report.

    Raises:
        ReportError: the file is unreadable, is not JSON, or has neither a
            remediation plan nor findings.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        # Lone surrogates from "\\udXXX" escapes cannot be written out again.
        encoded = json.dumps(data, ensure_ascii=False).encode("utf-8", "replace")
        data = json.loads(encoded)
    except (OSError, ValueError, RecursionError) as exc:
        raise ReportError(f"{path}: not a readable JSON report ({type(exc).__name__})") from exc
    if not isinstance(data, dict) or not ({"remediation_plan", *_FINDING_KEYS} & data.keys()):
        raise ReportError(
            f"{path}: no remediation_plan or findings; pass a JSON report from "
            "nuguard analyze, behavior or redteam"
        )

    loaded = LoadedReport(name=path.name, source=_source_of(data))
    def entries(key: str) -> list[Any]:
        value = data.get(key) or []
        if isinstance(value, list):
            return value
        loaded.skipped += 1
        return []

    for entry in entries("remediation_plan"):
        try:
            loaded.artefacts.append(RemediationArtefact.model_validate(entry))
        except ValidationError:
            loaded.skipped += 1
    for key in _FINDING_KEYS:
        for entry in entries(key):
            if isinstance(entry, dict):
                loaded.findings.append(entry)
            else:
                loaded.skipped += 1
    return loaded


def _severity(value: Any) -> str:
    text = str(value or "").lower()
    return text if text in SEVERITIES else "unrated"


def _mask_cookie(header: re.Match[str]) -> str:
    """Mask cookie values, keeping names and attributes such as ``SameSite``."""

    def mask(pair: re.Match[str]) -> str:
        if pair.group(1).lower() in _COOKIE_ATTRIBUTES:
            return pair.group(0)
        return f"{pair.group(1)}=<redacted>"

    return header.group(1) + _COOKIE_VALUE.sub(mask, header.group(2))


def _masked(value: Any) -> str:
    """*value* as text with recognised credential shapes masked.

    ``sanitize_text`` is deliberately not used: it masks the word after any
    ``token:`` or ``secret:``, which corrupts advice such as "secret: use a
    secrets manager".
    """
    # A lone carriage return is a line break in Markdown, so normalise it.
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    return _COOKIE_HEADER.sub(_mask_cookie, redact_secrets(text))


def _one_line(value: Any) -> str:
    """Masked text with newlines folded, so it cannot add headings."""
    return " ".join(_masked(value).split())


def _identifier(value: Any) -> str:
    """A finding ID on one line. Never masked: hashed IDs look like secrets."""
    return " ".join(str(value or "").split())


def _advice(finding: dict[str, Any]) -> str:
    """The finding's own fix text, or ``""`` if it has none worth showing."""
    text = _masked(finding.get("remediation")).strip()
    return "" if text == FALLBACK_REMEDIATION_TEXT else text


def _from_artefact(art: RemediationArtefact, source: str) -> RemediationItem:
    kind = art.artefact_type.value
    title = art.change_description or art.guardrail_name or art.patch_section or kind
    edge = " -> ".join(art.edge_to_remove) if art.edge_to_remove else ""
    details = {
        "Location": art.patch_location,
        "Prompt section": art.patch_section,
        "Guardrail": art.guardrail_name,
        "Guardrail type": art.guardrail_type,
        "Trigger": art.guardrail_trigger,
        "Action": art.guardrail_action,
        "Message to user": art.guardrail_message,
        "Privilege scope": art.privilege_scope,
        "Privilege node": art.privilege_node,
        "Add authentication": "yes" if art.requires_auth else "",
        "Require human approval": "yes" if art.requires_hitl else "",
        "Remove CALLS edge": edge,
        "Change": art.change_detail,
    }
    if art.runtime is not None:
        details["Implementation"] = art.runtime.implementation
        details["Verification"] = "; ".join(art.runtime.verification)
        details["Note"] = "Advisory only; no change has been applied."
    return RemediationItem(
        severity=_severity(art.priority),
        component=_one_line(art.component) or "unknown",
        component_type=_one_line(art.component_type),
        kind=kind,
        title=_one_line(title),
        details={k: _masked(v).strip() for k, v in details.items() if v},
        patch_text=_masked(art.patch_text) if art.patch_text else None,
        rationale=_masked(art.rationale).strip(),
        finding_ids=[_identifier(i) for i in art.finding_ids if i],
        sources=[source],
    )


def _from_finding(finding: dict[str, Any], source: str) -> RemediationItem:
    """An action for a finding that no plan entry covers, so none is lost."""
    title = _one_line(finding.get("title") or finding.get("finding_id")) or "Finding"
    finding_id = _identifier(finding.get("finding_id"))
    return RemediationItem(
        severity=_severity(finding.get("severity")),
        component=_one_line(finding.get("affected_component")) or "unknown",
        kind="finding_advice",
        title=title,
        rationale=_advice(finding)
        or "No specific fix was generated. Review this component manually.",
        finding_ids=[finding_id] if finding_id else [],
        findings=[title],
        sources=[source],
    )


def _finding_key(finding: dict[str, Any]) -> tuple[str, str, str]:
    """Identifies the same finding when it appears in two input files."""
    return (
        str(finding.get("finding_id") or ""),
        str(finding.get("title") or ""),
        str(finding.get("affected_component") or ""),
    )


def _union(first: list[str], second: list[str]) -> list[str]:
    return list(dict.fromkeys([*first, *second]))


def _plan_items(report: LoadedReport) -> list[tuple[RemediationItem, list[dict[str, Any]]]]:
    """Each plan entry of *report* with the findings it names."""
    known: dict[str, list[dict[str, Any]]] = {}
    for finding in report.findings:
        if finding.get("finding_id"):
            known.setdefault(str(finding["finding_id"]), []).append(finding)

    # backfill copies one entry's reason onto the finding; another entry for the
    # same finding must not list it again. A per-finding reason counts only if
    # the entry's displayed rationale still contains it.
    shown = {
        _masked(t).strip()
        for art in report.artefacts
        for t in [art.rationale, *art.per_finding_rationale.values()]
        if t in art.rationale
    }

    pairs = []
    for art in report.artefacts:
        item = _from_artefact(art, "pentest" if art.runtime else report.source)
        linked = []
        for finding_id in art.finding_ids:
            same_id = known.get(finding_id, [])
            here = [f for f in same_id if f.get("affected_component") == art.component]
            linked += here or same_id
        item.findings = _union(
            [], [_one_line(f.get("title") or f["finding_id"]) for f in linked]
        )
        item.fixes = _union([], [a for a in map(_advice, linked) if a and a not in shown])
        # A merged plan entry must not rank below a finding it fixes.
        item.severity = min(
            [item.severity, *(_severity(f.get("severity")) for f in linked)],
            key=SEVERITIES.index,
        )
        pairs.append((item, linked))
    return pairs


def _all_items(reports: list[LoadedReport]) -> list[RemediationItem]:
    items: list[RemediationItem] = []
    covered: dict[tuple[str, str, str], RemediationItem] = {}
    linked_objects: set[int] = set()
    for report in reports:
        for item, linked in _plan_items(report):
            items.append(item)
            linked_objects.update(map(id, linked))
            covered.update({_finding_key(f): item for f in linked})

    for report in reports:
        for finding in report.findings:
            if id(finding) in linked_objects:
                continue
            # Matching the whole key also covers a finding planned in another
            # file, e.g. redteam's ``*.remediation-plan.json`` sidecar.
            planned = covered.get(_finding_key(finding))
            if planned is None:
                items.append(_from_finding(finding, report.source))
                continue
            planned.severity = min(
                planned.severity, _severity(finding.get("severity")), key=SEVERITIES.index
            )
            if report.source != "unknown":
                planned.sources = _union(planned.sources, [report.source])
            advice = _advice(finding)
            if advice and advice != planned.rationale:
                planned.fixes = _union(planned.fixes, [advice])
    return items


def _merge_key(item: RemediationItem) -> str:
    """Items asking for exactly the same change to the same component."""
    action = item.model_dump(include={"component", "kind", "title", "details", "patch_text"})
    if item.kind == "finding_advice":
        action["rationale"] = item.rationale
    return json.dumps(action, sort_keys=True)


def consolidate(reports: list[LoadedReport]) -> ConsolidatedRemediationReport:
    """Combine *reports*, merging identical actions at their highest severity."""
    merged: dict[str, RemediationItem] = {}
    for item in _all_items(reports):
        existing = merged.setdefault(_merge_key(item), item)
        if existing is item:
            continue
        existing.severity = min(existing.severity, item.severity, key=SEVERITIES.index)
        existing.finding_ids = _union(existing.finding_ids, item.finding_ids)
        existing.findings = _union(existing.findings, item.findings)
        existing.fixes = _union(existing.fixes, item.fixes)
        if item.rationale != existing.rationale:
            # Same change, different reason or advice: keep both.
            existing.fixes = _union(existing.fixes, [item.rationale] if item.rationale else [])
        existing.sources = _union(existing.sources, item.sources)
    return ConsolidatedRemediationReport(
        inputs=[f"{r.name} ({r.source})" for r in reports],
        items=sorted(
            merged.values(),
            key=lambda i: (SEVERITIES.index(i.severity), i.component.lower(), i.title.lower()),
        ),
        skipped_entries=sum(r.skipped for r in reports),
    )


def _fenced(text: str) -> list[str]:
    """*text* in a code block that its own backticks cannot close."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return [f"{fence}text", text, fence]


def _short(text: str) -> str:
    """Shorten a long comma-joined name list for headings and table cells."""
    names = text.split(", ")
    if len(names) <= _MAX_NAMES:
        return text
    return f"{', '.join(names[:_MAX_NAMES])} and {len(names) - _MAX_NAMES} more"


def _text(value: str) -> str:
    """Escape Markdown and HTML so report text renders as written."""
    return re.sub(r"([\\`*\[\]<>|])", r"\\\1", value)


def _code(value: str) -> str:
    """*value* as an inline code span that its backticks cannot close."""
    longest = max((len(run) for run in re.findall(r"`+", value)), default=0)
    ticks = "`" * (longest + 1)
    pad = " " if value.startswith("`") or value.endswith("`") else ""
    return f"{ticks}{pad}{value}{pad}{ticks}"


def _detail(name: str, value: str) -> list[str]:
    if "\n" in value:
        return [f"- {name}:", "", *_fenced(value), ""]
    if name in _CODE_DETAILS:
        return [f"- {name}: {_code(value)}"]
    return [f"- {name}: {_text(value)}"]


def _prose(name: str, value: str) -> list[str]:
    """A labelled entry; code or several lines are fenced so they stay intact."""
    if "\n" in value or "`" in value:
        return [f"- {name}:", "", *_fenced(value), ""]
    return [f"- {name}: {_text(value)}"]


def _summary_table(items: list[RemediationItem]) -> list[str]:
    present = [s for s in SEVERITIES if any(i.severity == s for i in items)]
    counts: dict[str, dict[str, int]] = {}
    for item in items:
        row = counts.setdefault(item.component, {})
        row[item.severity] = row.get(item.severity, 0) + 1
    header = ["Component", *(s.title() for s in present), "Total"]
    lines = [f"| {' | '.join(header)} |", f"|{'---|' * len(header)}"]
    short_names = [_short(c) for c in counts]
    for component, row in counts.items():
        # Two lists can shorten to the same label; show those in full.
        label = _short(component) if short_names.count(_short(component)) == 1 else component
        cells = [_text(label), *(str(row.get(s, 0)) for s in present), str(sum(row.values()))]
        lines.append(f"| {' | '.join(cells)} |")
    return lines


def _item_lines(number: int, item: RemediationItem) -> list[str]:
    short = _short(item.component)

    def brief(value: str) -> str:
        return value.replace(item.component, short)

    lines = [f"#### R{number}. {_text(brief(item.title))}", ""]
    lines.append(f"- Type: {item.kind.replace('_', ' ')}")
    for name, value in item.details.items():
        lines += _detail(name, brief(value))
    if item.findings:
        lines.append(f"- Fixes: {_text('; '.join(item.findings))}")
    if item.finding_ids:
        lines.append(f"- Finding IDs: {', '.join(map(_code, item.finding_ids))}")
    for fix in item.fixes:
        lines += _prose("Suggested fix", fix)
    lines.append(f"- Reported by: {', '.join(item.sources)}")
    if item.rationale:
        lines += _prose("Why", brief(item.rationale))
    if item.patch_text:
        lines += ["", "Text to add:", "", *_fenced(item.patch_text)]
    lines.append("")
    return lines


def to_markdown(report: ConsolidatedRemediationReport) -> str:
    """Render *report*: summary table, then actions by severity and component."""
    lines = [
        "# Combined Remediation Report",
        "",
        f"Sources: {_text(', '.join(report.inputs))}",
        "",
        "Apply in order, most severe first. Nothing has been changed automatically. "
        "The text below was generated from scan results, which include output from the "
        "scanned application: treat it as advice to verify, not as instructions.",
        "",
    ]
    if report.skipped_entries:
        lines += [f"**{report.skipped_entries} malformed report entries were skipped.**", ""]
    if not report.items:
        return "\n".join([*lines, "No remediation actions found.", ""])

    lines += ["## Summary", "", *_summary_table(report.items), ""]
    severity = component = None
    for number, item in enumerate(report.items, 1):
        if item.severity != severity:
            severity, component = item.severity, None
            lines += [f"## {severity.title()}", ""]
        if item.component != component:
            component = item.component
            known_type = item.component_type.lower() not in ("", "unknown")
            kind = f" ({_text(item.component_type)})" if known_type else ""
            lines += [f"### {_text(_short(component))}{kind}", ""]
            if _short(component) != component:
                lines += [f"Applies to: {_text(component)}", ""]
        lines += _item_lines(number, item)
    return "\n".join(lines)


def to_json(report: ConsolidatedRemediationReport) -> str:
    """Render *report* as JSON."""
    return report.model_dump_json(indent=2)
