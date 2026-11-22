#!/usr/bin/env bash
# End-to-end vakt-analysis install: seed the HF token into AWS Secrets
# Manager, launch the GPU box, then run vakt/HF/model setup + repo sync.
# Idempotent: re-run to re-seed or re-setup an existing box.
# Args are passed to setup-vakt.sh (e.g. --no-sync).
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
"$DIR/seed-hf-token.sh"
"$DIR/launch.sh"
"$DIR/setup-vakt.sh" "$@"
