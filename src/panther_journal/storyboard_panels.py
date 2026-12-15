"""Optional low-cost storyboard shot panel images via OpenAI Images edits.

Disabled by default (PANTHER_STORYBOARD_PANEL_IMAGES). One attempt per shot,
strict per-storyboard cost cap, no retries and no second-model fallback. Any
failure, refusal, missing reference, or cap hit leaves shot["frameKey"] unset
so the UI falls back to the inline stick-figure SVG sketch.
"""

from __future__ import annotations

import base64
import hashlib
from io import BytesIO
import os
from pathlib import Path
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

from PIL import Image
import requests

from panther_journal import asset_generation, cloud, cost_estimates
from panther_journal.audio_storage import write_json

FLAG_ENV = "PANTHER_STORYBOARD_PANEL_IMAGES"
CAP_ENV = "PANTHER_STORYBOARD_PANEL_CAP_USD"

PANEL_MODEL = asset_generation.DEFAULT_IMAGE_MODEL  # gpt-image-2.6-flare
PANEL_QUALITY = "low"
PANEL_COMPLEXITY = "low"
PANEL_SIZE = "1280x720"
PANEL_FORMAT = "jpeg"

DEFAULT_COST_CAP_USD = Decimal("0.75")
# Measured 2026-12-14: ~$0.019 with 1 ref, ~$0.024 with 2 refs (~446 output tokens).
# Conservative per-panel reservation ceiling (up to 3 refs + prompt headroom).
WORST_CASE_PANEL_USD = Decimal("0.04")

MAX_REFS = 3
MAX_REF_LONG_SIDE = 384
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
                if any(re.search(rf"\b{re.escape(term)}\b", line, re.IGNORECASE) for term in name_terms):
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
    return "\n".join(parts)


