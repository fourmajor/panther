"""Alert when a Panther workflow fails or stalls.

Two triggers, one function, no CloudWatch alarms:
  * EventBridge "Step Functions Execution Status Change" with FAILED, TIMED_OUT or ABORTED.
  * A 5-minute schedule that checks, reading the same tables and executions the Panther API reads:
      - running executions with no new history event, or a total run time, past a per-workflow limit;
      - a worker with no heartbeat for 30 minutes while work waits for it;
      - job records that show queued or running although their execution is no longer RUNNING;
      - job records in a terminal failure status (FAILED, ABORTED, CANCELLED, CANCELED) within the
        lookback window, catching runs whose execution ended SUCCEEDED or missed the event.
Alerts go to a Discord webhook (SSM SecureString) and to the org ops topic, which relays to the
ops webhook. Invoke with {"test": true} for a clearly labelled TEST alert on both.
"""

import hashlib
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timezone

import boto3
from boto3.dynamodb.conditions import Key

# Seconds. "step" is the longest quiet gap in one run (no new history event); "total" is the whole
# run. Longest normal values seen: editorial step 6158 / run 12195, playback step 1870 / run 1870.
DEFAULT_LIMITS = {
    "default": {"step": 10800, "total": 28800},
    "PlaybackProcessingWorkflow": {"step": 3600, "total": 7200},
}
FAILURE_STATUSES = {"FAILED", "TIMED_OUT", "ABORTED"}
STOPPED_STATUSES = {"ABORTED", "CANCELLED", "CANCELED"}
RECORD_FAILURE_STATUSES = {"FAILED", *STOPPED_STATUSES}
FAILED_LOOKBACK_DEFAULT = 3600  # seconds to look back for failed job records
FAILED_SWEEP_CAP = 10  # max failed-record alerts per scheduled sweep
# Record statuses the Panther UI shows as queued or running.
ACTIVE = {"SUBMITTED", "QUEUED", "RUNNING", "PROCESSING", "IN_QUEUE", "IN_PROGRESS", "GENERATING",
          "COMPOSING"}
# kind -> (state machine name prefix, table environment variable, partition of its job records).
# Executions are named after the job id, and each kind has a worker of the same name.
KINDS = {
    "editorial": ("EditorialProcessingWorkflow", "EDITORIAL_TABLE", "RUNS"),
    "model": ("ModelProcessingWorkflow", "MODEL_TABLE", "JOBS"),
    "playback": ("PlaybackProcessingWorkflow", "PLAYBACK_TABLE", "SETS"),
}
HEARTBEAT_STALE = 1800  # seconds without a worker heartbeat while work waits
NEW_RECORD_GRACE = 900  # seconds for a new record's execution to start
USER_AGENT = "PantherStallAlert/1.0"  # Discord rejects the default urllib agent.


def limits_for(name, limits):
    """Limits for the longest configured name prefix that matches, else the default."""
    best = max((p for p in limits if p != "default" and name.startswith(p)), key=len, default=None)
    return {**limits["default"], **limits.get(best, {})}


def workflow_label(name):
    """Drop the generated suffix from a CDK state machine name."""
    return re.sub(r"(Workflow)[0-9A-F]{8}-.*$", r"\1", name)


def find_stuck(running, now, limits):
    """running: dicts with arn, name, start, last_event (epoch seconds) and state."""
    found = []
    for run in running:
        limit = limits_for(run["name"], limits)
        quiet = now - run["last_event"]
        age = now - run["start"]
        if quiet > limit["step"]:
            found.append({**run, "kind": "no-progress", "seconds": quiet, "limit": limit["step"]})
        if age > limit["total"]:
            found.append({**run, "kind": "too-long", "seconds": age, "limit": limit["total"]})
    return found


def orphaned(records, exec_status, now, grace=NEW_RECORD_GRACE):
    """Active records whose execution is not RUNNING. exec_status maps (kind, jobId) to a status."""
    return [r for r in records
            if exec_status.get((r["kind"], r["jobId"])) != "RUNNING" and now - r["since"] > grace]


