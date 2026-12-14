from __future__ import annotations

import hashlib
import hmac
import importlib.util
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "tools" / "editorial-watch" / "editorial_watch.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("editorial_watch", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ew = _load_module()


def _make_config(tmp_path: Path, **overrides: Any):
    env = {
        "WATCH_CONFIG_DIR": str(tmp_path / "cfg"),
        "WATCH_STATE_FILE": str(tmp_path / "state" / "state.json"),
        "WAKE_WEBHOOK_URL": "https://example.invalid/wake",
        "WATCH_GRACE_SECONDS": str(overrides.get("grace_seconds", 180)),
        "WATCH_REWAKE_SECONDS": str(overrides.get("rewake_seconds", 7200)),
        "WATCH_STUCK_SECONDS": str(overrides.get("stuck_seconds", 21600)),
        "WATCH_FAILURES_BEFORE_ALERT": str(overrides.get("failures_before_alert", 3)),
    }
    return ew.Config.from_env(env)


def test_sign_matches_independent_hmac_vector():
    secret = "  test-signing-secret-123\n"
    ts = 1700000123
    body = b'{"event":"editorial-waiting","jobId":"job-1","stage":"correction"}'

    expected_sig = hmac.new(
        b"test-signing-secret-123",
        f"{ts}.".encode("utf-8") + body,
        hashlib.sha256,
    ).hexdigest()

    assert ew.sign(secret, ts, body) == f"t={ts},v1={expected_sig}"


def test_wait_detection_and_wake_dedupe(tmp_path: Path):
    config = _make_config(tmp_path)
    state = ew.default_state()
    job_id = "1a2b3c4d5e6f7890abcd"
    wakes: list[dict[str, Any]] = []
    alerts: list[str] = []

    now = [1_700_000_000.0]

    def fetch():
        jobs = [{"jobId": job_id, "status": "RUNNING"}]
        tasks = {
            job_id: [
                {
                    "jobId": job_id,
                    "stage": "corrected-transcript",
                    "status": "RUNNING",
                    "attempts": 1,
                    "leaseUntil": now[0] + 600,
                }
            ]
        }
        return jobs, tasks

    def send_wake(payload: dict[str, Any]) -> int:
        wakes.append(payload)
        return 200

    def send_discord(msg: str) -> int:
        alerts.append(msg)
        return 200

    # Tick 1: first seen -> no wake.
    res1 = ew.run_tick(
        config=config,
        state=state,
        fetch_jobs=fetch,
        send_wake=send_wake,
        send_discord=send_discord,
        now_fn=lambda: now[0],
    )
    assert res1.woke_count == 0
    assert wakes == []
    assert f"{job_id}:corrected-transcript:1" in state["tasks"]

    # Tick 2: after grace -> sends exactly one wake with wakeCount 1.
    now[0] += 200
    res2 = ew.run_tick(
        config=config,
        state=state,
        fetch_jobs=fetch,
        send_wake=send_wake,
        send_discord=send_discord,
        now_fn=lambda: now[0],
    )
    assert res2.woke_count == 1
    assert len(wakes) == 1
    assert wakes[0]["jobId"] == job_id
    assert wakes[0]["stage"] == "corrected-transcript"
    assert wakes[0]["wakeCount"] == 1
    assert wakes[0]["event"] == "editorial-waiting"

    # Tick 3: before re-wake interval -> sends none.
    now[0] += 300
    res3 = ew.run_tick(
        config=config,
        state=state,
        fetch_jobs=fetch,
        send_wake=send_wake,
        send_discord=send_discord,
        now_fn=lambda: now[0],
    )
    assert res3.woke_count == 0
    assert len(wakes) == 1

    # Tick 4: after re-wake interval -> sends one more with wakeCount 2.
    now[0] += 7200
    res4 = ew.run_tick(
        config=config,
        state=state,
        fetch_jobs=fetch,
        send_wake=send_wake,
        send_discord=send_discord,
        now_fn=lambda: now[0],
    )
    assert res4.woke_count == 1
    assert len(wakes) == 2
    assert wakes[1]["wakeCount"] == 2
    assert alerts == []


