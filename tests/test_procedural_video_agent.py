"""Smoke tests for the procedural video agent hand-off: Neon only, plan quota only, spool states."""

import http.server
import importlib.util
import json
import os
from pathlib import Path
import threading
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
    reports = []
    monkeypatch.setattr(agent, "report", lambda *a, **k: reports.append(a[1]))
    assert agent.worker_tick(spool) == agent.AUTH
    assert agent.worker_tick(spool) == agent.AUTH
    assert (spool / "inbox/job").is_dir() and reports == ["degraded"] * 2


def test_worker_files_jobs_under_done_or_failed(tmp_path, fake, monkeypatch):
    spool = tmp_path / "spool"
    session(spool / "inbox", "good")
    rendered = []
    monkeypatch.setattr(agent, "render", rendered.append)
    assert agent.worker_tick(spool) == agent.OK
    assert (spool / "done/good/out/agent/conversation.json").is_file() and rendered
    session(spool / "inbox", "bad")
    monkeypatch.setenv("FAKE_STATUS", "ERROR")
    reports = []
    monkeypatch.setattr(agent, "report", lambda *a, **k: reports.append(a[1]))
    assert agent.worker_tick(spool) == agent.FAILED
    assert (spool / "failed/bad").is_dir() and reports == ["down"]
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


# --- ops webhook alerts -------------------------------------------------------------------


KEY_SECRET = "key-secret-value"


class Hook(http.server.BaseHTTPRequestHandler):
    received = []
    code = 200

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        Hook.received.append({"auth": self.headers.get("Authorization"), "body": json.loads(body)})
        self.send_response(Hook.code)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def hook(tmp_path, monkeypatch):
    server = http.server.HTTPServer(("127.0.0.1", 0), Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Hook.received, Hook.code = [], 200
    creds = tmp_path / "creds"
    creds.mkdir()
    url = f"http://127.0.0.1:{server.server_port}/site-outage/url-secret-path"
    (creds / "site-outage-webhook.env").write_text(
        f'# comment\nSITE_OUTAGE_WEBHOOK_URL="{url}"\nSITE_OUTAGE_WEBHOOK_KEY={KEY_SECRET}\n'
    )
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(creds))
    monkeypatch.delenv("PANTHER_WEBHOOK_CREDENTIAL_FILE", raising=False)
    yield Hook
    server.shutdown()


def statuses(hook):
    return [(r["body"]["status"], r["body"]["severity"]) for r in hook.received]


def test_failure_degraded_dedupe_and_recovery(tmp_path, fake, hook, monkeypatch):
    spool = tmp_path / "spool"
    monkeypatch.setattr(agent, "render", lambda s: None)
    session(spool / "inbox", "bad")
    monkeypatch.setenv("FAKE_STATUS", "ERROR")
    assert agent.worker_tick(spool) == agent.FAILED
    assert statuses(hook) == [("down", "critical")]
    body = hook.received[0]["body"]
    assert hook.received[0]["auth"] == f"Bearer {KEY_SECRET}"
    assert set(body) == {"source", "check", "status", "severity", "summary", "timestamp", "details"}
    assert body["source"] == "kiwi" and body["check"] == "panther-video-worker"
    assert body["timestamp"].endswith("Z") and body["details"]["job"] == "bad"
    # Unit failure while already down: suppressed.
    assert agent.main(["alert", "--unit-failure", "--spool", str(spool)]) == 0
    assert len(hook.received) == 1
    # Sign-in wait: degraded once.
    session(spool / "inbox", "later")
    monkeypatch.setenv("FAKE_LOGIN", "1")
    assert agent.worker_tick(spool) == agent.AUTH
    assert agent.worker_tick(spool) == agent.AUTH
    assert statuses(hook)[1:] == [("degraded", "warning")]
    # Recovery: one up, then nothing while healthy.
    monkeypatch.setenv("FAKE_LOGIN", "0")
    monkeypatch.setenv("FAKE_STATUS", "SUCCESS")
    assert agent.worker_tick(spool) == agent.OK
    assert agent.worker_tick(spool) == agent.OK
    assert statuses(hook)[2:] == [("up", "info")]
    assert json.loads((spool / "alert-state.json").read_text())["status"] == "up"


def test_failed_post_is_retried_and_quota_is_degraded(tmp_path, fake, hook, monkeypatch):
    spool = tmp_path / "spool"
    session(spool / "inbox", "job")
    monkeypatch.setenv("FAKE_LEFT", "5")
    hook.code = 500
    assert agent.worker_tick(spool) == agent.QUOTA
    assert not (spool / "alert-state.json").exists()
    hook.code = 200
    assert agent.worker_tick(spool) == agent.QUOTA
    assert statuses(hook) == [("degraded", "warning")] * 2


def test_alert_test_flag_does_not_touch_state(tmp_path, hook):
    spool = tmp_path / "spool"
    assert agent.main(["alert", "--test", "--spool", str(spool)]) == 0
    body = hook.received[0]["body"]
    assert body["details"]["test"] is True and body["severity"] == "info"
    assert not (spool / "alert-state.json").exists()


