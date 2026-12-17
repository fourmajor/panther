#!/usr/bin/env python3
"""Install, upgrade, or retire the systemd user editorial worker from a clean checkout of main.

Stdlib only. Creates an immutable release under
~/.local/state/panther/editorial-worker/releases/<sha>, atomically swaps the
``current`` symlink, and renders user systemd units into ~/.config/systemd/user/.
Never prints secrets.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

WORKER_UNIT = "panther-editorial-worker.service"
STUCK_SERVICE = "panther-editorial-stuck.service"
STUCK_TIMER = "panther-editorial-stuck.timer"
ALERT_UNIT = "panther-editorial-alert.service"
ALL_UNITS = (WORKER_UNIT, STUCK_SERVICE, STUCK_TIMER, ALERT_UNIT)


def _run(args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def _output(args):
    return subprocess.check_output(args, text=True).strip()


def default_state_dir():
    return Path.home() / ".local/state/panther/editorial-worker"


def default_unit_dir():
    return Path.home() / ".config/systemd/user"


def _unit_path_prefix(state_dir):
    """Use %h-relative paths when state_dir is under HOME, else absolute paths."""
    home = Path.home().resolve()
    resolved = Path(state_dir).expanduser().resolve()
    try:
        rel = resolved.relative_to(home)
        return f"%h/{rel.as_posix()}"
    except ValueError:
        return resolved.as_posix()


def render_units(state_dir=None):
    base = _unit_path_prefix(default_state_dir() if state_dir is None else state_dir)
    current = f"{base}/current"
    jobs = f"{base}/jobs"
    python_bin = f"{current}/venv/bin/python"
    panther_bin = f"{current}/venv/bin/panther"
    scripts = f"{current}/repo/ops/editorial-worker/systemd"
    env_file = "%h/.config/panther-editorial-worker/worker.env"

    worker_service = (
        "[Unit]\n"
        "Description=Panther editorial worker\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n"
        "StartLimitIntervalSec=3600\n"
        "StartLimitBurst=6\n"
        f"OnFailure={ALERT_UNIT}\n"
        "\n"
        "[Service]\n"
        "Type=simple\n"
        f"EnvironmentFile={env_file}\n"
        "Environment=PYTHONUNBUFFERED=1\n"
        f"ExecStartPre={python_bin} {scripts}/session.py\n"
        f"ExecStart={panther_bin} editorial worker --work-dir {jobs}\n"
        "Restart=on-failure\n"
        "RestartSec=60\n"
        "MemoryMax=1G\n"
        "Nice=5\n"
        "KillSignal=SIGTERM\n"
        "TimeoutStopSec=30\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )

    stuck_service = (
        "[Unit]\n"
        "Description=Check whether the Panther editorial worker is stuck\n"
        "After=network-online.target\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"EnvironmentFile={env_file}\n"
        "Environment=PYTHONUNBUFFERED=1\n"
        f"ExecStart={python_bin} {scripts}/stuck_check.py --state-dir {jobs} --restart\n"
    )

    stuck_timer = (
        "[Unit]\n"
        "Description=Run Panther editorial worker stuck check every 5 minutes\n"
        "\n"
        "[Timer]\n"
        "OnBootSec=3min\n"
        "OnUnitInactiveSec=5min\n"
        "AccuracySec=15s\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )

    alert_service = (
        "[Unit]\n"
        "Description=Alert Discord that the Panther editorial worker unit failed\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"EnvironmentFile={env_file}\n"
        f"ExecStart={python_bin} {scripts}/stuck_check.py alert --unit-failure\n"
    )

    return {
        WORKER_UNIT: worker_service,
        STUCK_SERVICE: stuck_service,
        STUCK_TIMER: stuck_timer,
        ALERT_UNIT: alert_service,
    }


def reviewed_sha(repo):
    git = ["git", "-C", str(repo)]
    sha = _output([*git, "rev-parse", "HEAD"])
    if (
        _output([*git, "branch", "--show-current"]) != "main"
        or _output([*git, "status", "--porcelain"])
        or _output([*git, "rev-parse", "origin/main"]) != sha
    ):
        raise SystemExit("Install only from clean, merged main matching origin/main; fetch first.")
    return sha


def worker_lock_held(jobs_dir):
    """True when another editorial worker currently holds worker.lock for this work-dir."""
    lock_path = Path(jobs_dir) / "worker.lock"
    if not lock_path.is_file():
        return False
    with lock_path.open("a") as stream:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    return False


def _install_release(repo, release, sha):
    ready = release / "ready.json"
    if release.exists() and not ready.exists():
        raise SystemExit(f"Incomplete release retained at {release}; inspect before retrying.")
    if ready.exists():
        return
    tree = release / "repo"
    tree.mkdir(parents=True, mode=0o700)
    with tempfile.TemporaryFile() as archive:
        _run(["git", "-C", str(repo), "archive", sha], stdout=archive)
        archive.seek(0)
        with tarfile.open(fileobj=archive) as packed:
            packed.extractall(tree, filter="data")
    _run([sys.executable, "-m", "venv", str(release / "venv")])
    _run([str(release / "venv/bin/python"), "-m", "pip", "install", str(tree)])
    ready.write_text(json.dumps({"commit": sha}, indent=2), encoding="utf-8")


def _swap_current_symlink(state_dir, release):
    current = state_dir / "current"
    tmp = state_dir / f".current.{os.getpid()}.tmp"
    tmp.unlink(missing_ok=True)
    os.symlink(release, tmp)
    os.replace(tmp, current)


def retire():
    subprocess.run(["systemctl", "--user", "disable", "--now", *ALL_UNITS], check=False)
    print(json.dumps({"retired": list(ALL_UNITS), "deleted": False}, indent=2))


def install(repo, state_dir, unit_dir, *, start=False, dry_run=False):
    units = render_units(state_dir)
    if dry_run:
        for name, content in units.items():
            print(f"# --- {name} ---")
            print(content, end="")
        return

    if repo is None:
        raise SystemExit("--repo is required unless --dry-run or --retire is given.")
    repo = repo.expanduser().resolve()
    state_dir = state_dir.expanduser().resolve()
    unit_dir = unit_dir.expanduser().resolve()
    if state_dir in {Path.home(), Path("/"), repo} or repo in state_dir.parents:
        raise SystemExit("Choose a dedicated private state directory outside the repository.")

    os.umask(0o077)
    sha = reviewed_sha(repo)
    jobs_dir = state_dir / "jobs"
    if start and worker_lock_held(jobs_dir):
        raise SystemExit(
            f"Refusing to start: another panther editorial worker is already running for {jobs_dir}."
        )

    state_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    jobs_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    release = state_dir / "releases" / sha
    _install_release(repo, release, sha)
    _swap_current_symlink(state_dir, release)

    unit_dir.mkdir(parents=True, exist_ok=True)
    for name, content in units.items():
        (unit_dir / name).write_text(content, encoding="utf-8")

    _run(["systemctl", "--user", "daemon-reload"])
    if start:
        _run(["systemctl", "--user", "enable", "--now", WORKER_UNIT, STUCK_TIMER])

    print(
        json.dumps(
            {
                "commit": sha,
                "release": str(release),
                "current": str(state_dir / "current"),
                "units": sorted(units),
                "started": start,
            },
            indent=2,
        )
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=None, help="Clean checkout of merged main.")
    parser.add_argument("--state-dir", type=Path, default=default_state_dir())
    parser.add_argument("--unit-dir", type=Path, default=default_unit_dir())
    parser.add_argument("--start", action="store_true", help="Enable and start the worker and stuck timer.")
    parser.add_argument("--dry-run", action="store_true", help="Print rendered units without changing anything.")
    parser.add_argument("--retire", action="store_true", help="Disable and stop units; delete nothing.")
    args = parser.parse_args(argv)
    if args.retire:
        retire()
    else:
        install(args.repo, args.state_dir, args.unit_dir, start=args.start, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
