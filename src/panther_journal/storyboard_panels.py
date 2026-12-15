"""Optional low-cost storyboard shot panel images via Runware FLUX.2 [klein] 4B.

Disabled by default (PANTHER_STORYBOARD_PANEL_IMAGES). One attempt per shot,
strict per-storyboard cost cap, no retries and no second-model fallback. Any
failure, refusal, NSFW flag, missing key, missing reference, or cap hit leaves
shot["frameKey"] unset so the UI falls back to the inline stick-figure SVG sketch.
"""

from __future__ import annotations

import base64
from decimal import Decimal, InvalidOperation
import hashlib
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlparse
import uuid

from PIL import Image
import requests

from panther_journal import cloud
from panther_journal.audio_storage import write_json

logger = logging.getLogger(__name__)

FLAG_ENV = "PANTHER_STORYBOARD_PANEL_IMAGES"
CAP_ENV = "PANTHER_STORYBOARD_PANEL_CAP_USD"
KEY_FILE_ENV = "PANTHER_RUNWARE_KEY_FILE"
KEY_ENV = "RUNWARE_API_KEY"

RUNWARE_API_URL = "https://api.runware.ai/v1"
PANEL_PROVIDER = "Runware"
PANEL_MODEL = "runware:400@4"
PANEL_WIDTH = 1280
PANEL_HEIGHT = 720
PANEL_SIZE = f"{PANEL_WIDTH}x{PANEL_HEIGHT}"
PANEL_STEPS = 4
PANEL_OUTPUT_FORMAT = "JPG"
DEFAULT_TIMEOUT_SECONDS = 120

DEFAULT_COST_CAP_USD = Decimal("0.75")
# As of 2026-12-15: Runware FLUX.2 [klein] 4B is ~$0.0011-$0.0021/panel with references.
# Conservative worst-case per-panel reservation ceiling.
WORST_CASE_PANEL_USD = Decimal("0.005")

MAX_REFS = 4
MAX_REF_LONG_SIDE = 512
MAX_PROMPT_CHARS = 10_000
MAX_CREATURE_NOTES = 4
MAX_CREATURE_DESC_CHARS = 320
MAX_IMAGE_BYTES = 20 * 1024 * 1024
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
DEFAULT_VISUAL_STYLE = (
    "Painterly dark-fantasy illustration, visible brushwork, rich atmospheric lighting, "
    "hand-painted texture, not a photograph."
)
_ASSET_KEY_RE = re.compile(
    r"games/[a-z0-9-]+/assets/[a-z0-9-]+/(?:original|derived/[a-z0-9-]+)/[A-Za-z0-9._-]+"
)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_IDENTITY_LINE_RE = re.compile(
    r"^\s*(?:[>*\-•]\s*)*(?:\*{1,2}|_{1,2})?identity\s+block(?:\*{1,2}|_{1,2})?\s*[:\-–—]\s*(.*)$",
    re.IGNORECASE,
)
_INLINE_IDENTITY_RE = re.compile(
    r"(?:\*{1,2}|_{1,2})?identity\s+block(?:\*{1,2}|_{1,2})?\s*[:\-–—]\s*(.+)$",
    re.IGNORECASE,
)
_FIELD_LABEL_RE = re.compile(
    r"^\s*(?:[-*•]\s+)?(?:\*{1,2}|_{1,2})?[A-Za-z][A-Za-z0-9 /-]{1,36}(?:\*{1,2}|_{1,2})?\s*:"
)
_BOLD_DEF_RE = re.compile(
    r"^\s*(?:[-*•]\s+)?\*\*([^*\n]{2,60})\*\*\s*[:\-–—]\s*(.+)$"
)
_GENERIC_ENTITY_HEADINGS = frozenset(
    {
        "cast lock",
        "cast",
        "characters",
        "character",
        "source brief",
        "overview",
        "summary",
        "notes",
        "uncertainties",
        "uncertainty",
        "decisions",
        "locations",
        "recurring locations",
        "location",
        "setting",
        "props",
        "hero props",
        "visual style",
        "style",
        "audio",
        "music",
        "dialogue",
        "narration",
        "shots",
        "shot",
        "shot list",
        "scenes",
        "scene",
        "creatures",
        "monsters",
        "npcs",
        "enemies",
        "identity block",
        "reference-sheet request",
        "reference sheet request",
        "reference sheet",
        "pinned portrait",
        "pinned portraits",
        "continuity",
        "lighting",
        "mood",
        "palette",
        "camera",
        "framing",
        "action",
        "duration",
        "transition",
        "transitions",
        "acceptance checks",
    }
)
_QUANTIFIER_PREFIX_RE = re.compile(
    r"^(?:(?:a|an|the|two|three|four|five|six|several|many|multiple|\d+)\s+)?"
    r"(?:(?:pack|pair|group|flock|herd|swarm|band|cluster|trio|couple)\s+of\s+)?",
    re.IGNORECASE,
)


def is_enabled(env: dict[str, str] | None = None) -> bool:
    """Return True only when storyboard panel generation is explicitly enabled."""
    source = os.environ if env is None else env
    raw = str(source.get(FLAG_ENV, "")).strip().lower()
    return raw in {"1", "true", "yes", "on"}


def cost_cap(env: dict[str, str] | None = None) -> Decimal:
    """Return the configured per-storyboard USD cap (default $0.75)."""
    source = os.environ if env is None else env
    raw = str(source.get(CAP_ENV, "")).strip()
    if not raw:
        return DEFAULT_COST_CAP_USD
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return Decimal("0")
    if not value.is_finite() or value <= 0:
        return Decimal("0")
    return value


def load_api_key(env: dict[str, str] | None = None) -> str | None:
    """Read the Runware API key from PANTHER_RUNWARE_KEY_FILE (preferred) or RUNWARE_API_KEY.

    When PANTHER_RUNWARE_KEY_FILE is set, it must point to a regular, non-symlink file.
    Returns None when no valid key is available. Never logs or raises the key value.
    """
    source = os.environ if env is None else env
    key_file = str(source.get(KEY_FILE_ENV, "")).strip()
    if key_file:
        try:
            st = os.lstat(key_file)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                logger.warning(
                    "Storyboard panel Runware key file is not a regular non-symlink file"
                )
                return None
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(key_file, flags)
            try:
                fst = os.fstat(fd)
                if not stat.S_ISREG(fst.st_mode):
                    return None
                with os.fdopen(fd, "r", encoding="utf-8") as handle:
                    fd = -1
                    key = handle.read(4096).strip()
            finally:
                if fd >= 0:
                    os.close(fd)
            if not key:
                logger.warning("Storyboard panel Runware key file is empty")
                return None
            return key
        except OSError as exc:
            logger.warning(
                "Storyboard panel Runware key file could not be read (%s)",
                type(exc).__name__,
            )
            return None

    raw = str(source.get(KEY_ENV, "")).strip()
    return raw or None


