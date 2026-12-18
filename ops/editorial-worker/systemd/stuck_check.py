#!/usr/bin/env python3
"""Check whether the systemd user editorial worker is stuck, restart it, and alert on repeats.

Runs from the release virtualenv (for Panther API calls) on a 5-minute systemd user timer,
and also provides ``alert --unit-failure`` for the worker unit's OnFailure= handler.

Never prints secrets or webhook URLs. Prints one JSON line per run.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.request

DEFAULT_UNIT = "panther-editorial-worker.service"
FAIL_RE = re.compile(r"Claim refused|Could not reach Panther")


def _env_int(name, default):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _parse_seen_at(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            val = float(text)
            return val if val > 0 else None
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def fetch_health(game_id, now):
    """Query Panther's session-pipeline view for the editorial worker's status and age."""
    if not game_id:
        return None, None
    from panther_journal import cloud

    config = cloud.configuration()
    data = cloud.api(
        config,
        "GET",
        "/workflows",
        params={"gameId": game_id, "view": "session-pipeline"},
    )
    for row in data.get("workers") or []:
        if row.get("id") == "editorial":
            status = row.get("status")
            seen = _parse_seen_at(row.get("seenAt"))
            age = max(0, int(now - seen)) if seen is not None else None
            return status, age
    return None, None


def unit_is_active(unit):
    result = subprocess.run(
        ["systemctl", "--user", "is-active", unit],
        capture_output=True,
        text=True,
    )
    state = result.stdout.strip() or result.stderr.strip() or f"exit-{result.returncode}"
    return state == "active", state


def unit_active_since(unit, run=subprocess.run):
    """Return the current run's ActiveEnterTimestamp, or None if unavailable."""
    result = run(
        ["systemctl", "--user", "show", "-p", "ActiveEnterTimestamp", "--value", unit],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return None
    since = result.stdout.strip()
    if not since or since.casefold() == "n/a":
        return None
    return since


def journalctl_args(unit, since, limit=200):
    return ["journalctl", "--user", "-u", unit, "--since", since, "-n", str(limit), "-o", "cat"]


def read_journal_lines(unit, limit=200, run=subprocess.run):
    since = unit_active_since(unit, run=run)
    if not since:
        return []
    result = run(journalctl_args(unit, since, limit=limit), capture_output=True, text=True)
    if result.returncode != 0:
        return []
    return result.stdout.splitlines()


def trailing_fail_run(lines):
    non_empty = [line for line in lines if line.strip()]
    run = 0
    for line in reversed(non_empty):
        if FAIL_RE.search(line):
            run += 1
        else:
            break
    return run


def busy(jobs_dir, now, *, stuck_age, pending_max):
    """True-ish reason string while mid-stage work or a pending agent request is active."""
    newest = 0.0
    pending = False
    try:
        tops = [entry for entry in os.scandir(jobs_dir) if entry.is_dir(follow_symlinks=False)]
    except OSError:
        return None
    for top in tops:
        for root, _dirs, files in os.walk(top.path):
            names = set(files)
            if top.name == "agent-requests" and "request.json" in names and "answer.json" not in names:
                try:
                    if now - os.stat(os.path.join(root, "request.json")).st_mtime < pending_max:
                        pending = True
                except OSError:
                    pass
            for name in files:
                try:
                    newest = max(newest, os.stat(os.path.join(root, name)).st_mtime)
                except OSError:
                    pass
    if pending:
        return "pending agent request"
    if newest > 0 and (now - newest) < stuck_age:
        return f"job files changed {int(now - newest)}s ago"
    return None


def _read_int(path, default=0):
    try:
        return int(Path(path).read_text(encoding="utf-8").strip() or default)
    except (OSError, ValueError):
        return default


def send_alert(text, dry_run=False, webhook_file=None):
    if dry_run:
        return "dry-run"
    forward_to_penelope(["--discord-json", "-", "--source", "kiwi", "--check", "panther-editorial-stuck"],
                        json.dumps({"content": text}))
    raw_path = webhook_file if webhook_file is not None else os.environ.get("PANTHER_DISCORD_WEBHOOK_FILE", "")
    raw_path = str(raw_path).strip()
    if not raw_path:
        return "no-webhook"
    try:
        path = Path(raw_path).expanduser()
        if path.is_symlink() or not path.is_file():
            return "no-webhook"
        url = path.read_text(encoding="utf-8").strip()
        if not url.startswith("https://"):
            return "no-webhook"
        request = urllib.request.Request(
            url,
            data=json.dumps({"content": text[:1900]}).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "panther-editorial-stuck-check"},
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            return f"sent-{response.status}"
    except Exception as exc:  # Never include the URL in logs or output.
        return f"failed-{type(exc).__name__}"


def restart_unit(unit):
    subprocess.run(["systemctl", "--user", "restart", unit], check=True)


def evaluate(
    *,
    state_dir,
    jobs_dir=None,
    unit=DEFAULT_UNIT,
    now=None,
    mono=None,
    dry_run=False,
    do_restart=False,
    active=None,
    health=None,
    log_lines=None,
    restart_fn=None,
    alert_fn=None,
):
    """Evaluate stuck signals, update state (unless dry_run), and return the result dict."""
    stuck_age = _env_int("ENSURE_WORKER_STUCK_AGE", 900)
    restart_gap = _env_int("ENSURE_WORKER_RESTART_GAP", 900)
    loop_lines = _env_int("ENSURE_WORKER_LOOP_LINES", 15)
    alert_after = _env_int("ENSURE_WORKER_ALERT_AFTER", 3)
    pending_max = _env_int("ENSURE_WORKER_PENDING_MAX", 21600)

    now = time.time() if now is None else float(now)
    mono = time.monotonic() if mono is None else float(mono)
    sd = Path(state_dir)
    jd = Path(jobs_dir) if jobs_dir is not None else sd
    count_f = sd / "stuck-restarts"
    last_f = sd / "stuck-last-restart"
    marker = sd / "WORKER-STUCK"
    alerted = sd / "stuck-alert-sent"
    stale_f = sd / "stuck-stale-since"

    restarts = _read_int(count_f, 0)
    last_restart = _read_int(last_f, 0)

    if active is None:
        is_active, unit_state = unit_is_active(unit)
    else:
        is_active = bool(active)
        unit_state = "active" if is_active else "inactive"

    if not is_active:
        return {
            "action": "none",
            "reason": f"unit-not-active ({unit_state})",
            "restarts": restarts,
            "healthStatus": None,
            "healthAge": None,
            "logFailRun": 0,
        }

    if health is None:
        game_id = os.environ.get("PANTHER_HEALTH_GAME_ID", "").strip()
        if game_id:
            try:
                status, age = fetch_health(game_id, now)
            except Exception as exc:
                status, age = f"error-{type(exc).__name__}", None
        else:
            status, age = None, None
    else:
        status, age = health

    lines = read_journal_lines(unit) if log_lines is None else log_lines
    loop = trailing_fail_run(lines)

    out = {
        "action": "none",
        "restarts": restarts,
        "healthStatus": status,
        "healthAge": age,
        "logFailRun": loop,
    }

    reasons = []
    if age is not None and age > stuck_age:
        why = busy(jd, now, stuck_age=stuck_age, pending_max=pending_max)
        if why:
            out["busy"] = why
        else:
            since = _read_int(stale_f, -1)
            if since < 0 or since > mono:
                since = int(mono)
                if not dry_run:
                    sd.mkdir(parents=True, exist_ok=True)
                    stale_f.write_text(str(since), encoding="utf-8")
            ran = int(mono - since)
            if ran >= stuck_age:
                reasons.append(
                    f"Panther last saw editorial {age}s ago ({status}), "
                    f"still stale after {ran}s of host uptime"
                )
            else:
                out["staleUptime"] = ran
    elif not dry_run:
        stale_f.unlink(missing_ok=True)

    if loop >= loop_lines:
        reasons.append(f"worker log ends in {loop} claim-refused/unreachable retries")

    if not reasons:
        if "staleUptime" in out or "busy" in out:
            return out
        if restarts or marker.exists():
            out["reason"] = f"recovered after {restarts} stuck restart(s)"
            if not dry_run:
                for path in (count_f, marker, alerted):
                    path.unlink(missing_ok=True)
        return out

    out["reason"] = "; ".join(reasons)
    sender = send_alert if alert_fn is None else alert_fn
    if restarts >= alert_after and not alerted.exists():
        text = (
            f"Panther editorial worker still stuck after {restarts} automatic restarts: "
            f"{out['reason']}. Supervisor keeps retrying every {restart_gap // 60} min."
        )
        out["alert"] = sender(text, dry_run)
        if not dry_run:
            sd.mkdir(parents=True, exist_ok=True)
            marker.write_text(time.strftime("%Y-%m-%d %H:%M:%S %Z") + " " + text + "\n", encoding="utf-8")
            alerted.write_text(str(out["alert"]) + "\n", encoding="utf-8")

    if now - last_restart < restart_gap:
        out["action"] = "backoff"
        out["nextRestartIn"] = int(restart_gap - (now - last_restart))
    else:
        out["action"] = "restart"
        out["restarts"] = restarts + 1
        if not dry_run:
            sd.mkdir(parents=True, exist_ok=True)
            count_f.write_text(str(restarts + 1), encoding="utf-8")
            last_f.write_text(str(int(now)), encoding="utf-8")
            stale_f.write_text(str(int(mono)), encoding="utf-8")
            if do_restart:
                restarter = restart_unit if restart_fn is None else restart_fn
                restarter(unit)

    return out


def unit_failure_alert(*, unit=DEFAULT_UNIT, dry_run=False, alert_fn=None):
    sender = send_alert if alert_fn is None else alert_fn
    text = (
        f"Panther editorial worker unit ({unit}) failed or hit its restart limit. "
        "Check `systemctl --user status` and `journalctl --user -u panther-editorial-worker.service`."
    )
    status = sender(text, dry_run)
    return {"action": "alert", "reason": "unit-failure", "unit": unit, "alert": status}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "alert":
        parser = argparse.ArgumentParser(prog="stuck_check.py alert")
        parser.add_argument("--unit-failure", action="store_true", required=True)
        parser.add_argument("--unit", default=DEFAULT_UNIT)
        parser.add_argument("--dry-run", action="store_true")
        args = parser.parse_args(argv[1:])
        print(json.dumps(unit_failure_alert(unit=args.unit, dry_run=args.dry_run)))
        return

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=Path.home() / ".local/state/panther/editorial-worker/jobs",
    )
    parser.add_argument("--jobs-dir", type=Path, default=None)
    parser.add_argument("--unit", default=DEFAULT_UNIT)
    parser.add_argument("--restart", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--now", type=float, default=None)
    parser.add_argument("--mono", type=float, default=None)
    args = parser.parse_args(argv)
    result = evaluate(
        state_dir=args.state_dir,
        jobs_dir=args.jobs_dir,
        unit=args.unit,
        now=args.now,
        mono=args.mono,
        dry_run=args.dry_run,
        do_restart=args.restart,
    )
    print(json.dumps(result))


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
    main()

