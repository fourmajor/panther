#!/usr/bin/env bash
# SSH helper for a RunPod pod.
# Usage: sshpod.sh <cmd...>
#
# Connection details are read from env vars (POD_IP, POD_PORT, SSH_KEY) or
# sourced from the file named in POD_ENV (e.g. POD_ENV=./pod.env).
# Explicit environment variables take precedence over POD_ENV.

set -euo pipefail

env_ip="${POD_IP:-}"
env_port="${POD_PORT:-}"
env_key="${SSH_KEY:-}"

if [ -n "${POD_ENV:-}" ]; then
  if [ ! -f "$POD_ENV" ]; then
    echo "POD_ENV file not found: $POD_ENV" >&2
    exit 2
  fi
  # shellcheck disable=SC1090
  . "$POD_ENV"
fi

POD_IP="${env_ip:-${POD_IP:-}}"
POD_PORT="${env_port:-${POD_PORT:-}}"
SSH_KEY="${env_key:-${SSH_KEY:-}}"

if [ -z "$POD_IP" ] || [ -z "$POD_PORT" ] || [ -z "$SSH_KEY" ]; then
  echo "POD_IP, POD_PORT, and SSH_KEY must be set via env or POD_ENV." >&2
  exit 2
fi

exec ssh \
  -i "$SSH_KEY" \
  -o StrictHostKeyChecking=no \
  -o UserKnownHostsFile=/dev/null \
  -o LogLevel=ERROR \
  -o ConnectTimeout=15 \
  -o ServerAliveInterval=30 \
  -p "$POD_PORT" \
  "root@${POD_IP}" \
  "$@"