def waiting_work(records, exec_status, now):
    """Records a worker should pick up now: queued and due, or running with an expired lease."""
    return [r for r in records
            if exec_status.get((r["kind"], r["jobId"])) == "RUNNING" and (
                (r["status"] == "QUEUED" and r["notBefore"] <= now)
                or (r["status"] == "RUNNING" and r["leaseUntil"] <= now))]


def silent_workers(waiting, seen_at, now, stale=HEARTBEAT_STALE):
    """Workers with waiting work and no heartbeat for longer than stale seconds."""
    out = []
    for kind in sorted({r["kind"] for r in waiting}):
        seen = seen_at.get(kind, 0)
        if not seen or now - seen > stale:
            out.append({"kind": kind, "seen": seen, "waiting": sum(r["kind"] == kind for r in waiting)})
    return out


def hours(seconds):
    return f"{seconds / 3600:.1f}h"


def console_link(arn, region):
    return (f"https://{region}.console.aws.amazon.com/states/home?region={region}"
            f"#/v2/executions/details/{arn}")


def stuck_text(f, region):
    what = "no new step activity for " if f["kind"] == "no-progress" else "running for "
    return (f"Panther workflow stalled: {workflow_label(f['name'])} is {what}"
            f"{hours(f['seconds'])} (limit {hours(f['limit'])}). Last step: {f['state'] or 'unknown'}.\n"
            f"{console_link(f['arn'], region)}")


def failure_text(detail, region):
    name = workflow_label(str(detail.get("stateMachineArn", "")).rsplit(":", 1)[-1])
    text = f"Panther workflow {detail.get('status')}: {name}."
    error = str(detail.get("error") or "")[:100]
    cause = str(detail.get("cause") or "")[:300]
    if error or cause:
        text += f" {error} {cause}".rstrip()
    return text + "\n" + console_link(str(detail.get("executionArn", "")), region)


def status_label(status):
    return f"{status} (stopped on purpose?)" if status in STOPPED_STATUSES else status


def editorial_failure(detail, region, table):
    """Enrich an editorial workflow failure with game, session, stage, reason and recover command."""
    execution_arn = str(detail.get("executionArn", ""))
    job_id = str(detail.get("jobId") or execution_arn.rsplit(":", 1)[-1])
    if not job_id:
        return None
    run = table.get_item(Key={"pk": "RUNS", "sk": job_id}).get("Item")
    if not run:
        return None
    tasks = table.query(
        KeyConditionExpression=Key("pk").eq("TASKS") & Key("sk").begins_with(job_id + ":")
    ).get("Items", [])
    failed = sorted(
        (t for t in tasks if t.get("status") == "FAILED"),
        key=lambda t: (int(t.get("completedAt") or 0), str(t.get("sk") or "")),
    )
    primary = failed[0] if failed else None
    stage = (primary.get("stage") or str(primary.get("sk", "")).split(":", 1)[-1]) if primary else None
    failure = (primary.get("failure") if isinstance(primary.get("failure"), dict) else {}) if primary else {}
    if not failure and isinstance(run.get("failure"), dict):
        failure = run["failure"]
    code = str(failure.get("code") or "") or None
    message = str(failure.get("message") or "")[:400]

    game_id = str(run.get("gameId") or "")
    session_id = str(run.get("sessionId") or "")
    creation = run.get("creation") if isinstance(run.get("creation"), dict) else {}
    title = str(creation.get("title") or "").strip()
    if session_id:
        where = f"{game_id} session {session_id}".strip()
    elif title:
        where = f"{game_id} {title}".strip()
    else:
        where = game_id or "unknown game"

    short_job = job_id[:8]
    status = str(detail.get("status") or "FAILED")
    lines = [f"🚨 Panther editorial job {status_label(status)} — {where} (job {short_job})"]
    if stage:
        if code == "deterministic":
            stage_detail = "deterministic, not retried"
        elif code == "attempts-exhausted":
            attempts = int(primary.get("attempts") or 3)
            stage_detail = f"{code}, after {attempts} attempts"
        else:
            stage_detail = code
        lines.append(f"Stage: {stage} ({stage_detail})" if stage_detail else f"Stage: {stage}")
    if message:
        lines.append(f"Reason: {message}")
    if status not in STOPPED_STATUSES:
        target = str(run.get("target") or creation.get("target") or "both")
        lines.append(f"Recover: panther editorial recover --job-id {job_id} --target {target}")
    site_url = os.environ.get("PUBLIC_SITE_URL", "").rstrip("/")
    if site_url and game_id and session_id:
        lines.append(f"{site_url}/games/{game_id}/sessions/{session_id}")
    if execution_arn:
        lines.append(console_link(execution_arn, region))

    details = {
        "status": status,
        "executionArn": execution_arn,
        "jobId": short_job,
        "gameId": game_id or None,
        "sessionId": session_id or None,
        "stage": stage,
        "code": code,
    }
    return "\n".join(lines), details


