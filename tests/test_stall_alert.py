"""Stuck-run detection, once-only alerting and the forced TEST alert."""

import importlib
import json
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

ROOT = Path(__file__).parents[1]
HOUR = 3600


@pytest.fixture
def stall(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    monkeypatch.syspath_prepend(str(ROOT / "infra/lambda/stall-alert"))
    monkeypatch.delitem(sys.modules, "stall_alert", raising=False)
    return importlib.import_module("stall_alert")


def run(name, state, start, last_event):
    return {"arn": f"arn:{name}:{start}", "name": name, "state": state,
            "start": start, "last_event": last_event}


def test_flags_quiet_and_overlong_runs_but_not_normal_long_steps(stall):
    now = 100 * HOUR
    editorial = "EditorialProcessingWorkflowAB12CD34-xyz"
    playback = "PlaybackProcessingWorkflowAB12CD34-xyz"
    runs = [
        run(editorial, "correction", now - 3 * HOUR, now - 1.8 * HOUR),   # slow but normal (6158s seen)
        run(editorial, "context", now - 5 * HOUR, now - 3.5 * HOUR),      # quiet past 3h
        run(editorial, "Adaptations", now - 9 * HOUR, now - 0.1 * HOUR),  # active but too long
        run(playback, "AssembleAndVerifyOnLaptop", now - 0.6 * HOUR, now - 0.6 * HOUR),  # normal (1870s max)
        run(playback, "AssembleAndVerifyOnLaptop", now - 1.5 * HOUR, now - 1.5 * HOUR),  # past 1h
    ]
    found = stall.find_stuck(runs, now, stall.DEFAULT_LIMITS)
    assert [(f["state"], f["kind"]) for f in found] == [
        ("context", "no-progress"), ("Adaptations", "too-long"),
        ("AssembleAndVerifyOnLaptop", "no-progress"),
    ]


def test_each_stuck_run_alerts_once_per_window(stall):
    with mock_aws():
        boto3.client("dynamodb").create_table(
            TableName="t", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}])
        table = boto3.resource("dynamodb").Table("t")
        assert stall.claim(table, "stuck#a#no-progress", 1000, 43200)
        assert not stall.claim(table, "stuck#a#no-progress", 1000 + 43199, 43200)
        assert stall.claim(table, "stuck#a#no-progress", 1000 + 43200, 43200)
        assert stall.claim(table, "stuck#b#no-progress", 1000, 43200)


def test_test_event_sends_a_labelled_alert_to_both_channels(stall, monkeypatch):
    sent = {}
    monkeypatch.setenv("DISCORD_WEBHOOK_PARAMETER", "/x")
    monkeypatch.setenv("OPS_TOPIC_ARN", "arn:aws:sns:us-west-2:111111111111:ops")
    monkeypatch.setattr(stall, "post_discord", lambda url, text: sent.setdefault("discord", text) and 204)
    with mock_aws():
        boto3.client("ssm").put_parameter(Name="/x", Value="https://example.invalid/hook", Type="SecureString")
        topic = boto3.client("sns").create_topic(Name="ops")["TopicArn"]
        monkeypatch.setenv("OPS_TOPIC_ARN", topic)
        queue = boto3.client("sqs").create_queue(QueueName="q")["QueueUrl"]
        boto3.client("sns").subscribe(TopicArn=topic, Protocol="sqs", Endpoint=boto3.client("sqs")
                                      .get_queue_attributes(QueueUrl=queue, AttributeNames=["QueueArn"])
                                      ["Attributes"]["QueueArn"])

        class Context:
            invoked_function_arn = "arn:aws:lambda:us-west-2:111111111111:function:f"

        result = stall.handler({"test": True}, Context())
        body = json.loads(json.loads(boto3.client("sqs").receive_message(QueueUrl=queue)["Messages"][0]["Body"])["Message"])
    assert result == {"discord": "sent", "ops": "sent"}
    assert sent["discord"].startswith("TEST ONLY")
    assert body["status"] == "ok" and body["check"] == "panther-stall-test"


def rec(kind, job, status, since=0, not_before=0, lease=0):
    return {"kind": kind, "jobId": job, "status": status, "since": since,
            "notBefore": not_before, "leaseUntil": lease}


