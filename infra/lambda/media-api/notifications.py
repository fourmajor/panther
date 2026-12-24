"""Durable per-account workflow notices and read receipts; never dispatch work."""

import base64
import hashlib
import json
import logging
import os
import re
import time
import urllib.parse
import urllib.request

import boto3
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError

from access_policy import authorized

logger = logging.getLogger(__name__)
USER_AGENT = "PantherNotifications/1.0"  # Discord rejects the default urllib agent.
DEFAULT_EDITORIAL_TITLE = "Transcript → story & screen planning"


def event_for(workflow):
    game, identity, kind = (workflow.get(k, "") for k in ("gameId", "id", "kind"))
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", game) or not re.fullmatch(
        r"[a-z-]+~[a-z0-9-]{1,80}", identity
    ) or identity.split("~")[0] != kind:
        return None
    failed = workflow.get("status") == "failed" or workflow.get("sourceStatus") in {"FAILED", "CONFLICT", "ATTENTION", "CANCELLED", "ABORTED"}
    review = workflow.get("sourceStatus") == "READY_FOR_VIDEO_DISCUSSION" or any(
        s.get("id") in {"storyboard-approval", "human-review", "owner-approval"}
        and s.get("status") in {"paused", "queued"}
        for s in workflow.get("stages", [])
    )
    if not failed and not review:
        return None
    category = "failure" if failed else "review"
    notice_id = hashlib.sha256(f"v1:{game}:{identity}:{category}".encode()).hexdigest()
    return {"id": notice_id, "gameId": game, "workflowId": identity, "workflowKind": kind,
            "type": category, "title": "Workflow did not complete successfully" if failed else "Storyboard review requested" if workflow.get("sourceStatus") == "READY_FOR_VIDEO_DISCUSSION" else "Workflow review requested",
            "description": str(workflow.get("title") or "Workflow")[:240],
            "target": {"type": "workflow", "gameId": game, "kind": kind, "id": identity},
            "createdAt": int(time.time()), "schemaVersion": 1}


def db():
    return boto3.resource("dynamodb").Table(os.environ["NOTIFICATIONS_TABLE"])


def partition(username):
    return "USER#" + hashlib.sha256(username.encode()).hexdigest()


def publish(workflow):
    notice = event_for(workflow)
    if not notice:
        return None
    table, serializer = db(), TypeSerializer()
    created = False
    for username in sorted(set(filter(None, os.environ.get("CATALOG_READERS", "").split(",")))):
        pk = partition(username)
        suffix = f'{notice["createdAt"]:020d}#{notice["id"]}'
        marker = {"pk": pk, "sk": "N#" + notice["id"], "suffix": suffix}
        row = {**notice, "pk": pk, "sk": "A#" + suffix}
        unread = {**row, "sk": "U#" + suffix}
        writes = []
        for item in (marker, row, unread):
            put = {"TableName": table.name, "Item": serializer.serialize(item)["M"]}
            if item is marker:
                put["ConditionExpression"] = "attribute_not_exists(pk)"
            writes.append({"Put": put})
        try:
            boto3.client("dynamodb").transact_write_items(TransactItems=writes)
            created = True
        except ClientError as exc:
            reasons = exc.response.get("CancellationReasons", [])
            if exc.response["Error"]["Code"] == "TransactionCanceledException" and reasons and reasons[0].get("Code") == "ConditionalCheckFailed" and all(r.get("Code") in {"None", "ConditionalCheckFailed"} for r in reasons):
                continue  # Duplicate delivery/backfill never resurrects an already read notice.
            raise
    return notice if created else None


def is_storyboard_review(workflow, notice):
    if not notice or notice.get("type") != "review":
        return False
    return workflow.get("sourceStatus") == "READY_FOR_VIDEO_DISCUSSION" or any(
        s.get("id") == "storyboard-approval" and s.get("status") in {"paused", "queued"}
        for s in workflow.get("stages", [])
    )


