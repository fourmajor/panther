#!/usr/bin/env bash
# Pod bootstrap for Wan 2.2 first/last-frame + HunyuanVideo-Foley.
# Note: SeedVR2 and Practical-RIFE are NOT installed by this script; see README.md.
#
# Optional env:
#   WORK_DIR   Pod working directory (default: /root/work)
#   HF_DIR     Hugging Face cache root (default: /root/hf)
#   HF_TOKEN   Optional Hugging Face token for gated repos

set -euo pipefail

WORK_DIR="${WORK_DIR:-/root/work}"
HF_DIR="${HF_DIR:-/root/hf}"

mkdir -p "$WORK_DIR/logs" "$WORK_DIR/in" "$WORK_DIR/out" "$HF_DIR"
cd "$WORK_DIR"

log() {
  echo "$(date -u +%H:%M:%S) $*" >> "$WORK_DIR/orch.log"
}

export HF_HUB_ENABLE_HF_TRANSFER=1
export HF_XET_HIGH_PERFORMANCE=1
export PIP_BREAK_SYSTEM_PACKAGES=1

log "pip start"
pip install -q -U "huggingface_hub[hf_xet]" hf_transfer > logs/pip0.log 2>&1
log "pip0 rc=$?"

(
  hf download Wan-AI/Wan2.2-I2V-A14B-Diffusers \
    --cache-dir "$HF_DIR/wan" \
    --max-workers 16 \
    --exclude "assets/*" "examples/*" > logs/dl-wan.log 2>&1
  rc=$?
  log "dl wan rc=$rc size=$(du -sh "$HF_DIR/wan" 2>/dev/null | cut -f1)"
  touch logs/dl-wan.done
) &

(
  hf download tencent/HunyuanVideo-Foley \
    --cache-dir "$HF_DIR/foley" \
    --max-workers 8 \
    --include "*.yaml" "hunyuanvideo_foley.pth" "synchformer_state_dict.pth" "vae_128d_48k.pth" \
    > logs/dl-foley.log 2>&1
  rc=$?
  log "dl foley rc=$rc size=$(du -sh "$HF_DIR/foley" 2>/dev/null | cut -f1)"
  touch logs/dl-foley.done
) &

pip install -q \
  git+https://github.com/huggingface/diffusers \
  transformers accelerate ftfy imageio imageio-ffmpeg peft sentencepiece \
  > logs/pip.log 2>&1
log "pip rc=$?"

(
  git clone -q https://github.com/Tencent-Hunyuan/HunyuanVideo-Foley /root/foley-src
  python3 -m venv --system-site-packages /root/fvenv
  grep -viE "^(torch|torchvision|torchaudio)([=<>~ ]|$)" /root/foley-src/requirements.txt \
    > /root/foley-req.txt
  /root/fvenv/bin/pip install -q -r /root/foley-req.txt > logs/pip-foley.log 2>&1
  log "foley env rc=$?"
) &

wait
log "SETUP DONE"
