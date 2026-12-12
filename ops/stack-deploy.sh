#!/usr/bin/env bash
# Exclusive deploy of one Panther stack, used by the stack-deploy workflow.
# Allowed stacks are hard-coded so a dispatch input cannot target anything else.
set -euo pipefail
cd "$(dirname "$0")/.."

allowed=(PantherGitHubDeploy PantherMediaExplorer PantherWatchdog PantherDomain PantherCostAnomalies PantherStallAlerts)
stack="${1:-}"
if [[ -z "$stack" ]]; then
  echo "Usage: ops/stack-deploy.sh STACK" >&2
  exit 2
fi
ok=0
for name in "${allowed[@]}"; do
  if [[ "$stack" == "$name" ]]; then ok=1; break; fi
done
if [[ "$ok" != 1 ]]; then
  echo "Refusing to deploy '$stack'. Allowed: ${allowed[*]}" >&2
  exit 2
fi
if [[ -z "${PANTHER_IDENTITIES_FILE:-}" ]]; then
  echo "Set PANTHER_IDENTITIES_FILE to the private identities file outside the repo." >&2
  exit 1
fi
account="${PANTHER_AWS_ACCOUNT_ID:-223663280572}"
cd infra
npm run build
echo "panther stack-deploy: $stack (exclusive)"
npx cdk diff "$stack" --exclusively --method=template --context "account=${account}"
npx cdk deploy "$stack" --exclusively --require-approval never --context "account=${account}"