def test_stuck_incident_alerts_once_and_recovers_once_when_done(tmp_path: Path):
    config = _make_config(tmp_path)
    state = ew.default_state()
    job_id = "1a2b3c4d5e6f7890abcd"
    wakes: list[dict[str, Any]] = []
    alerts: list[str] = []
    now = [1_700_000_000.0]
    task_status = ["RUNNING"]

    def fetch():
        jobs = [{"jobId": job_id, "status": "RUNNING"}]
        task: dict[str, Any] = {
            "jobId": job_id,
            "stage": "corrected-transcript",
            "status": task_status[0],
            "attempts": 1,
            "leaseUntil": now[0] + 600 if task_status[0] == "RUNNING" else 0,
        }
        return jobs, {job_id: [task]}

    def send_wake(payload: dict[str, Any]) -> int:
        wakes.append(payload)
        return 200

    def send_discord(msg: str) -> int:
        alerts.append(msg)
        return 200

    # First seen, then woken after grace.
    ew.run_tick(
        config=config,
        state=state,
        fetch_jobs=fetch,
        send_wake=send_wake,
        send_discord=send_discord,
        now_fn=lambda: now[0],
    )
    now[0] += 200
    ew.run_tick(
        config=config,
        state=state,
        fetch_jobs=fetch,
        send_wake=send_wake,
        send_discord=send_discord,
        now_fn=lambda: now[0],
    )
    assert len(wakes) == 1
    assert alerts == []

    # Past stuck threshold -> one stuck alert.
    now[0] += 21600
    ew.run_tick(
        config=config,
        state=state,
        fetch_jobs=fetch,
        send_wake=send_wake,
        send_discord=send_discord,
        now_fn=lambda: now[0],
    )
    assert len(alerts) == 1
    assert "1a2b3c4d5e6f" in alerts[0]
    assert "stuck" in alerts[0].lower()

    # Still stuck on next tick -> no duplicate alert.
    now[0] += 300
    ew.run_tick(
        config=config,
        state=state,
        fetch_jobs=fetch,
        send_wake=send_wake,
        send_discord=send_discord,
        now_fn=lambda: now[0],
    )
    assert len(alerts) == 1

    # Task goes DONE -> one recovery alert.
    task_status[0] = "DONE"
    now[0] += 300
    ew.run_tick(
        config=config,
        state=state,
        fetch_jobs=fetch,
        send_wake=send_wake,
        send_discord=send_discord,
        now_fn=lambda: now[0],
    )
    assert len(alerts) == 2
    assert alerts[1].startswith("Recovered:")

    # Subsequent tick -> no duplicate recovery.
    now[0] += 300
    ew.run_tick(
        config=config,
        state=state,
        fetch_jobs=fetch,
        send_wake=send_wake,
        send_discord=send_discord,
        now_fn=lambda: now[0],
    )
    assert len(alerts) == 2


def test_failure_counter_alerts_once_at_threshold_and_recovers_once(tmp_path: Path):
    config = _make_config(tmp_path, failures_before_alert=3)
    state = ew.default_state()
    alerts: list[str] = []

    def send_discord(msg: str) -> int:
        alerts.append(msg)
        return 200

    # Failures 1 and 2: below threshold, no alert.
    assert ew.handle_unit_failure(config=config, state=state, send_discord=send_discord) == (
        False,
        None,
    )
    assert ew.handle_unit_failure(config=config, state=state, send_discord=send_discord) == (
        False,
        None,
    )
    assert alerts == []

    # Failure 3: reaches threshold, alerts once.
    assert ew.handle_unit_failure(config=config, state=state, send_discord=send_discord) == (
        True,
        None,
    )
    assert len(alerts) == 1
    assert "3 times in a row" in alerts[0]

    # Failure 4: already open, no duplicate alert.
    assert ew.handle_unit_failure(config=config, state=state, send_discord=send_discord) == (
        False,
        None,
    )
    assert len(alerts) == 1

    # Clean run resets counter and sends one recovery.
    ew.run_tick(
        config=config,
        state=state,
        fetch_jobs=lambda: ([], {}),
        send_wake=lambda _p: 200,
        send_discord=send_discord,
    )
    assert state["consecutiveFailures"] == 0
    assert "watcher" not in state["incidents"]
    assert len(alerts) == 2
    assert alerts[1].startswith("Recovered:")

    # Next clean run sends no duplicate recovery.
    ew.run_tick(
        config=config,
        state=state,
        fetch_jobs=lambda: ([], {}),
        send_wake=lambda _p: 200,
        send_discord=send_discord,
    )
    assert len(alerts) == 2


def test_run_tick_succeeds_without_discord_when_nothing_to_alert(tmp_path: Path):
    config = _make_config(tmp_path)
    state = ew.default_state()
    job_id = "1a2b3c4d5e6f7890abcd"
    wakes: list[dict[str, Any]] = []
    now = [1_700_000_000.0]

    def fetch():
        jobs = [{"jobId": job_id, "status": "RUNNING"}]
        tasks = {
            job_id: [
                {
                    "jobId": job_id,
                    "stage": "correction",
                    "status": "RUNNING",
                    "attempts": 1,
                    "leaseUntil": now[0] + 600,
                }
            ]
        }
        return jobs, tasks

    def failing_discord(_msg: str) -> int:
        raise ew.WatchError("missing or unreadable discord webhook file")

    # First tick and wake tick both succeed even though Discord would fail if called.
    res1 = ew.run_tick(
        config=config,
        state=state,
        fetch_jobs=fetch,
        send_wake=lambda p: (wakes.append(p), 200)[1],
        send_discord=failing_discord,
        now_fn=lambda: now[0],
    )
    assert res1.errors == []

    now[0] += 200
    res2 = ew.run_tick(
        config=config,
        state=state,
        fetch_jobs=fetch,
        send_wake=lambda p: (wakes.append(p), 200)[1],
        send_discord=failing_discord,
        now_fn=lambda: now[0],
    )
    assert res2.errors == []
    assert res2.woke_count == 1
    assert len(wakes) == 1
