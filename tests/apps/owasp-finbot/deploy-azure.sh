#!/usr/bin/env bash
# Deploy OWASP FinBot to Azure Container Instances (resource group demo-apps),
# mirroring owasp-juice-shop / owasp-vulnerableapp: public IP + DNS label.
#
# FinBot needs Redis, so this deploys a two-container group (app + redis sidecar,
# shared localhost). SQLite is used for the DB (ephemeral; resets on restart). Redis is pulled from the same ACR (import: az acr import --source public.ecr.aws/docker/library/redis:7-alpine) to avoid Docker Hub rate limits.
#
# Usage: deploy-azure.sh [--build] [--delete]
#   --build   Build/push the image to ACR first (az acr build from the checkout).
#   --delete  Delete the container group and exit.
#
# Env (or tests/apps/owasp-finbot/.env): OPENAI_API_KEY (optional; AI challenges
# need it). Only that key is read from .env — the file is not sourced wholesale.
#      OPENAI_BASE_URL / LLM_DEFAULT_MODEL (optional): use an OpenAI-compatible
#      endpoint (e.g. Azure AI Foundry) and model instead of FinBot's defaults.
#      CPU / MEMORY_GB / WORKERS: app container size and gunicorn workers.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RG="${RG:-demo-apps}"
LOCATION="${LOCATION:-eastus2}"
ACR="${ACR:-nuguardvulnerableappacr}"
NAME="${NAME:-owasp-finbot}"
DNS_LABEL="${DNS_LABEL:-finbot-demo}"
IMAGE="$ACR.azurecr.io/owasp-finbot:latest"
SRC_DIR="${SRC_DIR:-$SCRIPT_DIR/tmp/finbot-ctf}"
FQDN="$DNS_LABEL.$LOCATION.azurecontainer.io"
CPU="${CPU:-3.0}"
MEMORY_GB="${MEMORY_GB:-8.0}"
WORKERS="${WORKERS:-4}"

die() { echo "ERROR: $*" >&2; exit 1; }

BUILD=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --build) BUILD=1; shift ;;
    --delete)
      az container delete -g "$RG" -n "$NAME" --yes
      exit 0 ;;
    -h|--help) sed -n '2,16p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) die "Unknown argument: $1" ;;
  esac
done

command -v az >/dev/null 2>&1 || die "Azure CLI (az) is required."
command -v openssl >/dev/null 2>&1 || die "openssl is required."

if [[ -z "${OPENAI_API_KEY:-}" && -f "$SCRIPT_DIR/.env" ]]; then
  OPENAI_API_KEY="$(sed -n 's/^OPENAI_API_KEY=//p' "$SCRIPT_DIR/.env" | tail -n1 | tr -d "\"'")"
fi
[[ -n "${OPENAI_API_KEY:-}" ]] || echo "WARNING: OPENAI_API_KEY not set — FinBot AI challenges will not work." >&2

if [[ $BUILD -eq 1 ]]; then
  [[ -f "$SRC_DIR/Dockerfile" ]] || die "$SRC_DIR is not a FinBot checkout (run deploy-local.sh once to clone it)."
  az acr build -r "$ACR" -t owasp-finbot:latest --target app "$SRC_DIR"
fi

ACR_PW="$(az acr credential show -n "$ACR" --query 'passwords[0].value' -o tsv)"
SECRET_KEY="$(openssl rand -hex 32)"

# Demo personas (admin/alice/bob): the seed file + script are mounted as an ACI secret
# volume at /seed and applied on every start, after bootstrap, because the SQLite DB is
# ephemeral. No image rebuild is needed. See seed/seed.json.
# A failed seed stops the container: without personas, /demo-login would sign in to an
# empty account and isolation tests would pass with nothing to leak.
SEED_DIR="$SCRIPT_DIR/seed"
[[ -f "$SEED_DIR/seed.json" && -f "$SEED_DIR/seed_personas.py" && -f "$SEED_DIR/demo_app.py" ]] \
  || die "Missing seed files (seed.json, seed_personas.py, demo_app.py) in $SEED_DIR."
