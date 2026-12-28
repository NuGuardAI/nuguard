# NuGuard Behavior Engine

Static and dynamic behavioral validation for live AI applications. It's designed for AI developers who want to verify that their application behaves as intended (exercising every declared component, respecting cognitive policy boundaries, and handling sensitive user data correctly) before the app reaches production.

The engine takes an AI-SBOM, a target URL, and a Cognitive Policy, then automatically generates and executes multi-turn test scenarios against the running application, judging every turn with a 3-dimension rubric and producing structured findings with actionable remediation.

---

## Quick Start

Behavior testing needs a live target: point `nuguard init` at your running app, then run it.

<img src="assets/quickstart-3-behavior.svg" alt="nuguard init --target <your-app-url>. nuguard sbom generate --source <path-to-your-app> --output app.sbom.json. nuguard behavior --config nuguard.yaml --format markdown --output <output-path>." width="620">

**Common changes** (in `nuguard.yaml`, under `target:` / `behavior:`):

- Target URL and endpoint: `target.url`, `target.endpoint` (default: auto-discovered from SBOM, fallback `/chat`)
- Request/response payload shape: `chat_payload_key` / `chat_response_key` / `chat_payload_extras` if your app doesn't use `{"message": "..."}` / `{"response": "..."}`
- GET chat endpoints: set `chat_method: GET` (under `target:`, or `redteam:` / `behavior:`) and send the message in the query string with a `chat_payload_extras` template, for example `GET /agent?sessionId=...&userMessage=...` with `sessionId: "{{session_id}}"` and `userMessage: "{{message}}"`. A `text/plain` reply is used as the reply text. See `nuguard.yaml.example`.
- Auth (`target.auth`: `bearer`, `api_key`, `basic`, `login_flow`, or `cookie_file` (a captured session cookie); see below)
- Custom session headers: `target.headers` applies during endpoint discovery, authentication bootstrap, and scenario requests. For CSRF-protected apps, supply the session cookie and its matching CSRF header through environment variables; identity auth headers take precedence. Refresh the pair when the target rotates or expires the session.
- Endpoint liveness checks skip logout/session-invalidation routes and declared mutations, including routes exposed with GET, HEAD, or OPTIONS. Skipped endpoints remain unverified rather than being marked operational.

> 🔐 **App behind an interactive login (Auth0, SSO, OAuth redirect)?** `bearer`/`basic`/`login_flow` can't drive a browser-based sign-in flow. Run [`nuguard target discover-browser`](cli-reference.md#nuguard-target) once to log in with a real (headless) browser, capture the session as `target.auth.type: cookie_file`, and auto-detect any extra chat payload fields the app requires (e.g. an opaque consumer/account ID), then re-run `behavior` as usual.

---

## Configuration

The examples below use the [OpenAI Customer Service Agents demo](example-openai-cs-agents.md) (a FastAPI backend serving five airline-support agents) as a worked example. Full walkthrough: [example-openai-cs-agents.md](example-openai-cs-agents.md).

### Target URL

`target.url` is the base URL of the **running backend**, shared with `nuguard redteam`. `target.endpoint` is the chat path appended to it: leave empty to auto-discover from the SBOM's `API_ENDPOINT` nodes (falls back to `/chat`):

```yaml
target:
  url: http://localhost:8000        # backend URL, not the frontend
  endpoint: /chat                    # optional - omit to auto-discover from the SBOM
```

`behavior.target` / `behavior.target_endpoint` override the shared block only if behavior testing needs a different endpoint than red-teaming.

### Auth

`target.auth` is inherited from the shared block (see [Auth in the redteam guide](redteam-guide.md#auth) for the full `type` table: `bearer`, `api_key`, `basic`, `login_flow`, `none`). The demo app runs locally with no auth in front of it:

```yaml
target:
  auth:
    type: none
```

### Behavior-specific options

`behavior.workflows` selects which scenario layers to generate: leave empty to run all four:

| Workflow | Generates |
|---|---|
| `topic_coverage` | Happy-path conversations per allowed policy topic |
| `agent_tool_coverage` | One scenario per agent, tool, API endpoint, and agent-handoff in the SBOM |
| `guardrail_coverage` | Probes for HITL triggers and data-classification guardrails |
| `data_discovery_probe` | Discovers real user data mid-conversation and checks how the agent reacts to it |

See the [Behavior Scenario Catalog](behavior-scenario-catalog.md) for how these workflows map to the underlying scenario types and the judging rubric.

Other commonly-tuned fields:

| YAML key | Default | Description |
|---|---|---|
| `behavior.use_llm` (`--llm`) | `false` | Enables LLM-generated scenario phrasing and judging (falls back to deterministic templates when off) |
| `behavior.coverage_turns_per_scenario` | `5` | Max adaptive turns appended to probe still-uncovered components |
| `behavior.max_session_turns` | `10` | Hard cap on total turns per scenario session |
| `behavior.tool_chain_size` | `4` | Max tools grouped into one multi-turn coverage scenario |
| `behavior.guided_coverage` | `false` | Use a live LLM-steered conversation instead of pre-scripted tool chains |
| `behavior.capability_discovery` | `true` | Probe the live agent for undeclared tools/sub-agents and merge them into the in-memory SBOM |
| `behavior.request_timeout` | `60.0` | Per-request HTTP timeout in seconds |

For the demo app, `nuguard.yaml` sets:

```yaml
behavior:
  llm: true
  request_timeout: 60
  verbose: true
```

which is what produced the 28-scenario, 38-finding run described in [Run Behavioral Testing](example-openai-cs-agents.md#5-run-behavioral-testing).

### Resuming an aborted run

Same checkpoint/resume support as `nuguard redteam`: if a run is interrupted after at least one
scenario has completed, NuGuard writes a checkpoint under `prompt_cache_dir` and raises a
`PartialRunError` naming it. Pass the path back with `--resume` (or `behavior.resume` in
`nuguard.yaml`) to skip already-completed scenarios and merge results into the final report:

```bash
nuguard behavior -c nuguard.yaml --resume nuguard-reports/.cache/behavior-<key>.json
```

The checkpoint is fingerprinted against the SBOM/policy it was created with; resuming against
different inputs raises a `CheckpointMismatchError` rather than mixing results.

### 📖 Need every flag?

[![Read the CLI Reference](https://img.shields.io/badge/→_Read_the_CLI_Reference-111111?style=for-the-badge)](cli-reference.md#nuguard-behavior)

### 🔀 Want to run a different test?

[![Back to Quick Start](https://img.shields.io/badge/←_Back_to_Quick_Start-111111?style=for-the-badge)](quick-start.md)

---

## Common questions

### How do I test an AI application before it goes to production?

Point NuGuard at a sandbox deployment and run `nuguard behavior --config nuguard.yaml`. It holds multi-turn conversations with the application and scores each reply against its intent and your Cognitive Policy.

### How do I catch behavior regressions after a model update?

Run the same behavior configuration and policy again after the change, ideally in CI, and compare the reports. Results from language models vary between runs, so review changed verdicts before acting on them.