def failure_alert(detail, region, editorial_table=None):
    """Build (text, details) for a workflow failure, enriching editorial runs when possible."""
    base_details = {"status": detail["status"], "executionArn": detail["executionArn"]}
    machine = str(detail.get("stateMachineArn", "")).rsplit(":", 1)[-1]
    if machine.startswith(KINDS["editorial"][0]):
        try:
            table = editorial_table
            if table is None:
                table_name = os.environ.get(KINDS["editorial"][1])
                if table_name:
                    table = boto3.resource("dynamodb").Table(table_name)
            if table is not None:
                enriched = editorial_failure(detail, region, table)
                if enriched is not None:
                    return enriched
        except Exception:  # noqa: BLE001 - enrichment must never block alert delivery
            pass
    return failure_text(detail, region), base_details


def ops_message(check, severity, summary, account, details, status="down"):
    """Pre-formatted JSON that the org ops relay passes straight through."""
    return json.dumps({
        "source": f"aws-{account}", "check": check, "status": status, "severity": severity,
        "summary": summary[:200], "timestamp": datetime.now(timezone.utc).isoformat(),
        "details": details,
    })


def post_discord(url, text):
    body = json.dumps({"content": text[:1900], "allowed_mentions": {"parse": []}}).encode()
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.status


def deliver(text, check, severity, details, context, status="down"):
    """Send to Discord and the ops topic. Returns a result per channel; never raises."""
    account = context.invoked_function_arn.split(":")[4]
    result = {}
    ssm = boto3.client("ssm")
    try:
        url = ssm.get_parameter(
            Name=os.environ["DISCORD_WEBHOOK_PARAMETER"], WithDecryption=True)["Parameter"]["Value"]
        result["discord"] = "sent" if post_discord(url, text) < 300 else "error"
    except ssm.exceptions.ParameterNotFound:
        result["discord"] = "skipped: webhook parameter not set"
    except Exception as error:  # noqa: BLE001 - one channel failing must not block the other
        result["discord"] = f"error: {type(error).__name__}"
    try:
        summary = text.split("\n")[0]
        boto3.client("sns").publish(
            TopicArn=os.environ["OPS_TOPIC_ARN"], Subject=summary[:100],
            Message=ops_message(check, severity, summary, account, details, status))
        result["ops"] = "sent"
    except Exception as error:  # noqa: BLE001
        result["ops"] = f"error: {type(error).__name__}"
    return result


def delivered(result):
    return any(v == "sent" for v in result.values())


