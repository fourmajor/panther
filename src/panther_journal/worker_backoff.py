"""Idle backoff for job-polling workers.

An idle claim poll costs an API request, a Lambda invocation and a read of the job
partition. Waiting longer while nothing is queued keeps idle cost near zero; any
claimed job resets the wait. The longest wait stays under the pipeline watcher's
20-minute heartbeat window, so an idle worker is never reported offline.
"""

import json
import os
from pathlib import Path
import time

FIRST_WAIT = 60
LONGEST_WAIT = 600
STATE_FILE = "idle-backoff.json"


def idle_wait(idle_polls):
    """Seconds to wait after the nth consecutive empty claim: 60, 120, 240, 480, then 600."""
    if idle_polls <= 0:
        return 0
    return min(LONGEST_WAIT, FIRST_WAIT * 2 ** (idle_polls - 1))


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
