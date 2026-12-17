"""Idle backoff for job-polling workers.

An idle claim poll costs an API request, a Lambda invocation and a read of the job
partition. Waiting longer while nothing is queued keeps idle cost near zero; any
claimed job resets the wait. The longest wait stays under the pipeline watcher's
20-minute heartbeat window, so an idle worker is never reported offline.
"""

import json
import os
from pathlib import Path
import sys
import time

FIRST_WAIT = 60
LONGEST_WAIT = 600
SLEEP_CHUNK = 15
PAUSE_DRIFT_SECONDS = 60
STATE_FILE = "idle-backoff.json"


def idle_wait(idle_polls):
    """Seconds to wait after the nth consecutive empty claim: 60, 120, 240, 480, then 600."""
    if idle_polls <= 0:
        return 0
    return min(LONGEST_WAIT, FIRST_WAIT * 2 ** (idle_polls - 1))


def sleep(
    seconds,
    *,
    chunk=SLEEP_CHUNK,
    pause_threshold=PAUSE_DRIFT_SECONDS,
    monotonic=None,
    wall=None,
    sleeper=None,
    log=None,
):
    """Sleep up to ``seconds`` in short chunks, returning early after a VM pause/host suspend."""
    if seconds <= 0:
        return False
    monotonic = time.monotonic if monotonic is None else monotonic
    wall = time.time if wall is None else wall
    sleeper = time.sleep if sleeper is None else sleeper
    start_mono = monotonic()
    start_wall = wall()
    deadline = start_mono + seconds
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            return False
        sleeper(min(chunk, remaining))
        drift = (wall() - start_wall) - (monotonic() - start_mono)
        if drift >= pause_threshold:
            message = f"Resumed after ~{int(round(drift))} s pause; polling now."
            if log is not None:
                log(message)
            else:
                print(message, file=sys.stderr, flush=True)
            return True


def _read(root):
    try:
        state = json.loads((Path(root) / STATE_FILE).read_text(encoding="utf-8"))
        return int(state.get("idlePolls", 0)), float(state.get("nextPollAt", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return 0, 0.0


def _write(root, idle_polls, next_poll_at):
    path = Path(root) / STATE_FILE
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"idlePolls": idle_polls, "nextPollAt": next_poll_at}), encoding="utf-8")
    os.replace(temporary, path)


def due(root, now=None):
    """For one-shot ticks (systemd timers): is this tick allowed to poll yet?"""
    _idle, next_poll_at = _read(root)
    return (time.time() if now is None else now) >= next_poll_at


def record(root, claimed, now=None):
    """Remember the outcome of a one-shot poll and return the seconds until the next poll."""
    now = time.time() if now is None else now
    idle_polls, _next = _read(root)
    idle_polls = 0 if claimed else idle_polls + 1
    wait = idle_wait(idle_polls)
    _write(root, idle_polls, now + wait)
    return wait
