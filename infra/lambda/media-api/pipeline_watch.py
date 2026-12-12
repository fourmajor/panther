"""Scheduled notice when a worker stops checking in or a callback sits unclaimed.

Also reconciles runs whose Step Functions execution ended (aborted, failed, timed out) or vanished
without the run recording it: the run and its open stages are marked FAILED so the pipeline view
stops showing them as running or queued. Never starts, retries or pays for anything.
"""

import json
import os
import time

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

INDEX = boto3.resource("dynamodb").Table(os.environ["WORKSHOP_TABLE"])
SNS = boto3.client("sns")
STATES = boto3.client("stepfunctions")
TABLES = json.loads(os.environ["JOB_TABLES"])
STALE = int(os.environ.get("STALE_SECONDS", "1200"))
WORKERS = ("editorial", "playback", "model")
PARTITIONS = {"editorial": "TASKS", "model": "JOBS", "playback": "SETS"}
RUN_PARTITIONS = {"editorial": "RUNS", "model": "JOBS", "playback": "SETS"}
MACHINE_PREFIXES = {"editorial": "EditorialProcessingWorkflow", "model": "ModelProcessingWorkflow",
                    "playback": "PlaybackProcessingWorkflow"}
OPEN = ["SUBMITTED", "QUEUED", "RUNNING"]
ENDED = {"FAILED", "TIMED_OUT", "ABORTED"}
MISSING_GRACE = 3600  # an open run with no execution this old lost its execution


def publish(message):
    SNS.publish(
        TopicArn=os.environ["TOPIC_ARN"],
        Subject="Panther pipeline needs a worker",
        Message=message[:2000],
    )


def worker_alerts(now):
    alerts = []
    for name in WORKERS:
        item = INDEX.get_item(Key={"pk": "SYSTEM", "sk": "worker#" + name}, ConsistentRead=True).get("Item") or {}
        seen = int(item.get("seenAt") or 0)
        fresh = bool(seen) and now - seen < STALE
        if fresh or item.get("status") == "offline":
            continue
        INDEX.put_item(Item={
            "pk": "SYSTEM", "sk": "worker#" + name, "worker": name, "seenAt": seen, "status": "offline",
        })
        when = "never" if not seen else str(seen)
        alerts.append(f"{name} worker offline or its Panther sign-in expired. Last heartbeat: {when}.")
    return alerts


def stalled_alerts(now):
    alerts = []
    resource = boto3.resource("dynamodb")
    for kind, name in TABLES.items():
        partition = PARTITIONS.get(kind)
        if not partition:
            continue
        page = resource.Table(name).query(
            KeyConditionExpression=Key("pk").eq(partition), Limit=100, ConsistentRead=True,
        )
        for item in page.get("Items", []):
            state = item.get("status")
            if state not in {"QUEUED", "RUNNING"} or int(item.get("notBefore") or 0) > now:
                continue
            if state == "RUNNING" and int(item.get("leaseUntil") or 0) > now:
                continue
            queued = int(item.get("queuedAt") or item.get("createdAt") or 0)
            if not queued or now - queued < STALE:
                continue
            identity = str(item.get("jobId") or item.get("sk") or "")[:16]
            alerts.append(
                f"{kind} {identity} has been {state} without an active worker for more than "
                f"{STALE // 60} minutes."
            )
            if len(alerts) >= 20:
                return alerts
    return alerts


def _open_update(table, key, reason, now, names=None, code="execution-ended"):
    """Mark one open item FAILED. False when it is missing or already settled."""
    try:
        table.update_item(
            Key=key,
            UpdateExpression="SET #s = :failed, completedAt = :now, failure = :failure, leaseUntil = :zero",
            ConditionExpression="#s IN (:a, :b, :c)",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":failed": "FAILED", ":now": now, ":zero": 0, ":a": OPEN[0], ":b": OPEN[1], ":c": OPEN[2],
                ":failure": {"code": code, "message": reason[:500]},
            },
        )
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def fail_run(kind, job_id, reason, now, code="execution-ended"):
    """Fail a run and its open stages once its execution is gone. Returns the number of items changed."""
    table = boto3.resource("dynamodb").Table(TABLES[kind])
    changed = 0
    if kind == "editorial":
        page = table.query(
            KeyConditionExpression=Key("pk").eq("TASKS") & Key("sk").begins_with(job_id + ":"),
            Limit=100, ConsistentRead=True,
        )
        for task in page.get("Items", []):
            changed += _open_update(table, {"pk": "TASKS", "sk": task["sk"]}, reason, now, code=code)
    changed += _open_update(table, {"pk": RUN_PARTITIONS[kind], "sk": job_id}, reason, now, code=code)
    return changed


