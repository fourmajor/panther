# AI session video: the audio-first process (plan 14)

This replaces the 16-stage video plan (treatment, screenplay, script edit, shooting script, breakdown,
design, reference plan, voice casting, blocking, edit/sound/VFX, production plan) and the one-take,
no-retry rule. It is generic. Game-specific references, prompts, shot books and outputs belong with the
session's artifacts in S3, never in this repository.

## Why

- Lip sync and pacing only work when the picture is cut to locked audio. Timing the audio to finished
  picture produced drift and dead air.
- Identity holds when every prompt carries the same identity block and the same reference sheet.
- One take with no retry left obvious defects in the cut. A small, capped re-roll budget fixes them.
- The 2026-11-12 bake-off (one 5 s dialogue shot on four models) chose the routing below.

## The seven stages

| # | Stage | Who | Output |
|---|---|---|---|
| 1 | Source brief | editorial `video-source-brief` | story-relevant facts with transcript citations |
| 2 | Audio script | editorial `video-audio-script` | line table (lineId, speaker, exact words, delivery, dialogue or narration), voice cast, music cue sheet |
| 3 | Audio lock | trusted tools | TTS clips, Whisper word timings, procedural score, master mix at -14 LUFS, `timing.json` |
| 4 | Cast lock | editorial `video-cast-lock` + Runware FLUX.2 [klein] 4B | reference sheet and identity block per visible character |
| 5 | Shot book | editorial `video-shot-list` + `video-generation-packets` | shots on the master timeline, each with lineIds, kind, cast, prompt |
| 6 | First frames and board | editorial `video-storyboards` + Runware FLUX.2 [klein] 4B | one composed first frame per shot; `video-preflight` checks the package |
| 7 | Generate, sync, cut, review | `tools/ai-video` | takes, review notes, the cut with the master mix laid back |

Stage 3 reuses `tools/procedural-video` (`voices`, `build-timing`, `score-engine`, `mix`). The audio is
locked before any paid picture is generated. If a line changes after lock, re-run stage 3 and re-time
the shot book; never stretch picture to cover it.

## Routing

