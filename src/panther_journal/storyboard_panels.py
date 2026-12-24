"""Optional low-cost storyboard shot panel images via Runware FLUX.2 [klein] 9B.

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
PANEL_MODEL = "runware:400@2"
PANEL_WIDTH = 1280
PANEL_HEIGHT = 720
PANEL_SIZE = f"{PANEL_WIDTH}x{PANEL_HEIGHT}"
PANEL_STEPS = 4
PANEL_OUTPUT_FORMAT = "JPG"
DEFAULT_TIMEOUT_SECONDS = 120

DEFAULT_COST_CAP_USD = Decimal("0.75")
# As of 2026-12-15: Runware FLUX.2 [klein] 9B costs up to ~$0.00403/panel
# ($0.00273 measured at 1280x720, 4 steps with one reference; ~$0.003/panel typical).
# Conservative worst-case per-panel reservation ceiling.
WORST_CASE_PANEL_USD = Decimal("0.005")

MAX_REFS = 4
MAX_REF_LONG_SIDE = 512
MAX_PROMPT_CHARS = 10_000
MAX_CREATURE_NOTES = 2
MAX_CREATURE_DESC_CHARS = 320
MAX_CREATURES_LINE_CHARS = 600
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_REFERENCE_BYTES = 32 * 1024 * 1024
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
_NON_CREATURE_STOPWORDS = frozenset(
    {
        # Function words, pronouns, determiners, quantifiers, prepositions, conjunctions, auxiliaries.
        "the", "and", "for", "with", "from", "into", "onto", "over", "under", "near",
        "through", "across", "around", "behind", "beneath", "beside", "between",
        "against", "toward", "towards", "within", "without", "about", "above", "below",
        "down", "back", "away", "out", "off", "then", "than", "that", "this", "these",
        "those", "their", "there", "here", "where", "when", "while", "which", "what",
        "who", "whom", "whose", "his", "her", "hers", "its", "our", "ours", "your",
        "yours", "him", "she", "they", "them", "you", "are", "was", "were", "been",
        "being", "have", "has", "had", "does", "did", "will", "would", "could",
        "should", "can", "may", "might", "must", "not", "but", "all", "any", "both",
        "each", "every", "either", "neither", "few", "more", "most", "much", "many",
        "other", "others", "another", "some", "such", "only", "own", "same", "none",
        "very", "just", "now", "still", "also", "even", "plus", "one", "two", "three",
        "four", "five", "six", "first", "second", "third", "fourth", "last", "next",
        "half", "quarter", "pair", "couple", "several", "multiple", "newly", "found",
        "himself", "herself", "itself", "themselves", "someone", "anyone", "everyone",
        "nobody", "nothing", "something", "anything", "everything",
        # Document, framing, camera, reference-sheet, and style words.
        "left", "right", "front", "side", "top", "bottom", "center", "edge", "mid",
        "full", "wide", "close", "medium", "long", "high", "low", "angle", "shot",
        "shots", "frame", "frames", "camera", "view", "views", "scene", "scenes",
        "panel", "panels", "moment", "beat", "action", "focus", "foreground",
        "background", "silhouette", "shadow", "shadows", "sheet", "sheets", "portrait",
        "portraits", "reference", "references", "turnaround", "style", "palette",
        "lighting", "framing", "length", "neutral", "grey", "gray", "dark", "note",
        "notes", "detail", "details", "description", "identity", "block", "cast",
        # Common environment, architecture, and material nouns.
        "room", "hall", "chamber", "corridor", "tunnel", "cave", "cavern", "wall",
        "walls", "floor", "ground", "ceiling", "door", "doors", "gate", "gates",
        "arch", "archway", "window", "stairs", "steps", "bridge", "road", "path",
        "street", "alley", "courtyard", "square", "tavern", "inn", "house", "tower",
        "castle", "ruin", "ruins", "temple", "altar", "throne", "table", "chair",
        "bench", "pillar", "column", "stone", "stones", "rock", "rocks", "wood",
        "metal", "iron", "steel", "adamantine", "gold", "silver", "glass", "water",
        "river", "sea", "lake", "rain", "snow", "ice", "wind", "mist", "fog", "cloud",
        "clouds", "sky", "sun", "moon", "night", "dawn", "dusk", "air", "earth",
        "dirt", "mud", "sand", "dust", "ash", "ashes", "soot", "rubble", "debris",
        "forest", "woods", "tree", "trees", "grass", "moss",
        # Lighting, weather, and elemental effects.
        "fire", "flame", "flames", "ember", "embers", "spark", "sparks", "smoke",
        "steam", "glow", "light", "lights", "torch", "torches", "lantern", "candle",
        "heat", "cold", "frost", "lightning", "bolt", "ray", "rays", "cone", "spell",
        "magic", "energy", "aura", "beam", "flash", "blast", "explosion", "darkness",
        "gloom",
        # Body parts and injuries.
        "body", "head", "face", "eye", "eyes", "mouth", "lip", "lips", "jaw", "jaws",
        "teeth", "tooth", "fang", "fangs", "claw", "claws", "paw", "paws", "hoof",
        "hooves", "horn", "horns", "wing", "wings", "tail", "hide", "hides", "fur",
        "skin", "scale", "scales", "feather", "feathers", "mane", "snout", "muzzle",
        "jowl", "jowls", "neck", "throat", "shoulder", "shoulders", "chest", "torso",
        "arm", "arms", "hand", "hands", "finger", "fingers", "fist", "fists", "wrist",
        "leg", "legs", "thigh", "thighs", "knee", "knees", "foot", "feet", "boot",
        "boots", "blood", "wound", "wounds", "scar", "scars", "cut", "burn", "bruise",
        "bone", "bones", "skull", "rib", "ribs", "heart", "breath", "voice", "hair",
        "beard", "brow",
        # Weapons, gear, garments, and objects.
        "sword", "swords", "blade", "blades", "dagger", "daggers", "knife", "knives",
        "axe", "axes", "spear", "spears", "lance", "bow", "bows", "arrow", "arrows",
        "staff", "wand", "mace", "hammer", "shield", "shields", "armor", "armour",
        "helm", "helmet", "hat", "hats", "cloak", "cloaks", "cape", "coat", "robe",
        "robes", "tunic", "shirt", "sleeve", "sleeves", "jerkin", "vest", "belt",
        "strap", "pack", "bag", "pouch", "rope", "chain", "chains", "key", "keys",
        "book", "scroll", "map", "coin", "ring", "amulet", "bottle", "potion", "cup",
        "mug", "weapon", "weapons", "gear", "torn",
        # Common action verbs and participles.
        "standing", "stands", "lying", "lies", "falling", "falls", "running", "runs",
        "leaping", "leaps", "lunging", "lunges", "charging", "charges", "striking",
        "strikes", "slashing", "slashes", "swinging", "swings", "holding", "holds",
        "gripping", "grips", "grabbing", "grabs", "pinning", "pinned", "pins",
        "seizing", "seizes", "biting", "bites", "wrenching", "wrenches", "tearing",
        "tears", "clawing", "claws", "snarling", "snarls", "roaring", "roars",
        "growling", "growls", "stalking", "stalks", "prowling", "prowls", "looming",
        "looms", "hovering", "hovers", "flying", "flies", "rising", "rises", "sinking",
        "sinks", "turning", "turns", "looking", "looks", "staring", "stares",
        "glaring", "glares", "reaching", "reaches", "pulling", "pulls", "pushing",
        "pushes", "throwing", "throws", "casting", "casts", "dodging", "dodges",
        "blocking", "blocks", "bleeding", "bleeds", "burning", "burns", "smoking",
        "smokes", "glowing", "glows", "shining", "gleaming", "dripping", "cracking",
        "breaking", "shattering", "sliding", "rolling", "crawling", "kneeling",
        "crouching", "bracing", "fighting", "attacking", "defending", "steps",
        "moves", "moving", "drags", "dragging", "shakes", "shaking", "savages",
        "savaging", "mauls", "mauling", "renders",
        # Generic people/group nouns.
        "man", "men", "woman", "women", "person", "people", "figure", "figures",
        "party", "group", "team", "ally", "allies", "friend", "friends", "enemy",
        "enemies", "foe", "foes", "attacker", "victim", "target", "corpse", "crowd",
    }
)
_META_OR_SHEET_RE = re.compile(
    r"\b(?:reference\s+sheets?|turnaround|head-and-shoulders|three-quarter|"
    r"full-length\s+views?|neutral\s+gr[ae]y|face-on|pinned\s+portraits?|"
    r"portrait\s+key|identity\s+block|visual\s+style|aspect\s+ratio|"
    r"camera\s+angle|cast\s+lock|shot\s+list)\b",
    re.IGNORECASE,
)
_CREATURE_VERB_AFTER_RE = re.compile(
    r"^\s+(?:seizes?|pins?|prowls?|lunges?|leaps?|snarls?|roars?|growls?|bites?|"
    r"drags?|savages?|stalks?|charges?|strikes?|circles?|looms?|hovers?|drifts?|"
    r"lurks?|snaps?|tears?|claws?|shrieks?|howls?|hisses?|crouches?|stands?|"
    r"rears?|rushes?|pounces?|sweeps?|glides?|crawls?|slithers?|emerges?|"
    r"attacks?|mauls?|devours?|rips?|rises?)\b",
    re.IGNORECASE,
)
_MODIFIER_BOUNDARY_WORDS = frozenset(
    {
        "a", "an", "the", "of", "in", "on", "at", "to", "for", "with", "from", "by",
        "into", "onto", "over", "under", "near", "through", "across", "around",
        "behind", "beneath", "beside", "between", "against", "and", "or", "but", "as",
        "is", "are", "was", "were", "be", "been", "being", "has", "have", "had", "that",
        "this", "these", "those", "which", "where", "when", "while", "then", "than",
        "his", "her", "its", "their", "our", "your", "my", "some", "several", "many",
        "two", "three", "four", "five", "six", "one", "each", "every", "both", "no",
        "not", "only", "just", "now", "still", "also", "even", "there", "here",
    }
)
_CREATURE_APPEARANCE_WORDS = frozenset(
    {
        "gigantic", "giant", "massive", "huge", "enormous", "hulking", "towering",
        "colossal", "monstrous", "gaunt", "skeletal", "winged", "horned", "armored",
        "armoured", "spined", "fanged", "clawed", "tusked", "antlered", "scaled",
        "feathered", "furred", "chitinous", "translucent", "spectral", "ethereal",
        "shadowy", "ashen", "charred", "scorched", "smoldering", "smoking", "smoke",
        "glowing", "blazing", "burning", "ember", "embers", "icy", "ice", "frozen",
        "frost", "crystalline", "metallic", "obsidian", "pale", "crimson", "black",
        "white", "gray", "grey", "green", "blue", "violet", "amber", "golden",
        "silver", "bronze", "rusted", "rotting", "decayed", "tattered", "ragged",
        "dripping", "oozing", "bristling", "barbed", "jagged", "twisted", "gnarled",
        "hollow", "fiery", "spectral", "venomous", "spiked",
        "jowls", "jowl", "hide", "hides", "fur", "scales", "feathers", "mane", "snout",
        "muzzle", "jaws", "fangs", "teeth", "claws", "talons", "wings", "horns",
        "antlers", "tail", "tendrils", "tentacles", "carapace", "shell", "eyes", "eye",
        "skull", "bones", "ribs", "runnels", "veins", "plates", "spikes", "spines",
        "bristles", "paws", "hooves", "limbs", "crown", "crest",
    }
)
_APPEARANCE_PHRASE_RE = re.compile(
    r"\b(?:covered\s+in|draped\s+in|wreathed\s+in|armored\s+in|armoured\s+in|"
    r"cloaked\s+in|made\s+of|shaped\s+like|resembling|studded\s+with|lined\s+with|"
    r"rimmed\s+with|caked\s+in|crusted\s+with|sheathed\s+in)\b",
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


def parse_cost_usd(value: object) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        dec = Decimal(str(value))
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec < 0:
        return None
    return dec


_parse_cost_usd = parse_cost_usd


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
    if not data or len(data) > MAX_REFERENCE_BYTES:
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


def validate_png(data: bytes) -> bytes:
    """Validate bounded PNG output from the image model."""
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Generated image is empty or exceeds size bound")
    image = Image.open(BytesIO(data))
    image.load()
    if image.format != "PNG":
        raise ValueError("Generated image is not a valid PNG")
    if not (1 <= image.width <= 8192 and 1 <= image.height <= 8192):
        raise ValueError("Generated image dimensions exceed safe bounds")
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
            if size > MAX_REFERENCE_BYTES:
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


def _noun_variants(word: str) -> set[str]:
    """Return normalized singular/plural variants for an alphabetic noun token."""
    w = word.lower().strip()
    if len(w) < 3 or not w.isalpha():
        return set()
    variants = {w}
    if w.endswith("ies") and len(w) > 4:
        variants.add(w[:-3] + "y")
        variants.add(w[:-1])
    if w.endswith("ves") and len(w) > 4:
        variants.add(w[:-3] + "f")
        variants.add(w[:-3] + "fe")
    if w.endswith("es") and len(w) > 4:
        variants.add(w[:-2])
        variants.add(w[:-1])
    if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        variants.add(w[:-1])
    if w.endswith("y") and len(w) > 3 and w[-2] not in "aeiou":
        variants.add(w[:-1] + "ies")
    elif w.endswith("fe") and len(w) > 3:
        variants.add(w[:-2] + "ves")
    elif w.endswith("f") and len(w) > 3:
        variants.add(w[:-1] + "ves")
    elif w.endswith(("s", "x", "z", "ch", "sh")):
        variants.add(w + "es")
    else:
        variants.add(w + "s")
    return {v for v in variants if len(v) >= 3}


def _entity_match_terms(name: str) -> list[str]:
    base = _QUANTIFIER_PREFIX_RE.sub("", _clean_entity_name(name)).strip()
    if len(base) < 3:
        return []
    terms = [base]
    parts = base.split()
    head = parts[-1]
    prefix = " ".join(parts[:-1])
    head_variants = sorted(_noun_variants(head))
    for variant in head_variants:
        candidate = f"{prefix} {variant}".strip() if prefix else variant
        if candidate.lower() not in {t.lower() for t in terms}:
            terms.append(candidate)
    if prefix and head.lower() not in _NON_CREATURE_STOPWORDS:
        for variant in head_variants:
            if variant not in _NON_CREATURE_STOPWORDS and variant.lower() not in {
                t.lower() for t in terms
            }:
                terms.append(variant)
    return list(dict.fromkeys(t for t in terms if len(t) >= 3))


def _matches_any_term(text: str, terms: list[str]) -> bool:
    for term in terms:
        if re.search(rf"\b{re.escape(term)}(?:e?s)?\b", text, re.IGNORECASE):
            return True
    return False


def _known_character_terms(catalog: dict | None, cast_lock: dict | None) -> set[str]:
    terms: set[str] = set()
    for source in (
        (catalog.get("characters") if isinstance(catalog, dict) else None),
        (cast_lock.get("characters") if isinstance(cast_lock, dict) else None),
    ):
        for char in source or []:
            if not isinstance(char, dict):
                continue
            cid = str(char.get("id") or char.get("characterId") or "").strip()
            name = str(char.get("name") or cid).strip()
            for t in _character_terms(cid, name):
                terms.add(t.lower())
                for part in re.findall(r"[A-Za-z]{3,}", t):
                    terms.add(part.lower())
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


def _is_meta_or_sheet_sentence(sentence: str) -> bool:
    """Return True for reference-sheet, portrait, or style-guidance boilerplate sentences."""
    if _META_OR_SHEET_RE.search(sentence):
        return True
    low = sentence.lower()
    if "sheet" in low and ("view" in low or "portrait" in low or "grey" in low or "gray" in low):
        return True
    return False


def _creature_sentence_score(
    sentence: str, match: re.Match[str], char_terms: set[str]
) -> tuple[int, int, bool]:
    """Score how visually descriptive a sentence is around a matched creature noun."""
    before = sentence[: match.start()]
    segment = re.split(r"[,.;:!?—–()]", before)[-1]
    raw_prev = re.findall(r"[A-Za-z]+(?:-[A-Za-z]+)*", segment)
    preceding_mods = 0
    for token in reversed(raw_prev[-4:]):
        low = token.lower()
        if low in _MODIFIER_BOUNDARY_WORDS or low in char_terms or len(low) < 3:
            break
        preceding_mods += 1

    after = sentence[match.end() :]
    has_creature_verb = bool(_CREATURE_VERB_AFTER_RE.match(after))
    appearance = 0
    if re.match(r"^\s*,?\s*with\s+[A-Za-z]", after, re.IGNORECASE):
        appearance += 3
    if _APPEARANCE_PHRASE_RE.search(sentence):
        appearance += 2
    hyphen_mods = re.findall(r"\b[A-Za-z]{2,}-[A-Za-z]{2,}\b", sentence)
    appearance += min(len(hyphen_mods), 2) * 2
    words = {w.lower() for w in re.findall(r"[A-Za-z]{3,}", sentence)}
    appearance += min(len(words & _CREATURE_APPEARANCE_WORDS), 6)

    return preceding_mods, appearance, has_creature_verb


def _extract_creature_clause(
    sentence: str, match: re.Match[str], limit: int = MAX_CREATURE_DESC_CHARS
) -> str:
    """Keep the sentence intact if short, or trim to the clause describing the matched creature."""
    if len(sentence) <= limit:
        return _trim_sentence(sentence, limit=limit)
    split_re = re.compile(
        r";\s*|\s+[—–]\s+|,\s+(?=(?:while|as|where|before|after|until|though|although|"
        r"and\s+(?:the|a|an|he|she|they|it))\b)",
        re.IGNORECASE,
    )
    spans: list[tuple[int, int]] = []
    pos = 0
    for sep in split_re.finditer(sentence):
        spans.append((pos, sep.start()))
        pos = sep.end()
    spans.append((pos, len(sentence)))

    for idx, (start, end) in enumerate(spans):
        if start <= match.start() < end:
            clause = sentence[start:end].strip(" ,;:-–—")
            if idx + 1 < len(spans) and len(clause) < limit // 2:
                next_clause = sentence[spans[idx + 1][0] : spans[idx + 1][1]].strip(" ,;:-–—")
                if re.match(r"^(?:with|covered|draped|wreathed|glowing|smoking)\b", next_clause, re.I):
                    combined = f"{clause}, {next_clause}"
                    if len(combined) <= limit:
                        clause = combined
            return _trim_sentence(clause, limit=limit)
    return _trim_sentence(sentence, limit=limit)


def _format_creatures_line(
    creatures: list[str], limit: int = MAX_CREATURES_LINE_CHARS
) -> str:
    """Format deduplicated creature descriptions as a single bounded 'Creatures:' line."""
    if not creatures:
        return ""
    prefix = "Creatures: "
    parts: list[str] = []
    used = len(prefix)
    for item in creatures:
        sep = " " if parts else ""
        if used + len(sep) + len(item) <= limit:
            parts.append(item)
            used += len(sep) + len(item)
        elif not parts:
            avail = max(32, limit - len(prefix))
            parts.append(_trim_sentence(item, limit=avail))
            break
        else:
            break
    return prefix + " ".join(parts)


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
        if _is_meta_or_sheet_sentence(desc):
            return
        name_parts = _QUANTIFIER_PREFIX_RE.sub("", name).strip().split()
        if not name_parts:
            return
        head_low = name_parts[-1].lower()
        if head_low in _NON_CREATURE_STOPWORDS or (_noun_variants(head_low) & _NON_CREATURE_STOPWORDS):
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
    matched_variants: set[str] = set()
    seen_output_texts: set[str] = set()
    desc_lower = cleaned_desc.lower()

    def record_matched_name(name: str) -> None:
        matched_variants.add(name.lower())
        parts = _QUANTIFIER_PREFIX_RE.sub("", _clean_entity_name(name)).strip().split()
        if parts:
            matched_variants.update(_noun_variants(parts[-1]))

    for name, desc in entity_defs:
        terms = _entity_match_terms(name)
        if not terms or not _matches_any_term(haystack, terms):
            continue
        if desc.lower() in desc_lower:
            record_matched_name(name)
            continue
        record_matched_name(name)
        if desc.lower() not in seen_output_texts:
            seen_output_texts.add(desc.lower())
            results.append(f"{name}: {desc}")
        if len(results) >= MAX_CREATURE_NOTES:
            return results

    # Collect free-text context sentences from storyboard/scene context, brief, shot list, and sibling shots.
    free_texts: list[str] = []
    shot_id = shot.get("shotId")
    scene_id = str(shot.get("sceneId") or "")
    if isinstance(shot_list, dict) and isinstance(shot_list.get("shots"), list):
        for item in shot_list["shots"]:
            if not isinstance(item, dict):
                continue
            item_scene = str(item.get("sceneId") or "")
            if scene_id and item_scene and item_scene != scene_id:
                continue
            item_desc = item.get("description")
            if isinstance(item_desc, str) and item_desc.strip():
                if item.get("shotId") != shot_id or item_desc.strip() != str(shot.get("description") or "").strip():
                    free_texts.append(item_desc)
    free_texts.extend(context_markdowns)
    if isinstance(source_brief, dict) and isinstance(source_brief.get("sourceFacts"), list):
        for fact_item in source_brief["sourceFacts"]:
            if isinstance(fact_item, dict) and isinstance(fact_item.get("fact"), str):
                free_texts.append(fact_item["fact"])

    sentences: list[str] = []
    seen_sentences: set[str] = set()
    for block in free_texts:
        for raw_line in block.splitlines():
            line = re.sub(r"^\s*(?:[-*•>]|#{1,6})\s*", "", raw_line).strip()
            if not line:
                continue
            for sentence in re.split(r"(?<=[.!?])\s+", line):
                s = _clean_shot_description(sentence)
                if len(s) < 18:
                    continue
                if _is_meta_or_sheet_sentence(s):
                    continue
                if _ASSET_KEY_RE.search(s) and len(_ASSET_KEY_RE.sub("", s).strip()) < 20:
                    continue
                norm = s.lower()
                if norm not in seen_sentences:
                    seen_sentences.add(norm)
                    sentences.append(s)

    def best_sentence_for_variants(
        variants: set[str], *, require_descriptive: bool
    ) -> tuple[int, str, re.Match[str]] | None:
        if not variants:
            return None
        pattern = re.compile(
            r"\b(?:" + "|".join(re.escape(v) for v in sorted(variants, key=len, reverse=True)) + r")\b",
            re.IGNORECASE,
        )
        best: tuple[int, int, int, str, re.Match[str]] | None = None
        for sentence in sentences:
            if sentence.lower() in desc_lower:
                continue
            match = pattern.search(sentence)
            if not match:
                continue
            mods, appearance, has_verb = _creature_sentence_score(sentence, match, char_terms)
            descriptive_score = mods * 3 + appearance
            is_being = mods >= 1 or has_verb or (
                re.match(r"^\s*,?\s*with\s+[A-Za-z]", sentence[match.end() :], re.IGNORECASE) is not None
                and appearance >= 3
            )
            if require_descriptive and not (is_being and descriptive_score >= 3):
                continue
            if not require_descriptive and len(sentence) < len(match.group(0)) + 15:
                continue
            # Prefer sentences with visual modifiers/appearance cues over pure action sentences.
            rank = (descriptive_score, mods, 1 if has_verb else 0, -len(sentence))
            if best is None or rank > (best[0], best[1], best[2], -len(best[3])):
                best = (descriptive_score, mods, 1 if has_verb else 0, sentence, match)
        if best is None:
            return None
        return best[0], best[3], best[4]

    # 3. For any non-character subject in shot["subjects"], search free-text context sentences.
    for subject in shot.get("subjects") or []:
        if not isinstance(subject, dict):
            continue
        label = str(subject.get("label") or "").strip()
        if not label or _is_character_label(label, char_terms):
            continue
        label_parts = _QUANTIFIER_PREFIX_RE.sub("", _clean_entity_name(label)).strip().split()
        if not label_parts:
            continue
        head_low = label_parts[-1].lower()
        if head_low in _NON_CREATURE_STOPWORDS or (_noun_variants(head_low) & _NON_CREATURE_STOPWORDS):
            continue
        terms = _entity_match_terms(label)
        if not terms:
            continue
        subj_variants: set[str] = set()
        for t in terms:
            subj_variants.add(t.lower())
            parts = t.split()
            if parts:
                subj_variants.update(_noun_variants(parts[-1]))
        if subj_variants & matched_variants:
            continue
        found = best_sentence_for_variants(subj_variants, require_descriptive=False)
        if found:
            _, sentence, match = found
            excerpt = _extract_creature_clause(sentence, match)
            if excerpt.lower() not in seen_output_texts:
                seen_output_texts.add(excerpt.lower())
                results.append(f"{label}: {excerpt}")
            matched_variants.update(subj_variants)
        if len(results) >= MAX_CREATURE_NOTES:
            return results

    # 4. Generic noun lookup: match non-character, non-stopword creature nouns from the shot
    #    description against descriptive sentences in the provided scene context.
    candidate_words: list[str] = []
    seen_candidates: set[str] = set()
    for word in re.findall(r"[A-Za-z]{3,}", cleaned_desc):
        low = word.lower()
        if low in seen_candidates or low in _NON_CREATURE_STOPWORDS or low in char_terms:
            continue
        variants = _noun_variants(low)
        if not variants or (variants & _NON_CREATURE_STOPWORDS) or (variants & char_terms):
            continue
        seen_candidates.add(low)
        candidate_words.append(low)

    scored_candidates: list[tuple[int, int, str, set[str]]] = []
    for order, word in enumerate(candidate_words):
        variants = _noun_variants(word)
        if variants & matched_variants:
            continue
        found = best_sentence_for_variants(variants, require_descriptive=True)
        if not found:
            continue
        score, sentence, match = found
        excerpt = _extract_creature_clause(sentence, match)
        scored_candidates.append((score, -order, excerpt, variants))

    scored_candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    for _, _, excerpt, variants in scored_candidates:
        if variants & matched_variants:
            continue
        matched_variants.update(variants)
        if excerpt.lower() not in seen_output_texts:
            seen_output_texts.add(excerpt.lower())
            results.append(excerpt)
        if len(results) >= MAX_CREATURE_NOTES:
            break

    return results[:MAX_CREATURE_NOTES]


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
    action_line: str,
    camera_line: str,
    creature_lines: list[str],
    character_lines: list[str],
    style_line: str,
    composition_line: str,
    limit: int = MAX_PROMPT_CHARS,
) -> str:
    """Assemble prompt sections, keeping the shot action verbatim and truncating other sections first."""

    def render(
        action: str,
        camera: str,
        creatures: list[str],
        chars: list[str],
        style: str,
        composition: str,
    ) -> str:
        sections = [header]
        if action:
            sections.append(action)
        if camera:
            sections.append(camera)
        if creatures:
            sections.append(_format_creatures_line(creatures))
        if chars:
            sections.append("Characters:\n" + "\n".join(chars))
        if style:
            sections.append(style)
        if composition:
            sections.append(composition)
        return "\n".join(sections)

    action = action_line
    camera = camera_line
    creatures = list(creature_lines)
    chars = list(character_lines)
    style = style_line
    composition = composition_line

    prompt = render(action, camera, creatures, chars, style, composition)
    if len(prompt) <= limit:
        return prompt

    # 1. Drop generic composition wording first.
    if composition:
        composition = ""
        prompt = render(action, camera, creatures, chars, style, composition)
        if len(prompt) <= limit:
            return prompt

    # 2. Drop camera next.
    if camera:
        camera = ""
        prompt = render(action, camera, creatures, chars, style, composition)
        if len(prompt) <= limit:
            return prompt

    # 3. Drop creature notes from last to first.
    while creatures and len(prompt) > limit:
        creatures.pop()
        prompt = render(action, camera, creatures, chars, style, composition)
    if len(prompt) <= limit:
        return prompt

    # 4. Trim/drop character lines.
    while chars and len(prompt) > limit:
        excess = len(prompt) - limit
        last = chars[-1]
        if len(last) > excess + 24:
            chars[-1] = last[: len(last) - excess - 3].rstrip() + "..."
        else:
            chars.pop()
        prompt = render(action, camera, creatures, chars, style, composition)
    if len(prompt) <= limit:
        return prompt

    # 5. Trim/drop visual style before touching the shot action.
    if style and len(prompt) > limit:
        excess = len(prompt) - limit
        if len(style) > excess + 24:
            style = style[: len(style) - excess - 3].rstrip() + "..."
        else:
            style = ""
        prompt = render(action, camera, creatures, chars, style, composition)
    if len(prompt) <= limit:
        return prompt

    # 6. Trim action description only as an absolute last resort.
    if action and len(prompt) > limit:
        excess = len(prompt) - limit
        if len(action) > excess + 16:
            action = action[: len(action) - excess - 3].rstrip() + "..."
        else:
            action = ""
        prompt = render(action, camera, creatures, chars, style, composition)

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
    """Build a single-image 16:9 prompt with verbatim action first, then camera, creatures, cast, and style."""
    header = "Single 16:9 cinematic image."
    description = _clean_shot_description(str(shot.get("description") or ""))
    action_line = f"Action (depict exactly): {description}" if description else ""

    camera = _clean_shot_description(str(shot.get("camera") or ""))
    camera_line = f"Camera: {camera}" if camera else ""

    creature_lines = _extract_creature_descriptions(
        shot,
        catalog,
        cast_lock,
        source_brief,
        shot_list,
        scene_context,
    )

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

    style = _visual_style_text(catalog)
    style_line = f"Visual style: {style}"
    composition_line = (
        "Composition: One continuous full-bleed 16:9 frame, edge to edge, "
        "with no text, labels, borders, or watermarks."
    )

    return _assemble_prompt_within_limit(
        header=header,
        action_line=action_line,
        camera_line=camera_line,
        creature_lines=creature_lines,
        character_lines=character_lines,
        style_line=style_line,
        composition_line=composition_line,
        limit=MAX_PROMPT_CHARS,
    )


class RunwareError(Exception):
    """Error returned by a Runware image request, carrying billing-uncertainty status."""

    def __init__(self, message: str, *, uncertain: bool = False, cost_usd: Decimal | None = None):
        super().__init__(message)
        self.uncertain = uncertain
        self.cost_usd = cost_usd


def runware_transport(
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


_default_transport = runware_transport


def build_runware_task(
    *,
    task_uuid: str,
    prompt: str,
    ref_data_uris: list[str],
    width: int = PANEL_WIDTH,
    height: int = PANEL_HEIGHT,
    output_format: str = PANEL_OUTPUT_FORMAT,
    steps: int = PANEL_STEPS,
    model: str = PANEL_MODEL,
) -> dict:
    task: dict = {
        "taskType": "imageInference",
        "taskUUID": task_uuid,
        "model": model,
        "positivePrompt": prompt[:MAX_PROMPT_CHARS],
        "width": width,
        "height": height,
        "steps": steps,
        "outputType": "base64Data",
        "outputFormat": output_format,
        "includeCost": True,
        "numberResults": 1,
        "safety": {"checkContent": False, "blockContent": False},
    }
    if ref_data_uris:
        task["inputs"] = {"referenceImages": ref_data_uris[:MAX_REFS]}
    return task


_build_runware_task = build_runware_task


def runware_generate_image(
    prompt: str,
    *,
    ref_paths: list[Path] | None = None,
    ref_bytes_list: list[bytes] | None = None,
    width: int = PANEL_WIDTH,
    height: int = PANEL_HEIGHT,
    output_format: str = "PNG",
    steps: int = PANEL_STEPS,
    model: str = PANEL_MODEL,
    env: dict[str, str] | None = None,
    transport=None,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[bytes, Decimal | None]:
    """Run one Runware FLUX.2 [klein] imageInference call with no retries.

    Returns (image_bytes, cost_usd). Raises RunwareError with uncertain=True when
    billing outcome may be uncertain (5xx, 429, network/timeout, malformed 200).
    """
    api_key = load_api_key(env)
    if not api_key:
        raise RunwareError(
            "Set PANTHER_RUNWARE_KEY_FILE (regular non-symlink file) or RUNWARE_API_KEY",
            uncertain=False,
        )

    raw_refs: list[bytes] = []
    if ref_bytes_list:
        raw_refs.extend(ref_bytes_list[:MAX_REFS])
    if ref_paths and len(raw_refs) < MAX_REFS:
        for path in ref_paths[: MAX_REFS - len(raw_refs)]:
            raw_refs.append(Path(path).read_bytes())

    ref_data_uris: list[str] = []
    for raw_ref in raw_refs[:MAX_REFS]:
        scaled = downscale_reference(raw_ref)
        b64_ref = base64.b64encode(scaled).decode("ascii")
        ref_data_uris.append(f"data:image/jpeg;base64,{b64_ref}")

    task_uuid = str(uuid.uuid4())
    task = build_runware_task(
        task_uuid=task_uuid,
        prompt=prompt,
        ref_data_uris=ref_data_uris,
        width=width,
        height=height,
        output_format=output_format,
        steps=steps,
        model=model,
    )
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    send = transport or runware_transport
    try:
        status_code, body_bytes = send(
            RUNWARE_API_URL,
            headers=headers,
            payload=[task],
            timeout=timeout_seconds,
        )
    except Exception as exc:
        raise RunwareError(
            f"Runware request failed ({type(exc).__name__})",
            uncertain=True,
        ) from None

    try:
        response = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
        if not isinstance(response, dict):
            raise ValueError("Unexpected Runware response JSON")
    except Exception as exc:
        uncertain = status_code >= 500 or status_code == 429 or status_code == 200
        reason = f"http-{status_code}" if status_code >= 400 else type(exc).__name__
        raise RunwareError(
            f"Runware response invalid ({reason})",
            uncertain=uncertain,
        ) from None

    errors = response.get("errors")
    if status_code >= 400 or (isinstance(errors, list) and len(errors) > 0):
        uncertain = status_code >= 500 or status_code == 429
        err_code = None
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            err_code = errors[0].get("code")
        reason = (
            _sanitize_reason(err_code, f"http-{status_code}")
            if err_code
            else f"http-{status_code}" if status_code >= 400 else "runware-error"
        )
        raise RunwareError(f"Runware rejected request ({reason})", uncertain=uncertain)

    data_list = response.get("data")
    item = (
        data_list[0]
        if isinstance(data_list, list) and len(data_list) == 1 and isinstance(data_list[0], dict)
        else None
    )
    actual_cost = parse_cost_usd(item.get("cost")) if item else None
    if item is None:
        raise RunwareError("Runware returned no image data", uncertain=True, cost_usd=actual_cost)
    if item.get("NSFWContent") is True:
        raise RunwareError(
            "Runware flagged image as NSFW",
            uncertain=(actual_cost is None),
            cost_usd=actual_cost,
        )
    b64 = item.get("imageBase64Data")
    if not isinstance(b64, str) or not b64:
        raise RunwareError("Runware returned no base64 image", uncertain=True, cost_usd=actual_cost)
    try:
        raw_image = base64.b64decode(b64, validate=True)
        fmt = output_format.upper()
        if fmt == "PNG":
            raw_image = validate_png(raw_image)
        elif fmt in {"JPG", "JPEG"}:
            raw_image = validate_jpeg(raw_image)
    except Exception as exc:
        raise RunwareError(
            f"Runware returned invalid image bytes ({type(exc).__name__})",
            uncertain=(actual_cost is None),
            cost_usd=actual_cost,
        ) from None
    return raw_image, actual_cost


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