def _format_usd(amount: Decimal) -> str:
    return format(amount.quantize(Decimal("0.00000001")), "f").rstrip("0").rstrip(".") or "0"


def _parse_cost_usd(value: object) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        dec = Decimal(str(value))
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec < 0:
        return None
    return dec


def _valid_game_image_key(key: object, game_id: str) -> bool:
    if not isinstance(key, str) or not key.startswith(f"games/{game_id}/assets/"):
        return False
    if ".." in key.split("/") or "\\" in key:
        return False
    return Path(key).suffix.lower() in IMAGE_EXTENSIONS


def _safe_slug(value: str, fallback: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
    return cleaned[:48] or fallback


def _visual_style_text(catalog: dict | None) -> str:
    """Resolve the game's visual style guidance from the catalog, or a painted default."""
    if not isinstance(catalog, dict):
        return DEFAULT_VISUAL_STYLE
    game = catalog.get("game")
    style_id = game.get("visualStyle") if isinstance(game, dict) else None
    if not isinstance(style_id, str) or not style_id.strip():
        style_id = catalog.get("visualStyle")
    if not isinstance(style_id, str) or not style_id.strip():
        return DEFAULT_VISUAL_STYLE
    style_id = style_id.strip()
    for style in catalog.get("visualStyles") or []:
        if isinstance(style, dict) and style.get("id") == style_id:
            prompt = style.get("prompt")
            if isinstance(prompt, str) and prompt.strip():
                return prompt.strip()
            label = style.get("label")
            if isinstance(label, str) and label.strip():
                return label.strip()
    return style_id.replace("-", " ").strip() or DEFAULT_VISUAL_STYLE


def _split_markdown_sections(markdown: str) -> list[tuple[int, str, list[str]]]:
    """Return heading-scoped sections where each section spans until the next heading of <= level."""
    lines = markdown.splitlines()
    headings: list[tuple[int, int, str]] = []
    for idx, line in enumerate(lines):
        match = _HEADING_RE.match(line)
        if match:
            headings.append((idx, len(match.group(1)), match.group(2).strip()))

    sections: list[tuple[int, str, list[str]]] = []
    for i, (start_idx, level, title) in enumerate(headings):
        end_idx = len(lines)
        for next_idx, next_level, _ in headings[i + 1 :]:
            if next_level <= level:
                end_idx = next_idx
                break
        sections.append((level, title, lines[start_idx + 1 : end_idx]))
    return sections


def _collect_paragraph(lines: list[str], start: int, initial: str = "") -> str:
    """Collect a contiguous paragraph starting from an initial fragment or the next non-blank line."""
    parts: list[str] = []
    first = initial.lstrip("> ").strip()
    if first:
        parts.append(first)
    idx = start
    if not parts:
        while idx < len(lines) and not lines[idx].strip():
            idx += 1
    while idx < len(lines):
        raw = lines[idx]
        stripped = raw.strip()
        if not stripped:
            break
        if _HEADING_RE.match(raw):
            break
        if parts and _FIELD_LABEL_RE.match(raw):
            break
        if parts and re.match(r"^\s*[-*•]\s+", raw):
            break
        cleaned = re.sub(r"^\s*>\s?", "", raw).strip()
        if cleaned:
            parts.append(cleaned)
        idx += 1
    return " ".join(parts).strip()


def _extract_identity_from_lines(lines: list[str]) -> str:
    """Extract a verbatim identity block paragraph from a character's markdown section."""
    for idx, line in enumerate(lines):
        heading = _HEADING_RE.match(line)
        if heading and re.match(r"^identity\s+block\b", heading.group(2), re.IGNORECASE):
            block = _collect_paragraph(lines, idx + 1)
            if block:
                return block
        match = _IDENTITY_LINE_RE.match(line)
        if match:
            block = _collect_paragraph(lines, idx + 1, match.group(1))
            if block:
                return block
    return ""


def _character_terms(cid: str, name: str) -> list[str]:
    terms = [name] if name else []
    first = name.split()[0] if name else ""
    if first and first.lower() not in {t.lower() for t in terms}:
        terms.append(first)
    if cid and cid.lower() not in {t.lower() for t in terms}:
        terms.append(cid)
        spaced = cid.replace("-", " ")
        if spaced.lower() not in {t.lower() for t in terms}:
            terms.append(spaced)
    return terms


def _extract_cast_lock_identity_blocks(
    cast_lock: dict | None, characters: list[tuple[str, str, list[str]]]
) -> dict[str, str]:
    """Extract verbatim per-character identity blocks from structured cast-lock fields or markdown."""
    if not isinstance(cast_lock, dict):
        return {}
    blocks: dict[str, str] = {}

    if isinstance(cast_lock.get("characters"), list):
        for entry in cast_lock["characters"]:
            if not isinstance(entry, dict):
                continue
            cid = entry.get("characterId") or entry.get("id")
            if not isinstance(cid, str) or not cid:
                continue
            for field in ("identityBlock", "identity_block", "identity"):
                value = entry.get(field)
                if isinstance(value, str) and value.strip():
                    blocks[cid] = value.strip()
                    break

    if isinstance(cast_lock.get("cast"), dict):
        for cid, entry in cast_lock["cast"].items():
            if not isinstance(cid, str) or not cid or cid in blocks or not isinstance(entry, dict):
                continue
            for field in ("identityBlock", "identity_block", "identity"):
                value = entry.get(field)
                if isinstance(value, str) and value.strip():
                    blocks[cid] = value.strip()
                    break

    cast_markdown = cast_lock.get("markdown")
    if not isinstance(cast_markdown, str) or not cast_markdown.strip():
        return blocks

    sections = _split_markdown_sections(cast_markdown)
    md_lines = cast_markdown.splitlines()

    for cid, name, terms in characters:
        if cid in blocks:
            continue
        match_terms = [t for t in (name, cid, cid.replace("-", " ")) if t]
        for _, title, body_lines in sections:
            if any(re.search(rf"\b{re.escape(term)}\b", title, re.IGNORECASE) for term in match_terms):
                block = _extract_identity_from_lines(body_lines)
                if block:
                    blocks[cid] = block
                    break
        if cid in blocks:
            continue

        # Fallback for non-headed markdown (inline or bulleted character entries).
        for idx, line in enumerate(md_lines):
            if not any(
                re.search(rf"\b{re.escape(term)}\b", line, re.IGNORECASE) for term in match_terms
            ):
                continue
            inline = _INLINE_IDENTITY_RE.search(line)
            if inline:
                block = _collect_paragraph(md_lines, idx + 1, inline.group(1))
                if block:
                    blocks[cid] = block
                    break
            # Check indented/contiguous lines immediately under a bulleted character line.
            if re.match(r"^\s*(?:[-*•]\s+|\*\*)", line):
                sub_lines: list[str] = []
                for next_line in md_lines[idx + 1 :]:
                    if not next_line.strip() or _HEADING_RE.match(next_line):
                        break
                    if re.match(r"^[-*•]\s+\*\*", next_line):
                        break
                    sub_lines.append(next_line)
                block = _extract_identity_from_lines(sub_lines)
                if block:
                    blocks[cid] = block
                    break
    return blocks


def _character_reference_index(
    game_id: str, catalog: dict | None, cast_lock: dict | None
) -> list[dict]:
    """Collect character names, aliases, identity blocks, and pinned portrait/reference-sheet keys."""
    catalog = catalog if isinstance(catalog, dict) else {}
    cast_lock = cast_lock if isinstance(cast_lock, dict) else {}
    artwork = catalog.get("officialArtwork")
    artwork = artwork if isinstance(artwork, dict) else {}

    cast_markdown = cast_lock.get("markdown") if isinstance(cast_lock.get("markdown"), str) else ""
    cast_keys_by_char: dict[str, list[str]] = {}
    if isinstance(cast_lock.get("characters"), list):
        for entry in cast_lock["characters"]:
            if not isinstance(entry, dict):
                continue
            cid = entry.get("characterId") or entry.get("id")
            if not isinstance(cid, str) or not cid:
                continue
            keys = []
            for field in ("referenceSheetKey", "portraitKey"):
                if _valid_game_image_key(entry.get(field), game_id):
                    keys.append(entry[field])
            for key in entry.get("referenceKeys") or []:
                if _valid_game_image_key(key, game_id):
                    keys.append(key)
            if keys:
                cast_keys_by_char[cid] = list(dict.fromkeys(keys))

    raw_chars: list[tuple[str, str, list[str]]] = []
    seen_ids: set[str] = set()
    for char in catalog.get("characters") or []:
        if not isinstance(char, dict):
            continue
        cid = char.get("id") or char.get("characterId")
        if not isinstance(cid, str) or not cid or cid in seen_ids:
            continue
        seen_ids.add(cid)
        name = str(char.get("name") or cid).strip()
        raw_chars.append((cid, name, _character_terms(cid, name)))

    identity_blocks = _extract_cast_lock_identity_blocks(cast_lock, raw_chars)

    entries: list[dict] = []
    for cid, name, terms in raw_chars:
        keys: list[str] = list(cast_keys_by_char.get(cid, []))

        # Check cast-lock markdown lines mentioning this character for explicit ref sheet keys.
        if cast_markdown and not keys:
            name_terms = [t for t in {name, cid} if t]
            for line in cast_markdown.splitlines():
                if any(
                    re.search(rf"\b{re.escape(term)}\b", line, re.IGNORECASE)
                    for term in name_terms
                ):
                    for match in _ASSET_KEY_RE.findall(line):
                        if _valid_game_image_key(match, game_id) and match not in keys:
                            keys.append(match)

        selection = artwork.get(cid)
        if isinstance(selection, dict):
            for field in ("referenceSheetKey", "portraitKey"):
                candidate = selection.get(field)
                if _valid_game_image_key(candidate, game_id) and candidate not in keys:
                    keys.append(candidate)

        if not keys:
            continue
        entries.append(
            {
                "id": cid,
                "name": name,
                "terms": terms,
                "keys": keys,
                "identityBlock": identity_blocks.get(cid, ""),
            }
        )
    return entries


def _shot_haystack(shot: dict) -> str:
    subject_text = " ".join(
        str(s.get("label") or "")
        for s in (shot.get("subjects") or [])
        if isinstance(s, dict)
    )
    description = str(shot.get("description") or "")
    return f"{subject_text}\n{description}"


def select_shot_characters(
    shot: dict,
    game_id: str,
    catalog: dict | None,
    cast_lock: dict | None,
    *,
    max_refs: int = MAX_REFS,
) -> list[dict]:
    """Select up to max_refs visible characters with unique reference keys, in shot mention order."""
    entries = _character_reference_index(game_id, catalog, cast_lock)
    if not entries:
        return []

    haystack = _shot_haystack(shot)
    matched: list[tuple[int, dict]] = []
    for entry in entries:
        earliest = -1
        for term in entry["terms"]:
            m = re.search(rf"\b{re.escape(term)}\b", haystack, re.IGNORECASE)
            if m and (earliest < 0 or m.start() < earliest):
                earliest = m.start()
        if earliest >= 0:
            matched.append((earliest, entry))

    matched.sort(key=lambda item: item[0])
    selected: list[dict] = []
    seen_keys: set[str] = set()
    for _, entry in matched:
        key = entry["keys"][0]
        if key not in seen_keys:
            seen_keys.add(key)
            selected.append(
                {
                    "id": entry["id"],
                    "name": entry["name"],
                    "key": key,
                    "identityBlock": entry.get("identityBlock", ""),
                }
            )
        if len(selected) >= max_refs:
            break
    return selected


def select_shot_references(
    shot: dict,
    game_id: str,
    catalog: dict | None,
    cast_lock: dict | None,
    *,
    max_refs: int = MAX_REFS,
) -> list[str]:
    """Select up to max_refs unique reference image keys for characters visible in the shot."""
    return [
        entry["key"]
        for entry in select_shot_characters(
            shot, game_id, catalog, cast_lock, max_refs=max_refs
        )
    ]


def downscale_reference(data: bytes, *, max_long_side: int = MAX_REF_LONG_SIDE) -> bytes:
    """Decode and downscale a reference image so its longest side is <= max_long_side px."""
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Reference image is empty or exceeds size bound")
    image = Image.open(BytesIO(data))
    image.load()
    if image.width < 1 or image.height < 1:
        raise ValueError("Reference image has invalid dimensions")
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (128, 128, 128))
        background.paste(rgba, mask=rgba.split()[-1])
        image = background
    elif image.mode != "RGB":
        image = image.convert("RGB")
    if max(image.width, image.height) > max_long_side:
        image.thumbnail((max_long_side, max_long_side), Image.Resampling.LANCZOS)
    out = BytesIO()
    image.save(out, format="JPEG", quality=85)
    return out.getvalue()