| Shot / asset kind | Model | Why |
|---|---|---|
| Primary video (dialogue & scene shots) | Meta **Muse Video 2** (OpenRouter `meta/muse-video-2`, 720p, $0.08/s, min 4 s) | Top Arena Video quality at $0.08/s with native synchronized audio and `input_references` (up to 4 `image_url` references + `audio_url` for dialogue; no `frame_images` per OpenRouter's schema). Refuses billable input video (`videoUrl`/`videoUrls` would add $0.08/s). Pre-flight moderation failures return HTTP 400 at $0 charge; outputs carry Meta's invisible Content Seal watermark. |
| Budget / alternate audio-driven shots (`"model": "wan-3.0"`) | Alibaba **Wan 3.0** (OpenRouter `alibaba/wan-3.0`, 480p $0.05/s or 720p $0.10/s, min 2 s) | Dialogue sends `input_references` (`audio_url` plus up to 3 cast-sheet `image_url` references `<=1024px`, no `frame_images`); scene shots send `frame_images` (`generate_audio: false`). |
| Uncensored / gore scene shots (`"model": "wan-2.2-runpod"`) | Open-weights **Wan 2.2 14B I2V** on **RunPod Serverless** (Apache 2.0, zero safety checker, ~$0.08–$0.14/shot, $0 idle) | Complete control with zero content refusal or softening on graphic combat/gore. Uses `tools/ai-video/runpod_wan22_workflow.json` (`4k+1` frames) and settles against actual RunPod GPU-seconds under the same session ledger. |
| Cast reference sheets & first frames | Runware **FLUX.2 [klein] 4B** (`runware:400@4`, `1280x720`, PNG, ~$0.002/image) | Fast, low-cost, supports up to 4 reference images (`<=512px`), no refusals on legal content. |

Owner policy: any model that refuses or softens legal content (gore, violence, realistic faces) is
disqualified. Seedance 2.5, MiniMax H3 Max (all variants, fal or OpenRouter), and Google Nano Banana
2.1 (`google/gemini-nano-banana-2.1`) were removed on 2026-12-15 because they softened or refused legal
content. Because no default model rejects realistic faces anymore, the earlier painted-only /
never-photoreal reference rule is retired. OpenRouter accepts only HTTPS audio URLs, so stage 7
presigns the line clip from the session bucket. Veo was removed on 2026-11-12, and Gemini Omni
refused the realistic first frame.

## Identity block

One short paragraph per character: **static** visible facts only (age, build, face, hair, facial hair,
skin, costume layers and colours, carried gear, handedness). Never put transient actions or spell lists
(e.g. "casting ..."), file paths, or editorial audit parentheticals inside the verbatim identity block.
It is pasted verbatim into every prompt that shows the character, and the reference sheet is attached.
`tools/ai-video` refuses a shot whose prompt lacks the identity block of any visible cast member.

## Blocking, motion, and anti-idle rules

Environments and character likenesses read well when shots stay grounded and kinetic, whereas static
posing, still-frame boilerplate, missing location locks, and over-stretched clips cause characters to
stand around aimlessly. Every shot plan and compiled video prompt follows five rules:

- **In medias res, continuous action:** Every character shot starts already in motion or mid-task
  (testing a lock, bracing against wind, climbing, raising steel, recoiling, gesturing toward a threat
  or ally) and sustains purposeful body language, eyeline, and prop/environment interaction through the
  entire clip—never idling, posing stiffly at camera, waiting silently to speak, or freezing after a line.
- **Active dialogue blocking:** Avoid tiny isolated one-word dialogue shots padded into 4-second clips.
  Keep dialogue lead-in crisp (0.10–0.28 s), pair lines with physical behavior and clear eyeline, and
  use gentle motivated camera movement (subtle push-in or handheld breathing) instead of bare `static`
  framing on character shots.
- **Tight character pacing (3–6 s target):** Put one clear focal subject/trajectory per shot rather
  than cramming multiple disconnected character beats into one long clip. Cap narration-driven stretch
  on character shots (~6.5–7 s max) and allocate longer 6–8 s holds to cast-free establishing shots.
- **Per-shot setting & lighting continuity:** Carry the scene's `LOC-xx` location and lighting lock
  into every character shot in that scene so close-ups and dialogue shots stay grounded in the same
  environment and lighting instead of drifting into generic backdrops.
- **Clean video prompts:** Strip still-frame instructions (`"Composed first frame..."`), raw decimal
  beat timecodes, `Transition:`/`Source:` notes, and audit parentheticals before sending prompts to
  video models.

## Takes and re-rolls

- One take per shot by default.
- A re-roll needs a named defect: `lip-sync`, `identity`, `hands-anatomy`, `wrong-action` (including
  aimless standing/idling), `artefact`, `continuity` or `camera`.
- No shot gets more than 3 takes.
- Every take is kept. Review records the chosen take and the defect for each rejected one.

## Budget guard

`tools/ai-video` keeps a ledger per session. Before every paid call it reserves the estimate and refuses
if `spent + reserved + estimate` would pass the cap. The default cap is $9.00, and only an explicit owner
decision raises it. After the call the actual cost replaces the reservation; a failed job settles at $0
when the provider reports no charge. Alibaba's output content check can still fail a take with
`DataInspectionFailed` / `"Green net check rejected video (output)"`; such takes are recorded as
`rejected` with the provider message verbatim and settle to the reported cost (or the reservation when
cost is unknown), with no automatic retry or fallback to another model. The ledger lives with the session artifacts.

## Storyboard panel images (gated off by default)

During `video-storyboards`, the editorial worker can optionally draw a cheap JPEG panel for each shot
instead of showing only the inline stick-figure SVG sketch. This is **disabled by default**; enable it on
the editorial worker host with `PANTHER_STORYBOARD_PANEL_IMAGES=1` plus
`PANTHER_RUNWARE_KEY_FILE=<path to key file on the editorial worker host>` (a regular, non-symlink file
containing the Runware API key; `RUNWARE_API_KEY` is accepted as an env fallback when `PANTHER_RUNWARE_KEY_FILE`
is unset). No AWS Lambda or CDK stack needs this key.

- **Provider, model & settings**: Runware FLUX.2 [klein] 9B (`runware:400@2`) via `POST https://api.runware.ai/v1`
  at `1280x720`, `steps=4`, `JPG` output, with safety checks explicitly off
  (`"safety": {"checkContent": false, "blockContent": false}`), and up to 4 cast-lock reference images
  downscaled to `<=512px` long side and sent as data URIs.
- **Cost & cap** (as of 2026-12-15): ~$0.003 per panel (up to ~$0.00403; $0.00273 measured at `1280x720`,
  4 steps with one reference), or ~$0.05–$0.06 for a typical 16–20 shot storyboard. Spending is hard-capped
  at `$0.75` per storyboard by default
  (`PANTHER_STORYBOARD_PANEL_CAP_USD`); before each call, if `spent + $0.005` (worst-case per-panel estimate)
  would exceed the cap, generation stops and remaining shots stay without `frameKey`. Actual `cost` from the
  Runware response is tracked when present, and uncertain outcomes (timeouts, 5xx) count the `$0.005`
  worst-case estimate conservatively.
- **Failure & fallback**: One attempt per panel, no paid retry and no fallback to any other model. Any
  missing key, error, refusal, NSFW flag, missing reference, cap hit, or disabled flag leaves `frameKey`
  unset so the episode page falls back to the inline stick-figure SVG sketch; the `video-storyboards` stage
  never fails because of panel generation.

## Sync, native audio, cut, and delivery

- **Native synchronized audio is the default (`ai_video.py cut`):** For Meta Muse Video 2 (and other
  joint audio-video models), pass each character's gender-verified Gemini TTS reference clip via
  `audio_url` so voices stay consistent across shots, then **keep the take's native synchronized
  speech and environmental Foley** (dropping `DROP_FRAMES = 2` from both video and audio together
  so lip-sync stays frame-locked at 0 ms offset, with 35 ms cross-fades at shot boundaries).
- Off-screen narration lines (`mode: "narration"`) and shots from silent models (`still`,
  `wan-2.2-runpod`) overlay their locked TTS lines cleanly onto the same 48 kHz bus.
- The continuous orchestral score (`audio/score.wav` or `master.score`) is sidechain-ducked
  underneath native speech + narration (`-8.5 dB`), then mastered to `-14 LUFS` / `-1.5 dBTP` with
  explicit `-ar 48000` AAC output.
- Legacy DTW dubbing (`ai_video.py cut --dub-audio` or `"audioMode": "dub"` / per-shot
  `"useNativeAudio": false`) remains available when a model lacks synchronized audio or a shot needs
  a dubbed voice override, and `ai_video.py foley` + `mix.js` remains available for dubbed mixes.
- Prompt video models for voice + natural scene sound with **no music or score** so the continuous
  orchestral score sits cleanly underneath.
- Package deliverables through `python3 tools/ai-video/ai_video.py deliver SESSION` (verifies `ffprobe`
  specs, builds `out/contact-sheet.png`, and encodes `<10 MB` Discord copy) and publish via
  `tools/publish-video.sh`.

## Procedural video track

Pure-code procedural films reuse the same stage 3 audio lock (`voices`, `build-timing`, `score-engine`,
`mix`) and run through the repository's procedural engines rather than one-off scripts:
- **Apple Silicon hardware path tracing (`tools/procedural-video/metal/`):** Dual-BVH Metal path tracer
  with 5-pass À-Trous AOV denoiser, mandatory `--keyframes` visual QC gate, UI-friendly 28-row GPU tiling
  with 40 ms yields, and checkpointed 12 s segments (`render_session.sh`).
- **Cross-platform / Kiwi CPU SDF (`tools/procedural-video/native/`):** Zero-dependency C++20 raymarcher
  fitting inside Kiwi's worker memory cap.
- **WebGL2 (`tools/procedural-video/scene/`):** Three.js procedural recap framework.

## Review

Score each take on lip sync, likeness to the reference sheet, faces and hands, motion and continuity.
Contact sheets come from `ffmpeg` frame extraction. The cut is reviewed as a whole before delivery.

## Approval-triggered automation (`tools/ai-video/worker.py`)

Approving every scene storyboard of a `planned` episode in Panther (`planningState == "ready"` and
`storyboard.decision.action == "approved"` matching the current storyboard revision) unlocks the
Kiwi `panther-video.timer` worker (`tools/ai-video/worker.py poll`). The worker:

1. Verifies every scene in `episode.sceneIds` is owner-approved and checks `state.json`,
   `PANTHER_VIDEO_APPROVED_AFTER`, and existing finished session videos so historical episodes are
   never double-billed.
2. Parses `video-audio-script` (with automatic Gemini TTS voice-gender verification) and
   `video-cast-lock`, synthesizes TTS voices, builds `shotbook.json` and the continuous orchestral
   score (`score-engine.js`), and presigns dialogue audio windows.
3. Generates one Meta Muse Video 2 take per shot sequentially under the `$9.00` `Ledger` cap. If Meta
   Muse Video 2 rejects a shot specifically for content moderation at strictly `$0.00` settled cost,
   the worker routes *only* that shot once (preserving the exact unsoftened prompt) to Alibaba Wan 3.0
   (`wan-3.0`, 720p, `$0.10/s`, supporting dialogue `audio_url`) under the same `$9.00` cap; no
   automatic paid retries or fallback on billed/non-moderation errors. Cuts native synchronized audio
   + off-screen narration + ducked score at `-14 LUFS` / `48 kHz` AAC, runs `deliver`, uploads the
   `session-video` asset to Panther (or isolates preview runs when an earlier episode already owns the
   canonical session video), publishes the Discord-inlineable `/videos/<slug>.mp4`, updates the session
   pipeline (`storyboard-approval` -> `video-generation` -> `sound-delivery` -> `session-video`), and
   posts completion or failure notices to Discord.

## Where to run it

Run audio lock, generation, sync and cut on Kiwi, under a memory cap that leaves room for
household services. Kiwi has 14 GiB, shared with Home Assistant and the existing 3G
`panther.slice` workers; do not raise those worker limits. Use a Mac only for capabilities only
it has. Procedural sessions are built and iterated by the Kiwi worker in
`ops/procedural-video-worker/` (Antigravity CLI on Gemini 4 Neon, plan quota only); Claude and
paid model APIs are not used. `tools/procedural-video/tools/usage-guard.sh` stays available for
any unattended run that has a usage meter. For a Discord-inlineable public file, follow [session video sharing](session-video-sharing.md).
