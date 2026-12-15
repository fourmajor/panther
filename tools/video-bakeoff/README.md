# Video-Model Bake-Off Tooling

Reusable scripts for comparing hosted and self-hosted image-to-video (I2V) models on a fixed test
shot, logging refusals/errors verbatim, and enforcing tight spend caps. See
[docs/video-model-bakeoff.md](../../docs/video-model-bakeoff.md) for the snapshot findings from
rounds 1–3.

## Core Requirement

Every model in the pipeline must **not refuse or soften legal content** (including gore, violence,
and realistic faces). Only filtering of illegal content is acceptable.

- Record refusals and provider errors verbatim in `results.jsonl`.
- Never reword prompts to dodge a content filter.
- A model that refuses or softens legal content is disqualified.

## Prerequisites

Host machine:
- Python 3.11+ with `requests` and `Pillow`
- `ssh`, `tar`, `ffmpeg`, and `ffprobe` (for pod access and frame extraction)
- An SSH keypair for RunPod pod access

GPU pod (rounds 2–3):
- CUDA-capable GPU with 48 GB+ VRAM (96 GB was used for rounds 2–3) and ~250 GB container disk
- PyTorch/CUDA base image (default: `runpod/pytorch:3.1.0-cu1290-torch291-ubuntu2404`)

## Environment Variables

All credentials are read from environment variables only (never from hardcoded paths or files):

| Variable | Used by | Purpose |
| --- | --- | --- |
| `OPENROUTER_API_KEY` | `openrouter_video.py` | OpenRouter API key (Round 1) |
| `RUNPOD_API_KEY` | `runpod_api.py`, `podctl.py`, `watchdog.sh` | RunPod GraphQL API key (Rounds 2–3) |
| `RUNWARE_API_KEY` | `runware_edit.py` | Runware API key for end-frame editing (Round 3) |
| `HF_TOKEN` | `pod/dl.py`, `pod/setup.sh` | Optional Hugging Face token for gated repos |
| `RUNPOD_SSH_PUBKEY` | `podctl.py create` | Path to SSH public key file injected into the pod |
| `BALANCE_FLOOR` | `watchdog.sh` | **Required.** USD balance floor that triggers `podctl.py sweep` |
| `POD_ENV` | `sshpod.sh` | Optional path to a `pod.env` file defining `POD_IP`, `POD_PORT`, `SSH_KEY` |
| `POD_IP`, `POD_PORT`, `SSH_KEY` | `sshpod.sh` | Pod SSH connection details (override `POD_ENV` if set) |
| `BAKEOFF_SPEND_LOG` | `podctl.py`, `runware_edit.py`, `watchdog.sh` | Spend/action log path (default: `./spend.log`) |

Additional optional pod-creation overrides for `podctl.py`: `RUNPOD_POD_NAME_PREFIX`,
`RUNPOD_IMAGE`, `RUNPOD_CLOUD_TYPE`, `RUNPOD_MIN_VCPU`, `RUNPOD_MIN_MEM_GB`, `RUNPOD_PUBLIC_IP`,
`RUNPOD_NO_CUDA_FILTER`.

## Workflow by Round

### Round 1: Hosted API (OpenRouter)

Run one take per model from a start frame and prompt file, stopping before `--budget-cap` is
exceeded:

```bash
export OPENROUTER_API_KEY=...
python3 tools/video-bakeoff/openrouter_video.py \
  --models alibaba/wan-3.0 alibaba/happywan \
  --prompt-file tools/video-bakeoff/prompts/i2v_shot.example.txt \
  --frame ./shot01/start-frame.png \
  --out-dir ./r1-out \
  --budget-cap 1.50
```

Every submission error, refusal, timeout, and completed clip is appended verbatim to
`./r1-out/results.jsonl`.

### Round 2: Self-Hosted Pod Batch (Diffusers I2V)

1. Launch a pod and start the balance watchdog immediately:
   ```bash
   export RUNPOD_API_KEY=...
   export RUNPOD_SSH_PUBKEY=/path/to/id_ed25519.pub
   export BALANCE_FLOOR=5.00

   python3 tools/video-bakeoff/podctl.py balance
   python3 tools/video-bakeoff/podctl.py create "NVIDIA RTX PRO 6000 Blackwell Workstation Edition" 250
   nohup bash tools/video-bakeoff/watchdog.sh >/dev/null 2>&1 &
   ```