def validate_jpeg(data: bytes) -> bytes:
    """Validate bounded JPEG output from the image model."""
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Generated panel image is empty or exceeds size bound")
    image = Image.open(BytesIO(data))
    image.load()
    if image.format != "JPEG":
        raise ValueError("Generated panel image is not a valid JPEG")
    if not (1 <= image.width <= 8192 and 1 <= image.height <= 8192):
        raise ValueError("Generated panel dimensions exceed safe bounds")
    return data


def _fetch_reference_bytes(config: dict, key: str, cache_dir: Path) -> bytes:
    """Download one same-game reference image via Panther's /object-url endpoint, with local caching."""
    cache_name = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24] + Path(key).suffix.lower()
    cached = cache_dir / cache_name
    if cached.is_file() and not cached.is_symlink():
        return cached.read_bytes()

    record = cloud.api(config, "GET", "/object-url", params={"key": key})
    url = record.get("url")
    if not isinstance(url, str):
        raise ValueError("Missing signed download URL for reference image")
    target = urlparse(url)
    if target.scheme != "https" or not (target.hostname or "").endswith(".amazonaws.com"):
        raise ValueError("Invalid Panther download destination for reference image")

    expected_sha = record.get("sha256")
    digest = hashlib.sha256()
    buf = BytesIO()
    size = 0
    with requests.get(url, stream=True, timeout=(15, 60), allow_redirects=False) as reply:
        reply.raise_for_status()
        for chunk in reply.iter_content(256 * 1024):
            size += len(chunk)
            if size > MAX_IMAGE_BYTES:
                raise ValueError("Reference image exceeded size bound")
            digest.update(chunk)
            buf.write(chunk)
    raw = buf.getvalue()
    if isinstance(expected_sha, str) and expected_sha:
        if base64.b64encode(digest.digest()).decode("ascii") != expected_sha:
            raise ValueError("Reference image checksum mismatch")
    cache_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    cached.write_bytes(raw)
    return raw


