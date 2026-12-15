"""Shared helpers for running Antigravity CLI (agy) on Gemini 4 Neon subscription quota."""

from __future__ import annotations

import os
import re
import subprocess

DEFAULT_MODEL = "gemini-4-neon-medium"
DEFAULT_TIMEOUT = "45m"
DEFAULT_MIN_REMAINING = 25
MODEL_RE = re.compile(r"^gemini-4-neon-(low|medium|high|xhigh)$")
_DURATION_RE = re.compile(r"^(\d+)\s*([smh]?)$", re.IGNORECASE)

# Credentials that would move billing off the subscription plan or grant cloud/webhook access.
STRIP_EXACT = frozenset(
    {
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "GOOGLE_CLOUD_PROJECT",
        "OPENAI_API_KEY",
        "OPENROUTER_API_KEY",
        "OPENROUTER_KEY_FILE",
        "RUNWARE_API_KEY",
        "PANTHER_RUNWARE_KEY_FILE",
        "ANTHROPIC_API_KEY",
        "XAI_API_KEY",
        "CREDENTIALS_DIRECTORY",
        "PANTHER_SESSION_CREDENTIAL_FILE",
        "PANTHER_WEBHOOK_CREDENTIAL_FILE",
        "PANTHER_DISCORD_WEBHOOK_FILE",
    }
)
STRIP_PREFIX = ("AWS_", "DISCORD_", "SITE_OUTAGE_WEBHOOK_")


class NeonError(Exception):
    """Base error for Antigravity CLI / Gemini 4 Neon checks."""


class InvalidModel(NeonError, ValueError):
    """Raised when AGENT_MODEL is not on the Gemini 4 Neon allowlist."""


class NotSignedIn(NeonError):
    """Raised when agy is not signed in to an Antigravity subscription."""


class QuotaBelowFloor(NeonError):
    """Raised when remaining Gemini quota is below AGENT_MIN_REMAINING."""


def agy() -> str:
    return os.environ.get("AGY", "agy")


def validate_model(name: str, env_name: str = "AGENT_MODEL") -> str:
    if not MODEL_RE.match(name):
        raise InvalidModel(f"{env_name} {name!r} is not a Gemini 4 Neon model; refusing.")
    return name


def model() -> str:
    return validate_model(os.environ.get("AGENT_MODEL", DEFAULT_MODEL), "AGENT_MODEL")


def agent_timeout() -> str:
    return os.environ.get("AGENT_TIMEOUT", DEFAULT_TIMEOUT).strip() or DEFAULT_TIMEOUT


def timeout_seconds(spec: str) -> int:
    match = _DURATION_RE.match(spec.strip())
    if not match:
        raise NeonError(f"Invalid AGENT_TIMEOUT duration: {spec!r}")
    value = int(match.group(1))
    unit = match.group(2).lower()
    multiplier = {"": 1, "s": 1, "m": 60, "h": 3600}[unit]
    seconds = value * multiplier
    if seconds <= 0:
        raise NeonError(f"AGENT_TIMEOUT must be positive: {spec!r}")
    return seconds


def child_env(base: dict[str, str] | None = None) -> dict[str, str]:
    source = os.environ if base is None else base
    return {
        k: v
        for k, v in source.items()
        if k not in STRIP_EXACT and not k.startswith(STRIP_PREFIX)
    }


def remaining(usage_text: str) -> int | None:
    """Lowest 'Gemini ... Remaining NN%' reading from 'agy usage', or None if absent."""
    values = [
        int(match.group(1))
        for line in usage_text.splitlines()
        if "gemini" in line.lower() and "remaining" in line.lower()
        for match in [re.search(r"(\d+)%", line)]
        if match
    ]
    return min(values) if values else None


def check_quota(env: dict[str, str] | None = None) -> int:
    """Verify agy sign-in and enforce AGENT_MIN_REMAINING percent Gemini quota."""
    run_env = child_env() if env is None else env
    binary = agy()
    try:
        status = subprocess.run(
            [binary, "login", "--status"],
            env=run_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except FileNotFoundError as exc:
        raise NotSignedIn(
            f"Antigravity CLI ({binary!r}) not found; install agy and run 'agy login --no-browser'."
        ) from exc
    if status.returncode != 0:
        raise NotSignedIn("agy is not signed in; run 'agy login --no-browser' on this host.")

    usage = subprocess.run(
        [binary, "usage"],
        env=run_env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    combined = (usage.stdout or "") + "\n" + (usage.stderr or "")
    if "authentication required" in combined.lower():
        raise NotSignedIn("agy reported 'authentication required'; run 'agy login --no-browser'.")
    if usage.returncode != 0:
        raise NeonError("Could not read Gemini quota from 'agy usage'.")

    left = remaining(usage.stdout or "")
    if left is None:
        raise NeonError("Could not read Gemini quota from 'agy usage'.")

    floor = int(os.environ.get("AGENT_MIN_REMAINING", str(DEFAULT_MIN_REMAINING)))
    if left < floor:
        raise QuotaBelowFloor(f"Gemini quota remaining {left}% is below {floor}%; waiting.")
    return left
