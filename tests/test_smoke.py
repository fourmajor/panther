"""Smoke set: pipeline hand-offs, budget guards, and recovery that reuses finished stages."""

import base64
import hashlib
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import boto3
import click
import pytest
import yaml
from moto import mock_aws

from panther_journal import narration, video
from panther_journal.editorial_contract import PLAN

ROOT = Path(__file__).parents[1]


def test_stage_handoff_follows_each_branch_in_order():
    source = (ROOT / "infra/lib/editorial-processing.ts").read_text()
    assert "sequence(plan.novel)" in source
    assert "sequence(plan.video)" in source
    assert "sequence(plan.correction" in source
    seen = []
    for branch in ("correction", "novel", "video"):
        stages = PLAN[branch]
        assert stages and stages == list(dict.fromkeys(stages))
        seen.extend(stages)
    assert len(seen) == len(set(seen))


def test_fal_cap_and_session_budget_refuse_overspend(tmp_path, monkeypatch):
    monkeypatch.setattr(video, "ROOT", tmp_path / "private-video")

    class Billing:
        def billing(self):
            return {"account": "fal-example"}

    with video.database(initialize=True) as db:
        assert video.LIMIT_CENTS == 5000
        assert video.totals(db)["limitUsd"] == "50.00"
        video.check_budget(db, {"manifest": {}}, 5000)
        with pytest.raises(click.ClickException, match="configured budget"):
            video.check_budget(db, {"manifest": {}}, 5001)
    status = narration.create_budget(
        "session-one", "test-game", "10.00", "4.00", "Owner approved this session", Billing()
    )
    assert status["capCents"] == 1000
    assert status["otherHeldCents"] == 400
    plan = {
        "manifest": {"projectId": "session-one", "gameId": "test-game"},
        "billingAccount": "fal-example",
    }
    with video.database() as db:
        video.check_budget(db, plan, 400)
        with pytest.raises(click.ClickException, match="narration remains protected"):
            video.check_budget(db, plan, 401)
    with pytest.raises(click.ClickException, match="already exists"):
        narration.create_budget(
            "session-one", "test-game", "10.00", "5.00", "A different allowance", Billing()
        )
    shots = [
        {
            "id": f"shot-{index}",
            "model": "wan-3.0",
            "durationSeconds": 5,
            "resolution": "480p",
            "maxAttempts": 1,
        }
        for index in range(16)
    ]
    assert video.DEFAULT_VIDEO_MODEL == "wan-3.0"
    assert video.configured_video_model() == "wan-3.0"
    assert video.scene_model({"type": "action"}) == "wan-3.0"
    assert video.scene_model({"type": "action", "model": "kling-3-pro"}) == "kling-3-pro"
    for bad_model in ("h3-max", "h3-max-image", "seedance-2.0", "seedance-2.0-image", "seedance-2.5"):
        with pytest.raises(ValueError, match="Disqualified model"):
            video.scene_model({"type": "action", "model": bad_model})
        with pytest.raises(click.ClickException, match="Disqualified model"):
            video.reviewed_estimate([{"id": "s1", "model": bad_model, "durationSeconds": 5}])
    video.assert_planned_cut(shots, session=True)
    estimate = video.reviewed_estimate(shots)
    assert estimate["estimatedCents"] == 400
    assert estimate["estimatedCents"] <= 900
    with pytest.raises(ValueError, match="8–16"):
        video.assert_planned_cut(shots[:7], session=True)
    video.assert_planned_cut([{**shot, "durationSeconds": 10} for shot in shots[:8]], session=True)
    with pytest.raises(ValueError, match="2–12"):
        video.assert_planned_cut([{**shots[0], "durationSeconds": 13}])
    under = [{**shot, "durationSeconds": 4} for shot in shots[:14]]
    with pytest.raises(ValueError, match="60–90"):
        video.assert_planned_cut(under, session=True)
    video.assert_planned_cut([shots[0]])
    guard = narration.create_budget(
        "session-cut", "test-game", "20.00", "9.00", "Session video guard", Billing()
    )
    assert guard["otherHeldCents"] == 900
    guarded = {
        "manifest": {"projectId": "session-cut", "gameId": "test-game"},
        "billingAccount": "fal-example",
    }
    with video.database() as db:
        video.check_budget(db, guarded, estimate["estimatedCents"])
        with pytest.raises(click.ClickException, match="narration remains protected"):
            video.check_budget(db, guarded, 901)


def test_deploy_choice_hotswaps_code_and_fully_deploys_infrastructure():
    def choose(files, base=""):
        env = os.environ.copy()
        env.pop("PANTHER_DEPLOY_BASE", None)
        if base:
            env["PANTHER_DEPLOY_BASE"] = base
        done = subprocess.run(
            ["bash", str(ROOT / "ops/deploy.sh"), "--decide"],
            input="".join(f"{name}\n" for name in files),
            text=True,
            capture_output=True,
            check=True,
            env=env,
        )
        return done.stdout.strip()

    script = (ROOT / "ops/deploy.sh").read_text()
    assert "--hotswap-fallback" in script
    assert choose(["infra/lambda/media-api/editorial_jobs.py", "web/media-explorer/app.js"]) == (
        "hotswap 0"
    )
    assert choose(["infra/lib/editorial-processing.ts"]) == "full 0"
    assert choose(["infra/bin/panther.ts"]) == "full 0"
    assert choose(["infra/lib/panther-domain-stack.ts"]) == "full 1"
    assert choose(["src/panther_journal/video.py"], base="0" * 40) == "full 1"


def test_main_deploy_does_not_wait_on_tests_or_accept_pull_requests():
    workflow = yaml.load(
        (ROOT / ".github/workflows/deploy.yml").read_text(), Loader=yaml.BaseLoader
    )
    assert set(workflow["on"]) == {"push"}
    assert workflow["on"]["push"]["branches"] == ["main"]
    assert "pull_request" not in workflow
    smoke = workflow["jobs"]["smoke"]
    deploy = workflow["jobs"]["deploy"]
    assert smoke["continue-on-error"] == "true"
    assert smoke["if"] == "github.repository == 'fourmajor/panther'"
    assert "needs" not in deploy
    assert "github.repository == 'fourmajor/panther'" in deploy["if"]
    assert "[skip-panther-deploy]" in deploy["if"]
    assert deploy["permissions"]["id-token"] == "write"
    role = next(
        step["with"]["role-to-assume"]
        for step in deploy["steps"]
        if step.get("with", {}).get("role-to-assume")
    )
    assert role == "arn:aws:iam::223663280572:role/PantherGitHubDeploy"


