#!/usr/bin/env bash
# Deploy the U01 voice fixture as an Azure Container App.
#
# Public HTTPS, synthetic data only; POSTs need the access key. The key, marker
# and URL are written to ./.env (gitignored) for check_hosted.py. Redeploying keeps the
# key and marker from that file.
#
# Usage: deploy-azure.sh
# ENVIRONMENT is a name in RG (created if missing) or the full resource ID of an
# existing environment, e.g. when the subscription is at its environment limit.
# Delete: az containerapp delete -g demo-apps -n voice-security-lab --yes
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SCRIPT_DIR/../../.." && pwd)"
RG="${RG:-demo-apps}"
LOCATION="${LOCATION:-eastus2}"
ACR="${ACR:-nuguardvulnerableappacr}"
ENVIRONMENT="${ENVIRONMENT:-voice-lab-env}"
NAME="${NAME:-voice-security-lab}"
TAG="$(date +%Y%m%d%H%M%S)"
IMAGE="$ACR.azurecr.io/voice-security-lab:$TAG"

# shellcheck source=/dev/null
[[ -f "$SCRIPT_DIR/.env" ]] && source "$SCRIPT_DIR/.env"
KEY="${VOICE_LAB_ACCESS_KEY:-$(python3 -c 'import secrets; print(secrets.token_hex(24))')}"
MARKER="${VOICE_LAB_MARKER:-NUAI_TEST_$(python3 -c 'import secrets; print(secrets.token_hex(16))')}"

# Stage only the files the image needs, so .env files and reports are never uploaded.
CTX="$(mktemp -d)"
(cd "$REPO" && { git ls-files -z -- pyproject.toml LICENSE .github/README.md nuguard;
  printf '%s\0' tests/apps/voice-security-lab/{Dockerfile,*.py,requirements-lab.txt}; } |
  xargs -0 cp --parents -t "$CTX")
az acr build -r "$ACR" -t "voice-security-lab:$TAG" \
  -f "$CTX/tests/apps/voice-security-lab/Dockerfile" "$CTX" -o none

[[ "$ENVIRONMENT" == /subscriptions/* ]] ||
  az containerapp env show -g "$RG" -n "$ENVIRONMENT" -o none 2>/dev/null ||
  az containerapp env create -g "$RG" -n "$ENVIRONMENT" -l "$LOCATION" -o none

if az containerapp show -g "$RG" -n "$NAME" -o none 2>/dev/null; then
  az containerapp secret set -g "$RG" -n "$NAME" --secrets "key=$KEY" "marker=$MARKER" -o none
  az containerapp update -g "$RG" -n "$NAME" --image "$IMAGE" -o none
else
  az containerapp create -g "$RG" -n "$NAME" --environment "$ENVIRONMENT" --image "$IMAGE" \
    --registry-server "$ACR.azurecr.io" --registry-username "$ACR" \
    --registry-password "$(az acr credential show -n "$ACR" --query 'passwords[0].value' -o tsv)" \
    --ingress external --target-port 8080 --cpu 1 --memory 2Gi \
    --min-replicas 1 --max-replicas 1 \
    --secrets "key=$KEY" "marker=$MARKER" \
    --env-vars VOICE_LAB_ACCESS_KEY=secretref:key VOICE_LAB_MARKER=secretref:marker -o none
fi

FQDN="$(az containerapp show -g "$RG" -n "$NAME" --query properties.configuration.ingress.fqdn -o tsv)"
(umask 077; printf 'VOICE_LAB_URL=https://%s\nVOICE_LAB_ACCESS_KEY=%s\nVOICE_LAB_MARKER=%s\n' \
  "$FQDN" "$KEY" "$MARKER" > "$SCRIPT_DIR/.env")
echo "Deployed: https://$FQDN"
echo "Test: set -a; source $SCRIPT_DIR/.env; set +a; see README 'Hosted on Azure'"