def review_url(workflow):
    site = (os.environ.get("PUBLIC_SITE_URL") or "").strip().rstrip("/")
    game = workflow.get("gameId") or ""
    if not site or not game:
        return None
    identity = workflow.get("id") or ""
    if workflow.get("kind") == "editorial" and identity.startswith("editorial~"):
        job_id = identity.split("~", 1)[1]
        if len(job_id) >= 24:
            return f"{site}/games/{game}/episodes/episode-{job_id[:24]}"
    session_id = workflow.get("sessionId")
    if isinstance(session_id, str) and session_id.strip():
        return f"{site}/games/{game}/pipeline/{urllib.parse.quote(session_id.strip(), safe='')}"
    return f"{site}/games/{game}/episodes"


def discord_message(workflow, notice):
    game = workflow.get("gameId", "panther")
    session_id = workflow.get("sessionId")
    header = f"Storyboard ready for review — {game} ({session_id.strip()})" if isinstance(session_id, str) and session_id.strip() else f"Storyboard ready for review — {game}"
    lines = [header]
    title = str(workflow.get("title") or "").strip()
    if title and title != DEFAULT_EDITORIAL_TITLE:
        lines.append(title[:200])
    url = review_url(workflow)
    if url:
        lines.append(url)
    return "\n".join(lines)[:1900]


def post_discord(url, text):
    body = json.dumps({"content": text[:1900], "allowed_mentions": {"parse": []}}).encode()
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.status