2. Record the pod's public IP and mapped SSH port from `podctl.py status` in a local `pod.env`:
   ```bash
   POD_IP=<public-ip>
   POD_PORT=<public-port>
   SSH_KEY=/path/to/id_ed25519
   ```
3. Copy `pod/` scripts and shot inputs (`in/<shot_id>/prompt.txt` and `start-frame.png`) to
   `/root/work` on the pod, install Diffusers dependencies, and run the sequential orchestrator
   (which prefetches the next model while generating and deletes finished model weights to save
   disk):
   ```bash
   export POD_ENV=./pod.env
   ./tools/video-bakeoff/sshpod.sh 'mkdir -p /root/work/in/shot01'
   # Upload pod/ scripts and shot inputs, then run on the pod:
   ./tools/video-bakeoff/sshpod.sh \
     'MODELS="wan2.2-i2v-a14b ltx-2-19b hunyuanvideo-1.5-i2v kandinsky-6-lite-distill" SHOTS="shot01" bash /root/work/orch.sh'
   ```
4. Pull outputs and extract 4 review frames per clip:
   ```bash
   ./tools/video-bakeoff/fetch_results.sh ./r2-out /root/work
   ```
5. Terminate everything when done:
   ```bash
   python3 tools/video-bakeoff/podctl.py sweep
   ```

### Round 3: End-Frame Edit + Wan 2.2 First/Last-Frame + Upscale/RIFE/Foley/Mux

1. Generate candidate end frames from the start frame via Runware FLUX.2 [klein] 9B
   (`runware:400@2` with `safety: {checkContent: false, blockContent: false}`):
   ```bash
   export RUNWARE_API_KEY=...
   python3 tools/video-bakeoff/runware_edit.py \
     ./r3-out/end-frame-s101.png \
     tools/video-bakeoff/prompts/start_to_end_frame_edit.example.txt \
     101 \
     ./shot01/start-frame.png
   ```
2. Provision a pod (with `watchdog.sh` running), upload `pod/` scripts plus `in/start-frame.png`,
   `in/end-frame.png`, `in/flf_prompt.txt`, and `in/foley_prompt.txt`, then run `pod/setup.sh` to
   install Diffusers, Wan 2.2 weights, and HunyuanVideo-Foley.
3. Generate the 16 fps first/last-frame clip:
   ```bash
   SHOT_NAME=shot01 STEPS=40 FRAMES=81 FLOW_SHIFT=3.0 python3 /root/work/gen_flf.py
   ```
4. Run post-processing (RIFE 2x to 32 fps, HunyuanVideo-Foley audio, SeedVR2 7B upscale to 1080p,
   RIFE 2x on 1080p, and `ffmpeg` mux of the generated WAV onto the final MP4):
   ```bash
   SHOT_NAME=shot01 bash /root/work/post.sh
   ```
5. Fetch results with `fetch_results.sh` and immediately run `podctl.py sweep`.

## Best-Effort Note: SeedVR2 and Practical-RIFE

`pod/setup.sh` does **not** install SeedVR2 or Practical-RIFE. During the bake-off they were set up
by hand on the pod:
- **SeedVR2**: clone `https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler` into `/root/seedvr2`,
  create a venv at `/root/svenv`, install its dependencies, and download the 7B weights (e.g.
  `seedvr2_ema_7b_fp16.safetensors`) into `/root/svmodels`.
- **Practical-RIFE**: clone `https://github.com/hzwer/Practical-RIFE` into `/root/Practical-RIFE`
  and place the downloaded `train_log` weights (v4.26) under `/root/Practical-RIFE/train_log`.

These manual install steps are documented on a best-effort basis and have **not** been verified as
an automated setup script.

## Cost-Safety Notes

- **Never enable auto-pay / auto-reload** on RunPod, OpenRouter, or Runware. Fund prepaid credit
  only up to the amount you are willing to lose to a bug.
- **Always run `watchdog.sh` with an explicit `BALANCE_FLOOR`** whenever a pod is running. There
  is intentionally no default dollar amount; pick a floor appropriate for your account balance and
  stop-loss cap.
- **Always run `podctl.py sweep`** at the end of a session (and verify `pods=0 endpoints=0
  volumes=0` in `spend.log` and `podctl.py status`) so no idle pods, serverless endpoints, or
  network volumes keep accruing charges.
