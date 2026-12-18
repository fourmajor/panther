#!/usr/bin/env python3
"""Watch Panther editorial jobs and wake the writer or alert Discord when stuck.

Stdlib-only tool designed to run from a systemd user timer every few minutes.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

TERMINAL_JOB_STATUSES = frozenset({"FAILED", "READY_FOR_VIDEO_DISCUSSION", "NOVEL_READY"})
SUBPROCESS_TIMEOUT_SECONDS = 60
HTTP_TIMEOUT_SECONDS = 20
USER_AGENT = "panther-editorial-watch/1"

FetchJobsFn = Callable[[], tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]]
SendWakeFn = Callable[[dict[str, Any]], int]
SendDiscordFn = Callable[[str], int]
NowFn = Callable[[], float]


class WatchError(RuntimeError):
    """Sanitized operational error (never includes secrets, URLs, or CLI payloads)."""


@dataclass(frozen=True)
class Config:
    config_dir: Path
    state_file: Path
    wake_webhook_url: str
    wake_secret_file: Path
    discord_webhook_file: Path
    credentials_directory: Path | None
    panther_bin: str
    grace_seconds: int
    rewake_seconds: int
    stuck_seconds: int
    failures_before_alert: int
    jobs_fixture: Path | None

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        source = os.environ if env is None else env
        config_dir = Path(
            source.get("WATCH_CONFIG_DIR") or "~/.config/panther-editorial-watch"
        ).expanduser()
        state_file = Path(
            source.get("WATCH_STATE_FILE") or "~/.local/state/panther-editorial-watch/state.json"
        ).expanduser()
        wake_secret_raw = source.get("WAKE_SECRET_FILE")
        wake_secret_file = (
            Path(wake_secret_raw).expanduser()
            if wake_secret_raw
            else config_dir / "webhook-signing-secret"
        )
        discord_raw = source.get("DISCORD_WEBHOOK_FILE")
        discord_webhook_file = (
            Path(discord_raw).expanduser() if discord_raw else config_dir / "discord-webhook.url"
        )
        creds_raw = source.get("CREDENTIALS_DIRECTORY")
        credentials_directory = Path(creds_raw) if creds_raw else None
        fixture_raw = source.get("WATCH_JOBS_FIXTURE")
        jobs_fixture = Path(fixture_raw).expanduser() if fixture_raw else None

        return cls(
            config_dir=config_dir,
            state_file=state_file,
            wake_webhook_url=(source.get("WAKE_WEBHOOK_URL") or "").strip(),
            wake_secret_file=wake_secret_file,
            discord_webhook_file=discord_webhook_file,
            credentials_directory=credentials_directory,
            panther_bin=(source.get("PANTHER_BIN") or "panther").strip() or "panther",
            grace_seconds=_parse_int_env(source, "WATCH_GRACE_SECONDS", 180),
            rewake_seconds=_parse_int_env(source, "WATCH_REWAKE_SECONDS", 7200),
            stuck_seconds=_parse_int_env(source, "WATCH_STUCK_SECONDS", 21600),
            failures_before_alert=_parse_int_env(source, "WATCH_FAILURES_BEFORE_ALERT", 3),
            jobs_fixture=jobs_fixture,
        )


def _parse_int_env(env: dict[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise WatchError(f"invalid integer for {name}") from exc
    if value < 0:
        raise WatchError(f"{name} must be non-negative")
    return value


def sign(secret: str | bytes, timestamp: int | str, body: bytes | str) -> str:
    """Compute X-Panther-Signature header value: t=<ts>,v1=<hex HMAC-SHA256>."""
    key = secret.strip().encode("utf-8") if isinstance(secret, str) else secret.strip()
    body_bytes = body.encode("utf-8") if isinstance(body, str) else body
    ts = str(int(timestamp))
    message = f"{ts}.".encode("utf-8") + body_bytes
    digest = hmac.new(key, message, hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


def short_id(job_id: str) -> str:
    return job_id[:12]


def format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h{minutes:02d}m"
    if minutes > 0:
        return f"{minutes}m{secs:02d}s"
    return f"{secs}s"


def parse_timestamp(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            pass
        try:
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            return datetime.fromisoformat(text).timestamp()
        except ValueError:
            return None
    return None


def is_live_lease(task: dict[str, Any], now: float) -> bool:
    if task.get("status") != "RUNNING":
        return False
    lease_until = parse_timestamp(task.get("leaseUntil"))
    return lease_until is not None and lease_until > now


def is_deferred(task: dict[str, Any], now: float) -> bool:
    if task.get("status") != "QUEUED":
        return False
    not_before = parse_timestamp(task.get("notBefore"))
    if not_before is None or not_before <= now:
        return False
    attempts = task.get("attempts")
    try:
        return int(attempts) > 0
    except (TypeError, ValueError):
        return False


def task_key(job_id: str, stage: str, attempts: Any) -> str:
    return f"{job_id}:{stage}:{attempts}"


def default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "tasks": {},
        "incidents": {},
        "consecutiveFailures": 0,
    }


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return default_state()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WatchError(f"failed to read state file: {type(exc).__name__}") from exc
    if not isinstance(raw, dict):
        raise WatchError("invalid state file: expected JSON object")
    state = default_state()
    if isinstance(raw.get("tasks"), dict):
        state["tasks"] = dict(raw["tasks"])
    if isinstance(raw.get("incidents"), dict):
        state["incidents"] = dict(raw["incidents"])
    failures = raw.get("consecutiveFailures", 0)
    if isinstance(failures, int) and failures >= 0:
        state["consecutiveFailures"] = failures
    return state


def save_state(path: Path, state: dict[str, Any]) -> None:
    parent = path.parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(parent, 0o700)
    except OSError:
        pass
    payload = json.dumps(state, sort_keys=True, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".state.", suffix=".tmp", dir=str(parent))
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except OSError as exc:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise WatchError(f"failed to write state file: {type(exc).__name__}") from exc
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_secret_file(path: Path, label: str) -> str:
    try:
        content = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise WatchError(f"missing or unreadable {label}") from exc
    if not content:
        raise WatchError(f"empty {label}")
    return content


def resolve_discord_webhook_url(config: Config) -> str:
    if config.credentials_directory is not None:
        cred_path = config.credentials_directory / "discord-webhook.url"
        if cred_path.is_file():
            return _read_secret_file(cred_path, "discord webhook credential")
    return _read_secret_file(config.discord_webhook_file, "discord webhook file")


def resolve_wake_config(config: Config) -> tuple[str, str]:
    if not config.wake_webhook_url:
        raise WatchError("missing WAKE_WEBHOOK_URL")
    secret = _read_secret_file(config.wake_secret_file, "wake signing secret")
    return config.wake_webhook_url, secret


def _run_panther_json(panther_bin: str, args: list[str]) -> dict[str, Any]:
    cmd = [panther_bin, *args]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise WatchError(f"panther CLI timed out after {SUBPROCESS_TIMEOUT_SECONDS}s") from exc
    except OSError as exc:
        raise WatchError(f"failed to execute panther CLI: {type(exc).__name__}") from exc
    if result.returncode != 0:
        raise WatchError(f"panther CLI exited with status {result.returncode}")
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise WatchError("panther CLI returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise WatchError("panther CLI returned unexpected JSON root")
    return data


def fetch_jobs_from_cli(
    panther_bin: str,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    listing = _run_panther_json(panther_bin, ["editorial", "jobs"])
    jobs = listing.get("jobs")
    if not isinstance(jobs, list):
        raise WatchError("panther CLI jobs response missing jobs list")
    tasks_by_job: dict[str, list[dict[str, Any]]] = {}
    for job in jobs:
        if not isinstance(job, dict):
            continue
        job_id = str(job.get("jobId") or "")
        status = str(job.get("status") or "")
        if not job_id or status in TERMINAL_JOB_STATUSES:
            continue
        detail = _run_panther_json(panther_bin, ["editorial", "jobs", "--job-id", job_id])
        tasks = detail.get("tasks")
        if not isinstance(tasks, list):
            raise WatchError(f"panther CLI detail for job {short_id(job_id)} missing tasks list")
        tasks_by_job[job_id] = [t for t in tasks if isinstance(t, dict)]
    return [j for j in jobs if isinstance(j, dict)], tasks_by_job


def fetch_jobs_from_fixture(
    path: Path,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WatchError(f"failed to read jobs fixture: {type(exc).__name__}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise WatchError("invalid jobs fixture: expected object with jobs list")
    raw_tasks = data.get("tasks") or {}
    if not isinstance(raw_tasks, dict):
        raise WatchError("invalid jobs fixture: tasks must be an object")
    jobs = [j for j in data["jobs"] if isinstance(j, dict)]
    tasks_by_job: dict[str, list[dict[str, Any]]] = {}
    for job in jobs:
        job_id = str(job.get("jobId") or "")
        status = str(job.get("status") or "")
        if not job_id or status in TERMINAL_JOB_STATUSES:
            continue
        entries = raw_tasks.get(job_id, [])
        if not isinstance(entries, list):
            raise WatchError(f"invalid jobs fixture: tasks for {short_id(job_id)} must be a list")
        tasks_by_job[job_id] = [t for t in entries if isinstance(t, dict)]
    return jobs, tasks_by_job


def _post_json(url: str, body: bytes, headers: dict[str, str], label: str) -> int:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
            status = int(resp.status)
    except urllib.error.HTTPError as exc:
        raise WatchError(f"{label} HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise WatchError(f"{label} request failed: {type(exc).__name__}") from exc
    if not 200 <= status < 300:
        raise WatchError(f"{label} HTTP {status}")
    return status


def make_wake_sender(url: str, secret: str, now_fn: NowFn = time.time) -> SendWakeFn:
    def _send(payload: dict[str, Any]) -> int:
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        sig = sign(secret, int(now_fn()), body)
        headers = {
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "X-Panther-Signature": sig,
        }
        return _post_json(url, body, headers, "wake webhook")

    return _send


def make_discord_sender(url: str) -> SendDiscordFn:
    def _send(content: str) -> int:
        forward_to_penelope(["--discord-json", "-", "--source", "kiwi", "--check", "panther-editorial-watch"],
                            json.dumps({"content": content}))
        body = json.dumps({"content": content}, separators=(",", ":")).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        return _post_json(url, body, headers, "discord webhook")

    return _send


def make_lazy_discord_sender(config: Config) -> SendDiscordFn:
    cached: SendDiscordFn | None = None

    def _send(content: str) -> int:
        nonlocal cached
        if cached is None:
            cached = make_discord_sender(resolve_discord_webhook_url(config))
        return cached(content)

    return _send


def build_wake_payload(
    *,
    event: str,
    job_id: str,
    stage: str,
    waiting_seconds: int,
    wake_count: int,
) -> dict[str, Any]:
    return {
        "event": event,
        "jobId": job_id,
        "stage": stage,
        "waitingSeconds": int(waiting_seconds),
        "wakeCount": int(wake_count),
        "source": "editorial-watch",
    }


@dataclass
class TickResult:
    active_jobs: int
    running_tasks: int
    waiting_tasks: int
    woke_count: int
    alert_count: int
    dry_run_lines: list[str]
    errors: list[str]

    def summary_line(self) -> str:
        return (
            f"tick ok: active={self.active_jobs} running={self.running_tasks} "
            f"waiting={self.waiting_tasks} woke={self.woke_count} alerts={self.alert_count}"
        )


def run_tick(
    *,
    config: Config,
    state: dict[str, Any],
    fetch_jobs: FetchJobsFn,
    send_wake: SendWakeFn,
    send_discord: SendDiscordFn,
    now_fn: NowFn = time.time,
    dry_run: bool = False,
) -> TickResult:
    now = float(now_fn())
    jobs, tasks_by_job = fetch_jobs()

    active_job_ids: set[str] = set()
    job_statuses: dict[str, str] = {}
    for job in jobs:
        job_id = str(job.get("jobId") or "")
        if not job_id:
            continue
        status = str(job.get("status") or "")
        job_statuses[job_id] = status
        if status not in TERMINAL_JOB_STATUSES:
            active_job_ids.add(job_id)

    live_tasks: dict[str, dict[str, Any]] = {}
    deferred_stages: set[tuple[str, str]] = set()
    for job_id in sorted(active_job_ids):
        for task in tasks_by_job.get(job_id, []):
            stage = str(task.get("stage") or "")
            if not stage:
                continue
            if is_live_lease(task, now):
                attempts = task.get("attempts", 0)
                key = task_key(job_id, stage, attempts)
                live_tasks[key] = {
                    "jobId": job_id,
                    "stage": stage,
                    "attempts": attempts,
                }
            elif is_deferred(task, now):
                deferred_stages.add((job_id, stage))

    tasks_state: dict[str, dict[str, Any]] = state.setdefault("tasks", {})
    incidents: dict[str, dict[str, Any]] = state.setdefault("incidents", {})

    waiting_count = 0
    woke_count = 0
    alert_count = 0
    dry_run_lines: list[str] = []
    errors: list[str] = []

    # 1. Track live-leased tasks and send wakes when waiting.
    for key, info in sorted(live_tasks.items()):
        entry = tasks_state.get(key)
        if entry is None:
            entry = {
                "jobId": info["jobId"],
                "stage": info["stage"],
                "attempts": info["attempts"],
                "firstSeen": int(now),
                "lastSeen": int(now),
                "lastWake": None,
                "wakeCount": 0,
            }
            if not dry_run:
                tasks_state[key] = entry
        elif not dry_run:
            entry["lastSeen"] = int(now)

        first_seen = float(entry["firstSeen"])
        waiting_seconds = int(max(0, now - first_seen))
        if waiting_seconds < config.grace_seconds:
            continue

        waiting_count += 1
        last_wake = entry.get("lastWake")
        wake_count = int(entry.get("wakeCount") or 0)

        should_wake = False
        if wake_count == 0 or last_wake is None:
            should_wake = True
        elif now - float(last_wake) >= config.rewake_seconds:
            should_wake = True

        if should_wake:
            next_count = wake_count + 1
            payload = build_wake_payload(
                event="editorial-waiting",
                job_id=info["jobId"],
                stage=info["stage"],
                waiting_seconds=waiting_seconds,
                wake_count=next_count,
            )
            if dry_run:
                dry_run_lines.append(
                    f"would wake: job={short_id(info['jobId'])} stage={info['stage']} "
                    f"waiting={format_duration(waiting_seconds)} wakeCount={next_count}"
                )
                woke_count += 1
            else:
                try:
                    send_wake(payload)
                except WatchError as exc:
                    errors.append(str(exc))
                else:
                    entry["lastWake"] = int(now)
                    entry["wakeCount"] = next_count
                    woke_count += 1

        # Stuck check (still live-leased and waiting >= stuck_seconds after being woken).
        effective_wake_count = int(entry.get("wakeCount") or 0)
        incident_key = f"stuck:{key}"
        if (
            effective_wake_count > 0
            and waiting_seconds >= config.stuck_seconds
            and incident_key not in incidents
        ):
            message = (
                f"Panther editorial: job {short_id(info['jobId'])} stage {info['stage']} "
                f"has waited {format_duration(waiting_seconds)} for the Grok Bot writer "
                f"after {effective_wake_count} wake(s). The writing side looks stuck."
            )
            if dry_run:
                dry_run_lines.append(f"would alert ({incident_key}): {message}")
                alert_count += 1
            else:
                try:
                    send_discord(message)
                except WatchError as exc:
                    errors.append(str(exc))
                else:
                    incidents[incident_key] = {
                        "kind": "stuck",
                        "jobId": info["jobId"],
                        "stage": info["stage"],
                        "taskKey": key,
                        "openedAt": int(now),
                        "wakeCount": effective_wake_count,
                    }
                    alert_count += 1

    # 2. Check previously tracked tasks that are no longer live-leased:
    #    - If woken and now deferred (QUEUED with notBefore > now), open stuck incident.
    #    - Prune keys from state["tasks"] (unless a deferral alert failed and needs retry).
    stale_keys = [k for k in list(tasks_state.keys()) if k not in live_tasks]
    for key in sorted(stale_keys):
        entry = tasks_state[key]
        job_id = str(entry.get("jobId") or "")
        stage = str(entry.get("stage") or "")
        wake_count = int(entry.get("wakeCount") or 0)
        incident_key = f"stuck:{key}"
        keep_for_retry = False

        if wake_count > 0 and (job_id, stage) in deferred_stages and incident_key not in incidents:
            waiting_seconds = int(max(0, now - float(entry.get("firstSeen", now))))
            message = (
                f"Panther editorial: job {short_id(job_id)} stage {stage} "
                f"was deferred after waiting {format_duration(waiting_seconds)} "
                f"and {wake_count} wake(s) without an answer from the Grok Bot writer. "
                f"The writing side looks stuck."
            )
            if dry_run:
                dry_run_lines.append(f"would alert ({incident_key}): {message}")
                alert_count += 1
            else:
                try:
                    send_discord(message)
                except WatchError as exc:
                    errors.append(str(exc))
                    keep_for_retry = True
                else:
                    incidents[incident_key] = {
                        "kind": "stuck",
                        "jobId": job_id,
                        "stage": stage,
                        "taskKey": key,
                        "openedAt": int(now),
                        "wakeCount": wake_count,
                    }
                    alert_count += 1

        if not dry_run and not keep_for_retry:
            tasks_state.pop(key, None)

    # 3. Recover any open stuck:<key> incidents that have cleared.
    for incident_key in sorted(list(incidents.keys())):
        if not incident_key.startswith("stuck:"):
            continue
        inc = incidents[incident_key]
        job_id = str(inc.get("jobId") or "")
        stage = str(inc.get("stage") or "")
        t_key = str(inc.get("taskKey") or incident_key.removeprefix("stuck:"))

        job_status = job_statuses.get(job_id)
        still_active_job = job_id in active_job_ids
        still_stuck = still_active_job and (
            t_key in live_tasks or (job_id, stage) in deferred_stages
        )
        if still_stuck:
            continue

        if job_status in TERMINAL_JOB_STATUSES:
            reason = f"job reached {job_status}"
        else:
            reason = "stage is no longer waiting or deferred"
        message = (
            f"Recovered: Panther editorial job {short_id(job_id)} stage {stage} cleared ({reason})."
        )
        if dry_run:
            dry_run_lines.append(f"would recover ({incident_key}): {message}")
            alert_count += 1
        else:
            try:
                send_discord(message)
            except WatchError as exc:
                errors.append(str(exc))
            else:
                incidents.pop(incident_key, None)
                alert_count += 1

    # 4. If this tick had no errors, reset watcher failure counter and recover watcher incident.
    if not errors:
        if not dry_run:
            state["consecutiveFailures"] = 0
        if "watcher" in incidents:
            message = "Recovered: Panther editorial watch is running normally again."
            if dry_run:
                dry_run_lines.append(f"would recover (watcher): {message}")
                alert_count += 1
            else:
                try:
                    send_discord(message)
                except WatchError as exc:
                    errors.append(str(exc))
                else:
                    incidents.pop("watcher", None)
                    alert_count += 1

    return TickResult(
        active_jobs=len(active_job_ids),
        running_tasks=len(live_tasks),
        waiting_tasks=waiting_count,
        woke_count=woke_count,
        alert_count=alert_count,
        dry_run_lines=dry_run_lines,
        errors=errors,
    )


def handle_unit_failure(
    *,
    config: Config,
    state: dict[str, Any],
    send_discord: SendDiscordFn,
    now_fn: NowFn = time.time,
) -> tuple[bool, str | None]:
    """Increment consecutiveFailures and alert once at threshold.

    Returns (alert_sent, error_message).
    """
    failures = int(state.get("consecutiveFailures") or 0) + 1
    state["consecutiveFailures"] = failures
    incidents: dict[str, dict[str, Any]] = state.setdefault("incidents", {})

    if failures < config.failures_before_alert or "watcher" in incidents:
        return False, None

    message = (
        f"Panther editorial watch has failed {failures} times in a row. "
        f"Inspect with: journalctl --user -u panther-editorial-watch"
    )
    try:
        send_discord(message)
    except WatchError as exc:
        return False, str(exc)

    incidents["watcher"] = {
        "kind": "watcher",
        "openedAt": int(now_fn()),
        "failures": failures,
    }
    return True, None


def _noop_send(_arg: Any) -> int:
    return 200


def _cmd_run(config: Config, dry_run: bool) -> int:
    if config.jobs_fixture is not None:
        fetch_jobs: FetchJobsFn = functools.partial(fetch_jobs_from_fixture, config.jobs_fixture)
    else:
        fetch_jobs = functools.partial(fetch_jobs_from_cli, config.panther_bin)

    if dry_run:
        send_wake: SendWakeFn = _noop_send
        send_discord: SendDiscordFn = _noop_send
    else:
        wake_url, wake_secret = resolve_wake_config(config)
        send_wake = make_wake_sender(wake_url, wake_secret)
        send_discord = make_lazy_discord_sender(config)

    state = load_state(config.state_file)
    result = run_tick(
        config=config,
        state=state,
        fetch_jobs=fetch_jobs,
        send_wake=send_wake,
        send_discord=send_discord,
        dry_run=dry_run,
    )
    if not dry_run:
        save_state(config.state_file, state)

    for line in result.dry_run_lines:
        print(line)
    if result.errors:
        print(f"editorial watch failed: {'; '.join(result.errors)}", file=sys.stderr)
        return 1
    print(result.summary_line())
    return 0


def _cmd_unit_failure(config: Config) -> int:
    try:
        state = load_state(config.state_file)
    except WatchError as exc:
        print(f"unit-failure state load error: {exc}", file=sys.stderr)
        state = default_state()

    try:
        discord_url = resolve_discord_webhook_url(config)
        send_discord: SendDiscordFn = make_discord_sender(discord_url)
    except WatchError as exc:
        err_msg = str(exc)

        def _missing_discord(_content: str) -> int:
            raise WatchError(err_msg)

        send_discord = _missing_discord

    alert_sent, error = handle_unit_failure(
        config=config,
        state=state,
        send_discord=send_discord,
    )
    try:
        save_state(config.state_file, state)
    except WatchError as exc:
        print(f"unit-failure state save error: {exc}", file=sys.stderr)
    except OSError as exc:
        print(f"unit-failure state save error: {type(exc).__name__}", file=sys.stderr)

    if error is not None:
        print(f"unit-failure discord alert failed: {error}", file=sys.stderr)
    else:
        print(
            f"unit-failure recorded: consecutiveFailures={state['consecutiveFailures']} "
            f"alerted={int(alert_sent)}"
        )
    return 0


def _cmd_test_alert(config: Config) -> int:
    discord_url = resolve_discord_webhook_url(config)
    send_discord = make_discord_sender(discord_url)
    status1 = send_discord("[TEST ONLY] Panther editorial watch alert test: ignore")
    time.sleep(2)
    status2 = send_discord("[TEST ONLY] recovery: Panther editorial watch alert test cleared")
    print(f"test-alert ok: alert={status1} recovery={status2}")
    return 0


def _cmd_test_wake(config: Config) -> int:
    wake_url, wake_secret = resolve_wake_config(config)
    send_wake = make_wake_sender(wake_url, wake_secret)
    payload = build_wake_payload(
        event="editorial-watch-test",
        job_id="test",
        stage="test",
        waiting_seconds=0,
        wake_count=1,
    )
    status = send_wake(payload)
    print(status)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="editorial_watch.py",
        description="Watch Panther editorial jobs and wake the writer or alert Discord.",
    )
    sub = parser.add_subparsers(dest="command")

    run_parser = sub.add_parser("run", help="Run one watch tick (default).")
    run_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read data and print planned actions without sending requests or writing state.",
    )
    sub.add_parser("unit-failure", help="Handle systemd OnFailure= for the main watch unit.")
    sub.add_parser("test-alert", help="Send a test Discord alert and recovery (no state changes).")
    sub.add_parser("test-wake", help="Send one signed test wake and print only its HTTP status.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    command = args.command or "run"
    try:
        config = Config.from_env()
        if command == "run":
            return _cmd_run(config, dry_run=bool(getattr(args, "dry_run", False)))
        if command == "unit-failure":
            return _cmd_unit_failure(config)
        if command == "test-alert":
            return _cmd_test_alert(config)
        if command == "test-wake":
            return _cmd_test_wake(config)
        raise WatchError(f"unknown command: {command}")
    except WatchError as exc:
        print(f"editorial watch error: {exc}", file=sys.stderr)
        return 1


# --- Penelope all-alerts copy (additive, best-effort; never affects Discord/Valkyrie delivery) ---
PENELOPE_FORWARD_HELPER = "/usr/local/lib/penelope-alerts/penelope_alert_forward.py"


def forward_to_penelope(args_list, stdin_text=None) -> None:
    """Run the shared forward helper. Never raises; the helper itself always exits 0."""
    try:
        if not os.path.exists(PENELOPE_FORWARD_HELPER):
            return
        subprocess.run(
            [sys.executable, PENELOPE_FORWARD_HELPER, *args_list],
            input=stdin_text.encode("utf-8") if stdin_text is not None else None,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
            check=False,
        )
    except Exception:
        pass


if __name__ == "__main__":
    raise SystemExit(main())