def notify_discord(workflow, notice):
    """Best-effort once-only Discord notice for storyboard review; never raises."""
    parameter = os.environ.get("DISCORD_WEBHOOK_PARAMETER", "").strip()
    if not parameter or not is_storyboard_review(workflow, notice):
        return False
    try:
        db().put_item(
            Item={"pk": "DISCORD", "sk": "N#" + notice["id"], "createdAt": int(time.time()), "workflowId": notice["workflowId"]},
            ConditionExpression="attribute_not_exists(pk)",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        logger.warning("Discord notification dedupe failed: %s", type(exc).__name__)
        return False
    except Exception as exc:  # noqa: BLE001
        logger.warning("Discord notification dedupe failed: %s", type(exc).__name__)
        return False
    ssm = boto3.client("ssm")
    try:
        url = ssm.get_parameter(Name=parameter, WithDecryption=True)["Parameter"]["Value"].strip()
        if not url:
            return False
        return post_discord(url, discord_message(workflow, notice)) < 300
    except ssm.exceptions.ParameterNotFound:
        logger.info("Discord storyboard notification skipped: webhook parameter not set")
        return False
    except Exception as exc:  # noqa: BLE001 - never log exception text (may contain webhook URL)
        logger.warning("Discord storyboard notification failed: %s", type(exc).__name__)
        return False


def reply(code, body):
    return {"statusCode": code, "headers": {"content-type": "application/json", "cache-control": "no-store"},
            "body": json.dumps(body, default=lambda value: int(value))}


def public(row):
    return {**{k: v for k, v in row.items() if k not in {"pk", "sk"}}, "readAt": row.get("readAt")}


def handler(event, _context):
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    if not authorized(claims, "CATALOG_READERS"):
        return reply(403, {"error": "Notification access denied"})
    pk = partition(claims.get("cognito:username", claims.get("username")))
    table = db()
    try:
        if event.get("routeKey") == "POST /notifications/read":
            if len(event.get("body") or "") > 1024:
                raise ValueError("Invalid request")
            body = json.loads(event.get("body") or "{}")
            if set(body) != {"id"} or not isinstance(body["id"], str) or not re.fullmatch(r"[a-f0-9]{64}", body["id"]):
                raise ValueError("Invalid notification")
            marker = table.get_item(Key={"pk": pk, "sk": "N#" + body["id"]}, ConsistentRead=True).get("Item")
            if not marker:
                return reply(404, {"error": "Notification not found"})
            serializer = TypeSerializer()
            def key(sk):
                return serializer.serialize({"pk": pk, "sk": sk})["M"]
            boto3.client("dynamodb").transact_write_items(TransactItems=[
                {"Update": {"TableName": table.name, "Key": key("A#" + marker["suffix"]),
                            "UpdateExpression": "SET readAt = if_not_exists(readAt, :now)",
                            "ExpressionAttributeValues": {":now": {"N": str(int(time.time()))}},
                            "ConditionExpression": "attribute_exists(pk)"}},
                {"Delete": {"TableName": table.name, "Key": key("U#" + marker["suffix"])}}
            ])
            return reply(200, {"read": True, "id": body["id"]})
        if event.get("routeKey") != "GET /notifications":
            return reply(404, {"error": "Unknown notification route"})
        if not table.get_item(Key={"pk": "SYSTEM", "sk": "notifications-v1"}, ConsistentRead=True).get("Item", {}).get("ready"):
            return reply(503, {"error": "Notification history is being prepared. Please try again shortly."})
        q = event.get("queryStringParameters") or {}
        if len(q.get("cursor", "")) > 4096:
            raise ValueError("Invalid cursor")
        prefix = "U#" if q.get("view") == "unread" else "A#"
        if q.get("view", "all") not in {"unread", "all"}:
            raise ValueError("Unknown view")
        args = {"KeyConditionExpression": Key("pk").eq(pk) & Key("sk").begins_with(prefix),
                "Limit": 10 if prefix == "U#" else 30, "ScanIndexForward": False, "ConsistentRead": True}
        if q.get("cursor"):
            pointer = json.loads(base64.urlsafe_b64decode(q["cursor"]))
            if set(pointer) != {"pk", "sk"} or pointer["pk"] != pk or not isinstance(pointer["sk"], str) or not pointer["sk"].startswith(prefix):
                raise ValueError("Foreign cursor")
            args["ExclusiveStartKey"] = pointer
        page = table.query(**args)
        cursor = base64.urlsafe_b64encode(json.dumps(page["LastEvaluatedKey"]).encode()).decode() if page.get("LastEvaluatedKey") else None
        return reply(200, {"notifications": [public(row) for row in page.get("Items", [])], "cursor": cursor, "schemaVersion": 1})
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return reply(400, {"error": "Invalid notification request"})


def project_handler(event, _context):
    if "Records" in event:
        failures = []
        for record in event["Records"]:
            try:
                if record.get("eventName") == "REMOVE":
                    continue
                new_image = record.get("dynamodb", {}).get("NewImage")
                if not new_image:
                    continue
                item = TypeDeserializer().deserialize({"M": new_image})
                if item.get("pk", "").startswith("GAME#"):
                    created = publish(item)
                    if created:
                        notify_discord(item, created)
            except Exception:
                failures.append({"itemIdentifier": record["dynamodb"]["SequenceNumber"]})
        return {"batchItemFailures": failures}
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    if not authorized(claims, "MODEL_WORKERS"):
        return reply(403, {"error": "Notification rebuild requires worker access"})
    try:
        if len(event.get("body") or "") > 8192:
            raise ValueError("Invalid rebuild request")
        body = json.loads(event.get("body") or "{}")
        workshop = boto3.resource("dynamodb").Table(os.environ["WORKSHOP_TABLE"])
        marker = workshop.get_item(Key={"pk": "SYSTEM", "sk": "workshop-v1"}, ConsistentRead=True).get("Item", {})
        if set(marker.get("sources", [])) != set(json.loads(os.environ["WORKSHOP_SOURCES"])) or marker.get("hierarchyVersion") != 1:
            return reply(503, {"error": "Complete the workflow-history rebuild before notifications."})
        args = {"Limit": 25, "ConsistentRead": True}
        if body.get("cursor"):
            pointer = json.loads(base64.urlsafe_b64decode(body["cursor"]))
            if not isinstance(pointer, dict) or set(pointer) != {"pk", "sk"} or not all(isinstance(value, str) and 0 < len(value) <= 1024 for value in pointer.values()):
                raise ValueError("Invalid rebuild cursor")
            args["ExclusiveStartKey"] = pointer
        page = workshop.scan(**args)
        for item in page.get("Items", []):
            if item.get("pk", "").startswith("GAME#"):
                publish(item)
        pointer = page.get("LastEvaluatedKey")
        if not pointer:
            db().put_item(Item={"pk": "SYSTEM", "sk": "notifications-v1", "ready": True, "verifiedAt": int(time.time())})
        return reply(200, {"inspected": len(page.get("Items", [])), "complete": not bool(pointer),
                           "cursor": base64.urlsafe_b64encode(json.dumps(pointer).encode()).decode() if pointer else None})
    except (ValueError, TypeError, KeyError):
        return reply(400, {"error": "Invalid rebuild request"})
