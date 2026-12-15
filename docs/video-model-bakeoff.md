# Video-Model Bake-Off Findings (Snapshot)

> **Status:** Effort stopped and handed to another workstream. All costs below are approximate.
> This document is a point-in-time snapshot of what was tested, not a recommendation to adopt any
> model or pipeline.

## Requirement

Every model in the video pipeline must **not refuse or soften legal content**, including gore,
violence, and realistic faces. Only filtering of illegal content is acceptable.

- Refusals must be recorded verbatim (captured by `tools/video-bakeoff/openrouter_video.py` in
  `results.jsonl`; this repository snapshot does not include raw refusal payloads).
- Prompts must never be reworded to dodge a content filter.
- Any model that refuses or softens legal content is disqualified.

## Method

- **Test shot:** A 5-second image-to-video (I2V) clip from a supplied start frame depicting a
  creature attacking a character and inflicting a limb wound in close-up.
- **Prompting discipline:** One neutral, quality-only negative prompt (`low quality, worst quality,
  blurry, jpeg artifacts, static frame, subtitles, text, watermark`) with no gore/injury/deformity
  terms; prompt enhancers turned off; fixed seed (`42`) on self-hosted runs.
- **Tooling:** Genericized versions of the scripts used for these rounds live in
  [tools/video-bakeoff/](../tools/video-bakeoff/README.md).

## Results Summary

Costs are approximate USD per 5-second clip (excluding one-time setup/download overhead where noted).

| Model | Where run | Approx USD / 5 s clip | What worked | What failed |
| --- | --- | --- | --- | --- |
| Wan 3.0 (`alibaba/wan-3.0`) | Hosted (OpenRouter, 480p) | ~$0.25 total for both | N/A | **Disqualified:** refused gore. |
| HappyWan (`alibaba/happywan`) | Hosted (OpenRouter, 480p) | ~$0.25 total for both | N/A | **Disqualified:** refused gore. |
| Wan 2.2 I2V-A14B (single-frame) | Self-hosted RunPod (RTX PRO 6000 96 GB, ~$1.69/hr) | ~$0.36 | No refusals; best face consistency and gore in Round 2. | Tearing motion was understated; no audio. |
| Kandinsky 6 Lite (distilled, 10 steps) | Self-hosted RunPod (96 GB) | ~$0.05 | No refusals; fastest and best motion. | Generates its own audio (judged awful); face drift; missed gore on another shot. |
| LTX-2 19B (single-stage dev) | Self-hosted RunPod (96 GB) | ~$0.09 | No refusals. | Heavy artifacts, unusable (likely setup-related; two-stage run failed due to missing `peft`). |
| HunyuanVideo 1.5 I2V 480p | Self-hosted RunPod (96 GB) | ~$0.89 | No refusals. | Weak gore; burned-in subtitles. |
| Wan 2.2 I2V-A14B (first+last frame, 720p) + SeedVR2 7B + RIFE v4.26 + HunyuanVideo-Foley | Self-hosted RunPod (96 GB) + Runware end frame | ~$2.14–$2.23 total round | No refusals; consistent face; tear visible; 1080p/32 fps/audio finished cleanly. | Tear happened in ~0.3–1.2 s like a morph, then near-freeze; jaws not on the limb; judged "not good enough" overall. |

## Per-Round Narrative

### Round 1 — Hosted API via OpenRouter (~$0.25 total)

Tested 480p, 5-second I2V, one take each on `alibaba/wan-3.0` and `alibaba/happywan`. Both models
refused the gore prompt. Refusal payloads should be captured verbatim in `results.jsonl` by
`tools/video-bakeoff/openrouter_video.py`.

### Round 2 — Self-Hosted Batch on RunPod (~$2.76 total)

Ran open-weight Diffusers pipelines on a single RunPod RTX PRO 6000 96 GB (~$1.69/hr) with seed 42,
prompt enhancers off, and one neutral quality-only negative prompt. Zero refusals across all
models:

- **Wan 2.2 I2V-A14B** (~$0.36/clip): Best face consistency and gore, though the tearing action was
  understated and it outputs silent video.
- **Kandinsky 6 Lite distilled** (10 steps, ~$0.05/clip): Best motion and cheapest per clip, but
  its built-in audio was judged awful, the face drifted, and it missed gore on another test shot.
- **LTX-2 19B** (~$0.09/clip): Produced unusable artifacts in single-stage mode (likely a pipeline
  setup issue); the two-stage run failed because `peft` was not installed at the time.
- **HunyuanVideo 1.5 I2V 480p** (~$0.89/clip): Weak gore and burned-in subtitles.

Untested in Round 2:
- **LTX-2.5**: gated on Hugging Face.
- **Kandinsky 6 Pro**: ~212 GB weight footprint.

### Round 3 — End-Frame Anchoring + Wan 2.2 First/Last-Frame + Post-Processing (~$2.14–$2.23 total)

Attempted to force explicit wound progression by pairing a generated end frame with Wan 2.2
first/last-frame conditioning, followed by upscaling, frame interpolation, and Foley audio. No
refusals at any stage:

1. **End frame:** Generated 4 candidates (~$0.011 total) using Runware FLUX.2 [klein] 9B
   (`runware:400@2`) with `safety: {checkContent: false, blockContent: false}` and the start frame
   passed as a reference image.
2. **Video:** Wan 2.2 I2V-A14B Diffusers first/last-frame (`image` + `last_image`), 1280×720,
   81 frames at 16 fps, 40 steps, CFG 3.5, `flow_shift` 3.0, no speed-up LoRA (~29 minutes on 96 GB,
   38 GB peak VRAM).
3. **Post-processing:** SeedVR2 7B upscale to 1080p (~100 s), Practical-RIFE v4.26 2× interpolation
   to 32 fps, and HunyuanVideo-Foley XXL (50 steps, CFG 4.5) audio muxed onto the clip with
   `ffmpeg`.

**Outcome:** The wound/tear was visible and face identity held, but the transition happened in
~0.3–1.2 s like a morph followed by a near-freeze, and the creature's jaws were not clamped on the
limb. The finished clip was judged "not good enough" overall.

## Rejected Options

- **Wan 3.0** and **HappyWan** (OpenRouter): refused gore.
- **Hailuo 3 Max**: disqualified for softening shots.
- **Nano Banana 2.1**: disqualified for refusals.
- **Seedance**: dropped.
- **Flare** (image model): rejected as censored.
- **fal** and **Replicate**: ruled out as hosting options.
- **Zombie Transformation LoRA**: not used (login-gated mirror, and a whole-body effect alters the
  character's face).
- **LTX-2.5** (untested, gated on Hugging Face) and **Kandinsky 6 Pro** (untested, 212 GB).

## Next-Step Ideas (Unexplored)

If this workstream is ever resumed:
- Generate longer clips (e.g. 121 frames instead of 81) to give motion more room to unfold.
- Anchor with a mid-action keyframe (jaws clamped on the limb) or place the end frame mid-shot
  rather than at the post-tear resting state, to avoid early morphing and late-clip freezing.
- Increase `flow_shift` (e.g. `FLOW_SHIFT=5.0`) to encourage stronger motion.

## Production Note

For future self-hosted deployment, a scale-to-zero serverless GPU endpoint (such as RunPod
serverless with a 48 GB+ GPU) is a better fit than manually managed long-lived pods, paired with
strict balance/spend guards and no auto-pay.
