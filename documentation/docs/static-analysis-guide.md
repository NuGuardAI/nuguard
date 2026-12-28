# NuGuard Static Analysis Guide

`nuguard analyze` works entirely from an AI-SBOM document, no running application, no network
access required for the core pass. It looks at your application from two angles at once:

1. **The AI stack itself**: agents, models, tools, prompts, guardrails, and the data/privilege
   paths between them: using 30 built-in structural rules purpose-built for AI/agentic systems.
2. **The rest of the software infrastructure around it**: CI/CD pipelines, dependencies, IaC,
   containers, secrets, and supply-chain integrity: using 27 more structural rules plus seven
   optional third-party scanners (OSV, pip-audit, Gitleaks, Grype, Checkov, Trivy, Opengrep).

Both dimensions produce the same normalized `Finding` model, mapped to OWASP and MITRE ATLAS, and
rendered as Markdown, SARIF, JSON, or CSV.

---

## Quick Start

Static analysis only needs an AI-SBOM, no live target required.

<img src="assets/quickstart-2-analyze.svg" alt="nuguard sbom generate --source <path-to-your-app> --output app.sbom.json. nuguard analyze --sbom app.sbom.json --format markdown." width="760">

**Common changes:**

- `--source`: path to the repo to scan (or `--from-repo <url> --ref <branch>` for a remote repo); enables the supply-chain rules and third-party scanners, which need repo access beyond the SBOM alone
- `--format`: `markdown` for human review, `json` for automation, `sarif` for code scanning, `csv` for spreadsheets
- `--min-severity`: raise to `high`/`critical` to cut noise once the codebase is triaged
- `--fail-on`: exit code `1` when any finding meets this severity (default `high`)

```bash
nuguard analyze --sbom app.sbom.json --source . --format markdown
```

---

## What Gets Analyzed

### 1. The AI stack

30 structural rules (`NGA-001`–`NGA-030`) run against the AI-SBOM graph itself, no source code
re-parsing, just reasoning over the nodes and edges NuGuard already extracted. This is where
NuGuard differs from generic code scanners: it can flag *combinations* across component
boundaries, like "this agent has write access to a HIPAA-classified datastore via a tool with no
guardrail node in the graph," which a single-file scanner can't see.

| Theme | What it looks for | Example rules |
|---|---|---|
| Sensitive-data handling | PII/PHI flowing to external LLM providers or unencrypted datastores, unguarded write paths, credentials embedded in prompts | `NGA-001`, `NGA-005`, `NGA-019`, `NGA-023`, `NGA-025` |
| Guardrails & output validation | Agents/tools with no guardrail coverage on model output, internet-facing exposure, or delegation | `NGA-002` |
| Authentication & access control | Missing auth on AI endpoints, overly permissive IAM, unauthenticated inter-agent delegation, IDOR-prone endpoints, permissive CORS, weak JWT verification | `NGA-006`, `NGA-007`, `NGA-018`, `NGA-021`, `NGA-022`, `NGA-024`, `NGA-028`, `NGA-030` |
| Secrets & credential hygiene | Secrets as plain env vars, no secret store, debug flags exposing tokens | `NGA-003`, `NGA-014`, `NGA-025` |
| Human oversight & agent autonomy | High-risk/irreversible tool actions with no HITL approval, unguarded delegation chains | `NGA-012`, `NGA-020` |
| Model & tool provenance | Model weights loaded from untrusted registries, tools sourced from untrusted MCP servers | `NGA-008`, `NGA-022` |
| Audit & observability | No audit logging on the AI application | `NGA-009` |
| API hardening | Missing rate limiting, missing security headers, leaked stack traces on error | `NGA-026`, `NGA-027`, `NGA-029` |
| Deployment hardening | Containers running as root, no NetworkPolicy, no resource limits, `latest` image tags, missing health checks | `NGA-004`, `NGA-013`, `NGA-015`, `NGA-016`, `NGA-017` |
| CI/CD injection into the AI pipeline | `pull_request_target` / `GITHUB_ENV` injection reaching AI workflow files | `NGA-010`, `NGA-011` |

