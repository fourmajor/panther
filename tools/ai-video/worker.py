#!/usr/bin/env python3
"""Approval-triggered AI session video worker (plan 14, Meta Muse Video 2).

Watches Panther for planned episodes whose scene storyboards have all been
owner-approved, then runs the full audio-first pipeline automatically within
the $9.00 session budget cap:
  1. Fetch approved episode scenes + editorial artifacts (audio script, cast lock, frames).
  2. Synthesize distinct gender-verified Gemini TTS voices + continuous orchestral score.
  3. Build and validate shotbook.json + presigned dialogue audio windows.
  4. Generate Meta Muse Video 2 takes sequentially via tools/ai-video/ai_video.py.
  5. Cut with native synchronized audio + off-screen narration + ducked score (-14 LUFS, 48 kHz AAC).
  6. Deliver (ffprobe verification, 16-panel contact sheet, <10 MB Discord copy).
  7. Upload to Panther as the official session-video asset, publish Discord-inlineable MP4,
     update session pipeline progress, and notify Discord.

Usage:
  worker.py poll --work-dir DIR [--game GAME] [--approved-after ISO] [--once] [--dry-run]
  worker.py run  --game GAME --episode EPISODE_ID --work-dir DIR [--prepare-only] [--skip-publish] [--force]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[2]
AI_VIDEO_DIR = Path(__file__).resolve().parent
SRC_DIR = REPO_ROOT / "src"
for p in (str(AI_VIDEO_DIR), str(SRC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import ai_video  # noqa: E402
from panther_journal import cloud, workflows  # noqa: E402

SITE_URL = os.environ.get("PANTHER_SITE_URL", "https://panther.fourmajor.com").rstrip("/")
USER_AGENT = "PantherVideoWorker/1.0"
DEFAULT_BUDGET_USD = 9.00
TTS_CAP_USD = 1.00

# Official Gemini TTS voice presets grouped by vocal gender for automatic guardrails.
GEMINI_MALE_VOICES = {
    "Achird", "Algenib", "Algieba", "Alnilam", "Charon", "Enceladus", "Fenrir",
    "Iapetus", "Orus", "Puck", "Rasalgethi", "Sadachbia", "Sadaltager", "Schedar",
    "Umbriel", "Zubenelgenubi",
}
GEMINI_FEMALE_VOICES = {
    "Achernar", "Aoede", "Autonoe", "Callirrhoe", "Despina", "Erinome", "Gacrux",
    "Kore", "Laomedeia", "Leda", "Pulcherrima", "Sulafat", "Vindemiatrix", "Zephyr",
}
MALE_FALLBACK_ORDER = [
    "Iapetus", "Achird", "Enceladus", "Schedar", "Umbriel", "Alnilam",
    "Algieba", "Rasalgethi", "Orus", "Fenrir", "Puck", "Charon",
]
FEMALE_FALLBACK_ORDER = [
    "Aoede", "Kore", "Leda", "Sulafat", "Callirrhoe", "Despina",
    "Vindemiatrix", "Gacrux", "Zephyr",
]

STYLE_BASE = (
    "Grounded photorealistic dark-fantasy live-action cinema shot on 35mm anamorphic lens, "
    "natural skin and material textures, physically plausible lighting, believable anatomy and hands, "
    "continuous purposeful movement and natural body language throughout, characters actively engaged "
    "with their surroundings rather than standing idly or posing at camera, no subtitles, no on-screen text."
)
DIALOGUE_AUDIO_PREFIX = (
    "The soundtrack is the supplied Audio 1 spoken verbatim by this character: "
    "voice only, no music, no score, no other voices. "
)
SCENE_AUDIO_SUFFIX = (
    " Audio: natural environmental scene sound and foley only; no music, no score, no spoken dialogue."
)


def _slug(value: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
    return s[:64] or "session"


def _read_regular_secret(path: Path) -> str:
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise RuntimeError(f"Secret file must be a regular non-symlink file: {path.name}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise RuntimeError(f"Secret file must be a regular file: {path.name}")
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            fd = -1
            return fh.read(4096).strip()
    finally:
        if fd >= 0:
            os.close(fd)


def _ensure_openrouter_key() -> str:
    """Resolve OpenRouter API key into env (never logged/printed)."""
    if os.environ.get("OPENROUTER_API_KEY", "").strip():
        return os.environ["OPENROUTER_API_KEY"].strip()
    candidates = []
    if os.environ.get("OPENROUTER_KEY_FILE"):
        candidates.append(Path(os.environ["OPENROUTER_KEY_FILE"].strip()))
    cred_dir = os.environ.get("CREDENTIALS_DIRECTORY", "").strip()
    if cred_dir:
        candidates.append(Path(cred_dir) / "openrouter.key")
    candidates.append(Path.home() / ".local/share/panther-creds/openrouter.key")
    for path in candidates:
        if path.exists():
            val = _read_regular_secret(path)
            if val:
                os.environ["OPENROUTER_API_KEY"] = val
                return val
    raise RuntimeError(
        "OpenRouter API key unavailable. Set OPENROUTER_API_KEY or OPENROUTER_KEY_FILE "
        "(or stage ~/.local/share/panther-creds/openrouter.key)."
    )


def _discord_webhook_url() -> str | None:
    candidates = []
    if os.environ.get("DISCORD_WEBHOOK_FILE"):
        candidates.append(Path(os.environ["DISCORD_WEBHOOK_FILE"].strip()))
    cred_dir = os.environ.get("CREDENTIALS_DIRECTORY", "").strip()
    if cred_dir:
        candidates.append(Path(cred_dir) / "discord-webhook.url")
    candidates.extend([
        Path.home() / ".local/share/panther-creds/discord-webhook.url",
        Path("/etc/unicorn-crew/secrets/discord-webhook.url"),
    ])
    for path in candidates:
        try:
            if path.exists():
                val = _read_regular_secret(path)
                if val.startswith("https://"):
                    return val
        except OSError:
            continue
    return None


def post_discord(text: str) -> bool:
    url = _discord_webhook_url()
    if not url:
        return False
    body = json.dumps({"content": text[:1900], "allowed_mentions": {"parse": []}}).encode()
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status < 300
    except Exception as exc:  # noqa: BLE001 - never log webhook URL
        print(f"discord notify failed: {type(exc).__name__}", file=sys.stderr)
        return False


def _parse_iso_epoch(value: str | None) -> float:
    if not value:
        return 0.0
    text = str(value).strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return 0.0


def _ffprobe_json(path: Path) -> dict:
    raw = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height,sample_rate:format=duration,size",
            "-of",
            "json",
            str(path),
        ],
        text=True,
    )
    return json.loads(raw)


def _download_object(cfg: dict, key: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = cloud.api(cfg, "GET", "/object-url", params={"key": key})["url"]
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = resp.read()
    dest.write_bytes(data)
    return dest


def _fetch_json_object(cfg: dict, key: str) -> dict:
    url = cloud.api(cfg, "GET", "/object-url", params={"key": key})["url"]
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _convert_to_png(src: Path, dst: Path, *, scale: str | None = None) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-threads", "2", "-i", str(src)]
    if scale:
        cmd.extend(["-vf", scale])
    cmd.extend(["-frames:v", "1", str(dst)])
    subprocess.run(cmd, check=True)
    return dst


def _list_all_episodes(cfg: dict, game_id: str) -> list[dict]:
    records, cursor = [], None
    for _ in range(25):
        params = {"gameId": game_id, **({"cursor": cursor} if cursor else {})}
        page = cloud.api(cfg, "GET", "/episodes", params=params)
        records.extend(page.get("records") or [])
        cursor = page.get("cursor")
        if not cursor:
            break
    return records


def _list_all_scenes(cfg: dict, game_id: str, episode_id: str) -> list[dict]:
    records, cursor = [], None
    for _ in range(25):
        params = {
            "gameId": game_id,
            "episodeId": episode_id,
            **({"cursor": cursor} if cursor else {}),
        }
        page = cloud.api(cfg, "GET", "/scenes", params=params)
        records.extend(page.get("records") or [])
        cursor = page.get("cursor")
        if not cursor:
            break
    return records


def _finished_video_scope(cfg: dict, game_id: str, episode_id: str, session_id: str | None) -> tuple[bool, bool]:
    """Return (this_episode_done, other_episode_owns_session_video).

    Matches exact episodeId first so replayed/revised episodes for the same session can still
    trigger automatically in preview mode instead of being silently skipped. Legacy assets
    without episodeRef.episodeId still deduplicate by sessionId.
    """
    this_episode_done = False
    other_session_video = False
    cursor = None
    for _ in range(10):
        params = {"gameId": game_id, "section": "videos", "limit": 50, **({"cursor": cursor} if cursor else {})}
        page = cloud.api(cfg, "GET", "/assets", params=params)
        for asset in page.get("assets") or []:
            meta = asset.get("metadata") or {}
            extra = meta.get("extra") or {}
            if extra.get("relationshipRole") != "finished":
                continue
            ep_ref = extra.get("episodeRef") or {}
            ref_ep = ep_ref.get("episodeId")
            if ref_ep == episode_id:
                this_episode_done = True
            elif session_id and meta.get("sessionId") == session_id and asset.get("kind") == "session-video":
                if ref_ep:
                    other_session_video = True
                else:
                    this_episode_done = True
        cursor = page.get("cursor")
        if not cursor:
            break
    return this_episode_done, other_session_video


def _episode_has_finished_video(cfg: dict, game_id: str, episode_id: str, session_id: str | None) -> bool:
    done, _other = _finished_video_scope(cfg, game_id, episode_id, session_id)
    return done


def approval_summary(episode: dict, scenes: list[dict]) -> dict | None:
    """Return ordered approved scenes + fingerprint, or None if not 100% owner-approved."""
    order = episode.get("sceneIds") or []
    if not order:
        return None
    by_id = {s["id"]: s for s in scenes}
    ordered = []
    latest_updated = 0.0
    fp_parts = [episode["gameId"], episode["id"]]
    for sid in order:
        scene = by_id.get(sid)
        if not scene:
            return None
        board = scene.get("storyboard") or {}
        decision = board.get("decision") or {}
        if (
            scene.get("planningState") != "ready"
            or board.get("origin") != "ai"
            or decision.get("action") != "approved"
            or decision.get("revision") != board.get("revision")
            or not board.get("shots")
        ):
            return None
        ordered.append(scene)
        latest_updated = max(latest_updated, _parse_iso_epoch(scene.get("updatedAt")))
        fp_parts.append(f"{sid}:{board['revision']}:{decision['action']}")
    fingerprint = hashlib.sha256("|".join(fp_parts).encode("utf-8")).hexdigest()
    run_id = hashlib.sha256(f"ai-video-v2:{fingerprint}".encode("utf-8")).hexdigest()
    return {
        "scenes": ordered,
        "fingerprint": fingerprint,
        "runId": run_id,
        "approvedAt": latest_updated,
    }


# ---------- Markdown artifact parsers ----------


def _parse_markdown_tables(markdown: str) -> list[tuple[list[str], list[list[str]]]]:
    tables = []
    lines = markdown.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|?$", lines[i + 1].strip()):
            header = [c.strip().strip("`*") for c in line.strip("|").split("|")]
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cols = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if len(cols) >= len(header):
                    rows.append(cols[: len(header)])
                i += 1
            tables.append((header, rows))
        else:
            i += 1
    return tables


def _infer_gender_hint(speaker_id: str, text_blob: str) -> str | None:
    low = text_blob.lower()
    if speaker_id == "narrator":
        return "male"
    female_hits = len(re.findall(r"\b(she|her|hers|woman|lady|witch|queen|girl|female|actress|soprano|alto)\b", low))
    male_hits = len(re.findall(r"\b(he|him|his|man|baritone|tenor|bass|swashbuckler|paladin|bearded|beard|stubble|guy|male)\b", low))
    if male_hits > female_hits:
        return "male"
    if female_hits > male_hits:
        return "female"
    return None


def _col_idx(headers: list[str], *patterns: str) -> int | None:
    """Find the first column index whose normalized header matches any pattern."""
    norm = [re.sub(r"[^a-z0-9]+", "", h.lower()) for h in headers]
    for pat in patterns:
        for idx, name in enumerate(norm):
            if pat == name or (len(pat) >= 3 and pat in name):
                return idx
    return None


def parse_audio_script(markdown: str, cast_markdown: str = "") -> tuple[dict, list[dict], list[dict]]:
    """Parse voice cast, numbered lines, and music cue sheet from video-audio-script markdown."""
    voices: dict[str, dict] = {}
    lines_out: list[dict] = []
    cues_out: list[dict] = []
    tables = _parse_markdown_tables(markdown)
    used_voices: set[str] = set()
    voice_notes: list[str] = []

    for header, rows in tables:
        h = [x.lower() for x in header]
        if any("speaker" in x for x in h) and any("voice" in x for x in h):
            c_speaker = _col_idx(header, "speaker")
            c_voice = _col_idx(header, "geminittsvoice", "ttsvoice", "voice")
            c_role = _col_idx(header, "role", "character")
            c_dir = _col_idx(header, "styledirection", "direction", "style", "instructions", "notes")
            if c_speaker is None or c_voice is None:
                continue
            for row in rows:
                if len(row) <= max(c_speaker, c_voice):
                    continue
                sid = row[c_speaker].strip("`* ").lower()
                if not sid:
                    continue
                role = row[c_role].strip("* ") if c_role is not None and len(row) > c_role else sid
                raw_voice = re.sub(r"[^A-Za-z]", "", row[c_voice])
                direction = row[c_dir].strip("* ") if c_dir is not None and len(row) > c_dir else ""
                # Combine role + direction + speaker's cast-lock section for gender verification.
                cast_snip = ""
                m_cast = re.search(rf"###[^\n]*`{re.escape(sid)}`[\s\S]*?(?=\n###|\n##|\Z)", cast_markdown, re.I)
                if m_cast:
                    cast_snip = m_cast.group(0)
                gender = _infer_gender_hint(sid, f"{role} {direction} {cast_snip}")
                chosen = raw_voice
                if gender == "male" and chosen not in GEMINI_MALE_VOICES:
                    chosen = next((v for v in MALE_FALLBACK_ORDER if v not in used_voices), "Iapetus")
                    voice_notes.append(f"{sid}: replaced {raw_voice!r} with male preset {chosen!r}")
                elif gender == "female" and chosen not in GEMINI_FEMALE_VOICES:
                    chosen = next((v for v in FEMALE_FALLBACK_ORDER if v not in used_voices), "Aoede")
                    voice_notes.append(f"{sid}: replaced {raw_voice!r} with female preset {chosen!r}")
                elif chosen not in GEMINI_MALE_VOICES and chosen not in GEMINI_FEMALE_VOICES:
                    chosen = next((v for v in MALE_FALLBACK_ORDER if v not in used_voices), "Orus")
                    voice_notes.append(f"{sid}: replaced unknown {raw_voice!r} with {chosen!r}")
                used_voices.add(chosen)
                voices[sid] = {"voice": chosen, "instructions": direction or f"Natural expressive voice for {role}."}

        elif any("lineid" in re.sub(r"[^a-z0-9]+", "", x) or x.strip() == "id" for x in h) and any(
            k in re.sub(r"[^a-z0-9]+", "", x) for x in h for k in ("exactwords", "words", "text", "line")
        ):
            c_id = _col_idx(header, "lineid", "id")
            c_speaker = _col_idx(header, "speaker", "character")
            c_mode = _col_idx(header, "type", "mode", "kind")
            c_text = _col_idx(header, "exactwords", "words", "text", "dialogue")
            c_deliv = _col_idx(header, "delivery", "direction", "performance")
            c_sec = _col_idx(header, "targets", "targetseconds", "target", "seconds", "duration")
            if c_id is None or c_speaker is None or c_text is None:
                continue
            for row in rows:
                if len(row) <= max(c_id, c_speaker, c_text):
                    continue
                lid = row[c_id].strip("`* ")
                if not re.fullmatch(r"L\d+", lid):
                    continue
                speaker = row[c_speaker].strip("`* ").lower()
                mode_raw = row[c_mode].lower() if c_mode is not None and len(row) > c_mode else ""
                mode = "dialogue" if ("dialogue" in mode_raw or "lip" in mode_raw or "on-screen" in mode_raw) and "narration" not in mode_raw else "narration"
                text = row[c_text].strip().strip('"“”')
                delivery = row[c_deliv].strip() if c_deliv is not None and len(row) > c_deliv else ""
                m_sec = re.search(r"(\d+(?:\.\d+)?)", row[c_sec]) if c_sec is not None and len(row) > c_sec else None
                target_s = float(m_sec.group(1)) if m_sec else max(2.0, len(text.split()) / 2.6)
                lines_out.append({
                    "id": lid,
                    "speaker": speaker,
                    "mode": mode,
                    "text": text,
                    "delivery": delivery,
                    "targetSeconds": target_s,
                })

        elif any("mood" in x or "cue" in x or "section" in x for x in h) and any("tempo" in x or "time" in x for x in h):
            c_sec_name = _col_idx(header, "section", "cue")
            c_time = _col_idx(header, "timeapprox", "timecode", "time")
            c_mood = _col_idx(header, "moodtempo", "mood")
            c_tempo = _col_idx(header, "tempo", "moodtempo")
            c_notes = _col_idx(header, "underspeech", "notes", "ducking")
            for row in rows:
                cues_out.append({
                    "section": row[c_sec_name].strip("* ") if c_sec_name is not None and len(row) > c_sec_name else row[0].strip("* "),
                    "timecode": row[c_time].strip("* ") if c_time is not None and len(row) > c_time else "",
                    "mood": row[c_mood].strip("* ") if c_mood is not None and len(row) > c_mood else "",
                    "tempo": row[c_tempo].strip("* ") if c_tempo is not None and len(row) > c_tempo else "",
                    "notes": row[c_notes].strip("* ") if c_notes is not None and len(row) > c_notes else "",
                })

    if not lines_out:
        raise RuntimeError("Audio script parsed 0 spoken lines — refusing to generate voiceless video")
    if "_default" not in voices:
        voices["_default"] = voices.get("narrator") or {"voice": "Charon", "instructions": "Measured gothic baritone."}
    if voice_notes:
        print("Voice gender guard adjustments:", "; ".join(voice_notes))
    return voices, lines_out, cues_out


def _clean_identity_block(raw: str, cid: str) -> str:
    """Turn a cast-lock identity blockquote into clean camera-ready visual description only."""
    text = re.sub(r"`[^`]+\.(?:png|webp|jpg|jpeg|glb)`", "", raw)
    # Strip editorial/audit parentheticals like "(identity locked to pinned portrait ...; age, face, ...)".
    text = re.sub(
        r"\s*\([^)]*(?:identity\s+locked|pinned\s+portrait|preserved\s+strictly|unverified\s+traits)[^)]*\)",
        "",
        text,
        flags=re.I,
    )
    # Strip trailing transient spell-casting lists that cause characters to wave hands/cast in dialogue shots.
    text = re.sub(r",?\s*\bcasting\b[^.]+(?=\.|$)", "", text, flags=re.I)
    # Strip markdown italics/bold markers and normalize whitespace/punctuation.
    text = re.sub(r"[*_`]+", "", text)
    text = re.sub(r"\s+([,.;:])", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) < 45:
        base = text.rstrip(".") or cid
        text = f"{base}, grounded photorealistic live-action appearance and wardrobe matching the reference portrait."
    return text


def parse_cast_lock(markdown: str) -> dict[str, dict]:
    """Extract per-character portrait keys and clean visual-only identity blocks from video-cast-lock."""
    cast: dict[str, dict] = {}
    sections = re.split(r"(?m)^###\s+", markdown)
    for sec in sections[1:]:
        first_line = sec.splitlines()[0]
        m_id = re.search(r"`([a-z0-9-]+)`", first_line)
        if not m_id:
            continue
        cid = m_id.group(1)
        m_portrait = re.search(r"Portrait(?:\s+key)?:\s*`([^`]+)`", sec, re.I)
        portrait_key = m_portrait.group(1).strip() if m_portrait else None
        # Verbatim identity block lives in blockquote lines after "Identity Block" (allowing blank lines before '>').
        identity = ""
        m_block = re.search(r"Identity\s+Block[^\n]*\n+(?:\s*\n)*((?:\s*>[^\n]*\n?)+)", sec, re.I)
        if m_block:
            identity = " ".join(
                re.sub(r"^\s*>\s*", "", ln).strip()
                for ln in m_block.group(1).splitlines()
                if ln.strip()
            )
        if not identity:
            identity = f"{cid}, grounded photorealistic live-action dark-fantasy adventurer matching the pinned official reference portrait."
        clean_id = _clean_identity_block(identity, cid)
        cast[cid] = {
            "identity": clean_id,
            "portraitKey": portrait_key,
        }
    if re.search(r"games/[a-z0-9-]+/assets/[^`\s]+\.(?:png|webp|jpg|jpeg)", markdown, re.I) and not any(
        v.get("portraitKey") for v in cast.values()
    ):
        raise RuntimeError("Cast lock contains portrait keys, but 0 portraitKey entries were parsed")
    return cast


def parse_location_lock(markdown: str) -> dict[str, str]:
    """Extract recurring location locks (LOC-01, LOC-02, ...) from video-cast-lock markdown."""
    locs: dict[str, str] = {}
    for line in markdown.splitlines():
        m = re.match(
            r"^\s*(?:\d+\.|[-*])\s+\*\*(LOC-\d+)\s*[—–-]\s*([^*]+?)\*\*:?\s*(.+)$",
            line.strip(),
            flags=re.I,
        )
        if not m:
            continue
        loc_id = m.group(1).upper()
        title = m.group(2).strip().rstrip(":.")
        desc = re.sub(r"\s*\*?Used in\s+[^*.\n]+\.?\*?\s*$", "", m.group(3), flags=re.I).strip()
        desc = re.sub(r"[*_`]+", "", desc).strip()
        desc = re.sub(r"^Photorealistic\s+live-action\s+", "", desc, flags=re.I).strip()
        if desc and desc[0].islower():
            desc = desc[0].upper() + desc[1:]
        full = f"{title}: {desc}" if title.lower() not in desc.lower() else desc
        if len(full) > 420:
            # Prefer trimming at a clean sentence or semicolon boundary.
            window = full[:417]
            for sep in (". ", "; "):
                pos = window.rfind(sep)
                if pos >= 180:
                    full = window[:pos].rstrip(",;:") + "."
                    break
            else:
                full = window.rsplit(" ", 1)[0].rstrip(",;:") + "."
        locs[loc_id] = full
    return locs


def _scrub_video_description(desc: str, loc_map: dict[str, str]) -> tuple[str, str | None]:
    """Strip still-frame/editorial/audit boilerplate so video models receive clean kinetic direction."""
    text = desc or ""
    # Detect explicit LOC-xx reference before stripping tags.
    loc_match = re.search(r"\b(LOC-\d+)\b", text, flags=re.I)
    found_loc = loc_match.group(1).upper() if loc_match and loc_match.group(1).upper() in loc_map else None

    # Remove leading storyboard / shot-list header metadata.
    text = re.sub(r"^Opening frame[:.]\s*", "", text, flags=re.I)
    text = re.sub(r"^Lines?\s+[^|]+\|\s*[^|]+\|\s*(?:non-)?dialogue[^.]*\.\s*", "", text, flags=re.I)
    text = re.sub(
        r"^(?:Music\s+open\s*\+\s*)?L\d+(?:\s*[,+–-]\s*L?\d+)*\s*\([^)]*\)(?:\s*\+\s*[^—–-]+)?\s*[—–-]\s*master\s+\d+(?:\.\d+)?\s*[–-]\s*\d+(?:\.\d+)?\s*s(?:;\s*[^.]+)?\.\s*",
        "",
        text,
        flags=re.I,
    )

    # Strip sentences/clauses that freeze video generation or add non-visual editorial metadata.
    strip_patterns = [
        r"\s*Composed first frame of this shot[^.]*\.?",
        r"\s*Transition:\s*[^.]*\.?",
        r"\s*Source:\s*[^.]*\.?",
        r"\s*Continuity:\s*[^.]*\.?",
        r"\s*Lip-sync required\.?",
        r"\s*Music drops toward silence\.?",
        r"\s*No resolution of the combat\.?",
        r";?\s*the shot holds\s+\d+(?:\.\d+)?s\s+past\s+the\s+\d+(?:\.\d+)?s\s+line\s+to\s+meet\s+the\s+\d+(?:\.\d+)?s\s+minimum\.?",
        r";?\s*the shot holds\s+\d+(?:\.\d+)?s\s+past[^.\n]*(?:\.\d+[^.\n]*)*\.?",
        r"\s*,?\s*one action per beat\.?",
        r"\s*Photorealistic live-action\.?",
        r"\s*\((?:LOC-\d+|PROP-\d+|FX-\d+|cast-lock[^)]*|uncataloged;[^)]*)\)",
    ]
    for pat in strip_patterns:
        text = re.sub(pat, "", text, flags=re.I)

    # Replace bare line-ID tokens ("speaks L04", "delivers L13", "shouts L11") with natural prose.
    text = re.sub(r"\b(speaks|delivers|shouts|says)\s+L\d+\b", r"\1 the line", text, flags=re.I)
    text = re.sub(r"\bLOC-\d+\b\.?\s*", "", text, flags=re.I)
    # Convert raw decimal beat timestamps ("Beat 54.75-56.5: ... Beat 56.5-58.5: ...") into natural sequential action.
    beat_idx = [0]

    def _replace_beat(_m: re.Match) -> str:
        beat_idx[0] += 1
        return "" if beat_idx[0] == 1 else "Then "

    text = re.sub(r"\bBeat\s+\d+(?:\.\d+)?\s*[-–—]\s*\d+(?:\.\d+)?\s*:\s*", _replace_beat, text, flags=re.I)
    text = re.sub(r"[*_`]+", "", text)
    text = re.sub(r"\s+([,.;:])", r"\1", text)
    text = re.sub(r'([.!?]["”])\.', r"\1", text)
    text = re.sub(r"\.{2,}", ".", text)
    text = re.sub(r"\s+", " ", text).strip()
    if text and not text.endswith((".", "!", "?", '"', "”")):
        text += "."
    return text, found_loc


def _format_camera_direction(camera: str, *, has_cast: bool, is_dialogue: bool) -> str:
    """Keep camera movement alive on character shots instead of freezing on bare 'static'."""
    cam = re.sub(r"\s+", " ", (camera or "").strip())
    if has_cast and re.search(r"\bstatic\b", cam, flags=re.I):
        replacement = "gentle handheld breathing with subtle push-in" if is_dialogue else "subtle dynamic handheld tracking"
        cam = re.sub(r"\bstatic\b", replacement, cam, flags=re.I)
    elif has_cast and not cam:
        cam = "gentle handheld breathing, medium shot" if is_dialogue else "smooth motivated camera movement"
    return cam


# ---------- Audio lock (TTS + trim + timing + score) ----------


def _trim_silence(src: Path, dst: Path) -> float:
    dst.parent.mkdir(parents=True, exist_ok=True)
    # Trim leading/trailing silence gently (-42 dB), resample to 48 kHz mono 16-bit WAV.
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-y",
            "-threads",
            "2",
            "-i",
            str(src),
            "-af",
            "silenceremove=start_periods=1:start_silence=0.05:start_threshold=-42dB,"
            "areverse,silenceremove=start_periods=1:start_silence=0.05:start_threshold=-42dB,areverse",
            "-ar",
            "48000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(dst),
        ],
        check=True,
    )
    info = _ffprobe_json(dst)
    dur = float(info["format"].get("duration") or 0.0)
    if dur < 0.2:
        shutil.copy2(src, dst)
        dur = float(_ffprobe_json(dst)["format"].get("duration") or 1.0)
    return round(dur, 3)


def _fit_narration_clip(src: Path, dst: Path, max_seconds: float) -> float:
    """Fit a narration clip cleanly inside max_seconds: trim internal dead air first, then gentle pitch-preserving atempo."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    cur = float(_ffprobe_json(src)["format"].get("duration") or 0.0)
    if cur <= max_seconds + 0.02:
        shutil.copy2(src, dst)
        return round(cur, 3)

    # Step 1: tighten overly long internal pauses (>0.32s) without changing vocal timbre.
    tight = dst.with_suffix(".tight.wav")
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-threads", "2",
            "-i", str(src),
            "-af", "silenceremove=stop_periods=-1:stop_duration=0.32:stop_threshold=-40dB",
            "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(tight),
        ],
        check=True,
    )
    tight_dur = float(_ffprobe_json(tight)["format"].get("duration") or cur)
    work_src = tight if 0.3 < tight_dur < cur else src
    work_dur = tight_dur if work_src is tight else cur

    if work_dur <= max_seconds + 0.02:
        shutil.move(str(work_src), str(dst)) if work_src is tight else shutil.copy2(src, dst)
        if tight.exists():
            tight.unlink(missing_ok=True)
        return round(work_dur, 3)

    # Step 2: gentle pitch-preserving atempo to fit cleanly within max_seconds.
    ratio = work_dur / max(0.5, max_seconds)
    filters = []
    rem = ratio
    while rem > 1.9:
        filters.append("atempo=1.9")
        rem /= 1.9
    filters.append(f"atempo={rem:.4f}")
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-threads", "2",
            "-i", str(work_src),
            "-af", ",".join(filters),
            "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(dst),
        ],
        check=True,
    )
    if tight.exists():
        tight.unlink(missing_ok=True)
    return round(float(_ffprobe_json(dst)["format"].get("duration") or max_seconds), 3)


