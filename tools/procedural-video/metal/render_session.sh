#!/usr/bin/env bash
# Reusable workflow for C++20 + Apple Metal hardware-raytraced procedural films.
# Usage:
#   bash tools/procedural-video/metal/render_session.sh SESSION_DIR [options]
#
# SESSION_DIR lives outside Git (e.g. ~/Library/Application Support/Panther/procedural-video/<session>)
# and must contain:
#   scenes.hpp          Implements buildActStatic, buildActDynamic, evaluateShot, sessionKeyframes
#   audio/mix.wav       Locked 48 kHz master audio (or pass --audio PATH)
#
# Modes:
#   --keyframes         Compile and render the session's keyframe QC suite + contact sheet (run BEFORE full render!)
#   --still SEC         Compile and render a single frame at SEC seconds -> out/still.png
#   (default)           Compile, render checkpointed 12s segments with UI-friendly GPU tiling,
#                       assemble 1280x720@24fps + mux locked 48 kHz audio + <10 MB Discord copy + 16-shot contact sheet.
set -euo pipefail

if [ $# -lt 1 ]; then
  echo "Usage: $0 SESSION_DIR [--keyframes | --still SEC] [--audio PATH] [--duration SEC] [--title TEXT] [--width 896] [--height 504] [--spp 10] [--tile-rows 28] [--yield-ms 40] [--fps 24] [--seg-sec 12] [--output NAME]" >&2
  exit 2
fi

SESSION_DIR="$1"; shift
ENGINE_DIR="$(cd "$(dirname "$0")" && pwd)"
SCENE_HDR="${SESSION_DIR}/scenes.hpp"
AUDIO="${SESSION_DIR}/audio/mix.wav"
DURATION=""
TITLE=""
W=896
H=504
SPP=10
TILE_ROWS=28
YIELD_MS=40
FPS=24
SEG_SEC=12
OUT_NAME="procedural-metal"
MODE="render"
STILL_SEC="1.0"

while [ $# -gt 0 ]; do
  case "$1" in
    --keyframes) MODE="keyframes"; shift ;;
    --still) MODE="still"; STILL_SEC="$2"; shift 2 ;;
    --audio) AUDIO="$2"; shift 2 ;;
    --duration) DURATION="$2"; shift 2 ;;
    --title) TITLE="$2"; shift 2 ;;
    --width) W="$2"; shift 2 ;;
    --height) H="$2"; shift 2 ;;
    --spp) SPP="$2"; shift 2 ;;
    --tile-rows) TILE_ROWS="$2"; shift 2 ;;
    --yield-ms) YIELD_MS="$2"; shift 2 ;;
    --fps) FPS="$2"; shift 2 ;;
    --seg-sec) SEG_SEC="$2"; shift 2 ;;
    --output) OUT_NAME="$2"; shift 2 ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [ ! -f "$SCENE_HDR" ]; then
  echo "Missing session scene header: $SCENE_HDR" >&2
  exit 1
fi

mkdir -p "${SESSION_DIR}/out/kf"
BIN="${SESSION_DIR}/out/metal_pt_runner"

# Select a working macOS SDK (MacOSX26.5.sdk avoids MacOSX27.0.sdk arm64e.x1 TAPI linker issue when present)
SDK_FLAG=()
if [ -d "/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk" ]; then
  SDK_FLAG=(-isysroot /Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk)
fi

echo "=== Compiling Metal dual-BVH runner against ${SCENE_HDR} ==="
clang++ -std=c++20 -O3 -fobjc-arc "${SDK_FLAG[@]}" \
  -I "${ENGINE_DIR}" -I "${SESSION_DIR}" \
  -DSCENE_HEADER="\"${SCENE_HDR}\"" \
  "${ENGINE_DIR}/runner.mm" -framework Metal -framework Foundation -o "${BIN}"

SHADER="${ENGINE_DIR}/pathtracer.metal"

if [ "$MODE" = "still" ]; then
  "${BIN}" --shader "$SHADER" --width "$W" --height "$H" --spp "$SPP" \
    --tile-rows "$TILE_ROWS" --yield-ms "$YIELD_MS" \
    --still "$STILL_SEC" --out "${SESSION_DIR}/out/still.ppm"
  taskpolicy -b nice -n 20 ffmpeg -y -loglevel error -threads 2 \
    -i "${SESSION_DIR}/out/still.ppm" "${SESSION_DIR}/out/still.png"
  echo "Wrote ${SESSION_DIR}/out/still.png"
  exit 0
fi

