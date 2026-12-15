#!/usr/bin/env bash
# Balance guard: sweep all RunPod resources if clientBalance <= BALANCE_FLOOR.
# Required env:
#   RUNPOD_API_KEY   RunPod API key
#   BALANCE_FLOOR    USD balance floor (required; no default)
# Optional env:
#   BAKEOFF_SPEND_LOG    Log file path (default: ./spend.log)
#   WATCHDOG_STOP_FILE   Touch this file to stop the loop (default: ./watchdog.stop)
#   WATCHDOG_INTERVAL    Poll interval in seconds (default: 60)

set -euo pipefail

if [ -z "${BALANCE_FLOOR:-}" ]; then
  echo "BALANCE_FLOOR environment variable is required (e.g. BALANCE_FLOOR=5.00)." >&2
  exit 2
fi

if [ -z "${RUNPOD_API_KEY:-}" ]; then
  echo "RUNPOD_API_KEY environment variable is required." >&2
  exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SPEND_LOG="${BAKEOFF_SPEND_LOG:-./spend.log}"
STOP_FILE="${WATCHDOG_STOP_FILE:-./watchdog.stop}"
INTERVAL="${WATCHDOG_INTERVAL:-60}"

i=0
while [ ! -f "$STOP_FILE" ]; do
  bal="$(
    python3 -c '
import sys
sys.path.insert(0, sys.argv[1])
from runpod_api import gql
res = gql("query { myself { clientBalance } }")
val = (res.get("data") or {}).get("myself", {}).get("clientBalance")
if val is not None:
    print(val)
' "$SCRIPT_DIR" 2>/dev/null || true
  )"

  if [ -n "$bal" ]; then
    if python3 -c 'import sys; sys.exit(0 if float(sys.argv[1]) <= float(sys.argv[2]) else 1)' "$bal" "$BALANCE_FLOOR"; then
      echo "$(date -u '+%Y-%m-%d %H:%M:%S UTC') WATCHDOG balance $bal <= $BALANCE_FLOOR -> SWEEP" >> "$SPEND_LOG"
      python3 "$SCRIPT_DIR/podctl.py" sweep
      touch "$STOP_FILE"
      break
    fi
    if [ $((i % 5)) -eq 0 ]; then
      echo "$(date -u '+%Y-%m-%d %H:%M:%S UTC') WATCHDOG balance $bal (floor=$BALANCE_FLOOR)" >> "$SPEND_LOG"
    fi
  fi

  i=$((i + 1))
  sleep "$INTERVAL"
done