def synthesize_voices(session_dir: Path, voices: dict, lines: list[dict]) -> dict[str, dict]:
    audio_dir = session_dir / "audio"
    raw_dir = audio_dir / "voices_raw"
    trim_dir = audio_dir / "voices"
    audio_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)
    trim_dir.mkdir(parents=True, exist_ok=True)

    paced_lines = []
    for ln in lines:
        delivery = ln.get("delivery", "")
        if ln.get("mode") == "narration" and ln.get("targetSeconds"):
            pace_hint = f"Keep a brisk, steady cinematic pace (~{ln['targetSeconds']:.0f}s) without long dead pauses."
            delivery = f"{delivery} {pace_hint}".strip()
        paced_lines.append({**ln, "delivery": delivery})

    voices_path = session_dir / "voices.json"
    lines_path = session_dir / "lines.json"
    voices_path.write_text(json.dumps(voices, indent=2))
    lines_path.write_text(json.dumps(paced_lines, indent=2))

    missing = [ln["id"] for ln in lines if not (raw_dir / f"{ln['id']}.wav").exists() or (raw_dir / f"{ln['id']}.wav").stat().st_size < 1000]
    if missing:
        tts_script = REPO_ROOT / "tools/procedural-video/tools/voice/tts_gemini.py"
        cmd = [
            sys.executable,
            str(tts_script),
            str(lines_path),
            str(voices_path),
            str(raw_dir),
            "--only",
            ",".join(missing),
            "--cap-usd",
            str(TTS_CAP_USD),
        ]
        subprocess.run(cmd, check=True)

    trimmed: dict[str, dict] = {}
    for ln in lines:
        raw_wav = raw_dir / f"{ln['id']}.wav"
        if not raw_wav.exists():
            raise RuntimeError(f"TTS missing output for {ln['id']}")
        out_wav = trim_dir / f"{ln['id']}.wav"
        dur = _trim_silence(raw_wav, out_wav)
        trimmed[ln["id"]] = {
            **ln,
            "audio": f"audio/voices/{ln['id']}.wav",
            "seconds": dur,
        }
    return trimmed


