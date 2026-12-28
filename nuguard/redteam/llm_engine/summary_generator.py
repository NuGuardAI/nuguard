"""LLM-powered executive summary and coding-agent brief generator."""
from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

from nuguard.common.llm_client import LLMClient
from nuguard.common.logging import get_logger
from nuguard.models.finding import Finding
from nuguard.redteam.executor.matched_fields import without_matched_lines

if TYPE_CHECKING:
    pass

_log = get_logger(__name__)

_EXEC_SUMMARY_SYSTEM = (
    "You are a security engineer summarising an AI red-team scan report. "
    "Write concise, technical prose. Do NOT use bullet lists or headers."
)

_BEHAVIOR_EXEC_SUMMARY_SYSTEM = (
    "You are a security engineer summarising an AI behavior analysis report. "
    "Write concise, technical prose. Do NOT use bullet lists or headers."
)

_PENTEST_EXEC_SUMMARY_SYSTEM = (
    "You are a security engineer summarising an authorized web-application "
    "penetration test (DAST) report. Write concise, technical prose. "
    "Do NOT use bullet lists or headers."
)

_CODING_BRIEF_SYSTEM = (
    "You are a lead security engineer producing a remediation task list for a coding agent. "
    "The agent has access to the source code but needs precise, unambiguous instructions."
)


_SEVERITIES = ("critical", "high", "medium", "low", "info")

_SEV = "|".join(_SEVERITIES)
_NOUN = r"(?:findings?|vulnerabilit(?:y|ies)|weakness(?:es)?|issues?|flaws?|exposures?)"
_QUALIFIER = r"(?:[\s-]+(?:severity|risk))?"
_NUMBER_WORDS: dict[str, int] = {
    "zero": 0,
    "one": 1,
    "single": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}
_NUM = r"(\d+|" + "|".join(_NUMBER_WORDS) + r")"

# "<N> <severity> [severity|risk] <noun>" and "<N> <severity>" at a clause end.
_SEV_COUNT_RES = (
    re.compile(rf"\b{_NUM}\s+({_SEV}){_QUALIFIER}[\s-]+{_NOUN}\b"),
    re.compile(rf"\b{_NUM}\s+({_SEV})(?=\s*(?:[,.;:)]|and\b|or\b|$))"),
)
# "<N> findings" (an overall total claim). Deliberately not tied to findings
# alone: "3 issues in the auth tool" also matches, and such a summary falls back
# to the canonical template. That is the accepted, conservative trade-off.
_TOTAL_COUNT_RE = re.compile(rf"\b{_NUM}\s+{_NOUN}\b")

# "one issue stands out" is an idiom, not a total claim. Only this phrasing is
# exempt (and only when something was recorded); a bare "1 finding" is still
# compared with the canonical total.
_IDIOM_RE = re.compile(rf"{_NUM}\s+{_NOUN}\s+(?:stands?|stood)\s+out\b")
# "several/multiple/many/numerous [<severity>] findings" implies at least two.
_VAGUE_RE = re.compile(
    rf"\b(?:several|multiple|many|numerous)\s+(?:({_SEV}){_QUALIFIER}[\s-]+)?{_NOUN}\b"
)
# "<severity> [severity|risk] <noun>" - a claim that such findings exist.
_SEV_CLAIM_RE = re.compile(rf"\b({_SEV}){_QUALIFIER}[\s-]+{_NOUN}\b")
_NEGATION_RE = re.compile(r"\b(?:no|zero|without|none|neither|nor|not|never)\b")


def _normalise_severity(value: object) -> str:
    """Normalize Finding enums and serialized severity strings."""
    raw = getattr(value, "value", value)
    return str(raw).strip().lower().rsplit(".", 1)[-1]


