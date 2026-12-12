#!/usr/bin/env python3
"""Build or iterate a procedural recap session with the Antigravity CLI (agy) on Gemini 4 Neon.

The session code (timeline, lines, scene, score) is written by the unmodified, official agy
binary in headless mode, signed in with the owner's own Antigravity plan. Inference runs on
that plan's quota; nothing here calls a paid model API. Rendering stays plain code (npm run render).

  python3 tools/agent.py run --session sessions/<name> [--resume]      one agent pass
  python3 tools/agent.py worker --spool DIR                             one spool tick (systemd timer)
  python3 tools/agent.py alert "message"                                post to the ops webhook

Environment:
  AGY                  agy binary (default: agy on PATH)
  AGENT_MODEL          gemini-4-neon-low|medium|high|xhigh (default gemini-4-neon-medium)
  AGENT_TIMEOUT        agy --print-timeout (default 45m)
  AGENT_MIN_REMAINING  refuse to start below this Gemini quota percentage remaining (default 25)
  PANTHER_ALERT_WEBHOOK_FILE  worker only: file holding the ops webhook URL (alerts are skipped without it)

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
import time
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
    "PANTHER_ALERT_WEBHOOK_FILE",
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


def alert(message):
    path = os.environ.get("PANTHER_ALERT_WEBHOOK_FILE")
    if not path or not Path(path).is_file():
        print(f"alert (no webhook configured): {message}", file=sys.stderr)
        return
    url = Path(path).read_text(encoding="utf-8").strip()
    body = json.dumps({"source": "panther-procedural-video", "text": message, "content": message})
    request = urllib.request.Request(
        url, data=body.encode(), method="POST", headers={"Content-Type": "application/json"}
    )
    try:
        urllib.request.urlopen(request, timeout=20).close()
    except OSError as exc:
        print(f"alert failed: {exc}", file=sys.stderr)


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
    marker = spool / "auth-alerted"
    resume = (job / "out" / "agent" / "conversation.json").is_file()
    try:
        summary = run_session(job, resume=resume)
        render(job)
    except Stop as stop:
        if stop.code in (AUTH, QUOTA):
            os.rename(job, spool / "inbox" / job.name)  # keep the job; retry on a later tick
            if stop.code == AUTH and not marker.exists():
                alert(f"Panther procedural video worker on {os.uname().nodename}: {stop}")
                marker.touch()
            print(stop, file=sys.stderr)
            return stop.code
        shutil.move(str(job), str(spool / "failed" / job.name))
        alert(f"Panther procedural video job {job.name} failed: {stop}")
        print(stop, file=sys.stderr)
        return FAILED
    marker.unlink(missing_ok=True)
    shutil.move(str(job), str(spool / "done" / job.name))
    summary["log"] = summary["log"].replace(str(job), str(spool / "done" / job.name), 1)
    print(json.dumps({"job": job.name, **summary}))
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
    note.add_argument("message")
    args = parser.parse_args(argv)
    if args.command == "alert":
        alert(args.message)
        return OK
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
