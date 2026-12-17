#!/usr/bin/env python3
"""2x frame interpolation using Practical-RIFE (e.g. 16 fps -> 32 fps).

Usage: rife2x.py <input.mp4> <output.mp4> [out_fps]

Environment variables:
    RIFE_DIR    Path to Practical-RIFE checkout (default: /root/Practical-RIFE)
"""

from __future__ import annotations

import os
import sys

import imageio
import imageio.v3 as iio
import numpy as np
import torch
from torch.nn import functional as F


def main() -> int:
    if len(sys.argv) < 3:
        print("Usage: rife2x.py <input.mp4> <output.mp4> [out_fps]", file=sys.stderr)
        return 2

    src = sys.argv[1]
    dst = sys.argv[2]
    out_fps = int(sys.argv[3]) if len(sys.argv) > 3 else 32

    rife_dir = os.environ.get("RIFE_DIR", "/root/Practical-RIFE")
    if rife_dir not in sys.path:
        sys.path.insert(0, rife_dir)

    from train_log.RIFE_HDv3 import Model

    model = Model()
    model.load_model(os.path.join(rife_dir, "train_log"), -1)
    model.eval()
    model.device()

    frames = iio.imread(src, plugin="pyav")  # (N, H, W, 3)
    num_frames, height, width, _ = frames.shape
    pad_h = ((height - 1) // 64 + 1) * 64
    pad_w = ((width - 1) // 64 + 1) * 64

    def to_tensor(frame: np.ndarray) -> torch.Tensor:
        tensor = torch.from_numpy(frame).permute(2, 0, 1)[None].float().cuda() / 255.0
        return F.pad(tensor, (0, pad_w - width, 0, pad_h - height))

    interpolated: list[np.ndarray] = []
    with torch.no_grad():
        for i in range(num_frames - 1):
            mid = model.inference(to_tensor(frames[i]), to_tensor(frames[i + 1]), 0.5)
            mid_np = (
                (mid[0, :, :height, :width].clamp(0, 1).permute(1, 2, 0).cpu().numpy() * 255.0)
                .round()
                .astype(np.uint8)
            )
            interpolated.append(frames[i])
            interpolated.append(mid_np)
        interpolated.append(frames[-1])

    writer = imageio.get_writer(dst, fps=out_fps, codec="libx264", quality=9, macro_block_size=8)
    for frame in interpolated:
        writer.append_data(frame)
    writer.close()
    print(f"RIFE {num_frames} -> {len(interpolated)} frames @{out_fps}fps")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