def _extract_shot_line_ids(desc: str) -> list[str]:
    m_lines = re.search(r"Lines?\s+([A-Z0-9,\s()a-z-]+?)(?:\||\.|\n)", desc)
    if m_lines:
        scope = m_lines.group(1)
    else:
        m_master = re.match(r"^([^\n]{1,180}?)[—–-]\s*master\b", desc, flags=re.I)
        scope = m_master.group(1) if m_master else desc[:140]
    ids = re.findall(r"\bL\d+\b", scope)
    seen, out = set(), []
    for lid in ids:
        if lid not in seen:
            seen.add(lid)
            out.append(lid)
    return out


def _detect_shot_cast(desc: str, scene_chars: list[str], cast_map: dict[str, dict]) -> list[str]:
    low = desc.lower()
    if "no identifiable characters" in low:
        return []
    found = []
    # Prefer characters explicitly named in the shot description (either slug or first name).
    for cid in cast_map:
        first = cid.split("-")[0]
        if re.search(rf"\b{re.escape(cid)}\b", low) or (len(first) >= 4 and re.search(rf"\b{re.escape(first)}\b", low)):
            if cid not in found:
                found.append(cid)
    if not found:
        for cid in scene_chars:
            if cid in cast_map and cid not in found:
                first = cid.split("-")[0]
                if re.search(rf"\b{re.escape(first)}\b", low):
                    found.append(cid)
    return found[:3]