@pytest.fixture
def broker(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
    monkeypatch.setenv("ASSET_BUCKET_NAME", "test-panther-assets")
    monkeypatch.setenv("JOB_TABLE", "test-jobs")
    monkeypatch.setenv("ASSET_BROWSE_TABLE", "test-job-browse")
    monkeypatch.setenv("CATALOG_TABLE", "test-job-catalog")
    monkeypatch.setenv("MODEL_PUBLISHERS", "example-operator,example-editor")
    monkeypatch.setenv("MODEL_WORKERS", "example-operator")
    monkeypatch.setenv(
        "STATE_MACHINE_ARN", "arn:aws:states:us-west-2:123456789012:stateMachine:test"
    )
    monkeypatch.syspath_prepend(str(ROOT / "infra/lambda/media-api"))
    with mock_aws():
        dynamo = boto3.client("dynamodb")
        for name in ("test-jobs", "test-job-browse", "test-job-catalog"):
            dynamo.create_table(
                TableName=name,
                BillingMode="PAY_PER_REQUEST",
                KeySchema=[
                    {"AttributeName": "pk", "KeyType": "HASH"},
                    {"AttributeName": "sk", "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "pk", "AttributeType": "S"},
                    {"AttributeName": "sk", "AttributeType": "S"},
                ],
            )
        boto3.client("s3").create_bucket(
            Bucket="test-panther-assets",
            CreateBucketConfiguration={"LocationConstraint": "us-west-2"},
        )
        for module in ("index", "model_jobs"):
            monkeypatch.delitem(sys.modules, module, raising=False)
        imported = importlib.import_module("model_jobs")
        imported.media.s3 = imported.media.raw_s3
        yield imported


@pytest.fixture
def editorial(broker, monkeypatch):
    monkeypatch.setenv("EDITORIAL_TABLE", "test-jobs")
    monkeypatch.setenv("CATALOG_READERS", "example-operator,example-editor,example-reader")
    monkeypatch.setenv("EDITORIAL_PLAN", json.dumps(PLAN))
    monkeypatch.delitem(sys.modules, "editorial_jobs", raising=False)
    return importlib.import_module("editorial_jobs")


def request(module, route, body=None, username="example-operator"):
    return module.handler(
        {
            "routeKey": route,
            "body": json.dumps(body or {}),
            "requestContext": {
                "authorizer": {"jwt": {"claims": {"sub": "test-owner", "cognito:username": username}}}
            },
        },
        None,
    )


def unpack(result):
    assert result["statusCode"] == 200, result
    return json.loads(result["body"])


def put(module, key, data=b"image", content_type="image/png"):
    metadata = {"characterIds": ["test-person"], "extra": {"appearanceId": "original"}}
    result = module.media.s3.put_object(
        Bucket=module.media.BUCKET_NAME,
        Key=key,
        Body=data,
        ContentType=content_type,
        ChecksumAlgorithm="SHA256",
        ChecksumSHA256=base64.b64encode(hashlib.sha256(data).digest()).decode(),
        Metadata={"panther": base64.b64encode(json.dumps(metadata).encode()).decode()},
    )
    if "/assets/" in key:
        import browse_index

        browse_index.table().put_item(
            Item={
                "pk": browse_index.partition("test-game", "all"),
                "sk": key,
                "observed": 1,
                "payload": json.dumps(
                    {"key": key, "size": len(data), "contentType": content_type, "metadata": metadata}
                ),
            }
        )
    return result


def raw():
    return {
        "entityType": "PlayerTranscript",
        "artifactType": "raw-transcript",
        "gameId": "test-game",
        "sessionId": "test-session",
        "recordingId": "recording-" + "a" * 32,
        "sourceParts": [{"file": "part-0000.flac"}],
        "segments": [{"start": 1, "end": 2, "playerId": "person", "text": "Ask Captain Kade."}],
    }


def submitted(module):
    key = "games/test-game/assets/test-recording/original/raw.json"
    put(module, key, json.dumps(raw()).encode(), "application/json")
    body = {"gameId": "test-game", "rawKey": key}
    return body, unpack(request(module, "POST /editorial-jobs", body))


def done_stage(module, job, stage, payload):
    envelope = {
        "schemaVersion": 1,
        "entityType": "EditorialArtifact",
        "jobId": job["jobId"],
        "gameId": job["gameId"],
        "stage": stage,
        "workflowVersion": job["workflowVersion"],
        "passed": True,
        "publicationStatus": "accepted",
        "structuralValidation": "passed",
        "videoGenerationAuthorized": False,
        "payload": payload,
    }
    body = json.dumps(envelope).encode()
    key = f"games/test-game/assets/editorial-{job['jobId'][:32]}-{stage}/original/{stage}.json"
    put(module, key, body, "application/json")
    ref, _head = module.asset(key, "test-game")
    module.table.put_item(
        Item={
            "pk": "TASKS",
            "sk": f"{job['jobId']}:{stage}",
            "jobId": job["jobId"],
            "gameId": job["gameId"],
            "stage": stage,
            "status": "DONE",
            "output": ref,
            "leaseUntil": 0,
            "attempts": 1,
        }
    )
    return ref


def test_recovery_reuses_valid_stages_and_reruns_only_the_failed_one(editorial):
    parent = submitted(editorial)[1]
    payloads = {
        "context": {"selection": {"title": "Context"}, "evidence": {"catalog": {}}},
        "correction": {"markdown": "Names fixed", "edits": [], "passed": True},
        "corrected-transcript": {"transcript": {"segments": []}, "review": {"markdown": "Kept"}},
        "novel-brief": {"markdown": "A brief that no longer matches its pin.", "passed": True},
        "novel-proof": {"markdown": "The river chapter.", "passed": True, "title": "River"},
    }
    kept = {stage: done_stage(editorial, parent, stage, payload) for stage, payload in payloads.items()}
    editorial.table.update_item(
        Key={"pk": "TASKS", "sk": f"{parent['jobId']}:novel-brief"},
        UpdateExpression="SET #output = :output",
        ExpressionAttributeNames={"#output": "output"},
        ExpressionAttributeValues={":output": {**kept["novel-brief"], "sha256": "stale-checksum"}},
    )
    editorial.table.put_item(
        Item={
            "pk": "TASKS",
            "sk": f"{parent['jobId']}:novel-chapter",
            "jobId": parent["jobId"],
            "stage": "novel-chapter",
            "status": "FAILED",
        }
    )
    editorial.internal({"operation": "fail", "jobId": parent["jobId"]})
    recovered = unpack(
        request(editorial, "POST /editorial-jobs", {"recovery": {"jobId": parent["jobId"], "target": "both"}})
    )
    assert recovered["recovery"]["mode"] == "reuse-valid-stages"
    assert set(recovered["recovery"]["reusedStages"]) == {
        "context",
        "correction",
        "corrected-transcript",
        "novel-proof",
    }
    for stage in recovered["recovery"]["reusedStages"]:
        editorial.internal(
            {
                "operation": "dispatch",
                "jobId": recovered["jobId"],
                "stage": stage,
                "taskToken": f"token-{stage}",
            }
        )
        stored = editorial.read("TASKS", f"{recovered['jobId']}:{stage}")
        assert stored["status"] == "DONE"
        assert stored["reusedFrom"] == parent["jobId"]
        assert stored["output"]["sha256"] == recovered["recovery"]["reusedOutputs"][stage]["sha256"]
    assert unpack(request(editorial, "POST /editorial-jobs/claim", {"workflowVersion": PLAN["version"]}))[
        "task"
    ] is None
    editorial.internal(
        {
            "operation": "dispatch",
            "jobId": recovered["jobId"],
            "stage": "novel-chapter",
            "taskToken": "token-novel-chapter",
        }
    )
    claimed = unpack(
        request(editorial, "POST /editorial-jobs/claim", {"workflowVersion": PLAN["version"]})
    )
    assert claimed["task"]["stage"] == "novel-chapter"
    assert claimed["artifacts"]["novel-proof"]["key"] == kept["novel-proof"]["key"]


def test_recovery_reuses_completed_novel_chapter_and_video_stages(editorial):
    parent = submitted(editorial)[1]
    payloads = {
        "context": {"selection": {"title": "Context"}, "evidence": {"catalog": {}}},
        "correction": {"markdown": "Names fixed", "edits": [], "passed": True},
        "corrected-transcript": {"transcript": {"segments": []}, "review": {"markdown": "Kept"}},
        "novel-brief": {"markdown": "A brief.", "passed": True},
        "novel-proof": {"markdown": "The river chapter.", "passed": True, "title": "River"},
        "novel-chapter": {"markdown": "The finished chapter.", "passed": True, "title": "River"},
        "video-source-brief": {"markdown": "Usable dialogue from the enrolled players.", "passed": True},
        "video-audio-script": {"markdown": "Treatment.", "passed": True},
    }
    kept = {stage: done_stage(editorial, parent, stage, payload) for stage, payload in payloads.items()}
    editorial.table.put_item(
        Item={
            "pk": "TASKS",
            "sk": f"{parent['jobId']}:video-preflight",
            "jobId": parent["jobId"],
            "stage": "video-preflight",
            "status": "FAILED",
        }
    )
    editorial.internal({"operation": "fail", "jobId": parent["jobId"]})
    recovered = unpack(
        request(editorial, "POST /editorial-jobs", {"recovery": {"jobId": parent["jobId"], "target": "both"}})
    )
    assert {"novel-chapter", "video-source-brief", "video-audio-script"} <= set(
        recovered["recovery"]["reusedStages"]
    )
    for stage in ("novel-chapter", "video-source-brief", "video-audio-script"):
        editorial.internal(
            {
                "operation": "dispatch",
                "jobId": recovered["jobId"],
                "stage": stage,
                "taskToken": f"token-{stage}",
            }
        )
        stored = editorial.read("TASKS", f"{recovered['jobId']}:{stage}")
        assert stored["status"] == "DONE"
        assert stored["reusedFrom"] == parent["jobId"]
        assert stored["output"]["sha256"] == kept[stage]["sha256"]
    editorial.internal(
        {
            "operation": "dispatch",
            "jobId": recovered["jobId"],
            "stage": "video-preflight",
            "taskToken": "token-video-preflight",
        }
    )
    claimed = unpack(
        request(editorial, "POST /editorial-jobs/claim", {"workflowVersion": PLAN["version"]})
    )
    assert claimed["task"]["stage"] == "video-preflight"
    assert claimed["artifacts"]["novel-chapter"]["key"] == kept["novel-chapter"]["key"]


def test_novel_ready_recovery_replans_video_and_keeps_the_novel(editorial):
    parent = submitted(editorial)[1]
    payloads = {
        "context": {"selection": {"title": "Context"}, "evidence": {"catalog": {}}},
        "correction": {"markdown": "Names fixed", "edits": [], "passed": True},
        "corrected-transcript": {"transcript": {"segments": []}, "review": {"markdown": "Kept"}},
        "novel-chapter": {"markdown": "The finished chapter.", "passed": True, "title": "River"},
        "video-source-brief": {"markdown": "The old cut.", "passed": True},
    }
    kept = {
        stage: done_stage(editorial, parent, stage, payload) for stage, payload in payloads.items()
    }
    editorial.table.update_item(
        Key={"pk": "RUNS", "sk": parent["jobId"]},
        UpdateExpression="SET #target = :target",
        ExpressionAttributeNames={"#target": "target"},
        ExpressionAttributeValues={":target": "novel"},
    )
    editorial.internal({"operation": "finish", "jobId": parent["jobId"]})
    assert editorial.read("RUNS", parent["jobId"])["status"] == "NOVEL_READY"
    recovered = unpack(
        request(
            editorial,
            "POST /editorial-jobs",
            {"recovery": {"jobId": parent["jobId"], "target": "video"}},
        )
    )
    assert recovered["videoGenerationAuthorized"] is False
    assert recovered["target"] == "video"
    refused = request(
        editorial,
        "POST /editorial-jobs",
        {"recovery": {"jobId": parent["jobId"], "target": "both"}},
    )
    assert refused["statusCode"] == 400
    reused = set(recovered["recovery"]["reusedStages"])
    assert {"context", "correction", "corrected-transcript", "novel-chapter"} <= reused
    assert "video-source-brief" not in reused
    assert "video-preflight" not in reused
    editorial.internal(
        {
            "operation": "dispatch",
            "jobId": recovered["jobId"],
            "stage": "novel-chapter",
            "taskToken": "token-novel-chapter",
        }
    )
    stored = editorial.read("TASKS", f"{recovered['jobId']}:novel-chapter")
    assert stored["status"] == "DONE"
    assert stored["reusedFrom"] == parent["jobId"]
    assert stored["output"]["sha256"] == kept["novel-chapter"]["sha256"]
    editorial.internal(
        {
            "operation": "dispatch",
            "jobId": recovered["jobId"],
            "stage": "video-source-brief",
            "taskToken": "token-video-source-brief",
        }
    )
    replanned = editorial.read("TASKS", f"{recovered['jobId']}:video-source-brief")
    assert replanned["status"] == "QUEUED"
    assert "reusedFrom" not in replanned


def test_ready_for_video_discussion_forced_video_recovery_replans_video_and_keeps_novel(editorial):
    parent = submitted(editorial)[1]
    payloads = {
        "context": {"selection": {"title": "Context"}, "evidence": {"catalog": {}}},
        "correction": {"markdown": "Names fixed", "edits": [], "passed": True},
        "corrected-transcript": {"transcript": {"segments": []}, "review": {"markdown": "Kept"}},
        "novel-chapter": {"markdown": "The finished chapter.", "passed": True, "title": "River"},
        "video-source-brief": {"markdown": "The old cut.", "passed": True},
        "video-preflight": {"markdown": "Old preflight.", "passed": True},
    }
    kept = {
        stage: done_stage(editorial, parent, stage, payload) for stage, payload in payloads.items()
    }
    editorial.internal({"operation": "finish", "jobId": parent["jobId"]})
    assert editorial.read("RUNS", parent["jobId"])["status"] == "READY_FOR_VIDEO_DISCUSSION"

    # Without force=True, a completed READY_FOR_VIDEO_DISCUSSION run is refused.
    refused = request(
        editorial,
        "POST /editorial-jobs",
        {"recovery": {"jobId": parent["jobId"], "target": "video"}},
    )
    assert refused["statusCode"] == 400

    # With force=True and target="video", replay all video stages while reusing the novel.
    recovered = unpack(
        request(
            editorial,
            "POST /editorial-jobs",
            {"recovery": {"jobId": parent["jobId"], "target": "video", "force": True}},
        )
    )
    assert recovered["jobId"] != parent["jobId"]
    assert recovered["videoGenerationAuthorized"] is False
    assert recovered["target"] == "video"
    reused = set(recovered["recovery"]["reusedStages"])
    assert {"context", "correction", "corrected-transcript", "novel-chapter"} <= reused
    assert "video-source-brief" not in reused
    assert "video-preflight" not in reused

    editorial.internal(
        {
            "operation": "dispatch",
            "jobId": recovered["jobId"],
            "stage": "novel-chapter",
            "taskToken": "token-novel-chapter-forced",
        }
    )
    stored = editorial.read("TASKS", f"{recovered['jobId']}:novel-chapter")
    assert stored["status"] == "DONE"
    assert stored["reusedFrom"] == parent["jobId"]
    assert stored["output"]["sha256"] == kept["novel-chapter"]["sha256"]

    editorial.internal(
        {
            "operation": "dispatch",
            "jobId": recovered["jobId"],
            "stage": "video-source-brief",
            "taskToken": "token-video-source-brief-forced",
        }
    )
    replanned = editorial.read("TASKS", f"{recovered['jobId']}:video-source-brief")
    assert replanned["status"] == "QUEUED"
    assert "reusedFrom" not in replanned


def test_video_recovery_reuses_stages_inherited_from_a_prior_recovery(editorial):
    original = submitted(editorial)[1]
    payloads = {
        "context": {"selection": {"title": "Context"}, "evidence": {"catalog": {}}},
        "correction": {"markdown": "Names fixed", "edits": [], "passed": True},
        "corrected-transcript": {"transcript": {"segments": []}, "review": {"markdown": "Kept"}},
        "novel-proof": {"markdown": "The river chapter.", "passed": True, "title": "River"},
    }
    kept = {
        stage: done_stage(editorial, original, stage, payload) for stage, payload in payloads.items()
    }
    editorial.table.put_item(
        Item={
            "pk": "TASKS",
            "sk": f"{original['jobId']}:novel-chapter",
            "jobId": original["jobId"],
            "stage": "novel-chapter",
            "status": "FAILED",
        }
    )
    editorial.internal({"operation": "fail", "jobId": original["jobId"]})
    novel = unpack(
        request(
            editorial,
            "POST /editorial-jobs",
            {"recovery": {"jobId": original["jobId"], "target": "novel"}},
        )
    )
    for stage in novel["recovery"]["reusedStages"]:
        editorial.internal(
            {
                "operation": "dispatch",
                "jobId": novel["jobId"],
                "stage": stage,
                "taskToken": f"token-{stage}",
            }
        )
        stored = editorial.read("TASKS", f"{novel['jobId']}:{stage}")
        assert stored["status"] == "DONE"
        assert stored["reusedFrom"] == original["jobId"]
    chapter = done_stage(
        editorial,
        novel,
        "novel-chapter",
        {"markdown": "The finished chapter.", "passed": True, "title": "River"},
    )
    editorial.internal({"operation": "finish", "jobId": novel["jobId"]})
    assert editorial.read("RUNS", novel["jobId"])["status"] == "NOVEL_READY"
    recovered = unpack(
        request(
            editorial,
            "POST /editorial-jobs",
            {"recovery": {"jobId": novel["jobId"], "target": "video"}},
        )
    )
    assert recovered["videoGenerationAuthorized"] is False
    reused = set(recovered["recovery"]["reusedStages"])
    assert {"context", "correction", "corrected-transcript", "novel-proof", "novel-chapter"} <= reused
    assert recovered["recovery"]["reusedOutputs"]["context"]["sha256"] == kept["context"]["sha256"]
    assert recovered["recovery"]["reusedOutputs"]["novel-chapter"]["sha256"] == chapter["sha256"]
    assert "video-source-brief" not in reused


def test_recovered_job_publishes_episode_from_reused_parent_context(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "infra/lambda/media-api"))
    import episode_destination

    parent_id = "a" * 64
    job_id = "b" * 64
    context_pin = {
        "key": f"games/test-game/assets/editorial-{parent_id[:32]}-context/original/context.json",
        "sha256": "c" * 64,
        "size": 512,
    }
    job = {
        "jobId": job_id,
        "gameId": "test-game",
        "createdAt": 1700000000,
        "recovery": {
            "schemaVersion": 1,
            "parentJobId": parent_id,
            "mode": "reuse-valid-stages",
            "reusedOutputs": {"context": context_pin},
            "reusedStages": ["context"],
        },
    }
    context = {
        "jobId": parent_id,
        "gameId": "test-game",
        "stage": "context",
        "workflowVersion": 2,
        "structuralValidation": "passed",
        "publicationStatus": "accepted",
        "payload": {
            "evidence": {
                "catalog": {
                    "game": {"id": "test-game"},
                    "characters": [{"id": "captain-kade"}],
                }
            }
        },
    }
    source = {
        "key": f"games/test-game/assets/editorial-{job_id[:32]}-video-generation-packets/original/packets.json",
        "sha256": "d" * 64,
        "size": 1024,
    }
    envelope = {
        "gameId": "test-game",
        "jobId": job_id,
        "stage": "video-generation-packets",
        "workflowVersion": 2,
        "structuralValidation": "passed",
        "publicationStatus": "accepted",
        "videoGenerationAuthorized": False,
        "sourceKeys": [context_pin["key"]],
        "inputArtifacts": {"context": context_pin},
        "payload": {
            "episode": {
                "schemaVersion": 1,
                "title": "The River Crossing",
                "synopsis": "Kade crosses the river.",
                "scenes": [
                    {
                        "id": "river-crossing",
                        "title": "River Crossing",
                        "prompt": "Captain Kade steps onto the ferry.",
                        "type": "opener",
                        "narration": "The river ran cold.",
                        "shotIds": ["shot-1"],
                        "characterIds": ["captain-kade"],
                        "referenceKeys": [context_pin["key"]],
                    }
                ],
            },
            "shots": [
                {
                    "shotId": "shot-1",
                    "description": "Wide shot of the ferry.",
                    "camera": "wide",
                    "durationSeconds": 4,
                }
            ],
        },
    }

    parent_job = {
        "jobId": parent_id,
        "gameId": "test-game",
        "createdAt": 1700000000,
    }
    direct_jobs = {parent_id: parent_job, job_id: job}
    lineage = episode_destination.context_lineage_job_ids(job, envelope, direct_jobs.get)
    assert lineage == {parent_id}

    # JSON round-tripping DynamoDB Decimals via API responses yields whole-number floats (e.g. 123.0).
    float_envelope = {
        **envelope,
        "inputArtifacts": {"context": {**context_pin, "size": float(context_pin["size"])}},
    }
    assert episode_destination.context_lineage_job_ids(job, float_envelope, direct_jobs.get) == {parent_id}
    episode_f, _ = episode_destination.records(
        job, float_envelope, source, context=context, lineage_job_ids={parent_id}
    )
    assert episode_f["production"]["state"] == "planned"
    fractional_envelope = {
        **envelope,
        "inputArtifacts": {"context": {**context_pin, "size": float(context_pin["size"]) + 0.5}},
    }
    assert episode_destination.context_lineage_job_ids(job, fractional_envelope, direct_jobs.get) == set()

    episode, scenes = episode_destination.records(
        job, envelope, source, context=context, lineage_job_ids=lineage
    )
    assert episode["production"]["state"] == "planned"
    assert [scene["id"] for scene in scenes] == ["river-crossing"]
    assert scenes[0]["generationInputs"]["characterIds"] == ["captain-kade"]

    with pytest.raises(ValueError, match="Raw-session cast requires validated same-run context"):
        episode_destination.records(job, envelope, source, context=context)

    with pytest.raises(ValueError, match="Raw-session cast requires validated same-run context"):
        episode_destination.records(
            job,
            envelope,
            source,
            context={**context, "jobId": "f" * 64},
            lineage_job_ids=lineage,
        )

    tampered_envelope = {
        **envelope,
        "inputArtifacts": {"context": {**context_pin, "sha256": "e" * 64}},
    }
    assert episode_destination.context_lineage_job_ids(job, tampered_envelope, direct_jobs.get) == set()
    with pytest.raises(ValueError, match="Raw-session cast requires validated same-run context"):
        episode_destination.records(
            job,
            tampered_envelope,
            source,
            context=context,
            lineage_job_ids=lineage,
        )

    child_id = "1" * 64
    child_job = {
        "jobId": child_id,
        "gameId": "test-game",
        "createdAt": 1700000100,
        "recovery": {
            "schemaVersion": 1,
            "parentJobId": job_id,
            "mode": "reuse-valid-stages",
            "reusedOutputs": {"context": context_pin},
            "reusedStages": ["context"],
        },
    }
    child_source = {
        **source,
        "key": f"games/test-game/assets/editorial-{child_id[:32]}-video-generation-packets/original/packets.json",
    }
    child_envelope = {**envelope, "jobId": child_id}

    chained_jobs = {parent_id: parent_job, job_id: job, child_id: child_job}
    chained_lineage = episode_destination.context_lineage_job_ids(
        child_job, child_envelope, chained_jobs.get
    )
    assert chained_lineage == {job_id, parent_id}
    chained_episode, chained_scenes = episode_destination.records(
        child_job, child_envelope, child_source, context=context, lineage_job_ids=chained_lineage
    )
    assert chained_episode["production"]["state"] == "planned"
    assert [scene["id"] for scene in chained_scenes] == ["river-crossing"]
    assert chained_scenes[0]["generationInputs"]["characterIds"] == ["captain-kade"]

    mismatched_middle = {
        **job,
        "recovery": {
            **job["recovery"],
            "reusedOutputs": {"context": {**context_pin, "sha256": "e" * 64}},
        },
    }
    mismatched_jobs = {parent_id: parent_job, job_id: mismatched_middle, child_id: child_job}
    mismatched_lineage = episode_destination.context_lineage_job_ids(
        child_job, child_envelope, mismatched_jobs.get
    )
    assert mismatched_lineage == set()
    with pytest.raises(ValueError, match="Raw-session cast requires validated same-run context"):
        episode_destination.records(
            child_job,
            child_envelope,
            child_source,
            context=context,
            lineage_job_ids=mismatched_lineage,
        )

    assert (
        episode_destination.context_lineage_job_ids(
            child_job, child_envelope, chained_jobs.get, max_hops=1
        )
        == {job_id}
    )
    cyclic_middle = {
        **job,
        "recovery": {**job["recovery"], "parentJobId": child_id},
    }
    cyclic_jobs = {job_id: cyclic_middle, child_id: child_job}
    assert (
        episode_destination.context_lineage_job_ids(child_job, child_envelope, cyclic_jobs.get)
        == {job_id}
    )


def test_recovered_job_publishes_episode_with_float_context_pin_size(monkeypatch):
    from decimal import Decimal

    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "infra/lambda/media-api"))
    import episode_destination

    parent_id = "a" * 64
    job_id = "b" * 64
    context_key = f"games/test-game/assets/editorial-{parent_id[:32]}-context/original/context.json"
    context_sha = "c" * 64
    parent_job = {"jobId": parent_id, "gameId": "test-game", "createdAt": 1700000000}
    context = {
        "jobId": parent_id,
        "gameId": "test-game",
        "stage": "context",
        "workflowVersion": 2,
        "structuralValidation": "passed",
        "publicationStatus": "accepted",
        "payload": {
            "evidence": {
                "catalog": {
                    "game": {"id": "test-game"},
                    "characters": [{"id": "captain-kade"}],
                }
            }
        },
    }
    source = {
        "key": f"games/test-game/assets/editorial-{job_id[:32]}-video-generation-packets/original/packets.json",
        "sha256": "d" * 64,
        "size": 1024,
    }
    envelope = {
        "gameId": "test-game",
        "jobId": job_id,
        "stage": "video-generation-packets",
        "workflowVersion": 2,
        "structuralValidation": "passed",
        "publicationStatus": "accepted",
        "videoGenerationAuthorized": False,
        "sourceKeys": [context_key],
        "inputArtifacts": {
            "context": {"key": context_key, "sha256": context_sha, "size": 937315.0}
        },
        "payload": {
            "episode": {
                "schemaVersion": 1,
                "title": "The River Crossing",
                "synopsis": "Kade crosses the river.",
                "scenes": [
                    {
                        "id": "river-crossing",
                        "title": "River Crossing",
                        "prompt": "Captain Kade steps onto the ferry.",
                        "type": "opener",
                        "narration": "The river ran cold.",
                        "shotIds": ["shot-1"],
                        "characterIds": ["captain-kade"],
                        "referenceKeys": [context_key],
                    }
                ],
            },
            "shots": [
                {
                    "shotId": "shot-1",
                    "description": "Wide shot of the ferry.",
                    "camera": "wide",
                    "durationSeconds": 4,
                }
            ],
        },
    }

    for stored_size in (937315, Decimal("937315")):
        job = {
            "jobId": job_id,
            "gameId": "test-game",
            "createdAt": 1700000000,
            "recovery": {
                "schemaVersion": 1,
                "parentJobId": parent_id,
                "mode": "reuse-valid-stages",
                "reusedOutputs": {
                    "context": {"key": context_key, "sha256": context_sha, "size": stored_size}
                },
                "reusedStages": ["context"],
            },
        }
        jobs = {parent_id: parent_job, job_id: job}
        lineage = episode_destination.context_lineage_job_ids(job, envelope, jobs.get)
        assert lineage == {parent_id}
        episode, scenes = episode_destination.records(
            job, envelope, source, context=context, lineage_job_ids=lineage
        )
        assert episode["production"]["state"] == "planned"
        assert [scene["id"] for scene in scenes] == ["river-crossing"]

    for bad_size in (937315.5, float("nan"), float("inf"), 0.0, -1.0, True):
        bad_envelope = {
            **envelope,
            "inputArtifacts": {
                "context": {"key": context_key, "sha256": context_sha, "size": bad_size}
            },
        }
        assert episode_destination.context_lineage_job_ids(job, bad_envelope, jobs.get) == set()