def test_records_without_a_running_execution_are_orphans(stall):
    now = 10 * HOUR
    records = [rec("editorial", "live", "RUNNING", 1), rec("editorial", "aborted", "RUNNING", 1),
               rec("editorial", "gone", "QUEUED", 1), rec("playback", "fresh", "SUBMITTED", now - 60)]
    status = {("editorial", "live"): "RUNNING", ("editorial", "aborted"): "ABORTED",
              ("editorial", "gone"): "MISSING", ("playback", "fresh"): "MISSING"}
    assert [r["jobId"] for r in stall.orphaned(records, status, now)] == ["aborted", "gone"]


def test_silent_worker_alerts_only_when_work_is_waiting(stall):
    now = 10 * HOUR
    live = {("editorial", "a"): "RUNNING", ("model", "b"): "RUNNING", ("playback", "c"): "RUNNING"}
    waiting = stall.waiting_work([
        rec("editorial", "a", "QUEUED"),                       # due and unclaimed
        rec("model", "b", "QUEUED", not_before=now + 60),      # not due yet
        rec("playback", "c", "RUNNING", lease=now + 600),      # actively leased
    ], live, now)
    assert [w["kind"] for w in waiting] == ["editorial"]
    assert stall.silent_workers(waiting, {"editorial": now - 31 * 60}, now) == [
        {"kind": "editorial", "seen": now - 31 * 60, "waiting": 1}]
    assert stall.silent_workers(waiting, {"editorial": now - 29 * 60}, now) == []
    assert stall.silent_workers([], {}, now) == []


def test_editorial_failure_includes_game_session_stage_reason_and_recover(stall, monkeypatch):
    job_id = "abcdef1234567890fedcba9876543210"
    detail = {
        "status": "FAILED",
        "stateMachineArn": "arn:aws:states:us-west-2:111111111111:stateMachine:EditorialProcessingWorkflowAB12CD34-xyz",
        "executionArn": f"arn:aws:states:us-west-2:111111111111:execution:EditorialProcessingWorkflowAB12CD34-xyz:{job_id}",
    }

    class FakeTable:
        def get_item(self, Key):
            assert Key == {"pk": "RUNS", "sk": job_id}
            return {"Item": {"pk": "RUNS", "sk": job_id, "jobId": job_id,
                             "gameId": "example-game", "sessionId": "session-07"}}

        def query(self, **kwargs):
            return {"Items": [
                {"pk": "TASKS", "sk": f"{job_id}:context", "stage": "context", "status": "DONE"},
                {"pk": "TASKS", "sk": f"{job_id}:correction", "stage": "correction",
                 "status": "FAILED", "attempts": 1,
                 "failure": {"code": "deterministic",
                             "message": "Prompt exceeds context limit; deterministic preflight failure."}},
            ]}

    monkeypatch.setenv("PUBLIC_SITE_URL", "https://example.invalid")
    text, details = stall.failure_alert(detail, "us-west-2", editorial_table=FakeTable())
    assert "example-game session session-07 (job abcdef12)" in text
    assert "Stage: correction (deterministic, not retried)" in text
    assert "Prompt exceeds context limit" in text
    assert f"panther editorial recover --job-id {job_id} --target both" in text
    assert "https://example.invalid/games/example-game/sessions/session-07" in text
    assert details == {
        "status": "FAILED", "executionArn": detail["executionArn"], "jobId": "abcdef12",
        "gameId": "example-game", "sessionId": "session-07", "stage": "correction", "code": "deterministic",
    }

    aborted_text, _ = stall.failure_alert({**detail, "status": "ABORTED"}, "us-west-2", editorial_table=FakeTable())
    assert "ABORTED (stopped on purpose?)" in aborted_text
    assert "Recover:" not in aborted_text


def test_editorial_failure_falls_back_to_plain_text_on_lookup_error(stall):
    detail = {
        "status": "FAILED",
        "stateMachineArn": "arn:aws:states:us-west-2:111111111111:stateMachine:EditorialProcessingWorkflowAB12CD34-xyz",
        "executionArn": "arn:aws:states:us-west-2:111111111111:execution:EditorialProcessingWorkflowAB12CD34-xyz:job1234567890",
    }

    class BrokenTable:
        def get_item(self, **kwargs):
            raise RuntimeError("ddb unavailable")

    text, details = stall.failure_alert(detail, "us-west-2", editorial_table=BrokenTable())
    assert text == stall.failure_text(detail, "us-west-2")
    assert details == {"status": "FAILED", "executionArn": detail["executionArn"]}


