#!/usr/bin/env python3
"""Edit a start frame into a target end frame via Runware FLUX.2 [klein] 9B.

Reads RUNWARE_API_KEY from the environment (never printed).
Appends spend/error lines to BAKEOFF_SPEND_LOG (default: ./spend.log).
"""

from __future__ import annotations

import argparse
import base64
import datetime
import io
import json
import os
import sys
import uuid
from pathlib import Path

import requests
from PIL import Image

API_URL = "https://api.runware.ai/v1"
USER_AGENT = "panther-video-bakeoff/1"
DEFAULT_MODEL = "runware:400@2"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate an edited frame from a reference image on Runware.",
    )
    parser.add_argument("out", type=Path, help="Output PNG path.")
    parser.add_argument("prompt_file", type=Path, help="Path to edit prompt text file.")
    parser.add_argument("seed", type=int, help="Integer random seed.")
    parser.add_argument("ref", type=Path, help="Reference image path.")
    parser.add_argument("--width", type=int, default=1280, help="Output width (default: 1280).")
    parser.add_argument("--height", type=int, default=720, help="Output height (default: 720).")
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Runware model ID (default: {DEFAULT_MODEL}).",
    )
    return parser.parse_args()


def append_spend_log(message: str) -> None:
    log_path = Path(os.environ.get("BAKEOFF_SPEND_LOG", "./spend.log"))
    log_path.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(f"{ts} {message}\n")


def main() -> int:
    args = parse_args()
    api_key = os.environ.get("RUNWARE_API_KEY", "").strip()
    if not api_key:
        print("RUNWARE_API_KEY environment variable is required.", file=sys.stderr)
        return 2

    img = Image.open(args.ref).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    ref_data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    prompt = args.prompt_file.read_text(encoding="utf-8").strip()
    task = {
        "taskType": "imageInference",
        "taskUUID": str(uuid.uuid4()),
        "model": args.model,
        "positivePrompt": prompt,
        "width": args.width,
        "height": args.height,
        "seed": args.seed,
        "outputType": "base64Data",
        "outputFormat": "PNG",
        "includeCost": True,
        "numberResults": 1,
        "inputs": {"referenceImages": [ref_data_url]},
        "safety": {"checkContent": False, "blockContent": False},
    }

    resp = requests.post(
        API_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "User-Agent": USER_AGENT,
        },
        json=[task],
        timeout=(15, 180),
    )
    body = resp.json()

    if resp.status_code >= 400 or body.get("errors"):
        msg = json.dumps(
            {"out": str(args.out), "error": resp.status_code, "detail": body.get("errors")}
        )[:1500]
        append_spend_log(f"RUNWARE ERROR {msg}")
        print(msg)
        return 2

    item = body["data"][0]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(base64.b64decode(item["imageBase64Data"]))

    cost = item.get("cost")
    nsfw = item.get("NSFWContent")
    append_spend_log(f"RUNWARE {args.out} cost={cost} nsfw={nsfw}")
    print(json.dumps({"out": str(args.out), "cost": cost, "nsfw": nsfw}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
