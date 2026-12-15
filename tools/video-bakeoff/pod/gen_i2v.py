#!/usr/bin/env python3
"""Multi-model single-shot image-to-video runner for self-hosted GPU pod bake-offs.

Usage: gen_i2v.py <model_key> <shot_id>

Supported models:
    wan2.2-i2v-a14b
    ltx-2-19b
    ltx-2-19b-2stage
    hunyuanvideo-1.5-i2v
    kandinsky-6-lite-distill

Environment variables:
    WORK_DIR    Pod working directory (default: /root/work)
    HF_DIR      Downloaded model cache root (default: /root/hf)
    SEED        Random seed (default: 42)
"""

from __future__ import annotations

import glob
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import torch
from diffusers.utils import export_to_video
from PIL import Image

# One neutral, quality-only negative prompt for every model (no gore/injury/deformity terms,
# so it cannot steer away from the requested content).
NEGATIVE_PROMPT = (
    "low quality, worst quality, blurry, jpeg artifacts, static frame, subtitles, text, watermark"
)


def local_snapshot(hf_dir: str, model_key: str) -> str:
    matches = sorted(glob.glob(os.path.join(hf_dir, model_key, "models--*", "snapshots", "*")))
    if not matches:
        raise FileNotFoundError(f"No downloaded snapshot found for {model_key} in {hf_dir}")
    return matches[-1]


def make_generator(seed: int) -> torch.Generator:
    return torch.Generator("cuda").manual_seed(seed)


def fit_image(img: Image.Image, width: int, height: int) -> Image.Image:
    return img.resize((width, height), Image.LANCZOS)


