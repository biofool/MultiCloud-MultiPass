#!/usr/bin/env bash
# Install vakt on the vakt-analysis box, log in to Hugging Face, download the
# model, and clone vigilent/Security from GitHub (read-only deploy key;
# ~/ai-pentest-eval is a symlink to Security/ai-pentest-eval).
#
# HF token: pulled on the box from AWS Secrets Manager via the instance
# profile (tofu var hf_secret_name; retrieval is IAM-restricted to the box's
# EIP). If hf_secret_name is empty, falls back to a hidden prompt and the
# token goes over SSH stdin only — never in argv, the log, or shell history.
#
# Usage: setup-vakt.sh [--no-sync]
# Log:   ~/logs/vakt-setup-<ts>.log
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
SYNC=1
[[ "${1:-}" == "--no-sync" ]] && SYNC=0
export AWS_PROFILE="${AWS_PROFILE:-ai-pentest-test}"

IP="$(tofu -chdir="$DIR" output -raw public_ip)"
SECRET_NAME="$(tofu -chdir="$DIR" output -raw hf_secret_name 2>/dev/null || true)"
# Per-instance known_hosts: a rebuilt box at the same EIP gets a new host
# key; keying the file by instance_id lets accept-new take it without
# ssh-keygen -R, while a stable instance keeps its pinned key (#23).
IID="$(tofu -chdir="$DIR" output -raw instance_id 2>/dev/null || echo unknown)"
KH="$DIR/.known_hosts-$IID"
SSH=(ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o "UserKnownHostsFile=$KH" -i ~/.ssh/id_ed25519 "ubuntu@$IP")

HF_TOKEN=""
if [[ -z "$SECRET_NAME" ]]; then
  read -rsp "Hugging Face token (Enter to keep existing login): " HF_TOKEN; echo
else
  echo "hf token: box will fetch $SECRET_NAME from Secrets Manager"
fi

mkdir -p ~/logs
LOG=~/logs/vakt-setup-$(date +%Y%m%d-%H%M%S).log
exec > >(while IFS= read -r line; do printf '%(%F %T)T %s\n' -1 "$line"; done | tee -a "$LOG") 2>&1
echo "log: $LOG"
echo "host: $IP"

# Seed the box with the operator's terminfo (e.g. xterm-ghostty) so
# watch/top/htop work over SSH. Cosmetic — warn, don't fail.
if ! infocmp "$TERM" 2>/dev/null | "${SSH[@]}" 'tic -x -' 2>/dev/null; then
  echo "note: could not install terminfo for '$TERM' on box (watch/top may complain)"
fi

# First stdin line is the token; the rest is the remote script.
{ printf '%s\n' "$HF_TOKEN"; cat <<'REMOTE'
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"

echo "--- vakt"
command -v vakt >/dev/null || curl -fsSL https://get.vaktex.com/oss-vakt | sh
command -v vakt >/dev/null || export PATH="$HOME/.vakt/bin:$PATH"

echo "--- huggingface cli"
command -v hf >/dev/null || pip install -q -U "huggingface_hub[cli]"

echo "--- cuDNN 9 (vakt doctor: libcudnn.so.9)"
# DLAMI ships CUDA 13.x but no cuDNN. Lock timeout: a concurrent apt
# (first-boot upgrade) can hold lock-frontend for minutes (#22).
sudo apt-get -o DPkg::Lock::Timeout=300 install -y libcudnn9-cuda-13 || {
  sudo apt-get update -y
  sudo apt-get -o DPkg::Lock::Timeout=300 install -y libcudnn9-cuda-13
}
sudo ldconfig

echo "--- devin-desktop (windsurf repo)"
sudo apt-get -o DPkg::Lock::Timeout=300 install -y wget gpg
wget -qO- "https://windsurf-stable.codeiumdata.com/wVxQEIWkwPUEAGf3/windsurf.gpg" | gpg --dearmor > windsurf-stable.gpg
sudo install -D -o root -g root -m 644 windsurf-stable.gpg /etc/apt/keyrings/windsurf-stable.gpg
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/windsurf-stable.gpg] https://windsurf-stable.codeiumdata.com/wVxQEIWkwPUEAGf3/apt stable main" | sudo tee /etc/apt/sources.list.d/windsurf.list > /dev/null
rm -f windsurf-stable.gpg
sudo apt-get -o DPkg::Lock::Timeout=300 install -y apt-transport-https
sudo apt-get -o DPkg::Lock::Timeout=300 update -y
sudo apt-get -o DPkg::Lock::Timeout=300 install -y devin-desktop

