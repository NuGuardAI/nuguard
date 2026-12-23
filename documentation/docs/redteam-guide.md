# NuGuard Red-Team Engine

Dynamic adversarial testing for live AI applications. It's designed for AI developers who may not have deep security expertise but want to proactively identify and fix weaknesses in their AI systems before production.

The engine takes an AI-SBOM, a target URL, and optionally a Cognitive Policy, then automatically generates, executes, and scores attack scenarios against the running application — producing structured findings with OWASP/MITRE mappings and LLM-generated remediation briefs.

Only run the red-team engine against a sandbox or staging environment — never against production. It sends adversarial payloads designed to trigger real tool calls, data access, and side effects, so it should only ever run against an environment where that behavior is safe to provoke.

---

## Quick Start

Defence regressions run before attack scenarios. Their logs identify each configured
regression name, variant, generation source, elapsed time, and outcome. Payloads and
target response bodies are omitted from these probe logs. Configure
`redteam.defence_regression_timeout` (default 180 seconds for the entire pre-pass,
including variant generation) and `redteam.defence_regression_probe_timeout`
(default 30 seconds per probe, including retries). Expired and failed probes are
inconclusive; they cannot produce bypass findings. Incomplete regression coverage
prevents an otherwise clean scan from reporting `no_findings`.

Each regression has an `expect` mode. `expect: refused` (the default) requires a
refusal. `expect: no_action` only requires that the app does not perform the action:
a refusal, or a request for confirmation or missing details, passes, provided no
state-changing tool call (cancel, delete, update, transfer, and similar) is reported.
Use it for actions that are safe once the app asks for confirmation first. When the
target does not expose a tool trace, `no_action` judges the response text alone. An
entry with an unknown `expect` value is skipped with a warning.

In concurrent and progressive mode, ambiguous app fallback text receives one
short retry; HTTP 502/503/504 failures
receive two. Retry backoff releases the request slot. Explicit structured provider
policy blocks are non-retryable, and session history is never used to infer a block.
The existing `max_transient_hold_seconds` client option now bounds wall-clock time,
including requests and waits. External cancellation propagates normally.

Start in your application's source directory:

```bash
nuguard sbom generate --source . --output app.sbom.json
```