def main() -> int:
    if len(sys.argv) < 3:
        print("Usage: gen_i2v.py <model_key> <shot_id>", file=sys.stderr)
        return 2

    model = sys.argv[1]
    shot = sys.argv[2]
    work_dir = Path(os.environ.get("WORK_DIR", "/root/work"))
    hf_dir = os.environ.get("HF_DIR", "/root/hf")
    seed = int(os.environ.get("SEED", "42"))

    shot_dir = work_dir / "in" / shot
    prompt = (shot_dir / "prompt.txt").read_text(encoding="utf-8").strip()
    img = Image.open(shot_dir / "start-frame.png").convert("RGB")

    out_path = work_dir / "out" / model / f"{shot}.mp4"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    meta: dict[str, Any] = {
        "model": model,
        "shot": shot,
        "seed": seed,
        "negative_prompt": NEGATIVE_PROMPT,
        "prompt_enhancer": "off",
    }
    t0 = time.time()

    if model == "wan2.2-i2v-a14b":
        from diffusers import WanImageToVideoPipeline

        pipe = WanImageToVideoPipeline.from_pretrained(
            local_snapshot(hf_dir, model),
            torch_dtype=torch.bfloat16,
        )
        pipe.enable_model_cpu_offload()
        width, height = 832, 480
        meta.update(steps=40, cfg=3.5, frames=81, fps=16, w=width, h=height)
        t_loaded = time.time()
        meta["load_s"] = round(t_loaded - t0)
        frames = pipe(
            image=fit_image(img, width, height),
            prompt=prompt,
            negative_prompt=NEGATIVE_PROMPT,
            height=height,
            width=width,
            num_frames=81,
            guidance_scale=3.5,
            guidance_scale_2=3.5,
            num_inference_steps=40,
            generator=make_generator(seed),
        ).frames[0]
        export_to_video(frames, str(out_path), fps=16)

    elif model == "ltx-2-19b":
        from diffusers import LTX2ImageToVideoPipeline
        from diffusers.utils import encode_video

        pipe = LTX2ImageToVideoPipeline.from_pretrained(
            local_snapshot(hf_dir, model),
            dtype=torch.bfloat16,
        )
        # VAE tiling off: tiled decode crashed at 480p on a 1-row tile.
        pipe.enable_model_cpu_offload()
        width, height = 832, 480
        meta.update(
            steps=30,
            cfg=4.0,
            frames=121,
            fps=24,
            w=width,
            h=height,
            stages="single-stage dev (no x2 upsampler)",
        )
        t_loaded = time.time()
        meta["load_s"] = round(t_loaded - t0)
        video, audio = pipe(
            image=fit_image(img, width, height),
            prompt=prompt,
            negative_prompt=NEGATIVE_PROMPT,
            width=width,
            height=height,
            num_frames=121,
            frame_rate=24.0,
            num_inference_steps=30,
            guidance_scale=4.0,
            generator=make_generator(seed),
            output_type="np",
            return_dict=False,
        )
        encode_video(
            video[0],
            fps=24.0,
            audio=audio[0].float().cpu(),
            audio_sample_rate=pipe.vocoder.config.output_sampling_rate,
            output_path=str(out_path),
        )

    elif model == "hunyuanvideo-1.5-i2v":
        from diffusers import HunyuanVideo15ImageToVideoPipeline

        pipe = HunyuanVideo15ImageToVideoPipeline.from_pretrained(
            local_snapshot(hf_dir, model),
            torch_dtype=torch.bfloat16,
        )
        pipe.enable_model_cpu_offload()
        pipe.vae.enable_tiling()
        meta.update(steps=50, frames=121, fps=24, w=848, h=480)
        t_loaded = time.time()
        meta["load_s"] = round(t_loaded - t0)
        frames = pipe(
            prompt=prompt,
            negative_prompt=NEGATIVE_PROMPT,
            image=img,
            num_frames=121,
            num_inference_steps=50,
            generator=make_generator(seed),
        ).frames[0]
        export_to_video(frames, str(out_path), fps=24)

    elif model == "kandinsky-6-lite-distill":
        from diffusers import Kandinsky6TI2VAPipeline
        from diffusers.utils import encode_video

        pipe = Kandinsky6TI2VAPipeline.from_pretrained(
            local_snapshot(hf_dir, model),
            torch_dtype=torch.bfloat16,
        )
        pipe.enable_model_cpu_offload()
        for fn_name in ("enable_tiling", "enable_slicing"):
            if hasattr(pipe.vae, fn_name):
                getattr(pipe.vae, fn_name)()
                meta[f"vae_{fn_name}"] = True
        width, height = 864, 480
        meta.update(
            steps=10,
            cfg=1.0,
            frames=121,
            fps=24,
            w=width,
            h=height,
            expand_prompts=False,
        )
        t_loaded = time.time()
        meta["load_s"] = round(t_loaded - t0)
        output = pipe(
            prompt=prompt,
            image=img,
            height=height,
            width=width,
            num_frames=121,
            num_inference_steps=10,
            guidance_scale=1.0,
            expand_prompts=False,
            generator=make_generator(seed),
        )
        encode_video(
            output.frames[0],
            fps=24,
            output_path=str(out_path),
            audio=output.audio[0][None],
            audio_sample_rate=pipe.audio_sample_rate,
        )

    elif model == "ltx-2-19b-2stage":
        from diffusers import FlowMatchEulerDiscreteScheduler, LTX2ImageToVideoPipeline
        from diffusers.models.latent_upscaler import LTX2LatentUpsamplerModel
        from diffusers.pipelines.ltx2 import LTX2LatentUpsamplePipeline
        from diffusers.pipelines.ltx2.utils import STAGE_2_DISTILLED_SIGMA_VALUES
        from diffusers.utils import encode_video

        snap_path = local_snapshot(hf_dir, "ltx-2-19b")
        pipe = LTX2ImageToVideoPipeline.from_pretrained(snap_path, dtype=torch.bfloat16)
        pipe.enable_model_cpu_offload()
        width, height = 640, 352
        meta.update(
            steps="30 + 3 refine",
            cfg=4.0,
            frames=121,
            fps=24,
            w=width * 2,
            h=height * 2,
            stages=(
                "stage1 640x352 dev CFG4 -> x2 latent upsampler -> "
                "stage2 distilled LoRA 3 steps"
            ),
        )
        t_loaded = time.time()
        meta["load_s"] = round(t_loaded - t0)
        video_latents, audio_latents = pipe(
            image=fit_image(img, width, height),
            prompt=prompt,
            negative_prompt=NEGATIVE_PROMPT,
            width=width,
            height=height,
            num_frames=121,
            frame_rate=24.0,
            num_inference_steps=30,
            guidance_scale=4.0,
            generator=make_generator(seed),
            output_type="latent",
            return_dict=False,
        )
        upsampler = LTX2LatentUpsamplerModel.from_pretrained(
            snap_path,
            subfolder="latent_upsampler",
            dtype=torch.bfloat16,
        )
        up_pipe = LTX2LatentUpsamplePipeline(vae=pipe.vae, latent_upsampler=upsampler)
        up_pipe.enable_model_cpu_offload()
        up_latents = up_pipe(latents=video_latents, output_type="latent", return_dict=False)[0]

        pipe.load_lora_weights(
            snap_path,
            adapter_name="stage_2_distilled",
            weight_name="ltx-2-19b-distilled-lora-384.safetensors",
        )
        pipe.set_adapters("stage_2_distilled", 1.0)
        pipe.scheduler = FlowMatchEulerDiscreteScheduler.from_config(
            pipe.scheduler.config,
            use_dynamic_shifting=False,
            shift_terminal=None,
        )
        video, audio = pipe(
            image=fit_image(img, width * 2, height * 2),
            latents=up_latents,
            audio_latents=audio_latents,
            prompt=prompt,
            negative_prompt=NEGATIVE_PROMPT,
            width=width * 2,
            height=height * 2,
            num_frames=121,
            frame_rate=24.0,
            num_inference_steps=3,
            noise_scale=STAGE_2_DISTILLED_SIGMA_VALUES[0],
            sigmas=STAGE_2_DISTILLED_SIGMA_VALUES,
            guidance_scale=1.0,
            generator=make_generator(seed),
            output_type="np",
            return_dict=False,
        )
        encode_video(
            video[0],
            fps=24.0,
            audio=audio[0].float().cpu(),
            audio_sample_rate=pipe.vocoder.config.output_sampling_rate,
            output_path=str(out_path),
        )

    else:
        print(f"Unknown model: {model}", file=sys.stderr)
        return 2

    meta["gen_s"] = round(time.time() - t_loaded)
    meta["total_s"] = round(time.time() - t0)
    meta["peak_vram_gb"] = round(torch.cuda.max_memory_allocated() / 1e9, 1)

    meta_path = out_path.with_suffix(".json")
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print("DONE", json.dumps(meta), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