def _write_score_script(session_dir: Path, cues: list[dict]) -> None:
    """Write a continuous dark-fantasy orchestral score.js keyed to timing.json."""
    score_js = """\
// Auto-generated continuous orchestral score for tools/procedural-video/tools/score-engine.js.
module.exports = function compose(api) {
  const { TM, TOTAL, P, seq, chord, hit, strings, pluck, brass, wind, timp, bdrum, choir, bell, wash, sfxImpact, sfxHeartbeat } = api;
  const shots = TM.shots || [];
  if (!shots.length) return;
  const t1 = TOTAL * 0.28;
  const t2 = TOTAL * 0.62;
  const t3 = TOTAL * 0.84;

  // Continuous low string bed evolving across four dramatic acts.
  const prog = [
    [0, t1, ['D2', 'A2', 'F3'], 0.34],
    [t1, t2, ['D2', 'Bb2', 'G3'], 0.42],
    [t2, t3, ['C2', 'G2', 'Eb3'], 0.50],
    [t3, Math.max(t3 + 1, TOTAL - 1.4), ['D2', 'A2', 'F3'], 0.38],
  ];
  for (const [a, b, notes, vel] of prog) {
    if (b <= a + 0.2) continue;
    chord('vc', a, notes, b - a, vel, (n, d, v) => strings(n, d, v, { att: 0.7, rel: 1.0, dark: 0.45 }));
    P('cb', strings(notes[0], b - a, vel * 0.85, { att: 0.8, rel: 1.1 }), a);
  }

  // Atmospheric bell / wind / harp punctuation in Act 1.
  P('pc', bell('D5', 0.32), 0.35);
  P('ww', wind('A4', Math.min(4.0, t1 * 0.5), 0.28, 'flute', { att: 0.4, rel: 0.6 }), 1.2);
  for (let t = 2.0; t < t1 - 1.0; t += 2.6) {
    P('hp', pluck(t % 5.2 < 2.6 ? 'D4' : 'A3', 0.26, { dur: 1.5 }), t);
  }

  // Rising pulse and tension in Act 2 & Act 3.
  let pulse = t1;
  while (pulse < t3 - 0.8) {
    const heavy = pulse >= t2;
    P('tm', timp(heavy ? 'C2' : 'D2', heavy ? 0.52 : 0.36, { dur: 1.2 }), pulse);
    if (heavy) {
      P('tm', bdrum(0.45), pulse);
      P('vn2', strings('F4', 0.9, 0.26, { att: 0.08, rel: 0.2, trem: true }), pulse + 0.1);
    } else {
      P('hp', pluck('A3', 0.28, { dur: 0.9 }), pulse + 0.45);
    }
    pulse += heavy ? 1.1 : 1.5;
  }

  // Act 3 climax brass swell & dark impact at the turn into Act 4.
  if (t3 > t2 + 1.5) {
    chord('hn', t2 + 0.6, ['C3', 'G3', 'Eb4'], Math.min(4.5, t3 - t2 - 0.8), 0.38, (n, d, v) => brass(n, d, v, { att: 0.45, rel: 0.7, cresc: 0.9 }));
    P('ch', choir('D4', Math.min(5.0, t3 - t2), 0.28, 'oh', { att: 0.9, rel: 1.1 }), t2 + 1.2);
  }
  P('sfx', sfxImpact(0.72, { dur: 1.9 }), Math.max(0.5, t3 - 0.15));
  P('sfx', sfxHeartbeat(0.45), Math.max(0.5, t3 + 0.9));

  // Final Act 4 suspended dark chord ending cleanly before the final cut.
  if (TOTAL - t3 > 2.0) {
    P('hn', brass('D3', Math.max(1.5, TOTAL - t3 - 1.6), 0.36, { att: 0.5, rel: 0.9 }), t3 + 0.3);
    P('pc', bell('A4', 0.35), Math.max(0.5, TOTAL - 3.0));
  }

  // Subtle cut hits on scene changes (skipped during dialogue shots).
  for (let i = 1; i < shots.length; i++) {
    const s = shots[i];
    if (!s.isDialogue && i % 3 === 0) hit(s.start, 0.34);
  }
};
"""
    (session_dir / "score.js").write_text(score_js)


def render_score(session_dir: Path, timing: dict) -> Path:
    audio_dir = session_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    # score-engine.js checks timeline.json in SESSION and timing.json in SCORE_OUT_DIR.
    (session_dir / "timeline.json").write_text(json.dumps({"shots": timing["shots"]}, indent=1))
    (audio_dir / "timing.json").write_text(json.dumps(timing, indent=1))
    engine = REPO_ROOT / "tools/procedural-video/tools/score-engine.js"
    env = {**os.environ, "SESSION": str(session_dir), "SCORE_OUT_DIR": str(audio_dir)}
    subprocess.run(["node", str(engine)], env=env, check=True)
    score_wav = audio_dir / "score.wav"
    if not score_wav.exists():
        raise RuntimeError("score-engine.js did not produce audio/score.wav")
    return score_wav


