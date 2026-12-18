#!/usr/bin/env python3
"""Staged procedural recap video pipeline using the Antigravity CLI (agy) on Gemini 4 Neon.

The session assets (storyboard, style directions, per-shot scene code, visual self-checks, and
final review) are driven by the unmodified, official agy binary in headless mode, signed in with
the owner's own Antigravity plan. Inference runs on that plan's quota; nothing here calls a paid
model API. Styleboards and video rendering stay plain code (three.js + Puppeteer + ffmpeg).

Stages per job (stored in <job>/out/state.json; worker_tick advances one step per tick):
  1. plan              agy (AGENT_MODEL) writes timeline.json, lines.json, voices.json,
                       style/directions/{a,b,c}.json (no scene code yet).
  2. directions        local three.js styleboard renders out/style/direction-{a,b,c}.png +
                       directions.png, writes out/approval-request.json + out/approval.md,
                       moves job to spool/awaiting-approval/<job>/.
  3. approve           owner picks direction a|b|c for exact timeline.json sha256 (copying it to
                       style.json and writing out/approval.json) or requests --changes.
  4. shots             one agy conversation per shot: build -> render shot -> extract stills ->
                       token lint -> fresh visual self-check (up to 3 fix passes, then flag).
  5. render            plain-code full render (npm run render).
  6. review            fresh agy review on AGENT_REVIEW_MODEL (default gemini-4-neon-xhigh)
                       over timestamped stills -> out/review/findings.json + findings.md -> done/.

Commands:
  python3 tools/agent.py run --session DIR [--resume]
  python3 tools/agent.py worker --spool DIR
  python3 tools/agent.py approve (--spool DIR --job NAME | --session DIR) --direction a|b|c --revision SHA256
  python3 tools/agent.py approve (--spool DIR --job NAME | --session DIR) --changes "notes"
  python3 tools/agent.py alert --unit-failure [--spool DIR]
  python3 tools/agent.py alert --test [--spool DIR]
  python3 tools/agent.py alert --test-approval [--spool DIR]

Environment:
  AGY                  agy binary (default: agy on PATH)
  AGENT_MODEL          gemini-4-neon-low|medium|high|xhigh (default gemini-4-neon-medium)
  AGENT_REVIEW_MODEL   gemini-4-neon-low|medium|high|xhigh (default gemini-4-neon-xhigh)
  AGENT_TIMEOUT        agy --print-timeout (default 45m)
  AGENT_MIN_REMAINING  refuse to start below this Gemini quota percentage remaining (default 25)
  CREDENTIALS_DIRECTORY  set by systemd (LoadCredential): holds site-outage-webhook.env and
                         discord-webhook.url
  PANTHER_WEBHOOK_CREDENTIAL_FILE  by-hand fallback site-outage credential file
                         (default ~/.local/share/panther-creds/site-outage-webhook.env)
  PANTHER_DISCORD_WEBHOOK_FILE  by-hand fallback Discord approval webhook file
                         (default ~/.local/share/panther-creds/discord-webhook.url)

Outage/recovery alerts go to the site-outage ops webhook (Authorization: Bearer <SITE_OUTAGE_WEBHOOK_KEY>).
Approval-needed alerts go to Discord only (separate spool/approval-alerts.json, at most once per 24 h).
Webhook URLs and keys are never logged.

Exit codes: 0 done (or nothing to do), 1 failed, 3 agy needs a sign-in, 4 quota too low (retry later).
"""

from __future__ import annotations

import argparse
import colorsys
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PROMPTS_DIR = ROOT / "prompts"
DEFAULT_MODEL = "gemini-4-neon-medium"
REVIEW_MODEL = "gemini-4-neon-xhigh"
MODEL_RE = re.compile(r"^gemini-4-neon-(low|medium|high|xhigh)$")
MAX_FIX_PASSES = 3
DIRECTIONS = ("a", "b", "c")
OK, FAILED, AUTH, QUOTA = 0, 1, 3, 4

# Credentials that would move billing off the plan (API keys) or give the agent cloud access.
STRIP_EXACT = {
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_CLOUD_PROJECT",
    "OPENROUTER_API_KEY",
    "OPENROUTER_KEY_FILE",
    "OPENAI_API_KEY",
    "RUNWARE_API_KEY",
    "PANTHER_RUNWARE_KEY_FILE",
    "ANTHROPIC_API_KEY",
    "XAI_API_KEY",
    "PANTHER_WEBHOOK_CREDENTIAL_FILE",
    "CREDENTIALS_DIRECTORY",
    "SITE_OUTAGE_WEBHOOK_URL",
    "SITE_OUTAGE_WEBHOOK_KEY",
    "PANTHER_SESSION_CREDENTIAL_FILE",
    "PANTHER_DISCORD_WEBHOOK_FILE",
}
STRIP_PREFIX = ("AWS_", "DISCORD_")
MEM_FLOOR_KIB = 1536 * 1024
LOCK = Path.home() / ".local/state/panther/workers.lock"

REQUIRED_COLORS = ("background", "key", "fill", "rim", "fog", "accent", "text", "caption")
REQUIRED_FONTS = ("title", "caption", "slug")
REQUIRED_SPACING = ("margin", "captionBottom", "titleTop", "lineGap")
REQUIRED_TIMINGS = ("cutMin", "dissolve", "dip", "captionFade", "titleHold")
REQUIRED_GRADE = ("exposure", "bloom", "fogDensity", "grain", "vignette")
HEX6_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
WEB_FONT_RE = re.compile(r"(https?://|@import|\burl\s*\(|fonts\.googleapis|fonts\.gstatic)", re.I)
VALID_VERDICT_KINDS = {"spacing", "timing", "legibility", "style"}
VALID_SEVERITIES = {"high", "medium", "low"}


class Stop(Exception):
    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def utc_now():
    return datetime.now(timezone.utc)


def utc_now_iso():
    return utc_now().isoformat().replace("+00:00", "Z")


def _validate_model_name(name, env_name):
    if not MODEL_RE.match(name):
        raise Stop(FAILED, f"{env_name} {name!r} is not a Gemini 4 Neon model; refusing.")
    return name


def model():
    return _validate_model_name(os.environ.get("AGENT_MODEL", DEFAULT_MODEL), "AGENT_MODEL")


def review_model():
    return _validate_model_name(
        os.environ.get("AGENT_REVIEW_MODEL", REVIEW_MODEL), "AGENT_REVIEW_MODEL"
    )


def child_env():
    return {
        k: v
        for k, v in os.environ.items()
        if k not in STRIP_EXACT and not k.startswith(STRIP_PREFIX)
    }


def agy():
    return os.environ.get("AGY", "agy")


def ffmpeg_bin():
    return "/opt/homebrew/bin/ffmpeg" if Path("/opt/homebrew/bin/ffmpeg").exists() else "ffmpeg"


def ffprobe_bin():
    return "/opt/homebrew/bin/ffprobe" if Path("/opt/homebrew/bin/ffprobe").exists() else "ffprobe"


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


