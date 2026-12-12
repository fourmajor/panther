"""Smoke tests for illustration_planning, transcript_summaries, and video_production on Neon."""

from __future__ import annotations

import json
from pathlib import Path
import stat
import sys

from click.testing import CliRunner
import pytest

from panther_journal import (
    generation_metadata,
    illustration_planning,
    model_workflow,
    neon,
    transcript_summaries,
    video_production,
)


def _write_stub_agy(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def test_agy_call_checks_quota_first_and_defers_at_20_percent(tmp_path, monkeypatch):
    called_prompt = tmp_path / "prompt-called.txt"
    stub = _write_stub_agy(
        tmp_path / "fake-agy",
        f"""
import sys
args = sys.argv[1:]
if args[:2] == ["login", "--status"]:
    print("Signed in")
    sys.exit(0)
if args[:1] == ["usage"]:
    print("Gemini 4 Neon  Remaining 20%")
    sys.exit(0)
if "-p" in args:
    open({str(called_prompt)!r}, "w").write("called")
sys.exit(1)
""",
    )
    monkeypatch.setenv("AGY", str(stub))
    monkeypatch.setenv("AGENT_MODEL", "gemini-4-neon-medium")
    monkeypatch.delenv("AGENT_MIN_REMAINING", raising=False)

    with pytest.raises(model_workflow.Deferred, match="20%"):
        model_workflow.agy_call(
            tmp_path,
            "Summarize this",
            tmp_path / "out.json",
            tmp_path / "agent.jsonl",
            lambda: None,
        )
    assert not called_prompt.exists()


@pytest.mark.parametrize("bad_model", ["gpt-5", "gemini-2.5-pro"])
def test_agy_call_refuses_non_neon_model(tmp_path, monkeypatch, bad_model):
    monkeypatch.setenv("AGENT_MODEL", bad_model)
    with pytest.raises(neon.InvalidModel):
        model_workflow.agy_call(
            tmp_path,
            "Prompt",
            tmp_path / "out.json",
            tmp_path / "agent.jsonl",
            lambda: None,
        )


def test_transcript_summaries_summarize_runs_neon_agy(tmp_path, monkeypatch):
    calls_log = tmp_path / "calls.jsonl"
    valid_summary = {
        "title": "Tavern parley",
        "summary": "The party met the scout at the tavern and agreed to travel north at dawn.",
        "segmentIndexes": [0],
        "uncertainties": [],
    }
    stub = _write_stub_agy(
        tmp_path / "fake-agy",
        f"""
import json, pathlib, sys
args = sys.argv[1:]
if args[:2] == ["login", "--status"]:
    sys.exit(0)
if args[:1] == ["usage"]:
    print("Gemini 4 Neon  Remaining 80%")
    sys.exit(0)
with open({str(calls_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")
prompt = args[args.index("-p") + 1]
target = "summary-review.json" if "summary-review.json" in prompt else "summary-result.json"
pathlib.Path(target).write_text(json.dumps({valid_summary!r}), encoding="utf-8")
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS"}}}}))
sys.exit(0)
""",
    )
    monkeypatch.setenv("AGY", str(stub))
    monkeypatch.setenv("AGENT_MODEL", "gemini-4-neon-medium")
    monkeypatch.delenv("AGENT_MIN_REMAINING", raising=False)

    work = tmp_path / "job"
    work.mkdir()
    source_doc = {
        "entityType": "PlayerTranscript",
        "segments": [{"text": "We leave for the northern pass at dawn.", "playerId": "p1"}],
    }
    monkeypatch.setattr(
        model_workflow,
        "download",
        lambda _cfg, _ref, dest: dest.write_text(json.dumps(source_doc), encoding="utf-8"),
    )

    result = transcript_summaries.summarize({}, {"source": {"key": "k"}}, work, lambda: None)
    assert result == valid_summary

    calls = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 2
    for argv in calls:
        assert "--model" in argv and argv[argv.index("--model") + 1] == "gemini-4-neon-medium"
        assert "--sandbox" in argv
        assert "codex" not in " ".join(argv).lower()


def test_illustration_planning_agent_and_startup_exit_codes(tmp_path, monkeypatch):
    calls_log = tmp_path / "calls.jsonl"
    valid_review = {"passed": True, "issues": []}
    stub = _write_stub_agy(
        tmp_path / "fake-agy",
        f"""
import json, pathlib, sys
args = sys.argv[1:]
if args[:2] == ["login", "--status"]:
    sys.exit(0)
if args[:1] == ["usage"]:
    print("Gemini 4 Neon  Remaining 75%")
    sys.exit(0)
with open({str(calls_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")
pathlib.Path("agent-result.json").write_text(json.dumps({valid_review!r}), encoding="utf-8")
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS"}}}}))
sys.exit(0)
""",
    )
    monkeypatch.setenv("AGY", str(stub))
    monkeypatch.setenv("AGENT_MODEL", "gemini-4-neon-medium")
    monkeypatch.delenv("AGENT_MIN_REMAINING", raising=False)

    work = tmp_path / "review"
    work.mkdir()
    contract = {
        "type": "object",
        "properties": {"passed": {"type": "boolean"}, "issues": {"type": "array", "items": {"type": "string"}}},
        "required": ["passed", "issues"],
        "additionalProperties": False,
    }
    output = illustration_planning.agent(work, "independent reviewer", {"candidate": {}}, contract)
    assert output == valid_review

    argv = json.loads(calls_log.read_text(encoding="utf-8").splitlines()[0])
    assert "--model" in argv and argv[argv.index("--model") + 1] == "gemini-4-neon-medium"
    assert "--sandbox" in argv
    assert "codex" not in " ".join(argv).lower()

    runner = CliRunner()
    chapter_id = "a" * 64
    monkeypatch.setattr(
        neon, "check_quota", lambda _env=None: (_ for _ in ()).throw(neon.NotSignedIn("not signed in"))
    )
    res_auth = runner.invoke(
        illustration_planning.command,
        ["--game", "demo", "--id", chapter_id, "--work-dir", str(tmp_path / "plans")],
    )
    assert res_auth.exit_code == 3

    monkeypatch.setattr(
        neon, "check_quota", lambda _env=None: (_ for _ in ()).throw(neon.QuotaBelowFloor("quota low"))
    )
    res_quota = runner.invoke(
        illustration_planning.command,
        ["--game", "demo", "--id", chapter_id, "--work-dir", str(tmp_path / "plans")],
    )
    assert res_quota.exit_code == 4


def test_video_production_review_runs_neon_agy_and_copies_outside_images(tmp_path, monkeypatch):
    calls_log = tmp_path / "calls.jsonl"
    valid_review = {
        "checks": [
            {"category": cat, "status": "pass", "evidence": "Consistent in frame 1."}
            for cat in video_production.CHECKS
        ],
        "notes": [],
        "trimStart": 0,
        "trimEnd": 0,
        "brightness": 0,
        "contrast": 1,
        "saturation": 1,
        "reason": "No trim or grade change needed.",
    }
    stub = _write_stub_agy(
        tmp_path / "fake-agy",
        f"""
import json, pathlib, sys
args = sys.argv[1:]
if args[:2] == ["login", "--status"]:
    sys.exit(0)
if args[:1] == ["usage"]:
    print("Gemini 4 Neon  Remaining 90%")
    sys.exit(0)
with open({str(calls_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")
pathlib.Path("review.json").write_text(json.dumps({valid_review!r}), encoding="utf-8")
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS"}}}}))
sys.exit(0)
""",
    )
    monkeypatch.setenv("AGY", str(stub))
    monkeypatch.setenv("AGENT_MODEL", "gemini-4-neon-medium")
    monkeypatch.delenv("AGENT_MIN_REMAINING", raising=False)

    outside_img = tmp_path / "outside-ref.png"
    outside_img.write_bytes(b"png-bytes")
    review_dir = tmp_path / "review-run"
    review_dir.mkdir()

    result = video_production.review(review_dir, [outside_img], {"stage": "final"})
    assert result == valid_review
    assert (review_dir / "agent-images" / "outside-ref.png").is_file()
    assert (review_dir / "review-agent.jsonl").is_file()

    argv = json.loads(calls_log.read_text(encoding="utf-8").splitlines()[0])
    assert "--model" in argv and argv[argv.index("--model") + 1] == "gemini-4-neon-medium"
    assert "--sandbox" in argv
    assert "codex" not in " ".join(argv).lower()
    assert "agent-images/outside-ref.png" in argv[argv.index("-p") + 1]


def test_three_modules_have_no_codex_references_and_subscription_defaults_to_neon():
    src_dir = Path(__file__).resolve().parents[1] / "src" / "panther_journal"
    for name in ("illustration_planning.py", "transcript_summaries.py", "video_production.py"):
        text = (src_dir / name).read_text(encoding="utf-8").lower()
        assert "codex" not in text, f"Found unexpected 'codex' in {name}"

    sub = generation_metadata.subscription()
    assert sub["tool"] == "Antigravity Gemini 4 Neon"
    assert sub["provider"] == "Google"