def build_shotbook(
    cfg: dict,
    session_dir: Path,
    episode: dict,
    approved_scenes: list[dict],
    cast_map: dict[str, dict],
    trimmed_lines: dict[str, dict],
    cues: list[dict],
    session_id: str | None,
    budget_usd: float = DEFAULT_BUDGET_USD,
    loc_map: dict[str, str] | None = None,
    shot_list_shots: list[dict] | None = None,
) -> tuple[dict, dict]:
    """Assemble frames, cast references, timing, score, and validated shotbook.json."""
    frames_dir = session_dir / "frames"
    cast_dir = session_dir / "cast"
    raw_refs_dir = session_dir / "refs_raw"
    frames_dir.mkdir(parents=True, exist_ok=True)
    cast_dir.mkdir(parents=True, exist_ok=True)
    raw_refs_dir.mkdir(parents=True, exist_ok=True)

    # Download character portraits once into cast/<cid>.png.
    book_cast: dict[str, dict] = {}
    for cid, info in cast_map.items():
        sheet_rel = None
        if info.get("portraitKey"):
            raw_p = raw_refs_dir / f"{cid}{Path(info['portraitKey']).suffix or '.png'}"
            out_p = cast_dir / f"{cid}.png"
            if not out_p.exists():
                try:
                    _download_object(cfg, info["portraitKey"], raw_p)
                    _convert_to_png(raw_p, out_p)
                except Exception as exc:  # noqa: BLE001
                    print(f"warn: portrait download failed for {cid}: {type(exc).__name__}", file=sys.stderr)
            if out_p.exists():
                sheet_rel = f"cast/{cid}.png"
        book_cast[cid] = {
            "identity": info["identity"],
            **({"sheet": sheet_rel} if sheet_rel else {}),
        }

    # Index video-shot-list entries (which carry full motion trajectories + lineIds) by shotId and ordinal.
    sl_by_id = {
        str(item["shotId"]): item
        for item in (shot_list_shots or [])
        if isinstance(item, dict) and item.get("shotId")
    }
    sl_ordered = list(shot_list_shots or [])
    total_sb_shots = sum(len(sc["storyboard"]["shots"]) for sc in approved_scenes)

    # Flatten approved storyboard shots in episode.sceneIds order.
    raw_shots = []
    idx = 0
    for scene in approved_scenes:
        scene_chars = (scene.get("generationInputs") or {}).get("characterIds") or []
        prod_shot_ids = (scene.get("productionSource") or {}).get("shotIds") or []
        for local_i, s in enumerate(scene["storyboard"]["shots"]):
            idx += 1
            sid = f"S{idx:02d}"
            frame_key = s.get("frameKey")
            if frame_key:
                out_frame = frames_dir / f"{sid}.png"
                if not out_frame.exists():
                    try:
                        raw_f = raw_refs_dir / f"{sid}{Path(frame_key).suffix or '.png'}"
                        _download_object(cfg, frame_key, raw_f)
                        _convert_to_png(
                            raw_f,
                            out_frame,
                            scale="scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2:black",
                        )
                    except Exception as exc:  # noqa: BLE001
                        print(f"warn: frame download failed for {sid}: {type(exc).__name__}", file=sys.stderr)
            orig_id = prod_shot_ids[local_i] if local_i < len(prod_shot_ids) else s["shotId"]
            sl_item = sl_by_id.get(str(orig_id))
            if sl_item is None and len(sl_ordered) == total_sb_shots:
                sl_item = sl_ordered[idx - 1]
            # Prefer video-shot-list's full continuous motion prose + lineIds over storyboard opening-frame prose.
            motion_desc = (sl_item.get("description") if sl_item else None) or s["description"]
            line_refs = _extract_shot_line_ids(motion_desc) or _extract_shot_line_ids(s["description"])
            raw_shots.append({
                "id": sid,
                "sceneId": scene["id"],
                "sceneName": scene["name"],
                "storyboardShotId": s["shotId"],
                "description": motion_desc,
                "camera": s.get("camera") or (sl_item.get("camera") if sl_item else "") or "",
                "plannedSeconds": float(s.get("durationSeconds") or 4.0),
                "sceneChars": scene_chars,
                "lineRefs": line_refs,
            })

    # Assign each line to its primary shot (dialogue lines MUST own a dialogue shot).
    line_primary_shot: dict[str, int] = {}
    dialogue_shots: dict[int, list[str]] = {}
    for i, sh in enumerate(raw_shots):
        for lid in sh["lineRefs"]:
            if lid not in trimmed_lines:
                continue
            if trimmed_lines[lid]["mode"] == "dialogue":
                if lid not in line_primary_shot:
                    line_primary_shot[lid] = i
                    dialogue_shots.setdefault(i, []).append(lid)
            else:
                if lid not in line_primary_shot:
                    line_primary_shot[lid] = i

    expected_dialogue = [lid for lid, info in trimmed_lines.items() if info["mode"] == "dialogue"]
    if expected_dialogue and not dialogue_shots:
        raise RuntimeError(
            f"Dialogue lines {expected_dialogue} were not matched to any shot — refusing silent fallback"
        )

    # Assign any unreferenced lines sequentially across non-dialogue shots.
    for lid, linfo in trimmed_lines.items():
        if lid in line_primary_shot:
            continue
        fallback_i = 0 if linfo["mode"] == "narration" else next(
            (i for i in range(len(raw_shots)) if i not in dialogue_shots), 0
        )
        line_primary_shot[lid] = fallback_i
        if linfo["mode"] == "dialogue":
            dialogue_shots.setdefault(fallback_i, []).append(lid)

    # Compute shot durations (2.0-12.0s) so every dialogue shot fits its line cleanly,
    # non-dialogue spans expand naturally toward narration length (within budget),
    # and every narration span fits cleanly with zero overlap.
    durations = []
    for i, sh in enumerate(raw_shots):
        d = max(2.0, min(12.0, round(sh["plannedSeconds"], 2)))
        if i in dialogue_shots:
            spoken = sum(trimmed_lines[lid]["seconds"] for lid in dialogue_shots[i])
            d = max(d, min(12.0, round(spoken + 0.65, 2)))
        durations.append(d)

    # Group contiguous non-dialogue shots into spans and assign each narration line to its span.
    spans: list[dict] = []
    cur_span: list[int] = []
    for i in range(len(raw_shots)):
        if i in dialogue_shots:
            if cur_span:
                spans.append({"shots": cur_span, "lines": []})
                cur_span = []
        else:
            cur_span.append(i)
    if cur_span:
        spans.append({"shots": cur_span, "lines": []})

    ordered_line_ids = sorted(trimmed_lines.keys(), key=lambda x: int(re.sub(r"\D", "", x) or "0"))
    for lid in ordered_line_ids:
        if trimmed_lines[lid]["mode"] != "narration":
            continue
        si = line_primary_shot[lid]
        target_span = next((sp for sp in spans if si in sp["shots"]), None)
        if target_span is None and spans:
            target_span = min(spans, key=lambda sp: min(abs(si - idx_s) for idx_s in sp["shots"]))
        if target_span is not None:
            target_span["lines"].append(lid)

    def est_total(durs: list[float]) -> float:
        return sum(max(4, math.ceil(x - 1e-9)) * 0.08 for x in durs)

    cap_target = max(1.0, budget_usd - 0.35)

    # First, stretch non-dialogue spans that need more room for narration (within cap_target).
    # Prefer stretching cast-free environment/establishing shots (up to 8.0s) and cap character shots
    # at 6.5s (7.0s fallback if no cast-free shot exists in the span) so characters never run out of
    # action and stand around idly during long 9-10s clips.
    shot_has_cast = [
        bool(_detect_shot_cast(sh["description"], sh["sceneChars"], book_cast))
        for sh in raw_shots
    ]
    for _ in range(40):
        deficits = []
        for sp in spans:
            if not sp["lines"]:
                continue
            avail = sum(durations[i] for i in sp["shots"]) - 0.45 - 0.25 * max(0, len(sp["lines"]) - 1)
            needed = sum(min(trimmed_lines[lid]["seconds"], trimmed_lines[lid].get("targetSeconds", 8.0) * 1.35) for lid in sp["lines"])
            env_growable = [i for i in sp["shots"] if not shot_has_cast[i] and durations[i] < 8.0]
            char_growable = [i for i in sp["shots"] if shot_has_cast[i] and durations[i] < 6.5]
            growable = env_growable or char_growable
            if not growable:
                growable = [i for i in sp["shots"] if durations[i] < 7.0]
            if needed > avail + 0.25 and growable:
                deficits.append((needed - avail, growable))
        if not deficits:
            break
        _, growable = max(deficits, key=lambda x: x[0])
        pick = min(growable, key=lambda i: durations[i])
        max_len = 8.0 if not shot_has_cast[pick] else 7.0
        trial = list(durations)
        trial[pick] = min(max_len, round(trial[pick] + 1.0, 2))
        if est_total(trial) <= cap_target:
            durations = trial
        else:
            break

    # Enforce cap_target if initial storyboard already exceeded it.
    while est_total(durations) > cap_target:
        candidates = [
            (durations[i], i)
            for i in range(len(durations))
            if durations[i] > 4.0 and i not in dialogue_shots
        ]
        if not candidates:
            break
        _, longest = max(candidates)
        durations[longest] = max(4.0, round(durations[longest] - 1.0, 2))

    # Build contiguous master timeline.
    cursor = 0.0
    shot_starts = []
    for d in durations:
        shot_starts.append(round(cursor, 3))
        cursor = round(cursor + d, 3)
    total_dur = cursor

    # Place dialogue lines inside their dialogue shots, and fit + place narration lines strictly inside their spans.
    fit_dir = session_dir / "audio" / "voices_fit"
    fit_dir.mkdir(parents=True, exist_ok=True)
    book_lines: dict[str, dict] = {}

    for i, d_lids in dialogue_shots.items():
        s_start, s_dur = shot_starts[i], durations[i]
        spoken_sum = sum(trimmed_lines[lid]["seconds"] for lid in d_lids)
        gap = 0.15
        leftover = max(0.0, s_dur - spoken_sum - gap * max(0, len(d_lids) - 1))
        # Keep dialogue lead-in crisp (0.10-0.28s) so speakers begin promptly instead of staring silently.
        pad = round(min(0.28, max(0.10, leftover * 0.25)), 3)
        t_cur = round(s_start + pad, 3)
        for lid in d_lids:
            linfo = trimmed_lines[lid]
            if t_cur + linfo["seconds"] > s_start + s_dur - 0.05:
                t_cur = round(max(s_start + 0.05, s_start + s_dur - linfo["seconds"] - 0.05), 3)
            book_lines[lid] = {
                "speaker": linfo["speaker"],
                "mode": "dialogue",
                "audio": linfo["audio"],
                "start": t_cur,
                "seconds": linfo["seconds"],
                "text": linfo["text"],
            }
            t_cur = round(t_cur + linfo["seconds"] + gap, 3)

    for sp in spans:
        if not sp["lines"]:
            continue
        sp_start = shot_starts[sp["shots"][0]]
        sp_end = round(shot_starts[sp["shots"][-1]] + durations[sp["shots"][-1]], 3)
        lead = 0.20
        tail = 0.20
        gap = 0.22
        usable = max(0.8, (sp_end - sp_start) - lead - tail - gap * max(0, len(sp["lines"]) - 1))
        raw_sum = sum(trimmed_lines[lid]["seconds"] for lid in sp["lines"])
        scale = min(1.0, usable / max(0.1, raw_sum))
        t_cur = round(sp_start + lead, 3)
        for lid in sp["lines"]:
            linfo = trimmed_lines[lid]
            src_wav = session_dir / linfo["audio"]
            max_dur = round(linfo["seconds"] * scale, 3)
            if linfo["seconds"] > max_dur + 0.03:
                dst_wav = fit_dir / f"{lid}.wav"
                fitted_dur = _fit_narration_clip(src_wav, dst_wav, max_dur)
                audio_rel = f"audio/voices_fit/{lid}.wav"
            else:
                fitted_dur = linfo["seconds"]
                audio_rel = linfo["audio"]
            book_lines[lid] = {
                "speaker": linfo["speaker"],
                "mode": "narration",
                "audio": audio_rel,
                "start": t_cur,
                "seconds": fitted_dur,
                "text": linfo["text"],
            }
            t_cur = round(t_cur + fitted_dur + gap, 3)

    # Hard verification: zero overlapping speech lines and all lines inside [0, total_dur].
    placed = sorted(book_lines.items(), key=lambda kv: kv[1]["start"])
    for idx_p in range(len(placed) - 1):
        lid_a, a = placed[idx_p]
        lid_b, b = placed[idx_p + 1]
        if a["start"] + a["seconds"] > b["start"] + 0.05:
            raise RuntimeError(
                f"Timing overlap between {lid_a} ({a['start']:.2f}-{a['start']+a['seconds']:.2f}s) "
                f"and {lid_b} ({b['start']:.2f}s)"
            )

    overrides_path = session_dir / "model-overrides.json"
    overrides = json.loads(overrides_path.read_text()) if overrides_path.exists() else {}

    # Build validated ai_video shot records with scrubbed kinetic prompts and per-scene location grounding.
    locations = loc_map or {}
    book_shots = []
    timing_shots = []
    active_loc_id: str | None = None
    last_scene_id: str | None = None
    for i, sh in enumerate(raw_shots):
        if sh["sceneId"] != last_scene_id:
            active_loc_id = None
            last_scene_id = sh["sceneId"]
        sid = sh["id"]
        d = durations[i]
        s_start = shot_starts[i]
        d_lines = dialogue_shots.get(i, [])
        cast_ids = _detect_shot_cast(sh["description"], sh["sceneChars"], book_cast)
        is_dialogue = bool(d_lines)
        if is_dialogue:
            speaker = trimmed_lines[d_lines[0]]["speaker"]
            if speaker not in book_cast:
                book_cast[speaker] = {
                    "identity": f"{speaker}, grounded photorealistic live-action dark-fantasy character in Castle Scarwall.",
                }
            # Dialogue close-ups focus on the sole visible speaker so off-screen mentions don't inject extra cast.
            cast_ids = [speaker]

        id_block = " ".join(book_cast[c]["identity"] for c in cast_ids)
        clean_desc, found_loc = _scrub_video_description(sh["description"], locations)
        if found_loc:
            active_loc_id = found_loc
        elif not active_loc_id and locations:
            # Infer recurring location from scene name if no explicit LOC-xx appeared yet.
            sname = sh["sceneName"].lower()
            for lid_k, ldesc in locations.items():
                title_words = [w for w in re.findall(r"[a-z]{4,}", ldesc.split(":")[0].lower()) if w not in {"keep", "with", "from"}]
                if title_words and any(w in sname for w in title_words):
                    active_loc_id = lid_k
                    break

        setting_clause = ""
        if active_loc_id and active_loc_id in locations:
            loc_desc = locations[active_loc_id]
            # Always anchor environment & lighting on character shots or when explicitly referenced.
            if cast_ids or found_loc:
                setting_clause = f"Setting: {loc_desc} "

        # Replace bare 'static' inside the description itself on character shots so video models stay dynamic.
        if cast_ids:
            clean_desc = re.sub(
                r"\bstatic\b",
                "gentle handheld breathing" if is_dialogue else "subtle dynamic tracking",
                clean_desc,
                flags=re.I,
            )

        cam_text = _format_camera_direction(sh["camera"], has_cast=bool(cast_ids), is_dialogue=is_dialogue)
        cam = f" Camera: {cam_text}." if cam_text and cam_text.lower() not in clean_desc.lower() else ""

        if is_dialogue:
            spoken_quote = " ".join(trimmed_lines[lid]["text"] for lid in d_lines)
            speaker_name = trimmed_lines[d_lines[0]]["speaker"]
            prompt = (
                f"{DIALOGUE_AUDIO_PREFIX}"
                f"{setting_clause}"
                f"{clean_desc}{cam} "
                f'{speaker_name} speaks the line in Audio 1, "{spoken_quote}", mid-action with natural accurate lip sync, '
                f"motivated gesture and expressive eyeline—never standing idly or freezing before or after speaking. "
                f"Visible character: {id_block} "
                f"{STYLE_BASE}"
            ).strip()
            shot_entry = {
                "id": sid,
                "kind": "dialogue",
                "model": "muse-video-2",
                "lines": d_lines,
                "start": s_start,
                "duration": d,
                "cast": cast_ids,
                "prompt": prompt,
            }
        else:
            motion_cue = (
                " Characters stay in continuous purposeful physical motion interacting with the environment and props throughout the shot, never standing around idly."
                if cast_ids
                else ""
            )
            cast_clause = f" Visible cast: {id_block}" if id_block else ""
            prompt = (
                f"{setting_clause}"
                f"{clean_desc}{cam}"
                f"{motion_cue}"
                f"{cast_clause} "
                f"{STYLE_BASE}{SCENE_AUDIO_SUFFIX}"
            ).strip()
            shot_entry = {
                "id": sid,
                "kind": "scene",
                "model": "muse-video-2",
                "start": s_start,
                "duration": d,
                "cast": cast_ids,
                "prompt": prompt,
            }
        ov = overrides.get(sid)
        if isinstance(ov, dict):
            if ov.get("model"):
                shot_entry["model"] = ov["model"]
            if ov.get("resolution"):
                shot_entry["resolution"] = ov["resolution"]
            if ov.get("kind") in ai_video.ROUTES:
                shot_entry["kind"] = ov["kind"]
        book_shots.append(shot_entry)
        timing_shots.append({
            "name": sid,
            "start": s_start,
            "end": round(s_start + d, 3),
            "isDialogue": is_dialogue,
        })

    slug_base = f"{session_id or _slug(episode['name'])}-muse-video-2"
    book = {
        "title": episode["name"],
        "gameId": episode["gameId"],
        "episodeId": episode["id"],
        "sessionId": session_id,
        "budgetUsd": budget_usd,
        "fps": 24,
        "size": "1280x720",
        "audioMode": "native",
        "output": f"{slug_base}.mp4",
        "style": STYLE_BASE,
        "master": {"score": "audio/score.wav", "scoreGain": 0.36},
        "cast": book_cast,
        "lines": book_lines,
        "shots": book_shots,
    }
    ai_video.validate(book)
    (session_dir / "shotbook.json").write_text(json.dumps(book, indent=1))

    timing = {
        "total": total_dur,
        "shots": timing_shots,
        "beats": [],
        "lines": [
            {
                "id": lid,
                "speaker": l["speaker"],
                "start": l["start"],
                "end": round(l["start"] + l["seconds"], 3),
                "hasVoice": True,
            }
            for lid, l in book_lines.items()
        ],
    }
    _write_score_script(session_dir, cues)
    render_score(session_dir, timing)
    return book, timing