def machines():
    found = {}
    token = None
    while True:
        page = STATES.list_state_machines(**({"nextToken": token} if token else {}))
        for machine in page.get("stateMachines", []):
            for kind, prefix in MACHINE_PREFIXES.items():
                if machine["name"].startswith(prefix):
                    found[kind] = machine["stateMachineArn"]
        token = page.get("nextToken")
        if not token:
            return found


def _end_code(status):
    """A person stopping an execution is recorded apart from a crash, so recovery can refuse it."""
    return "aborted" if status == "ABORTED" else "execution-ended"


def reconcile_event(event, now):
    """An execution ended: fail its run immediately (the event name is the run's job id)."""
    detail = event.get("detail") or {}
    if detail.get("status") not in ENDED or not detail.get("name"):
        return 0
    arn = detail.get("stateMachineArn", "")
    kind = next((k for k, prefix in MACHINE_PREFIXES.items() if ":stateMachine:" + prefix in arn), None)
    if not kind or kind not in TABLES:
        return 0
    return fail_run(kind, detail["name"], f"Step Functions execution {detail['status']}; the run did not finish.", now, code=_end_code(detail["status"]))


def reconcile_sweep(now):
    """Catch runs whose execution ended before this existed, or whose event was lost."""
    changed = 0
    arns = machines()
    for kind, name in TABLES.items():
        if kind not in RUN_PARTITIONS or kind not in arns:
            continue
        table = boto3.resource("dynamodb").Table(name)
        jobs = {}
        for partition in {PARTITIONS[kind], RUN_PARTITIONS[kind]}:
            cursor = None
            for _ in range(5):
                page = table.query(
                    KeyConditionExpression=Key("pk").eq(partition), Limit=100, ConsistentRead=True,
                    **({"ExclusiveStartKey": cursor} if cursor else {}),
                )
                for item in page.get("Items", []):
                    if item.get("status") in OPEN:
                        job_id = str(item.get("jobId") or item["sk"]).split(":")[0]
                        started = int(item.get("queuedAt") or item.get("createdAt") or 0)
                        jobs[job_id] = min(started or now, jobs.get(job_id, now))
                cursor = page.get("LastEvaluatedKey")
                if not cursor:
                    break
        for job_id, started in jobs.items():
            execution = arns[kind].replace(":stateMachine:", ":execution:") + ":" + job_id
            try:
                status = STATES.describe_execution(executionArn=execution)["status"]
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ExecutionDoesNotExist" or now - started < MISSING_GRACE:
                    continue
                status = "MISSING"
            if status in ENDED or status == "MISSING":
                changed += fail_run(kind, job_id, f"Step Functions execution {status}; the run did not finish.", now, code=_end_code(status))
    return changed


def handler(event, _context):
    now = int(time.time())
    if isinstance(event, dict) and event.get("source") == "aws.states":
        return {"reconciled": reconcile_event(event, now)}
    reconciled = reconcile_sweep(now)
    alerts = worker_alerts(now) + stalled_alerts(now)
    message = "\n".join(alerts)
    previous = INDEX.get_item(Key={"pk": "SYSTEM", "sk": "watch-alert"}, ConsistentRead=True).get("Item") or {}
    if message != previous.get("message", ""):
        if message:
            publish(message)
        INDEX.put_item(Item={"pk": "SYSTEM", "sk": "watch-alert", "message": message[:2000], "seenAt": now})
    return {"alerts": len(alerts), "reconciled": reconciled}