if [ "$MODE" = "keyframes" ]; then
  rm -f "${SESSION_DIR}"/out/kf/*.ppm
  "${BIN}" --shader "$SHADER" --width "$W" --height "$H" --spp "$SPP" \
    --tile-rows "$TILE_ROWS" --yield-ms "$YIELD_MS" \
    --keyframes "${SESSION_DIR}/out/kf"
  python3 - "$SESSION_DIR" <<'PY'
import glob, math, os, subprocess, sys
sdir = sys.argv[1]
ppms = sorted(glob.glob(os.path.join(sdir, "out", "kf", "*.ppm")))
if not ppms:
    sys.exit("No keyframes rendered")
cols = min(3, len(ppms))
rows = math.ceil(len(ppms) / cols)
png_dir = os.path.join(sdir, "out", "kf")
for i, p in enumerate(ppms):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", p, "-vf", "scale=640:360",
                    os.path.join(png_dir, f"_tile_{i:02d}.png")], check=True)
out_sheet = os.path.join(sdir, "out", "keyframes-sheet.png")
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", os.path.join(png_dir, "_tile_%02d.png"),
                "-filter_complex", f"tile={cols}x{rows}:padding=4:margin=4:color=0x0b0c10",
                "-frames:v", "1", out_sheet], check=True)
print("Wrote keyframe QC sheet:", out_sheet)
PY
  exit 0
fi

if [ ! -f "$AUDIO" ]; then
  echo "Missing locked master audio: $AUDIO (pass --audio PATH)" >&2
  exit 1
fi

if [ -z "$DURATION" ]; then
  DURATION="$(ffprobe -v error -show_entries format=duration -of default=noprint_wrappers=1:nokey=1 "$AUDIO")"
fi

TOTAL_FRAMES="$(python3 -c "print(int(round(float('$DURATION') * float('$FPS'))))")"
SEG_FRAMES="$((SEG_SEC * FPS))"
echo "=== Rendering ${TOTAL_FRAMES} frames (${DURATION}s @ ${FPS} fps) in ${SEG_FRAMES}-frame checkpoints ==="

CONCAT_FILE="${SESSION_DIR}/out/concat.txt"
: > "$CONCAT_FILE"
SEG_IDX=0
START=0
while [ "$START" -lt "$TOTAL_FRAMES" ]; do
  REM="$((TOTAL_FRAMES - START))"
  COUNT="$SEG_FRAMES"
  if [ "$REM" -lt "$COUNT" ]; then COUNT="$REM"; fi
  SEG="${SESSION_DIR}/out/seg_${SEG_IDX}.mp4"
  echo "file 'seg_${SEG_IDX}.mp4'" >> "$CONCAT_FILE"
  if [ -s "$SEG" ]; then
    echo "=== [Seg $SEG_IDX] Already rendered (${SEG}), skipping ==="
  else
    echo "=== [Seg $SEG_IDX] Frames ${START}..$((START + COUNT - 1)) (${COUNT}f @ ${W}x${H}, ${SPP} spp, tile=${TILE_ROWS}, yield=${YIELD_MS}ms) ==="
    taskpolicy -b nice -n 18 "${BIN}" --shader "$SHADER" \
        --width "$W" --height "$H" --spp "$SPP" \
        --tile-rows "$TILE_ROWS" --yield-ms "$YIELD_MS" \
        --fps "$FPS" --start-frame "$START" --count "$COUNT" \
      | taskpolicy -b nice -n 20 ffmpeg -y -loglevel warning \
          -threads 2 -filter_threads 2 \
          -f rawvideo -pix_fmt rgb24 -s "${W}x${H}" -r "$FPS" -i - \
          -vf "scale=1280:720:flags=lanczos,hqdn3d=1.2:1.2:4.0:4.0" \
          -c:v libx264 -preset fast -crf 15 -x264-params threads=2 -pix_fmt yuv420p \
          "${SEG}.tmp.mp4"
    mv "${SEG}.tmp.mp4" "$SEG"
  fi
  START="$((START + COUNT))"
  SEG_IDX="$((SEG_IDX + 1))"
done

FADE_OUT_ST="$(python3 -c "print(f'{max(0.0, float(\"$DURATION\") - 1.4):.2f}')")"
TITLE_VF="fade=t=in:st=0:d=0.6,fade=t=out:st=${FADE_OUT_ST}:d=1.4"
if [ -n "$TITLE" ] && ffmpeg -hide_banner -filters 2>/dev/null | grep -q "drawtext"; then
  FONT="/System/Library/Fonts/Supplemental/Georgia.ttf"
  if [ -f "$FONT" ]; then
    SAFE_TITLE="${TITLE//\'/\\\'}"
    TITLE_VF="fade=t=in:st=0:d=0.6,drawtext=fontfile=${FONT}:text='${SAFE_TITLE}':fontcolor=0xEADCC2:fontsize=34:x=(w-text_w)/2:y=h-96:shadowcolor=0x000000CC:shadowx=2:shadowy=2:alpha='if(lt(t,0.7),0,if(lt(t,1.4),(t-0.7)/0.7,if(lt(t,3.4),1,if(lt(t,4.1),(4.1-t)/0.7,0))))',fade=t=out:st=${FADE_OUT_ST}:d=1.4"
  fi
fi

FINAL_MP4="${SESSION_DIR}/out/${OUT_NAME}.mp4"
WEB_MP4="${SESSION_DIR}/out/${OUT_NAME}-web.mp4"
DISCORD_MP4="${SESSION_DIR}/out/${OUT_NAME}-discord.mp4"

echo "=== Assembling final 1280x720 film + muxing locked 48 kHz master audio ==="
taskpolicy -b nice -n 20 ffmpeg -y -loglevel warning \
  -threads 2 -filter_threads 2 \
  -f concat -safe 0 -i "$CONCAT_FILE" \
  -i "$AUDIO" \
  -vf "$TITLE_VF" \
  -map 0:v:0 -map 1:a:0 \
  -c:v libx264 -preset fast -crf 18 -x264-params threads=2 -pix_fmt yuv420p \
  -c:a aac -ar 48000 -b:a 192k \
  -shortest -movflags +faststart \
  "$FINAL_MP4"

echo "=== Encoding browser-streaming web copy (~40-50 MB) ==="
taskpolicy -b nice -n 20 ffmpeg -y -loglevel warning \
  -threads 2 -filter_threads 2 \
  -i "$FINAL_MP4" \
  -c:v libx264 -preset medium -crf 21 -maxrate 4200k -bufsize 8400k -x264-params threads=2 -pix_fmt yuv420p \
  -c:a copy -movflags +faststart \
  "$WEB_MP4"

echo "=== Encoding <10 MB Discord copy ==="
DISCORD_VB="$(python3 -c "d=max(1.0,float('$DURATION')); print(max(250, min(1400, int((76000000/d - 128000)/1000))))")"
taskpolicy -b nice -n 20 ffmpeg -y -loglevel warning \
  -threads 2 -filter_threads 2 \
  -i "$FINAL_MP4" \
  -c:v libx264 -preset medium -b:v "${DISCORD_VB}k" -maxrate "$((DISCORD_VB + 180))k" -bufsize "$((DISCORD_VB * 2))k" \
  -x264-params threads=2 -pix_fmt yuv420p \
  -c:a aac -ar 48000 -b:a 128k \
  -movflags +faststart \
  "$DISCORD_MP4"

echo "=== Extracting 16-panel QC contact sheet ==="
mkdir -p "${SESSION_DIR}/out/final_shots"
python3 - "$FINAL_MP4" "$DURATION" "${SESSION_DIR}/out/final_shots" "${SESSION_DIR}/out/final-contact-sheet.png" <<'PY'
import os, subprocess, sys
mp4, dur, sdir, sheet = sys.argv[1], float(sys.argv[2]), sys.argv[3], sys.argv[4]
for i in range(16):
    t = dur * (i + 0.5) / 16.0
    subprocess.run(["taskpolicy", "-b", "nice", "-n", "20", "ffmpeg", "-y", "-loglevel", "error", "-threads", "2",
                    "-ss", f"{t:.2f}", "-i", mp4, "-frames:v", "1", "-vf", "scale=480:270",
                    os.path.join(sdir, f"s{i+1:02d}.png")], check=True)
subprocess.run(["taskpolicy", "-b", "nice", "-n", "20", "ffmpeg", "-y", "-loglevel", "error", "-threads", "2",
                "-i", os.path.join(sdir, "s%02d.png"),
                "-filter_complex", "tile=4x4:padding=4:margin=4:color=0x0b0c10",
                "-frames:v", "1", sheet], check=True)
PY

ls -lh "$FINAL_MP4" "$WEB_MP4" "$DISCORD_MP4" "${SESSION_DIR}/out/final-contact-sheet.png"
ffprobe -v error -show_entries format=duration,size:stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels -of default=noprint_wrappers=1 "$WEB_MP4"
