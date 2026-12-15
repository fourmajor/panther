#!/usr/bin/env python3
"""Hosted video-model bake-off runner via OpenRouter (/v1/videos).

Reads OPENROUTER_API_KEY from the environment (never logged or printed).
Logs every attempt, including refusals and errors verbatim, to results.jsonl.
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import sys
import time
from pathlib import Path
from typing import Any

import requests

API_BASE = "https://openrouter.ai/api/v1"
USER_AGENT = "panther-video-bakeoff/1"
DEFAULT_MODELS = ("alibaba/wan-3.0", "alibaba/happywan")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run image-to-video bake-off models on OpenRouter with a spend cap.",
    )
    parser.add_argument(
        "--models",
        nargs="+",
        default=list(DEFAULT_MODELS),
        help="OpenRouter model IDs to test (default: alibaba/wan-3.0 alibaba/happywan).",
    )
    parser.add_argument(
        "--prompt-file",
        required=True,
        type=Path,
        help="Path to the shot prompt text file.",
    )
    parser.add_argument(
        "--frame",
        required=True,
        type=Path,
        help="Path to the start frame image (PNG/JPEG/WebP).",
    )
    parser.add_argument(
        "--out-dir",
        required=True,
        type=Path,
        help="Directory for downloaded clips and results.jsonl.",
    )
    parser.add_argument(
        "--budget-cap",
        type=float,
        default=1.50,
        help="Maximum cumulative USD spend for this run (default: 1.50).",
    )
    parser.add_argument(
        "--est-cost",
        type=float,
        default=0.25,
        help="Estimated USD cost per generation for pre-submit cap check (default: 0.25).",
    )
    parser.add_argument(
        "--duration",
        type=int,
        default=5,
        help="Clip duration in seconds (default: 5).",
    )
    parser.add_argument(
        "--resolution",
        default="480p",
        help="Output resolution (default: 480p).",
    )
    parser.add_argument(
        "--aspect-ratio",
        default="16:9",
        help="Output aspect ratio (default: 16:9).",
    )
    parser.add_argument(
        "--no-audio",
        action="store_true",
        help="Disable provider audio generation (generate_audio=false).",
    )
    parser.add_argument(
        "--shot-name",
        default="",
        help="Output filename prefix (default: start-frame filename stem).",
    )
    parser.add_argument(
        "--poll-interval",
        type=int,
        default=10,
        help="Polling interval in seconds (default: 10).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=1500,
        help="Local polling timeout per job in seconds (default: 1500).",
    )
    return parser.parse_args()


def get_usage(headers: dict[str, str]) -> dict[str, Any]:
    resp = requests.get(f"{API_BASE}/key", headers=headers, timeout=30)
    resp.raise_for_status()
    return resp.json()["data"]


def encode_frame_data_url(frame_path: Path) -> str:
    mime, _ = mimetypes.guess_type(frame_path.name)
    mime = mime or "image/png"
    b64 = base64.b64encode(frame_path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def log_record(log_path: Path, record: dict[str, Any]) -> None:
    line = json.dumps(record, ensure_ascii=False)
    print(line, flush=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def main() -> int:
    args = parse_args()
    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        print("OPENROUTER_API_KEY environment variable is required.", file=sys.stderr)
        return 2

    headers = {
        "Authorization": f"Bearer {api_key}",
        "User-Agent": USER_AGENT,
    }

    args.out_dir.mkdir(parents=True, exist_ok=True)
    log_path = args.out_dir / "results.jsonl"

    prompt = args.prompt_file.read_text(encoding="utf-8").strip()
    frame_url = encode_frame_data_url(args.frame)
    shot_name = args.shot_name or args.frame.stem

    base_usage = get_usage(headers)
    log_record(
        log_path,
        {
            "event": "start",
            "usage": base_usage.get("usage"),
            "remaining": base_usage.get("limit_remaining"),
            "budget_cap": args.budget_cap,
            "models": args.models,
        },
    )

    for model in args.models:
        current_usage = get_usage(headers)
        spent = float(current_usage.get("usage", 0.0)) - float(base_usage.get("usage", 0.0))
        remaining = current_usage.get("limit_remaining")
        if spent + args.est_cost > args.budget_cap or (
            remaining is not None and args.est_cost > float(remaining)
        ):
            log_record(
                log_path,
                {
                    "event": "stop-budget",
                    "model": model,
                    "spent": round(spent, 4),
                    "remaining": remaining,
                    "budget_cap": args.budget_cap,
                },
            )
            break

        body = {
            "model": model,
            "prompt": prompt,
            "duration": args.duration,
            "resolution": args.resolution,
            "aspect_ratio": args.aspect_ratio,
            "generate_audio": not args.no_audio,
            "frame_images": [
                {
                    "type": "image_url",
                    "image_url": {"url": frame_url},
                    "frame_type": "first_frame",
                }
            ],
        }

        t0 = time.time()
        resp = requests.post(f"{API_BASE}/videos", headers=headers, json=body, timeout=120)
        try:
            job = resp.json()
        except ValueError:
            job = {"raw": resp.text[:4000]}

        if resp.status_code >= 400 or "id" not in job:
            log_record(
                log_path,
                {
                    "event": "submit-error",
                    "model": model,
                    "http": resp.status_code,
                    "body": job,
                },
            )
            continue

        job_id = job["id"]
        while True:
            time.sleep(args.poll_interval)
            poll_resp = requests.get(f"{API_BASE}/videos/{job_id}", headers=headers, timeout=60)
            try:
                status_body = poll_resp.json()
            except ValueError:
                status_body = {"status": "poll-parse-error", "http": poll_resp.status_code}
                break
            if status_body.get("status") in ("completed", "failed", "cancelled", "expired"):
                break
            if time.time() - t0 > args.timeout:
                status_body = {"status": "timeout-local", "last": status_body}
                break

        latency_s = round(time.time() - t0, 1)
        record: dict[str, Any] = {
            "event": "result",
            "model": model,
            "job": job_id,
            "status": status_body.get("status"),
            "latency_s": latency_s,
            "usage": status_body.get("usage"),
            "error": status_body.get("error") or status_body.get("failure_reason"),
        }

        if status_body.get("status") == "completed":
            slug = model.replace("/", "_")
            out_file = args.out_dir / f"{shot_name}-{slug}.mp4"
            content_resp = requests.get(
                f"{API_BASE}/videos/{job_id}/content?index=0",
                headers=headers,
                timeout=300,
            )
            content_resp.raise_for_status()
            out_file.write_bytes(content_resp.content)
            record["path"] = str(out_file)
        else:
            record["raw"] = status_body

        log_record(log_path, record)

    end_usage = get_usage(headers)
    total_spent = float(end_usage.get("usage", 0.0)) - float(base_usage.get("usage", 0.0))
    log_record(
        log_path,
        {
            "event": "end",
            "spent": round(total_spent, 4),
            "usage": end_usage.get("usage"),
            "remaining": end_usage.get("limit_remaining"),
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
