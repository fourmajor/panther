#!/usr/bin/env python3
"""Build or iterate a procedural recap session with the Antigravity CLI (agy) on Gemini 4 Neon.

The session code (timeline, lines, scene, score) is written by the unmodified, official agy
binary in headless mode, signed in with the owner's own Antigravity plan. Inference runs on
that plan's quota; nothing here calls a paid model API. Rendering stays plain code (npm run render).

  python3 tools/agent.py run --session sessions/<name> [--resume]      one agent pass
  python3 tools/agent.py worker --spool DIR                             one spool tick (systemd timer)
  python3 tools/agent.py alert --unit-failure [--spool DIR]             OnFailure=: report the unit down
  python3 tools/agent.py alert --test [--spool DIR]                     send one test alert (details.test)

Environment:
  AGY                  agy binary (default: agy on PATH)
  AGENT_MODEL          gemini-4-neon-low|medium|high|xhigh (default gemini-4-neon-medium)
  AGENT_TIMEOUT        agy --print-timeout (default 45m)
  AGENT_MIN_REMAINING  refuse to start below this Gemini quota percentage remaining (default 25)
  CREDENTIALS_DIRECTORY  set by systemd (LoadCredential): holds site-outage-webhook.env
  PANTHER_WEBHOOK_CREDENTIAL_FILE  by-hand fallback credential file
                         (default ~/.local/share/panther-creds/site-outage-webhook.env)

Alerts go to the site-outage ops webhook (Authorization: Bearer <SITE_OUTAGE_WEBHOOK_KEY>). The URL and
key are never logged. A small state file in the spool suppresses repeats; recovery is sent once.

Exit codes: 0 done (or nothing to do), 1 failed, 3 agy needs a sign-in, 4 quota too low (retry later).
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PROMPT = ROOT / "agent-prompt.md"
DEFAULT_MODEL = "gemini-4-neon-medium"
MODEL_RE = re.compile(r"^gemini-4-neon-(low|medium|high|xhigh)$")
OK, FAILED, AUTH, QUOTA = 0, 1, 3, 4
# Credentials that would move billing off the plan (API keys) or give the agent cloud access.
STRIP_EXACT = {
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_CLOUD_PROJECT",
    "OPENROUTER_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "XAI_API_KEY",
    "PANTHER_WEBHOOK_CREDENTIAL_FILE",
    "CREDENTIALS_DIRECTORY",
    "SITE_OUTAGE_WEBHOOK_URL",
    "SITE_OUTAGE_WEBHOOK_KEY",
    "PANTHER_SESSION_CREDENTIAL_FILE",
}
STRIP_PREFIX = ("AWS_",)
MEM_FLOOR_KIB = 1536 * 1024
LOCK = Path.home() / ".local/state/panther/workers.lock"


class Stop(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def model():
    chosen = os.environ.get("AGENT_MODEL", DEFAULT_MODEL)
    if not MODEL_RE.match(chosen):
        raise Stop(FAILED, f"AGENT_MODEL {chosen!r} is not a Gemini 4 Neon model; refusing.")
    return chosen


def child_env():
    return {
        k: v
        for k, v in os.environ.items()
        if k not in STRIP_EXACT and not k.startswith(STRIP_PREFIX)
    }


def agy():
    return os.environ.get("AGY", "agy")


def remaining(usage_text):
    """Lowest 'Gemini ... Remaining NN%' reading from 'agy usage', or None if absent."""
    values = [
        int(m.group(1))
        for line in usage_text.splitlines()
        if "gemini" in line.lower() and "remaining" in line.lower()
        for m in [re.search(r"(\d+)%", line)]
        if m
    ]
    return min(values) if values else None


def preflight(env):
    status = subprocess.run([agy(), "login", "--status"], env=env, capture_output=True, text=True)
    if status.returncode != 0:
        raise Stop(AUTH, "agy is not signed in; run 'agy login --no-browser' on this host.")
    usage = subprocess.run([agy(), "usage"], env=env, capture_output=True, text=True, timeout=120)
    left = remaining(usage.stdout)
    if left is None:
        raise Stop(FAILED, "Could not read Gemini quota from 'agy usage'.")
    floor = int(os.environ.get("AGENT_MIN_REMAINING", "25"))
    if left < floor:
        raise Stop(QUOTA, f"Gemini quota remaining {left}% is below {floor}%; waiting.")
    return left


def prompt_for(session, resume):
    text = PROMPT.read_text(encoding="utf-8")
    mode = "iterate" if resume else "build"
    return text.replace("{{SESSION}}", str(session)).replace("{{MODE}}", mode)


def run_session(session, resume=False):
    session = Path(session).resolve()
    if not (session / "brief.md").is_file():
        raise Stop(FAILED, f"{session} has no brief.md")
    chosen, env = model(), child_env()
    preflight(env)
    logs = session / "out" / "agent"
    logs.mkdir(parents=True, exist_ok=True)
    state = logs / "conversation.json"
    command = [
        agy(),
        "-p",
        prompt_for(session, resume),
        "--model",
        chosen,
        "--output-format",
        "stream-json",
        "--print-timeout",
        os.environ.get("AGENT_TIMEOUT", "45m"),
        "--dangerously-skip-permissions",
        "--sandbox",
        "--add-dir",
        str(session),
    ]
    if resume and state.is_file():
        command += ["--conversation", json.loads(state.read_text())["conversation_id"]]
    log = logs / time.strftime("%Y%m%dT%H%M%SZ.jsonl", time.gmtime())
    with open(log, "w", encoding="utf-8") as out:
        proc = subprocess.run(
            command,
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.PIPE,
            text=True,
        )
    result = None
    for line in log.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("event") == "result":
            result = event["result"]
    if result and result.get("conversation_id"):
        state.write_text(
            json.dumps({"conversation_id": result["conversation_id"], "model": chosen})
        )
    if "authentication required" in (proc.stderr or "").lower():
        raise Stop(AUTH, "agy reported 'authentication required'.")
    if proc.returncode != 0 or not result or result.get("status") != "SUCCESS":
        raise Stop(FAILED, f"agy pass failed (exit {proc.returncode}); see {log}")
    return {"log": str(log), "model": chosen, "usage": result.get("usage")}


def render(session):
    env = child_env()
    env["SESSION"] = str(Path(session).resolve())
    proc = subprocess.run(
        ["npm", "run", "render"],
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=4 * 3600,
    )
    (Path(session) / "out").mkdir(exist_ok=True)
    (Path(session) / "out" / "render.log").write_text(proc.stdout + proc.stderr, encoding="utf-8")
    if proc.returncode != 0:
        raise Stop(FAILED, f"render failed (exit {proc.returncode}); see out/render.log")


CREDENTIAL_NAME = "site-outage-webhook.env"
CHECK = "panther-video-worker"
STATE_FILE = "alert-state.json"
LEVELS = {"down": "critical", "degraded": "warning", "up": "info"}


def credential_path():
    creds = os.environ.get("CREDENTIALS_DIRECTORY")
    if creds and (Path(creds) / CREDENTIAL_NAME).is_file():
        return Path(creds) / CREDENTIAL_NAME
    override = os.environ.get("PANTHER_WEBHOOK_CREDENTIAL_FILE")
    return (
        Path(override) if override else Path.home() / ".local/share/panther-creds" / CREDENTIAL_NAME
    )


def parse_env_file(text):
    values = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def webhook_config():
    # (url, key) from the credential file, or None. Never prints the values.
    path = credential_path()
    try:
        values = parse_env_file(path.read_text(encoding="utf-8"))
    except OSError:
        return None
    url = values.get("SITE_OUTAGE_WEBHOOK_URL") or values.get("WEBHOOK_URL") or values.get("URL")
    key = values.get("SITE_OUTAGE_WEBHOOK_KEY") or values.get("VALKYRIE_WEBHOOK_SECRET")
    return (url, key) if url and key else None


def post(status, severity, summary, details):
    config = webhook_config()
    if not config:
        print("alert skipped: no webhook credential configured", file=sys.stderr)
        return False
    url, key = config
    payload = {
        "source": "kiwi",
        "check": CHECK,
        "status": status,
        "severity": severity,
        "summary": summary[:200],
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "details": details,
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return 200 <= response.status < 300
    except urllib.error.HTTPError as exc:
        print(f"alert failed: HTTP {exc.code}", file=sys.stderr)
    except (OSError, ValueError) as exc:
        # Exception text can contain the webhook URL, so log only the type.
        print(f"alert failed: {type(exc).__name__}", file=sys.stderr)
    return False


def read_state(spool):
    """Full state: status, reason (job-failed, unit-failure, sign-in, quota) and jobFailed, which
    stays set until a later job succeeds."""
    try:
        data = json.loads((Path(spool) / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data.setdefault("status", "up")
    data.setdefault("reason", None)
    data.setdefault("jobFailed", data["reason"] == "job-failed")
    return data


def write_state(spool, status, reason=None, job_failed=False):
    path = Path(spool) / STATE_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(
            {
                "status": status,
                "reason": reason,
                "jobFailed": job_failed,
                "since": datetime.now(timezone.utc).isoformat(),
            }
        )
    )
    os.replace(tmp, path)


def report(spool, status, summary, details=None, reason=None):
    # Post on a change to down/degraded, and once on recovery to up; repeats are suppressed.
    state = read_state(spool)
    previous = state["status"]
    job_failed = state["jobFailed"] or reason == "job-failed"
    if status == "up":
        job_failed = False
    if status == previous:
        if job_failed and not state["jobFailed"]:
            write_state(spool, status, state["reason"], True)  # needs a later success to recover
        return False
    if status == "up":
        summary = f"Panther video worker recovered: {summary}"
    sent = post(status, LEVELS[status], summary, {"host": os.uname().nodename, **(details or {})})
    if sent:
        write_state(spool, status, reason if status != "up" else None, job_failed)
    return sent


def idle_recovery(spool):
    """Empty inbox: a unit failure recovers on a clean tick; a failed job waits for a later success;
    degraded recovers once sign-in and quota are fine again."""
    state = read_state(spool)
    status, reason = state["status"], state["reason"]
    if status == "up":
        return
    if state["jobFailed"] or (status == "down" and reason != "unit-failure"):
        return  # a failed job recovers only when a later job succeeds
    if status == "degraded":
        try:
            preflight(child_env())
        except (Stop, OSError, subprocess.TimeoutExpired):
            return
    report(spool, "up", "tick completed cleanly", {"reason": "idle", "after": reason or status})


def memory_ok():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) >= MEM_FLOOR_KIB
    return True


def worker_tick(spool):
    """Claim the oldest inbox job, run an agent pass and a render, file it under done/ or failed/."""
    spool = Path(spool).resolve()
    for name in ("inbox", "running", "done", "failed"):
        (spool / name).mkdir(parents=True, exist_ok=True, mode=0o700)
    jobs = sorted(
        (p for p in (spool / "inbox").iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime
    )
    if not jobs:
        if memory_ok():
            idle_recovery(spool)
        return OK
    if not memory_ok():
        print(
            "MemAvailable is below 1.5 GiB; leaving this tick for the household.", file=sys.stderr
        )
        return OK
    LOCK.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = os.open(LOCK, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Another Kiwi worker holds the shared lock.", file=sys.stderr)
        return OK
    try:
        return _claim(spool, jobs[0])
    finally:
        os.close(lock)


def _claim(spool, inbox_job):
    job = spool / "running" / inbox_job.name
    os.rename(inbox_job, job)
    resume = (job / "out" / "agent" / "conversation.json").is_file()
    try:
        summary = run_session(job, resume=resume)
        render(job)
    except Stop as stop:
        if stop.code in (AUTH, QUOTA):
            os.rename(job, spool / "inbox" / job.name)  # keep the job; retry on a later tick
            reason = "sign-in" if stop.code == AUTH else "quota"
            report(
                spool,
                "degraded",
                f"Panther video worker waiting ({reason}): {stop}",
                {"reason": reason, "job": job.name},
                reason=reason,
            )
            print(stop, file=sys.stderr)
            return stop.code
        shutil.move(str(job), str(spool / "failed" / job.name))
        report(
            spool,
            "down",
            f"Panther video job {job.name} failed: {stop}",
            {"reason": "job-failed", "job": job.name},
            reason="job-failed",
        )
        print(stop, file=sys.stderr)
        return FAILED
    shutil.move(str(job), str(spool / "done" / job.name))
    summary["log"] = summary["log"].replace(str(job), str(spool / "done" / job.name), 1)
    print(json.dumps({"job": job.name, **summary}))
    report(spool, "up", f"job {job.name} completed", {"reason": "job-done", "job": job.name})
    return OK


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("run")
    one.add_argument("--session", required=True)
    one.add_argument("--resume", action="store_true")
    tick = sub.add_parser("worker")
    tick.add_argument("--spool", required=True)
    note = sub.add_parser("alert")
    note.add_argument("--spool", default=str(Path.home() / "panther-procedural-video/spool"))
    kind = note.add_mutually_exclusive_group(required=True)
    kind.add_argument("--unit-failure", action="store_true")
    kind.add_argument("--test", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "alert":
        spool = Path(args.spool).resolve()
        spool.mkdir(parents=True, exist_ok=True, mode=0o700)
        if args.test:
            ok = post(
                "up",
                "info",
                "Panther video worker test alert",
                {"host": os.uname().nodename, "test": True},
            )
        else:
            report(
                spool,
                "down",
                "panther-procedural-video.service failed",
                {"reason": "unit-failure"},
                reason="unit-failure",
            )
            ok = True
        return OK if ok else FAILED
    try:
        if args.command == "run":
            print(json.dumps(run_session(args.session, args.resume)))
            return OK
        return worker_tick(args.spool)
    except Stop as stop:
        print(stop, file=sys.stderr)
        return stop.code


if __name__ == "__main__":
    raise SystemExit(main())
