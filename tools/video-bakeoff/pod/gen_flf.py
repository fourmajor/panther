#!/usr/bin/env python3
"""Wan 2.2 I2V-A14B first-and-last-frame generation via Diffusers.

Environment variables:
    WORK_DIR    Pod working directory (default: /root/work)
    HF_DIR      Downloaded model cache root (default: /root/hf)
    SHOT_NAME   Output filename prefix (default: shot)
    STEPS       Denoising steps (default: 40)
    FRAMES      Number of frames (default: 81)
    FLOW_SHIFT  Scheduler flow_shift parameter (default: 3.0)
    SEED        Random seed (default: 42)
    WIDTH       Output width (default: 1280)
    HEIGHT      Output height (default: 720)
"""

from __future__ import annotations

import glob
import inspect
import json
import os
import time
from pathlib import Path

import torch
from diffusers import WanImageToVideoPipeline
from diffusers.utils import export_to_video
from PIL import Image

NEGATIVE_PROMPT = (
    "low quality, worst quality, blurry, jpeg artifacts, static frame, subtitles, text, watermark"
)


def apply_flow_shift(pipe: WanImageToVideoPipeline, flow_shift: float) -> bool:
    scheduler = getattr(pipe, "scheduler", None)
    if scheduler is None:
        return False
    sched_cls = scheduler.__class__
    init_params = inspect.signature(sched_cls.__init__).parameters
    if "flow_shift" in init_params or "flow_shift" in scheduler.config:
        pipe.scheduler = sched_cls.from_config(scheduler.config, flow_shift=flow_shift)
        return True
    return False


def main() -> int:
    work_dir = Path(os.environ.get("WORK_DIR", "/root/work"))
    hf_dir = os.environ.get("HF_DIR", "/root/hf")
    shot_name = os.environ.get("SHOT_NAME", "shot")
    steps = int(os.environ.get("STEPS", "40"))
    frames = int(os.environ.get("FRAMES", "81"))
    flow_shift = float(os.environ.get("FLOW_SHIFT", "3.0"))
    seed = int(os.environ.get("SEED", "42"))
    width = int(os.environ.get("WIDTH", "1280"))
    height = int(os.environ.get("HEIGHT", "720"))

    prompt = (work_dir / "in" / "flf_prompt.txt").read_text(encoding="utf-8").strip()
    first = Image.open(work_dir / "in" / "start-frame.png").convert("RGB").resize(
        (width, height),
        Image.LANCZOS,
    )
    last = Image.open(work_dir / "in" / "end-frame.png").convert("RGB").resize(
        (width, height),
        Image.LANCZOS,
    )

    snaps = sorted(glob.glob(os.path.join(hf_dir, "wan", "models--*", "snapshots", "*")))
    if not snaps:
        raise FileNotFoundError(f"No Wan 2.2 snapshot found under {hf_dir}/wan")
    model_path = snaps[-1]

    t0 = time.time()
    pipe = WanImageToVideoPipeline.from_pretrained(model_path, torch_dtype=torch.bfloat16)
    assert "last_image" in inspect.signature(pipe.__call__).parameters

    flow_shift_applied = apply_flow_shift(pipe, flow_shift)
    print(
        "scheduler",
        pipe.scheduler.config,
        "boundary",
        pipe.config.get("boundary_ratio"),
        "flow_shift_applied",
        flow_shift_applied,
        flush=True,
    )

    pipe.enable_model_cpu_offload()
    t_loaded = time.time()

    output_frames = pipe(
        image=first,
        last_image=last,
        prompt=prompt,
        negative_prompt=NEGATIVE_PROMPT,
        height=height,
        width=width,
        num_frames=frames,
        guidance_scale=3.5,
        guidance_scale_2=3.5,
        num_inference_steps=steps,
        generator=torch.Generator("cuda").manual_seed(seed),
    ).frames[0]

    out_dir = work_dir / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_video = out_dir / f"{shot_name}-wan-flf-16fps.mp4"
    export_to_video(output_frames, str(out_video), fps=16, quality=9)

    meta = {
        "model": "Wan-AI/Wan2.2-I2V-A14B-Diffusers (bf16, high+low noise experts)",
        "mode": "first+last frame (WanImageToVideoPipeline image + last_image)",
        "shot": shot_name,
        "seed": seed,
        "steps": steps,
        "cfg_high": 3.5,
        "cfg_low": 3.5,
        "flow_shift": flow_shift,
        "flow_shift_applied": flow_shift_applied,
        "frames": frames,
        "fps": 16,
        "w": width,
        "h": height,
        "negative_prompt": NEGATIVE_PROMPT,
        "lora": "none",
        "load_s": round(t_loaded - t0),
        "gen_s": round(time.time() - t_loaded),
        "peak_vram_gb": round(torch.cuda.max_memory_allocated() / 1e9, 1),
    }
    meta_path = out_dir / f"{shot_name}-wan-flf.json"
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print("DONE", json.dumps(meta), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
