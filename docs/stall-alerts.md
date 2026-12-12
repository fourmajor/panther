# Workflow stall and failure alerts

The `PantherStallAlerts` stack runs one small Lambda (`stall_alert.py`) that alerts when a Panther
Step Functions workflow fails or stalls. It is plain code in AWS: no Grok Bot, no laptop, no
CloudWatch alarms or metrics.

- **Failures:** an EventBridge rule on Step Functions Execution Status Change (FAILED, TIMED_OUT,
  ABORTED) for the Editorial, Model and Playback workflows. Each execution alerts once.

  For editorial failures, the Lambda reads the job's `RUNS` and `TASKS` records to name the game,
  session (or creation title), failed stage, failure reason and the `panther editorial recover`
  command (plus a link to the session page when `PUBLIC_SITE_URL` is configured). Every terminal
  failure—including deterministic preflight failures, which fail the workflow immediately without
  retries—alerts once; if the lookup fails, the alert falls back to the plain workflow summary.
- **Failed job records:** every 5 minutes the Lambda sweeps editorial `RUNS`, model `JOBS`, and
  playback `SETS` for records in a terminal failure status (`FAILED`, `ABORTED`, `CANCELLED`,
  `CANCELED`) whose completion/update timestamp falls within the lookback window
  (`FAILED_LOOKBACK_SECONDS`, default 1 h / 3600 s, deployed with 15 min / 900 s = three sweeps; capped at 10 per sweep). This catches failures
  whose Step Functions execution still ended `SUCCEEDED` (such as an editorial run with a failed
  stage like `video-preflight` or `novel-continuity`) or whose execution event was missed. Editorial
  alerts reuse the same stage, reason, recover command and session link enrichment; stopped records
  (`ABORTED`/`CANCELLED`/`CANCELED`) are labelled as stopped. Each record alerts once per 7 days
  (`recfail#<kind>#<jobId>#<status>`) and is skipped if `fail#<executionArn>` already alerted for
  the same execution.
- **Stalled runs:** every 5 minutes the Lambda lists RUNNING executions. It flags a run with no new
  history event for longer than its **step** limit, or running longer than its **total** limit.
  Defaults are 3 h / 8 h, and 1 h / 2 h for Playback, set above the longest normal values seen
  (editorial step 1.7 h, run 3.4 h; playback 31 min). Override with the `LIMITS` environment
  variable.
- **Silent worker:** workers heartbeat into the workflow index table (`SYSTEM / worker#<name>`). The
  Lambda alerts when a worker has had no heartbeat for 30 minutes while a queued task of a running
  execution is due, or a running task's lease has expired.
- **Orphaned records:** job records (editorial `RUNS`, model `JOBS`, playback `SETS`) that are
  queued or running although the execution of the same name is not RUNNING (aborted, failed,
  finished or gone). One message per workflow kind, repeated at most weekly.
- **Dedupe:** a tiny on-demand DynamoDB table with a TTL. A stalled run or silent worker re-alerts
  at most every 12 h (`REALERT_SECONDS`); execution and job-record failures dedupe for 7 days
  (`fail#<executionArn>` and `recfail#<kind>#<jobId>#<status>`).
- **Destinations:** the Discord webhook URL in SSM SecureString `/panther/alerts/discord-webhook-url`
  (create it by hand; it is not in this repo), and the org ops topic `aws-org-ops-alerts`, which
  relays to the ops webhook. The topic policy must allow the `PantherStallAlertRole` role (org
  infrastructure owns that). Either destination missing does not block the other.
- **Test:** `aws lambda invoke --function-name <StallAlert function> --cli-binary-format raw-in-base64-out --payload '{"test": true}' out.json`
  sends a message labelled TEST ONLY to both destinations and prints the result per channel.
- The stack reads the job tables of `PantherMediaExplorer` through CloudFormation exports, so
  replacing one of those tables means removing this stack's reference first.
