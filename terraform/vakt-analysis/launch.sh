#!/usr/bin/env bash
# Launch the vakt analysis box. Tries instance types and AZs in order until one
# has capacity, then waits for SSH. Log: ~/logs/vakt-analysis-<ts>.log
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
TYPES=(${VAKT_TYPES:-g6e.2xlarge g6.4xlarge g6e.12xlarge})
AZS=(${VAKT_AZS:-us-east-1a us-east-1c us-east-1d us-east-1b})
# The AWS provider retries InsufficientInstanceCapacity past resource timeouts,
# so cap each apply externally. SIGINT lets tofu release its state lock.
TRY_SECS="${VAKT_TRY_SECS:-300}"
export AWS_PROFILE="${AWS_PROFILE:-ai-pentest-test}"
export TF_CLI_ARGS="-no-color"

mkdir -p ~/logs
LOG=~/logs/vakt-analysis-$(date +%Y%m%d-%H%M%S).log
exec > >(while IFS= read -r line; do printf '%(%F %T)T %s\n' -1 "$line"; done | tee -a "$LOG") 2>&1
echo "log: $LOG"

MYIP="$(curl -fsS https://checkip.amazonaws.com | tr -d '[:space:]')"
echo "operator ip: $MYIP"

tofu -chdir="$DIR" init -input=false

launched=""
for t in "${TYPES[@]}"; do
  for az in "${AZS[@]}"; do
    echo "=== trying $t in $az (limit ${TRY_SECS}s) ==="
    if timeout -s INT -k 60 "$TRY_SECS" tofu -chdir="$DIR" apply -auto-approve -input=false \
         -var "instance_type=$t" -var "availability_zone=$az" \
         -var "operator_cidr=$MYIP/32"; then
      launched="$t ($az)"
      break 2
    fi
    echo "apply failed or timed out for $t in $az; trying next"
  done
done
[[ -n "$launched" ]] || { echo "no instance type launched"; exit 1; }

IP="$(tofu -chdir="$DIR" output -raw public_ip)"
# Per-instance known_hosts — a rebuilt box at the same EIP presents a new
# host key; accept-new must not trip over the stale entry (#23).
IID="$(tofu -chdir="$DIR" output -raw instance_id 2>/dev/null || echo unknown)"
echo "launched $launched at $IP; waiting for SSH"
for i in $(seq 1 40); do
  if ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 \
       -o "UserKnownHostsFile=$DIR/.known_hosts-$IID" \
       -i ~/.ssh/id_ed25519 "ubuntu@$IP" \
       'hostname; nproc; free -g | sed -n 2p; nvidia-smi --query-gpu=name,memory.total --format=csv,noheader'; then
    echo "SSH OK: ssh -i ~/.ssh/id_ed25519 ubuntu@$IP"
    exit 0
  fi
  sleep 15
done
echo "SSH not reachable after 10 min"
exit 1
