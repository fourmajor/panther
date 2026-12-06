#!/usr/bin/env bash
# Give Panther Lambda log groups that never expire a 7-day retention.
# CDK's shared custom-resource Lambdas (bucket deployment, auto-delete, cross-region
# references, OIDC provider) and Lambdas that predate an explicit log group write to
# auto-created groups that CloudFormation does not manage. Retention is free; storing
# logs forever is not. Groups that already have a retention are left alone.
set -euo pipefail
days="${PANTHER_LOG_RETENTION_DAYS:-7}"
for region in us-west-2 us-east-1; do
  names="$(aws logs describe-log-groups --region "$region" \
    --log-group-name-prefix /aws/lambda/Panther \
    --query 'logGroups[?retentionInDays==`null`].logGroupName' --output text)"
  for name in $names; do
    [[ "$name" == None ]] && continue
    aws logs put-retention-policy --region "$region" --log-group-name "$name" --retention-in-days "$days"
    echo "retention ${days}d: ${region} ${name}"
  done
done