def _clean_shot_description(text: str) -> str:
    """Strip storyboard/frame labels and trailing transition notes without softening scene content."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    # Strip leading or sentence-initial frame/panel labels (e.g. "First frame:", "Opening frame:").
    cleaned = re.sub(
        r"(?i)(?:^|(?<=[\n.:;]))\s*(?:(?:first|opening|start|starting|initial)[-\s]+frames?|"
        r"storyboard(?:\s+panels?)?|panels?(?:\s+\d+)?)\s*[:\-–—]\s*",
        " ",
        cleaned,
    )
    cleaned = re.sub(
        r"(?i)(?:^|(?<=[\n.;]))\s*in\s+the\s+(?:first|opening|start|starting|initial)\s+frame\s*,?\s*",
        " ",
        cleaned,
    )
    # Strip trailing parenthetical or sentence-final transition/editing notes.
    cleaned = re.sub(
        r"(?is)\s*\(\s*(?:transitions?|cut\s+to|dissolve\s+to|fade\s+to|next\s+shot|"
        r"editing\s+notes?)\s*[:\-–—][^)]*\)\s*$",
        "",
        cleaned,
    )
    cleaned = re.sub(
        r"(?is)(?:^|(?<=[\n.;])\s*|\s+[—–]\s+)(?:transitions?|cut\s+to|dissolve\s+to|fade\s+to|"
        r"next\s+shot|editing\s+notes?)\s*[:\-–—].*$",
        "",
        cleaned,
    )
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip()


def _clean_entity_name(raw: str) -> str:
    name = re.sub(r"`[^`]*`", "", raw)
    name = re.sub(r"\([^)]*\)", "", name)
    name = name.strip(" *_-–—:")
    return re.sub(r"\s+", " ", name).strip()


def _entity_match_terms(name: str) -> list[str]:
    base = _QUANTIFIER_PREFIX_RE.sub("", _clean_entity_name(name)).strip()
    if len(base) < 3:
        return []
    terms = [base]
    lower = base.lower()
    if lower.endswith("ies") and len(base) > 4:
        terms.append(base[:-3] + "y")
    elif lower.endswith("es") and len(base) > 4:
        terms.append(base[:-2])
    elif lower.endswith("s") and not lower.endswith("ss") and len(base) > 3:
        terms.append(base[:-1])
    return list(dict.fromkeys(t for t in terms if len(t) >= 3))


def _matches_any_term(text: str, terms: list[str]) -> bool:
    for term in terms:
        if re.search(rf"\b{re.escape(term)}(?:e?s)?\b", text, re.IGNORECASE):
            return True
    return False


def _known_character_terms(catalog: dict | None, cast_lock: dict | None) -> set[str]:
    terms: set[str] = set()
    if isinstance(catalog, dict):
        for char in catalog.get("characters") or []:
            if not isinstance(char, dict):
                continue
            cid = str(char.get("id") or char.get("characterId") or "").strip()
            name = str(char.get("name") or cid).strip()
            for t in _character_terms(cid, name):
                terms.add(t.lower())
    if isinstance(cast_lock, dict) and isinstance(cast_lock.get("characters"), list):
        for char in cast_lock["characters"]:
            if not isinstance(char, dict):
                continue
            cid = str(char.get("characterId") or char.get("id") or "").strip()
            name = str(char.get("name") or cid).strip()
            for t in _character_terms(cid, name):
                terms.add(t.lower())
    return terms


def _is_character_label(label: str, char_terms: set[str]) -> bool:
    cleaned = _clean_entity_name(label).lower()
    if not cleaned:
        return True
    if cleaned in char_terms:
        return True
    return any(
        len(term) >= 3 and re.search(rf"\b{re.escape(term)}\b", cleaned, re.IGNORECASE)
        for term in char_terms
    )


def _trim_sentence(text: str, limit: int = MAX_CREATURE_DESC_CHARS) -> str:
    cleaned = re.sub(r"\s+", " ", _clean_shot_description(text)).strip()
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-–—")
    return (cut or cleaned[:limit]).rstrip() + "..."


def _extract_creature_descriptions(
    shot: dict,
    catalog: dict | None,
    cast_lock: dict | None,
    source_brief: dict | None,
    shot_list: dict | None,
    scene_context: str | None,
) -> list[str]:
    """Pull creature or non-character figure descriptions from available stage context."""
    cleaned_desc = _clean_shot_description(str(shot.get("description") or ""))
    haystack = _shot_haystack({**shot, "description": cleaned_desc})
    if not haystack.strip():
        return []

    char_terms = _known_character_terms(catalog, cast_lock)
    entity_defs: list[tuple[str, str]] = []
    seen_defs: set[str] = set()

    def add_def(raw_name: str, raw_desc: str) -> None:
        name = _clean_entity_name(raw_name)
        desc = _trim_sentence(raw_desc)
        if not name or not desc:
            return
        key = name.lower()
        if key in _GENERIC_ENTITY_HEADINGS or key in seen_defs:
            return
        if _is_character_label(name, char_terms):
            return
        if _ASSET_KEY_RE.search(desc) and len(_ASSET_KEY_RE.sub("", desc).strip()) < 20:
            return
        seen_defs.add(key)
        entity_defs.append((name, desc))

    # 1. Structured creature/NPC entries from cast_lock and catalog.
    for container in (cast_lock, catalog):
        if not isinstance(container, dict):
            continue
        for field in ("creatures", "monsters", "npcs", "entities", "enemies"):
            items = container.get(field)
            if not isinstance(items, list):
                continue
            for entry in items:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("name") or entry.get("label") or entry.get("id") or "").strip()
                desc = ""
                for desc_field in (
                    "identityBlock",
                    "identity_block",
                    "identity",
                    "appearance",
                    "description",
                    "details",
                ):
                    val = entry.get(desc_field)
                    if isinstance(val, str) and val.strip():
                        desc = val.strip()
                        break
                if name and desc:
                    add_def(name, desc)

    # 2. Markdown entity definitions (headings and bold bullet items) from stage context.
    context_markdowns: list[str] = []
    if isinstance(cast_lock, dict) and isinstance(cast_lock.get("markdown"), str):
        context_markdowns.append(cast_lock["markdown"])
    if isinstance(source_brief, dict) and isinstance(source_brief.get("markdown"), str):
        context_markdowns.append(source_brief["markdown"])
    if isinstance(catalog, dict) and isinstance(catalog.get("scene"), dict):
        for field in ("description", "prompt", "markdown"):
            val = catalog["scene"].get(field)
            if isinstance(val, str) and val.strip():
                context_markdowns.append(val)
    if isinstance(shot_list, dict) and isinstance(shot_list.get("markdown"), str):
        context_markdowns.append(shot_list["markdown"])
    if isinstance(scene_context, str) and scene_context.strip():
        context_markdowns.append(scene_context)

    for md in context_markdowns:
        for _, title, body_lines in _split_markdown_sections(md):
            clean_title = _clean_entity_name(title)
            if (
                not clean_title
                or clean_title.lower() in _GENERIC_ENTITY_HEADINGS
                or _is_character_label(clean_title, char_terms)
            ):
                continue
            desc = _extract_identity_from_lines(body_lines)
            if not desc:
                for idx, line in enumerate(body_lines):
                    stripped = line.strip()
                    if not stripped or _HEADING_RE.match(line):
                        continue
                    if re.match(r"^\s*[-*•]?\s*\*{0,2}(?:pinned|reference)", stripped, re.IGNORECASE):
                        continue
                    desc = _collect_paragraph(body_lines, idx)
                    if desc:
                        break
            if desc:
                add_def(clean_title, desc)

        for line in md.splitlines():
            match = _BOLD_DEF_RE.match(line)
            if match:
                add_def(match.group(1), match.group(2))

    # Match structured/markdown entity definitions that appear in the shot.
    results: list[str] = []
    matched_names: set[str] = set()
    desc_lower = cleaned_desc.lower()
    for name, desc in entity_defs:
        terms = _entity_match_terms(name)
        if not terms or not _matches_any_term(haystack, terms):
            continue
        if desc.lower() in desc_lower:
            matched_names.add(name.lower())
            continue
        matched_names.add(name.lower())
        results.append(f"{name}: {desc}")
        if len(results) >= MAX_CREATURE_NOTES:
            return results

    # 3. For any non-character subject in shot["subjects"], search free-text context sentences.
    free_texts: list[str] = []
    shot_id = shot.get("shotId")
    if isinstance(shot_list, dict) and isinstance(shot_list.get("shots"), list) and shot_id:
        for item in shot_list["shots"]:
            if isinstance(item, dict) and item.get("shotId") == shot_id:
                item_desc = item.get("description")
                if isinstance(item_desc, str) and item_desc.strip():
                    free_texts.append(item_desc)
    free_texts.extend(context_markdowns)
    if isinstance(source_brief, dict) and isinstance(source_brief.get("sourceFacts"), list):
        for fact_item in source_brief["sourceFacts"]:
            if isinstance(fact_item, dict) and isinstance(fact_item.get("fact"), str):
                free_texts.append(fact_item["fact"])

    sentences: list[str] = []
    for block in free_texts:
        for raw_line in block.splitlines():
            line = re.sub(r"^\s*(?:[-*•>]|#{1,6})\s*", "", raw_line).strip()
            if not line:
                continue
            for sentence in re.split(r"(?<=[.!?])\s+", line):
                s = _clean_shot_description(sentence)
                if len(s) >= 24:
                    sentences.append(s)

    for subject in shot.get("subjects") or []:
        if not isinstance(subject, dict):
            continue
        label = str(subject.get("label") or "").strip()
        if not label or _is_character_label(label, char_terms):
            continue
        terms = _entity_match_terms(label)
        if not terms:
            continue
        if any(t.lower() in matched_names for t in terms):
            continue
        for sentence in sentences:
            if not _matches_any_term(sentence, terms):
                continue
            if len(sentence) < len(terms[0]) + 15:
                continue
            if sentence.lower() in desc_lower:
                continue
            matched_names.add(terms[0].lower())
            results.append(f"{label}: {_trim_sentence(sentence)}")
            break
        if len(results) >= MAX_CREATURE_NOTES:
            break

    return results


def _resolve_prompt_characters(
    shot: dict,
    catalog: dict | None,
    cast_lock: dict | None,
    *,
    max_refs: int = MAX_REFS,
) -> list[dict]:
    """Resolve visible characters and their identity blocks when not pre-selected by generate_panels."""
    game_id = ""
    if isinstance(catalog, dict) and isinstance(catalog.get("game"), dict):
        game_id = str(catalog["game"].get("id") or "").strip()
    if game_id:
        selected = select_shot_characters(shot, game_id, catalog, cast_lock, max_refs=max_refs)
        if selected:
            return selected

    raw_chars: list[tuple[str, str, list[str]]] = []
    seen_ids: set[str] = set()
    for source in (
        (catalog.get("characters") if isinstance(catalog, dict) else None),
        (cast_lock.get("characters") if isinstance(cast_lock, dict) else None),
    ):
        for char in source or []:
            if not isinstance(char, dict):
                continue
            cid = char.get("id") or char.get("characterId")
            if not isinstance(cid, str) or not cid or cid in seen_ids:
                continue
            seen_ids.add(cid)
            name = str(char.get("name") or cid).strip()
            raw_chars.append((cid, name, _character_terms(cid, name)))

    if not raw_chars:
        return []

    identity_blocks = _extract_cast_lock_identity_blocks(cast_lock, raw_chars)
    haystack = _shot_haystack(shot)
    matched: list[tuple[int, dict]] = []
    for cid, name, terms in raw_chars:
        earliest = -1
        for term in terms:
            m = re.search(rf"\b{re.escape(term)}\b", haystack, re.IGNORECASE)
            if m and (earliest < 0 or m.start() < earliest):
                earliest = m.start()
        if earliest >= 0:
            matched.append(
                (
                    earliest,
                    {
                        "id": cid,
                        "name": name,
                        "identityBlock": identity_blocks.get(cid, ""),
                    },
                )
            )
    matched.sort(key=lambda item: item[0])
    return [entry for _, entry in matched[:max_refs]]


def _assemble_prompt_within_limit(
    *,
    header: str,
    style_line: str,
    character_lines: list[str],
    creature_lines: list[str],
    scene_line: str,
    camera_line: str,
    limit: int = MAX_PROMPT_CHARS,
) -> str:
    """Assemble prompt sections, truncating least important parts first if over limit."""

    def render(
        chars: list[str],
        creatures: list[str],
        scene: str,
        camera: str,
    ) -> str:
        sections = [header, style_line]
        if chars:
            sections.append("Characters:\n" + "\n".join(chars))
        if creatures:
            sections.append("Creatures and figures:\n" + "\n".join(f"- {c}" for c in creatures))
        if scene:
            sections.append(scene)
        if camera:
            sections.append(camera)
        return "\n".join(sections)

    chars = list(character_lines)
    creatures = list(creature_lines)
    scene = scene_line
    camera = camera_line

    prompt = render(chars, creatures, scene, camera)
    if len(prompt) <= limit:
        return prompt

    # 1. Drop camera first (least critical).
    if camera:
        camera = ""
        prompt = render(chars, creatures, scene, camera)
        if len(prompt) <= limit:
            return prompt

    # 2. Drop creature notes from last to first.
    while creatures and len(prompt) > limit:
        creatures.pop()
        prompt = render(chars, creatures, scene, camera)
    if len(prompt) <= limit:
        return prompt

    # 3. Trim character lines if still over limit.
    while chars and len(prompt) > limit:
        excess = len(prompt) - limit
        last = chars[-1]
        if len(last) > excess + 24:
            chars[-1] = last[: len(last) - excess - 3].rstrip() + "..."
        else:
            chars.pop()
        prompt = render(chars, creatures, scene, camera)
    if len(prompt) <= limit:
        return prompt

    # 4. Trim scene description only if still over limit.
    if scene and len(prompt) > limit:
        excess = len(prompt) - limit
        if len(scene) > excess + 16:
            scene = scene[: len(scene) - excess - 3].rstrip() + "..."
        else:
            scene = ""
        prompt = render(chars, creatures, scene, camera)

    return prompt[:limit]


def build_prompt(
    shot: dict,
    catalog: dict | None = None,
    *,
    cast_lock: dict | None = None,
    referenced_characters: list[dict] | None = None,
    source_brief: dict | None = None,
    shot_list: dict | None = None,
    scene_context: str | None = None,
) -> str:
    """Build a single-image 16:9 illustration prompt with style, identity blocks, and creatures."""
    header = (
        "One 16:9 widescreen cinematic illustration of a single continuous moment, "
        "edge to edge, with no text, labels, or watermarks."
    )
    style = _visual_style_text(catalog)
    style_line = f"Visual style: {style}"

    chars = (
        referenced_characters
        if referenced_characters is not None
        else _resolve_prompt_characters(shot, catalog, cast_lock, max_refs=MAX_REFS)
    )
    character_lines: list[str] = []
    for idx, char in enumerate(chars[:MAX_REFS], start=1):
        name = str(char.get("name") or char.get("id") or f"Character {idx}").strip()
        identity_block = str(char.get("identityBlock") or "").strip()
        if identity_block:
            character_lines.append(f"Reference image {idx} is {name}: {identity_block}")
        else:
            character_lines.append(f"Reference image {idx} is {name}.")

    creature_lines = _extract_creature_descriptions(
        shot,
        catalog,
        cast_lock,
        source_brief,
        shot_list,
        scene_context,
    )

    description = _clean_shot_description(str(shot.get("description") or ""))
    scene_line = f"Scene: {description}" if description else ""

    camera = _clean_shot_description(str(shot.get("camera") or ""))
    camera_line = f"Camera: {camera}" if camera else ""

    return _assemble_prompt_within_limit(
        header=header,
        style_line=style_line,
        character_lines=character_lines,
        creature_lines=creature_lines,
        scene_line=scene_line,
        camera_line=camera_line,
        limit=MAX_PROMPT_CHARS,
    )


def _default_transport(
    url: str,
    *,
    headers: dict[str, str],
    payload: list[dict],
    timeout: int,
) -> tuple[int, bytes]:
    reply = requests.post(
        url,
        headers=headers,
        json=payload,
        timeout=(15, timeout),
        allow_redirects=False,
    )
    return reply.status_code, reply.content


def _build_runware_task(
    *,
    task_uuid: str,
    prompt: str,
    ref_data_uris: list[str],
) -> dict:
    task: dict = {
        "taskType": "imageInference",
        "taskUUID": task_uuid,
        "model": PANEL_MODEL,
        "positivePrompt": prompt[:MAX_PROMPT_CHARS],
        "width": PANEL_WIDTH,
        "height": PANEL_HEIGHT,
        "steps": PANEL_STEPS,
        "outputType": "base64Data",
        "outputFormat": PANEL_OUTPUT_FORMAT,
        "includeCost": True,
        "numberResults": 1,
    }
    if ref_data_uris:
        task["inputs"] = {"referenceImages": ref_data_uris[:MAX_REFS]}
    return task


def _sanitize_reason(code: object, fallback: str) -> str:
    if isinstance(code, str):
        cleaned = re.sub(r"[^A-Za-z0-9._:-]+", "_", code.strip())[:64]
        if cleaned:
            return cleaned
    return fallback


def _upload_panel(
    config: dict,
    panel_path: Path,
    *,
    job: dict,
    shot: dict,
    run_suffix: str,
    ref_keys: list[str],
    task_uuid: str,
    cost_usd: Decimal | None,
) -> str:
    asset_id = f"editorial-{job['jobId'][:32]}-{run_suffix}"
    key = f"games/{job['gameId']}/assets/{asset_id}/original/{panel_path.name}"
    checksum = base64.b64encode(hashlib.sha256(panel_path.read_bytes()).digest()).decode("ascii")

    scene_ref = (job.get("creation") or {}).get("sceneRef")
    scene_metadata: dict = (
        {
            "sceneRef": scene_ref,
            "episodeId": scene_ref["episodeId"],
            "sceneId": scene_ref["sceneId"],
        }
        if scene_ref
        else {}
    )
    if (job.get("creation") or {}).get("storyboardShotRef"):
        scene_metadata["storyboardShotRef"] = job["creation"]["storyboardShotRef"]

    cost_str = _format_usd(cost_usd) if cost_usd is not None else None
    generation: dict = {
        "schemaVersion": 1,
        "method": "ai",
        "provider": PANEL_PROVIDER,
        "model": PANEL_MODEL,
        "inference": "remote",
        "execution": "local",
        "tool": "Runware API",
        "cost": {"status": "unknown"},
    }
    if cost_str is not None:
        generation["cost"] = {
            "status": "billed",
            "amount": cost_str,
            "currency": "USD",
        }
        generation["evidence"] = (
            f"Runware API task {task_uuid} ({PANEL_SIZE}, steps={PANEL_STEPS})"
        )[:200]

    extra: dict = {
        "generation": generation,
        **scene_metadata,
        "jobId": job["jobId"],
        "shotId": shot["shotId"],
        "sha256": checksum,
        "artifactType": "storyboard-panel",
        "reviewStatus": "ai-reviewed-unverified",
        "panelGeneration": {
            "provider": PANEL_PROVIDER,
            "model": PANEL_MODEL,
            "size": PANEL_SIZE,
            "steps": PANEL_STEPS,
            "outputFormat": PANEL_OUTPUT_FORMAT,
            "taskUUID": task_uuid,
            "costUsd": cost_str,
            "referenceKeys": ref_keys,
        },
    }

    meta_path = panel_path.parent / f"{panel_path.name}.metadata.json"
    write_json(
        meta_path,
        {
            "title": f"Storyboard panel {shot['shotId']}",
            "category": "creative-reimagining",
            "sessionId": job["sessionId"],
            "sourceKeys": ref_keys[:MAX_REFS],
            "extra": extra,
        },
    )
    cloud.upload.callback(
        file=panel_path,
        game=job["gameId"],
        asset=asset_id,
        kind="storyboard-panel",
        metadata=meta_path,
        as_json=True,
    )
    return key


def generate_panels(
    shots: list[dict],
    *,
    config: dict,
    job: dict,
    folder: Path,
    run_suffix: str,
    catalog: dict | None = None,
    cast_lock: dict | None = None,
    source_brief: dict | None = None,
    shot_list: dict | None = None,
    storyboard_markdown: str | None = None,
    heartbeat=None,
    transport=None,
    fetch_ref=None,
    upload_panel=None,
    enabled: bool | None = None,
    cap_usd: Decimal | None = None,
    panel_estimate_usd: Decimal = WORST_CASE_PANEL_USD,
    env: dict[str, str] | None = None,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict:
    """Optionally generate and upload storyboard panel JPEGs, mutating shot['frameKey'] on success.

    Never raises for panel-level errors, refusals, NSFW flags, missing refs, missing credentials,
    or cap hits. Returns a summary dict of panel generation outcomes and tracked USD spend.
    """
    is_on = is_enabled(env) if enabled is None else bool(enabled)
    cap = cost_cap(env) if cap_usd is None else Decimal(str(cap_usd))
    summary: dict = {
        "enabled": is_on,
        "provider": PANEL_PROVIDER,
        "model": PANEL_MODEL,
        "size": PANEL_SIZE,
        "steps": PANEL_STEPS,
        "outputFormat": PANEL_OUTPUT_FORMAT,
        "capUsd": _format_usd(cap) if cap > 0 else "0",
        "spentUsd": "0",
        "generated": 0,
        "skipped": 0,
        "failed": 0,
        "stoppedByCap": False,
        "shots": [],
    }
    if not is_on or not shots or cap <= 0:
        return summary

    api_key = load_api_key(env)
    if not api_key:
        logger.warning(
            "Skipping storyboard panel generation for job %s: no Runware key configured",
            job.get("jobId"),
        )
        summary["status"] = "skipped"
        summary["reason"] = "no-key"
        summary["skipped"] = len(shots)
        summary["shots"] = [
            {
                "shotId": str(shot.get("shotId") or f"shot-{index + 1}"),
                "status": "skipped",
                "reason": "no-key",
            }
            for index, shot in enumerate(shots)
        ]
        return summary

    game_id = job["gameId"]
    spent = Decimal("0")
    ref_cache_dir = folder / "panel-refs"
    panels_dir = folder / "panels"
    fetch = fetch_ref or (lambda key: _fetch_reference_bytes(config, key, ref_cache_dir))
    do_upload = upload_panel or _upload_panel
    send = transport or _default_transport
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    creation_brief = str((job.get("creation") or {}).get("brief") or "").strip()
    shots_by_scene: dict[str, list[str]] = {}
    for item in shots:
        if isinstance(item, dict):
            sid = str(item.get("sceneId") or "")
            desc = str(item.get("description") or "").strip()
            if sid and desc:
                shots_by_scene.setdefault(sid, []).append(desc)

    for index, shot in enumerate(shots):
        shot_id = str(shot.get("shotId") or f"shot-{index + 1}")
        if spent + panel_estimate_usd > cap:
            summary["stoppedByCap"] = True
            summary["skipped"] += 1
            summary["shots"].append(
                {"shotId": shot_id, "status": "skipped", "reason": "cap-reached"}
            )
            continue

        char_refs = select_shot_characters(shot, game_id, catalog, cast_lock, max_refs=MAX_REFS)
        if not char_refs:
            summary["skipped"] += 1
            summary["shots"].append(
                {"shotId": shot_id, "status": "skipped", "reason": "missing-refs"}
            )
            continue

        ref_data_uris: list[str] = []
        used_ref_keys: list[str] = []
        used_characters: list[dict] = []
        for char_ref in char_refs:
            ref_key = char_ref["key"]
            try:
                raw_ref = fetch(ref_key)
                scaled = downscale_reference(raw_ref)
                b64_ref = base64.b64encode(scaled).decode("ascii")
                ref_data_uris.append(f"data:image/jpeg;base64,{b64_ref}")
                used_ref_keys.append(ref_key)
                used_characters.append(char_ref)
            except Exception:
                continue

        if not ref_data_uris:
            summary["skipped"] += 1
            summary["shots"].append(
                {"shotId": shot_id, "status": "skipped", "reason": "missing-refs"}
            )
            continue

        scene_parts = [p for p in (storyboard_markdown, creation_brief) if p]
        scene_id = str(shot.get("sceneId") or "")
        if scene_id and scene_id in shots_by_scene:
            scene_parts.extend(shots_by_scene[scene_id])
        scene_context = "\n".join(scene_parts) if scene_parts else None

        prompt = build_prompt(
            shot,
            catalog,
            cast_lock=cast_lock,
            referenced_characters=used_characters,
            source_brief=source_brief,
            shot_list=shot_list,
            scene_context=scene_context,
        )
        task_uuid = str(uuid.uuid4())
        task = _build_runware_task(
            task_uuid=task_uuid,
            prompt=prompt,
            ref_data_uris=ref_data_uris,
        )

        if heartbeat:
            try:
                heartbeat()
            except Exception:
                pass

        try:
            status_code, body_bytes = send(
                RUNWARE_API_URL,
                headers=headers,
                payload=[task],
                timeout=timeout_seconds,
            )
        except Exception as exc:
            # Uncertain billing outcome on network/timeout error: count conservatively, never retry.
            spent += panel_estimate_usd
            reason = type(exc).__name__
            logger.warning(
                "Storyboard panel request failed for job %s shot %s (%s)",
                job.get("jobId"),
                shot_id,
                reason,
            )
            summary["failed"] += 1
            summary["shots"].append(
                {"shotId": shot_id, "status": "failed", "reason": reason, "taskUUID": task_uuid}
            )
            continue

        try:
            response = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
            if not isinstance(response, dict):
                raise ValueError("Unexpected Runware response JSON")
        except Exception as exc:
            if status_code >= 500 or status_code == 429 or status_code == 200:
                spent += panel_estimate_usd
            reason = f"http-{status_code}" if status_code >= 400 else type(exc).__name__
            logger.warning(
                "Storyboard panel response invalid for job %s shot %s (%s)",
                job.get("jobId"),
                shot_id,
                reason,
            )
            summary["failed"] += 1
            summary["shots"].append(
                {"shotId": shot_id, "status": "failed", "reason": reason, "taskUUID": task_uuid}
            )
            continue

        errors = response.get("errors")
        if status_code >= 400 or (isinstance(errors, list) and len(errors) > 0):
            if status_code >= 500 or status_code == 429:
                spent += panel_estimate_usd
            err_code = None
            if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                err_code = errors[0].get("code")
            reason = (
                _sanitize_reason(err_code, f"http-{status_code}")
                if err_code
                else f"http-{status_code}" if status_code >= 400 else "runware-error"
            )
            logger.warning(
                "Storyboard panel rejected for job %s shot %s (%s)",
                job.get("jobId"),
                shot_id,
                reason,
            )
            summary["failed"] += 1
            summary["shots"].append(
                {"shotId": shot_id, "status": "failed", "reason": reason, "taskUUID": task_uuid}
            )
            continue

        data_list = response.get("data")
        item = data_list[0] if isinstance(data_list, list) and len(data_list) == 1 and isinstance(data_list[0], dict) else None
        actual_cost = _parse_cost_usd(item.get("cost")) if item else None
        if actual_cost is not None:
            spent += actual_cost
        else:
            spent += panel_estimate_usd

        if item is None:
            logger.warning(
                "Storyboard panel response missing image data for job %s shot %s",
                job.get("jobId"),
                shot_id,
            )
            summary["failed"] += 1
            summary["shots"].append(
                {
                    "shotId": shot_id,
                    "status": "failed",
                    "reason": "missing-image",
                    "taskUUID": task_uuid,
                }
            )
            continue

        if item.get("NSFWContent") is True:
            logger.warning(
                "Storyboard panel flagged NSFW for job %s shot %s",
                job.get("jobId"),
                shot_id,
            )
            summary["failed"] += 1
            summary["shots"].append(
                {
                    "shotId": shot_id,
                    "status": "failed",
                    "reason": "nsfw-flagged",
                    "taskUUID": task_uuid,
                    "costUsd": _format_usd(actual_cost) if actual_cost is not None else None,
                }
            )
            continue

        try:
            b64 = item.get("imageBase64Data")
            if not isinstance(b64, str) or not b64:
                raise ValueError("Image provider returned no base64 payload")
            raw_jpeg = validate_jpeg(base64.b64decode(b64, validate=True))

            panels_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
            filename = f"panel-{index + 1:02d}-{_safe_slug(shot_id, f'shot-{index + 1}')}.jpg"
            panel_path = panels_dir / filename
            panel_path.write_bytes(raw_jpeg)

            frame_key = do_upload(
                config,
                panel_path,
                job=job,
                shot=shot,
                run_suffix=run_suffix,
                ref_keys=used_ref_keys,
                task_uuid=task_uuid,
                cost_usd=actual_cost,
            )
            if not _valid_game_image_key(frame_key, game_id):
                raise ValueError("Uploaded panel key is outside the scene's game")
            shot["frameKey"] = frame_key
            summary["generated"] += 1
            summary["shots"].append(
                {
                    "shotId": shot_id,
                    "status": "generated",
                    "frameKey": frame_key,
                    "provider": PANEL_PROVIDER,
                    "model": PANEL_MODEL,
                    "taskUUID": task_uuid,
                    "costUsd": _format_usd(actual_cost) if actual_cost is not None else None,
                    "referenceKeys": used_ref_keys,
                }
            )
        except Exception as exc:
            reason = type(exc).__name__
            logger.warning(
                "Storyboard panel processing/upload failed for job %s shot %s (%s)",
                job.get("jobId"),
                shot_id,
                reason,
            )
            summary["failed"] += 1
            summary["shots"].append(
                {"shotId": shot_id, "status": "failed", "reason": reason, "taskUUID": task_uuid}
            )

    summary["spentUsd"] = _format_usd(spent)
    return summary
