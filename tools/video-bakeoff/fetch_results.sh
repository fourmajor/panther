#!/usr/bin/env bash
# Copy finished clips and logs from a pod, then extract 4 sample frames per MP4.
# Usage: fetch_results.sh <local_out_dir> [remote_work_dir]

set -euo pipefail

if [ $# -lt 1 ]; then
  echo "Usage: $0 <local_out_dir> [remote_work_dir]" >&2
  exit 2
fi

LOCAL_DIR="$1"
REMOTE_WORK="${2:-/root/work}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

mkdir -p "$LOCAL_DIR" "$LOCAL_DIR/podlogs"

"$SCRIPT_DIR/sshpod.sh" "cd '$REMOTE_WORK/out' && tar -cf - ." | tar -xf - -C "$LOCAL_DIR"
"$SCRIPT_DIR/sshpod.sh" "cd '$REMOTE_WORK' && tar -cf - logs orch.log 2>/dev/null || true" \
  | tar -xf - -C "$LOCAL_DIR/podlogs" || true

shopt -s nullglob globstar
for f in "$LOCAL_DIR"/**/*.mp4 "$LOCAL_DIR"/*.mp4; do
  [ -f "$f" ] || continue
  frame_dir="${f%.mp4}-frames"
  [ -d "$frame_dir" ] && continue
  mkdir -p "$frame_dir"

  dur="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$f")"
  if [ -z "$dur" ]; then
    continue
  fi

  idx=1
  for pct in 0.08 0.35 0.65 0.95; do
    ts="$(python3 -c 'import sys; print(round(float(sys.argv[1]) * float(sys.argv[2]), 2))' "$dur" "$pct")"
    ffmpeg -v error -y -ss "$ts" -i "$f" -frames:v 1 -q:v 3 "$frame_dir/f${idx}-${ts}s.jpg"
    idx=$((idx + 1))
  done

  vinfo="$(ffprobe -v error -select_streams v:0 -show_entries stream=width,height,nb_frames,r_frame_rate -of csv=p=0 "$f")"
  ainfo="$(ffprobe -v error -select_streams a -show_entries stream=codec_name -of csv=p=0 "$f" || true)"
  echo "$f $vinfo dur=$dur audio=${ainfo:-none}"
done