def _upload_panel(
    config: dict,
    panel_path: Path,
    *,
    job: dict,
    shot: dict,
    run_suffix: str,
    ref_keys: list[str],
    request_meta: dict,
    response_model: str,
    request_id: str | None,
    usage: dict | None,
    estimate: dict | None,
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

    generation: dict = {
        "schemaVersion": 1,
        "method": "ai",
        "provider": "OpenAI",
        "model": response_model,
        "inference": "remote",
        "execution": "local",
        "tool": "OpenAI Images API",
        "cost": {"status": "unknown"},
    }
    if estimate and isinstance(estimate.get("amount"), str):
        evidence_tag = f"OpenAI Images API {request_id}" if request_id else "OpenAI Images API usage"
        generation["cost"] = {
            "status": "estimated",
            "amount": estimate["amount"],
            "currency": estimate.get("currency", "USD"),
        }
        generation["evidence"] = f"{evidence_tag} ({PANEL_SIZE}, {PANEL_QUALITY})"[:200]

    extra: dict = {
        "generation": generation,
        **scene_metadata,
        "jobId": job["jobId"],
        "shotId": shot["shotId"],
        "sha256": checksum,
        "artifactType": "storyboard-panel",
        "reviewStatus": "ai-reviewed-unverified",
        "panelGeneration": {
            "model": response_model,
            "quality": request_meta["quality"],
            "complexity": request_meta["complexity"],
            "size": request_meta["size"],
            "outputFormat": request_meta["output_format"],
            "requestId": request_id,
            "usage": usage,
            "referenceKeys": ref_keys,
        },
    }
    if estimate:
        extra["costEstimate"] = estimate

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


def _extract_response(output) -> tuple[dict, str | None]:
    if hasattr(output, "model_dump"):
        payload = output.model_dump(mode="json")
    elif isinstance(output, dict):
        payload = output
    else:
        raise ValueError("Unexpected OpenAI Images API response type")
    request_id = getattr(output, "_request_id", None) or payload.get("requestId")
    return payload, request_id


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
    client=None,
    fetch_ref=None,
    upload_panel=None,
    enabled: bool | None = None,
    cap_usd: Decimal | None = None,
    panel_estimate_usd: Decimal = WORST_CASE_PANEL_USD,
) -> dict:
    """Optionally generate and upload storyboard panel JPEGs, mutating shot['frameKey'] on success.

    Never raises for panel-level errors, refusals, missing refs, missing credentials, or cap hits.
    Returns a summary dict of panel generation outcomes and tracked USD spend.
    """
    is_on = is_enabled() if enabled is None else bool(enabled)
    cap = cost_cap() if cap_usd is None else Decimal(str(cap_usd))
    summary: dict = {
        "enabled": is_on,
        "model": PANEL_MODEL,
        "quality": PANEL_QUALITY,
        "complexity": PANEL_COMPLEXITY,
        "size": PANEL_SIZE,
        "outputFormat": PANEL_FORMAT,
        "capUsd": str(cap),
        "spentUsd": "0",
        "generated": 0,
        "skipped": 0,
        "failed": 0,
        "stoppedByCap": False,
        "shots": [],
    }
    if not is_on or not shots or cap <= 0:
        return summary

    game_id = job["gameId"]
    spent = Decimal("0")
    ref_cache_dir = folder / "panel-refs"
    panels_dir = folder / "panels"
    fetch = fetch_ref or (lambda key: _fetch_reference_bytes(config, key, ref_cache_dir))
    do_upload = upload_panel or _upload_panel

    api = client
    if api is None:
        try:
            api = asset_generation.api_client()
        except Exception as exc:
            summary["failed"] = len(shots)
            summary["error"] = f"{type(exc).__name__}: {exc}"
            return summary

    for index, shot in enumerate(shots):
        shot_id = str(shot.get("shotId") or f"shot-{index + 1}")
        if spent + panel_estimate_usd > cap:
            summary["stoppedByCap"] = True
            summary["skipped"] += 1
            summary["shots"].append({"shotId": shot_id, "status": "skipped", "reason": "cap-reached"})
            continue

        ref_keys = select_shot_references(shot, game_id, catalog, cast_lock, max_refs=MAX_REFS)
        if not ref_keys:
            summary["skipped"] += 1
            summary["shots"].append({"shotId": shot_id, "status": "skipped", "reason": "missing-refs"})
            continue

        ref_images: list[tuple[str, bytes, str]] = []
        used_ref_keys: list[str] = []
        for ref_index, ref_key in enumerate(ref_keys):
            try:
                raw_ref = fetch(ref_key)
                scaled = downscale_reference(raw_ref)
                ref_images.append((f"ref-{ref_index}.jpg", scaled, "image/jpeg"))
                used_ref_keys.append(ref_key)
            except Exception:
                continue

        if not ref_images:
            summary["skipped"] += 1
            summary["shots"].append({"shotId": shot_id, "status": "skipped", "reason": "missing-refs"})
            continue

        prompt = build_prompt(shot, catalog)
        request_params = {
            "model": PANEL_MODEL,
            "prompt": prompt,
            "n": 1,
            "size": PANEL_SIZE,
            "quality": PANEL_QUALITY,
            "complexity": PANEL_COMPLEXITY,
            "output_format": PANEL_FORMAT,
        }

        if heartbeat:
            try:
                heartbeat()
            except Exception:
                pass

        try:
            output = api.images.edit(image=ref_images, **request_params)
            response, request_id = _extract_response(output)
        except Exception as exc:
            # Uncertain billing outcome on failed/refused call: count conservatively, never retry.
            spent += panel_estimate_usd
            summary["failed"] += 1
            summary["shots"].append(
                {"shotId": shot_id, "status": "failed", "reason": type(exc).__name__}
            )
            continue

        usage = response.get("usage") if isinstance(response.get("usage"), dict) else None
        response_model = response.get("model") or PANEL_MODEL
        estimate = cost_estimates.openai(response_model, usage, request_params)
        if estimate and isinstance(estimate.get("amount"), str):
            spent += Decimal(estimate["amount"])
        else:
            spent += panel_estimate_usd

        try:
            data_list = response.get("data")
            if not isinstance(data_list, list) or len(data_list) != 1:
                raise ValueError("Image provider returned no panel image")
            b64 = data_list[0].get("b64_json") if isinstance(data_list[0], dict) else None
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
                request_meta=request_params,
                response_model=response_model,
                request_id=request_id,
                usage=usage,
                estimate=estimate,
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
                    "model": response_model,
                    "costUsd": estimate["amount"] if estimate else None,
                    "referenceKeys": used_ref_keys,
                }
            )
        except Exception as exc:
            summary["failed"] += 1
            summary["shots"].append(
                {"shotId": shot_id, "status": "failed", "reason": type(exc).__name__}
            )

    summary["spentUsd"] = format(spent.quantize(Decimal("0.00000001")), "f").rstrip("0").rstrip(".") or "0"
    return summary