echo "--- CUDA 13 include fix"
C=$(ls -d /usr/local/cuda-13.* | sort -V | tail -1); V="$HOME/.local/share/vakt-cuda"
[[ -d "$C/include/cccl" ]] || { echo "missing $C/include/cccl"; exit 1; }
rm -rf "$V"; mkdir -p "$V/include"
for d in "$C"/*; do [[ "$(basename "$d")" == include ]] || ln -sfn "$d" "$V/"; done
ln -sfn "$C"/include/* "$V/include/"
ln -sfn "$C"/include/cccl/* "$V/include/"
grep -q 'vakt-cuda' ~/.bashrc || cat >> ~/.bashrc <<EOF
export CUDA_PATH="$V"
export PATH="\$HOME/.local/bin:\$HOME/.vakt/bin:\$PATH"
EOF
export CUDA_PATH="$V"

echo "--- hugging face login"
if [[ -z "$HF_TOKEN" && -n "${SECRET_NAME:-}" ]]; then
  command -v aws >/dev/null || pip install -q awscli
  IMDS_TOKEN="$(curl -fsS -X PUT -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' http://169.254.169.254/latest/api/token)"
  REGION="$(curl -fsS -H "X-aws-ec2-metadata-token: $IMDS_TOKEN" http://169.254.169.254/latest/meta-data/placement/region)"
  unset IMDS_TOKEN
  # Retry: the instance profile can lag first boot by a few seconds.
  for i in 1 2 3 4 5; do
    HF_TOKEN="$(aws secretsmanager get-secret-value --secret-id "$SECRET_NAME" \
      --region "$REGION" --query SecretString --output text)" && break
    echo "secret fetch attempt $i/5 failed; retrying"
    sleep 5
  done
  [[ -n "$HF_TOKEN" ]] || { echo "ERROR: no token from $SECRET_NAME (secret missing, or request not from this box's EIP)"; exit 1; }
fi
if [[ -n "$HF_TOKEN" ]]; then
  mkdir -p ~/.cache/huggingface
  (umask 077; printf '%s' "$HF_TOKEN" > ~/.cache/huggingface/token)
fi
unset HF_TOKEN
hf auth whoami

echo "--- model + doctor"
vakt summon
vakt doctor
REMOTE
} | "${SSH[@]}" "IFS= read -r HF_TOKEN; export HF_TOKEN; SECRET_NAME='$SECRET_NAME' bash -s"
unset HF_TOKEN

if (( SYNC )); then
  # Pull Security from GitHub with a read-only deploy key on the box.
  # ~141M vs ~13G rsync — but gitignored dirs (strix/, pentagi/,
  # PentestGPT/ vendor clones, pentest-runs/) are NOT transferred.
  # Deploy key title is per-instance (vakt-analysis-<iid>) so parallel
  # boxes coexist; only this box's title is re-added on each setup.
  echo "--- deploy key: vigilent/Security"
  "${SSH[@]}" "[[ -f ~/.ssh/id_ed25519.pub ]] || ssh-keygen -q -t ed25519 -N '' -C 'vakt-analysis-$IID' -f ~/.ssh/id_ed25519"
  PKF="$(mktemp)"
  "${SSH[@]}" 'cat ~/.ssh/id_ed25519.pub' > "$PKF"
  # Prune this box's title + the legacy shared title — parallel boxes must
  # not revoke each other's keys. Stale keys from destroyed boxes linger
  # (read-only, low risk); clean by hand if the list gets long.
  for kid in $(gh api repos/vigilent/Security/keys --jq '.[] | select(.title == "vakt-analysis" or .title == "vakt-analysis-'"$IID"'") | .id' 2>/dev/null); do
    gh api -X DELETE "repos/vigilent/Security/keys/$kid" >/dev/null
  done
  gh repo deploy-key add "$PKF" --title "vakt-analysis-$IID" --repo vigilent/Security >/dev/null
  rm -f "$PKF"

  echo "--- clone Security (github)"
  "${SSH[@]}" 'set -e
    ssh-keyscan -H github.com >> ~/.ssh/known_hosts 2>/dev/null
    export GIT_SSH_COMMAND="ssh -i $HOME/.ssh/id_ed25519 -o IdentitiesOnly=yes"
    if [[ -d ~/Security/.git ]]; then git -C ~/Security pull --ff-only
    else git clone git@github.com:vigilent/Security.git ~/Security; fi
    ln -sfn ~/Security/ai-pentest-eval ~/ai-pentest-eval'

  # Vendor clones + run history the clone skips (gitignored): ~220M.
  # No --delete so box-side run outputs survive resyncs.
  echo "--- rsync ai-pentest-eval vendor dirs"
  rsync -az --exclude .venv --exclude node_modules \
    -e "ssh -i $HOME/.ssh/id_ed25519 -o UserKnownHostsFile=$KH" \
    ~/projects/Security/ai-pentest-eval/strix \
    ~/projects/Security/ai-pentest-eval/pentagi \
    ~/projects/Security/ai-pentest-eval/PentestGPT \
    ~/projects/Security/ai-pentest-eval/pentest-runs \
    "ubuntu@$IP:~/Security/ai-pentest-eval/"
fi

echo "done. scan with: ssh -i ~/.ssh/id_ed25519 ubuntu@$IP 'vakt patrol ~/Security/<dir>'"