def test_failed_record_sweep_alerts_once_dedupes_and_labels_stopped(stall, monkeypatch):
    now = 100 * HOUR
    sm_arn = "arn:aws:states:us-west-2:111111111111:stateMachine:EditorialProcessingWorkflowAB12CD34-xyz"
    exec_prefix = sm_arn.replace(":stateMachine:", ":execution:") + ":"
    job_failed = "11111111222222223333333344444444"
    job_old = "55555555666666667777777788888888"
    job_already = "99999999aaaaaaaabbbbbbbbcccccccc"
    job_cancelled = "ddddddddeeeeeeeeffffffff00000000"

    runs = {
        job_failed: {"pk": "RUNS", "sk": job_failed, "jobId": job_failed, "status": "FAILED",
                     "completedAt": now - 600, "gameId": "example-game", "sessionId": "session-11"},
        job_old: {"pk": "RUNS", "sk": job_old, "jobId": job_old, "status": "FAILED",
                  "completedAt": now - 7200, "gameId": "example-game", "sessionId": "session-09"},
        job_already: {"pk": "RUNS", "sk": job_already, "jobId": job_already, "status": "FAILED",
                      "completedAt": now - 300, "gameId": "example-game", "sessionId": "session-10"},
        job_cancelled: {"pk": "RUNS", "sk": job_cancelled, "jobId": job_cancelled, "status": "CANCELLED",
                        "completedAt": now - 120, "gameId": "example-game", "sessionId": "session-12"},
    }
    tasks = {
        job_failed: [{"pk": "TASKS", "sk": f"{job_failed}:video-preflight", "stage": "video-preflight",
                      "status": "FAILED", "failure": {"code": "deterministic", "message": "Missing audio."}}],
    }

    class FakeEditorialTable:
        def get_item(self, Key):
            return {"Item": runs.get(Key["sk"])}

        def query(self, **kwargs):
            if "ProjectionExpression" in kwargs:
                return {"Items": list(runs.values())}
            job_id = kwargs["KeyConditionExpression"]._values[1]._values[1].rstrip(":")
            return {"Items": tasks.get(job_id, [])}

    class FakeStateTable:
        def __init__(self, initial=None):
            self.items = dict(initial or {})

        def get_item(self, Key, **_):
            item = self.items.get(Key["pk"])
            return {"Item": item} if item else {}

        def put_item(self, Item):
            self.items[Item["pk"]] = Item

        def delete_item(self, Key):
            self.items.pop(Key["pk"], None)

    state = FakeStateTable({f"fail#{exec_prefix}{job_already}": {"pk": f"fail#{exec_prefix}{job_already}", "alertedAt": now - 60}})
    delivered_alerts = []
    monkeypatch.setattr(stall, "deliver", lambda text, check, sev, details, ctx: delivered_alerts.append((check, text, details)) or {"discord": "sent"})

    alerts = stall.failed_record_alerts({"editorial": FakeEditorialTable()}, {"editorial": sm_arn}, state, now, "us-west-2", lookback=3600)
    assert {a["key"] for a in alerts} == {
        f"recfail#editorial#{job_failed}#FAILED",
        f"recfail#editorial#{job_cancelled}#CANCELLED",
    }
    outcomes = [stall.send_once(state, a, now, None) for a in alerts]
    assert outcomes == ["sent", "sent"]
    assert [stall.send_once(state, a, now + 60, None) for a in alerts] == ["duplicate", "duplicate"]
    assert len(delivered_alerts) == 2

    by_status = {d["status"]: (check, text) for check, text, d in delivered_alerts}
    assert by_status["FAILED"][0] == "panther-job-failed"
    assert "Stage: video-preflight (deterministic, not retried)" in by_status["FAILED"][1]
    assert f"panther editorial recover --job-id {job_failed} --target both" in by_status["FAILED"][1]
    assert "CANCELLED (stopped on purpose?)" in by_status["CANCELLED"][1]
    assert "Recover:" not in by_status["CANCELLED"][1]
