#!/usr/bin/env python3
"""Download model weights for self-hosted video bake-off runs on a GPU pod.

Usage: dl.py <model_key>
Reads HF_DIR (default: /root/hf) and HF_TOKEN (optional, used by huggingface_hub).
"""

from __future__ import annotations

import os
import sys

from huggingface_hub import snapshot_download

REPOS: dict[str, tuple[str, list[str] | None]] = {
    "wan2.2-i2v-a14b": ("Wan-AI/Wan2.2-I2V-A14B-Diffusers", None),
    "ltx-2-19b": (
        "Lightricks/LTX-2",
        [
            "model_index.json",
            "scheduler/*",
            "tokenizer/*",
            "text_encoder/config.json",
            "text_encoder/generation_config.json",
            "text_encoder/model-*",
            "text_encoder/model.safetensors.index.json",
            "transformer/*",
            "vae/*",
            "audio_vae/*",
            "connectors/*",
            "vocoder/*",
            "latent_upsampler/*",
            "ltx-2-19b-distilled-lora-384.safetensors",
        ],
    ),
    "hunyuanvideo-1.5-i2v": ("hunyuanvideo-community/HunyuanVideo-1.5-Diffusers-480p_i2v", None),
    "kandinsky-6-lite-distill": ("kandinskylab/Kandinsky-6.0-Lite-distill-5s-Diffusers", None),
}


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in REPOS:
        choices = ", ".join(sorted(REPOS))
        print(f"Usage: dl.py <model_key>  (choices: {choices})", file=sys.stderr)
        return 2

    model_key = sys.argv[1]
    hf_dir = os.environ.get("HF_DIR", "/root/hf")
    repo_id, patterns = REPOS[model_key]
    path = snapshot_download(
        repo_id,
        allow_patterns=patterns,
        cache_dir=os.path.join(hf_dir, model_key),
        max_workers=16,
    )
    print("OK", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