def test_no_secret_in_output_or_state(tmp_path, fake, hook, monkeypatch, capsys):
    spool = tmp_path / "spool"
    session(spool / "inbox", "bad")
    monkeypatch.setenv("FAKE_STATUS", "ERROR")
    agent.worker_tick(spool)
    # Unreachable webhook: the error path must not echo the URL either.
    (spool / "alert-state.json").unlink()
    creds = Path(os.environ["CREDENTIALS_DIRECTORY"])
    (creds / "site-outage-webhook.env").write_text(
        f"SITE_OUTAGE_WEBHOOK_URL=http://127.0.0.1:9/url-secret-path\nSITE_OUTAGE_WEBHOOK_KEY={KEY_SECRET}\n"
    )
    session(spool / "inbox", "bad2")
    agent.worker_tick(spool)
    out = capsys.readouterr()
    text = out.out + out.err + "".join(p.read_text() for p in spool.glob("alert-state*"))
    for secret in ("url-secret-path", KEY_SECRET):
        assert secret not in text


def test_credential_parsing_and_fallback(tmp_path, monkeypatch):
    assert agent.parse_env_file("export A=1\n# c\nB='two'\nbroken\n") == {"A": "1", "B": "two"}
    f = tmp_path / "c.env"
    f.write_text("WEBHOOK_URL=https://x.invalid\nVALKYRIE_WEBHOOK_SECRET=k\n")
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.setenv("PANTHER_WEBHOOK_CREDENTIAL_FILE", str(f))
    assert agent.webhook_config() == ("https://x.invalid", "k")


def state(spool):
    return json.loads((spool / "alert-state.json").read_text())["status"]


def test_job_failure_waits_for_a_later_success(tmp_path, fake, hook, monkeypatch):
    spool = tmp_path / "spool"
    monkeypatch.setattr(agent, "render", lambda s: None)
    session(spool / "inbox", "bad")
    monkeypatch.setenv("FAKE_STATUS", "ERROR")
    assert agent.worker_tick(spool) == agent.FAILED
    assert agent.worker_tick(spool) == agent.OK  # empty inbox
    assert agent.worker_tick(spool) == agent.OK
    assert statuses(hook) == [("down", "critical")] and state(spool) == "down"
    # A unit failure afterwards does not turn it into a unit-failure recovery.
    agent.main(["alert", "--unit-failure", "--spool", str(spool)])
    assert agent.worker_tick(spool) == agent.OK
    assert statuses(hook) == [("down", "critical")]
    # A sign-in wait, then the condition clearing with an empty inbox, still does not recover.
    session(spool / "inbox", "waiting")
    monkeypatch.setenv("FAKE_LOGIN", "1")
    assert agent.worker_tick(spool) == agent.AUTH
    monkeypatch.setenv("FAKE_LOGIN", "0")
    (spool / "inbox/waiting").rename(spool / "parked")
    assert agent.worker_tick(spool) == agent.OK
    assert ("up", "info") not in statuses(hook)
    (spool / "parked").rename(spool / "inbox/waiting")
    # A later job succeeds: one recovery.
    monkeypatch.setenv("FAKE_STATUS", "SUCCESS")
    assert agent.worker_tick(spool) == agent.OK
    assert statuses(hook)[-1] == ("up", "info") and state(spool) == "up"
    assert statuses(hook).count(("up", "info")) == 1


def test_unit_failure_recovers_on_next_clean_tick(tmp_path, fake, hook):
    spool = tmp_path / "spool"
    spool.mkdir()
    assert agent.main(["alert", "--unit-failure", "--spool", str(spool)]) == 0
    assert statuses(hook) == [("down", "critical")]
    assert agent.worker_tick(spool) == agent.OK  # empty inbox, clean
    assert agent.worker_tick(spool) == agent.OK
    assert statuses(hook) == [("down", "critical"), ("up", "info")]


def test_degraded_recovers_when_condition_clears(tmp_path, fake, hook, monkeypatch):
    spool = tmp_path / "spool"
    session(spool / "inbox", "job")
    monkeypatch.setenv("FAKE_LEFT", "5")
    assert agent.worker_tick(spool) == agent.QUOTA
    assert statuses(hook) == [("degraded", "warning")]
    # Job withdrawn while quota is still low: stays degraded.
    (spool / "inbox/job").rename(spool / "parked")
    assert agent.worker_tick(spool) == agent.OK
    assert statuses(hook) == [("degraded", "warning")]
    # Quota recovers, inbox empty, a pass could proceed: up once.
    monkeypatch.setenv("FAKE_LEFT", "80")
    assert agent.worker_tick(spool) == agent.OK
    assert agent.worker_tick(spool) == agent.OK
    assert statuses(hook) == [("degraded", "warning"), ("up", "info")]
    # Sign-in: recovers as soon as the sign-in is back and the job proceeds.
    (spool / "parked").rename(spool / "inbox/job")
    monkeypatch.setattr(agent, "render", lambda s: None)
    monkeypatch.setenv("FAKE_LOGIN", "1")
    assert agent.worker_tick(spool) == agent.AUTH
    monkeypatch.setenv("FAKE_LOGIN", "0")
    assert agent.worker_tick(spool) == agent.OK
    assert statuses(hook)[2:] == [("degraded", "warning"), ("up", "info")]