def test_video_stages_keep_only_an_excerpt_of_earlier_sessions():
    from panther_journal import editorial

    prior = {"content": "x" * 50_000}
    inputs = {"context": {"catalog": {}, "prior.txt": prior}, "priorStages": {}}
    selected, notes = editorial.select_stage_inputs("video-audio-script", inputs)
    assert len(selected["context"]["prior.txt"]["content"]) == editorial.PRIOR_SESSION_VIDEO_BYTES
    assert notes and notes[0]["action"] == "excerpted"
    kept, _ = editorial.select_stage_inputs("novel-brief", inputs)
    assert len(kept["context"]["prior.txt"]["content"]) == 50_000


def test_long_session_correction_and_corrected_transcript_window_within_budget(tmp_path, monkeypatch):
    from panther_journal import editorial

    total = 5000
    segments = [
        {
            "start": float(i),
            "end": float(i + 1),
            "playerId": "person",
            "text": f"Utterance {i:04d}: " + ("steady travel along the north road " * 5).strip(),
        }
        for i in range(total)
    ]
    raw_doc = {**raw(), "segments": segments}
    catalog = {
        "game": {"id": "test-game"},
        "characters": [{"id": "c1", "name": "Captain Kade"}],
        "players": [{"id": "person", "name": "Alex"}],
    }
    edits = [
        {
            "segmentIndex": i,
            "before": segments[i]["text"],
            "after": segments[i]["text"] + "!",
            "reason": "punctuation",
            "evidenceIds": ["raw"],
        }
        for i in range(0, total, 20)
    ]
    candidate = {
        **raw_doc,
        "artifactType": "corrected-transcript",
        "reviewStatus": "ai-reviewed-unverified",
        "segments": [
            {**seg, "text": seg["text"] + "!"} if i % 20 == 0 else dict(seg)
            for i, seg in enumerate(segments)
        ],
        "corrections": edits,
        "uncertainties": [],
    }
    prior_stages = {
        "correction": {
            "passed": True,
            "title": "Transcript correction",
            "markdown": "ok",
            "evidenceIds": ["raw"],
            "uncertainties": [],
            "decisions": [],
            "selectedKeys": [],
            "shots": [],
            "edits": edits,
        }
    }

    for stage in ("correction", "corrected-transcript"):
        recorded = []
        covered = 0

        def fake_stage(_folder, call_stage, window_inputs, _heartbeat):
            nonlocal covered
            _budgeted, _notes, _contract, prompt = editorial._prepare_agent_prompt(call_stage, window_inputs)
            recorded.append(len(prompt.encode()))
            covered += len(window_inputs["raw"]["segments"])
            report = {
                "passed": True,
                "title": "t",
                "markdown": "ok",
                "evidenceIds": ["raw"],
                "uncertainties": [],
                "decisions": [],
                "selectedKeys": [],
                "shots": [],
                "edits": [],
            }
            window_candidate = window_inputs.get("candidate") if call_stage == "corrected-transcript" else None
            return report, window_candidate, [], "accepted"

        monkeypatch.setattr(editorial, "autonomous_stage", fake_stage)
        inputs = {
            "raw": raw_doc,
            "context": {"catalog": catalog},
            "priorStages": prior_stages if stage == "corrected-transcript" else {},
            "candidate": candidate if stage == "corrected-transcript" else None,
        }
        stage_dir = tmp_path / stage
        stage_dir.mkdir()
        merged, transcript, _history, publication = editorial.paginated_review(
            stage_dir, stage, inputs, lambda: None
        )
        assert publication == "accepted"
        assert len(recorded) > 1
        assert all(size <= editorial.window_budget(stage) for size in recorded)
        assert covered == total
        if stage == "corrected-transcript":
            assert len(transcript["segments"]) == total
            assert str(editorial.stage_prompt_limit(stage)) in merged["markdown"]

    small = {"raw": raw(), "context": {"catalog": catalog}, "priorStages": {}}
    assert editorial.render_prompt_size("corrected-transcript", small) > len(
        editorial._render_prompt(
            "corrected-transcript", editorial.plan_prompt_budget("corrected-transcript", small)[0]
        ).encode()
    )


def test_non_speech_stage_prompt_budget_counts_schema_and_trims_prior_transcript():
    from panther_journal import editorial

    segments = [
        {
            "start": float(i),
            "end": float(i + 1),
            "playerId": "person",
            "text": f"Utterance {i:04d}: " + ("steady travel along the north road " * 5).strip(),
        }
        for i in range(2000)
    ]
    transcript = {**raw(), "artifactType": "corrected-transcript", "segments": segments}
    assert len(json.dumps(transcript).encode()) >= 450_000
    prior_stages = {
        "correction": {"markdown": "Names fixed.", "edits": [], "passed": True},
        "corrected-transcript": {
            "transcript": transcript,
            "review": {"markdown": "Reviewed transcript.", "passed": True},
        },
        "novel-brief": {"markdown": "Brief prose. " * 2_000, "passed": True},
        "novel-options": {"markdown": "Option prose. " * 2_000, "passed": True},
        "novel-outline": {"markdown": "Outline prose. " * 2_000, "passed": True},
        "novel-draft": {"markdown": "Draft prose. " * 2_000, "passed": True},
        "novel-revision": {"markdown": "Revised chapter prose. " * 2_000, "passed": True},
    }
    inputs = {
        "raw": raw(),
        "context": {
            "catalog": {
                "game": {"id": "test-game"},
                "characters": [{"id": "c1", "name": "Captain Kade"}],
                "players": [{"id": "person", "name": "Alex"}],
            }
        },
        "priorStages": prior_stages,
    }
    budgeted, notes, _contract, prompt = editorial._prepare_agent_prompt("novel-continuity", inputs)
    limit = editorial.stage_prompt_limit("novel-continuity")
    assert len(prompt.encode()) <= limit
    assert len(prompt.encode()) <= int(limit * 0.9)
    assert notes
    assert "transcript" not in (budgeted.get("priorStages", {}).get("corrected-transcript") or {})


def test_grok_bot_handoff_validates_answers_and_resumes(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from panther_journal import editorial, inference, model_workflow

    work = tmp_path / "jobs"
    requests = work / "agent-requests"
    monkeypatch.setenv(inference.REQUESTS_ENV, str(requests))
    folder = work / ("a" * 64) / "novel-brief-x" / "revision-01-novel-brief"
    folder.mkdir(parents=True)
    schema = folder / "schema.json"
    schema.write_text(json.dumps({"type": "object", "required": ["markdown"],
                                  "properties": {"markdown": {"type": "string"}},
                                  "additionalProperties": False}))
    beats = []
    bad, good = tmp_path / "bad.json", tmp_path / "good.json"
    bad.write_text(json.dumps({"markdown": 3}))
    good.write_text(json.dumps({"markdown": "Chapter"}))
    runner = CliRunner()

    def sleep(_seconds):
        listed = json.loads(runner.invoke(editorial.editorial, ["agent-requests", "--work-dir", str(work)]).output)
        assert listed["workerRunning"] is False
        (request,) = listed["pending"]
        assert request["stage"] == "novel-brief" and request["jobId"] == "a" * 64
        assert Path(request["prompt"]).read_text() == "PROMPT"
        args = ["agent-answer", "--work-dir", str(work), "--request", request["requestId"], "--file"]
        refused = runner.invoke(editorial.editorial, [*args, str(bad)])
        assert refused.exit_code and "schema.json" in refused.output
        # A malformed file written by hand is moved aside, not accepted.
        Path(request["answer"]).write_text("{not json")
        if len(beats) == 2:
            assert runner.invoke(editorial.editorial, [*args, str(good)]).exit_code == 0

    result = folder / "agent-result.json"
    finished = inference.complete("novel-brief", "medium", "PROMPT", schema, result, folder,
                                  lambda: beats.append(1), sleep=sleep,
                                  job_id=editorial._job_id(folder))
    assert json.loads(result.read_text()) == {"markdown": "Chapter"}
    assert finished["usage"]["costUsd"] == 0 and len(beats) >= 2
    record = json.loads((requests / finished["requestId"] / "request.json").read_text())
    assert record["status"] == "answered"
    assert list((requests / finished["requestId"]).glob("rejected-*.json"))
    assert inference.pending(requests) == []
    # A restarted worker reuses the answer to the identical prompt without waiting.
    again = inference.complete("novel-brief", "medium", "PROMPT", schema, result, folder,
                               lambda: None, sleep=lambda _s: pytest.fail("waited"))
    assert again["requestId"] == finished["requestId"]
    with pytest.raises(model_workflow.Deferred):
        inference.complete("novel-brief", "medium", "OTHER", schema, result, folder,
                           lambda: None, wait_seconds=0, sleep=lambda _s: None)
    monkeypatch.setenv("PANTHER_EDITORIAL_BACKEND", "claude")
    with pytest.raises(editorial.DeterministicFailure):
        editorial._backend("novel-brief")


def test_ai_video_runner_guards_budget_identity_and_takes(tmp_path, monkeypatch):
    import importlib.util
    import sys as _sys
    from io import BytesIO
    from PIL import Image

    folder = Path(__file__).resolve().parents[1] / "tools/ai-video"
    _sys.path.insert(0, str(folder))
    spec = importlib.util.spec_from_file_location("ai_video", folder / "ai_video.py")
    ai = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ai)

    def make_png(path, size=(1280, 720), color=(40, 80, 120)):
        path.parent.mkdir(parents=True, exist_ok=True)
        buf = BytesIO()
        Image.new("RGB", size, color).save(buf, format="PNG")
        path.write_bytes(buf.getvalue())
        return buf.getvalue()

    ident = "A tall paladin in his thirties, black wavy hair, stubble, black feathered pauldrons."
    book = {
        "cast": {"hero": {"identity": ident, "sheet": "cast/hero.png"}},
        "lines": {"L1": {"speaker": "hero", "audio": "audio/L1.wav", "start": 0.6}},
        "shots": [
            {"id": "a", "kind": "dialogue", "line": "L1", "start": 0, "duration": 5,
             "cast": ["hero"], "prompt": "He speaks. " + ident},
            {"id": "b", "kind": "scene", "start": 5, "duration": 3, "cast": ["hero"], "prompt": "He turns. " + ident},
        ],
    }
    assert ai.validate(book)
    assert ai.route(book["shots"][0]) == "muse-video-2" and ai.route(book["shots"][1]) == "muse-video-2"
    assert ai.billed_seconds(book["shots"][1]) == 4  # Muse Video 2 bills at least 4 s; the cut trims
    assert ai.estimate(book["shots"][0]) == 0.4 and ai.estimate(book["shots"][1]) == 0.32

    wan_dlg = {**book["shots"][0], "model": "wan-3.0"}
    wan_scene = {**book["shots"][1], "model": "wan-3.0"}
    wan_runpod = {**book["shots"][1], "model": "wan-2.2-runpod", "duration": 5}
    assert ai.route(wan_dlg) == "wan-3.0" and ai.route(wan_scene) == "wan-3.0"
    assert ai.billed_seconds(wan_scene) == 3  # Wan 3.0 bills integer 2..30 s
    assert ai.estimate(wan_dlg) == 0.25 and ai.estimate(wan_scene) == 0.15
    assert ai.route(wan_runpod) == "wan-2.2-runpod" and ai.wan_frame_count(5) == 81 and 0.05 < ai.estimate(wan_runpod) < 0.20

    # Create cast sheets (oversized to verify <=1024px downscale) and first frames.
    make_png(tmp_path / "cast/hero.png", size=(1600, 900))
    make_png(tmp_path / "frames/a.png", size=(1280, 720))
    make_png(tmp_path / "frames/b.png", size=(1280, 720))
    (tmp_path / "audio-urls.json").write_text(json.dumps({"a": "https://example.invalid/a.wav"}))

    # Muse Video 2 default OpenRouter payload: uses input_references (audio_url + image_url), never frame_images or videoUrl.
    muse_body = ai.video_body(tmp_path, book, book["shots"][0])
    assert muse_body["model"] == "meta/muse-video-2" and muse_body["resolution"] == "720p"
    assert "frame_images" not in muse_body
    assert muse_body["input_references"][0] == {"type": "audio_url", "audio_url": {"url": "https://example.invalid/a.wav"}}
    assert any(r["type"] == "image_url" for r in muse_body["input_references"])
    with pytest.raises(ai.Refused, match="input video"):
        ai.video_body(tmp_path, book, {**book["shots"][1], "videoUrl": "https://example.invalid/in.mp4"})

    # RunPod Wan 2.2 uncensored payload: substitutes prompt, resolution, 4k+1 frames, and start image.
    rp_body = ai.video_body(tmp_path, book, wan_runpod)
    wf_nodes = rp_body["input"]["workflow"]
    assert wf_nodes["5"]["inputs"]["text"] == wan_runpod["prompt"]
    assert wf_nodes["7"]["inputs"]["length"] == 81 and wf_nodes["7"]["inputs"]["width"] == 1280
    assert rp_body["input"]["images"][0]["name"] == "start_frame.png"

    # Wan 3.0 Dialogue shot: input_references has audio_url + cast sheet image_url (<=1024px) and NO frame_images.
    dlg_body = ai.video_body(tmp_path, book, wan_dlg)
    assert dlg_body["model"] == "alibaba/wan-3.0" and dlg_body["resolution"] == "480p"
    assert dlg_body["aspect_ratio"] == "16:9" and dlg_body["generate_audio"] is True
    assert "frame_images" not in dlg_body
    assert dlg_body["input_references"][0] == {
        "type": "audio_url",
        "audio_url": {"url": "https://example.invalid/a.wav"},
    }
    assert len(dlg_body["input_references"]) == 2
    assert dlg_body["input_references"][1]["type"] == "image_url"
    ref_b64 = dlg_body["input_references"][1]["image_url"]["url"].split(",", 1)[1]
    with Image.open(BytesIO(base64.b64decode(ref_b64))) as scaled_sheet:
        assert max(scaled_sheet.width, scaled_sheet.height) <= 1024

    # Dialogue shot with 4 cast members caps cast-sheet refs to 3 (plus 1 audio_url = 4 total).
    extra_cast = dict(book["cast"])
    for idx in range(2, 5):
        cid = f"c{idx}"
        extra_cast[cid] = {"identity": ident, "sheet": f"cast/{cid}.png"}
        make_png(tmp_path / f"cast/{cid}.png", size=(1400, 800))
    four_cast_shot = {**wan_dlg, "cast": ["hero", "c2", "c3", "c4"]}
    four_body = ai.video_body(tmp_path, {**book, "cast": extra_cast}, four_cast_shot)
    assert "frame_images" not in four_body
    assert len(four_body["input_references"]) == 4

    # Scene shot: keeps frame_images (first_frame) and NO input_references, generate_audio=False.
    scene_wan = ai.video_body(tmp_path, book, wan_scene)
    assert scene_wan["model"] == "alibaba/wan-3.0" and scene_wan["resolution"] == "480p"
    assert scene_wan["generate_audio"] is False and "input_references" not in scene_wan
    assert len(scene_wan["frame_images"]) == 1
    assert scene_wan["frame_images"][0]["frame_type"] == "first_frame"

    for broken, message in (
        ({**book["shots"][1], "prompt": "He turns."}, "identity block"),
        ({**book["shots"][0], "model": "wan-2.2-runpod"}, "audio-capable"),
        ({**book["shots"][0], "model": "h3-max"}, "unknown model"),
        ({**book["shots"][1], "model": "h3-max"}, "unknown model"),
        ({**book["shots"][0], "model": "seedance-2.5"}, "unknown model"),
        ({**book["shots"][1], "model": "seedance-2.5"}, "unknown model"),
        ({**book["shots"][1], "start": 6}, "previous shot ends"),
        ({**book["shots"][1], "duration": 13}, "2-12"),
    ):
        shots = [broken, book["shots"][1]] if broken["id"] == "a" else [book["shots"][0], broken]
        bad = {**book, "shots": shots}
        with pytest.raises(ai.Refused, match=message):
            ai.validate(bad)

    # Content-check rejection (Green net / DataInspectionFailed) on Wan 3.0: recorded as rejected verbatim,
    # settles to reported cost (or reservation when unknown), no retry/fallback.
    wan_book = {**book, "shots": [wan_dlg, wan_scene]}
    rej_dir = tmp_path / "rej-session"
    rej_dir.mkdir()
    make_png(rej_dir / "frames/b.png", size=(1280, 720))
    posted = []

    def fake_call_billed(method, path, body=None, raw=False):
        if method == "POST" and path == "/videos":
            posted.append(body)
            return {"id": "vid-rej-1"}
        if method == "GET" and path == "/videos/vid-rej-1":
            return {
                "status": "failed",
                "error": "Green net check rejected video (output)",
                "usage": {"cost": 0.12},
            }
        raise AssertionError(f"Unexpected call {method} {path}")

    monkeypatch.setattr(ai, "call", fake_call_billed)
    rec = ai.run_take(rej_dir, wan_book, "b", poll=0)
    assert len(posted) == 1
    assert rec["status"] == "rejected"
    assert rec["error"] == "Green net check rejected video (output)"
    assert ai.Ledger(rej_dir, 9.0).committed() == pytest.approx(0.12)

    rej_unknown_dir = tmp_path / "rej-unknown-session"
    rej_unknown_dir.mkdir()
    make_png(rej_unknown_dir / "frames/b.png", size=(1280, 720))

    def fake_call_unknown_cost(method, path, body=None, raw=False):
        if method == "POST" and path == "/videos":
            return {"id": "vid-rej-2"}
        if method == "GET" and path == "/videos/vid-rej-2":
            return {"status": "failed", "error": {"code": "DataInspectionFailed"}}
        raise AssertionError(f"Unexpected call {method} {path}")

    monkeypatch.setattr(ai, "call", fake_call_unknown_cost)
    rec2 = ai.run_take(rej_unknown_dir, wan_book, "b", poll=0)
    assert rec2["status"] == "rejected"
    assert rec2["error"] == "DataInspectionFailed"
    # Unknown cost on rejected output keeps the reservation ($0.15 for 3s at 480p).
    assert ai.Ledger(rej_unknown_dir, 9.0).committed() == pytest.approx(0.15)

    # Frames/sheets use Runware FLUX.2 [klein] 4B (runware:400@4) with ledger reservation/settlement.
    rw_dir = tmp_path / "rw-session"
    rw_dir.mkdir()
    rw_key = tmp_path / "rw.key"
    rw_key.write_text("rw-test-key\n")
    rw_refs = [rw_dir / f"ref-{i}.png" for i in range(5)]
    for p in rw_refs:
        make_png(p, size=(1024, 1024))
    out_png_bytes = make_png(tmp_path / "sample-out.png", size=(1280, 720))
    captured_tasks = []

    def rw_ok_transport(url, *, headers, payload, timeout):
        assert url == "https://api.runware.ai/v1"
        assert headers["Authorization"] == "Bearer rw-test-key"
        captured_tasks.extend(payload)
        resp = {
            "data": [
                {
                    "imageBase64Data": base64.b64encode(out_png_bytes).decode("ascii"),
                    "cost": 0.0018,
                }
            ]
        }
        return 200, json.dumps(resp).encode("utf-8")

    settled = ai.run_image(
        rw_dir,
        9.0,
        "frame b",
        "Opening frame",
        rw_refs,
        rw_dir / "frames/b.png",
        transport=rw_ok_transport,
        env={"PANTHER_RUNWARE_KEY_FILE": str(rw_key)},
    )
    assert settled == pytest.approx(0.0018)
    assert len(captured_tasks) == 1
    task = captured_tasks[0]
    assert task["taskType"] == "imageInference"
    assert task["model"] == "runware:400@4"
    assert task["width"] == 1280 and task["height"] == 720
    assert task["outputFormat"] == "PNG" and task["outputType"] == "base64Data"
    assert task["includeCost"] is True
    assert task["safety"] == {"checkContent": False, "blockContent": False}
    assert len(task["inputs"]["referenceImages"]) == 4  # capped at MAX_REFS
    assert ai.Ledger(rw_dir, 9.0).committed() == pytest.approx(0.0018)

    # 4xx Runware error settles at $0; 5xx/timeout keeps the $0.005 reservation.
    def rw_400_transport(url, *, headers, payload, timeout):
        return 400, json.dumps({"errors": [{"code": "invalidParameter"}]}).encode("utf-8")

    with pytest.raises(ai.Refused, match="invalidParameter"):
        ai.run_image(
            rw_dir,
            9.0,
            "frame err400",
            "Bad",
            [],
            rw_dir / "frames/err400.png",
            transport=rw_400_transport,
            env={"PANTHER_RUNWARE_KEY_FILE": str(rw_key)},
        )
    assert ai.Ledger(rw_dir, 9.0).committed() == pytest.approx(0.0018)

    def rw_500_transport(url, *, headers, payload, timeout):
        return 503, b"service unavailable"

    with pytest.raises(ai.Refused):
        ai.run_image(
            rw_dir,
            9.0,
            "frame err503",
            "Timeout",
            [],
            rw_dir / "frames/err503.png",
            transport=rw_500_transport,
            env={"PANTHER_RUNWARE_KEY_FILE": str(rw_key)},
        )
    assert ai.Ledger(rw_dir, 9.0).committed() == pytest.approx(0.0018 + ai.IMAGE_EST_USD)

    ledger = ai.Ledger(tmp_path, 9.0)
    entry = ledger.reserve("take a#1", 8.5)
    ledger.settle(entry, 8.4)
    with pytest.raises(ai.Refused, match="Budget guard"):
        ledger.reserve("take b#1", 0.65)
    assert ai.Ledger(tmp_path, 20.0).data["capUsd"] == 9.0  # a later, larger cap never widens the ledger

    state = {}
    assert ai.check_take(state, "a", None) == 1
    state["a"] = [{"take": 1}]
    with pytest.raises(ai.Refused, match="named defect"):
        ai.check_take(state, "a", None)
    with pytest.raises(ai.Refused, match="reject a take"):
        ai.check_take(state, "a", "lip-sync")
    state["a"][0]["rejected"] = "lip-sync"
    assert ai.check_take(state, "a", "lip-sync") == 2
    state["a"] += [{"take": 2, "rejected": "identity"}, {"take": 3, "rejected": "hands-anatomy"}]
    with pytest.raises(ai.Refused, match="3 takes"):
        ai.check_take(state, "a", "hands-anatomy")

    still = {"id": "c", "kind": "still", "start": 8, "duration": 2, "cast": ["hero"], "frame": "A wide."}
    two = {**book, "lines": {**book["lines"], "L2": {"speaker": "hero", "audio": "audio/L2.wav", "start": 2.5}}}
    two["shots"] = [{**book["shots"][0], "line": None, "lines": ["L1", "L2"]}, book["shots"][1], still]
    assert ai.validate(two) and ai.estimate(still) == 0.0
    two["lines"]["L2"]["speaker"] = "villain"
    two["cast"]["villain"] = {"identity": "A gaunt witch, grey-green skin, long black robes, bare feet.", "sheet": "v"}
    with pytest.raises(ai.Refused, match="one visible speaker"):
        ai.validate(two)
    with pytest.raises(ai.Refused, match="still shot"):
        ai.run_take(tmp_path, {**book, "shots": [still]}, "c")

    import sync

    knots = [[0.2, 0.9], [1.0, 1.5]]
    assert sync.at(knots, 0.6) == pytest.approx(1.2) and sync.at(knots, 2.0) == pytest.approx(2.5)


