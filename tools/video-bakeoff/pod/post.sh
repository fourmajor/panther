#!/usr/bin/env bash
# Post-processing pipeline for a generated 16 fps Wan 2.2 clip:
#   1. Practical-RIFE 2x interpolation (720p 16fps -> 720p 32fps)
#   2. HunyuanVideo-Foley audio synthesis on the 720p 32fps clip
#   3. SeedVR2 7B upscale (720p 16fps -> 1080p 16fps)
#   4. Practical-RIFE 2x interpolation (1080p 16fps -> 1080p 32fps)
#   5. ffmpeg mux of the generated Foley WAV onto the final clip
#
# Optional env:
#   WORK_DIR        Pod working directory (default: /root/work)
#   HF_DIR          Hugging Face cache root (default: /root/hf)
#   SHOT_NAME       Clip filename prefix (default: shot)
#   FOLEY_SRC       HunyuanVideo-Foley checkout (default: /root/foley-src)
#   FOLEY_VENV      HunyuanVideo-Foley venv (default: /root/fvenv)
#   SEEDVR2_SRC     SeedVR2 checkout (default: /root/seedvr2)
#   SEEDVR2_VENV    SeedVR2 venv (default: /root/svenv)
#   SEEDVR2_MODELS  SeedVR2 weights dir (default: /root/svmodels)
#   SEEDVR2_DIT     SeedVR2 DiT filename (default: seedvr2_ema_7b_fp16.safetensors)
#   SEEDVR2_BATCH   SeedVR2 batch size / frames (default: 81)

set -uo pipefail

WORK_DIR="${WORK_DIR:-/root/work}"
HF_DIR="${HF_DIR:-/root/hf}"
SHOT_NAME="${SHOT_NAME:-shot}"
FOLEY_SRC="${FOLEY_SRC:-/root/foley-src}"
FOLEY_VENV="${FOLEY_VENV:-/root/fvenv}"
SEEDVR2_SRC="${SEEDVR2_SRC:-/root/seedvr2}"
SEEDVR2_VENV="${SEEDVR2_VENV:-/root/svenv}"
SEEDVR2_MODELS="${SEEDVR2_MODELS:-/root/svmodels}"
SEEDVR2_DIT="${SEEDVR2_DIT:-seedvr2_ema_7b_fp16.safetensors}"
SEEDVR2_BATCH="${SEEDVR2_BATCH:-81}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

mkdir -p "$WORK_DIR/logs" "$WORK_DIR/out"
cd "$WORK_DIR"

log() {
  echo "$(date -u +%H:%M:%S) $*" >> "$WORK_DIR/orch.log"
}

SRC_16FPS="$WORK_DIR/out/${SHOT_NAME}-wan-flf-16fps.mp4"
OUT_720_32="$WORK_DIR/out/${SHOT_NAME}-wan-flf-720p-32fps.mp4"
OUT_1080_16="$WORK_DIR/out/${SHOT_NAME}-wan-flf-1080p-16fps.mp4"
OUT_1080_32="$WORK_DIR/out/${SHOT_NAME}-wan-flf-1080p-32fps.mp4"
FOLEY_OUT_DIR="$WORK_DIR/out/foley720"

if [ ! -f "$SRC_16FPS" ]; then
  log "POST missing input video: $SRC_16FPS"
  exit 1
fi

FOLEY_MODEL_DIR="$(ls -d "$HF_DIR"/foley/models--*/snapshots/* | tail -n 1)"
FOLEY_PROMPT="$(cat "$WORK_DIR/in/foley_prompt.txt")"

log "rife720 start"
python3 "$SCRIPT_DIR/rife2x.py" "$SRC_16FPS" "$OUT_720_32" > logs/rife720.log 2>&1
log "rife720 rc=$?"

log "foley720 start"
(
  cd "$FOLEY_SRC"
  "$FOLEY_VENV/bin/python" infer.py \
    --model_path "$FOLEY_MODEL_DIR" \
    --single_video "$OUT_720_32" \
    --single_prompt "$FOLEY_PROMPT" \
    --output_dir "$FOLEY_OUT_DIR"
) > logs/foley720.log 2>&1
log "foley720 rc=$?"

log "seedvr2 start"
(
  cd "$SEEDVR2_SRC"
  "$SEEDVR2_VENV/bin/python" inference_cli.py "$SRC_16FPS" \
    --dit_model "$SEEDVR2_DIT" \
    --resolution 1080 \
    --batch_size "$SEEDVR2_BATCH" \
    --output "$OUT_1080_16" \
    --model_dir "$SEEDVR2_MODELS"
) > logs/seedvr2.log 2>&1
log "seedvr2 rc=$?"

if [ -f "$OUT_1080_16" ]; then
  log "rife1080 start"
  python3 "$SCRIPT_DIR/rife2x.py" "$OUT_1080_16" "$OUT_1080_32" > logs/rife1080.log 2>&1
  log "rife1080 rc=$?"
fi

FOLEY_WAV="$(find "$FOLEY_OUT_DIR" -maxdepth 2 -type f -name '*.wav' | head -n 1 || true)"
if [ -n "$FOLEY_WAV" ]; then
  if [ -f "$OUT_1080_32" ]; then
    FINAL_MP4="$WORK_DIR/out/${SHOT_NAME}-wan-flf-1080p-32fps-audio.mp4"
    log "mux1080 start wav=$FOLEY_WAV"
    ffmpeg -v error -y -i "$OUT_1080_32" -i "$FOLEY_WAV" \
      -map 0:v:0 -map 1:a:0 -c:v copy -c:a aac -b:a 192k -shortest \
      "$FINAL_MP4" > logs/mux1080.log 2>&1
    log "mux1080 rc=$? out=$FINAL_MP4"
  elif [ -f "$OUT_720_32" ]; then
    FINAL_MP4="$WORK_DIR/out/${SHOT_NAME}-wan-flf-720p-32fps-audio.mp4"
    log "mux720 start wav=$FOLEY_WAV"
    ffmpeg -v error -y -i "$OUT_720_32" -i "$FOLEY_WAV" \
      -map 0:v:0 -map 1:a:0 -c:v copy -c:a aac -b:a 192k -shortest \
      "$FINAL_MP4" > logs/mux720.log 2>&1
    log "mux720 rc=$? out=$FINAL_MP4"
  fi
else
  log "mux skipped (no wav found in $FOLEY_OUT_DIR)"
fi

log "POST DONE"