def atomic_write_text(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def atomic_write_json(path: Path, data):
    atomic_write_text(path, json.dumps(data, indent=2) + "\n")


def sha256_file(path: Path):
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def storyboard_revision(session):
    return sha256_file(Path(session) / "timeline.json")


# --- Job state (<job>/out/state.json) -----------------------------------------------------


def default_job_state(session=None):
    plan_conv = None
    if session is not None:
        conv_file = Path(session) / "out" / "agent" / "conversation.json"
        if conv_file.is_file():
            try:
                plan_conv = json.loads(conv_file.read_text(encoding="utf-8")).get("conversation_id")
            except (OSError, ValueError):
                plan_conv = None
    return {
        "stage": "plan",
        "storyboardRevision": None,
        "direction": None,
        "shots": {},
        "plan": {"conversation_id": plan_conv},
        "review": {"conversation_id": None, "model": None},
    }


def load_job_state(session):
    session = Path(session)
    path = session / "out" / "state.json"
    if not path.is_file():
        return default_job_state(session)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Stop(FAILED, f"Corrupt job state {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise Stop(FAILED, f"Invalid job state in {path}: expected JSON object")
    base = default_job_state()
    base.update(data)
    if not isinstance(base.get("shots"), dict):
        base["shots"] = {}
    if not isinstance(base.get("plan"), dict):
        base["plan"] = {"conversation_id": None}
    base["plan"].setdefault("conversation_id", None)
    if not isinstance(base.get("review"), dict):
        base["review"] = {"conversation_id": None, "model": None}
    base["review"].setdefault("conversation_id", None)
    base["review"].setdefault("model", None)
    return base


def save_job_state(session, state):
    atomic_write_json(Path(session) / "out" / "state.json", state)


def _sync_shots_state(state, timeline, *, reset_status=False, review_notes=None):
    existing = state.get("shots") or {}
    synced = {}
    for shot in timeline.get("shots", []):
        name = shot["name"]
        prev = existing.get(name) if isinstance(existing.get(name), dict) else {}
        if reset_status:
            issues = [{"kind": "review", "t": 0.0, "note": review_notes}] if review_notes else []
            synced[name] = {
                "conversation_id": prev.get("conversation_id"),
                "fixPasses": 0,
                "status": "pending",
                "lastIssues": issues,
            }
        else:
            synced[name] = {
                "conversation_id": prev.get("conversation_id"),
                "fixPasses": int(prev.get("fixPasses", 0)),
                "status": prev.get("status", "pending"),
                "lastIssues": list(prev.get("lastIssues") or []),
            }
    state["shots"] = synced


# --- Style tokens: validation and linting -------------------------------------------------


def _is_number(val):
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def validate_tokens(data):
    """Validate a style token dict against the schema. Returns a list of error strings."""
    errors = []
    if not isinstance(data, dict):
        return ["style tokens must be a JSON object"]
    for key in ("id", "name"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            errors.append(f"missing or invalid '{key}'")

    colors = data.get("colors")
    if not isinstance(colors, dict):
        errors.append("missing or invalid 'colors' object")
    else:
        for req in REQUIRED_COLORS:
            if req not in colors:
                errors.append(f"colors missing required key '{req}'")
        for k, v in colors.items():
            if not isinstance(k, str) or not k.strip():
                errors.append("colors contains an empty key")
            elif not isinstance(v, str) or not HEX6_RE.match(v):
                errors.append(f"colors.{k} must be #rrggbb hex (got {v!r})")

    fonts = data.get("fonts")
    if not isinstance(fonts, dict):
        errors.append("missing or invalid 'fonts' object")
    else:
        for req in REQUIRED_FONTS:
            val = fonts.get(req)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"fonts.{req} must be a non-empty string")
            elif WEB_FONT_RE.search(val):
                errors.append(f"fonts.{req} must use local/generic fonts only (no web fonts)")

    for section, required, non_negative in (
        ("spacing", REQUIRED_SPACING, True),
        ("timings", REQUIRED_TIMINGS, True),
        ("grade", REQUIRED_GRADE, False),
    ):
        obj = data.get(section)
        if not isinstance(obj, dict):
            errors.append(f"missing or invalid '{section}' object")
            continue
        for req in required:
            val = obj.get(req)
            if not _is_number(val):
                errors.append(f"{section}.{req} must be a finite number")
            elif non_negative and val < 0:
                errors.append(f"{section}.{req} must be >= 0")

    return errors


def _strip_js_comments(source: str) -> str:
    """Strip // and /* */ comments from JS while preserving quoted string literals."""
    out = []
    i, n = 0, len(source)
    while i < n:
        ch = source[i]
        if ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c = source[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    out.append(source[i + 1])
                    i += 2
                    continue
                i += 1
                if c == quote:
                    break
        elif ch == "/" and i + 1 < n and source[i + 1] == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
        elif ch == "/" and i + 1 < n and source[i + 1] == "*":
            i += 2
            while i + 1 < n and not (source[i] == "*" and source[i + 1] == "/"):
                if source[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _expand_hex(raw: str) -> str:
    h = raw.lower()
    if len(h) == 4:  # #rgb -> #rrggbb
        return f"#{h[1] * 2}{h[2] * 2}{h[3] * 2}"
    return h


def _parse_color_call(kind: str, args_text: str):
    """Parse numeric rgb()/rgba()/hsl()/hsla() to #rrggbb, or None if non-literal."""
    parts = [p.strip() for p in re.split(r"[\s,/]+", args_text.strip()) if p.strip()]
    if len(parts) < 3:
        return None
    try:
        if kind in ("rgb", "rgba"):
            vals = []
            for p in parts[:3]:
                if p.endswith("%"):
                    vals.append(max(0, min(255, round(float(p[:-1]) * 2.55))))
                else:
                    vals.append(max(0, min(255, round(float(p)))))
            return f"#{vals[0]:02x}{vals[1]:02x}{vals[2]:02x}"
        if kind in ("hsl", "hsla"):
            h = float(parts[0].rstrip("deg")) % 360.0 / 360.0
            s = float(parts[1].rstrip("%")) / 100.0
            l_val = float(parts[2].rstrip("%")) / 100.0
            r, g, b = colorsys.hls_to_rgb(h, l_val, s)
            return f"#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}"
    except ValueError:
        return None
    return None


def _norm_font(text: str) -> str:
    cleaned = re.sub(r"['\"]", "", text).strip().rstrip(";").strip()
    return re.sub(r"\s*,\s*", ", ", re.sub(r"\s+", " ", cleaned)).lower()


_HEX_LIT_RE = re.compile(r"(?<![A-Za-z0-9_])#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![0-9a-fA-F_])")
_HEX0X_RE = re.compile(r"\b0[xX]([0-9a-fA-F]{6})\b")
_COLOR_FN_RE = re.compile(r"\b(rgba?|hsla?)\s*\(([^)]*)\)", re.I)
_FONT_FAMILY_RE = re.compile(r"\bfont-family\s*:\s*([^;}\"'`\n]+)", re.I)
_FONT_SHORTHAND_RE = re.compile(r"(?<![A-Za-z0-9_-])font\s*:\s*([^;}\"'`\n]+)", re.I)
_TOKEN_REF_RE = re.compile(
    r"(\bctx\.style\b|\bSTYLE\b|import\s+[^;\n]*['\"][^'\"]*style\.js['\"])"
)


def lint_tokens(session):
    """Scan <session>/scene/**/*.js for colour/font literals not in style.json and token usage."""
    session = Path(session)
    style_file = session / "style.json"
    if not style_file.is_file():
        return ["style.json is missing"]
    try:
        tokens = json.loads(style_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"style.json is invalid JSON: {exc}"]
    schema_errors = validate_tokens(tokens)
    if schema_errors:
        return [f"style.json invalid: {e}" for e in schema_errors]

    allowed_colors = {v.lower() for v in tokens["colors"].values()}
    allowed_fonts = {_norm_font(v) for v in tokens["fonts"].values()}

    violations = []
    scene_dir = session / "scene"
    index_js = scene_dir / "index.js"
    if not index_js.is_file():
        violations.append("scene/index.js is missing")

    js_files = sorted(scene_dir.rglob("*.js")) if scene_dir.is_dir() else []
    for js_path in js_files:
        rel = js_path.relative_to(session).as_posix()
        stripped = _strip_js_comments(js_path.read_text(encoding="utf-8"))

        if js_path == index_js and not _TOKEN_REF_RE.search(stripped):
            violations.append(
                "scene/index.js must reference style tokens (ctx.style, STYLE, or style.js import)"
            )

        for match in _HEX_LIT_RE.finditer(stripped):
            raw = "#" + match.group(1)
            norm = _expand_hex(raw)
            if norm not in allowed_colors:
                violations.append(f"{rel}: colour literal {raw} is not in style.json colors")

        for match in _HEX0X_RE.finditer(stripped):
            norm = "#" + match.group(1).lower()
            if norm not in allowed_colors:
                violations.append(
                    f"{rel}: colour literal 0x{match.group(1)} is not in style.json colors"
                )

        for match in _COLOR_FN_RE.finditer(stripped):
            kind = match.group(1).lower()
            args_text = match.group(2)
            parsed = _parse_color_call(kind, args_text)
            if parsed is None or parsed not in allowed_colors:
                violations.append(
                    f"{rel}: colour call {match.group(0)} is not in style.json colors"
                )

        for match in _FONT_FAMILY_RE.finditer(stripped):
            val = match.group(1).strip()
            if any(tok in val for tok in ("ctx.style", "STYLE", "style.fonts", "var(--pv-font-")):
                continue
            if _norm_font(val) not in allowed_fonts:
                violations.append(f"{rel}: font-family {val!r} is not in style.json fonts")

        for match in _FONT_SHORTHAND_RE.finditer(stripped):
            val = match.group(1).strip()
            if any(tok in val for tok in ("ctx.style", "STYLE", "style.fonts", "var(--pv-font-")):
                continue
            # Ignore JS object property keys whose value is not a CSS font declaration
            if not re.search(r"\b\d+(?:\.\d+)?(?:px|pt|em|rem|%)\b", val) and "," not in val:
                continue
            norm = _norm_font(val)
            if not any(norm == af or norm.endswith(" " + af) for af in allowed_fonts):
                violations.append(f"{rel}: font declaration {val!r} is not in style.json fonts")

    return violations


# --- Prompts & agy_pass -------------------------------------------------------------------


def render_prompt(name, replacements):
    template = (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")
    for key, value in replacements.items():
        template = template.replace(f"{{{{{key}}}}}", value)
    return template


def agy_pass(session, prompt, *, model, conversation_id=None, tag):
    """Run one headless agy pass after preflight, logging stream-json and returning conversation_id."""
    chosen = _validate_model_name(model, "model")
    session = Path(session).resolve()
    env = child_env()
    preflight(env)

    logs = session / "out" / "agent"
    logs.mkdir(parents=True, exist_ok=True)
    safe_tag = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(tag)) or "pass"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log = logs / f"{safe_tag}-{stamp}.jsonl"
    counter = 1
    while log.exists():
        log = logs / f"{safe_tag}-{stamp}-{counter}.jsonl"
        counter += 1

    command = [
        agy(),
        "-p",
        prompt,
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
    if conversation_id:
        command += ["--conversation", conversation_id]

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
            result = event.get("result")

    returned_conv = (result or {}).get("conversation_id") or conversation_id
    if tag == "plan" and returned_conv:
        atomic_write_json(
            logs / "conversation.json",
            {"conversation_id": returned_conv, "model": chosen},
        )

    if "authentication required" in (proc.stderr or "").lower():
        raise Stop(AUTH, "agy reported 'authentication required'.")
    if proc.returncode != 0 or not result or result.get("status") != "SUCCESS":
        raise Stop(FAILED, f"agy pass ({tag}) failed (exit {proc.returncode}); see {log}")
    return returned_conv


# --- Validation helpers for plan, verdict, findings, approval -----------------------------


def _load_json_file(path: Path, label: str):
    if not path.is_file():
        raise Stop(FAILED, f"missing {label}: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Stop(FAILED, f"invalid JSON in {label} ({path}): {exc}") from exc


def validate_plan_outputs(session):
    """Validate timeline.json, lines.json, voices.json, and style/directions/{a,b,c}.json."""
    session = Path(session)
    timeline = _load_json_file(session / "timeline.json", "timeline.json")
    if not isinstance(timeline, dict):
        raise Stop(FAILED, "timeline.json must be a JSON object")
    shots = timeline.get("shots")
    if not isinstance(shots, list) or not shots:
        raise Stop(FAILED, "timeline.json must define a non-empty 'shots' list")
    seen = set()
    for idx, shot in enumerate(shots):
        if not isinstance(shot, dict) or not isinstance(shot.get("name"), str) or not shot["name"].strip():
            raise Stop(FAILED, f"timeline.json shots[{idx}] must have a non-empty string 'name'")
        if shot["name"] in seen:
            raise Stop(FAILED, f"timeline.json has duplicate shot name {shot['name']!r}")
        seen.add(shot["name"])

    lines = _load_json_file(session / "lines.json", "lines.json")
    if not isinstance(lines, list):
        raise Stop(FAILED, "lines.json must be a JSON list")

    voices = _load_json_file(session / "voices.json", "voices.json")
    if not isinstance(voices, dict):
        raise Stop(FAILED, "voices.json must be a JSON object")

    directions = {}
    for did in DIRECTIONS:
        dpath = session / "style" / "directions" / f"{did}.json"
        tokens = _load_json_file(dpath, f"style/directions/{did}.json")
        errors = validate_tokens(tokens)
        if errors:
            raise Stop(FAILED, f"style/directions/{did}.json invalid: {'; '.join(errors)}")
        directions[did] = tokens

    return timeline, directions


def parse_verdict(verdict_path: Path):
    """Parse and validate verdict.json. Returns (passed: bool, issues: list[dict])."""
    if not verdict_path.is_file():
        return False, [{"kind": "legibility", "t": 0.0, "note": "missing verdict.json"}]
    try:
        data = json.loads(verdict_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, [{"kind": "legibility", "t": 0.0, "note": f"invalid verdict.json: {exc}"}]
    if not isinstance(data, dict) or not isinstance(data.get("pass"), bool):
        return False, [{"kind": "legibility", "t": 0.0, "note": "verdict.json missing boolean 'pass'"}]
    raw_issues = data.get("issues")
    if not isinstance(raw_issues, list):
        return False, [{"kind": "legibility", "t": 0.0, "note": "verdict.json missing 'issues' list"}]
    issues = []
    for item in raw_issues:
        if (
            not isinstance(item, dict)
            or item.get("kind") not in VALID_VERDICT_KINDS
            or not _is_number(item.get("t"))
            or not isinstance(item.get("note"), str)
            or not item["note"].strip()
        ):
            return False, [{"kind": "legibility", "t": 0.0, "note": "verdict.json has invalid issue entry"}]
        issues.append({"kind": item["kind"], "t": float(item["t"]), "note": item["note"].strip()})
    return data["pass"], issues


def validate_findings(findings_path: Path):
    """Validate out/review/findings.json (list of dicts with t/seconds/finding; empty allowed)."""
    data = _load_json_file(findings_path, "out/review/findings.json")
    if not isinstance(data, list):
        raise Stop(FAILED, "out/review/findings.json must be a JSON list")
    for idx, item in enumerate(data):
        if not isinstance(item, dict):
            raise Stop(FAILED, f"findings[{idx}] must be an object")
        if not isinstance(item.get("t"), str) or not item["t"].strip():
            raise Stop(FAILED, f"findings[{idx}] missing string 't'")
        if not _is_number(item.get("seconds")):
            raise Stop(FAILED, f"findings[{idx}] missing numeric 'seconds'")
        if not isinstance(item.get("finding"), str) or not item["finding"].strip():
            raise Stop(FAILED, f"findings[{idx}] missing string 'finding'")
        if "severity" in item and item["severity"] not in VALID_SEVERITIES:
            raise Stop(FAILED, f"findings[{idx}] has invalid severity {item['severity']!r}")
    return data


def approval_matches(session):
    """True iff out/approval.json exists, matches current timeline.json sha256, and style.json is valid."""
    session = Path(session)
    current_rev = storyboard_revision(session)
    if not current_rev:
        return False
    approval_path = session / "out" / "approval.json"
    if not approval_path.is_file():
        return False
    try:
        approval = json.loads(approval_path.read_text(encoding="utf-8"))
        style_data = json.loads((session / "style.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(approval, dict):
        return False
    if approval.get("direction") not in DIRECTIONS:
        return False
    if approval.get("storyboardRevision") != current_rev:
        return False
    return not validate_tokens(style_data)


def _write_approval_request(session, timeline, directions, rev):
    session = Path(session)
    direction_entries = []
    for did in DIRECTIONS:
        dpath = session / "style" / "directions" / f"{did}.json"
        direction_entries.append(
            {
                "id": did,
                "name": directions[did]["name"],
                "still": f"out/style/direction-{did}.png",
                "tokensSha256": sha256_file(dpath),
            }
        )
    shot_names = [s["name"] for s in timeline["shots"]]
    request = {
        "storyboardRevision": rev,
        "directions": direction_entries,
        "shots": shot_names,
    }
    atomic_write_json(session / "out" / "approval-request.json", request)

    lines = [
        "# Approval Request",
        "",
        f"Storyboard revision: `{rev}`",
        "",
        "## Shots",
    ]
    for shot in timeline["shots"]:
        dur = shot.get("duration", "?")
        slug = f" — {shot['slug']}" if shot.get("slug") else ""
        lines.append(f"- `{shot['name']}` ({dur}s){slug}")
    lines += [
        "",
        "## Style Directions",
        "- Side-by-side comparison: `out/style/directions.png`",
    ]
    for entry in direction_entries:
        lines.append(f"- Direction `{entry['id']}` ({entry['name']}): `{entry['still']}`")
    job_name = session.name
    lines += [
        "",
        "## Approve or Request Changes",
        "```bash",
        f"python3 tools/agent.py approve --spool <SPOOL> --job {job_name} --direction a|b|c --revision {rev}",
        "# or request changes:",
        f'python3 tools/agent.py approve --spool <SPOOL> --job {job_name} --changes "notes"',
        "```",
        "",
    ]
    atomic_write_text(session / "out" / "approval.md", "\n".join(lines))


# --- Local rendering & still extraction helpers -------------------------------------------


def _run_node(args, session, *, timeout=3600, label="node"):
    env = child_env()
    env["SESSION"] = str(Path(session).resolve())
    proc = subprocess.run(
        ["node", *args],
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise Stop(FAILED, f"{label} failed (exit {proc.returncode}): {detail}")
    return proc


def render_styleboard(session):
    """Render style/directions/{a,b,c}.json locally with three.js + Puppeteer."""
    session = Path(session).resolve()
    _run_node(["tools/styleboard.js", "--session", str(session)], session, timeout=600, label="styleboard")
    expected = [session / "out" / "style" / f"direction-{d}.png" for d in DIRECTIONS]
    expected.append(session / "out" / "style" / "directions.png")
    missing = [p.name for p in expected if not p.is_file()]
    if missing:
        raise Stop(FAILED, f"styleboard missing outputs: {', '.join(missing)}")
    return expected


def render_shot(session, shot_name):
    """Build timing/envelopes and render only <shot_name> to out/check/<shot>.mp4."""
    session = Path(session).resolve()
    _run_node(["tools/build-timing.js"], session, timeout=300, label="build-timing")
    _run_node(["tools/envelope.js"], session, timeout=300, label="envelope")
    timing = _load_json_file(ROOT / "out" / "timing.json", "out/timing.json")
    shot = next((s for s in timing.get("shots", []) if s.get("name") == shot_name), None)
    if not shot:
        raise Stop(FAILED, f"shot {shot_name!r} not found in out/timing.json")
    fps = float(timing.get("fps", 30))
    total_frames = int(timing.get("frames", round(float(timing.get("total", shot["end"])) * fps)))
    f0 = max(0, int(round(float(shot["start"]) * fps)))
    f1 = min(total_frames, max(f0 + 1, int(round(float(shot["end"]) * fps))))
    out_rel = f"check/{shot_name}.mp4"
    _run_node(
        ["tools/capture.js", "--scale", "0.5", "--from", str(f0), "--to", str(f1), "--out", out_rel],
        session,
        timeout=1800,
        label=f"capture shot {shot_name}",
    )
    video_path = ROOT / "out" / out_rel
    if not video_path.is_file():
        raise Stop(FAILED, f"shot render did not produce {video_path}")
    return video_path, timing


def _extract_frame(video_path: Path, offset_seconds: float, out_png: Path):
    out_png.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            ffmpeg_bin(),
            "-y",
            "-v",
            "error",
            "-ss",
            f"{max(0.0, offset_seconds):.3f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            str(out_png),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0 or not out_png.is_file():
        raise Stop(FAILED, f"ffmpeg still extraction failed at {offset_seconds:.2f}s: {proc.stderr.strip()}")


def extract_shot_stills(session, shot_name, video_path, timing, pass_dir):
    """Extract timestamped stills for a single shot (start+0.2s, beats, midpoint, end-0.2s)."""
    pass_dir = Path(pass_dir)
    pass_dir.mkdir(parents=True, exist_ok=True)
    shot = next((s for s in timing.get("shots", []) if s.get("name") == shot_name), None)
    if not shot:
        raise Stop(FAILED, f"shot {shot_name!r} not found in timing data")
    start = float(shot["start"])
    end = float(shot["end"])
    dur = max(0.05, end - start)

    offsets = [
        min(0.2, dur * 0.1),
        dur * 0.5,
        max(0.0, dur - 0.2),
    ]
    for beat in timing.get("beats", []):
        if beat.get("shot") == shot_name and _is_number(beat.get("t")):
            offsets.append(max(0.0, min(dur - 0.05, float(beat["t"]) - start)))

    unique_offsets = sorted({round(o, 2) for o in offsets})
    stills = []
    for lt in unique_offsets:
        abs_t = start + lt
        png = pass_dir / f"t-{abs_t:06.2f}s.png"
        _extract_frame(Path(video_path), lt, png)
        stills.append(png)
    return stills


def _final_video_path(session):
    session = Path(session).resolve()
    output_name = f"{session.name}.mp4"
    for cand in (session / "out" / "timing.json", ROOT / "out" / "timing.json", session / "timeline.json"):
        if cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if data.get("output"):
                    output_name = data["output"]
                    break
            except (OSError, ValueError):
                pass
    for base in (session / "out", ROOT / "out"):
        path = base / output_name
        if path.is_file():
            return path
    raise Stop(FAILED, f"final rendered video {output_name!r} not found in {session / 'out'} or {ROOT / 'out'}")


def _probe_duration(video_path: Path):
    proc = subprocess.run(
        [
            ffprobe_bin(),
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(video_path),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise Stop(FAILED, f"ffprobe failed on {video_path}: {proc.stderr.strip()}")
    try:
        return float(proc.stdout.strip())
    except ValueError as exc:
        raise Stop(FAILED, f"could not parse duration from ffprobe output: {proc.stdout!r}") from exc


def extract_review_stills(session):
    """Extract stills of the final mp4 every 2s and at each shot boundary into out/review/stills/."""
    session = Path(session).resolve()
    video_path = _final_video_path(session)
    timing = None
    for cand in (session / "out" / "timing.json", ROOT / "out" / "timing.json"):
        if cand.is_file():
            try:
                timing = json.loads(cand.read_text(encoding="utf-8"))
                break
            except (OSError, ValueError):
                pass
    duration = float(timing["total"]) if timing and _is_number(timing.get("total")) else _probe_duration(video_path)
    max_t = max(0.0, duration - 0.05)

    times = []
    cur = 0.0
    while cur < duration:
        times.append(min(cur, max_t))
        cur += 2.0
    if timing:
        for shot in timing.get("shots", []):
            if _is_number(shot.get("start")):
                times.append(max(0.0, min(max_t, float(shot["start"]))))
    unique_times = sorted({round(t, 2) for t in times})
    stills_dir = session / "out" / "review" / "stills"
    if stills_dir.exists():
        shutil.rmtree(stills_dir)
    stills_dir.mkdir(parents=True, exist_ok=True)
    stills = []
    for t in unique_times:
        png = stills_dir / f"t-{t:06.2f}s.png"
        _extract_frame(video_path, t, png)
        stills.append(png)
    return stills


def render(session):
    session = Path(session).resolve()
    env = child_env()
    env["SESSION"] = str(session)
    proc = subprocess.run(
        ["npm", "run", "render"],
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=4 * 3600,
    )
    (session / "out").mkdir(exist_ok=True)
    (session / "out" / "render.log").write_text(proc.stdout + proc.stderr, encoding="utf-8")
    if proc.returncode != 0:
        raise Stop(FAILED, f"render failed (exit {proc.returncode}); see out/render.log")
    # Copy rendered outputs into the session folder when ROOT/out differs from session/out
    root_timing = ROOT / "out" / "timing.json"
    if root_timing.is_file() and (session / "out").resolve() != (ROOT / "out").resolve():
        shutil.copy2(root_timing, session / "out" / "timing.json")
        try:
            out_name = json.loads(root_timing.read_text(encoding="utf-8")).get("output")
            if out_name and (ROOT / "out" / out_name).is_file():
                shutil.copy2(ROOT / "out" / out_name, session / "out" / out_name)
        except (OSError, ValueError):
            pass


# --- Staged pipeline execution ------------------------------------------------------------


def _format_notes_block(issues=None, raw_text=None):
    parts = []
    if raw_text and raw_text.strip():
        parts.append("Review / change notes to address:\n" + raw_text.strip())
    if issues:
        bullet_lines = [
            f"- [{i.get('kind', 'issue')} @ {i.get('t', 0)}s] {i.get('note', '')}" for i in issues
        ]
        parts.append("Issues to fix from the previous check:\n" + "\n".join(bullet_lines))
    return "\n\n".join(parts)


def _revert_to_awaiting_approval(session, state):
    rev = storyboard_revision(session)
    state["stage"] = "awaiting-approval"
    state["storyboardRevision"] = rev
    if rev:
        try:
            timeline, directions = validate_plan_outputs(session)
            _write_approval_request(session, timeline, directions, rev)
        except Stop:
            pass
    save_job_state(session, state)
    return {
        "stage": "awaiting-approval",
        "action": "revision-mismatch",
        "storyboardRevision": rev,
    }


def _step_plan(session, state):
    if not (session / "brief.md").is_file():
        raise Stop(FAILED, f"{session} has no brief.md")
    review_md = session / "out" / "review.md"
    notes = review_md.read_text(encoding="utf-8").strip() if review_md.is_file() else ""
    prompt = render_prompt(
        "plan",
        {
            "SESSION": str(session),
            "NOTES": _format_notes_block(raw_text=notes),
        },
    )
    conv_id = agy_pass(
        session,
        prompt,
        model=model(),
        conversation_id=state["plan"]["conversation_id"],
        tag="plan",
    )
    timeline, _directions = validate_plan_outputs(session)
    rev = storyboard_revision(session)
    state["plan"]["conversation_id"] = conv_id
    state["storyboardRevision"] = rev
    state["direction"] = None
    if review_md.is_file():
        state["appliedReviewSha"] = sha256_file(review_md)
    _sync_shots_state(state, timeline, reset_status=True)
    state["stage"] = "directions"
    save_job_state(session, state)
    return {
        "stage": "directions",
        "action": "plan",
        "storyboardRevision": rev,
        "shots": [s["name"] for s in timeline["shots"]],
    }


def _step_directions(session, state):
    timeline, directions = validate_plan_outputs(session)
    render_styleboard(session)
    rev = storyboard_revision(session)
    _write_approval_request(session, timeline, directions, rev)
    state["storyboardRevision"] = rev
    state["stage"] = "awaiting-approval"
    save_job_state(session, state)
    return {
        "stage": "awaiting-approval",
        "action": "directions",
        "storyboardRevision": rev,
    }


def _step_shots(session, state):
    if not approval_matches(session):
        return _revert_to_awaiting_approval(session, state)

    timeline = _load_json_file(session / "timeline.json", "timeline.json")
    lines = _load_json_file(session / "lines.json", "lines.json")
    _sync_shots_state(state, timeline, reset_status=False)

    # Never render or continue past a flagged shot
    for shot in timeline["shots"]:
        st = state["shots"][shot["name"]]
        if st["status"] == "flagged":
            raise Stop(
                FAILED,
                f"shot {shot['name']!r} is flagged",
                details={
                    "flaggedShot": shot["name"],
                    "issues": [i.get("note", "") for i in st.get("lastIssues", [])[:5]],
                },
            )

    target_shot = next(
        (s for s in timeline["shots"] if state["shots"][s["name"]]["status"] != "passed"), None
    )
    if target_shot is None:
        state["stage"] = "render"
        save_job_state(session, state)
        return {"stage": "render", "action": "shots-complete"}

    shot_name = target_shot["name"]
    shot_state = state["shots"][shot_name]
    shot_lines = [line for line in lines if isinstance(line, dict) and line.get("shot") == shot_name]
    shot_spec = json.dumps({"shot": target_shot, "lines": shot_lines}, indent=2)

    is_build = shot_state["status"] == "pending"
    pass_idx = int(shot_state["fixPasses"])
    notes_block = _format_notes_block(issues=shot_state.get("lastIssues"))
    shot_prompt = render_prompt(
        "shot",
        {
            "SESSION": str(session),
            "SHOT": shot_name,
            "SHOT_SPEC": shot_spec,
            "NOTES": notes_block,
        },
    )
    tag = f"shot-{shot_name}-build" if is_build else f"shot-{shot_name}-fix{pass_idx}"
    chosen_model = model()
    conv_id = agy_pass(
        session,
        shot_prompt,
        model=chosen_model,
        conversation_id=shot_state["conversation_id"],
        tag=tag,
    )
    # Keep the shot's thread even if a later call in this step stops on quota or sign-in.
    shot_state["conversation_id"] = conv_id
    save_job_state(session, state)

    video_path, timing = render_shot(session, shot_name)
    pass_dir = session / "out" / "check" / shot_name / f"pass-{pass_idx}"
    stills = extract_shot_stills(session, shot_name, video_path, timing, pass_dir)
    lint_violations = lint_tokens(session)

    verdict_path = pass_dir / "verdict.json"
    stills_list = "\n".join(f"- {p}" for p in stills)
    check_prompt = render_prompt(
        "check",
        {
            "SESSION": str(session),
            "SHOT": shot_name,
            "SHOT_SPEC": shot_spec,
            "STILLS": stills_list,
            "VERDICT_PATH": str(verdict_path),
        },
    )
    agy_pass(
        session,
        check_prompt,
        model=chosen_model,
        conversation_id=None,
        tag=f"check-{shot_name}-p{pass_idx}",
    )

    passed, issues = parse_verdict(verdict_path)
    if lint_violations:
        passed = False
        for msg in lint_violations:
            issues.append({"kind": "style", "t": 0.0, "note": msg})

    shot_state["conversation_id"] = conv_id
    if passed:
        shot_state["status"] = "passed"
        shot_state["lastIssues"] = []
        all_passed = all(
            state["shots"][s["name"]]["status"] == "passed" for s in timeline["shots"]
        )
        if all_passed:
            state["stage"] = "render"
        save_job_state(session, state)
        return {
            "stage": state["stage"],
            "action": "shot-passed",
            "shot": shot_name,
            "pass": pass_idx,
        }

    if pass_idx < MAX_FIX_PASSES:
        shot_state["fixPasses"] = pass_idx + 1
        shot_state["status"] = "built"
        shot_state["lastIssues"] = issues
        save_job_state(session, state)
        return {
            "stage": "shots",
            "action": "shot-needs-fix",
            "shot": shot_name,
            "fixPasses": shot_state["fixPasses"],
            "issues": [i["note"] for i in issues[:5]],
        }

    shot_state["status"] = "flagged"
    shot_state["lastIssues"] = issues
    state["stage"] = "flagged"
    save_job_state(session, state)
    issue_notes = [i["note"] for i in issues[:5]]
    raise Stop(
        FAILED,
        f"shot {shot_name!r} failed self-check after {MAX_FIX_PASSES} fix passes",
        details={"flaggedShot": shot_name, "issues": issue_notes},
    )


def _step_render(session, state):
    if not approval_matches(session):
        return _revert_to_awaiting_approval(session, state)
    timeline = _load_json_file(session / "timeline.json", "timeline.json")
    for shot in timeline["shots"]:
        st = state["shots"].get(shot["name"], {})
        if st.get("status") != "passed":
            raise Stop(
                FAILED,
                f"cannot render: shot {shot['name']!r} has status {st.get('status')!r}",
                details={"flaggedShot": shot["name"]} if st.get("status") == "flagged" else None,
            )
    render(session)
    state["stage"] = "review"
    save_job_state(session, state)
    return {"stage": "review", "action": "render"}


def _step_review(session, state):
    if not approval_matches(session):
        return _revert_to_awaiting_approval(session, state)
    chosen_review_model = review_model()
    stills = extract_review_stills(session)
    findings_json = session / "out" / "review" / "findings.json"
    findings_md = session / "out" / "review" / "findings.md"
    findings_json.parent.mkdir(parents=True, exist_ok=True)
    prompt = render_prompt(
        "review",
        {
            "SESSION": str(session),
            "STILLS": "\n".join(f"- {p}" for p in stills),
            "FINDINGS_JSON": str(findings_json),
            "FINDINGS_MD": str(findings_md),
        },
    )
    conv_id = agy_pass(
        session,
        prompt,
        model=chosen_review_model,
        conversation_id=None,
        tag="review",
    )
    findings = validate_findings(findings_json)
    state["review"] = {"conversation_id": conv_id, "model": chosen_review_model}
    state["stage"] = "done"
    save_job_state(session, state)
    return {
        "stage": "done",
        "action": "review",
        "model": chosen_review_model,
        "findings": len(findings),
    }


def advance_step(session):
    """Advance a session by ONE pipeline stage."""
    session = Path(session).resolve()
    state = load_job_state(session)
    stage = state.get("stage", "plan")

    # Iterate trigger: a done job returned with new out/review.md goes back to shots
    if stage == "done":
        review_md = session / "out" / "review.md"
        review_sha = sha256_file(review_md)
        if review_sha and review_sha != state.get("appliedReviewSha"):
            notes = review_md.read_text(encoding="utf-8").strip()
            timeline = _load_json_file(session / "timeline.json", "timeline.json")
            state["appliedReviewSha"] = review_sha
            state["stage"] = "shots"
            _sync_shots_state(state, timeline, reset_status=True, review_notes=notes)
            save_job_state(session, state)
            stage = "shots"
        else:
            return {"stage": "done", "action": "noop"}

    if stage == "awaiting-approval":
        return {
            "stage": "awaiting-approval",
            "action": "waiting",
            "storyboardRevision": state.get("storyboardRevision"),
        }
    if stage == "flagged":
        raise Stop(FAILED, "job is flagged; resolve flagged shots before continuing")

    handlers = {
        "plan": _step_plan,
        "directions": _step_directions,
        "shots": _step_shots,
        "render": _step_render,
        "review": _step_review,
    }
    handler = handlers.get(stage)
    if handler is None:
        raise Stop(FAILED, f"unknown job stage {stage!r}")
    return handler(session, state)


def run_session(session, resume=False):
    """Run pipeline steps in a loop until awaiting-approval, done, or a Stop."""
    del resume  # kept as a no-op alias for backwards compatibility
    session = Path(session).resolve()
    steps = []
    while True:
        res = advance_step(session)
        steps.append(res)
        if res["stage"] in ("awaiting-approval", "done"):
            break
    return {"session": str(session), "stage": steps[-1]["stage"], "steps": steps}


def approve_job(
    *,
    session=None,
    spool=None,
    job=None,
    direction=None,
    revision=None,
    changes=None,
):
    """Approve an exact storyboard revision + direction, or request --changes back to plan."""
    if session and (spool or job):
        raise Stop(FAILED, "specify either --session or --spool/--job, not both")
    if not session and not (spool and job):
        raise Stop(FAILED, "specify --session DIR or both --spool DIR and --job NAME")

    spool_dir = None
    if spool:
        spool_dir = Path(spool).resolve()
        session_dir = spool_dir / "awaiting-approval" / job
        if not session_dir.is_dir():
            raise Stop(FAILED, f"job {job!r} is not awaiting approval in {spool_dir / 'awaiting-approval'}")
    else:
        session_dir = Path(session).resolve()
        if not session_dir.is_dir():
            raise Stop(FAILED, f"session directory does not exist: {session_dir}")

    state = load_job_state(session_dir)
    if state.get("stage") != "awaiting-approval":
        raise Stop(
            FAILED,
            f"job {session_dir.name!r} is in stage {state.get('stage')!r}, not 'awaiting-approval'",
        )

    current_rev = storyboard_revision(session_dir)
    if not current_rev:
        raise Stop(FAILED, f"{session_dir} has no timeline.json")

    if changes is not None:
        if revision is not None and revision != current_rev:
            raise Stop(
                FAILED,
                f"storyboard revision mismatch: current timeline.json is {current_rev}, got {revision}",
            )
        atomic_write_text(session_dir / "out" / "review.md", changes.strip() + "\n")
        approval_file = session_dir / "out" / "approval.json"
        if approval_file.exists():
            approval_file.unlink()
        state["stage"] = "plan"
        state["storyboardRevision"] = current_rev
        save_job_state(session_dir, state)
        if spool_dir:
            (spool_dir / "inbox").mkdir(parents=True, exist_ok=True, mode=0o700)
            os.rename(session_dir, spool_dir / "inbox" / session_dir.name)
        return {
            "job": session_dir.name,
            "action": "changes-requested",
            "stage": "plan",
            "storyboardRevision": current_rev,
        }

    if direction not in DIRECTIONS:
        raise Stop(FAILED, "must specify --direction a|b|c or --changes")
    if not revision or revision != current_rev:
        raise Stop(
            FAILED,
            f"storyboard revision mismatch: current timeline.json is {current_rev}, got {revision!r}",
        )

    direction_file = session_dir / "style" / "directions" / f"{direction}.json"
    tokens = _load_json_file(direction_file, f"style/directions/{direction}.json")
    errors = validate_tokens(tokens)
    if errors:
        raise Stop(FAILED, f"direction {direction!r} tokens invalid: {'; '.join(errors)}")

    timeline = _load_json_file(session_dir / "timeline.json", "timeline.json")
    atomic_write_text(session_dir / "style.json", direction_file.read_text(encoding="utf-8"))
    atomic_write_json(
        session_dir / "out" / "approval.json",
        {
            "direction": direction,
            "storyboardRevision": current_rev,
            "approvedAt": utc_now_iso(),
        },
    )
    state["direction"] = direction
    state["storyboardRevision"] = current_rev
    state["stage"] = "shots"
    _sync_shots_state(state, timeline, reset_status=False)
    save_job_state(session_dir, state)
    if spool_dir:
        (spool_dir / "inbox").mkdir(parents=True, exist_ok=True, mode=0o700)
        os.rename(session_dir, spool_dir / "inbox" / session_dir.name)
    return {
        "job": session_dir.name,
        "action": "approved",
        "direction": direction,
        "storyboardRevision": current_rev,
        "stage": "shots",
    }


# --- Ops webhook alerts -------------------------------------------------------------------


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
    forward_to_penelope(["--source", "kiwi", "--check", str(CHECK), "--status", str(status),
                         "--severity", str(severity), "--summary", str(summary)[:200]])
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
        "timestamp": utc_now_iso(),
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
    """Full alert state: status, reason (job-failed, unit-failure, sign-in, quota) and jobFailed,
    which stays set until a later job succeeds."""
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


# --- Discord approval alerts --------------------------------------------------------------
# Approval alerts go to Discord only, never to the site-outage (Valkyrie) webhook: Valkyrie
# treats status down/degraded/up as outage state transitions (there is no non-state info event,
# so posting "up" would look like a recovery and "degraded" would fire a warning state change).

DISCORD_CREDENTIAL_NAME = "discord-webhook.url"
APPROVAL_ALERTS_FILE = "approval-alerts.json"
APPROVAL_REMINDER_SECONDS = 24 * 3600


def discord_credential_path():
    creds = os.environ.get("CREDENTIALS_DIRECTORY")
    if creds and (Path(creds) / DISCORD_CREDENTIAL_NAME).is_file():
        return Path(creds) / DISCORD_CREDENTIAL_NAME
    override = os.environ.get("PANTHER_DISCORD_WEBHOOK_FILE")
    return (
        Path(override)
        if override
        else Path.home() / ".local/share/panther-creds" / DISCORD_CREDENTIAL_NAME
    )


def discord_webhook_url():
    # Bare Discord webhook URL from the credential file, or None. Never logs the URL.
    path = discord_credential_path()
    try:
        url = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return url or None


def post_discord(message):
    url = discord_webhook_url()
    if not url:
        print("discord approval alert skipped: no discord credential configured", file=sys.stderr)
        return False
    request = urllib.request.Request(
        url,
        data=json.dumps({"content": message}).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "panther-video-worker/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return 200 <= response.status < 300
    except urllib.error.HTTPError as exc:
        print(f"discord approval alert failed: HTTP {exc.code}", file=sys.stderr)
    except (OSError, ValueError) as exc:
        # Exception text can contain the webhook URL, so log only the type.
        print(f"discord approval alert failed: {type(exc).__name__}", file=sys.stderr)
    return False


def _read_approval_alerts(spool):
    path = Path(spool) / APPROVAL_ALERTS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_approval_alerts(spool, data):
    atomic_write_json(Path(spool) / APPROVAL_ALERTS_FILE, data)


def _awaiting_revision(job_dir: Path):
    for rel in (Path("out/approval-request.json"), Path("out/state.json")):
        path = job_dir / rel
        if not path.is_file():
            continue
        try:
            rev = json.loads(path.read_text(encoding="utf-8")).get("storyboardRevision")
            if isinstance(rev, str) and rev.strip():
                return rev.strip()
        except (OSError, ValueError):
            continue
    return None


def _parse_iso_utc(text):
    if not isinstance(text, str) or not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _approval_alert_message(spool: Path, job_name: str, revision: str, *, reminder: bool = False):
    spool = spool.resolve()
    job_dir = spool / "awaiting-approval" / job_name
    agent_py = Path(__file__).resolve()
    prefix = "Reminder: " if reminder else ""
    return (
        f"{prefix}Panther procedural video job {job_name} is waiting for a style direction pick "
        f"(a|b|c). Review {job_dir}/out/approval.md and {job_dir}/out/style/directions.png, then "
        f"run: python3 {agent_py} approve --spool {spool} --job {job_name} "
        f"--direction a|b|c --revision {revision}"
    )


def notify_awaiting_approvals(spool):
    """Alert on Discord for jobs in awaiting-approval/ (once on entry, remind at most every 24 h)."""
    spool = Path(spool).resolve()
    awaiting_dir = spool / "awaiting-approval"
    waiting = (
        sorted(p for p in awaiting_dir.iterdir() if p.is_dir())
        if awaiting_dir.is_dir()
        else []
    )
    waiting_names = {p.name for p in waiting}
    tracked = _read_approval_alerts(spool)
    changed = False

    for stale in [name for name in tracked if name not in waiting_names]:
        del tracked[stale]
        changed = True

    now = utc_now()
    now_iso = now.isoformat().replace("+00:00", "Z")
    for job_dir in waiting:
        job_name = job_dir.name
        revision = _awaiting_revision(job_dir)
        if not revision:
            continue
        entry = tracked.get(job_name)
        is_new_or_changed = not isinstance(entry, dict) or entry.get("revision") != revision
        if is_new_or_changed:
            msg = _approval_alert_message(spool, job_name, revision, reminder=False)
            if post_discord(msg):
                tracked[job_name] = {
                    "revision": revision,
                    "firstSent": now_iso,
                    "lastSent": now_iso,
                    "reminders": 0,
                }
                changed = True
            continue

        last_dt = _parse_iso_utc(entry.get("lastSent"))
        if last_dt is not None and (now - last_dt).total_seconds() < APPROVAL_REMINDER_SECONDS:
            continue
        msg = _approval_alert_message(spool, job_name, revision, reminder=True)
        if post_discord(msg):
            tracked[job_name] = {
                "revision": revision,
                "firstSent": entry.get("firstSent") or now_iso,
                "lastSent": now_iso,
                "reminders": int(entry.get("reminders", 0)) + 1,
            }
            changed = True

    if changed:
        _write_approval_alerts(spool, tracked)


def safe_notify_awaiting_approvals(spool):
    """Run approval alert checks without ever failing a worker tick or leaking URLs."""
    try:
        notify_awaiting_approvals(spool)
    except Exception as exc:  # noqa: BLE001
        print(f"discord approval alert error: {type(exc).__name__}", file=sys.stderr)


# --- Spool worker -------------------------------------------------------------------------


def worker_tick(spool):
    """Claim the oldest inbox job and advance it by ONE pipeline step."""
    spool = Path(spool).resolve()
    for name in ("inbox", "running", "awaiting-approval", "done", "failed"):
        (spool / name).mkdir(parents=True, exist_ok=True, mode=0o700)
    jobs = sorted(
        (p for p in (spool / "inbox").iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime
    )
    if not jobs:
        if memory_ok():
            idle_recovery(spool)
        safe_notify_awaiting_approvals(spool)
        return OK
    if not memory_ok():
        print(
            "MemAvailable is below 1.5 GiB; leaving this tick for the household.", file=sys.stderr
        )
        safe_notify_awaiting_approvals(spool)
        return OK
    LOCK.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = os.open(LOCK, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Another Kiwi worker holds the shared lock.", file=sys.stderr)
        safe_notify_awaiting_approvals(spool)
        return OK
    try:
        code = _claim(spool, jobs[0])
        safe_notify_awaiting_approvals(spool)
        return code
    finally:
        os.close(lock)


def _claim(spool, inbox_job):
    job = spool / "running" / inbox_job.name
    os.rename(inbox_job, job)
    try:
        summary = advance_step(job)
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
            {"reason": "job-failed", "job": job.name, **stop.details},
            reason="job-failed",
        )
        print(stop, file=sys.stderr)
        return FAILED

    stage = summary["stage"]
    if stage == "done":
        shutil.move(str(job), str(spool / "done" / job.name))
        print(json.dumps({"job": job.name, **summary}))
        report(spool, "up", f"job {job.name} completed", {"reason": "job-done", "job": job.name})
        return OK

    if stage == "awaiting-approval":
        shutil.move(str(job), str(spool / "awaiting-approval" / job.name))
    else:
        os.rename(job, spool / "inbox" / job.name)

    # If the worker was degraded (quota/sign-in) and not waiting on a prior job failure, recover now.
    alert_state = read_state(spool)
    if alert_state["status"] == "degraded" and not alert_state["jobFailed"]:
        report(
            spool,
            "up",
            f"job {job.name} advanced to {stage}",
            {"reason": "resumed", "job": job.name, "stage": stage},
        )
    print(json.dumps({"job": job.name, **summary}))
    return OK


# --- CLI ----------------------------------------------------------------------------------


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

    app = sub.add_parser("approve")
    app.add_argument("--spool")
    app.add_argument("--job")
    app.add_argument("--session")
    act = app.add_mutually_exclusive_group(required=True)
    act.add_argument("--direction", choices=DIRECTIONS)
    act.add_argument("--changes")
    app.add_argument("--revision")

    note = sub.add_parser("alert")
    note.add_argument("--spool", default=str(Path.home() / "panther-procedural-video/spool"))
    kind = note.add_mutually_exclusive_group(required=True)
    kind.add_argument("--unit-failure", action="store_true")
    kind.add_argument("--test", action="store_true")
    kind.add_argument("--test-approval", action="store_true")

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
        elif args.test_approval:
            ok = post_discord("Panther procedural video approval alert test")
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
        if args.command == "approve":
            print(
                json.dumps(
                    approve_job(
                        session=args.session,
                        spool=args.spool,
                        job=args.job,
                        direction=args.direction,
                        revision=args.revision,
                        changes=args.changes,
                    )
                )
            )
            return OK
        return worker_tick(args.spool)
    except Stop as stop:
        print(stop, file=sys.stderr)
        return stop.code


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

