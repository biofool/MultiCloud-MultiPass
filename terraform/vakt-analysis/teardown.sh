#!/usr/bin/env bash
# Destroy a vakt-analysis box, by workspace, with no footguns.
#
# Fixes the manual-destroy traps:
#   - exports AWS_PROFILE (a bare `tofu destroy` has no creds otherwise)
#   - needs no real operator_cidr (the SG is being destroyed) — no fragile
#     $(curl ...) substitution that breaks on line-wrap
#   - restores the previously-selected workspace when done
#   - refuses if the workspace holds no instance (nothing to tear down)
#
# Usage:
#   ./teardown.sh [workspace] [-y]
#     workspace   tf workspace to destroy (default: currently selected)
#     -y          skip the confirmation prompt (for automation)
#
# Env: AWS_PROFILE (default ai-pentest-test), TEARDOWN_YES=1 (same as -y)
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
export AWS_PROFILE="${AWS_PROFILE:-ai-pentest-test}"
export TF_CLI_ARGS="-no-color"

WS=""
YES="${TEARDOWN_YES:-0}"
for a in "$@"; do
  case "$a" in
    -y|--yes) YES=1 ;;
    -*) echo "unknown flag: $a" >&2; exit 2 ;;
    *)  WS="$a" ;;
  esac
done

PREV="$(tofu -chdir="$DIR" workspace show)"
WS="${WS:-$PREV}"

tofu -chdir="$DIR" workspace select "$WS"
restore() { tofu -chdir="$DIR" workspace select "$PREV" 2>/dev/null \
            || tofu -chdir="$DIR" workspace select default 2>/dev/null || true; }
trap restore EXIT

IID="$(tofu -chdir="$DIR" output -raw instance_id 2>/dev/null || true)"
IP="$(tofu -chdir="$DIR" output -raw public_ip 2>/dev/null || true)"
if [[ -z "$IID" ]]; then
  echo "workspace '$WS' has no instance in state — nothing to destroy."
  exit 0
fi

echo "about to DESTROY workspace '$WS': instance $IID (${IP:-no-ip})"
if [[ "$YES" != "1" ]]; then
  read -r -p "type 'destroy' to confirm: " ans
  [[ "$ans" == "destroy" ]] || { echo "aborted."; exit 1; }
fi

# operator_cidr is required by the config but irrelevant here (SG is destroyed).
tofu -chdir="$DIR" destroy -auto-approve -input=false -var operator_cidr=0.0.0.0/32

echo "workspace '$WS' destroyed."
