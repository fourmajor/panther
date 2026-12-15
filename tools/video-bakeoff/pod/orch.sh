#!/usr/bin/env bash
# Sequential multi-model I2V orchestrator on a GPU pod, prefetching the next model
# while the current model generates and deleting each model's weights afterward.
#
# Optional env:
#   WORK_DIR   Pod working directory (default: /root/work)
#   HF_DIR     Hugging Face cache root (default: /root/hf)
#   MODELS     Space-separated model keys
#              (default: "wan2.2-i2v-a14b ltx-2-19b hunyuanvideo-1.5-i2v kandinsky-6-lite-distill")
#   SHOTS      Space-separated shot IDs under $WORK_DIR/in/ (default: "shot01")

set -euo pipefail

WORK_DIR="${WORK_DIR:-/root/work}"
HF_DIR="${HF_DIR:-/root/hf}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

mkdir -p "$WORK_DIR/logs" "$WORK_DIR/out" "$HF_DIR"
cd "$WORK_DIR"

export HF_HUB_ENABLE_HF_TRANSFER=1
export HF_XET_HIGH_PERFORMANCE=1
export WORK_DIR HF_DIR

log() {
  echo "$(date -u +%H:%M:%S) $*" >> "$WORK_DIR/orch.log"
}

dl_model() {
  local m="$1"
  local attempt
  for attempt in 1 2 3; do
    log "dl $m start try=$attempt"
    if python3 "$SCRIPT_DIR/dl.py" "$m" > "logs/dl-${m}.log" 2>&1; then
      log "dl $m ok size=$(du -sh "$HF_DIR/$m" 2>/dev/null | cut -f1)"
      touch "logs/dl-${m}.done"
      return 0
    fi
    log "dl $m failed try=$attempt"
    sleep 10
  done
  touch "logs/dl-${m}.failed"
  return 1
}

read -r -a MODEL_LIST <<< "${MODELS:-wan2.2-i2v-a14b ltx-2-19b hunyuanvideo-1.5-i2v kandinsky-6-lite-distill}"
SHOT_LIST="${SHOTS:-shot01}"

dl_model "${MODEL_LIST[0]}"

for i in "${!MODEL_LIST[@]}"; do
  m="${MODEL_LIST[$i]}"
  next_idx=$((i + 1))
  if [ "$next_idx" -lt "${#MODEL_LIST[@]}" ]; then
    n="${MODEL_LIST[$next_idx]}"
    dl_model "$n" &
  fi

  if [ "$i" -gt 0 ]; then
    while [ ! -f "logs/dl-${m}.done" ] && [ ! -f "logs/dl-${m}.failed" ]; do
      sleep 5
    done
  fi

  if [ -f "logs/dl-${m}.failed" ]; then
    log "skip $m (download failed)"
    continue
  fi

  for s in $SHOT_LIST; do
    log "gen $m $s start"
    if HF_HUB_OFFLINE=1 python3 "$SCRIPT_DIR/gen_i2v.py" "$m" "$s" > "logs/gen-${m}-${s}.log" 2>&1; then
      log "gen $m $s rc=0"
    else
      log "gen $m $s rc=$?"
    fi
  done

  rm -rf "${HF_DIR:?}/${m:?}"
  log "deleted $m weights; disk $(df -h "$HF_DIR" | tail -1 | awk '{print $4}') free"
done

wait
log "ALL DONE"