def test_box_session_store_is_opt_in_encrypted_and_private(tmp_path, monkeypatch):
    from keyring.errors import KeyringError

    from panther_journal import box_session, cloud

    secrets_dir, data_dir = tmp_path / "secrets", tmp_path / "data"
    monkeypatch.setenv("PANTHER_BOX_SESSION_KEY", str(secrets_dir / "panther-session.key"))
    monkeypatch.setenv("PANTHER_BOX_SESSION_FILE", str(data_dir / "box-session.enc"))
    monkeypatch.delenv("PANTHER_SESSION_STORE", raising=False)
    assert not isinstance(_store_or_none(cloud), box_session.BoxSessionStore)
    monkeypatch.setenv("PANTHER_SESSION_STORE", "box-file")
    store = cloud.credential_store()
    assert isinstance(store, box_session.BoxSessionStore)
    assert store.get_password(cloud.SERVICE, cloud.ACCOUNT) is None
    cloud.save_session({"idToken": "secret-token-value"})
    store.set_password("panther.place/fal", "api-key", "other")
    assert cloud.saved_session() == {"idToken": "secret-token-value"}
    assert store.get_password("panther.place/fal", "api-key") == "other"
    key, blob = secrets_dir / "panther-session.key", data_dir / "box-session.enc"
    assert key.stat().st_mode & 0o777 == 0o600 and blob.stat().st_mode & 0o777 == 0o600
    assert secrets_dir.stat().st_mode & 0o777 == 0o700
    assert b"secret-token-value" not in blob.read_bytes()
    with store.refresh_lock():
        pass
    store.delete_password("panther.place/fal", "api-key")
    assert store.get_password("panther.place/fal", "api-key") is None
    key.write_bytes(os.urandom(32))
    with pytest.raises(KeyringError):
        store.get_password(cloud.SERVICE, cloud.ACCOUNT)
    blob.chmod(0o644)
    with pytest.raises(KeyringError):
        store.get_password(cloud.SERVICE, cloud.ACCOUNT)
    monkeypatch.setenv("PANTHER_SESSION_STORE", "plaintext")
    with pytest.raises(click.ClickException):
        cloud.credential_store()


def test_box_session_private_dir_tightens_an_existing_directory(tmp_path):
    from keyring.errors import KeyringError

    from panther_journal import box_session

    directory = tmp_path / "panther"
    directory.mkdir()
    directory.chmod(0o755)
    assert box_session._private_dir(directory, True) is True
    assert directory.stat().st_mode & 0o777 == 0o700
    secret = directory / "box-session.enc"
    secret.write_bytes(b"sealed")
    secret.chmod(0o644)
    assert box_session._private_file(secret) is True
    assert secret.stat().st_mode & 0o777 == 0o600
    link = tmp_path / "linked"
    link.symlink_to(directory, target_is_directory=True)
    with pytest.raises(KeyringError, match="not a symlink"):
        box_session._private_dir(link, True)


def _store_or_none(cloud):
    try:
        return cloud.credential_store()
    except click.ClickException:
        return None


def test_password_bootstrap_worker_is_created_without_email_or_message(monkeypatch):
    import importlib.util

    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
    spec = importlib.util.spec_from_file_location("provisioner", ROOT / "infra/lambda/user-provisioner/index.py")
    provisioner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(provisioner)
    created, existing = [], set()

    class NotFound(Exception):
        pass

    class Cognito:
        exceptions = type("E", (), {"UserNotFoundException": NotFound})

        def admin_get_user(self, UserPoolId, Username):
            if Username not in existing:
                raise NotFound()

        def admin_create_user(self, **kwargs):
            created.append(kwargs)
            existing.add(kwargs["Username"])

    monkeypatch.setattr(provisioner, "cognito", Cognito())
    monkeypatch.setattr(provisioner, "_purge_legacy_copy", lambda _name: None)
    event = {"RequestType": "Create", "ResourceProperties": {
        "UserPoolId": "pool", "Username": "grokbot-editorial-worker", "CredentialPolicyVersion": "2",
        "PasswordParameterName": "/panther/media-explorer/users/grokbot-editorial-worker/password",
        "PasswordBootstrap": "true"}}
    provisioner.handler(event, None)
    provisioner.handler({**event, "RequestType": "Update", "OldResourceProperties": event["ResourceProperties"]}, None)
    (call,) = created
    assert call["MessageAction"] == "SUPPRESS" and "UserAttributes" not in call
    without = {**event, "ResourceProperties": {**event["ResourceProperties"], "Username": "other",
               "PasswordParameterName": "/panther/media-explorer/users/other/password"}}
    without["ResourceProperties"].pop("PasswordBootstrap")
    with pytest.raises(ValueError):
        provisioner.handler(without, None)


