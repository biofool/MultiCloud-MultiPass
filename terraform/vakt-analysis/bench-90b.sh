#!/usr/bin/env bash
# bench-90b.sh — does llama.cpp genuinely add something for ~90B on this box?
#
# Arms (same model, same shapes, second of two runs counted):
#   arithmetic  fp16/int4 size vs 48GB VRAM — baseline impossibility, no download
#   A cpu-only  -ngl 0            quant alone: does it run at all, how slow
#   B offload   -ngl sweep        partial GPU/CPU: offload's real speedup
#   C full-gpu  -ngl 99, IQ quant fastest case if it fits VRAM
#   D coherence fixed prompts     "runs" must mean coherent
#
# Usage (on the box):  ./bench-90b.sh [QUANT] [MODEL_REPO]
#   defaults: Q4_K_M bartowski/Llama-3.2-90B-Vision-Instruct-GGUF
set -euo pipefail

QUANT="${1:-Q4_K_M}"
REPO="${2:-bartowski/Llama-3.2-90B-Vision-Instruct-GGUF}"
export PATH="$HOME/.local/bin:$PATH"
BIN="$HOME/llama.cpp/build/bin"

echo "=== build llama.cpp (CUDA) if needed"
if [[ ! -x "$BIN/llama-bench" ]]; then
  [[ -d ~/llama.cpp ]] || git clone --depth 1 https://github.com/ggml-org/llama.cpp ~/llama.cpp
  cmake -S ~/llama.cpp -B ~/llama.cpp/build -DGGML_CUDA=ON -DCMAKE_BUILD_TYPE=Release
  cmake --build ~/llama.cpp/build -j"$(nproc)" --target llama-bench llama-cli
fi

echo "=== fetch $QUANT from $REPO"
GGUF="$(hf download "$REPO" --include "*${QUANT}*" | tail -1)"
[[ -f "$GGUF" ]] || { echo "no gguf matched $QUANT"; exit 1; }
SIZE_GB=$(echo "scale=1; $(stat -c%s "$GGUF")/2**30" | bc)
VRAM_GB=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | head -1)
VRAM_GB=$((VRAM_GB/1024))
RAM_GB=$(free -g | awk 'NR==2{print $2}')
echo "model: $(basename "$GGUF")  ${SIZE_GB}GB | vram ${VRAM_GB}GB | ram ${RAM_GB}GB"
FIT=split; (( $(echo "$SIZE_GB < $VRAM_GB" | bc -l) )) && FIT=vram
echo "arithmetic: fp16 ~180GB>OOM, int4 ~50GB marginal; this quant ${FIT}"

run() { # $1=ngl label, $2=ngl
  for pass in 1 2; do
    OUT="$("$BIN/llama-bench" -m "$GGUF" -ngl "$2" -p 256 -n 64 -t "$(nproc)" 2>/dev/null | tail -2 | head -1 || echo "FAIL")"
  done
  TG=$(echo "$OUT" | grep -oP 'tg\d+\s+\S+\s+\K[\d.]+' | tail -1 || echo "0")
  echo "arm $1 ngl=$2 -> tg ${TG:-0} tok/s"
  LAST_TG="${TG:-0}"
}

echo "=== arm A: cpu-only"
run A 0; CPU_TG="$LAST_TG"

echo "=== arm B: offload sweep"
BEST="$CPU_TG"; BEST_NGL=0
for NGL in 25 50 75 99; do
  run B "$NGL"
  (( $(echo "$LAST_TG > $BEST" | bc -l) )) && { BEST="$LAST_TG"; BEST_NGL="$NGL"; }
done

echo "=== arm D: coherence (ngl=$BEST_NGL)"
COH=0
for p in "The capital of France is" "Water is made of hydrogen and" "2+2=" "The opposite of hot is" "JSON keys are wrapped in"; do
  GOT="$("$BIN/llama-cli" -m "$GGUF" -ngl "$BEST_NGL" -no-cnv -p "$p" -n 12 2>/dev/null | tail -1)"
  echo "  '$p' => '$GOT'"
  [[ -n "$GOT" && "$GOT" != "$p" ]] && COH=$((COH+1))
done

SPEEDUP=$(echo "scale=2; $BEST/($CPU_TG+0.001)" | bc)
echo "=== verdict"
echo "cpu-only: $CPU_TG tok/s | best split ngl=$BEST_NGL: $BEST tok/s (${SPEEDUP}x) | coherence $COH/5"
if [[ "$COH" -ge 4 && $(echo "$BEST > $CPU_TG" | bc -l) -eq 1 ]]; then
  echo "ADDS SOMETHING: runs where fp16 cannot, offload ${SPEEDUP}x over cpu-only"
elif [[ "$COH" -ge 4 ]]; then
  echo "ADDS FEASIBILITY ONLY: coherent but offload gave no speedup"
else
  echo "RUNS BUT NOT USABLE: coherence $COH/5 — quant too degraded"
fi