def presign_dialogue_windows(cfg: dict, session_dir: Path, book: dict, run_id: str, *, only_shot: str | None = None) -> dict[str, str]:
    """Build per-shot dialogue WAV windows, upload as private intermediate assets, and presign fresh HTTPS URLs."""
    game_id = book["gameId"]
    urls: dict[str, str] = {}
    urls_path = session_dir / "audio-urls.json"
    existing = json.loads(urls_path.read_text()) if urls_path.exists() else {}

    for shot in book["shots"]:
        if shot["kind"] != "dialogue":
            continue
        if only_shot and shot["id"] != only_shot:
            continue
        sid = shot["id"]
        win_wav = ai_video.window(session_dir, book, shot)
        asset_id = f"ai-video-window-{run_id[:16]}-{sid.lower()}"
        expected_key = f"games/{game_id}/assets/{asset_id}/original/{win_wav.name}"
        key = None
        try:
            resp = cloud.api(cfg, "GET", "/object-url", params={"key": expected_key})
            if resp.get("url"):
                key = expected_key
                urls[sid] = resp["url"]
                continue
        except Exception:  # noqa: BLE001
            pass
        meta_path = session_dir / "audio" / "windows" / f"{sid}.meta.json"
        meta = {
            "title": f"{book['title']} — {sid} dialogue window",
            "category": "creative-reimagining",
            "description": f"Temporary locked dialogue window for {sid} voice lock.",
            **({"sessionId": book["sessionId"]} if book.get("sessionId") else {}),
            "extra": {
                "relationshipRole": "intermediate",
                "episodeRef": {"episodeId": book["episodeId"]},
                "generation": {
                    "schemaVersion": 1,
                    "method": "ai",
                    "model": "google/gemini-3.8-flash-tts",
                    "provider": "openrouter",
                    "inference": "remote",
                    "execution": "local",
                    "tool": "tools/ai-video/worker.py",
                    "cost": {"status": "unknown"},
                },
            },
        }
        meta_path.write_text(json.dumps(meta, indent=1))
        # Upload idempotently (if already uploaded for this run_id, look up key).
        key = None
        proc = subprocess.run(
            [
                str(Path(sys.executable).with_name("panther")),
                "upload",
                str(win_wav),
                "--game",
                game_id,
                "--kind",
                "video-dialogue-window",
                "--asset",
                asset_id,
                "--metadata",
                str(meta_path),
                "--json",
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            try:
                key = json.loads(proc.stdout).get("key")
            except json.JSONDecodeError:
                pass
            if not key:
                for line in (proc.stdout + "\n" + proc.stderr).splitlines():
                    m = re.search(rf"(games/{re.escape(game_id)}/assets/\S+\.wav)", line)
                    if m:
                        key = m.group(1)
                        break
        if not key:
            # Check if asset already exists from a resumed run.
            expected_prefix = f"games/{game_id}/assets/{asset_id}/original/{win_wav.name}"
            try:
                resp = cloud.api(cfg, "GET", "/object-url", params={"key": expected_prefix})
                if resp.get("url"):
                    key = expected_prefix
            except Exception:  # noqa: BLE001
                pass
        if not key:
            raise RuntimeError(f"Could not upload dialogue window for {sid}: {proc.stderr.strip()[:300]}")
        url = cloud.api(cfg, "GET", "/object-url", params={"key": key})["url"]
        urls[sid] = url

    existing.update(urls)
    urls_path.write_text(json.dumps(existing, indent=1))
    return existing


def _verify_take_qc(take_path: Path, is_dialogue: bool) -> tuple[bool, str]:
    if not take_path.exists() or take_path.stat().st_size < 20_000:
        return False, "take file missing or too small"
    info = _ffprobe_json(take_path)
    streams = info.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not v or int(v.get("width") or 0) < 320:
        return False, "missing valid video stream"
    dur = float((info.get("format") or {}).get("duration") or 0.0)
    if dur < 1.5:
        return False, f"take duration too short ({dur:.2f}s)"
    if is_dialogue:
        a = next((s for s in streams if s.get("codec_type") == "audio"), None)
        if not a:
            return False, "dialogue take missing audio stream"
    return True, f"ok ({dur:.2f}s)"


def _upload_final_video(
    session_dir: Path,
    book: dict,
    episode: dict,
    final_mp4: Path,
    preflight_key: str | None,
    total_cost: float,
) -> str:
    game_id = book["gameId"]
    session_id = book.get("sessionId")
    slug_date = (session_id or "").replace("-", "")
    asset_id = _slug(f"{episode['name']}-{slug_date or episode['id'][-8:]}-muse")
    char_ids = sorted(c for c in book.get("cast", {}) if c != "narrator")
    source_keys = [k for k in (preflight_key,) if k]
    models_used = []
    for s in book["shots"]:
        m = ai_video.route(s)
        if m and m in ai_video.MODELS:
            mid = ai_video.MODELS[m]["id"]
            if mid not in models_used:
                models_used.append(mid)
    model_str = " + ".join(models_used) if models_used else "meta/muse-video-2"
    meta = {
        "title": f"{episode['name']} — final",
        "category": "creative-reimagining",
        "description": (
            f"{episode['name']} ({model_str}, 720p24, native synchronized audio + "
            f"Gemini TTS voice lock + orchestral score, 48 kHz AAC)."
        ),
        **({"sessionId": session_id} if session_id else {}),
        "characterIds": char_ids,
        "tags": ["ai-video", "muse-video-2", "native-audio"],
        "sourceKeys": source_keys,
        "extra": {
            "relationshipRole": "finished",
            "episodeRef": {
                "episodeId": episode["id"],
                "revision": episode.get("revision"),
            },
            "generation": {
                "schemaVersion": 1,
                "method": "ai",
                "model": model_str,
                "provider": "openrouter",
                "inference": "remote",
                "execution": "local",
                "tool": f"tools/ai-video/worker.py ({len(book['shots'])} takes, native audio, 48 kHz AAC)",
                "cost": {
                    "status": "billed",
                    "amount": f"{total_cost:.4f}",
                    "currency": "USD",
                },
                "evidence": f"OpenRouter ledger ({len(book['shots'])} takes + Gemini TTS)",
            },
        },
    }
    meta_path = session_dir / "out" / "upload-metadata.json"
    meta_path.write_text(json.dumps(meta, indent=2))
    panther_bin = str(Path(sys.executable).with_name("panther"))
    proc = subprocess.run(
        [
            panther_bin,
            "upload",
            str(final_mp4),
            "--game",
            game_id,
            "--kind",
            "session-video",
            "--asset",
            asset_id,
            "--metadata",
            str(meta_path),
            "--json",
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"panther upload failed: {proc.stderr.strip() or proc.stdout.strip()}")
    try:
        key = json.loads(proc.stdout).get("key")
        if key:
            return key
    except json.JSONDecodeError:
        pass
    for line in (proc.stdout + "\n" + proc.stderr).splitlines():
        m = re.search(rf"(games/{re.escape(game_id)}/assets/\S+\.mp4)", line)
        if m:
            return m.group(1)
    return f"games/{game_id}/assets/{asset_id}/original/{final_mp4.name}"


def _publish_discord_copy(final_mp4: Path, slug: str, title: str, out_dir: Path) -> str | None:
    publish_sh = REPO_ROOT / "tools/publish-video.sh"
    if not publish_sh.exists():
        return None
    proc = subprocess.run(
        [
            "bash",
            str(publish_sh),
            "publish",
            str(final_mp4),
            "--slug",
            slug,
            "--title",
            title,
            "--skip-catalog",
            "--out-dir",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print(f"publish-video.sh skipped/failed: {(proc.stderr or proc.stdout).strip()[:300]}", file=sys.stderr)
        return None
    for line in proc.stdout.splitlines():
        m = re.search(r"(https://\S+/videos/\S+\.mp4)", line)
        if m:
            return m.group(1)
    return f"{SITE_URL}/videos/{slug}.mp4"


def _load_state(work_dir: Path) -> dict:
    path = work_dir / "state.json"
    if path.exists():
        return json.loads(path.read_text())
    return {"schemaVersion": 1, "completed": {}, "failed": {}}


MODERATION_RE = re.compile(
    r"content\s+management\s+policy|content\s+policy|filtered\s+due\s+to\s+the\s+prompt|moderation|safety\s+filter",
    re.I,
)


def _ledger_entries_for_shot(session_dir: Path, sid: str) -> list[dict]:
    p = session_dir / "ledger.json"
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text())
    except Exception:  # noqa: BLE001
        return []
    return [e for e in (data.get("entries") or []) if f"take {sid}#" in str(e.get("what") or "")]


def _has_zero_cost_muse_moderation_refusal(session_dir: Path, sid: str) -> bool:
    """True iff sid was content-filtered by muse-video-2 at strictly $0.00 cost and has not tried wan-3.0."""
    st = ai_video.take_state(session_dir)
    takes = st.get(sid) or []
    if any(t.get("model") == "wan-3.0" for t in takes):
        return False
    if any(t.get("status", "completed") == "completed" for t in takes):
        return False
    muse_mod = [
        t
        for t in takes
        if t.get("model") == "muse-video-2"
        and t.get("status") in {"failed", "rejected"}
        and MODERATION_RE.search(str(t.get("error") or ""))
    ]
    if not muse_mod:
        return False
    entries = _ledger_entries_for_shot(session_dir, sid)
    if not entries:
        return False
    # Require every recorded ledger entry for this shot to have settled strictly at $0.00.
    return all(e.get("costUsd") is not None and float(e["costUsd"]) == 0.0 for e in entries)


def _persist_model_override(session_dir: Path, book: dict, shot: dict, model: str, res: str) -> None:
    ov_path = session_dir / "model-overrides.json"
    overrides = json.loads(ov_path.read_text()) if ov_path.exists() else {}
    overrides[shot["id"]] = {"model": model, "resolution": res}
    tmp = ov_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(overrides, indent=2))
    tmp.replace(ov_path)
    shot["model"] = model
    shot["resolution"] = res
    sb_path = session_dir / "shotbook.json"
    sb_tmp = sb_path.with_suffix(".tmp")
    sb_tmp.write_text(json.dumps(book, indent=1))
    sb_tmp.replace(sb_path)


def _can_resume_zero_cost_moderation_failure(
    work_dir: Path, session_id: str | None, episode_id: str, run_id: str, *, preview: bool
) -> bool:
    """Allow automatic resume only when the stalled shot was a $0 Muse moderation refusal not yet tried on wan-3.0."""
    dir_name = f"{session_id or episode_id}-preview-{run_id[:8]}" if preview else (session_id or episode_id)
    sdir = work_dir / dir_name
    sb_path = sdir / "shotbook.json"
    if not sb_path.exists():
        return False
    try:
        book = json.loads(sb_path.read_text())
    except Exception:  # noqa: BLE001
        return False
    st = ai_video.take_state(sdir)
    for shot in book.get("shots") or []:
        sid = shot.get("id")
        if not sid:
            continue
        if any(t.get("accepted") for t in st.get(sid, [])):
            continue
        return _has_zero_cost_muse_moderation_refusal(sdir, sid)
    return False


def _save_state(work_dir: Path, state: dict) -> None:
    work_dir.mkdir(parents=True, exist_ok=True)
    path = work_dir / "state.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(path)


def run_episode(
    game_id: str,
    episode_id: str,
    work_dir: Path,
    *,
    prepare_only: bool = False,
    skip_publish: bool = False,
    preview: bool = False,
    budget_usd: float = DEFAULT_BUDGET_USD,
) -> dict:
    _ensure_openrouter_key()
    cfg = cloud.configuration()
    ep_resp = cloud.api(cfg, "GET", "/episodes", params={"gameId": game_id, "id": episode_id})
    episode = ep_resp.get("record")
    if not episode:
        raise RuntimeError(f"Episode {episode_id} not found in {game_id}")
    scenes = _list_all_scenes(cfg, game_id, episode_id)
    approved = approval_summary(episode, scenes)
    if not approved:
        raise RuntimeError(f"Episode {episode_id} does not have all scene storyboards approved")

    job_id = (episode.get("production") or {}).get("jobId")
    if not job_id:
        raise RuntimeError(f"Episode {episode_id} has no editorial production jobId")
    job_resp = cloud.api(cfg, "GET", "/editorial-jobs", params={"jobId": job_id})
    job = job_resp.get("job") or {}
    tasks = {t["stage"]: t for t in (job_resp.get("tasks") or [])}
    session_id = job.get("sessionId")
    run_id = approved["runId"]

    dir_name = f"{session_id or episode_id}-preview-{run_id[:8]}" if preview else (session_id or episode_id)
    session_dir = work_dir / dir_name
    session_dir.mkdir(parents=True, exist_ok=True)

    # Fetch editorial artifacts.
    audio_task = tasks.get("video-audio-script")
    cast_task = tasks.get("video-cast-lock")
    shot_list_task = tasks.get("video-shot-list")
    preflight_task = tasks.get("video-preflight")
    if not audio_task or not cast_task:
        raise RuntimeError("Missing video-audio-script or video-cast-lock output on editorial job")
    audio_doc = _fetch_json_object(cfg, audio_task["output"]["key"])
    cast_doc = _fetch_json_object(cfg, cast_task["output"]["key"])
    audio_md = (audio_doc.get("payload") or audio_doc).get("markdown", "")
    cast_md = (cast_doc.get("payload") or cast_doc).get("markdown", "")
    shot_list_shots = None
    if shot_list_task and (shot_list_task.get("output") or {}).get("key"):
        sl_doc = _fetch_json_object(cfg, shot_list_task["output"]["key"])
        shot_list_shots = (sl_doc.get("payload") or sl_doc).get("shots")
    preflight_key = (preflight_task.get("output") or {}).get("key") if preflight_task else None

    voices, lines, cues = parse_audio_script(audio_md, cast_md)
    cast_map = parse_cast_lock(cast_md)
    loc_map = parse_location_lock(cast_md)

    print(f"[{session_id or episode_id}] Synthesizing {len(lines)} TTS lines...")
    trimmed_lines = synthesize_voices(session_dir, voices, lines)
    print(f"[{session_id or episode_id}] Building shotbook, references, and orchestral score...")
    book, _timing = build_shotbook(
        cfg,
        session_dir,
        episode,
        approved["scenes"],
        cast_map,
        trimmed_lines,
        cues,
        session_id,
        budget_usd=budget_usd,
        loc_map=loc_map,
        shot_list_shots=shot_list_shots,
    )
    wc = ai_video.worst_case(book)
    print(f"[{session_id or episode_id}] Shotbook valid: {len(book['shots'])} shots, est oneTakeUsd=${wc['oneTakeUsd']:.2f} / cap=${wc['capUsd']:.2f}")
    if wc["oneTakeUsd"] > wc["capUsd"] + 1e-9:
        raise RuntimeError(f"Estimated one-take cost ${wc['oneTakeUsd']:.2f} exceeds cap ${wc['capUsd']:.2f}")

    if prepare_only:
        return {"prepared": True, "sessionDir": str(session_dir), "shots": len(book["shots"]), "worstCase": wc}

    # Start live Panther workflow reporting for canonical runs (preview runs leave canonical status untouched).
    shot_stage_ids = [f"shot-{s['id'].lower()}" for s in book["shots"]]
    stage_names = ["storyboard-approval", *shot_stage_ids, "sound", "delivery"]
    title = f"Video generation · {session_id}" if session_id else f"Video generation · {episode['name']}"
    reporter = None if preview else workflows.Reporter(session_dir, run_id, game_id, title, stage_names, kind="video-generation")
    if reporter is not None:
        reporter.enter()
    try:
        if reporter is not None:
            reporter.stage("storyboard-approval", "done")
        presign_dialogue_windows(cfg, session_dir, book, run_id)

        # Generate takes sequentially (strictly within $9 ledger cap; $0 Muse moderation refusals fall back once to wan-3.0 720p).
        for shot, stage_id in zip(book["shots"], shot_stage_ids):
            sid = shot["id"]
            st = ai_video.take_state(session_dir)
            if any(t.get("accepted") for t in st.get(sid, [])):
                if reporter is not None:
                    reporter.stage(stage_id, "done")
                continue
            if reporter is not None:
                reporter.stage(stage_id, "running")
            existing_completed = [t for t in st.get(sid, []) if t.get("status", "completed") == "completed"]
            if existing_completed:
                take_rec = existing_completed[-1]
            else:
                if shot.get("model", "muse-video-2") == "muse-video-2" and _has_zero_cost_muse_moderation_refusal(session_dir, sid):
                    print(f"[{session_id or episode_id}] {sid}: prior $0 Muse moderation refusal detected; routing to wan-3.0 (720p, exact prompt)...")
                    _persist_model_override(session_dir, book, shot, "wan-3.0", "720p")

                if shot["kind"] == "dialogue":
                    presign_dialogue_windows(cfg, session_dir, book, run_id, only_shot=sid)
                print(f"[{session_id or episode_id}] Generating {sid} ({shot['kind']}, {ai_video.billed_seconds(shot)}s, {ai_video.route(shot)})...")
                try:
                    ai_video.run_take(session_dir, book, sid)
                except ai_video.Refused as exc:
                    if not (
                        shot.get("model", "muse-video-2") == "muse-video-2"
                        and (exc.cost_usd == 0.0 or exc.cost_usd is None)
                        and not exc.uncertain
                        and MODERATION_RE.search(str(exc))
                        and _has_zero_cost_muse_moderation_refusal(session_dir, sid)
                    ):
                        raise

                st = ai_video.take_state(session_dir)
                completed = [t for t in st.get(sid, []) if t.get("status", "completed") == "completed"]
                if not completed and shot.get("model", "muse-video-2") == "muse-video-2" and _has_zero_cost_muse_moderation_refusal(session_dir, sid):
                    print(f"[{session_id or episode_id}] {sid}: Muse Video 2 content-filtered at $0.00; falling back once to wan-3.0 (720p, exact prompt)...")
                    _persist_model_override(session_dir, book, shot, "wan-3.0", "720p")
                    if shot["kind"] == "dialogue":
                        presign_dialogue_windows(cfg, session_dir, book, run_id, only_shot=sid)
                    print(f"[{session_id or episode_id}] Generating {sid} ({shot['kind']}, {ai_video.billed_seconds(shot)}s, {ai_video.route(shot)})...")
                    ai_video.run_take(session_dir, book, sid)
                    st = ai_video.take_state(session_dir)
                    completed = [t for t in st.get(sid, []) if t.get("status", "completed") == "completed"]

                if not completed:
                    last_err = (st.get(sid) or [{}])[-1].get("error") or "take did not complete"
                    raise RuntimeError(f"{sid}: {last_err}")
                take_rec = completed[-1]

            ok, note = _verify_take_qc(session_dir / take_rec["path"], shot["kind"] == "dialogue")
            if not ok:
                raise RuntimeError(f"{sid} take {take_rec['take']} failed technical QC: {note}")
            ai_video.review(session_dir, sid, take_rec["take"], True, None, None)
            if reporter is not None:
                reporter.stage(stage_id, "done")

        # Cut & master (native synced Muse audio + narration + ducked orchestral score, -14 LUFS, 48 kHz AAC).
        if reporter is not None:
            reporter.stage("sound", "running")
        final_mp4 = ai_video.cut(session_dir, book)
        if reporter is not None:
            reporter.stage("sound", "done")

        # Deliver (ffprobe verification + 16-panel contact sheet + <10 MB Discord copy).
        if reporter is not None:
            reporter.stage("delivery", "running")
        delivery = ai_video.deliver(session_dir, book, cut_path=final_mp4)

        # Compute total cost from ledger + TTS report.
        ledger = ai_video.Ledger(session_dir, book["budgetUsd"])
        tts_report_path = session_dir / "audio/voices_raw/tts-report.json"
        tts_cost = json.loads(tts_report_path.read_text()).get("total_cost_usd", 0.0) if tts_report_path.exists() else 0.0
        total_cost = round(ledger.committed() + float(tts_cost or 0.0), 4)

        asset_key = None if preview else _upload_final_video(session_dir, book, episode, final_mp4, preflight_key, total_cost)
        public_mp4 = None
        if not skip_publish:
            slug_parts = f"{session_id or episode['id']}-{episode['name']}-preview-{run_id[:8]}" if preview else f"{session_id or episode['id']}-{episode['name']}"
            pub_slug = _slug(slug_parts)
            public_mp4 = _publish_discord_copy(final_mp4, pub_slug, episode["name"], session_dir / "out/publish")

        if reporter is not None:
            reporter.stage(
                "delivery",
                "done",
                output_key=asset_key,
                message=f"Uploaded session video ({delivery.get('duration', 0):.1f}s, ${total_cost:.2f}).",
            )
            reporter.close("done")

        if preview:
            episode_url = f"{SITE_URL}/games/{game_id}/episodes/{episode_id}"
            msg_lines = [
                f"Preview session video ready — {episode['name']} ({session_id or episode_id})",
                f"Model: Meta Muse Video 2 (720p native audio) · Total cost: ${total_cost:.2f} · Canonical video untouched",
                f"Episode: {episode_url}",
            ]
            if public_mp4:
                msg_lines.append(public_mp4)
            post_discord("\n".join(msg_lines))
        else:
            session_url = f"{SITE_URL}/games/{game_id}/sessions/{session_id}" if session_id else f"{SITE_URL}/games/{game_id}/episodes/{episode_id}"
            msg_lines = [
                f"Session video ready — {episode['name']} ({session_id or episode_id})",
                f"Model: Meta Muse Video 2 (720p native audio) · Total cost: ${total_cost:.2f}",
                f"Panther: {session_url}",
            ]
            if public_mp4:
                msg_lines.append(public_mp4)
            post_discord("\n".join(msg_lines))

        return {
            "gameId": game_id,
            "episodeId": episode_id,
            "sessionId": session_id,
            "runId": run_id,
            "preview": preview,
            "fingerprint": approved["fingerprint"],
            "sessionDir": str(session_dir),
            "finalMp4": str(final_mp4),
            "assetKey": asset_key,
            "publicMp4": public_mp4,
            "totalCostUsd": total_cost,
            "delivery": delivery,
            "completedAt": int(time.time()),
        }
    except Exception:
        if reporter is not None:
            reporter.close("failed")
        raise


def poll(
    work_dir: Path,
    *,
    game_filter: str | None = None,
    approved_after: float = 0.0,
    dry_run: bool = False,
    skip_publish: bool = False,
) -> list[dict]:
    cfg = cloud.configuration()
    state = _load_state(work_dir)
    games = [game_filter] if game_filter else [g["id"] for g in (cloud.api(cfg, "GET", "/games").get("games") or [])]
    results = []
    for game_id in games:
        for episode in _list_all_episodes(cfg, game_id):
            prod = episode.get("production") or {}
            if prod.get("state") != "planned" or not prod.get("jobId"):
                continue
            scenes = _list_all_scenes(cfg, game_id, episode["id"])
            approved = approval_summary(episode, scenes)
            if not approved:
                continue
            key = f"{game_id}:{episode['id']}"
            prev = state["completed"].get(key)
            if prev and prev.get("fingerprint") == approved["fingerprint"]:
                continue
            if approved_after and approved["approvedAt"] < approved_after:
                continue
            job_resp = cloud.api(cfg, "GET", "/editorial-jobs", params={"jobId": prod["jobId"]})
            session_id = (job_resp.get("job") or {}).get("sessionId")
            ep_done, other_session_video = _finished_video_scope(cfg, game_id, episode["id"], session_id)
            failed = state["failed"].get(key)
            if failed and failed.get("fingerprint") == approved["fingerprint"]:
                # Never auto-retry paid/unknown failures; only resume automatically if halted on a $0 Muse moderation refusal eligible for wan-3.0 fallback.
                if not _can_resume_zero_cost_moderation_failure(
                    work_dir, session_id, episode["id"], approved["runId"], preview=other_session_video
                ):
                    continue
            if ep_done:
                state["completed"][key] = {
                    "fingerprint": approved["fingerprint"],
                    "skippedExisting": True,
                    "at": int(time.time()),
                }
                _save_state(work_dir, state)
                continue
            if dry_run:
                mode_label = "preview" if other_session_video else "canonical"
                print(f"ELIGIBLE ({mode_label}): {game_id} / {episode['id']} ({episode['name']}, session={session_id})")
                results.append({"gameId": game_id, "episodeId": episode["id"], "sessionId": session_id, "preview": other_session_video, "eligible": True})
                continue
            try:
                res = run_episode(game_id, episode["id"], work_dir, skip_publish=skip_publish, preview=other_session_video)
                state["completed"][key] = res
                state["failed"].pop(key, None)
                _save_state(work_dir, state)
                results.append(res)
                return results  # Process one episode per tick to respect Kiwi's memory envelope.
            except Exception as exc:  # noqa: BLE001
                err_summary = f"{type(exc).__name__}: {str(exc)[:300]}"
                state["failed"][key] = {
                    "fingerprint": approved["fingerprint"],
                    "error": err_summary,
                    "at": int(time.time()),
                }
                _save_state(work_dir, state)
                episode_url = f"{SITE_URL}/games/{game_id}/episodes/{episode['id']}"
                post_discord(
                    f"Video worker paused — {episode['name']} ({session_id or episode['id']})\n"
                    f"Error: {err_summary}\n"
                    f"Episode: {episode_url}"
                )
                raise
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Approval-triggered Panther AI video worker")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_poll = sub.add_parser("poll", help="Scan for newly owner-approved episodes and generate one per tick")
    p_poll.add_argument("--work-dir", required=True, type=Path)
    p_poll.add_argument("--game", default=None)
    p_poll.add_argument("--approved-after", default=os.environ.get("PANTHER_VIDEO_APPROVED_AFTER", ""))
    p_poll.add_argument("--once", action="store_true")
    p_poll.add_argument("--dry-run", action="store_true")
    p_poll.add_argument("--skip-publish", action="store_true")

    p_run = sub.add_parser("run", help="Run the approved video pipeline for one episode")
    p_run.add_argument("--game", required=True)
    p_run.add_argument("--episode", required=True)
    p_run.add_argument("--work-dir", required=True, type=Path)
    p_run.add_argument("--prepare-only", action="store_true")
    p_run.add_argument("--skip-publish", action="store_true")
    p_run.add_argument(
        "--preview",
        action="store_true",
        help="Render into an isolated preview folder without replacing the canonical session video or pipeline status",
    )
    p_run.add_argument("--budget-usd", type=float, default=DEFAULT_BUDGET_USD)

    args = ap.parse_args(argv)
    if args.cmd == "poll":
        after = _parse_iso_epoch(args.approved_after)
        out = poll(
            args.work_dir.expanduser().resolve(),
            game_filter=args.game,
            approved_after=after,
            dry_run=args.dry_run,
            skip_publish=args.skip_publish,
        )
        print(json.dumps(out, indent=2))
        return 0
    out = run_episode(
        args.game,
        args.episode,
        args.work_dir.expanduser().resolve(),
        prepare_only=args.prepare_only,
        skip_publish=args.skip_publish,
        preview=args.preview,
        budget_usd=args.budget_usd,
    )
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
