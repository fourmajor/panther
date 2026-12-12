"""Smoke tests for the procedural video agent hand-off: Neon only, plan quota only, spool states."""

import importlib.util
import json
import os
from pathlib import Path
import stat

import pytest

AGENT = Path(__file__).resolve().parents[1] / "tools/procedural-video/tools/agent.py"
spec = importlib.util.spec_from_file_location("pv_agent", AGENT)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

FAKE = """#!/bin/sh
echo "$@" >> "$FAKE_LOG"
env | grep -E '^(GEMINI_API_KEY|OPENROUTER_API_KEY|AWS_[A-Z_]+)=' >> "$FAKE_LOG.env"
case "$1" in
  login) exit ${FAKE_LOGIN:-0} ;;
  usage) echo "Gemini Models	Weekly Limit Remaining	${FAKE_LEFT:-80}%	x"; echo "Gemini Models	Five Hour Limit Remaining	90%	x" ;;
  -p) echo '{"event":"init","conversation_id":"c1"}'
      echo '{"event":"result","result":{"conversation_id":"c1","status":"'${FAKE_STATUS:-SUCCESS}'","usage":{"total_tokens":5}}}' ;;
esac
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    exe = tmp_path / "agy"
    exe.write_text(FAKE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "agy.log"
    monkeypatch.setenv("AGY", str(exe))
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    monkeypatch.delenv("AGENT_MODEL", raising=False)
    monkeypatch.setattr(agent, "LOCK", tmp_path / "workers.lock")
    monkeypatch.setattr(agent, "memory_ok", lambda: True)
    return log


def session(root, name="s1"):
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "brief.md").write_text("a one-shot test brief")
    return folder


def test_runs_neon_with_api_keys_stripped(tmp_path, fake):
    result = agent.run_session(session(tmp_path))
    args = fake.read_text()
    assert "--model gemini-4-neon-medium" in args and "--sandbox" in args
    assert not Path(str(fake) + ".env").read_text().strip()  # no key reached agy
    assert result["model"] == "gemini-4-neon-medium"
    saved = json.loads((tmp_path / "s1/out/agent/conversation.json").read_text())
    assert saved["conversation_id"] == "c1"


@pytest.mark.parametrize("name", ["claude-opus-5-5-high", "gemini-4-carbon-medium", "gpt-6"])
def test_refuses_anything_but_neon(tmp_path, fake, monkeypatch, name):
    monkeypatch.setenv("AGENT_MODEL", name)
    with pytest.raises(agent.Stop) as stop:
        agent.run_session(session(tmp_path))
    assert stop.value.code == agent.FAILED and not fake.exists()


def test_quota_floor_and_sign_in_keep_the_job(tmp_path, fake, monkeypatch):
    spool = tmp_path / "spool"
    session(spool / "inbox", "job")
    monkeypatch.setenv("FAKE_LEFT", "10")
    assert agent.worker_tick(spool) == agent.QUOTA
    assert (spool / "inbox/job").is_dir()
    monkeypatch.setenv("FAKE_LOGIN", "1")
    alerts = []
    monkeypatch.setattr(agent, "alert", alerts.append)
    assert agent.worker_tick(spool) == agent.AUTH
    assert agent.worker_tick(spool) == agent.AUTH
    assert (spool / "inbox/job").is_dir() and len(alerts) == 1


def test_worker_files_jobs_under_done_or_failed(tmp_path, fake, monkeypatch):
    spool = tmp_path / "spool"
    session(spool / "inbox", "good")
    rendered = []
    monkeypatch.setattr(agent, "render", rendered.append)
    assert agent.worker_tick(spool) == agent.OK
    assert (spool / "done/good/out/agent/conversation.json").is_file() and rendered
    session(spool / "inbox", "bad")
    monkeypatch.setenv("FAKE_STATUS", "ERROR")
    alerts = []
    monkeypatch.setattr(agent, "alert", alerts.append)
    assert agent.worker_tick(spool) == agent.FAILED
    assert (spool / "failed/bad").is_dir() and alerts
    assert agent.worker_tick(spool) == agent.OK  # empty inbox is a no-op


def test_usage_parser():
    assert (
        agent.remaining(
            "Gemini Models\tWeekly Limit Remaining\t56%\nClaude and GPT models\tWeekly Limit Remaining\t100%"
        )
        == 56
    )
    assert agent.remaining("nothing") is None
    assert os.environ.get("PYTEST_CURRENT_TEST")
