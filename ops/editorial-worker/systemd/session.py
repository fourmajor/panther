#!/usr/bin/env python3
"""Ensure the editorial worker has a valid Panther session before starting.

Runs as ExecStartPre under the release virtualenv's Python.
- If the saved session is valid, exits 0.
- If Panther cannot be reached (transient network error), exits 0 so the worker's
  own retry/backoff loop handles it.
- If the session is missing, expired, or refused, attempts a non-interactive
  ``panther login`` when PANTHER_WORKER_USERNAME and PANTHER_WORKER_PASSWORD_FILE
  are configured (password file must be a 0600 regular non-symlink file owned by
  the current user). Never passes the password in argv and never prints secrets.
- Exits non-zero only on a definite auth failure that re-login could not fix.
"""

from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess
import sys

import click

from panther_journal import cloud, editorial


def _read_password_file(path_text):
    path = Path(path_text).expanduser()
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise ValueError(f"Cannot stat password file: {type(exc).__name__}") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise ValueError("PANTHER_WORKER_PASSWORD_FILE must be a regular non-symlink file.")
    if info.st_uid != os.getuid():
        raise ValueError("PANTHER_WORKER_PASSWORD_FILE must be owned by the current user.")
    if stat.S_IMODE(info.st_mode) != 0o600:
        raise ValueError("PANTHER_WORKER_PASSWORD_FILE must have mode 0600.")
    password = path.read_text(encoding="utf-8").rstrip("\r\n")
    if not password:
        raise ValueError("PANTHER_WORKER_PASSWORD_FILE is empty.")
    return password


def ensure_session():
    try:
        config = cloud.configuration()
        cloud.token(config)
        return 0
    except click.ClickException as exc:
        message = exc.format_message()
        if not editorial.auth_failure(message):
            print(f"Session check transient error ({message}); deferring to worker.", file=sys.stderr)
            return 0
        print(f"Saved Panther session unusable ({message}); attempting re-login.", file=sys.stderr)

    username = os.environ.get("PANTHER_WORKER_USERNAME", "").strip()
    password_file = os.environ.get("PANTHER_WORKER_PASSWORD_FILE", "").strip()
    if not username or not password_file:
        print(
            "Cannot re-sign-in: set PANTHER_WORKER_USERNAME and PANTHER_WORKER_PASSWORD_FILE "
            "or run panther login manually.",
            file=sys.stderr,
        )
        return editorial.AUTH_FAILURE_EXIT

    try:
        password = _read_password_file(password_file)
    except (OSError, ValueError) as exc:
        print(f"Password file rejected: {exc}", file=sys.stderr)
        return editorial.AUTH_FAILURE_EXIT

    panther_bin = Path(sys.executable).with_name("panther")
    try:
        result = subprocess.run(
            [str(panther_bin), "login", "--username", username],
            input=password + "\n",
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"Re-login command failed ({type(exc).__name__}).", file=sys.stderr)
        return editorial.AUTH_FAILURE_EXIT
    finally:
        del password

    if result.returncode != 0:
        print(f"panther login failed with exit code {result.returncode}.", file=sys.stderr)
        return editorial.AUTH_FAILURE_EXIT

    print("Re-signed in to Panther successfully.", file=sys.stderr)
    return 0


def main():
    raise SystemExit(ensure_session())


if __name__ == "__main__":
    main()
