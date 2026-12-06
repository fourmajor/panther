"""Claim polls read with projections and eventually consistent reads, and still lease safely."""

import importlib
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

ROOT = Path(__file__).parents[1]
JOB = "a" * 64


@pytest.fixture
def playback(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
    monkeypatch.setenv("ASSET_BUCKET_NAME", "test-panther-assets")
    monkeypatch.setenv("PLAYBACK_TABLE", "test-playback")
    monkeypatch.syspath_prepend(str(ROOT / "infra/lambda/media-api"))
    with mock_aws():
        boto3.client("dynamodb").create_table(
            TableName="test-playback", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "S"}],
        )
        monkeypatch.delitem(sys.modules, "playback_jobs", raising=False)
        yield importlib.import_module("playback_jobs")


def test_playback_claim_projects_only_lease_fields_and_returns_the_full_job(playback):
    seen = []
    query = playback.table.query

    def recording(**kwargs):
        seen.append(kwargs)
        return query(**kwargs)

    playback.table.put_item(Item={"pk": "SETS", "sk": JOB, "jobId": JOB, "status": "QUEUED", "leaseUntil": 0,
                                  "attempts": 0, "workflowVersion": 2, "chunks": ["large"] * 50})
    playback.table.query = recording
    claimed = playback.claim("worker", 2)
    assert claimed["job"]["jobId"] == JOB and claimed["job"]["chunks"] == ["large"] * 50
    assert claimed["job"]["status"] == "RUNNING"
    assert all("ProjectionExpression" in call and not call.get("ConsistentRead") for call in seen)
    assert playback.claim("worker", 2) == {"job": None}  # leased, nothing else open