**Example finding** (`NGA-006`, rendered Markdown):

```
#### 🟠 NGA-006 - Missing authentication on API endpoint '/api/health'

**Summary:** Endpoint '/api/health' has no AUTH node.
**Remediation:** Add authentication middleware (API key, JWT, OAuth 2.0) to '/api/health'.
Use an API gateway to centralise auth enforcement.
**Framework Mapping:** OWASP LLM Top 10: LLM06:2026 · OWASP Agentic Top 10: ASI02 ·
MITRE ATLAS: AML.T0040, AML.T0000, AML.T0016
```

### 2. The rest of the software infrastructure

29 more structural rules (`NGA-SC-001`–`NGA-SC-029`), plus seven optional third-party scanners:
cover everything *around* the AI stack: the CI/CD pipeline that ships it, its dependencies, its
IaC, and the containers it runs in. This is where a compromised build pipeline or a malicious
package gets caught before it ever reaches the AI components above.

| Theme | What it looks for | Example rules |
|---|---|---|
| CI/CD pipeline & trigger security | Dangerous triggers (`pull_request_target`) reaching a publish step, unpinned OIDC/action refs, deploy jobs with no environment protection gate | `NGA-SC-001`, `NGA-SC-002`, `NGA-SC-003`, `NGA-SC-026` |
| Dependency & install integrity | Unpinned global installs in CI, mutable git/tarball dependency references, missing lockfiles | `NGA-SC-004`, `NGA-SC-023`, `NGA-SC-024` |
| Credential exposure in CI | Workflow steps reading credential paths (cloud creds, npm/vault tokens, `/proc/environ`) | `NGA-SC-005`, `NGA-SC-014` |
| Malicious / obfuscated code detection | Install hooks making network calls, lifecycle scripts piping into a shell, `eval`/obfuscation patterns, packages matching known-malicious IOC feeds | `NGA-SC-011`, `NGA-SC-012`, `NGA-SC-013`, `NGA-SC-015`, `NGA-SC-016`, `NGA-SC-025` |
| Provenance & artifact integrity | Publish workflows with no repo/ref/SHA-bound provenance attestation, large or high-entropy blobs in tool directories, suspiciously minified JS | `NGA-SC-006`, `NGA-SC-017`, `NGA-SC-018`, `NGA-SC-019` |
| AI-agent tool config risk | Unrestricted shell access in agent config, repo-controlled agent config, untrusted MCP server references, auto-run/auto-approve enabled | `NGA-SC-007`, `NGA-SC-008`, `NGA-SC-009`, `NGA-SC-010` |
| Git-history / commit integrity (full profile only) | Commit messages that don't match the files they touch, `[skip ci]` on security-sensitive changes, workflow edits with no matching lockfile change | `NGA-SC-020`, `NGA-SC-021`, `NGA-SC-022` |
| Pipeline governance | Security-relevant CI steps configured to silently swallow failures | `NGA-SC-027` |
| Malicious agent skills | Skills that run code on install or load, or decode and execute hidden content, including skills and scripts inside `node_modules`; files matching known-malicious domains or hashes. The audit shows `INCOMPLETE` when a skill was only partly checked | `NGA-SC-025`, `NGA-SC-028`, `NGA-SC-029` |

Rule coverage scales with `--supply-chain-profile`: `ci` (14 fast rules) → `standard` (26 rules,
default) → `full` (all 29, adds the git-history heuristics above: slower since it walks commit
history).

**Third-party scanners**, run concurrently alongside the structural rules and independently
toggleable:

| Scanner | Covers | Requires |
|---|---|---|
| OSV | Python/JS/Go dependency CVEs via [osv.dev](https://osv.dev) | Network access only, no binary |
| pip-audit | Deep scan of Python dependencies as resolved by pip, including transitive packages, via OSV | `pip-audit` binary |
| Gitleaks | Hardcoded secrets (cloud keys, tokens, private keys) in source; secret values are redacted in output | `gitleaks` binary |
| Grype | Package + container image CVEs (NVD, GHSA, distro advisories) | `grype` binary on `PATH` |
| Checkov | IaC misconfigurations: Terraform, CloudFormation, Bicep, Kubernetes | `checkov` binary |
| Trivy | Container image / filesystem secrets and CVEs | `trivy` binary |
| Opengrep (Semgrep fallback) | AI-security source patterns and code smells, via NuGuard's bundled rule pack | `opengrep` on PATH (or `semgrep` as fallback) |

Missing scanner binaries produce a `skipped` status. The report's **Tool Coverage** table shows
what ran, what was skipped, and what failed; skipped checks leave gaps in coverage.

**Opengrep replaces Semgrep as the preferred source-analysis engine.** NuGuard selects
`opengrep` first and falls back to `semgrep` only when Opengrep is absent. Existing
`--semgrep` / `--no-semgrep` flags, `semgrep_timeout` / `semgrep_total_timeout` settings,
`enable_semgrep` API parameter, and the `semgrep` finding-source and tool-status keys remain
compatible. The bundled rules work with either engine.

Install the Python scanner tools with `pip install checkov pip-audit`. Install
[Opengrep](https://github.com/opengrep/opengrep#installation) and
[Gitleaks](https://github.com/gitleaks/gitleaks#installing) using their official instructions,
and put their binaries on `PATH`.

To turn off the new scans, use `--no-pip-audit` or `--no-gitleaks`. Both are enabled by default
when their binaries and scan inputs are available. Scanner deadlines can be set under `analyze`
in `nuguard.yaml`; see [the example configuration](https://github.com/NuGuardAI/nuguard/blob/develop/nuguard.yaml.example).

Opengrep applies its default ignores when scanning a directory: paths under `tests/` and `test/`
and paths excluded by `.gitignore` are not scanned. Semgrep also skips these for directory scans.
Scan the source tree itself, not a copy placed under a `tests/` path, if its findings are needed.

**Voice-specific source checks**

The bundled AI-security rule pack checks local data flows from OpenAI-compatible
`audio.transcriptions.create(...)` calls in Python and awaited calls in JavaScript/TypeScript.
The rules extend the existing NGA control mappings; they are not new AI-SBOM graph rules.

| Source rule suffix (Python or JS/TS) | Security objective | NGA / OWASP mapping |
|---|---|---|
| `voice-transcript-privileged-prompt` | Transcription data reaches an inline `system` or `developer` chat-completions message | NGA-002 / LLM01 |
| `voice-transcript-logging` | Transcription-derived data reaches conventional Python logging calls or JS/TS console logging | NGA-009 / LLM02 (CWE-532) |

Keep privileged instructions application-controlled, treat speech as untrusted user data,
and enforce identity and tool authorization outside the model. Prefer logging operational
status and event identifiers over transcript contents. The logging rules exempt Python
`len(...)`, JS/TS `result.text.length`, and direct `.language` and `.duration` metadata
expressions. These are syntactic heuristics for ordinary transcription metadata, not a
proof of sanitization; they do not validate metadata types or shadowed functions.
The exemptions apply only to the logging rules, not privileged prompt detection.
Legitimate content logging may need review of access, consent, redaction and retention
policies.

Known detection gaps include Python `self.logger.info`, `LOGGER.info`,
`logging.getLogger(__name__).info` and `print`; messages lists constructed in a variable;
`client.responses.create(instructions=...)`; JS/TS promise `.then(...)` callbacks; and
Winston or Pino `logger.info` calls. The checks match specific API call shapes and local
data flows, not all speech providers, frameworks, loggers, dynamic message construction
or cross-function flows. They do not
resolve SDK identity, determine whether a particular transcript contains sensitive data,
or verify authentication, tool permissions, runtime attacks or policy enforcement.
A match is a potential weakness requiring review; no match is not proof of secure voice
handling. Voice capability flags alone do not trigger either rule. Image, raw-audio
logging, and broader authorization checks remain outside this initial source-rule scope.

**Image OCR source checks**

The bundled AI-security rule pack tracks local flows from Python
`pytesseract.image_to_string(...)` and JS/TS `await Tesseract.recognize(...)`.
These checks extend existing NGA control mappings rather than introduce new graph rules.

| Source rule suffix (Python or JS/TS) | Security objective | NGA / OWASP mapping |
|---|---|---|
| `image-ocr-privileged-prompt` | OCR-derived content reaches an inline `system` or `developer` chat-completions message | NGA-002 / LLM01 |
| `image-ocr-logging` | OCR-derived content reaches conventional Python logging or JS/TS console logging | NGA-009 / LLM02 (CWE-532) |
| `image-ocr-logging-slice` (Python only) | A direct slice of OCR text reaches conventional Python logging | NGA-009 / LLM02 (CWE-532) |

Keep privileged instructions application-controlled and treat extracted text as untrusted
user data. Prefer status metadata to content logging. The logging checks exempt Python
`len(...)` and JS/TS direct `result.data.text.length`, `result.data.confidence` and
`result.data.words.length` expressions, not a separate raw content argument in the same
call. Python slices of OCR text, such as `logger.info(text[:50])`, are matched by
`image-ocr-logging-slice` (NGA-009). That companion rule is syntactic: it matches a
direct `[:n]`, `[n:m]` or `[n:]` slice of the variable assigned from
`pytesseract.image_to_string(...)` in the same function, because taint analysis does
not propagate through Python slice expressions. Slicing extracted text does not make it
safe to log.
These are syntactic heuristics, not proof of sanitization.

Coverage is limited to the specified OCR call shapes and local data flows. Other OCR APIs,
Tesseract worker recognition, promise callbacks, custom loggers, dynamically constructed
messages, Responses API instructions, cross-function flows, raw image uploads, image decoding
resource limits and native vision responses are outside scope. SDK identity is not verified.
A match indicates a potential weakness, not a demonstrated exploit or proof that sensitive
information was disclosed. Image capability flags alone do not trigger these rules.

pip-audit reports no severity, so its findings are rated MEDIUM unless another scanner rates the
same advisory. Advisories reported by several scanners under different IDs (for example OSV's
`PYSEC-…` and Trivy's `CVE-…`, linked by the advisory's aliases) are merged into one finding. The
report's **Recommended Actions** section lists one de-duplicated action per vulnerable component.

Gitleaks runs `gitleaks dir` with `--redact`, so the matched secret never reaches NuGuard's output,
JSON, or SARIF. Gitleaks reports no severity, so every leak is rated HIGH. Rotate the credential
regardless of type, and purge it from git history if it was committed. Leaks under a directory named
`test` or `tests` (relative to each source root) are excluded by default, since test fixtures often
contain intentionally fake credentials. Other files under the source paths, including build artifacts,
are still scanned; gitleaks does not read `.gitignore`.

**Example finding** (`NGA-SC-004`, rendered Markdown):

```
#### 🟠 NGA-SC-004 - CI step uses unpinned global install

**Summary:** Workflow '.github/workflows/e2e-tests.yml' contains a step that runs an unpinned
global npm install or npx without a pinned version. This allows attackers who compromise a
package to inject malicious code into the CI environment.
**Remediation:** Pin global installs to exact versions (e.g. `npm install -g tool@1.2.3`) or use
a lockfile-based approach. Avoid unpinned npx calls in CI.
**Framework Mapping:** OWASP LLM Top 10: LLM04:2026 · OWASP Agentic Top 10: ASI04
```

---

## Audio upload resource checks

The bundled Python AI-security rules flag two concrete audio-processing patterns
in handlers with conventional `UploadFile` type annotations (including qualified
FastAPI and Starlette annotations, `Annotated[UploadFile, File()]`,
`Optional[UploadFile]`, and `UploadFile | None`). Both extend the NGA-015 resource-control
mapping and reference OWASP LLM10 (Unbounded Consumption) and CWE-400.

| Source rule | Pattern |
|---|---|
| `nuguard-python-audio-upload-full-read` | Whole-file `read()` or `read(-1)` into `io.BytesIO` directly passed to SoundFile or Pydub decoding |
| `nuguard-python-audio-upload-full-decode` | SoundFile reads a typed upload stream with an explicit `-1` frame count, the single-argument default, or a `dtype`-only keyword argument |

Whole-file reads and decodes can amplify memory consumption. Enforce request
and actual input-byte limits before reading; validate audio format, channel count
and duration, and enforce cumulative decoded-frame and memory budgets. A bounded
read alone does not establish that all these safeguards exist.

These are review signals, not proof of denial of service or missing limits. The
rules do not resolve upload type identity, inspect middleware, prove resource
limits, follow intermediate assignments, or cover every decoder or call shape.
Annotation matching is syntactic; arbitrary type aliases and nested wrappers
are not resolved. Default-frame calls with other keyword combinations or
unpacked arguments are not guaranteed to match.
Trusted local file processing and voice capability detection alone are outside
scope. Voice authentication and authorization are separate security objectives.

## MITRE ATLAS enrichment

Every NGA and NGA-SC finding is automatically annotated with its MITRE ATLAS technique ID(s),
tactic, and confidence, no separate scan, just an enrichment pass over findings the structural
rules already produced. On top of that, four ATLAS-native checks (`ATLAS-NC-001`–`004`) look for
patterns no NGA rule directly covers: unpinned/unhashed external models, writable datastores
reachable with no guardrail in the path, model↔deployment paths with no auth, and agents/tools
with outbound-external capability. Disable with `--no-atlas`; add `--llm` to also get CVE
correlation (cross-referencing OSV/Grype hits against ATLAS techniques) and an LLM-authored
narrative summary per finding.

## Compliance mappings

Every finding carries pre-computed references, no separate compliance pass to run:

- **OWASP LLM Top 10** and **OWASP Agentic Top 10 (ASI)**: attached to both NGA and NGA-SC
  findings.
- **OWASP Top 10 CI/CD Security Risks**: attached to NGA-SC findings only, since those are the
  rules that actually reason about the CI/CD pipeline.
- **MITRE ATLAS**: see above.

These are the same references NuGuard's [Policy Engine](policy-engine-guide.md) compliance
assessment rolls up into a framework-level score.

## Findings, output, and exit codes

Every finding: from NGA, NGA-SC, OSV, pip-audit, Gitleaks, Grype, Checkov, Trivy, or
Opengrep: normalizes into the same `Finding` model: `finding_id`, `title`, `severity`, `description`, `affected_component`,
`remediation`, `references`, plus the OWASP/ATLAS fields above. Output formats: `markdown`
(default, human review), `json` (automation), `sarif` (GitHub Code Scanning), `csv` (spreadsheets).

Exit codes: `0` no findings at or above `--fail-on` (default `high`), `1` findings at or above
that threshold, `2` analysis/SBOM
error, including incomplete Checkov, Opengrep (or Semgrep fallback), or Gitleaks scans.
Partial findings are retained when a scanner fails; review Tool Coverage before treating a run
as complete.

### 📖 Need every flag?

[![Read the CLI Reference](https://img.shields.io/badge/→_Read_the_CLI_Reference-111111?style=for-the-badge)](cli-reference.md#nuguard-analyze)

### 🔀 Want to run a different test?

[![Back to Quick Start](https://img.shields.io/badge/←_Back_to_Quick_Start-111111?style=for-the-badge)](quick-start.md)

## Common questions

### Can I find AI security risks without running the application?

Yes. `nuguard analyze --sbom app.sbom.json` checks the AI-SBOM for risky combinations such as over-permissioned tools and missing guardrails. Add `--source` to include supply-chain checks on the repository.

### Can static analysis fail a CI build?

Yes. `--fail-on high` returns a non-zero exit code when a finding meets that severity, and `--format sarif` produces output for code scanning tools.
