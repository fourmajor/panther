# C++20 + Apple Metal Hardware-Raytraced Procedural Film Engine

A zero-dependency, pure-code procedural 3D film renderer powered by Apple Silicon Metal hardware raytracing (`MTLInstanceAccelerationStructure`), dual-BVH static-set caching, multi-bounce GGX path tracing, thin-lens depth of field / rack focus, volumetric shafts, a 5-pass Edge-Avoiding À-Trous AOV denoiser, 2-pass separable Gaussian bloom, and ACES filmic grading.

No Blender, no external meshes or textures, no AI image/video models, **\$0** render cost.

## Architecture

| File | Role |
|---|---|
| `math_mesh.hpp` | Vector math, deterministic PRNG, 3D value/fBm noise, 25 procedural `MatID`s, and `MeshBuilder` (`addBeveledBox`, `addLathe`, `addTube`, `addSphere`, `addSkull`). |
| `kit.hpp` | Generic dark-fantasy parametric builders: Gothic hall shells, arches, braziers, flames, candles, chalices/ewers, 5 sculpted hero silhouette archetypes (with centered hat pivots), predatory hounds, and scalloped-wing dragons. |
| `pathtracer.metal` | Dual-instance Metal hardware BVH path tracer (`instance 0` = cached static act geometry, `instance 1` = per-frame dynamic geometry), 25 procedural PBR materials, 3-bounce GGX + stochastic NEE, volumetric god-rays + localized mist, 5-pass À-Trous AOV denoiser, separable bloom, per-act cinema grade, and tiled `rowOffset` dispatch. |
| `runner.mm` | Generic Objective-C++ Metal runner compiling against any session's `scenes.hpp`, caching each act's static BVH across frames and pacing GPU work into short 28-row slices (`--tile-rows`, `--yield-ms`) so macOS WindowServer stays responsive. |
| `render_session.sh` | End-to-end checkpointed workflow: compile -> keyframe QC sheet -> 12 s checkpoint segments (`taskpolicy -b` + 2-thread `ffmpeg` Lanczos 720p + `hqdn3d`) -> locked 48 kHz master audio mux -> browser web copy -> `<10 MB` Discord copy -> 16-panel contact sheet + `ffprobe`. |
| `example_scene.hpp` | Minimal 35-line synthetic scene for build/smoke verification. |

## Session Scene Contract

Session files live **outside Git** (e.g. `~/Library/Application Support/Panther/procedural-video/<session>/`). Provide `scenes.hpp` implementing four inline functions (see `example_scene.hpp`):

```cpp
inline void buildActStatic(int act, MeshBuilder& mesh);
inline void buildActDynamic(int act, MeshBuilder& mesh, std::vector<LightCPU>& lights, float t, float fxPulse);
inline ShotEval evaluateShot(float t);
inline std::vector<KeyframeSpec> sessionKeyframes();
```

## Workflow

1. **Lock audio first** using `tools/procedural-video` (`voices`, `build-timing`, `score-engine`, `mix` -> `audio/mix.wav` at 48 kHz stereo, `-14 LUFS`, `-1.2 dBTP`).
2. **Render & inspect keyframes before any full render** (mandatory visual QC gate):
   ```sh
   bash tools/procedural-video/metal/render_session.sh "$SESSION_DIR" --keyframes
   ```
   Inspect `$SESSION_DIR/out/keyframes-sheet.png` for framing, camera obstructions, hat/prop pivots, fog density, and lighting contrast; iterate `scenes.hpp` until every act reads cleanly.
3. **Render the full checkpointed film + mux locked audio:**
   ```sh
   bash tools/procedural-video/metal/render_session.sh "$SESSION_DIR" \
     --audio "$SESSION_DIR/audio/mix.wav" \
     --title "SESSION TITLE" \
     --output "2026-12-10-metal-procedural"
   ```
   Every 12-second segment checkpoints to `out/seg_N.mp4` and skips on resume. GPU slices (`28` rows + `40 ms` yield) and `taskpolicy -b` + 2-thread `ffmpeg` keep desktop macOS responsive.
4. **Final QC & Panther upload:** Inspect `out/final-contact-sheet.png` and `ffprobe` output, then upload `out/<name>-web.mp4` via `panther upload --game GAME --kind video` (use `--new-version-of` when revising an earlier procedural version, and never label a secondary procedural cut `— final` if an AI cut is the official top-level session video).

## macOS SDK Note

On macOS toolchains where the default `MacOSX27.0.sdk` hits a TAPI `arm64e.x1-macos` linker error, `render_session.sh` automatically passes `-isysroot /Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk` when present.
