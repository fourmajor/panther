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
MAX_IMAGE_BYTES = 20 * 1024 * 1024
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
_ASSET_KEY_RE = re.compile(
    r"games/[a-z0-9-]+/assets/[a-z0-9-]+/(?:original|derived/[a-z0-9-]+)/[A-Za-z0-9._-]+"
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
    if not isinstance(catalog, dict):
        return ""
    game = catalog.get("game")
    if not isinstance(game, dict):
        return ""
    style_id = game.get("visualStyle")
    if not isinstance(style_id, str) or not style_id.strip():
        return ""
    for style in catalog.get("visualStyles") or []:
        if isinstance(style, dict) and style.get("id") == style_id:
            prompt = style.get("prompt")
            if isinstance(prompt, str) and prompt.strip():
                return prompt.strip()
            label = style.get("label")
            if isinstance(label, str) and label.strip():
                return label.strip()
    return style_id.replace("-", " ").strip()


def _character_reference_index(
    game_id: str, catalog: dict | None, cast_lock: dict | None
) -> list[dict]:
    """Collect character names, aliases, and pinned portrait/reference-sheet keys."""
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

    entries: list[dict] = []
    seen_ids: set[str] = set()
    for char in catalog.get("characters") or []:
        if not isinstance(char, dict):
            continue
        cid = char.get("id") or char.get("characterId")
        if not isinstance(cid, str) or not cid or cid in seen_ids:
            continue
        seen_ids.add(cid)
        name = str(char.get("name") or cid).strip()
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
        terms = [name]
        first = name.split()[0] if name else ""
        if first and first.lower() != name.lower():
            terms.append(first)
        if cid.lower() != name.lower():
            terms.append(cid)
            spaced = cid.replace("-", " ")
            if spaced.lower() not in {t.lower() for t in terms}:
                terms.append(spaced)
        entries.append({"id": cid, "name": name, "terms": terms, "keys": keys})
    return entries


def select_shot_references(
    shot: dict,
    game_id: str,
    catalog: dict | None,
    cast_lock: dict | None,
    *,
    max_refs: int = MAX_REFS,
) -> list[str]:
    """Select up to max_refs unique reference image keys for characters visible in the shot."""
    entries = _character_reference_index(game_id, catalog, cast_lock)
    if not entries:
        return []

    subject_text = " ".join(
        str(s.get("label") or "")
        for s in (shot.get("subjects") or [])
        if isinstance(s, dict)
    )
    description = str(shot.get("description") or "")
    haystack = f"{subject_text}\n{description}"

    matched: list[tuple[int, str]] = []
    for entry in entries:
        earliest = -1
        for term in entry["terms"]:
            m = re.search(rf"\b{re.escape(term)}\b", haystack, re.IGNORECASE)
            if m and (earliest < 0 or m.start() < earliest):
                earliest = m.start()
        if earliest >= 0:
            matched.append((earliest, entry["keys"][0]))

    matched.sort(key=lambda item: item[0])
    selected: list[str] = []
    for _, key in matched:
        if key not in selected:
            selected.append(key)
        if len(selected) >= max_refs:
            break
    return selected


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


def build_prompt(shot: dict, catalog: dict | None) -> str:
    """Build a concise first-frame storyboard panel prompt."""
    parts = [
        "Draw one 16:9 storyboard panel for the opening frame of this shot. "
        "Keep character appearance consistent with the attached reference images. "
        "No text, labels, watermarks, borders, or split-screen contact sheets.",
    ]
    style = _visual_style_text(catalog)
    if style:
        parts.append(f"Visual style: {style}")
    description = str(shot.get("description") or "").strip()
    if description:
        parts.append(f"Frame: {description}")
    camera = str(shot.get("camera") or "").strip()
    if camera:
        parts.append(f"Camera: {camera}")
    return "\n".join(parts)[:MAX_PROMPT_CHARS]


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

    for index, shot in enumerate(shots):
        shot_id = str(shot.get("shotId") or f"shot-{index + 1}")
        if spent + panel_estimate_usd > cap:
            summary["stoppedByCap"] = True
            summary["skipped"] += 1
            summary["shots"].append(
                {"shotId": shot_id, "status": "skipped", "reason": "cap-reached"}
            )
            continue

        ref_keys = select_shot_references(shot, game_id, catalog, cast_lock, max_refs=MAX_REFS)
        if not ref_keys:
            summary["skipped"] += 1
            summary["shots"].append(
                {"shotId": shot_id, "status": "skipped", "reason": "missing-refs"}
            )
            continue

        ref_data_uris: list[str] = []
        used_ref_keys: list[str] = []
        for ref_key in ref_keys:
            try:
                raw_ref = fetch(ref_key)
                scaled = downscale_reference(raw_ref)
                b64_ref = base64.b64encode(scaled).decode("ascii")
                ref_data_uris.append(f"data:image/jpeg;base64,{b64_ref}")
                used_ref_keys.append(ref_key)
            except Exception:
                continue

        if not ref_data_uris:
            summary["skipped"] += 1
            summary["shots"].append(
                {"shotId": shot_id, "status": "skipped", "reason": "missing-refs"}
            )
            continue

        prompt = build_prompt(shot, catalog)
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