def running_executions(sfn):
    prefixes = json.loads(os.environ["MACHINE_PREFIXES"])
    machines = []
    for page in sfn.get_paginator("list_state_machines").paginate():
        machines += [m for m in page["stateMachines"] if m["name"].startswith(tuple(prefixes))]
    runs = []
    for machine in machines:
        listing = sfn.list_executions(
            stateMachineArn=machine["stateMachineArn"], statusFilter="RUNNING", maxResults=100)
        for ex in listing["executions"]:
            events = sfn.get_execution_history(
                executionArn=ex["executionArn"], reverseOrder=True, maxResults=25,
                includeExecutionData=False)["events"]
            entered = next((e["stateEnteredEventDetails"]["name"] for e in events
                            if "stateEnteredEventDetails" in e), None)
            runs.append({
                "arn": ex["executionArn"], "name": machine["name"], "state": entered,
                "start": ex["startDate"].timestamp(),
                "last_event": events[0]["timestamp"].timestamp() if events else ex["startDate"].timestamp(),
            })
    return runs


def record(kind, item):
    return {"kind": kind, "jobId": str(item.get("jobId") or item["sk"]), "status": item["status"],
            "since": int(item.get("queuedAt") or item.get("createdAt") or 0),
            "leaseUntil": int(item.get("leaseUntil") or 0), "notBefore": int(item.get("notBefore") or 0)}


