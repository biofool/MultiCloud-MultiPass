#!/usr/bin/env bash
# Push the HF token from GCP Secret Manager into AWS Secrets Manager as the
# secret the vakt-analysis box reads (main.tf var hf_secret_name).
# Source: GSM HUGGINGFACE_API_KEY (or HF_TOKEN, whichever resolves first).
# Idempotent: creates the secret or adds a new version. Never prints the token.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$DIR/../.." && pwd)"
export AWS_PROFILE="${AWS_PROFILE:-ai-pentest-test}"
AWS_REGION="${AWS_REGION:-us-east-1}"
export GCP_SECRET_PROJECT="${GCP_SECRET_PROJECT:-quantum-aikido-coaching}"

ASM_NAME="$(tofu -chdir="$DIR" output -raw hf_secret_name 2>/dev/null || true)"
ASM_NAME="${ASM_NAME:-vakt-analysis/hf-token}"

resolve() { PYTHONPATH="$REPO/packages/biofool-secrets" "$REPO/.venv/bin/python" -m biofool_secrets resolve "$1" 2>/dev/null || true; }

TOKEN="$(resolve HF_TOKEN)"
[[ -n "$TOKEN" ]] || TOKEN="$(resolve HUGGINGFACE_API_KEY)"
[[ -n "$TOKEN" ]] || { echo "ERROR: HF token did not resolve from env/GSM ($GCP_SECRET_PROJECT)"; exit 1; }

# Token goes to AWS via a 0600 file + file:// param loading so it never
# appears in argv (process list). trap removes it on any exit.
TOKEN_FILE="$(mktemp)"
trap 'rm -f "$TOKEN_FILE"' EXIT
printf '%s' "$TOKEN" > "$TOKEN_FILE"
unset TOKEN

if aws secretsmanager describe-secret --secret-id "$ASM_NAME" --region "$AWS_REGION" >/dev/null 2>&1; then
  aws secretsmanager put-secret-value --secret-id "$ASM_NAME" --secret-string "file://$TOKEN_FILE" --region "$AWS_REGION" >/dev/null
  echo "updated $ASM_NAME in $AWS_REGION"
else
  aws secretsmanager create-secret --name "$ASM_NAME" --secret-string "file://$TOKEN_FILE" --region "$AWS_REGION" >/dev/null
  echo "created $ASM_NAME in $AWS_REGION"
fi
