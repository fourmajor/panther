# Grafana read-only CloudWatch access

Panther no longer publishes custom CloudWatch metrics or keeps a CloudWatch dashboard.
The `Panther/Pipelines` run counters, the `PantherPipelineRuns` dashboard and the importable
Grafana dashboard were removed to stay inside CloudWatch's free tier (custom metrics bill per
metric, dashboards bill beyond the free allowance). Pipeline status comes from the workshop
pages and the pipeline watcher's alerts instead.

## Read-only data source

CDK creates IAM user `panther-grafana-readonly`. Its one access key is kept only in the
SecureString parameter `/panther/grafana-cloudwatch-readonly` (Parameter Store standard tier,
encrypted with the AWS-managed `aws/ssm` key, so there is no Secrets Manager or KMS key charge).
`PantherWatchdogReadOnly` can call `ssm:GetParameter` on that parameter and on
`/panther/viewer-credentials`. Do not create another user or key, and do not print the value.
Do not rotate the key for a policy change. Read it with:

```sh
aws ssm get-parameter --name /panther/grafana-cloudwatch-readonly --with-decryption \
  --query Parameter.Value --output text
```

The user's policy is:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "CloudWatchMetricsRead",
      "Effect": "Allow",
      "Action": [
        "cloudwatch:DescribeAlarms",
        "cloudwatch:DescribeAlarmsForMetric",
        "cloudwatch:GetMetricData",
        "cloudwatch:GetMetricStatistics",
        "cloudwatch:ListMetrics"
      ],
      "Resource": "*"
    },
    {
      "Sid": "RegionsAndResourceTags",
      "Effect": "Allow",
      "Action": [
        "ec2:DescribeRegions",
        "ec2:DescribeTags",
        "tag:GetResources"
      ],
      "Resource": "*"
    },
    {
      "Sid": "LogGroupList",
      "Effect": "Allow",
      "Action": ["logs:DescribeLogGroups"],
      "Resource": "*"
    }
  ]
}
```

`logs:DescribeLogGroups` is only the list Grafana's data-source health check calls.
It is not permission to read log events, and the data source does not need
`states:StartExecution` or any write. Built-in AWS namespaces (Lambda, Step Functions,
DynamoDB) can still be charted; note that `GetMetricData` is billed per metric requested
beyond the free API allowance, so keep refresh intervals long.