def active_records(kind, table):
    """Active job records of a kind, read from its table as the Panther API reads them."""
    out = []
    args = {"KeyConditionExpression": Key("pk").eq(KINDS[kind][2]),
            "ProjectionExpression": "sk, jobId, #s, queuedAt, createdAt, leaseUntil, notBefore",
            "ExpressionAttributeNames": {"#s": "status"}}
    while len(out) < 2000:
        page = table.query(**args)
        out += [record(kind, i) for i in page.get("Items", []) if i.get("status") in ACTIVE]
        if not page.get("LastEvaluatedKey"):
            break
        args["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return out


def editorial_tasks(table, job_id):
    """Task records of one live editorial run; the run record alone does not say what waits."""
    page = table.query(
        KeyConditionExpression=Key("pk").eq("TASKS") & Key("sk").begins_with(job_id + ":"),
        ProjectionExpression="sk, jobId, #s, queuedAt, leaseUntil, notBefore",
        ExpressionAttributeNames={"#s": "status"})
    return [record("editorial", i) for i in page.get("Items", []) if i.get("status") in ACTIVE]


def execution_status(sfn, machines, kind, job_id):
    if kind not in machines:
        return "MISSING"
    arn = machines[kind].replace(":stateMachine:", ":execution:") + ":" + job_id
    try:
        return sfn.describe_execution(executionArn=arn)["status"]
    except sfn.exceptions.ExecutionDoesNotExist:
        return "MISSING"


def failed_records(kind, table, now, lookback):
    """Terminal failed/stopped job records of a kind within the lookback window."""
    out = []
    scanned = 0
    args = {
        "KeyConditionExpression": Key("pk").eq(KINDS[kind][2]),
        "ProjectionExpression": "sk, jobId, #s, completedAt, updatedAt, createdAt, failure",
        "ExpressionAttributeNames": {"#s": "status"},
    }
    while scanned < 2000:
        page = table.query(**args)
        items = page.get("Items", [])
        scanned += len(items)
        for item in items:
            status = item.get("status")
            if status not in RECORD_FAILURE_STATUSES:
                continue
            ts = int(item.get("completedAt") or item.get("updatedAt") or item.get("createdAt") or 0)
            if ts <= 0 or now - ts > lookback:
                continue
            out.append({
                "kind": kind,
                "jobId": str(item.get("jobId") or item["sk"]),
                "status": status,
                "failedAt": ts,
                "failure": item.get("failure"),
            })
        if not page.get("LastEvaluatedKey"):
            break
        args["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return out


def record_failure_alert(rec, state_machine_arn, execution_arn, region, table=None):
    """Build (text, details) for a failed job record."""
    kind, job_id, status = rec["kind"], rec["jobId"], rec["status"]
    if kind == "editorial" and table is not None:
        detail = {
            "status": status,
            "executionArn": execution_arn,
            "stateMachineArn": state_machine_arn,
            "jobId": job_id,
        }
        try:
            enriched = editorial_failure(detail, region, table)
            if enriched is not None:
                return enriched
        except Exception:  # noqa: BLE001 - enrichment must never block alert delivery
            pass
    short_job = job_id[:8]
    lines = [f"🚨 Panther {kind} job {status_label(status)} (job {short_job})"]
    failure = rec.get("failure") if isinstance(rec.get("failure"), dict) else {}
    message = str(failure.get("message") or "")[:400]
    if message:
        lines.append(f"Reason: {message}")
    if execution_arn:
        lines.append(console_link(execution_arn, region))
    details = {
        "kind": kind,
        "status": status,
        "jobId": short_job,
        "executionArn": execution_arn or None,
        "code": str(failure.get("code") or "") or None,
    }
    return "\n".join(lines), details


def failed_record_alerts(tables, machines, state_table, now, region, lookback=None, limit=FAILED_SWEEP_CAP):
    """Alert dicts for recent terminal failed/stopped job records not already alerted by execution."""
    if lookback is None:
        lookback = int(os.environ.get("FAILED_LOOKBACK_SECONDS", str(FAILED_LOOKBACK_DEFAULT)))
    candidates = []
    for kind in KINDS:
        table = tables.get(kind)
        if table is not None:
            candidates += failed_records(kind, table, now, lookback)
    candidates.sort(key=lambda r: r["failedAt"], reverse=True)
    alerts = []
    for rec in candidates:
        if len(alerts) >= limit:
            break
        state_machine_arn = machines.get(rec["kind"], "")
        execution_arn = (
            state_machine_arn.replace(":stateMachine:", ":execution:") + ":" + rec["jobId"]
            if state_machine_arn else ""
        )
        if execution_arn and state_table is not None:
            if state_table.get_item(Key={"pk": "fail#" + execution_arn}, ConsistentRead=True).get("Item"):
                continue
        text, details = record_failure_alert(rec, state_machine_arn, execution_arn, region, tables.get(rec["kind"]))
        alerts.append({
            "key": f"recfail#{rec['kind']}#{rec['jobId']}#{rec['status']}",
            "realert": 7 * 86400,
            "check": "panther-job-failed",
            "text": text,
            "details": details,
        })
    return alerts


def pipeline_alerts(now, region=None, state_table=None):
    """Silent workers, orphaned records and recent failed job records, as alert dicts."""
    sfn = boto3.client("stepfunctions")
    db = boto3.resource("dynamodb")
    machines = {}
    for page in sfn.get_paginator("list_state_machines").paginate():
        for m in page["stateMachines"]:
            for kind, (prefix, _, _) in KINDS.items():
                if m["name"].startswith(prefix):
                    machines[kind] = m["stateMachineArn"]
    tables, records, exec_status, waiting = {}, [], {}, []
    for kind, (_, env, _) in KINDS.items():
        table = db.Table(os.environ[env])
        tables[kind] = table
        found = active_records(kind, table)
        records += found
        for r in found:
            exec_status[(kind, r["jobId"])] = execution_status(sfn, machines, kind, r["jobId"])
        live = [r for r in found if exec_status[(kind, r["jobId"])] == "RUNNING"]
        if kind == "editorial":
            waiting += waiting_work(
                [t for r in live for t in editorial_tasks(table, r["jobId"])], exec_status, now)
        else:
            waiting += waiting_work(live, exec_status, now)
    index = db.Table(os.environ["WORKSHOP_TABLE"])
    seen_at = {k: int((index.get_item(Key={"pk": "SYSTEM", "sk": "worker#" + k}).get("Item") or {})
                      .get("seenAt") or 0) for k in KINDS}
    alerts = []
    for w in silent_workers(waiting, seen_at, now):
        quiet = "never seen" if not w["seen"] else f"last heartbeat {hours(now - w['seen'])} ago"
        alerts.append({
            "key": "worker#" + w["kind"], "realert": int(os.environ.get("REALERT_SECONDS", "43200")),
            "check": "panther-worker-offline",
            "text": (f"Panther {w['kind']} worker is offline: {quiet}, with {w['waiting']} task(s) "
                     f"waiting for it. Check the worker and its Panther sign-in."),
            "details": {"worker": w["kind"], "waiting": w["waiting"], "lastHeartbeat": w["seen"]}})
    lost = orphaned(records, exec_status, now)
    # One message per kind, so a first run over old leftovers does not flood the channel.
    for kind in KINDS:
        jobs = sorted({r["jobId"] for r in lost if r["kind"] == kind})
        if not jobs:
            continue
        shown = ", ".join(j[:8] for j in jobs[:8]) + (f" and {len(jobs) - 8} more" if len(jobs) > 8 else "")
        alerts.append({
            "key": "orphan#" + kind + "#" + hashlib.sha256("|".join(jobs).encode()).hexdigest()[:16],
            "realert": 7 * 86400, "check": "panther-orphaned-records",
            "text": (f"Panther {kind} records look stuck: {len(jobs)} show queued or running but their "
                     f"workflow run is no longer running ({shown})."),
            "details": {"kind": kind, "count": len(jobs), "jobIds": [j[:8] for j in jobs[:20]]}})
    alerts += failed_record_alerts(tables, machines, state_table, now, region or os.environ["AWS_REGION"])
    return alerts


def claim(table, key, now, realert):
    """True when this key has not alerted within realert seconds; records the alert."""
    item = table.get_item(Key={"pk": key}, ConsistentRead=True).get("Item")
    if item and now - int(item["alertedAt"]) < realert:
        return False
    table.put_item(Item={"pk": key, "alertedAt": now, "ttl": now + realert + 86400})
    return True


def send_once(table, alert, now, context):
    """Deliver an alert unless its key alerted recently. A delivery that reaches no channel is retried."""
    if not claim(table, alert["key"], now, alert["realert"]):
        return "duplicate"
    result = deliver(alert["text"], alert["check"], "warning", alert["details"], context)
    print(json.dumps({"alert": alert["check"], "delivery": result}))
    if not delivered(result):
        table.delete_item(Key={"pk": alert["key"]})
    return "sent" if delivered(result) else "failed"


def handler(event, context):
    now = int(time.time())
    region = os.environ["AWS_REGION"]
    realert = int(os.environ.get("REALERT_SECONDS", "43200"))
    if event.get("test"):
        text = ("TEST ONLY: Panther stall alert check. Nothing is wrong; this confirms Discord and "
                "ops delivery.")
        result = deliver(text, "panther-stall-test", "info", {"test": True}, context, status="ok")
        print(json.dumps({"test": result}))
        return result
    table = boto3.resource("dynamodb").Table(os.environ["STATE_TABLE"])
    if event.get("source") == "aws.states":
        detail = event["detail"]
        if detail.get("status") not in FAILURE_STATUSES:
            return {"ignored": detail.get("status")}
        text, details = failure_alert(detail, region)
        # EventBridge can deliver twice; the execution ARN makes the alert once-only.
        alert = {"key": "fail#" + detail["executionArn"], "realert": 7 * 86400,
                 "check": "panther-workflow-failed", "text": text, "details": details}
        outcome = send_once(table, alert, now, context)
        if outcome == "failed":
            raise RuntimeError("failure alert reached no channel")
        return {"outcome": outcome}
    limits = {**DEFAULT_LIMITS, **json.loads(os.environ.get("LIMITS", "{}"))}
    alerts = []
    for f in find_stuck(running_executions(boto3.client("stepfunctions")), now, limits):
        alerts.append({
            "key": "stuck#" + f["arn"] + "#" + f["kind"], "realert": realert,
            "check": "panther-workflow-stalled", "text": stuck_text(f, region),
            "details": {"kind": f["kind"], "executionArn": f["arn"], "state": f["state"],
                        "seconds": int(f["seconds"])}})
    alerts += pipeline_alerts(now, region=region, state_table=table)
    sent = sum(send_once(table, a, now, context) == "sent" for a in alerts)
    print(json.dumps({"flagged": len(alerts), "alerts_sent": sent}))
    return {"flagged": len(alerts), "sent": sent}