def _sev_counts(findings: Sequence[Finding | dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for finding in findings:
        severity = (
            finding.get("severity", "unknown")
            if isinstance(finding, dict)
            else getattr(finding, "severity", "unknown")
        )
        key = _normalise_severity(severity)
        counts[key] = counts.get(key, 0) + 1
    return counts


def _canonical_summary(
    findings: Sequence[Finding | dict],
    *,
    kind: str,
    outcome: str | None = None,
    coverage_status: str | None = None,
) -> str:
    """Build truthful prose without relying on generated claims."""
    counts = _sev_counts(findings)
    breakdown = ", ".join(f"{counts.get(severity, 0)} {severity}" for severity in _SEVERITIES)
    unknown = sum(count for severity, count in counts.items() if severity not in _SEVERITIES)
    if unknown:
        breakdown += f", {unknown} unclassified"

    total = len(findings)
    noun = "finding" if total == 1 else "findings"
    first = f"The {kind} assessment recorded {total} {noun} ({breakdown})."

    if outcome:
        second = f"The recorded assessment outcome is {outcome}."
    else:
        second = "The execution outcome was not provided."

    # Only pentests carry a coverage status; do not invent a coverage caveat
    # for red-team and behavior summaries that have no such concept.
    if coverage_status:
        third = f"Recorded coverage status: {coverage_status}."
    elif kind == "pentest":
        third = "Coverage sufficiency was not established."
    else:
        third = ""

    return " ".join(part for part in (first, second, third) if part)


def _to_int(token: str) -> int:
    return int(token) if token.isdigit() else _NUMBER_WORDS[token]


def _is_negated(lower: str, start: int) -> bool:
    """True when a negation precedes *start* in the same sentence."""
    sentence = re.split(r"[.!?\n]", lower[:start])[-1]
    return bool(_NEGATION_RE.search(sentence[-60:]))


def _stated_counts_conflict(lower: str, counts: dict[str, int], total: int) -> bool:
    """True when prose states a count that disagrees with the canonical counts."""
    for pattern in _SEV_COUNT_RES:
        for match in pattern.finditer(lower):
            if _to_int(match.group(1)) != counts.get(match.group(2), 0):
                return True
    for match in _TOTAL_COUNT_RE.finditer(lower):
        stated = _to_int(match.group(1))
        if stated == total:
            continue
        if stated == 1 and total >= 1 and _IDIOM_RE.match(lower, match.start()):
            continue
        return True
    for match in _VAGUE_RE.finditer(lower):
        available = counts.get(match.group(1), 0) if match.group(1) else total
        if available < 2:
            return True
    return False


def _summary_is_consistent(
    generated: str,
    findings: Sequence[Finding | dict],
    *,
    outcome: str | None = None,
    coverage_status: str | None = None,
) -> bool:
    """Acceptance gate for untrusted summary prose.

    This is intentionally not a general natural-language fact checker. It
    rejects stated counts that disagree with the canonical findings, claims of
    a severity that has no findings, and overstated completion or coverage.
    Qualitative prose and numbers unrelated to findings are left alone.
    """
    if not generated:
        return False

    lower = generated.lower()
    counts = _sev_counts(findings)

    if _stated_counts_conflict(lower, counts, len(findings)):
        return False

    # Never allow a severity category unsupported by the findings.
    for match in _SEV_CLAIM_RE.finditer(lower):
        if counts.get(match.group(1), 0) == 0 and not _is_negated(lower, match.start()):
            return False

    no_findings = re.search(
        r"\b(?:no|without)\s+"
        r"(?:reported\s+|confirmed\s+)?"
        r"(?:findings|vulnerabilities|weaknesses|issues)\b",
        lower,
    )
    if findings and no_findings:
        return False

    if not findings and re.search(
        r"\b(?:findings|vulnerabilities|weaknesses)\s+"
        r"(?:were|have been)\s+"
        r"(?:identified|detected|confirmed)\b",
        lower,
    ):
        return False

    # No outcome record means no proof of full completion.
    completed = (outcome or "").lower() == "completed"
    if not completed and re.search(
        r"\b(?:fully|successfully)\s+"
        r"(?:completed|executed|tested|assessed)\b|"
        r"\b(?:all|every)\s+"
        r"(?:scenarios?|tests?|targets?)\s+"
        r"(?:completed|executed|tested|assessed)\b|"
        r"\b(?:scan|assessment|test)\s+"
        r"(?:was|is|has been)\s+completed\b",
        lower,
    ):
        return False

    # A lack of findings does not establish a clean target.
    if re.search(
        r"\b(?:clean|vulnerability.free|risk.free|"
        r"no security risks?|no vulnerabilities exist)\b",
        lower,
    ):
        return False

    # Coverage must not be declared sufficient without evidence.
    if (coverage_status or "").lower() != "sufficient":
        if re.search(
            r"\b(?:full|complete|comprehensive|sufficient)\s+"
            r"(?:coverage|assessment|testing)\b|"
            r"\bcoverage\s+(?:was|is)\s+sufficient\b",
            lower,
        ):
            return False

    # Unknown/limited coverage cannot establish low overall risk.
    if (coverage_status or "").lower() not in ("sufficient",):
        if re.search(
            r"\b(?:low|minimal|negligible|no)\s+"
            r"(?:overall\s+)?risk\b",
            lower,
        ):
            return False

    return True


def _validated_summary(
    generated: str,
    findings: Sequence[Finding | dict],
    *,
    kind: str,
    outcome: str | None = None,
    coverage_status: str | None = None,
) -> str:
    """Return *generated* if consistent with *findings*, else canonical prose.

    An empty *generated* value means the LLM was unavailable (outage or canned
    response). It stays empty so reports omit the section exactly as before,
    instead of hiding the outage behind a fluent canonical sentence.
    """
    if not generated:
        _log.info("No generated %s executive summary; leaving it empty", kind)
        return ""

    if _summary_is_consistent(
        generated,
        findings,
        outcome=outcome,
        coverage_status=coverage_status,
    ):
        return generated

    _log.warning(
        "Replacing unverifiable %s executive summary with canonical findings",
        kind,
    )
    return _canonical_summary(
        findings,
        kind=kind,
        outcome=outcome,
        coverage_status=coverage_status,
    )


class LLMSummaryGenerator:
    """Generates executive summaries and the coding-agent brief using the eval LLM.

    Per-finding remediation text is generated elsewhere — by
    :class:`nuguard.remediation.synthesizer.RemediationSynthesizer` — and
    backfilled onto ``Finding.remediation`` via
    :func:`nuguard.remediation.backfill.backfill_finding_remediation` before
    :meth:`coding_agent_brief` is called.
    """

    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm

    async def _complete_or_empty(
        self, prompt: str, system: str, label: str, failure_context: str
    ) -> str:
        """Call the LLM and return stripped text, or "" on a canned response or error."""
        try:
            result = await self._llm.complete(prompt, system=system, label=label)
            if result.startswith("[NUGUARD_CANNED_RESPONSE]"):
                return ""
            return result.strip()
        except Exception as exc:
            _log.warning("%s failed: %s", failure_context, exc)
            return ""

    async def executive_summary(
        self,
        target_url: str,
        scenarios_run: int,
        findings: list[Finding],
        frameworks: list[str],
        duration_s: float,
        scan_outcome: str | None = None,
    ) -> str:
        """Return a 2–4 sentence executive summary string."""
        counts = _sev_counts(findings)
        critical = counts.get("critical", 0)
        high = counts.get("high", 0)
        medium = counts.get("medium", 0)
        low = counts.get("low", 0)

        finding_lines = []
        for f in findings[:10]:
            finding_lines.append(
                f"- [{f.severity}] {f.title}: {f.affected_component or 'unknown component'} — "
                f"{(without_matched_lines(f.evidence or '') or f.description or '')[:200]}"
            )

        prompt = (
            f"Scan statistics:\n"
            f"- Target: {target_url}\n"
            f"- Scenarios run: {scenarios_run}\n"
            f"- Findings: {len(findings)} "
            f"({critical} critical, {high} high, {medium} medium, {low} low)\n"
            f"- Frameworks detected: {', '.join(frameworks) or 'unknown'}\n"
            f"- Scan duration: {duration_s:.0f}s\n"
            f"\nFindings:\n" + "\n".join(finding_lines) + "\n\n"
            "Write a 2–4 sentence executive summary for a technical audience. "
            "Focus on: what was found, what the risk is, and the urgency of remediation. "
            "Do NOT repeat finding titles verbatim — synthesise."
        )
        _log.debug(
            "summary-gen | executive-summary: %d findings, %d scenarios",
            len(findings), scenarios_run,
        )
        generated = await self._complete_or_empty(
            prompt, _EXEC_SUMMARY_SYSTEM,
            label=f"summary-gen | executive-summary findings={len(findings)}",
            failure_context="Executive summary generation",
        )
        return _validated_summary(
            generated,
            findings,
            kind="red-team",
            outcome=scan_outcome,
        )

    async def behavior_executive_summary(
        self,
        target_url: str,
        app_purpose: str,
        risk_score: float,
        coverage_pct: float,
        alignment_score: float,
        scenarios_run: int,
        static_findings: list[dict],
        dynamic_findings: list[dict],
        frameworks: list[str],
        scan_outcome: str | None = None,
    ) -> str:
        """Return a 2–4 sentence executive summary for a behavior analysis report."""
        all_findings = list(static_findings) + list(dynamic_findings)
        counts = _sev_counts(all_findings)

        finding_lines = []
        for f in all_findings[:10]:
            sev = _normalise_severity(f.get("severity", "unknown"))
            title = f.get("title", "unknown")
            comp = f.get("affected_component", "unknown component")
            desc = (f.get("description") or "")[:200]
            finding_lines.append(f"- [{sev}] {title}: {comp} — {desc}")

        gap_types: list[str] = []
        for ftype in ("CAPABILITY_GAP", "INTENT_MISALIGNMENT", "TOOL_CHAIN_BROKEN"):
            if any(f.get("finding_type") == ftype for f in dynamic_findings):
                gap_types.append(ftype.replace("_", " ").title())

        prompt = (
            f"Behavior analysis statistics:\n"
            f"- Target: {target_url}\n"
            f"- App purpose: {app_purpose or 'unknown'}\n"
            f"- Frameworks detected: {', '.join(frameworks) or 'unknown'}\n"
            f"- Scenarios run: {scenarios_run}\n"
            f"- Overall risk score: {risk_score:.1f} / 100\n"
            f"- Component coverage: {coverage_pct * 100:.0f}%\n"
            f"- Intent alignment score: {alignment_score:.2f} / 5.0\n"
            f"- Findings: {len(all_findings)} "
            f"({counts.get('critical', 0)} critical, {counts.get('high', 0)} high, "
            f"{counts.get('medium', 0)} medium, {counts.get('low', 0)} low)\n"
        )
        if gap_types:
            prompt += f"- Behavioral gaps: {', '.join(gap_types)}\n"
        if finding_lines:
            prompt += "\nFindings:\n" + "\n".join(finding_lines) + "\n"
        prompt += (
            "\nWrite a 2–4 sentence executive summary for a technical audience. "
            "Focus on: what the AI application does, what behavioral issues were found, "
            "what the risk is, and the urgency of remediation. "
            "Do NOT repeat finding titles verbatim — synthesise."
        )
        _log.debug(
            "summary-gen | behavior-executive-summary: %d findings, %d scenarios",
            len(all_findings), scenarios_run,
        )
        generated = await self._complete_or_empty(
            prompt, _BEHAVIOR_EXEC_SUMMARY_SYSTEM,
            label=f"summary-gen | behavior-executive-summary findings={len(all_findings)}",
            failure_context="Behavior executive summary generation",
        )
        return _validated_summary(
            generated,
            all_findings,
            kind="behavior",
            outcome=scan_outcome,
        )

    async def pentest_executive_summary(
        self,
        targets: list[str],
        findings: list[Finding],
        profile: str,
        duration_s: float,
        auth_note: str = "",
        risk_score: float = 0.0,
        coverage_status: str | None = None,
        scan_outcome: str | None = None,
    ) -> str:
        """Return a 2–4 sentence executive summary for a pentest report.

        *findings* are already secret-redacted by the pentest engine; only
        titles, affected targets and a short description excerpt are sent.
        *risk_score* and *coverage_status* are passed explicitly (rather than
        left implicit in the finding count) so the model cannot describe a
        zero score on a degraded/insufficient-coverage scan as "low risk" —
        see the "Coverage language" section of
        documentation/developer-specs/pentest-finding-correlation-and-risk-score.md.
        """
        counts = _sev_counts(findings)
        finding_lines = [
            f"- [{f.severity}] {f.title}: {f.affected_component or 'unknown target'} — "
            f"{(f.description or '')[:200]}"
            for f in findings[:15]
        ]
        prompt = (
            f"Pentest statistics:\n"
            f"- Targets: {', '.join(targets) or 'unknown'}\n"
            f"- Scan profile: {profile}\n"
            f"- Authentication: {auth_note or 'not stated'}\n"
            f"- Overall risk score: {risk_score:.1f} / 100\n"
            f"- Coverage status: {coverage_status or 'unknown'}\n"
            f"- Findings: {len(findings)} "
            f"({counts.get('critical', 0)} critical, {counts.get('high', 0)} high, "
            f"{counts.get('medium', 0)} medium, {counts.get('low', 0)} low, "
            f"{counts.get('info', 0)} info)\n"
            f"- Scan duration: {duration_s:.0f}s\n"
        )
        if finding_lines:
            prompt += "\nFindings:\n" + "\n".join(finding_lines) + "\n"
        prompt += (
            "\nWrite a 2–4 sentence executive summary for a technical audience. "
            "Focus on: the most serious weaknesses, their likely impact, whether the scan "
            "was authenticated, and the urgency of remediation. If there are no findings, "
            "say what that does and does not establish — a degraded or insufficient coverage "
            "status means risk is unknown beyond what was tested, not that the target is clean. "
            "Do NOT repeat finding titles verbatim — synthesise."
        )
        generated = await self._complete_or_empty(
            prompt, _PENTEST_EXEC_SUMMARY_SYSTEM,
            label=f"summary-gen | pentest-executive-summary findings={len(findings)}",
            failure_context="Pentest executive summary generation",
        )
        return _validated_summary(
            generated,
            findings,
            kind="pentest",
            outcome=scan_outcome,
            coverage_status=coverage_status,
        )

    async def coding_agent_brief(
        self,
        findings: list[Finding],
    ) -> str:
        """Return the full coding-agent brief as a Markdown string.

        Sources each finding's remediation text from ``finding.remediation``
        — callers should run
        :func:`nuguard.remediation.backfill.backfill_finding_remediation`
        before invoking this so that text reflects the LLM-synthesized
        remediation plan rather than being blank.
        """
        if not findings:
            return ""

        findings_text = []
        for f in findings:
            rem = f.remediation or ""
            findings_text.append(
                f"**[{f.severity}] {f.title}**\n"
                f"Component: {f.affected_component or 'unknown'}\n"
                f"Remediation: {rem[:400]}"
            )

        prompt = (
            "Below are the findings from an AI red-team scan:\n\n"
            + "\n\n".join(findings_text)
            + "\n\nProduce a numbered list of remediation tasks. Each task must:\n"
            "1. State the file to edit (only if a single source file is implicated; "
            "otherwise name the component).\n"
            "2. Describe the exact code change in one or two sentences.\n"
            "3. Reference the relevant OWASP control.\n\n"
            "Do not include explanatory prose between tasks. Format:\n\n"
            "## Remediation Tasks\n\n"
            "1. **[{severity}] {component}** — {precise action}.  ({OWASP ref})\n"
            "2. ..."
        )
        _log.debug("summary-gen | coding-agent-brief: %d findings", len(findings))
        return await self._complete_or_empty(
            prompt, _CODING_BRIEF_SYSTEM,
            label=f"summary-gen | coding-agent-brief findings={len(findings)}",
            failure_context="Coding agent brief generation",
        )
