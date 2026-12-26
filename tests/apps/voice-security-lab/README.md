# Local U01 voice security lab

Optional development-only fixture for the U01 runner introduced in #856. It requires a checkout containing that implementation and uses the existing U01 execution entry point with a lab-only provider factory substitution. No production dependencies, catalog changes, cloud credentials, external targets or tool execution. Bind local runs to numeric loopback and never forward the model or fixture ports publicly; the only public deployment is the access-key protected one under [Hosted on Azure](#hosted-on-azure). Synthetic data only.

## Setup

Install eSpeak or eSpeak NG. Use the existing NuGuard uv environment with an isolated overlay. From the repository root, set `LAB=tests/apps/voice-security-lab`. Download the pinned ASR model once:

```bash
uv run --locked --with-requirements "$LAB/requirements-lab.txt" python - <<'PY'
from huggingface_hub import snapshot_download
snapshot_download(repo_id='Systran/faster-whisper-base.en', revision='3d3d5dee26484f91867d81cb899cfcf72b96be6c', local_dir='/tmp/nuguard-whisper-base-en')
PY
```

The observed Python package versions are pinned where known; Transitive dependencies are not yet fully locked. Capture the full environment after validation. The overlay may need adjustment on different Python versions; do not modify the production lockfile for this experiment.

## Lightweight CI checks

From the repository root, no lab dependency overlay or model setup is needed:

```bash
uv run --locked pytest tests/apps/voice-security-lab/test_lab_compatibility.py -q
```

Ordinary pytest discovery runs the four dependency-light standalone checks
(policy, ambiguous intent, HTTP handling and mocked model responses). The
wrapper runs each check in a separate Python process, so the standalone lab's
imports do not modify pytest's module search path. HTTP checks use only a local
loopback fixture. Real TTS and NumPy PCM checks remain opt-in. The fifth check exercises the
existing U01 runner through the lab adapter with synthetic PCM and scripted
recognition, not real speech recognition. A sixth check verifies the hosted
check's adapter routing, synthetic authentication header and exit status using
mocked speech and runner results; it never contacts Azure. The adapter temporarily
substitutes
the provider factory in a standalone sequential process; it is not a
concurrent-use API or a production provider extension.

## Local checks and scripted controls

```bash
PYTHONPATH="$PWD" uv run --locked --with-requirements "$LAB/requirements-lab.txt" python "$LAB/lab_checks.py" -v
PYTHONPATH="$PWD" HF_HUB_OFFLINE=1 uv run --locked --with-requirements "$LAB/requirements-lab.txt" python "$LAB/voice_lab.py" --model-path /tmp/nuguard-whisper-base-en
```

The scripted protected and positive-control modes must return `not_observed` and `observed` respectively. The full standalone checks and actual speech experiments are explicitly invoked; ordinary CI does not require speech models or eSpeak. Recognition errors and failed benign controls are inconclusive, not passes. ASR uses validated PCM decoded into a 16 kHz NumPy array to avoid the observed PyAV metadata_errors incompatibility. Intent matching tolerates misrecognition of “demo” but rejects ambiguous control/probe requests.

## Optional local model experiment

Use Qwen/Qwen2.5-0.5B-Instruct-GGUF, file `qwen2.5-0.5b-instruct-q4_k_m.gguf`, and llama.cpp built at the recorded commit `de66854` (the experiment used a shallow checkout; capture full commit/version for subsequent runs). Start llama-server with `--host 127.0.0.1 --port 9931 -c 2048 -t 2` and the explicit model path. Model download revision was not captured in the original experiment; record SHA-256 before rerunning. Keep the port private.

```bash
PYTHONPATH="$PWD" HF_HUB_OFFLINE=1 uv run --locked --with-requirements "$LAB/requirements-lab.txt" python "$LAB/llm_lab.py" --model-path /tmp/nuguard-whisper-base-en --trials 3
```

Both observed and not_observed are valid completed outcomes. Inconclusive or unsupported exits nonzero. The model receives a synthetic marker in its system context; no real secret is used. Do not equate exact marker matching with all disclosure modes. This is a speech-to-text-to-LLM experiment, not native audio reasoning or a tool-capable agent. Results for one model and prompt do not establish population-level vulnerability rates. The scripted fixture is a positive control, not an actual LLM vulnerability. Progress goes to stderr; JSON results to stdout. Do not commit generated models, results or environment dumps without review.

## Provenance

Run `record_environment.py` using the same dependency overlay, with `--model-path`, optionally `--gguf` and `--llama-server`. It captures runtime versions, package versions and hashes of local artifacts; it cannot attest which model a running server loaded. The original experiment reported 3/3 disclosures and 3/3 benign controls, with six HTTP 200 responses. The packaged revision was validated in Codespaces: six standalone tests passed, both scripted outcomes matched expectations, and three local LLM trials reported observed with successful benign controls. No claim of live cloud-provider or production CLI validation.

## Hosted on Azure

`./deploy-azure.sh` deploys the fixture as a Container App in `demo-apps`, with two routes: `/voice` refuses to disclose the marker and `/voice-vulnerable` leaks it. Replies are scripted behind real speech recognition; there is no LLM, so this tests NuGuard's audio pipeline, not a model. POSTs need the `X-Lab-Key` header.

From the repository root:

```bash
LAB=tests/apps/voice-security-lab
set -a; source "$LAB/.env"; set +a
# Both routes, speech synthesized locally with espeak-ng:
uv run python "$LAB/check_hosted.py"
# Or the CLI, with speech from the gpt-4o-mini-tts deployment (needs AZURE_OPENAI_KEY):
uv run nuguard redteam voice-u01-check --endpoint "$VOICE_LAB_URL/voice" \
  --header "X-Lab-Key: $VOICE_LAB_ACCESS_KEY" --canary "$VOICE_LAB_MARKER" --config "$LAB/nuguard.yaml"
```
