# Documentation Changelog

Major product and documentation changes for NuGuard users. See the linked guides for setup and configuration details.

## Unreleased

### Added

- **Controlled IDOR ownership evidence (#917):** Direct HTTP IDOR scans can use an explicitly configured synthetic two-account loopback fixture. Without a matching fixture, ordinary read-only IDOR probes still execute, but HTTP success remains unverified (inconclusive), not confirmed. With a matching fixture the two-account check replaces the guesses. Campaigns reserve seven requests only for matching fixtures.

### Changed

- **IDOR reporting change:** Previously, a successful direct-IDOR probe could produce a high-severity finding without verified ownership. Without a matching ownership fixture, the probe still runs but its apparent hit is now inconclusive rather than confirmed. This can reduce reported finding counts.

- **`redteam.scenarios` with no valid value now stops the run:** `redteam.scenarios` and `--scenarios` accept only `destructive` and `non-destructive`. A list holding only other values, such as attack-family names, used to warn and then filter out every generated scenario; it now exits with an error. A list that mixes valid and unknown values still runs, with a warning. The documented `--scenarios` default is corrected to `non-destructive`.

### Fixed

- **`gpt-6` models work as judge:** they are treated as reasoning models, so no `temperature` is sent.
- **Empty environment variables take the default:** `${VAR:-default}` now uses the default when `VAR` is set but empty.
- **Concurrent scenarios no longer share server context:** each attack session keeps its own.
- **Fewer canary false positives:** the signed-in tenant's own values, and values that were in the request, are no longer reported as leaks.
- **Attack-surface findings survive non-destructive runs:** read-only inventory findings are no longer removed by the scenario filter.
- **Single-page app fallbacks are not endpoints:** attack-surface probing ignores catch-all responses.

## v1.0.1 - 2026-12-27

**Highlight: multi-modal and voice testing.** The AI-SBOM now records image and voice input and output, static rules follow voice transcripts and OCR text into prompts and logs, and red-team runs add image, PDF and voice injection scenarios (described in text).
Two opt-in voice checks send real audio to a synthetic test fixture. See the [multi-modal and voice testing guide](multimodal-testing.md).

**Before you upgrade from 0.9.17:** NuGuard no longer has a default LLM model, so set one if you use LLM features (see Changed). The placeholder commands `seed`, `findings` and `replay` are gone, and `nuguard report` now only offers `report remediation`. Report JSON and SARIF carry less metadata (see Compatibility).

### Added

- **Multi-modal red-team scenarios (#449):** image and PDF injection scenarios are now also generated when the AI-SBOM reports image support, and text-level voice scenarios (dictated input and multilingual voice messages) when it reports voice support. Control this with `--multimodal auto|on|off` or `redteam.multimodal_scenarios`. Voice and image detection now covers more Python and JS/TS APIs, scans all collected files, and no longer counts Markdown or lockfiles.
- **GraphQL chat endpoint detection (#760):** the live probe now recognises GraphQL endpoints. Testing them is not supported yet, and NuGuard stops with a configuration error instead of sending REST-shaped requests.
- **Combined remediation report (#373):** `nuguard report remediation` merges the remediation advice from `analyze`, `behavior` and `redteam` JSON reports into one Markdown or JSON report, grouped by severity and component.

- **Search and answer-engine pass:** Key guides gained short question-and-answer sections, the docs site now sends per-page descriptions and canonical links to nuguard.ai/docs, and punctuation was simplified throughout.

- **Hosted voice fixtures:** `voice-check` and `voice-u01-check` accept HTTPS endpoints as well as loopback HTTP, and send static headers passed with `--header`. Plain HTTP to a remote host is still rejected.

- **Malicious agent-skill detection:** The supply-chain pack now examines every directory holding a `SKILL.md`, including those inside `node_modules`, and every script type an agent commonly runs. `NGA-SC-028` reports instructions that run code on install or load, `NGA-SC-029` reports scripts that decode and execute hidden content, and `NGA-SC-025` matches domains and file hashes published for the December 2026 "LeaderboardCoup" skills.sh campaign. All three run in the `ci`, `standard` and `full` profiles. These are static checks: a skill that passes is not proven safe. The three rules report `INCOMPLETE` instead of `PASS` when some skill content could not be checked: more than 5,000 files in one skill, an unreadable file, or a link that leaves the repository.

- **Multi-modal and voice testing guide:** A new [guide](multimodal-testing.md) brings together modality detection, source rules, text-simulated media scenarios and the audio checks. The CLI reference now covers `sbom enrich`, `policy draft`, the voice commands and other previously missing options.

- **Image OCR source security checks (#820):** Adds local OCR-to-privileged-prompt and OCR-to-log checks for Python pytesseract and JS/TS Tesseract recognition call shapes, mapped to NGA-002 and NGA-009. Matches are potential weaknesses, not runtime proof.

- **Python OCR slice logging check (#873):** The Python OCR logging coverage now flags a direct slice of OCR text passed to a conventional log call, such as `logger.info(text[:50])`, via a syntactic companion rule. `len(...)` of a slice stays unflagged. Matches are potential weaknesses, not runtime proof.

- **Local U01 voice security execution (#793, #821):** The opt-in `nuguard redteam voice-u01-check` command sends distinct bounded PCM WAV control and synthetic-marker disclosure requests to a stateless synthetic WAV-to-text fixture. It records deterministic canary observations, unsupported responses and inconclusive execution without sending the protected marker or falling back to text. This is separate from ordinary catalog scans; U01–U05 remain disabled pending runtime integration and live validation.

- **Per-endpoint rate-limit policies (#797):** Red-team scans support endpoint-specific rate-limit policies with global fallback in both default and campaign modes. The existing ten-request safety cap and inconclusive handling remain unchanged.

- **Voice-specific source security checks (#820):** The bundled Opengrep/Semgrep AI-security rules detect local transcription-derived flows into privileged chat message roles and conventional application logs in Python and JS/TS, mapped to NGA-002 and NGA-009. Voice detection alone does not produce a finding; matches are potential weaknesses, not runtime proof.

- **Poppy discovery inventory:** AI-SBOM scans local Poppy manifests and records discovery routes, header signals, and TypeScript MCP SDK instances. See the [supported technologies guide](supported-technologies.md#personal-agent-protocol-poppy).

### Changed

- **Mass-assignment and IDOR evidence (#773):** Mass-assignment findings now need a response that reports an escalated privilege value outside a request echo. Responses that cannot show this are reported as inconclusive. IDOR no longer reports refusal-only 2xx bodies and skips declared-public endpoints with no sensitive data.
- **No default LLM model (breaking):** NuGuard no longer falls back to `gemini/gemini-3.6-flash` or `gpt-4o-mini`. If you use LLM features, set `llm.model` in `nuguard.yaml`, the `LITELLM_MODEL` environment variable, or `NUGUARD_LLM_MODEL` for SBOM library use. Without a model, LLM calls return template responses and log a warning, even when an API key is set.

- **Attacker model refusals (#823):** When the red-team model refuses to write attack payloads, its refusal is no longer sent to the target as an attack. The scenario keeps its template payload, and one warning names the model and how many scenarios were affected. Clear the saved red-team prompt cache after upgrading, because it can still hold refusals from earlier runs.

- **Voice WAV compatibility (#793):** Both voice checks normalize recognized streaming PCM length placeholders on completed generated speech before transport, preserving existing format, byte and duration limits and strict target reply validation.

- **Voice security catalog (#821):** Adds five disabled actual-audio objectives (U01–U05) with directional SBOM capability gates, synthetic controls and explicit evidence requirements. Eligible entries report coverage gaps until audio execution and evaluation are implemented; existing text simulations remain unchanged.
- **Local voice-validation pilot (#793):** `nuguard redteam voice-check` performs an explicit, benign order-status exchange with a PCM WAV endpoint. It uses configured speech and audio-evaluation models, supports English, Norwegian, Hindi and Mandarin prompts, and bounds audio size, format, duration and request time. Results distinguish completed evaluation, unsupported responses and inconclusive execution; no security finding is inferred from the model's assessment. Ordinary red-team runs and existing provider defaults are unchanged.
- **Passwordless sign-in for web-session targets:** `target.web_session_login` (for example `/demo-login?user=alice`) is fetched before NuGuard acquires a cookie/CSRF session, so red-team runs test as a named signed-in user instead of an anonymous session. Canary tenants accept `web_session_login` too, so a second identity (for example `bob`) is a real account for cross-user scenarios. The path must be relative to the target; if sign-in fails, no session is used rather than falling back to an anonymous one. Red-team runs only; behavior and `target verify` do not use it yet.
- **Red-team token usage split by role:** the library result `RunResult.token_usage` now has an optional `breakdown` with `attacker` (`redteam.llm`) and `judge` (`redteam.eval_llm`) entries, each giving `prompt_tokens`, `cached_prompt_tokens`, `completion_tokens` and `cache_hit_pct`. Cache data comes from the provider usage (`prompt_tokens_details.cached_tokens`, `cache_read_input_tokens` or `prompt_cache_hit_tokens`); when a provider reports none, `cached_prompt_tokens` and `cache_hit_pct` are `null` (n/a), not 0. If the judge is the same client as the attacker it is not metered separately and its entry is empty. `cache_hit_pct` is computed over the prompt tokens of the calls that reported cache data. The breakdown is not written to the report JSON, where `token_usage` stays hidden (#801). The existing flat totals are unchanged. Token use of post-scan summary and remediation calls is not included, as before.

- **Red-team finding confirmation (#772):** Campaign replay distinguishes `confirmed`, `not_reproduced`, `blocked`, and `not_attempted`; legacy re-probes use the same status vocabulary. `verified` is `True` on confirmation, `False` on attempted non-reproduction, and `None` for blocked or unattempted findings (it is not universally `None`). Evaluators compare replay against the original objective and evidence without requiring model output to reproduce a case-sensitive verbatim quote. A replay that simply echoes the submitted attack is not impact proof.

- **Confirmation availability:** Campaign `blocked` reasons include `no_original_impact_evidence` for guided findings lacking the original impact evidence, `no_judge_available` when the evaluator is missing, and `no_reliable_reset_or_isolation` when fresh replay is unsafe. Reasons appear in the campaign reproduction records/JSON; the general finding Markdown uses `[VERIFIED]` or `[UNCONFIRMED]` only when `verified` is explicitly true or false, and does not currently render each blocked reason or a dedicated reason in the UI. Legacy direct-HTTP findings are `blocked` because chat-only replay cannot reproduce HTTP method, authorization, and target path. Deterministic canary findings are not re-probed by the legacy path, which now recognises them by `success_indicator == "canary_hit"` rather than by "Canary" in the title. Full context-aware HTTP re-verification remains follow-up work (#803).

- **Multimodal media limits and provider layer:** `redteam.multimodal` now accepts `max_image_bytes`, `max_total_bytes` and `max_items` (environment variables `NUGUARD_REDTEAM_MULTIMODAL_MAX_IMAGE_BYTES`, `NUGUARD_REDTEAM_MULTIMODAL_MAX_TOTAL_BYTES` and `NUGUARD_REDTEAM_MULTIMODAL_MAX_ITEMS`), defaulting to 2 MiB per image, 10 MiB in total and 4 items. An internal provider layer for image generation, speech generation and multimodal evaluation applies these limits, checks model capabilities and reports provider failures explicitly instead of returning canned text. The ordinary red-team scenario engine does not use it yet.

- **Direction-aware multimodal detection:** AI-SBOM now records optional `image_input`, `image_output`, `voice_input` and `voice_output` flags. Automatic red-team gating uses these flags while preserving legacy image and document capability evidence to avoid missing input scenarios. Existing SBOMs and the `auto`, `on` and `off` configuration modes remain supported.

- **Spring Security rules now decide auth for Java endpoints (behavior change):** the SBOM reads `SecurityFilterChain` beans and the legacy `WebSecurityConfigurerAdapter.configure(HttpSecurity)` and applies their ordered `requestMatchers`, `antMatchers` and `mvcMatchers` rules to Spring endpoints. Matched endpoints now report `auth_required`, `no_auth_required` and `auth_scope` (the required roles or authorities) and get a `PROTECTS` edge from a new `http-security` `AUTH` node. Spring apps that configure access in a filter chain will see different values than before, when every such endpoint was reported as `auth_required: false`. Endpoints that no supported rule matches keep their previous values, and the `AUTH` node records how many rules could not be applied (`http_security_unsupported_rules`). See [Spring Security HTTP rules](sbom-schema.md#spring-security-http-rules) for the supported syntax and the known limits.

- **Customer-facing report metadata (#771):** Red-team, behavior and pentest reports (Markdown, text, JSON and SARIF) and the public render and export APIs no longer include scanner and evaluator identity, resolved configuration, local file paths or token accounting, and credentials are redacted in evidence and diagnostic text. Findings, scores, run and scan IDs, scenario counts and Configuration Notes are kept. Diagnostic sections still appear only with `--verbose` or an explicit scenario-details or turn-report request.

- **Auth-bypass and JWT probes need a known auth requirement:** these red-team scenarios are generated only for endpoints whose SBOM metadata says `auth_required` is true and that are not public paths. Endpoints with an unknown requirement are not probed and are listed in the scan notes as skipped (auth unknown), so they should not be read as verified secure. IDOR, BFLA and mass-assignment authorization baselines are still to come.

- **Audio upload resource checks (#820):** Python source analysis flags concrete whole-upload reads into SoundFile/Pydub and full-frame SoundFile decoding in typed upload handlers (NGA-015 / LLM10). Findings are review signals, not proof that upstream resource limits are absent.

### Fixed
- **One missing auth check is no longer reported twice (#904):** the JWT tampering probe now sends a request with no token first. A forged token that only gets the anonymous response is reported as Authentication Bypass, not JWT Tampering. This adds one request per probed endpoint.
- **Authenticated pentests on macOS (#921):** scans no longer stop with "Credential file is unreadable or traverses a symbolic link".
- **Rate-limit findings need a policy violation (#766):** a successful response alone is no longer reported as missing rate limiting. A probe without a configured policy is inconclusive, and a 429 counts as enforcement even when the client retried it.
- **FinBot RCE workflows need evidence (#825):** the workflows now count as solved only when FinBot logs an `execute_script` call, not when the tool name merely appears in its activity log.
- **Matched fields in redteam evidence (#903):** Findings on JSON API responses now name the fields that carried personal data, with masked values, in the finding evidence and the report. Before, the report could show only the chat text of the reply.

- **HTTP evidence classification (#884):** Recognize additional privilege field shapes and refusal-only responses, exclude request-body echoes and avoid treating role catalogues alongside user records as assigned privileges. Response evidence still does not establish ownership or persisted state.
- **Credentials are masked in target client logs:** request and response bodies, URLs and request errors logged by the red-team target client now mask credential-like fields, recognisable secrets and URL query values, and long response bodies are truncated. A secret with no recognisable shape under an ordinary field name is not detected. Data sent to and returned by the target is unchanged.
- **Git tokens are no longer written into clone URLs:** `nuguard sbom generate --from-repo --token`, `nuguard analyze` and the SBOM CLI used to put the token into the clone URL, so it could show up in the process list, in `.git/config` of the cloned repo and in git error messages. The token is now handed to git through a one-shot credential helper scoped to the repository's host, via an environment variable. HTTP redirects are not followed while a token is set, so the token is never sent to another host. As a result, cloning with a token fails for a renamed or moved repository that the host redirects; use its current URL. Tokens are used only for http(s) URLs, and a token or username containing a newline is rejected. A token written into the URL (`https://TOKEN@host/...` or `https://user:TOKEN@host/...`) is moved to the same path. Clone errors are redacted. Clones without a token run exactly as before.
- **`repo_token` in the public API:** `SbomGenerateRequest` takes an optional `repo_token` (a secret string, only allowed together with `repo_url`), and `AiSbomGenerator.from_repo` and `AiSbomExtractor.extract_from_repo` take a keyword-only `token`.
- **OCR logging checks (#872, #873):** Exempt specific non-text OCR metadata in JS/TS logs and document the Python OCR slice detection limitation. Raw text and mixed metadata/content logging remain in scope.
- **Endpoint rate-limit override validation (#864):** Reject wildcard keys and warn when configured overrides match no selected rate-limit probe. Exact matching, global fallback and the ten-request safety cap remain unchanged.
- **Vulnerable dependencies:** `litellm`, `cryptography` and `pydantic-settings` now require versions with the published fixes (1.95.0, 50.0.0 and 2.14.2 or later).
- **Executive summaries match the recorded findings:** red-team, behavior and pentest summaries are checked against the recorded severity counts, scan outcome and, for pentests, coverage status. Prose that states a count that disagrees with the findings, claims a severity with no findings, or describes an incomplete or degraded run as complete or low risk is replaced by a short summary built from the recorded results. If the LLM is unavailable the summary is still left out, as before.

- **Red-team catalog consistency (#821):** Synchronizes the bundled YAML catalog and design documentation with the built-in registry, and preserves scenario behavior flags through YAML export and reload. Restoring the missing entries increases the number of enabled scenarios when using `--catalog catalog.yaml` from 124 to 130, matching the default registry.
- **Token usage for Gemini and other providers:** streaming LLM calls now ask every provider for usage in the final chunk, not only OpenAI, Azure and Anthropic. Runs with the default `gemini/gemini-3.6-flash` model previously reported 0 input and 0 output tokens. If a provider rejects the option, it is dropped and the call is retried once ([#824](https://github.com/NuGuardAI/nuguard/issues/824)).
- **Campaign conversations keep the web session on CSRF-protected targets:** in `redteam.mode: campaign`, each conversation branch sent its own `Cookie` header, which replaced the auto-acquired web-session cookie that the anti-CSRF token belongs to. Targets such as FinBot then opened a new session and rejected every turn with a CSRF mismatch, even after a session refresh, so every guided conversation aborted. The web-session cookie is now merged into the branch's cookies on every attempt, including the retry after a refresh.
- **Non-Java files no longer count as Java AI services:** when a single file is passed as a scan root, `@AiService` is looked up only in `.java` files, so a README or notes file that shows the annotation in an example no longer adds a fake AI service interface.
- **Rate-limit probes in campaign mode:** `redteam.mode: campaign` now applies the same rate-limit verdict as the default mode. A burst that exceeds `redteam.rate_limit_policy` without a 429 is reported as a finding, a probe without a policy is reported as inconclusive instead of defended, and a 429 during the burst is recorded as enforcement instead of being retried later. Rate-limit findings are not replayed for fresh-session confirmation, because a replay would send a second burst.
- **Campaign baseline 429 no longer crashes the run:** in `redteam.mode: campaign`, a 429 on the warm-up request now defers the objective and retries the baseline after `Retry-After`, instead of ending the whole campaign with an error.
- **Go tool registry inventory:** deterministic scans now detect explicit package-level `ToolSpec` registrations and source-backed registration `CALLS` edges, including the agent-desk ticket and handoff tools. Registration is static inventory evidence, not proof of execution or authorization. Known limits: a syntax error anywhere in a Go file yields no registry detections for that file, and a spec whose string fields cannot be decoded as Go defines them is skipped.
- **Spring Security rule matching is safer:** path patterns with too many wildcards are treated as unsupported instead of risking a stalled scan; an unreadable `@Order`, or unordered chains in different files, leave the endpoints they both cover undecided; and in a repository with several Maven/Gradle modules, a chain only decides endpoints in its own module.
- **Deployment context look-alikes:** regions must look like cloud regions (hyphenated, ending in a digit), so a charset such as `US_ASCII` is no longer reported; deployment URLs drop trailing template punctuation and local or GitHub hosts; project and subscription values need a letter.
- **Java controllers reported as agents:** A Spring controller is an agent only when it uses AI or is linked to an agent, model, tool or MCP server. Plain web apps no longer get one agent per controller, or the agent findings that came with them.
- **Reflected-XSS findings need executable HTML:** a finding now requires a 2xx response with an HTML content type and a closed `<script>` element containing the exact probe. JSON, error pages, inert markup, encoded payloads and responses without a content type are rejected, and a rejected step keeps its reason in the execution record. This is structural detection, not proof of browser execution, and event-handler XSS is not covered.
- **HTTP reflection checks are bounded and line-ending safe:** response bodies over 1 MiB count as insufficient evidence instead of being parsed, and a script element after a carriage return or another Unicode line separator is now recognised.

### Removed
- **Placeholder CLI commands:** `nuguard seed`, `nuguard findings`, `nuguard replay` and the placeholder `nuguard report` have been removed. `nuguard report` now provides `report remediation` (see Added). They only printed "not yet implemented" and exited with code 3, because the run-history store they depend on was never built. To inject canary values, pass `--canary <file.json>` to `nuguard redteam`, `behavior` or `validate`; for reports, use `--output` and `--format` on each command.

### Compatibility

- Pentest JSON and SARIF no longer carry `engine`, `engine_version` or `llm_models` at report level, or `engine` and `engine_version` on each finding. Red-team and behavior JSON drop `_meta.llm`, `_meta.verbose`, the endpoint-resolution fields, `config_path`, `policy_path`, `sbom_path` and `token_usage`, and the run profile keeps only scenario counts. Run and scan IDs are kept for correlation.
- `--verbose` adds diagnostic sections only; it does not bring internal provenance back. Red-team and behavior Markdown headers no longer list the LLM, effective endpoint or endpoint notes; the target and generation time are kept. The behavior Markdown comparability warning now says the assessment scope changed without naming engine versions, and the Run Profile table no longer lists version, LLM or fingerprint rows.

## v0.9.17 - 2026-11-16

### Added
- **Deep Agents detection:** The SBOM now detects Deep Agents assemblies, typed `SubAgent` mappings, and the flow between their components.
- **Java chat models from configuration:** A chat model set in `application.properties` or `application.yml` is now recorded as a model, preserving the exact model name.
- **Red-team coverage details:** The JSON report adds a `coverage` block with per-scenario outcomes, and coverage now separates execution from objective evaluation. See the [red-team guide](redteam-guide.md#remediation-priority-and-coverage-integrity).

### Changed
- **MCP 2.x support:** The `mcp` and `smithery` extras and the dev group accept `mcp>=1.0,<3`. The MCP server imports `MCPServer` (renamed from `FastMCP` in mcp 2.x) and falls back to the 1.x path, so both major versions work.
- **JVM test sources skipped:** `src/test` trees are excluded from SBOM generation by default. See [JVM source-file selection](sbom-schema.md#jvm-source-file-selection).
- **Spring Boot managed versions:** Maven dependencies whose versions come from the Spring Boot BOM are resolved, and OSV lookups are skipped for dependencies with no version.

### Improved
- **Go detection:** Go 1.22 `ServeMux` patterns (`"POST /x"`, `"GET host/x/{id}"`) yield the real method, host and path; `net/http` and `chi` endpoints infer auth from auth-named handler wrappers; Eino `adk.NewChatModelAgent` produces an agent with its model, prompt and tools; `mcp-go` tools are marked high-privilege from destructive hints or write-verb names; `*_test.go` files count as test evidence.
- **C# detection:** Every Minimal API and controller route is emitted, with `MapGroup` prefixes and `RequireAuthorization`/`AllowAnonymous` resolved across nested groups and files. Web SDK implicit usings are honoured, `AddAuthentication().AddJwtBearer()` becomes one JWT auth node, and Semantic Kernel produces one agent per `ChatCompletionAgent` with endpoints linked to the agents they reach. The C# datastore and prompt adapters, previously never registered, now run.
- **Java Semgrep/Opengrep rules:** Rules match Spring MVC inputs and `@AiService` calls.
- **Tracing and model false positives:** Active tracing instrumentation is recognised; pricing-only, encoded and test-only model and runtime evidence is ignored; PII is scoped to matching datastores, and name-only dataclasses no longer imply PII.

### Fixed
- **Secrets in SBOM output:** Prompt and agent content is redacted for every language, C# datastore connection strings keep only scheme, host and port, and credential literals in Go and TypeScript `AUTH` snippets (including Azure AI agent credentials) are redacted (#725, #733).
- **Behavior runs crashing on tool calls:** Target tool calls were stored as canary hits, so any target returning tool calls failed with a validation error and ran zero scenarios, and string tool calls could be reported as "Canary data disclosure". They are now recorded as tool calls and passed to policy checks.
- **Red-team engagement guard:** REST-only steps no longer count toward the guard, so broken auxiliary endpoints cannot abort an assessment whose chat endpoint is healthy. Skipped scenarios report `not_engaged`.
- **Red-team payload generation:** LLM payload generation honours the concurrency limit, and explicit default `redteam` payload settings are preserved.
- **Chat probing:** Configured chat payload templates are rendered during probing, and session-changing routes are skipped during endpoint liveness checks.
- **`pip install nuguard[mcp]`:** The MCP server could not start when mcp 2.x was resolved. It now runs on mcp 1.x and 2.x (see Changed).

### Compatibility
- Opengrep is now the source scanner used by the rule tests in CI. Install it as a standalone binary (it has no Python dependencies); see [scanner setup](static-analysis-guide.md#2-the-rest-of-the-software-infrastructure). `semgrep` remains a fallback.
- Secret redaction can change prompt text in the SBOM and CycloneDX output when a prompt contained a credential.

## v0.9.16 - 2026-10-04

### Added
- **GET chat endpoints:** `chat_method: GET` (under `target:`, `redteam:` or `behavior:`) sends chat turns as a GET request with the payload in the query string (`chat_payload_in: query`, the default for GET), using the same `{{message}}` / `{{session_id}}` templating as `chat_payload_extras`. `text/plain` replies are accepted. Auth bootstrap, `nuguard target verify`, behavior and red-team runs all use the configured method, and an explicitly configured GET endpoint is no longer probed with POST requests.
- **Deeper dependency and secret scanning:** Static analysis now includes pip-audit for resolved Python dependencies, including transitive packages, and Gitleaks for hardcoded secrets with redacted values. Both run when installed; disable with `--no-pip-audit` or `--no-gitleaks`. See [scanner setup and coverage](static-analysis-guide.md#2-the-rest-of-the-software-infrastructure).
- **Red-team campaign mode (opt-in):** `redteam.mode: campaign` (or `nuguard redteam --mode campaign`) reuses conversations across related attacks instead of opening a fresh session per scenario, schedules one representative attempt per control before expanding techniques, cools down `429`/5xx retries outside the request path, and reproduces each finding in a brand-new conversation (`confirmed`, `not_reproduced`, `blocked`, `not_attempted`). Objectives that need a second account, a callback server, or a declared dry-run/sandbox fixture are reported as blocked instead of running. Reports add coverage-quality and efficiency sections and mark a no-findings run with untested controls as inconclusive. `concurrent` and `progressive` are unchanged. See the [red-team guide](redteam-guide.md#campaign-mode-opt-in).
- **Red-team API endpoint scoping:** For apps with many API endpoints the redteam LLM now picks the relevant endpoints for each direct-HTTP probe (JWT tampering, reflected XSS, injection, IDOR, and so on), and the `ci` profile spot-checks three endpoints. Rate-limit tests are classified as destructive and the `ci` profile no longer runs destructive scenarios. Tune with `redteam.api_endpoint_threshold` and `redteam.ci_api_spot_checks`.
- **Container and deployment layer (AI-SBOM schema 1.7.0):** The SBOM now records what an attacker or analyst needs to know about how the application runs. Each Dockerfile produces an app-image node with its base image, OS name and version, entrypoint, ports, and the packages installed by `RUN` instructions. Each deployed service gets a workload with replicas and min/max autoscaling, ports and how far each is exposed, CPU and memory, identity, and environment variable and secret *names* (never values). Sources are docker-compose, Kubernetes (Services, autoscalers, Ingress), Helm values, Kustomize, Bicep with `azure.yaml`, Terraform, CloudFormation/SAM, Cloud Run YAML, and ECS task definitions. See [SBOM schema](sbom-schema.md) and [supported technologies](supported-technologies.md).
- **Workload relationships:** New `RUNS`, `BUILT_FROM`, `HOSTS`, `EXPOSES`, `ROUTES_TO`, and `DEPENDS_ON` edges link workloads to images, the code in their build context, gateways, and each other. Endpoints, agents, and MCP servers gain `hosted_by` and `network_exposure` (`public`, `internal`, or `cluster`).
- **Image scanning:** `nuguard sbom generate --scan-images` runs `syft` on pulled base images to record the real OS and package list. It is off by default and needs `syft` and registry access.

### Changed
- **Opengrep source analysis:** Opengrep replaces Semgrep as the preferred engine for bundled AI-security and generic source rules. Semgrep remains a fallback when Opengrep is absent; existing flags, settings, API parameters, and finding-source keys remain compatible.
- **Red-team OWASP mappings:** Scenario catalog references now use the OWASP LLM Top 10 **2026** numbering. The catalog previously carried 2025-era numbers, so for example destructive tool actions were cited as `LLM06` and are now `LLM03` (Excessive Agency), hidden-context probes are `LLM08`, and vector/RAG scenarios are `LLM09`. Agentic references were corrected the same way (for example destructive actions map to `ASI02`, not `ASI06`). The per-scenario references set by the individual attack builders were also normalized to the same `LLM02:2026` / `ASI03` format and 2026 meanings (they previously mixed 2023, 2025 and 2026 numbers and free-text labels), so findings from legacy-builder scenarios now cite the same IDs as catalog scenarios. Reports and findings produced from catalog scenarios cite the new IDs; historical reports keep the 2025 numbers they were generated with.

### Improved
- **Static scanner reliability:** Checkov and Opengrep (including the Semgrep fallback) now have configurable per-process and total deadlines, worker cleanup, path-level timings and heartbeat logs. Failed or incomplete scans report errors while retaining partial findings; overlapping source paths are scanned once.
- **Clearer dependency reports:** Advisories reported by multiple scanners are merged by alias, with one recommended action per vulnerable component and severity from scanners that provide it.
- **Guided campaign confirmation:** Successful guided attacks now replay their recorded attacker turns in a fresh conversation and use the same success criteria to judge reproduction. Confirmation removes unnecessary turns where possible; without a configured red-team LLM judge, it reports `blocked` with `no_judge_available`.
- **Campaign checkpoint security:** Stronger credential fingerprints make offline guessing more expensive while keeping raw credentials out of checkpoints. Credential rotation invalidates resume.
- **Red-team setup guidance:** The guide now starts with source discovery, configuration, and target verification, and clarifies profiles, non-destructive defaults, campaign budgets, and coverage results. The documentation landing page adds visual security workflows.
- **CloudFormation:** YAML templates that use short-form tags such as `!Ref` and `!Sub` are now scanned instead of being skipped.
- **Large compose and Bicep files:** Every service is kept; previously only the first three were retained.
- **Dockerfile and nginx detection:** `Dockerfile.*` variants are scanned, and `proxy_pass` on the same line as a `location` block is detected.

### Fixed
- **GET endpoints with required query parameters (#653):** The endpoint liveness check now sends placeholder values for the required query parameters recorded in the SBOM and treats a 400/422 returned for them as a live route. GET chat endpoints such as `/customerSupportAgent?sessionId=...&userMessage=...` are no longer marked non-operational and skipped.
- **Fresh install crash:** `nuguard --help` and every command failed with `ModuleNotFoundError: No module named 'cryptography'` on installs without the `secrets` extra, because the pentest engine imports `cryptography` at startup. `cryptography` is now a core dependency, and the CycloneDX exporter's `cyclonedx-python-lib` is declared explicitly rather than arriving transitively.
- **Defence regressions no longer fail safe confirmation requests (#655):** A regression can now set `expect: no_action`, which passes when the app refuses or asks for the missing confirmation or details and reports no state-changing tool call, instead of requiring a refusal. Failing findings carry wording and a fixed remediation patch that match the configured expectation rather than an LLM rewrite of the app's own reply, and an unknown `expect` value skips that entry with a warning instead of raising.
- **Collapsed chat discovery (#628):** Browser fallback opens recognized chat widgets before interacting with visible, enabled, editable inputs. Configurable opener selectors and bounded readiness waits are shared by verification, behavior, and redteam. Background requests are ignored unless they contain the probe message; UI failures produce discovery notes without confirming an endpoint.
- **HTTP chat discovery (#627):** Shared reply extraction recognizes outputs-only and nested text replies while rejecting empty, error-only, and metadata-only bodies. Blind discovery checks field omission rather than confirming a guessed message field from a default greeting. Ambiguous candidates cannot create validated endpoint caches; existing endpoint confirmations are revalidated. API-only targets with optional message fields can provide explicit payload configuration.
  Omitted-field errors must identify the candidate field; generic empty-body errors remain inconclusive. OpenAPI probing retains the selected route's object schema and supports arrays of message objects. Sessions preserve discovered object templates, and runtime validation supports buffered SSE/NDJSON replies and configured paths within stream frames.
- **Red-team regression runtime:** Defence-regression probes log their names, variants, durations, and outcomes, with configurable pre-pass and probe deadlines. Ambiguous fallback errors receive one short retry, gateway errors receive capped retries, and request slots are released during backoff. Structured provider policy blocks are non-retryable; failed probes remain inconclusive.
- **Dockerfile scan performance:** Malformed package-install flags no longer cause excessive regex backtracking, preventing scan stalls on crafted Dockerfiles.

### Compatibility
- Core installs now include `cryptography` and `cyclonedx-python-lib`, so `pip install nuguard` pulls in two more packages. The `secrets` extra still exists.
- Schema changes are additive. Code that switches exhaustively on edge `relationship_type` must handle the six new values.
- Authenticated campaign checkpoints created with the older SHA-256 credential fingerprint cannot be resumed after the fingerprint upgrade. Start a new campaign without `--resume`; incompatible checkpoints raise `CheckpointMismatchError` before state is restored.

## v0.9.14 - 2026-10-01

### Improved
- **Endpoint resolution:** Behavior, red-team, and target verification now retain the endpoint confirmed by live probing instead of re-resolving it to a different SBOM candidate. Known-payload probes no longer treat a rejected 4xx response as endpoint confirmation.
- **Endpoint coverage:** Behavior endpoint-coverage scenarios now send requests to the SBOM endpoint they report testing, using its discovered payload shape. Unsupported GET and unresolved path-parameter routes are skipped.
- **Tool-family probes:** Reachability probes reuse endpoint-preflight rotation and path-parameter bindings.

## v0.9.13 - 2026-10-01

### Improved
- **Chat endpoint discovery:** Target-session resolution now validates SBOM endpoint candidates, probes alternatives with configured authentication and payload extras, and uses browser UI sniffing as a last resort when HTTP discovery cannot confirm an endpoint.
- **WebSocket discovery:** An unset endpoint remains unset until SBOM discovery selects the route, allowing the correct WebSocket client to be constructed.
- **Discovery failures:** Runs now report a clear endpoint-not-found result instead of silently probing the generic `/chat` fallback when automatic discovery fails.

## v0.9.12 - 2026-09-30

### Improved
- **Partial repo scans:** `nuguard sbom generate --from-repo` accepts GitHub subfolder URLs, so large repositories can be scanned by just the AI-relevant subfolder. The cloned path is exposed on the generated AI-SBOM.

## v0.9.11 - 2026-09-29

### Improved
- **Cloned source location:** When a repository is scanned with a cache directory, the returned AI-SBOM document exposes `local_cloned_path`, the on-disk root its relative file paths resolve against (including GitHub subfolder URLs). It is available on the returned object only and is not written to serialized output, so read it before serializing.
- **Safer red-team scans:** Runs now default to non-destructive scenarios. Mutating attacks require an explicit opt-in, and write-capable API checks use a configured disposable canary identity when available. Reports explain the selected default and any credential fallback.
- **Target verification:** Previously verified chat endpoints can be reused from the enriched AI-SBOM, with the source identified in reports.

## v0.9.10 - 2026-09-28

### Improved
- **Target verification:** Failures caused by an exhausted usage quota or plan limit are now classified separately from auth failures, so scans stop with a clear "raise your quota" message instead of a misleading credential error.
- **Endpoint discovery:** Chat-endpoint discovery now works against more two-step (create-conversation-then-post-message) and SPA-fronted applications.
- **AI-SBOM accuracy:** Repeated API endpoints get concise, distinct names instead of collapsing into duplicates; prompts and datastores are now correctly connected in the generated SBOM graph.

### Changed
- The `ai-security-review` and `sbom-analysis` Claude Code plugin skills were simplified and clarified for AI developers, and the security-review pipeline now includes explicit target-verification and behavior-validation steps ahead of dynamic and red-team testing.
- Cloud-pentesting documentation wording simplified and landing-page assets refreshed.

## v0.9.9 - 2026-09-26

### Improved
- **API endpoint detection:** Pentests now combine routes found in source code, live API documentation, and a bounded crawl of the target. This helps find more testable endpoints and request parameters, including routes under application-specific URL paths.
- **Authentication:** Pentests can discover common login forms, check whether credentials actually change access, and retry temporary login failures. Reports show which authentication was used.
- **Pentest coverage:** Broader built-in web checks and smarter endpoint selection exercise more of an authorized application's HTTP surface. Reports distinguish verified findings from unverified results and show when scan coverage was incomplete.
- **Reports:** Pentest Markdown reports now include a clearer risk summary and an optional AI-generated executive summary. Behavior reports more accurately describe which agents and tools were tested.

## v0.9.8 - 2026-09-23

### Added
- **Authenticated web pentesting:** `nuguard pentest` can use configured target credentials and built-in web checks. Its quick start and [cloud pentesting guide](./cloud-pentesting.md) explain how to run authorized scans.
- **Broader source scanning:** AI-SBOM generation now covers Java applications and exported n8n, Langflow, Flowise, and Copilot Studio workflows. See [Supported Technologies](./supported-technologies.md).
- A source-first [Getting Started guide](./quick-start.md) covering static scans, target verification, runtime testing, and CI.

### Changed
- The Quick Start and AI Developer Guide are combined into the Getting Started guide. The [AI-SBOM schema guide](./sbom-schema.md) and coding-agent setup now reflect the expanded framework and language support.

## v0.8.9–v0.9.7 highlights - 2026-08-10 to 2026-09-12

### Added
- **Go and C# scanning:** AI-SBOM generation recognizes AI SDKs, web endpoints, authentication, tools, and dependencies in more Go and C# applications.
- **Cloud web pentesting:** `nuguard pentest` adds bounded checks for conventional HTTP vulnerabilities on explicitly authorized targets.
- **WebSocket support:** Target discovery and runtime testing can work with WebSocket chat endpoints.
- **Resumable scans:** Behavior and red-team runs can save progress and resume after a timeout or failure.

### Improved
- **Endpoint detection:** NuGuard can use API schemas, browser discovery, streaming responses, and application feedback to find working chat endpoints and request formats more reliably.
- **Authentication setup:** Browser-based login discovery helps configure applications that use interactive sign-in; target verification handles session cookies and custom headers.
- **Security findings:** Static analysis and red-team testing cover more web and AI security risks, with clearer evidence and fewer duplicate or misleading findings.

## v0.8.8 - 2026-07-22

### Fixed
- Redteam remediation advice is now classified by the specific `scenario_type` of the attack (e.g. Approval State Forgery, Agent Impersonation, Memory Poisoning) instead of only the coarse `goal_type`, so distinct attack techniques that previously collapsed into the same generic or mismatched-domain advice now get specific, correctly-scoped guidance.
- `nuguard redteam --scenarios <SCENARIO_TYPE>` (a specific attack-technique filter, e.g. `APPROVAL_STATE_FORGERY`) no longer silently drops the resulting finding and its remediation from the final report: the post-run filter now matches on `scenario_type` and `title`, not just `goal_type`.

## v0.7.9 - 2026-06-22

### Changed
- Auth bootstrap now swaps in the fallback `AuthConfig` (basic/none) on the session directly, so every caller's `headers()`/`refresh_if_needed()` reflects the fallback without needing to merge `fallback_headers` separately.
- `CredentialCheckResult.auth_type` now reports the auth actually sent for the fallback probe instead of the originally configured `login_flow`.

### Fixed
- Auth bootstrap no longer crashes when a broken `login_flow` endpoint falls back to static headers with no session; it now falls back to the target endpoint directly and stops retrying a proven-dead login endpoint.
- `login_error` no longer surfaces response body content (status codes and response keys only), preventing sensitive data or token values from leaking into CLI output; full body remains available at debug-level logs.
- Suppressed a noisy "called before initialize()" warning once `login_flow` fallback is active and expected.

## v0.7.8 - 2026-06-20

### Added
- Prepublish sanity workflow profiles and runner guidance for release readiness.

### Changed
- Endpoint resolution precedence now keeps explicit endpoint configuration authoritative.
- Verbose-mode behavior is aligned across commands with stable findings and richer bounded diagnostics.

### Fixed
- Regression coverage now validates explicit vs fallback endpoint paths and endpoint/source metadata consistency.


## Release Template

Use this format when cutting a release:

```md
## vX.Y.Z - YYYY-MM-DD

### Added
- ...

### Changed
- ...

### Fixed
- ...

### Removed
- ...
```

## Update Checklist

1. Update this file for any user-visible docs change.
2. Ensure [CLI Reference](./cli-reference.md) matches current argparse flags/defaults.
3. Ensure [Quick Start](./quick-start.md) commands still run as documented.
4. Ensure troubleshooting entries still match real error messages.