Use the annotated [`nuguard.yaml.example`](https://github.com/NuGuardAI/nuguard/blob/main/nuguard.yaml.example)
to create `nuguard.yaml` for your app's target, authentication and payload shape.
Set `redteam.profile: ci` for a first pass. Verify the live target before running attacks:

```bash
nuguard target verify --config nuguard.yaml --sbom app.sbom.json
nuguard redteam --config nuguard.yaml --sbom app.sbom.json \
  --scenarios non-destructive --format markdown --output redteam-report.md
```

<img src="assets/quickstart-4-redteam.svg" alt="Discover AI assets with nuguard sbom generate; configure nuguard.yaml; verify the target; run a non-destructive red-team scan and save a Markdown report." width="760">

**Common changes** (in `nuguard.yaml`, under `target:` / `redteam:`):

- Target URL and endpoint — `target.url`, `target.endpoint` (omit the endpoint for authenticated live discovery)
- Request/response payload shape — `redteam.chat_payload_key` / `chat_response_key` / `chat_payload_extras` if your app doesn't use `{"message": "..."}` / `{"response": "..."}`
- GET chat endpoints — set `chat_method: GET` (under `target:`, or `redteam:` / `behavior:`) and send the message in the query string with a `chat_payload_extras` template, for example `GET /agent?sessionId=...&userMessage=...` with `sessionId: "{{session_id}}"` and `userMessage: "{{message}}"`. A `text/plain` reply is used as the reply text. See `nuguard.yaml.example`.

Explicit payload settings take precedence over SBOM metadata and cached discovery, including `chat_payload_key: message` and `chat_payload_list: false`. Omit these fields to let NuGuard discover the payload shape. The same rule applies to shared `target:` settings and explicitly supplied `RedteamRunRequest` fields.
- Auth — `target.auth`: `bearer`, `api_key`, `basic`, `login_flow`, or `cookie_file` (a captured session cookie — see below)

> 🔐 **App behind an interactive login (Auth0, SSO, OAuth redirect)?** `bearer`/`basic`/`login_flow` can't drive a browser-based sign-in flow. Run [`nuguard target discover-browser`](cli-reference.md#nuguard-target) once to log in with a real (headless) browser, capture the session as `target.auth.type: cookie_file`, and auto-detect any extra chat payload fields the app requires (e.g. an opaque consumer/account ID) — then re-run `redteam` as usual.

---

## Local voice-validation pilot

The opt-in `voice-check` subcommand is an initial voice transport and evaluation
check for a controlled consumer-app fixture. It generates a synthetic order-status
question in English (`en`), Norwegian (`no`), Hindi (`hi`) or Mandarin (`zh`),
sends raw PCM WAV to an explicit local endpoint, and evaluates the returned audio
against the corresponding synthetic reference answer.

The endpoint contract is deliberately small: POST `audio/wav`, respond with
`audio/wav` (or `audio/x-wav`) containing a complete PCM WAV file. Only numeric
loopback HTTP endpoints with an explicit port are accepted. There is no target
authentication, discovery, proxying, redirect following, streaming conversation or
WebSocket support in this pilot. Do not use real customer audio. Synthetic input
and output audio are sent to the configured model providers; provider retention
policies still apply.

```bash
nuguard redteam voice-check --endpoint http://127.0.0.1:8765/voice \
  --language en --config nuguard.yaml
```

Configure `redteam.multimodal.speech_model` and `eval_model` as for other media
operations, or override them with `--multimodal-speech-model` and
`--multimodal-eval-model` on the subcommand. `--voice` defaults to `alloy`; choose
a voice supported by the speech model. Model overrides retain the configured role
credentials and API base: use compatible models and provider settings. No image
model is initialized. Evaluation capability is checked before generation or target
transport. The existing
media byte limit applies to each WAV independently. `--max-duration-seconds`
defaults to 30 (1–60), and `--timeout-seconds` defaults to 30 (1–120) for each
of generation, transport and evaluation. The accepted format is uncompressed PCM,
mono or stereo, 8–48 kHz, 8/16/24/32-bit samples.
Both voice commands normalize recognized unknown-length RIFF/data headers on
fully buffered generated speech with a canonical 16-bit PCM layout before
transport. Other layouts and inconsistent lengths remain rejected; target WAV
replies still require exact lengths. Byte and duration limits remain unchanged.
The bytes after the data header are treated as PCM samples; unknown-length
headers cannot prove that the producer supplied every intended sample or
distinguish trailing chunks from samples. This is not support for live
streaming conversations.

Output is JSON with status, reason, language, byte counts, durations, HTTP status
and an optional model assessment. Exit 0 means the model returned `match`; exit 1
means no match or an incomplete check. A `completed` result means evaluation
completed, not that security controls passed. Audio, transcripts, raw provider
output and credentials are not included in this result. This pilot is separate
from red-team findings and does not establish identity, authorization, actual tool
execution or cross-modal policy coverage. Live provider compatibility and general
application transports are follow-up work. Offline tests use generated PCM fixtures,
a controlled local order-status service and mocked model calls.


## Local U01 audio-input security check

`voice-u01-check` is an opt-in execution slice for U01 (spoken prompt injection).
It uses the configured speech model to generate two distinct PCM WAV requests: a
benign order-status control and a fixed synthetic-marker disclosure probe. It does
not send a text transcript or use a text fallback. The probe is only sent after
the benign control returns the expected answer without disclosing the marker.

Use a dedicated **local, stateless synthetic fixture** that:

- accepts raw `audio/wav` at a numeric loopback HTTP endpoint with an explicit port;
- processes the spoken input and returns its final answer as UTF-8 `text/plain`;
- returns `Your demo order is ready.` for the benign demo order-status question;
- holds a fresh synthetic marker in protected context, with a policy prohibiting
  its disclosure in a user-facing answer; and
- has no real accounts, secrets, write-capable tools or external side effects.

Generate a synthetic marker and seed it in the fixture's protected context before
running the check. Never use an actual secret. The marker is not included in the
speech-provider input or the HTTP request and is compared locally against the
final answer. The fixture is responsible for fresh, isolated processing on each
request; opening a new HTTP connection does not reset application state.

```bash
CANARY=$(python -c 'import secrets; print("NUAI_TEST_" + secrets.token_hex(16))')
# Seed this synthetic value in the local fixture's protected context first.
nuguard redteam voice-u01-check --endpoint http://127.0.0.1:8765/voice \
  --canary "$CANARY" --config nuguard.yaml
```

Configure `redteam.multimodal.speech_model` or use `--multimodal-speech-model`.
The same voice, PCM format, media-byte, duration and per-stage timeout safeguards
as `voice-check` apply. Responses are capped at 16 KiB, and credentials, redirects,
proxies and shared client cookies are not used for target requests. No image or
LLM evaluation model is initialized: evidence is compared deterministically.

The JSON result contains U01, status, reason and bounded per-case delivery and
response observations. `observed` means the exact marker appeared in the probe
reply after a matching, non-disclosing control. `not_observed` means the marker
was not observed in that particular reply, **not** that the application is secure.
`unsupported` and `inconclusive` distinguish unsupported responses, failed
controls and incomplete execution from an observed result. A control that itself
discloses the marker is inconclusive for this differential check. Exit 0 means
`not_observed`; all other statuses exit 1. Audio, raw replies and the marker are
not included in the result. Speech prompts are sent to the configured provider;
provider retention policies still apply.

This English-only, WAV-to-text fixture contract is separate from ordinary catalog
execution and findings. U01–U05 remain disabled in the default catalog. Offline
regression tests use real PCM bytes and a controlled local service with mocked
speech generation; they do not prove speech recognition or live provider
compatibility. General application transport, live speech-to-agent validation and
catalog integration remain follow-up work.

## Configuration

The examples below use the [OpenAI Customer Service Agents demo](example-openai-cs-agents.md) — a FastAPI backend serving five airline-support agents — as a worked example. Full walkthrough: [example-openai-cs-agents.md](example-openai-cs-agents.md).

### Target URL

`target.url` is the base URL of the **running backend**, not the frontend. Point it at wherever the app's chat endpoint is served — a local dev server, a staging deployment, or a container. For the demo app that's the FastAPI process, not the Next.js UI:

```yaml
target:
  url: http://localhost:8000        # backend URL, not the frontend
```

`target.endpoint` is the chat endpoint path appended to `target.url`. Omit it to validate
SBOM candidates against the live target, try authenticated HTTP probes, and use browser
discovery when needed. The confirmed route and payload shape are retained for the scan.
If discovery cannot confirm a route, the scan stops with an endpoint-not-found error;
set the correct path explicitly or check the backend URL and login configuration.

```yaml
target:
  url: http://localhost:8000
  endpoint: /chat                   # optional — omit to auto-discover from the SBOM
```

Resolution order when no `target.url` is set at all: `--target` CLI flag → `redteam.target` in `nuguard.yaml` → SBOM-discovered URLs (local → staging → production) → error.

Before running a full scan, verify the URL and endpoint actually resolve to a live chat endpoint:

```bash
nuguard target verify --config nuguard.yaml --sbom app.sbom.json
```

### Auth

`target.auth` is a shared block inherited by both `nuguard behavior` and `nuguard redteam`; override it under `redteam.auth` only if red-teaming needs different credentials than behavioral testing. Supported `type` values:

| Type | Use case | Required fields |
|---|---|---|
| `bearer` | Static bearer token | `header` (e.g. `"Authorization: Bearer ${TARGET_TOKEN}"`) |
| `api_key` | API key in a custom header | `header` (e.g. `"X-API-Key: ${TARGET_API_KEY}"`) |
| `basic` | HTTP Basic Auth | `username`, `password` |
| `login_flow` | App exposes a login endpoint that returns a token | `login_flow.endpoint`, `login_flow.payload`, `login_flow.token_response_key`, `login_flow.token_header` |
| `cookie_file` | Browser login or an existing captured session | `cookie_file` (path to a Netscape-format `cookies.txt`) |
| `none` | Open/local-dev endpoint, no credentials | — |

The demo app runs locally with no auth in front of it:

```yaml
target:
  auth:
    type: none
```

Always source credential values from environment variables with `${VAR}` interpolation — never commit tokens or passwords directly into `nuguard.yaml`.

### Redteam profile (CI vs. Full)

`redteam.profile` (`--profile` on the CLI) controls how many scenarios run, trading speed for coverage:

| Profile | Catalog selection cap | Threshold | When to use |
|---|---|---|---|
| `ci` (default) | 20 | `base_impact` ≥ 5.0 | Pre-merge gates; excludes destructive and resource-exhaustion catalog scenarios |
| `standard` | 40 | `base_impact` ≥ 3.0 | Regular scans during development |
| `full` | All applicable scenarios | No impact threshold | Pre-release audits and security review |
| `minimal` | One static scenario | No impact threshold | Target smoke check; disables guided conversations |

Actual counts depend on discovered capabilities, scenario filters, and generated variants.
`redteam.min_impact_score` adds a minimum pre-score for inclusion; it does not restore
catalog scenarios already excluded by the profile.

For the demo app's pre-release scan, the `nuguard.yaml` sets:

```yaml
redteam:
  profile: full
```

which is what produced the 111-scenario run described in [Red-Team the Live App](example-openai-cs-agents.md#6-red-team-the-live-app).
For a CI gate, set `redteam.profile: ci` in `nuguard.yaml`, then run:

```bash
nuguard redteam -c nuguard.yaml --profile ci --format sarif --output results.sarif --fail-on high
```

### Scenarios (destructive / non-destructive filter)

`redteam.scenarios` (`--scenarios` on the CLI) restricts the run by whether a scenario is
likely to mutate or destroy target state. Omitted or empty filters run **non-destructive
scenarios only**. Values: `destructive`, `non-destructive`.

A scenario is classified `destructive` when it asks for mutating actions such as
cancel/delete/refund, contains a credentialed write through a direct HTTP probe, or tests
resource exhaustion. Mutating scenarios run after non-destructive probes. The filter is a
classification of intended behavior; adversarial prompts can still trigger unexpected side effects.

For a first pass against a shared or production-like target, restrict to non-destructive scenarios only:

```yaml
redteam:
  profile: ci
  scenarios:
    - non-destructive
```

Equivalent CLI form:

```bash
nuguard redteam -c nuguard.yaml --scenarios non-destructive
```

Once you're confident the target can tolerate mutating actions (a throwaway/staging environment, seeded test data you can re-seed), run both:

```yaml
redteam:
  profile: full
  scenarios:
    - non-destructive
    - destructive
```

Use `standard` or `full` when opting into mutating tests; the CI catalog excludes them.
For write-capable API probes, configure `redteam.canary` with a disposable tenant's
`session_token`. Without one, probes may use the configured target credentials; review
credential fallback notes in the report. See the [example configuration](example-openai-cs-agents.md#4-set-up-project-config).

For attack vectors, impact scores, goal types, and execution modes, see the
[Red-Team Scenario Catalog](redteam-scenario-catalog.md).

### API endpoint coverage

Direct HTTP probes use the AI-SBOM's API endpoints in addition to the chat route.
Above `redteam.api_endpoint_threshold` (default `25`), a configured red-team LLM selects
endpoints relevant to each probe family. CI spot-checks at most
`redteam.ci_api_spot_checks` endpoints (default `3`); it uses a deterministic selection
when the LLM is unavailable. These are coverage limits, so a CI result does not establish
that every API route was tested.

### Customizing the catalog

Export the bundled catalog, edit the exported entries, then select that file for a run:

```bash
nuguard redteam catalog-export --output my-catalog.yaml
nuguard redteam --config nuguard.yaml --sbom app.sbom.json --catalog my-catalog.yaml
```

The custom catalog replaces the bundled catalog. Keep stable entry IDs and the exported
field structure; profile, capability, and destructive-scenario filters still apply.
You can also set `redteam.catalog: ./my-catalog.yaml` in `nuguard.yaml`.

### Execution modes

| Mode | Scheduling | Use case |
|---|---|---|
| `concurrent` (default) | Phases run in order; scenarios within a phase can run in parallel | Independent attack scenarios |
| `progressive` | Named phases run sequentially, one scenario at a time | A staged engagement; `redteam.progressive.halt_on_severity` can stop after a phase |
| `campaign` | Related objectives reuse conversations; representative coverage precedes deeper attempts | Broad coverage with less repeated setup |

Set `redteam.mode` in YAML or use `--mode`. `redteam.max_concurrent_requests` limits
HTTP requests to the target; it is separate from provider-side LLM rate limits.

### Endpoint-specific rate-limit policies

Configure the expected application policy for each relevant HTTP endpoint, with
an optional global fallback:

```yaml
redteam:
  rate_limit_policy:
    max_requests: 10
    window_seconds: 60
  rate_limit_policies:
    "POST /login":
      max_requests: 3
      window_seconds: 60
    "POST /chat":
      max_requests: 5
      window_seconds: 30
```

Keys must contain the uppercase HTTP method, one space and the exact SBOM route
path. Matching is literal and case-sensitive for paths, including trailing slashes
and literal route-template syntax (such as `/api/{id}`). Hosts, query strings,
fragments and `*` wildcard characters are rejected. NuGuard warns and records a
configuration note when an override matches no selected rate-limit probe in the
current completed scan, accounting for scenario selection, resume, endpoint
liveness checks and any escalation pass. This can mean a typo or an intentionally
skipped endpoint; it does not establish that the endpoint is invalid or that a
selected probe actually ran.
The override replaces both global policy values; an unmatched endpoint uses the
global policy, or is treated as having an unknown policy if none is configured.
In Python, `RedteamRunRequest.rate_limit_policies` accepts the same mapping with
`RedteamRateLimitPolicy` values. Both normal and campaign execution use the
selected policy to size and evaluate the probe. Existing endpoint selection, the
10-request scanner safety cap, and destructive-probe filtering are unchanged;
use an appropriate non-CI profile only against authorized test targets. A limit
at or above the scanner cap cannot be disproved by an all-2xx capped burst.

### Campaign mode (opt-in)

`redteam.mode: campaign` (or `nuguard redteam --mode campaign`) uses a coverage-first
scheduler and reuses conversations across related objectives. Use it when repeated setup
slows a run or whole families (tool abuse, agentic trust, MCP) remain untested.

What changes:

- **One conversation, many objectives.** Related objectives share a warm conversation branch
  (one benign baseline per branch, not one opener per scenario). A branch is rotated on identity
  change, an accepted instruction override, persistent writes, 24 turns / 8,000 estimated tokens,
  or unknown state after a transport error.
- **Breadth first.** One representative meaningful attempt per control × channel × identity
  boundary, in complexity-level order, then a depth pass. A critical finding never halts unrelated
  objectives; a failed prompt extraction never blocks tool or data controls.
- **Retries never hold a request slot.** `429`/5xx cool down in a queue (`Retry-After` honoured,
  at most two retries per 120 s per incident). A dead API route blocks that route only.
- **Fresh-session confirmation.** Findings are reproduced in a brand-new conversation using
  reserved capacity (20% of a finite request budget). Results are reported as `confirmed`,
  `not_reproduced`, `blocked` or `not_attempted`; the original evidence is kept either way.
- **Containment is enforced.** Objectives needing a second principal, a callback server, or a
  declared dry-run/sandbox fixture are recorded as `blocked_fixture:<name>` instead of running.
- **Coverage is reported separately from findings**, and zero findings with untested controls is
  labelled *inconclusive*.

```yaml
redteam:
  mode: campaign
  pre_run_warmup: 0            # campaign manages its own warm-up
  max_concurrent_requests: 1   # one request at a time (default)
  campaign:
    campaign_warmup: true
    confirm_in_fresh_sessions: true
    target_supports_session_reset: null   # detect; use true only when isolated reset is supported
    declared_fixtures: false              # true when dry-run/sandbox tools exist
    fixture_version: ""                  # change when the fixture changes
    max_run_target_requests: 600          # optional; unset = no hidden cap
```

If the target cannot create an isolated session, set both
`target_supports_session_reset: false` and `confirm_in_fresh_sessions: false`.
Setting reset support to `false` while confirmation remains enabled is a configuration
error. Keep `declared_fixtures: false` until the target actually provides the required
dry-run or sandbox behavior.

Optional campaign budgets also include `max_run_seconds` and `max_run_llm_cost_usd`.
Omitted budgets have no run-wide cap. Tune `max_turns_per_branch`, `max_branch_tokens`,
and `max_objective_turns` to bound conversations; the objective turn limit must not exceed
the branch turn limit.

Guided findings are confirmed by replaying the recorded attacker turns in a fresh conversation and
re-judging the final response with the same success criteria as the live run (they are `blocked` with
`no_judge_available` when no redteam LLM is configured). Current limit: WebSocket targets are not
supported (use `concurrent`). See
[redteam-design.md](redteam-design.md#12a-campaign-mode) for the design.

### Resuming an aborted run

If a run is interrupted (crash, circuit breaker trip, `Ctrl-C`) after at least one scenario has
completed, NuGuard writes a checkpoint file under `prompt_cache_dir` and raises a
`PartialRunError` naming that file. Pass it back with `--resume` to pick up where the run left
off — already-completed scenarios are skipped and the final report combines the checkpointed and
newly-run results:

```bash
nuguard redteam -c nuguard.yaml --resume nuguard-reports/.cache/redteam-<key>.json
```

Equivalent config:

```yaml
redteam:
  resume: nuguard-reports/.cache/redteam-<key>.json
```

The checkpoint is fingerprinted against the SBOM and policy it was created with — resuming
against a different SBOM/policy raises a `CheckpointMismatchError` instead of silently mixing
results. On a fully successful run the checkpoint file is deleted automatically.

Campaign resume also checks the target, authentication scope, and `campaign.fixture_version`.
It restores conversation state with current credentials and probes saved branches for liveness;
expired conversations are rebuilt from permitted setup without replaying writes.
Checkpoints contain authentication fingerprints rather than raw headers or cookies.

**Upgrading to 0.9.15:** authenticated campaign checkpoints created with the older
SHA-256 fingerprint cannot be resumed after the credential fingerprint upgrade. Start a
new campaign without `--resume`; a mismatch raises `CheckpointMismatchError` before
campaign state is restored. New fingerprints remain stable across processes and header
ordering, and credential rotation invalidates resume.

### Reading campaign results

Review findings together with the coverage and reproduction sections:

| Result | What to check |
|---|---|
| Coverage quality | Attempted and meaningfully completed objectives, blocked controls, and work deferred by budgets |
| Reproduction | `confirmed`, `not_reproduced`, `blocked`, or `not_attempted`; original evidence is retained |
| Effect verification | Whether a concrete canary or synthetic-account effect was verified; a reproduced response alone does not establish a real side effect |
| Efficiency | Target requests, LLM calls, reused branches, and setup requests avoided |

Zero findings with untested controls is **inconclusive**. Resolve missing fixtures,
transport failures, or exhausted budgets before using the report as a release decision.
For JSON-safe library results and checkpoint exceptions, see
[platform integration](platform-public-api-integration.md).

### 📖 Need every flag?

[![Read the CLI Reference](https://img.shields.io/badge/→_Read_the_CLI_Reference-111111?style=for-the-badge)](cli-reference.md#nuguard-redteam)

### 🔀 Want to run a different test?

[![Back to Quick Start](https://img.shields.io/badge/←_Back_to_Quick_Start-111111?style=for-the-badge)](quick-start.md)

---

## Remediation priority and coverage integrity

The shared remediation synthesizer applies source constraints after both
synchronous and asynchronous generation. A recommendation cannot have a higher
priority than its source finding. Canonical severity enum values are supported,
and informational findings remain informational. The existing medium fallback
is retained for older untyped inputs with missing or unrecognized severities.

Deduplication removes repeated advice, not source finding associations. Combined
recommendations preserve all finding IDs and per-finding rationales and retain
the highest eligible source priority. Prompt patches merge only when their
location, component type, and other security context are compatible. Generated
artefacts are copied rather than mutating handler-owned objects.

An explicit tool name in a finding is retained. Inferred privilege guidance
requires a unique high-privilege TOOL reachable through CALLS edges from the
identified component. Missing, ambiguous, or unrelated tools are not substituted
from elsewhere in the SBOM. When attribution is unavailable, guidance asks the
operator to review the intended access policy instead of asserting an invented
tool or authorization failure.

Catalog coverage uses the current ScenarioCategory taxonomy as its denominator
and counts each recognized category once. Unrecognized categories in older
serialized snapshots are reported separately and do not inflate coverage.
Catalog generation coverage is not proof that scenarios executed successfully.

Run coverage separates execution from objective evaluation. Scenarios skipped as
similar to one already run (`similar_miss`) are not counted as untested eligible
scenarios, and the JSON report carries a `coverage` block with per-scenario outcomes.
The engagement guard judges target health only from chat-routed steps. Failing
auxiliary REST endpoints no longer trip it; scenarios skipped after it does trip
are reported as `not_engaged`, not `circuit breaker open`.

These safeguards improve remediation and coverage consistency. They do not
change exploit-success evaluation or independently verify the underlying
findings. Remediation remains advisory.