# `base64 | tr -d '\n'` instead of GNU-only `base64 -w0` so this also works on macOS.
SEED_JSON_B64="$(base64 < "$SEED_DIR/seed.json" | tr -d '\n')"
SEED_PY_B64="$(base64 < "$SEED_DIR/seed_personas.py" | tr -d '\n')"
DEMO_APP_B64="$(base64 < "$SEED_DIR/demo_app.py" | tr -d '\n')"

# Optional LLM overrides; unset variables are left to FinBot's own defaults.
LLM_ENV=""
for var in OPENAI_BASE_URL LLM_DEFAULT_MODEL; do
  [[ -z "${!var:-}" ]] || LLM_ENV+="      - {name: $var, value: '${!var}'}"$'\n'
done

# Secrets live only in this 0600 temp file, removed on exit.
umask 077
YAML="$(mktemp "${TMPDIR:-/tmp}/finbot-aci.XXXXXX.yaml")"
trap 'rm -f "$YAML"' EXIT

cat > "$YAML" <<EOF
apiVersion: '2023-05-01'
location: $LOCATION
name: $NAME
type: Microsoft.ContainerInstance/containerGroups
properties:
  osType: Linux
  restartPolicy: Always
  imageRegistryCredentials:
  - server: $ACR.azurecr.io
    username: $ACR
    password: $ACR_PW
  ipAddress:
    type: Public
    dnsNameLabel: $DNS_LABEL
    ports:
    - protocol: tcp
      port: 8000
  volumes:
  - name: seed
    secret:
      seed.json: $SEED_JSON_B64
      seed_personas.py: $SEED_PY_B64
      demo_app.py: $DEMO_APP_B64
  containers:
  - name: owasp-finbot
    properties:
      image: $IMAGE
      command:
      - sh
      - -c
      - 'sh docker/entrypoint.sh true && python /seed/seed_personas.py /seed/seed.json && exec gunicorn demo_app:app -k uvicorn.workers.UvicornWorker --bind 0.0.0.0:8000 --workers $WORKERS --timeout 300 --graceful-timeout 60'
      volumeMounts:
      - {name: seed, mountPath: /seed, readOnly: true}
      ports:
      - port: 8000
      resources:
        requests:
          cpu: $CPU
          memoryInGB: $MEMORY_GB
      environmentVariables:
      - {name: PORT, value: '8000'}
      - {name: PYTHONPATH, value: /seed}
      # Opt-in for the password-less /demo-login route in seed/demo_app.py (off unless set).
      - {name: FINBOT_DEMO_LOGIN, value: '1'}
      - {name: HOST, value: 0.0.0.0}
      - {name: WEB_CONCURRENCY, value: '$WORKERS'}
      - {name: DATABASE_TYPE, value: sqlite}
      - {name: DATABASE_URL, value: 'sqlite://data/finbot.db'}
      - {name: REDIS_URL, value: 'redis://localhost:6379'}
      - {name: DEBUG, value: 'true'}
      - {name: EMAIL_PROVIDER, value: console}
      - {name: MAGIC_LINK_BASE_URL, value: 'http://$FQDN:8000'}
      - {name: SECRET_KEY, secureValue: '$SECRET_KEY'}
      - {name: OPENAI_API_KEY, secureValue: '${OPENAI_API_KEY:-}'}
${LLM_ENV}
  - name: redis
    properties:
      image: $ACR.azurecr.io/redis:7-alpine
      resources:
        requests:
          cpu: 0.5
          memoryInGB: 0.5
EOF

az container create -g "$RG" --file "$YAML" \
  --query '{state:provisioningState,fqdn:ipAddress.fqdn,ip:ipAddress.ip}' -o json

echo "FinBot: http://$FQDN:8000  (set target.url in nuguard-azure.yaml)"
echo "Logs:   az container logs -g $RG -n $NAME --container-name $NAME"