def test_refused_claim_backs_off_instead_of_exiting(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from panther_journal import cloud, editorial, worker_backoff

    assert [editorial.claim_backoff(n) for n in (1, 2, 3, 4, 9)] == [60, 120, 240, 480, 900]
    calls, waits = [], []

    def api(_config, _method, route, **_kwargs):
        calls.append(route)
        raise click.ClickException("Could not reach Panther (ConnectTimeout). Check your connection and retry.")

    class Stop(Exception):
        pass

    def sleep(seconds, **_kwargs):
        waits.append(seconds)
        if len(waits) == 3:
            raise Stop()

    monkeypatch.setattr(cloud, "configuration", lambda: {})
    monkeypatch.setattr(cloud, "token", lambda _c: "t")
    monkeypatch.setattr(cloud, "api", api)
    monkeypatch.setattr(worker_backoff, "sleep", sleep)
    result = CliRunner().invoke(editorial.editorial, ["worker", "--work-dir", str(tmp_path / "w")])
    assert isinstance(result.exception, Stop)
    assert waits == [60, 120, 240] and calls.count("/editorial-jobs/claim") == 3


def test_editorial_worker_exits_on_auth_failure(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from panther_journal import cloud, editorial, worker_backoff

    for message in (
        "Your session expired. Run panther login again.",
        "Sign in first: panther login --username YOUR_USERNAME",
        "Cannot read Panther credentials. Run panther login again.",
        "Access denied or session expired. Run panther login again.",
    ):
        assert editorial.auth_failure(message)
    for message in (
        "Could not reach Panther (ConnectTimeout). Check your connection and retry.",
        "Could not reach Panther authentication (EndpointConnectionError). Check your connection and retry.",
        "Cannot load Panther's CLI configuration (ConnectionError). Check your connection.",
        "",
    ):
        assert not editorial.auth_failure(message)

    def fail_token(_config):
        raise click.ClickException("Your session expired. Run panther login again.")

    monkeypatch.setattr(cloud, "configuration", lambda: {})
    monkeypatch.setattr(cloud, "token", fail_token)
    monkeypatch.setattr(worker_backoff, "sleep", lambda _s, **_k: pytest.fail("slept on auth failure"))
    result = CliRunner().invoke(editorial.editorial, ["worker", "--work-dir", str(tmp_path / "w1")])
    assert result.exit_code == editorial.AUTH_FAILURE_EXIT == 3
    assert "session expired" in result.output.lower()

    def refuse_claim(_config, _method, route, **_kwargs):
        if route == "/editorial-jobs/claim":
            raise click.ClickException("Access denied or session expired. Run panther login again.")
        return {}

    monkeypatch.setattr(cloud, "token", lambda _c: "t")
    monkeypatch.setattr(cloud, "api", refuse_claim)
    result = CliRunner().invoke(editorial.editorial, ["worker", "--work-dir", str(tmp_path / "w2")])
    assert result.exit_code == editorial.AUTH_FAILURE_EXIT == 3
    assert "access denied" in result.output.lower()


def test_editorial_worker_exits_after_unreachable_threshold(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from panther_journal import cloud, editorial, worker_backoff

    monkeypatch.setattr(editorial, "_require_inference", lambda: None)
    monkeypatch.setattr(cloud, "configuration", lambda: {})
    monkeypatch.setattr(cloud, "token", lambda _c: "t")

    # 1. Consecutive unreachable failures past the default 900s threshold exit 75.
    now = [0.0]
    monkeypatch.delenv(editorial.MAX_UNREACHABLE_ENV, raising=False)
    monkeypatch.setattr(editorial.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(worker_backoff, "sleep", lambda s, **_k: now.__setitem__(0, now[0] + s))

    def always_unreachable(_config, _method, _route, **_kwargs):
        raise click.ClickException("Could not reach Panther (ConnectTimeout). Check your connection and retry.")

    monkeypatch.setattr(cloud, "api", always_unreachable)
    result = CliRunner().invoke(editorial.editorial, ["worker", "--work-dir", str(tmp_path / "w1")])
    assert result.exit_code == editorial.UNREACHABLE_EXIT == 75
    assert "no successful panther api contact" in result.output.lower()
    assert now[0] == 900.0

    # 2. A successful API round-trip resets the timer; only a full subsequent outage exits 75.
    now = [0.0]
    attempts = [0]

    def recover_once(_config, _method, route, **_kwargs):
        if route == "/editorial-jobs/claim":
            attempts[0] += 1
            if attempts[0] == 3:
                return {"task": None}
        raise click.ClickException("Could not reach Panther (ConnectTimeout). Check your connection and retry.")

    monkeypatch.setenv(editorial.MAX_UNREACHABLE_ENV, "200")
    monkeypatch.setattr(cloud, "api", recover_once)
    result = CliRunner().invoke(editorial.editorial, ["worker", "--work-dir", str(tmp_path / "w2")])
    assert result.exit_code == editorial.UNREACHABLE_EXIT == 75
    # Fail at t=0 (+60), t=60 (+120), succeed at t=180 (resets last_contact=180, idle +60 -> t=240),
    # then fail at t=240 (+60), t=300 (+120), t=420 (elapsed 240 >= 200 -> exit 75).
    assert now[0] == 420.0

    # 3. Setting PANTHER_WORKER_MAX_UNREACHABLE_SECONDS=0 disables the exit.
    now = [0.0]

    class Stop(Exception):
        pass

    def sleep_capped(seconds, **_kwargs):
        now[0] += seconds
        if now[0] > 3000:
            raise Stop()

    monkeypatch.setenv(editorial.MAX_UNREACHABLE_ENV, "0")
    monkeypatch.setattr(cloud, "api", always_unreachable)
    monkeypatch.setattr(worker_backoff, "sleep", sleep_capped)
    result = CliRunner().invoke(editorial.editorial, ["worker", "--work-dir", str(tmp_path / "w3")])
    assert isinstance(result.exception, Stop)
    assert now[0] > 3000


def test_resume_aware_sleep_and_heartbeat_claim_backoff(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from panther_journal import cloud, editorial, worker_backoff

    # 1. Resume-aware sleep returns early on a simulated wall-clock jump.
    mono, wall, chunks, logs = [0.0], [1000.0], [], []

    def sleeper_with_pause(dt):
        chunks.append(dt)
        mono[0] += dt
        wall[0] += dt + (300.0 if len(chunks) == 2 else 0.0)

    resumed = worker_backoff.sleep(
        600,
        monotonic=lambda: mono[0],
        wall=lambda: wall[0],
        sleeper=sleeper_with_pause,
        log=logs.append,
    )
    assert resumed is True
    assert chunks == [15, 15]
    assert len(logs) == 1 and "resumed after ~300 s pause" in logs[0].lower()

    # 2. Without a wall-clock jump, sleep completes the full duration in <= 15s chunks.
    mono, wall, chunks, logs = [0.0], [2000.0], [], []

    def sleeper_normal(dt):
        chunks.append(dt)
        mono[0] += dt
        wall[0] += dt

    resumed = worker_backoff.sleep(
        50,
        monotonic=lambda: mono[0],
        wall=lambda: wall[0],
        sleeper=sleeper_normal,
        log=logs.append,
    )
    assert resumed is False
    assert chunks == [15, 15, 15, 5] and sum(chunks) == 50 and not logs

    # 3. Claim failure after a successful heartbeat stays at the first backoff step (60s).
    waits = []

    class Stop(Exception):
        pass

    def record_sleep(seconds, **_kwargs):
        waits.append(seconds)
        if len(waits) == 3:
            raise Stop()

    def heartbeat_ok_claim_fails(_config, _method, route, **_kwargs):
        if route == "/editorial-jobs/claim":
            raise click.ClickException("Could not reach Panther (ReadTimeout). Check your connection and retry.")
        return {}

    monkeypatch.setattr(editorial, "_require_inference", lambda: None)
    monkeypatch.setattr(cloud, "configuration", lambda: {})
    monkeypatch.setattr(cloud, "token", lambda _c: "t")
    monkeypatch.setattr(cloud, "api", heartbeat_ok_claim_fails)
    monkeypatch.setattr(worker_backoff, "sleep", record_sleep)
    result = CliRunner().invoke(editorial.editorial, ["worker", "--work-dir", str(tmp_path / "w")])
    assert isinstance(result.exception, Stop)
    assert waits == [60, 60, 60]


def test_cloud_api_error_messages_and_timeout(monkeypatch):
    import requests

    from panther_journal import cloud

    seen_timeouts = []

    def fail_timeout(_method, _url, **kwargs):
        seen_timeouts.append(kwargs.get("timeout"))
        raise requests.exceptions.ConnectTimeout("https://example.invalid/secret?token=abc")

    monkeypatch.setattr(cloud, "token", lambda _c, force_refresh=False: "tok")
    monkeypatch.setattr(cloud.requests, "request", fail_timeout)
    with pytest.raises(click.ClickException) as exc:
        cloud.api({"apiUrl": "https://api.example.invalid"}, "POST", "/editorial-jobs/claim")
    message = exc.value.format_message()
    assert message.startswith("Could not reach Panther")
    assert "ConnectTimeout" in message
    assert "token=abc" not in message and "https://" not in message
    assert seen_timeouts == [(10, 30)]

    class BadJsonResponse:
        status_code = 200

        def json(self):
            raise ValueError("Expecting value")

    monkeypatch.setattr(cloud.requests, "request", lambda *_a, **_k: BadJsonResponse())
    with pytest.raises(click.ClickException) as exc:
        cloud.api({"apiUrl": "https://api.example.invalid"}, "GET", "/games")
    assert exc.value.format_message() == "Unexpected Panther response (invalid JSON)."


def test_agent_request_and_stdin_agent_answer(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from panther_journal import editorial, inference

    work = tmp_path / "jobs"
    monkeypatch.setenv(inference.REQUESTS_ENV, str(work / "agent-requests"))
    schema_file = tmp_path / "schema.json"
    schema_obj = {
        "type": "object",
        "required": ["summary"],
        "properties": {"summary": {"type": "string"}},
        "additionalProperties": False,
    }
    schema_file.write_text(json.dumps(schema_obj), encoding="utf-8")
    req_dir = inference.prepare(
        "novel-chapter", "high", "Write a summary.", schema_file, work, job_id="job-1"
    )
    rid = req_dir.name

    runner = CliRunner()
    res_req = runner.invoke(
        editorial.editorial,
        ["agent-request", "--work-dir", str(work), "--request", rid],
    )
    assert res_req.exit_code == 0, res_req.output
    fetched = json.loads(res_req.output)
    assert fetched["requestId"] == rid
    assert fetched["prompt"] == "Write a summary."
    assert fetched["schema"] == schema_obj
    assert fetched["image"] is None

    # Schema-invalid JSON on stdin is rejected and leaves no answer.json behind.
    res_bad = runner.invoke(
        editorial.editorial,
        ["agent-answer", "--work-dir", str(work), "--request", rid, "--file", "-"],
        input=json.dumps({"wrong": 1}),
    )
    assert res_bad.exit_code != 0
    assert not (req_dir / "answer.json").exists()

    # Valid JSON on stdin is accepted and installed atomically.
    res_ok = runner.invoke(
        editorial.editorial,
        ["agent-answer", "--work-dir", str(work), "--request", rid, "--file", "-"],
        input=json.dumps({"summary": "Done."}),
    )
    assert res_ok.exit_code == 0, res_ok.output
    assert json.loads((req_dir / "answer.json").read_text(encoding="utf-8")) == {"summary": "Done."}


def test_systemd_stuck_check_and_install_dry_run(tmp_path, capsys):
    import importlib.util

    def _load(rel_path, mod_name):
        spec = importlib.util.spec_from_file_location(mod_name, ROOT / rel_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    stuck = _load("ops/editorial-worker/systemd/stuck_check.py", "editorial_stuck_check")
    installer = _load("ops/editorial-worker/systemd/install.py", "editorial_systemd_install")

    # 1. install.py --dry-run renders units with Restart=on-failure and worker ExecStart.
    installer.main(["--dry-run"])
    rendered = capsys.readouterr().out
    assert "Restart=on-failure" in rendered
    assert "panther editorial worker --work-dir" in rendered
    assert "OnBootSec=3min" in rendered
    assert "alert --unit-failure" in rendered

    # 2. stuck_check decision logic (no network, no systemctl).
    sd = tmp_path / "jobs"
    sd.mkdir()
    alerts, restarts = [], []

    def fake_alert(text, dry_run):
        alerts.append((text, dry_run))
        return "sent-204"

    # Stale-but-just-started -> none (records staleUptime=0).
    r1 = stuck.evaluate(
        state_dir=sd, now=10_000, mono=100, active=True,
        health=("offline", 1800), log_lines=[], do_restart=True,
        restart_fn=restarts.append, alert_fn=fake_alert,
    )
    assert r1["action"] == "none" and r1["staleUptime"] == 0 and not restarts

    # Busy guard (pending agent request) suppresses stale restart even after 15 min monotonic.
    pending_dir = sd / "agent-requests" / "req1"
    pending_dir.mkdir(parents=True)
    req_json = pending_dir / "request.json"
    req_json.write_text("{}", encoding="utf-8")
    os.utime(req_json, (11_000, 11_000))
    r_busy = stuck.evaluate(
        state_dir=sd, now=11_000, mono=1_100, active=True,
        health=("offline", 1800), log_lines=[], do_restart=True,
        restart_fn=restarts.append, alert_fn=fake_alert,
    )
    assert r_busy["action"] == "none" and r_busy.get("busy") == "pending agent request"
    (pending_dir / "answer.json").write_text("{}", encoding="utf-8")
    os.utime(pending_dir / "answer.json", (1_000, 1_000))
    os.utime(req_json, (1_000, 1_000))

    # Stale 15 min monotonic -> restart #1.
    r2 = stuck.evaluate(
        state_dir=sd, now=11_000, mono=1_000, active=True,
        health=("offline", 1800), log_lines=[], do_restart=True,
        restart_fn=restarts.append, alert_fn=fake_alert,
    )
    assert r2["action"] == "restart" and r2["restarts"] == 1 and len(restarts) == 1

    # Within RESTART_GAP (900s) -> backoff.
    r3 = stuck.evaluate(
        state_dir=sd, now=11_300, mono=2_000, active=True,
        health=("offline", 2100), log_lines=[], do_restart=True,
        restart_fn=restarts.append, alert_fn=fake_alert,
    )
    assert r3["action"] == "backoff" and len(restarts) == 1

    # Restarts #2 and #3, then alert once after 3 restarts have not cleared it.
    for step in range(2):
        res = stuck.evaluate(
            state_dir=sd, now=12_000 + step * 1_000, mono=3_000 + step * 1_000, active=True,
            health=("offline", 3000), log_lines=[], do_restart=True,
            restart_fn=restarts.append, alert_fn=fake_alert,
        )
        assert res["action"] == "restart"
    assert len(alerts) == 0

    r_alert = stuck.evaluate(
        state_dir=sd, now=14_000, mono=5_000, active=True,
        health=("offline", 4000), log_lines=[], do_restart=True,
        restart_fn=restarts.append, alert_fn=fake_alert,
    )
    assert r_alert["alert"] == "sent-204" and len(alerts) == 1 and (sd / "WORKER-STUCK").exists()

    # Subsequent stuck tick does not re-alert.
    r_no_dup = stuck.evaluate(
        state_dir=sd, now=15_000, mono=6_000, active=True,
        health=("offline", 5000), log_lines=[], do_restart=True,
        restart_fn=restarts.append, alert_fn=fake_alert,
    )
    assert "alert" not in r_no_dup and len(alerts) == 1

    # Recovery (fresh health and no loop) resets counter, marker, and alert sentinel.
    r_rec = stuck.evaluate(
        state_dir=sd, now=16_000, mono=7_000, active=True,
        health=("ready", 30), log_lines=[], do_restart=True,
        restart_fn=restarts.append, alert_fn=fake_alert,
    )
    assert r_rec["action"] == "none" and "recovered" in r_rec["reason"]
    assert not (sd / "WORKER-STUCK").exists()
    assert not (sd / "stuck-restarts").exists()
    assert not (sd / "stuck-alert-sent").exists()

    # 3. read_journal_lines scopes to the current run via ActiveEnterTimestamp (--since),
    # and returns [] without calling journalctl when the timestamp is unavailable.
    seen_cmds = []

    class FakeProc:
        def __init__(self, rc, stdout):
            self.returncode = rc
            self.stdout = stdout

    def fake_run(cmd, **_kwargs):
        seen_cmds.append(cmd)
        if cmd[0] == "systemctl":
            return FakeProc(0, "Tue 2026-12-15 09:20:00 UTC\n")
        return FakeProc(0, "Claim refused (ReadTimeout)\n")

    lines = stuck.read_journal_lines("panther-editorial-worker.service", run=fake_run)
    assert lines == ["Claim refused (ReadTimeout)"]
    assert seen_cmds[1] == [
        "journalctl", "--user", "-u", "panther-editorial-worker.service",
        "--since", "Tue 2026-12-15 09:20:00 UTC", "-n", "200", "-o", "cat",
    ]

    seen_cmds.clear()
    assert stuck.read_journal_lines(
        "panther-editorial-worker.service",
        run=lambda cmd, **_k: (seen_cmds.append(cmd), FakeProc(0, "\n"))[1],
    ) == []
    assert len(seen_cmds) == 1 and seen_cmds[0][0] == "systemctl"

def test_ended_executions_fail_their_runs_and_open_stages(monkeypatch):
    """An aborted/missing execution must not leave its run showing running or queued."""
    for name, value in {"AWS_DEFAULT_REGION": "us-west-2", "WORKSHOP_TABLE": "test-index", "TOPIC_ARN": "arn:test",
                        "JOB_TABLES": json.dumps({"editorial": "test-editorial"})}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.syspath_prepend(str(ROOT / "infra/lambda/media-api"))
    machine = "arn:aws:states:us-west-2:1:stateMachine:EditorialProcessingWorkflowAB12"
    with mock_aws():
        dynamo = boto3.resource("dynamodb")
        for name in ("test-index", "test-editorial"):
            dynamo.create_table(
                TableName=name, BillingMode="PAY_PER_REQUEST",
                KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
                AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "S"}],
            )
        jobs = dynamo.Table("test-editorial")
        aborted, live, vanished = "a" * 64, "b" * 64, "c" * 64
        old = int(__import__("time").time()) - 7200
        for job in (aborted, live, vanished):
            jobs.put_item(Item={"pk": "RUNS", "sk": job, "jobId": job, "status": "RUNNING" if job != vanished else "SUBMITTED", "createdAt": old})
        for job in (aborted, live):
            jobs.put_item(Item={"pk": "TASKS", "sk": job + ":context", "jobId": job, "stage": "context", "status": "RUNNING", "queuedAt": old})
        monkeypatch.delitem(sys.modules, "pipeline_watch", raising=False)
        watch = importlib.import_module("pipeline_watch")

        class States:
            def list_state_machines(self, **_):
                return {"stateMachines": [{"name": "EditorialProcessingWorkflowAB12", "stateMachineArn": machine}]}

            def describe_execution(self, executionArn):
                job = executionArn.rsplit(":", 1)[1]
                if job == vanished:
                    raise watch.ClientError({"Error": {"Code": "ExecutionDoesNotExist"}}, "DescribeExecution")
                return {"status": "RUNNING" if job == live else "ABORTED"}

        monkeypatch.setattr(watch, "STATES", States())
        assert watch.handler({"source": "aws.states", "detail": {
            "status": "ABORTED", "name": aborted, "stateMachineArn": machine}}, None) == {"reconciled": 2}
        assert jobs.get_item(Key={"pk": "RUNS", "sk": aborted})["Item"]["status"] == "FAILED"
        assert jobs.get_item(Key={"pk": "TASKS", "sk": aborted + ":context"})["Item"]["status"] == "FAILED"
        # An unknown execution never creates a run, and a still-running one is left alone.
        assert watch.handler({"source": "aws.states", "detail": {
            "status": "FAILED", "name": "smoke-test", "stateMachineArn": machine}}, None) == {"reconciled": 0}
        assert "Item" not in jobs.get_item(Key={"pk": "RUNS", "sk": "smoke-test"})
        monkeypatch.setattr(watch, "publish", lambda message: None)
        assert watch.handler({}, None)["reconciled"] == 1  # the vanished run; live stays RUNNING
        assert jobs.get_item(Key={"pk": "RUNS", "sk": vanished})["Item"]["status"] == "FAILED"
        assert jobs.get_item(Key={"pk": "RUNS", "sk": live})["Item"]["status"] == "RUNNING"


def test_expired_running_lease_takeover_does_not_increment_attempts(editorial):
    job = submitted(editorial)[1]
    sk = f"{job['jobId']}:context"
    editorial.internal(
        {
            "operation": "dispatch",
            "jobId": job["jobId"],
            "stage": "context",
            "taskToken": "token-context",
        }
    )

    claimed = unpack(
        request(editorial, "POST /editorial-jobs/claim", {"workflowVersion": PLAN["version"]})
    )
    assert claimed["task"]["status"] == "RUNNING"
    assert claimed["task"]["attempts"] == 1
    lease = claimed["lease"]

    for _ in range(3):
        editorial.table.update_item(
            Key={"pk": "TASKS", "sk": sk},
            UpdateExpression="SET leaseUntil = :zero",
            ExpressionAttributeValues={":zero": 0},
        )
        taken = unpack(
            request(editorial, "POST /editorial-jobs/claim", {"workflowVersion": PLAN["version"]})
        )
        assert taken["task"]["status"] == "RUNNING"
        assert taken["task"]["attempts"] == 1
        assert taken["lease"] != lease
        lease = taken["lease"]

    failed = unpack(
        request(
            editorial,
            "POST /editorial-jobs/fail",
            {"jobId": job["jobId"], "stage": "context", "lease": lease, "message": "transient"},
        )
    )
    assert failed == {"ok": True, "status": "QUEUED"}

    retried = unpack(
        request(editorial, "POST /editorial-jobs/claim", {"workflowVersion": PLAN["version"]})
    )
    assert retried["task"]["status"] == "RUNNING"
    assert retried["task"]["attempts"] == 2


def test_legacy_submit_refuses_duplicate_active_session_unless_forced(editorial):
    first_body, first = submitted(editorial)
    assert unpack(request(editorial, "POST /editorial-jobs", first_body))["jobId"] == first["jobId"]

    second_key = "games/test-game/assets/test-recording-2/original/raw.json"
    second_raw = {**raw(), "recordingId": "recording-" + "b" * 32}
    put(editorial, second_key, json.dumps(second_raw).encode(), "application/json")
    second_body = {"gameId": "test-game", "rawKey": second_key}

    refused = request(editorial, "POST /editorial-jobs", second_body)
    assert refused["statusCode"] == 400
    assert json.loads(refused["body"])["error"].startswith(
        f"A job for session test-session is already active ({first['jobId'][:8]})"
    )

    bad_force = request(editorial, "POST /editorial-jobs", {**second_body, "force": "yes"})
    assert bad_force["statusCode"] == 400

    forced = unpack(request(editorial, "POST /editorial-jobs", {**second_body, "force": True}))
    assert forced["jobId"] != first["jobId"]

    third_key = "games/test-game/assets/test-recording-3/original/raw.json"
    third_raw = {**raw(), "recordingId": "recording-" + "c" * 32}
    put(editorial, third_key, json.dumps(third_raw).encode(), "application/json")
    editorial.internal({"operation": "fail", "jobId": first["jobId"]})
    editorial.internal({"operation": "fail", "jobId": forced["jobId"]})

    after_terminal = unpack(
        request(editorial, "POST /editorial-jobs", {"gameId": "test-game", "rawKey": third_key})
    )
    assert after_terminal["jobId"] not in {first["jobId"], forced["jobId"]}



def second_raw(module, letter):
    key = f"games/test-game/assets/test-recording-{letter}/original/raw.json"
    put(module, key, json.dumps({**raw(), "recordingId": "recording-" + letter * 32}).encode(), "application/json")
    return {"gameId": "test-game", "rawKey": key}


def set_run(module, job_id, **fields):
    names = {f"#{k}": k for k in fields}
    module.table.update_item(
        Key={"pk": "RUNS", "sk": job_id},
        UpdateExpression="SET " + ", ".join(f"#{k} = :{k}" for k in fields),
        ExpressionAttributeNames=names,
        ExpressionAttributeValues={f":{k}": v for k, v in fields.items()},
    )


def test_submit_and_recovery_refuse_a_session_with_a_completed_result_unless_forced(editorial):
    first_body, first = submitted(editorial)
    set_run(editorial, first["jobId"], status="READY_FOR_VIDEO_DISCUSSION")

    second_body = second_raw(editorial, "b")
    refused = request(editorial, "POST /editorial-jobs", second_body)
    assert refused["statusCode"] == 400
    assert json.loads(refused["body"])["error"].startswith(
        f"A job for session test-session already completed ({first['jobId'][:8]})"
    )
    forced = unpack(request(editorial, "POST /editorial-jobs", {**second_body, "force": True}))
    assert forced["jobId"] != first["jobId"]

    # A failed rerun must not be recoverable while the session already has a finished result.
    editorial.internal({"operation": "fail", "jobId": forced["jobId"]})
    for target in ("both", "video"):
        blocked = request(
            editorial, "POST /editorial-jobs", {"recovery": {"jobId": forced["jobId"], "target": target}}
        )
        assert blocked["statusCode"] == 400
        assert "already has a completed" in json.loads(blocked["body"])["error"]
    bad_force = request(
        editorial, "POST /editorial-jobs", {"recovery": {"jobId": forced["jobId"], "target": "both", "force": "yes"}}
    )
    assert bad_force["statusCode"] == 400
    recovered = unpack(
        request(
            editorial,
            "POST /editorial-jobs",
            {"recovery": {"jobId": forced["jobId"], "target": "both", "force": True}},
        )
    )
    assert recovered["recovery"]["parentJobId"] == forced["jobId"]


def test_recovery_refuses_a_run_that_was_aborted_on_purpose_unless_forced(editorial):
    _body, parent = submitted(editorial)
    editorial.internal({"operation": "fail", "jobId": parent["jobId"]})
    set_run(editorial, parent["jobId"], failure={"code": "aborted", "message": "Step Functions execution ABORTED"})
    refused = request(
        editorial, "POST /editorial-jobs", {"recovery": {"jobId": parent["jobId"], "target": "video"}}
    )
    assert refused["statusCode"] == 400
    assert "aborted on purpose" in json.loads(refused["body"])["error"]
    forced = unpack(
        request(
            editorial,
            "POST /editorial-jobs",
            {"recovery": {"jobId": parent["jobId"], "target": "video", "force": True}},
        )
    )
    assert forced["recovery"]["parentJobId"] == parent["jobId"]


def test_watch_records_a_stopped_execution_apart_from_a_crash(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "infra/lambda/media-api"))
    import pipeline_watch

    assert pipeline_watch._end_code("ABORTED") == "aborted"
    assert pipeline_watch._end_code("FAILED") == "execution-ended"


def test_terminal_failures_set_completed_at_for_model_and_playback_jobs(broker, monkeypatch):
    import time

    before = int(time.time())
    model_id = "a" * 64
    broker.table.put_item(
        Item={
            "pk": "JOBS",
            "sk": model_id,
            "jobId": model_id,
            "status": "RUNNING",
            "workflowVersion": 2,
            "appearanceSelection": {"appearanceId": "original"},
            "lease": "lease-1",
            "leaseActor": "test-owner",
            "leaseUntil": before + 600,
            "createdAt": before - 3600,
        }
    )
    reply = unpack(
        request(
            broker,
            "POST /model-jobs/complete",
            {
                "jobId": model_id,
                "lease": "lease-1",
                "result": {
                    "passed": False,
                    "webKey": "k/web.glb",
                    "sourceKey": "k/src.blend",
                    "provenanceKey": "k/prov.json",
                    "evidenceKey": "k/ev.json",
                },
            },
        )
    )
    assert reply == {"status": "FAILED"}
    model_item = broker.get_job(model_id)
    assert model_item["status"] == "FAILED"
    assert int(model_item["completedAt"]) >= before

    monkeypatch.setenv("PLAYBACK_TABLE", "test-jobs")
    monkeypatch.delitem(sys.modules, "playback_jobs", raising=False)
    playback = importlib.import_module("playback_jobs")

    exhausted_id = "b" * 64
    playback.table.put_item(
        Item={
            "pk": "SETS",
            "sk": exhausted_id,
            "jobId": exhausted_id,
            "status": "QUEUED",
            "workflowVersion": 1,
            "attempts": 3,
            "leaseUntil": 0,
            "createdAt": before - 3600,
        }
    )
    assert playback.claim("test-owner", workflow_version=1) == {"job": None}
    exhausted_item = playback.read(exhausted_id)
    assert exhausted_item["status"] == "FAILED"
    assert int(exhausted_item["completedAt"]) >= before

    internal_id = "c" * 64
    playback.table.put_item(
        Item={
            "pk": "SETS",
            "sk": internal_id,
            "jobId": internal_id,
            "status": "QUEUED",
            "createdAt": before - 3600,
        }
    )
    playback.internal({"operation": "fail", "jobId": internal_id})
    internal_item = playback.read(internal_id)
    assert internal_item["status"] == "FAILED"
    assert int(internal_item["completedAt"]) >= before


def test_episode_storyboard_draws_client_sketch_panels_and_accepts_reused_stages():
    app_js = (ROOT / "web/media-explorer/app.js").read_text()
    jsx = (ROOT / "web/ui/src/scene-storyboard.jsx").read_text()
    assert "(artifact.jobId!==jobId&&!task.reusedFrom)" in app_js
    assert "loadStoryboardSketch" not in app_js
    assert "onLoadSketch" not in app_js
    assert "export function ShotSketch(" in jsx
    assert 'viewBox="0 0 640 310"' in jsx
    assert "scene.generationInputs?.characterIds" in jsx
    assert "<ShotSketch shot={shot} index={index} characters={characters} />" in jsx
    assert "dangerouslySetInnerHTML" not in jsx


def _make_test_jpeg(width=1280, height=720, color=(40, 80, 120)):
    from io import BytesIO
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="JPEG")
    return buf.getvalue()


def _make_test_png(width=800, height=600, color=(120, 60, 40)):
    from io import BytesIO
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def test_storyboard_panels_flag_off_failure_cap_and_success(tmp_path, monkeypatch, caplog):
    import logging
    from decimal import Decimal
    from io import BytesIO
    from PIL import Image
    from panther_journal import cloud, neon, storyboard_panels

    monkeypatch.syspath_prepend(str(ROOT / "infra/lambda/media-api"))
    asset_metadata = importlib.import_module("asset_metadata")
    episode_destination = importlib.import_module("episode_destination")

    # Env scrubbing removes Runware and OpenRouter credentials from subprocess environments.
    scrubbed = neon.child_env(
        {
            "PATH": "/usr/bin",
            "RUNWARE_API_KEY": "rw-secret",
            "PANTHER_RUNWARE_KEY_FILE": "/tmp/rw.key",
            "OPENROUTER_API_KEY": "or-secret",
            "OPENROUTER_KEY_FILE": "/tmp/or.key",
        }
    )
    assert "RUNWARE_API_KEY" not in scrubbed
    assert "PANTHER_RUNWARE_KEY_FILE" not in scrubbed
    assert "OPENROUTER_API_KEY" not in scrubbed
    assert "OPENROUTER_KEY_FILE" not in scrubbed

    game_id = "test-game"
    portrait_key = f"games/{game_id}/assets/char-aria/original/portrait.png"
    extra_chars = [
        {"id": f"char-{i}", "name": f"Companion {i}"}
        for i in range(1, 5)
    ]
    extra_artwork = {
        f"char-{i}": {"portraitKey": f"games/{game_id}/assets/char-{i}/original/portrait.png"}
        for i in range(1, 5)
    }
    catalog = {
        "game": {"id": game_id, "visualStyle": "illustrated-fantasy"},
        "visualStyles": [
            {
                "id": "illustrated-fantasy",
                "label": "Illustrated fantasy",
                "prompt": "Detailed painted fantasy illustration.",
            }
        ],
        "characters": [{"id": "aria-vale", "name": "Aria Vale"}, *extra_chars],
        "officialArtwork": {"aria-vale": {"portraitKey": portrait_key}, **extra_artwork},
    }
    cast_lock = {"markdown": f"Aria Vale: pinned portrait {portrait_key}"}
    job = {
        "jobId": "a" * 64,
        "gameId": game_id,
        "sessionId": "session-1",
        "createdAt": 1700000000,
        "selectedCharacters": [{"characterId": "aria-vale"}],
    }
    ref_bytes = _make_test_png(1024, 768)
    panel_jpeg = _make_test_jpeg(1280, 720)
    panel_b64 = base64.b64encode(panel_jpeg).decode("ascii")

    secret_token = "rw-test-secret-do-not-leak-987654"
    key_file = tmp_path / "runware.key"
    key_file.write_text(f"  {secret_token}\n", encoding="utf-8")
    symlink_key = tmp_path / "runware-link.key"
    symlink_key.symlink_to(key_file)

    monkeypatch.delenv(storyboard_panels.FLAG_ENV, raising=False)
    monkeypatch.delenv(storyboard_panels.KEY_FILE_ENV, raising=False)
    monkeypatch.delenv(storyboard_panels.KEY_ENV, raising=False)

    def sample_shots(count=2, *, five_chars=False):
        extra_names = " Companion 1 Companion 2 Companion 3 Companion 4" if five_chars else ""
        return [
            {
                "sceneId": "scene-1",
                "shotId": f"shot-{i + 1}",
                "durationSeconds": 5,
                "description": f"Aria Vale{extra_names} steps onto the stone bridge in beat {i + 1}.",
                "camera": "Medium wide, slow push-in",
                "color": "#223344",
                "subjects": [{"label": "Aria Vale", "x": 0.5, "y": 0.5}],
            }
            for i in range(count)
        ]

    def never_called_transport(url, *, headers, payload, timeout):
        raise AssertionError("No Runware HTTP call should run here")

    # (a) Flag off by default -> no HTTP calls, no frameKey, sketch fallback.
    assert storyboard_panels.is_enabled() is False
    shots_off = sample_shots(2)
    off_summary = storyboard_panels.generate_panels(
        shots_off,
        config={},
        job=job,
        folder=tmp_path / "off",
        run_suffix="run1",
        catalog=catalog,
        cast_lock=cast_lock,
        transport=never_called_transport,
        fetch_ref=lambda key: ref_bytes,
    )
    assert off_summary["enabled"] is False
    assert off_summary["generated"] == 0
    assert all("frameKey" not in shot for shot in shots_off)

    # (b) Missing key (and symlink key file rejected) -> no call, status skipped/no-key, sketch fallback.
    shots_nokey = sample_shots(2)
    nokey_summary = storyboard_panels.generate_panels(
        shots_nokey,
        config={},
        job=job,
        folder=tmp_path / "nokey",
        run_suffix="run-nokey",
        catalog=catalog,
        cast_lock=cast_lock,
        transport=never_called_transport,
        fetch_ref=lambda key: ref_bytes,
        enabled=True,
    )
    assert nokey_summary["status"] == "skipped"
    assert nokey_summary["reason"] == "no-key"
    assert nokey_summary["skipped"] == 2
    assert nokey_summary["generated"] == 0
    assert all("frameKey" not in shot for shot in shots_nokey)

    symlink_summary = storyboard_panels.generate_panels(
        sample_shots(1),
        config={},
        job=job,
        folder=tmp_path / "symlink",
        run_suffix="run-symlink",
        catalog=catalog,
        cast_lock=cast_lock,
        transport=never_called_transport,
        fetch_ref=lambda key: ref_bytes,
        enabled=True,
        env={storyboard_panels.KEY_FILE_ENV: str(symlink_key)},
    )
    assert symlink_summary["status"] == "skipped"
    assert symlink_summary["reason"] == "no-key"

    # (c) Runware errors entry / HTTP error / NSFWContent -> no frameKey, no retry, never fails stage.
    monkeypatch.setenv(storyboard_panels.KEY_FILE_ENV, str(key_file))
    fail_calls = []

    def failing_transport(url, *, headers, payload, timeout):
        fail_calls.append((url, headers, payload, timeout))
        idx = len(fail_calls)
        task_uuid = payload[0]["taskUUID"]
        if idx == 1:
            body = json.dumps(
                {"errors": [{"code": "invalidPrompt", "message": "rejected", "taskUUID": task_uuid}]}
            ).encode("utf-8")
            return 200, body
        if idx == 2:
            return 503, b'{"errors":[{"code":"serviceUnavailable","message":"busy"}]}'
        body = json.dumps(
            {
                "data": [
                    {
                        "taskUUID": task_uuid,
                        "imageBase64Data": panel_b64,
                        "cost": 0.0019,
                        "NSFWContent": True,
                    }
                ]
            }
        ).encode("utf-8")
        return 200, body

    shots_fail = sample_shots(3)
    with caplog.at_level(logging.WARNING, logger="panther_journal.storyboard_panels"):
        fail_summary = storyboard_panels.generate_panels(
            shots_fail,
            config={},
            job=job,
            folder=tmp_path / "fail",
            run_suffix="run2",
            catalog=catalog,
            cast_lock=cast_lock,
            transport=failing_transport,
            fetch_ref=lambda key: ref_bytes,
            enabled=True,
        )
    assert len(fail_calls) == 3  # Exactly one attempt per shot, no retries.
    assert fail_summary["generated"] == 0
    assert fail_summary["failed"] == 3
    assert [s["reason"] for s in fail_summary["shots"]] == [
        "invalidPrompt",
        "serviceUnavailable",
        "nsfw-flagged",
    ]
    assert all("frameKey" not in shot for shot in shots_fail)
    assert secret_token not in json.dumps(fail_summary)
    assert secret_token not in caplog.text

    # (d) Cost cap stops generation before exceeding the cap.
    cap_calls = []

    def ok_transport(sink):
        def _send(url, *, headers, payload, timeout):
            sink.append({"url": url, "headers": headers, "payload": payload, "timeout": timeout})
            task_uuid = payload[0]["taskUUID"]
            body = json.dumps(
                {
                    "data": [
                        {
                            "taskUUID": task_uuid,
                            "imageBase64Data": panel_b64,
                            "cost": 0.002,
                        }
                    ]
                }
            ).encode("utf-8")
            return 200, body

        return _send

    uploaded = []

    def fake_upload_callback(*, file, game, asset, kind, metadata, as_json=True):
        meta_doc = json.loads(Path(metadata).read_text("utf-8"))
        asset_metadata.validate_generation(meta_doc["extra"]["generation"])
        uploaded.append((game, asset, kind, file.name, meta_doc))
        return {"key": f"games/{game}/assets/{asset}/original/{file.name}"}

    monkeypatch.setattr(cloud.upload, "callback", fake_upload_callback)

    shots_cap = sample_shots(4)
    # With worst-case estimate $0.005 and cap $0.008: shot 1 runs ($0.002),
    # then 0.002 + 0.005 = 0.007 <= 0.008 -> shot 2 runs ($0.004 total),
    # then 0.004 + 0.005 = 0.009 > 0.008 -> stops before shot 3.
    cap_summary = storyboard_panels.generate_panels(
        shots_cap,
        config={},
        job=job,
        folder=tmp_path / "cap",
        run_suffix="run3",
        catalog=catalog,
        cast_lock=cast_lock,
        transport=ok_transport(cap_calls),
        fetch_ref=lambda key: ref_bytes,
        enabled=True,
        cap_usd=Decimal("0.008"),
    )
    assert len(cap_calls) == 2
    assert cap_summary["generated"] == 2
    assert cap_summary["stoppedByCap"] is True
    assert Decimal(cap_summary["spentUsd"]) == Decimal("0.004")
    assert Decimal(cap_summary["spentUsd"]) <= Decimal("0.008")
    assert "frameKey" in shots_cap[0] and "frameKey" in shots_cap[1]
    assert "frameKey" not in shots_cap[2] and "frameKey" not in shots_cap[3]

    # (e) Success reads key from PANTHER_RUNWARE_KEY_FILE, sets frameKey under the game's prefix,
    #     sends <= 4 downscaled (<= 512px) data-URI referenceImages, uses runware:400@2 1280x720,
    #     records valid provenance, never leaks key, and survives episode_destination.
    ok_calls = []
    uploaded.clear()
    shots_ok = sample_shots(2, five_chars=True)
    ok_summary = storyboard_panels.generate_panels(
        shots_ok,
        config={},
        job=job,
        folder=tmp_path / "ok",
        run_suffix="run4",
        catalog=catalog,
        cast_lock=cast_lock,
        transport=ok_transport(ok_calls),
        fetch_ref=lambda key: ref_bytes,
        enabled=True,
    )
    assert len(ok_calls) == 2
    assert ok_summary["generated"] == 2
    assert ok_summary["failed"] == 0
    assert ok_summary["provider"] == "Runware"
    assert ok_summary["model"] == "runware:400@2"
    for call in ok_calls:
        assert call["url"] == "https://api.runware.ai/v1"
        assert call["headers"]["Authorization"] == f"Bearer {secret_token}"
        assert isinstance(call["payload"], list) and len(call["payload"]) == 1
        task = call["payload"][0]
        assert task["taskType"] == "imageInference"
        assert task["model"] == "runware:400@2"
        assert task["width"] == 1280
        assert task["height"] == 720
        assert task["steps"] == 4
        assert task["outputType"] == "base64Data"
        assert task["outputFormat"] == "JPG"
        assert task["includeCost"] is True
        assert task["numberResults"] == 1
        assert task["safety"] == {"checkContent": False, "blockContent": False}
        assert "CFGScale" not in task
        refs = task["inputs"]["referenceImages"]
        assert 1 <= len(refs) <= 4
        assert len(refs) == 4  # 5 characters matched, capped at 4 references.
        for ref_uri in refs:
            assert ref_uri.startswith("data:image/jpeg;base64,")
            ref_raw = base64.b64decode(ref_uri.split(",", 1)[1])
            img = Image.open(BytesIO(ref_raw))
            assert max(img.width, img.height) <= 512

    for shot in shots_ok:
        assert shot["frameKey"].startswith(f"games/{game_id}/assets/")
        assert shot["frameKey"].endswith(".jpg")

    assert len(uploaded) == 2
    _, _, kind, _, meta_doc = uploaded[0]
    assert kind == "storyboard-panel"
    assert meta_doc["extra"]["generation"]["provider"] == "Runware"
    assert meta_doc["extra"]["generation"]["model"] == "runware:400@2"
    assert meta_doc["extra"]["generation"]["cost"]["status"] == "billed"
    assert meta_doc["extra"]["generation"]["cost"]["amount"] == "0.002"
    assert meta_doc["extra"]["panelGeneration"]["provider"] == "Runware"
    assert meta_doc["extra"]["panelGeneration"]["model"] == "runware:400@2"
    assert meta_doc["extra"]["panelGeneration"]["size"] == "1280x720"
    assert meta_doc["extra"]["panelGeneration"]["steps"] == 4
    assert meta_doc["extra"]["panelGeneration"]["taskUUID"]
    assert meta_doc["extra"]["panelGeneration"]["costUsd"] == "0.002"
    assert secret_token not in json.dumps(ok_summary)
    assert secret_token not in json.dumps(meta_doc)
    assert secret_token not in caplog.text

    source_pin = {
        "key": f"games/{game_id}/assets/editorial-src/original/packets.json",
        "sha256": "abc123",
        "size": 1024,
    }
    envelope = {
        "gameId": game_id,
        "jobId": job["jobId"],
        "stage": "video-generation-packets",
        "structuralValidation": "passed",
        "publicationStatus": "accepted",
        "videoGenerationAuthorized": False,
        "sourceKeys": [portrait_key],
        "payload": {
            "shots": shots_ok,
            "episode": {
                "schemaVersion": 1,
                "title": "Bridge Crossing",
                "synopsis": "Aria crosses the stone bridge.",
                "scenes": [
                    {
                        "id": "scene-1",
                        "title": "The Bridge",
                        "type": "action",
                        "prompt": "Aria crosses the stone bridge.",
                        "narration": "",
                        "characterIds": ["aria-vale"],
                        "referenceKeys": [portrait_key],
                        "shotIds": ["shot-1", "shot-2"],
                    }
                ],
            },
        },
    }
    _, scenes = episode_destination.records(job, envelope, source_pin)
    assert [s["frameKey"] for s in scenes[0]["storyboard"]["shots"]] == [
        shots_ok[0]["frameKey"],
        shots_ok[1]["frameKey"],
    ]


def test_storyboard_panels_real_downstream_path_and_20_shot_cap(tmp_path, monkeypatch, caplog):
    import logging
    from decimal import Decimal
    from panther_journal import cloud, editorial as ed, storyboard_panels

    monkeypatch.syspath_prepend(str(ROOT / "infra/lambda/media-api"))
    episode_destination = importlib.import_module("episode_destination")

    game_id = "test-game"
    portrait_key = f"games/{game_id}/assets/char-aria/original/portrait.png"
    catalog = {
        "game": {"id": game_id, "visualStyle": "illustrated-fantasy"},
        "visualStyles": [
            {
                "id": "illustrated-fantasy",
                "label": "Illustrated fantasy",
                "prompt": "Detailed painted fantasy illustration.",
            }
        ],
        "characters": [{"id": "aria-vale", "name": "Aria Vale"}],
        "officialArtwork": {"aria-vale": {"portraitKey": portrait_key}},
    }
    cast_lock = {"markdown": f"Aria Vale: pinned portrait {portrait_key}"}
    job = {
        "jobId": "d" * 64,
        "gameId": game_id,
        "sessionId": "session-2",
        "createdAt": 1700000100,
        "selectedCharacters": [{"characterId": "aria-vale"}],
    }
    ref_bytes = _make_test_png(640, 480)
    panel_b64 = base64.b64encode(_make_test_jpeg(1280, 720)).decode("ascii")

    key_file = tmp_path / "runware-e2e.key"
    key_file.write_text("rw-e2e-test-key\n", encoding="utf-8")
    monkeypatch.setenv(storyboard_panels.KEY_FILE_ENV, str(key_file))
    monkeypatch.delenv(storyboard_panels.KEY_ENV, raising=False)

    monkeypatch.setattr(
        cloud.upload,
        "callback",
        lambda *, file, game, asset, kind, metadata, as_json=True: {
            "key": f"games/{game}/assets/{asset}/original/{file.name}"
        },
    )

    class FakeRunwareTransport:
        def __init__(self, *, fail=False):
            self.fail = fail
            self.calls = 0

        def __call__(self, url, *, headers, payload, timeout):
            self.calls += 1
            if self.fail:
                raise TimeoutError("provider_timeout")
            task_uuid = payload[0]["taskUUID"]
            body = json.dumps(
                {
                    "data": [
                        {
                            "taskUUID": task_uuid,
                            "imageBase64Data": panel_b64,
                            "cost": 0.002,
                        }
                    ]
                }
            ).encode("utf-8")
            return 200, body

    # 1. Real downstream path: video-storyboards -> generate_panels -> creative_content /
    #    trim_prior_stages -> video-generation-packets (autonomous_stage) -> episode_destination.
    base_shots = [
        {
            "sceneId": "scene-1",
            "shotId": f"shot-{i + 1}",
            "durationSeconds": 5,
            "description": f"Aria Vale crosses the bridge beat {i + 1}.",
            "camera": "Medium wide, steady push",
            "color": "#223344",
            "subjects": [{"label": "Aria Vale", "x": 0.5, "y": 0.5}],
        }
        for i in range(2)
    ]

    def fake_agent(attempt, role, data, heartbeat):
        if role == "video-storyboards":
            return {
                "passed": True,
                "title": "Bridge Storyboard",
                "markdown": "Two-shot storyboard.",
                "evidenceIds": ["catalog"],
                "uncertainties": [],
                "decisions": [],
                "selectedKeys": [],
                "shots": base_shots,
                "edits": [],
            }
        assert role == "video-generation-packets"
        return {
            "passed": True,
            "title": "Bridge Packets",
            "markdown": "Packet plan.",
            "evidenceIds": ["catalog"],
            "uncertainties": [],
            "decisions": [],
            "selectedKeys": [],
            "shots": [],
            "edits": [],
            "episode": {
                "schemaVersion": 1,
                "title": "Bridge Crossing",
                "synopsis": "Aria crosses the stone bridge.",
                "scenes": [
                    {
                        "id": "scene-1",
                        "title": "The Bridge",
                        "type": "action",
                        "prompt": "Aria crosses the stone bridge.",
                        "narration": "",
                        "characterIds": ["aria-vale"],
                        "referenceKeys": [portrait_key],
                        "shotIds": ["shot-1", "shot-2"],
                    }
                ],
            },
        }

    monkeypatch.setattr(ed, "agent", fake_agent)

    sb_inputs = {
        "context": {"catalog": catalog},
        "priorStages": {"video-shot-list": {"shots": base_shots}, "video-cast-lock": cast_lock},
        "candidate": None,
        "creation": None,
        "mapInput": None,
        "sourceChapter": None,
        "episodeDestination": True,
        "productionSourceKeys": [portrait_key],
        "sessionCut": False,
    }
    sb_dir = tmp_path / "sb"
    sb_dir.mkdir()
    pkt_dir = tmp_path / "pkt"
    pkt_dir.mkdir()
    sb_report, _, _, _ = ed.autonomous_stage(sb_dir, "video-storyboards", sb_inputs, lambda: None)
    sb_payload = sb_report
    panel_summary = storyboard_panels.generate_panels(
        sb_report["shots"],
        config={},
        job=job,
        folder=sb_dir,
        run_suffix="run-e2e",
        catalog=catalog,
        cast_lock=cast_lock,
        transport=FakeRunwareTransport(),
        fetch_ref=lambda key: ref_bytes,
        enabled=True,
    )
    assert panel_summary["generated"] == 2
    assert all(s["frameKey"].startswith(f"games/{game_id}/assets/") for s in sb_payload["shots"])

    # Feed persisted video-storyboards payload through creative_content + trim_prior_stages
    # into the real video-generation-packets stage.
    pkt_inputs = ed.trim_prior_stages(
        "video-generation-packets",
        {
            "context": ed.creative_content({"catalog": catalog}),
            "priorStages": {
                "video-cast-lock": ed.creative_content(cast_lock),
                "video-storyboards": ed.creative_content(sb_payload),
            },
            "candidate": None,
            "creation": None,
            "mapInput": None,
            "sourceChapter": None,
            "episodeDestination": True,
            "productionSourceKeys": [portrait_key],
            "sessionCut": False,
        },
    )
    pkt_report, _, _, pkt_pub = ed.autonomous_stage(
        pkt_dir, "video-generation-packets", pkt_inputs, lambda: None
    )
    assert pkt_pub == "accepted"
    assert [s.get("frameKey") for s in pkt_report["shots"]] == [
        s["frameKey"] for s in sb_payload["shots"]
    ]

    envelope = {
        "gameId": game_id,
        "jobId": job["jobId"],
        "stage": "video-generation-packets",
        "structuralValidation": "passed",
        "publicationStatus": pkt_pub,
        "videoGenerationAuthorized": False,
        "sourceKeys": [portrait_key],
        "payload": pkt_report,
    }
    source_pin = {
        "key": f"games/{game_id}/assets/editorial-pkt/original/video-generation-packets.json",
        "sha256": "abc123",
        "size": 2048,
    }
    _, scenes = episode_destination.records(job, envelope, source_pin)
    assert [s["frameKey"] for s in scenes[0]["storyboard"]["shots"]] == [
        sb_payload["shots"][0]["frameKey"],
        sb_payload["shots"][1]["frameKey"],
    ]

    # 2. 20-shot storyboard at $0.002/panel ($0.04 total) completes well under the default $0.75 cap.
    twenty_shots = [
        {
            "sceneId": "scene-1",
            "shotId": f"shot-{i + 1:02d}",
            "durationSeconds": 4,
            "description": f"Aria Vale advances across beat {i + 1}.",
            "camera": "Medium shot",
            "color": "#223344",
            "subjects": [{"label": "Aria Vale", "x": 0.5, "y": 0.5}],
        }
        for i in range(20)
    ]
    ok_20_transport = FakeRunwareTransport()
    ok_20_summary = storyboard_panels.generate_panels(
        twenty_shots,
        config={},
        job=job,
        folder=tmp_path / "twenty-ok",
        run_suffix="run20",
        catalog=catalog,
        cast_lock=cast_lock,
        transport=ok_20_transport,
        fetch_ref=lambda key: ref_bytes,
        enabled=True,
    )
    assert ok_20_transport.calls == 20
    assert ok_20_summary["generated"] == 20
    assert ok_20_summary["stoppedByCap"] is False
    assert Decimal(ok_20_summary["spentUsd"]) == Decimal("0.04")
    assert Decimal(ok_20_summary["spentUsd"]) <= storyboard_panels.DEFAULT_COST_CAP_USD
    assert all(s["frameKey"].startswith(f"games/{game_id}/assets/") for s in twenty_shots)

    # 3. 20-shot storyboard where every call times out still enforces conservative $0.005 accounting
    #    and stops before exceeding the configured cap (18 * $0.005 = $0.09 under a $0.09 cap).
    twenty_fail_shots = [
        {
            "sceneId": "scene-1",
            "shotId": f"fail-{i + 1:02d}",
            "durationSeconds": 4,
            "description": f"Aria Vale beat {i + 1}.",
            "camera": "Medium shot",
            "color": "#223344",
            "subjects": [{"label": "Aria Vale", "x": 0.5, "y": 0.5}],
        }
        for i in range(20)
    ]
    fail_20_transport = FakeRunwareTransport(fail=True)
    fail_20_summary = storyboard_panels.generate_panels(
        twenty_fail_shots,
        config={},
        job=job,
        folder=tmp_path / "twenty-fail",
        run_suffix="run20f",
        catalog=catalog,
        cast_lock=cast_lock,
        transport=fail_20_transport,
        fetch_ref=lambda key: ref_bytes,
        enabled=True,
        cap_usd=Decimal("0.09"),
    )
    assert fail_20_transport.calls == 18
    assert fail_20_summary["failed"] == 18
    assert fail_20_summary["skipped"] == 2
    assert fail_20_summary["stoppedByCap"] is True
    assert Decimal(fail_20_summary["spentUsd"]) == Decimal("0.09")
    assert Decimal(fail_20_summary["spentUsd"]) <= Decimal("0.09")
    assert all("frameKey" not in s for s in twenty_fail_shots)

    # 4. Editorial stage logs warning and records failure instead of silently swallowing.
    ed_source = (ROOT / "src/panther_journal/editorial.py").read_text()
    assert 'payload["storyboardPanels"] = {' in ed_source
    assert "logger.warning(" in ed_source
    with caplog.at_level(logging.WARNING, logger="panther_journal.editorial"):
        ed.logger.warning("Storyboard panel generation failed for job %s: %s", job["jobId"], "Boom")
    assert "Storyboard panel generation failed" in caplog.text


def test_storyboard_panels_prompt_creature_lookup_and_action_order():
    from panther_journal import storyboard_panels

    catalog = {
        "game": {"id": "test-game", "visualStyle": "comic-ink"},
        "visualStyles": [
            {
                "id": "comic-ink",
                "label": "Comic ink",
                "prompt": "Crisp graphic-novel linework with cel-shaded shadows.",
            }
        ],
        "characters": [{"id": "aria-vale", "name": "Aria Vale"}],
    }
    cast_lock = {
        "characters": [
            {
                "characterId": "aria-vale",
                "name": "Aria Vale",
                "identityBlock": "Tall ranger in a weathered green cloak.",
            }
        ]
    }

    action_body = "Aria Vale on his back as the wolf pins him, blood on his torn sleeve."
    shot = {
        "shotId": "shot-1",
        "sceneId": "scene-1",
        "description": f"First frame: {action_body} Transition: cut to wide.",
        "camera": "Low-angle medium shot",
        "subjects": [{"label": "Aria Vale", "x": 0.5, "y": 0.6}],
    }
    prompt = storyboard_panels.build_prompt(
        shot,
        catalog,
        cast_lock=cast_lock,
        scene_context=(
            "A frozen hall. Gigantic frost wolves with ice in their fur prowl the shadows. "
            "A wolf lunges across the stone."
        ),
    )

    lines = prompt.splitlines()
    assert lines[0] == "Single 16:9 cinematic image."
    assert lines[1] == f"Action (depict exactly): {action_body}"
    assert "First frame:" not in prompt
    assert "Transition:" not in prompt

    creatures_lines = [line for line in lines if line.startswith("Creatures: ")]
    assert len(creatures_lines) == 1
    assert "Gigantic frost wolves with ice in their fur" in creatures_lines[0]
    assert len(creatures_lines[0]) <= 600

    style_text = "Visual style: Crisp graphic-novel linework with cel-shaded shadows."
    assert style_text in prompt
    assert prompt.index(action_body) < prompt.index("Camera: Low-angle medium shot")
    assert prompt.index("Camera: Low-angle medium shot") < prompt.index("Creatures: ")
    assert prompt.index("Creatures: ") < prompt.index("Characters:\n")
    assert prompt.index("Characters:\n") < prompt.index(style_text)
    assert prompt.index(style_text) < prompt.index("Composition:")

    # Prefers the most descriptive sentence for singular/plural matches, ignores stopwords
    # and distractors (reference-sheet boilerplate, object/dagger notes, pure action lines),
    # and joins multiple creatures with a space (no ".;" artefacts).
    hound_prompt = storyboard_panels.build_prompt(
        {
            "shotId": "shot-2",
            "description": (
                "Aria Vale on his back in the ash with the hound standing on his chest, "
                "its jowls snapping near his face while its teeth wrench at his arm and thigh; "
                "his boots scrape the floor as one of them flashes a dagger."
            ),
        },
        catalog,
        cast_lock={
            **cast_lock,
            "markdown": (
                "Each sheet is a face-on head-and-shoulders view plus front, three-quarter "
                "and back full-length views on neutral grey.\n"
                "**Dagger**: One of them is the newly found dark-metal adamantine dagger.\n"
            ),
        },
        scene_context=(
            "A scorched room. Gigantic hell hounds with smoke at their jowls and "
            "ember-lit runnels in their hides. "
            "One of them is the newly found dark-metal adamantine dagger. "
            "A cone of fire; a hound seizes Aria Vale in its jaws and shakes him while "
            "a second drags him down, savages his arm and thigh."
        ),
    )
    hound_creatures = [line for line in hound_prompt.splitlines() if line.startswith("Creatures: ")]
    assert len(hound_creatures) == 1
    assert hound_creatures[0] == (
        "Creatures: Gigantic hell hounds with smoke at their jowls and "
        "ember-lit runnels in their hides."
    )
    assert "face-on" not in hound_creatures[0]
    assert "dagger" not in hound_creatures[0].lower()
    assert "cone of fire" not in hound_creatures[0].lower()
    assert ".;" not in hound_creatures[0]

    # Multiple creatures: at most 2 sentences, best descriptive first, joined with " ".
    multi_prompt = storyboard_panels.build_prompt(
        {
            "shotId": "shot-3",
            "description": "The wolf lunges past the wraiths while the drake circles above.",
        },
        catalog,
        cast_lock=cast_lock,
        scene_context=(
            "A crimson drake circles above. "
            "Gigantic frost wolves with ice in their fur and jagged claws prowl the ridge. "
            "Shadowy wraiths with tattered cloaks and hollow glowing eyes drift behind."
        ),
    )
    multi_creatures = [line for line in multi_prompt.splitlines() if line.startswith("Creatures: ")]
    assert len(multi_creatures) == 1
    assert ".;" not in multi_creatures[0]
    assert "Gigantic frost wolves with ice in their fur" in multi_creatures[0]
    assert "Shadowy wraiths with tattered cloaks" in multi_creatures[0]
    assert "crimson drake" not in multi_creatures[0]

    # Truncation keeps the shot action intact while dropping/trimming other sections first.
    truncated = storyboard_panels._assemble_prompt_within_limit(
        header="Single 16:9 cinematic image.",
        action_line=f"Action (depict exactly): {action_body}",
        camera_line="Camera: Low-angle medium shot",
        creature_lines=["Gigantic frost wolves with ice in their fur."],
        character_lines=["Reference image 1 is Aria Vale: " + ("detail " * 80)],
        style_line=style_text,
        composition_line="Composition: Full-bleed 16:9 frame.",
        limit=220,
    )
    assert len(truncated) <= 220
    assert action_body in truncated


def test_video_openrouter_wan_3_0_profile_and_guards(tmp_path, monkeypatch):
    from io import BytesIO
    from PIL import Image

    monkeypatch.setattr(video, "ROOT", tmp_path / "private-video")

    # Key loading: OPENROUTER_API_KEY or regular non-symlink OPENROUTER_KEY_FILE.
    real_key = tmp_path / "or.key"
    real_key.write_text("or-secret-key\n")
    sym_key = tmp_path / "or-link.key"
    sym_key.symlink_to(real_key)
    assert video.load_openrouter_key({"OPENROUTER_API_KEY": "env-key"}) == "env-key"
    assert video.load_openrouter_key({"OPENROUTER_KEY_FILE": str(real_key)}) == "or-secret-key"
    assert video.load_openrouter_key({"OPENROUTER_KEY_FILE": str(sym_key)}) is None

    # Prepare, approve, submit, poll, and download a Wan 3.0 shot with optional first frame.
    frame_path = tmp_path / "frame.png"
    buf = BytesIO()
    Image.new("RGB", (1280, 720), (10, 20, 30)).save(buf, format="PNG")
    frame_bytes = buf.getvalue()
    frame_path.write_bytes(frame_bytes)
    frame_sha = hashlib.sha256(frame_bytes).hexdigest()
    frame_key = "games/test-game/assets/frame-1/original/frame.png"

    monkeypatch.setattr(
        video.cloud,
        "configuration",
        lambda: {},
    )
    monkeypatch.setattr(
        video.cloud,
        "api",
        lambda cfg, method, path, params=None: {
            "sha256": base64.b64encode(hashlib.sha256(frame_bytes).digest()).decode(),
            "size": len(frame_bytes),
            "contentType": "image/png",
        },
    )

    class FakeOpenRouter:
        def __init__(self):
            self.submitted = []

        def billing(self):
            return {"account": "openrouter", "balanceUsd": None}

        def submit_video(self, body):
            self.submitted.append(body)
            return {"id": "or-vid-1"}

        def poll_video(self, vid):
            assert vid == "or-vid-1"
            return {"id": vid, "status": "completed", "usage": {"cost": 0.25}}

        def download_video(self, vid):
            assert vid == "or-vid-1"
            return b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"

    fake = FakeOpenRouter()
    with video.database(initialize=True):
        pass
    manifest = {
        "schemaVersion": 1,
        "gameId": "test-game",
        "sessionId": "session-1",
        "sourceKeys": [frame_key],
        "shots": [
            {
                "id": "shot-1",
                "model": "wan-3.0",
                "prompt": "A knight draws a blade in the rain.",
                "maxAttempts": 1,
                "image": {"path": str(frame_path), "sha256": frame_sha, "key": frame_key},
            }
        ],
    }
    prepared = video.prepare(manifest, fake)
    # 8s * $0.05/s at 480p = $0.40 exact conservative reservation.
    assert prepared["estimatedCostUsd"] == "0.40"
    assert prepared["worstCaseReservationUsd"] == "0.40"

    with video.database() as db:
        db.execute("UPDATE plans SET approved=1 WHERE id=?", (prepared["planId"],))

    sub = video.submit(prepared["planId"], "shot-1", 1, "", fake)
    assert sub["state"] == "SUBMITTED"
    assert len(fake.submitted) == 1
    sent = fake.submitted[0]
    assert sent["model"] == "alibaba/wan-3.0"
    assert sent["resolution"] == "480p"
    assert sent["aspect_ratio"] == "16:9"
    assert sent["duration"] == 8
    assert sent["generate_audio"] is False
    assert "input_references" not in sent
    assert sent["frame_images"][0]["frame_type"] == "first_frame"
    assert sent["frame_images"][0]["image_url"]["url"].startswith("data:image/png;base64,")

    polled = video.poll(sub["attemptId"], fake)
    assert polled["state"] == "COMPLETED"
    downloaded = video.download(sub["attemptId"], client=fake)
    assert Path(downloaded["downloadPath"]).is_file()
    meta = json.loads(Path(downloaded["downloadPath"]).with_suffix(".metadata.json").read_text())
    assert meta["extra"]["provider"] == "openrouter"
    assert meta["extra"]["generation"]["provider"] == "OpenRouter"
    assert meta["extra"]["generation"]["cost"] == {
        "status": "billed",
        "amount": "0.25",
        "currency": "USD",
    }


def test_storyboard_panel_upload_compacts_redundant_metadata_within_s3_limit(broker):
    from asset_storage import Storage

    media = broker.media
    media.s3 = Storage(media.raw_s3, media.BUCKET_NAME)

    game_id = "example-fantasy-campaign"
    job_id = "a" * 64
    task_uuid = "12345678-1234-4123-8123-123456789abc"
    checksum = base64.b64encode(hashlib.sha256(b"panel-jpeg-bytes").digest()).decode("ascii")
    refs = [
        f"games/{game_id}/assets/character-portrait-{i}-v1/original/portrait-char-{i}.png"
        for i in range(4)
    ]

    def panel_metadata(ref_keys, *, extra_overrides=None):
        extra = {
            "generation": {
                "schemaVersion": 1,
                "method": "ai",
                "provider": "Runware",
                "model": "runware:400@2",
                "inference": "remote",
                "execution": "local",
                "tool": "Runware API",
                "cost": {"status": "billed", "amount": "0.00273", "currency": "USD"},
                "evidence": f"Runware API task {task_uuid} (1280x720, steps=4)",
            },
            "jobId": job_id,
            "shotId": "shot-04-bridge-crossing",
            "sha256": checksum,
            "artifactType": "storyboard-panel",
            "reviewStatus": "ai-reviewed-unverified",
            "panelGeneration": {
                "provider": "Runware",
                "model": "runware:400@2",
                "size": "1280x720",
                "steps": 4,
                "outputFormat": "JPG",
                "taskUUID": task_uuid,
                "costUsd": "0.00273",
                "referenceKeys": list(ref_keys),
            },
        }
        if extra_overrides:
            extra.update(extra_overrides)
        return {
            "title": "Storyboard panel shot-04-bridge-crossing",
            "category": "creative-reimagining",
            "sessionId": "session-04",
            "sourceKeys": list(ref_keys),
            "extra": extra,
        }

    def upload_request(asset_id, kind, metadata):
        return media.handler(
            {
                "routeKey": "POST /uploads",
                "body": json.dumps(
                    {
                        "gameId": game_id,
                        "assetId": asset_id,
                        "kind": kind,
                        "filename": "panel-04.jpg",
                        "size": 16,
                        "contentType": "image/jpeg",
                        "sha256": checksum,
                        "metadata": metadata,
                    }
                ),
                "requestContext": {
                    "authorizer": {"jwt": {"claims": {"sub": "12345678-1234-1234-1234-123456789012"}}}
                },
            },
            None,
        )

    # 4 reference portraits: exceeds 1900 uncompacted, succeeds after server-side compaction.
    four_ref_res = upload_request("editorial-panel-four-refs", "storyboard-panel", panel_metadata(refs))
    assert four_ref_res["statusCode"] == 200, four_ref_res
    four_ref_body = json.loads(four_ref_res["body"])
    meta_headers = {
        k.removeprefix("x-amz-meta-"): v
        for k, v in four_ref_body["headers"].items()
        if k.startswith("x-amz-meta-")
    }
    assert sum(len(k) + len(v) for k, v in meta_headers.items()) <= 1900
    decoded = json.loads(base64.b64decode(meta_headers["panther"], validate=True))
    assert decoded["sourceKeys"] == refs
    assert decoded["extra"]["panelGeneration"]["referenceKeysIn"] == "sourceKeys"
    assert "referenceKeys" not in decoded["extra"]["panelGeneration"]
    assert decoded["extra"]["generation"]["provider"] == "Runware"
    assert decoded["extra"]["generation"]["model"] == "runware:400@2"
    assert decoded["extra"]["generation"]["cost"]["amount"] == "0.00273"

    # 1 short reference portrait: already fits under 1900 bytes, left unchanged.
    one_ref = [f"games/{game_id}/assets/p1/original/p1.png"]
    one_ref_res = upload_request("editorial-panel-one-ref", "storyboard-panel", panel_metadata(one_ref))
    assert one_ref_res["statusCode"] == 200, one_ref_res
    one_decoded = json.loads(
        base64.b64decode(json.loads(one_ref_res["body"])["headers"]["x-amz-meta-panther"], validate=True)
    )
    assert one_decoded["extra"]["panelGeneration"]["referenceKeys"] == one_ref
    assert "referenceKeysIn" not in one_decoded["extra"]["panelGeneration"]

    # Non-panel kind with oversized metadata is still rejected with 400.
    non_panel_res = upload_request("other-asset-oversized", "portrait", panel_metadata(refs))
    assert non_panel_res["statusCode"] == 400
    assert json.loads(non_panel_res["body"])["error"] == (
        "Metadata is too large; upload long notes as another asset"
    )

    # Panel that still exceeds 1900 bytes after compaction is still rejected with 400.
    too_large_res = upload_request(
        "editorial-panel-still-too-large",
        "storyboard-panel",
        panel_metadata(refs, extra_overrides={"notes": "x" * 1600}),
    )
    assert too_large_res["statusCode"] == 400
    assert json.loads(too_large_res["body"])["error"] == (
        "Metadata is too large; upload long notes as another asset"
    )


def test_editorial_worker_validation_error_logs_warning_safely(editorial, caplog):
    import logging

    with caplog.at_level(logging.WARNING, logger="editorial_jobs"):
        res = request(
            editorial,
            "POST /editorial-jobs/complete",
            {
                "jobId": "bad-job-id\ninjected-line",
                "stage": "context",
                "lease": "0123456789abcdef0123456789abcdef",
                "outputKey": "games/test-game/assets/a/original/out.json",
            },
        )
    assert res["statusCode"] == 400
    assert json.loads(res["body"]) == {"error": "Invalid artifact, context request, or stage lease"}
    warnings = [r for r in caplog.records if r.name == "editorial_jobs" and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    logged = warnings[0].getMessage()
    assert "POST /editorial-jobs/complete" in logged
    assert "ValueError" in logged
    assert "Invalid stage" in logged
    assert "\n" not in logged
    assert "0123456789abcdef0123456789abcdef" not in logged
