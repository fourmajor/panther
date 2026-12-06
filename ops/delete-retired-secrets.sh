#!/usr/bin/env bash
# Schedule deletion of the two retired Secrets Manager secrets, with the default 7-day recovery
# window (never a force delete). The names and region are fixed on purpose: this script takes
# no arguments. Idempotent: a secret that is gone or already scheduled for deletion is skipped.
set -euo pipefail
region=us-west-2
secrets=(panther/viewer-credentials panther/grafana-cloudwatch-readonly)

for name in "${secrets[@]}"; do
  if ! deleted="$(aws secretsmanager describe-secret --region "$region" --secret-id "$name" \
      --query DeletedDate --output text 2>&1)"; then
    if [[ "$deleted" == *ResourceNotFoundException* ]]; then
      echo "skip: ${name} does not exist"
      continue
    fi
    echo "error: could not describe ${name}: ${deleted}" >&2
    exit 1
  fi
  if [[ "$deleted" != None ]]; then
    echo "skip: ${name} is already scheduled for deletion (${deleted})"
    continue
  fi
  aws secretsmanager delete-secret --region "$region" --secret-id "$name" --recovery-window-in-days 7 \
    --query '{Name:Name,DeletionDate:DeletionDate}' --output text
  echo "scheduled: ${name} (7-day recovery window)"
done
