# First-Principles Native C++20 Procedural Film Engine

A zero-dependency C++20 header-only engine (`engine.hpp`) for building procedural cinematic recaps directly in compiled machine code — no Chrome, no Puppeteer, no SwiftShader, no Three.js, ~20 MB RAM.

## Why native C++20 instead of Headless Chrome + SwiftShader?

- **40× lower memory:** ~20 MB vs. ~800–1200 MB for Chromium + SwiftShader (fits effortlessly inside Kiwi's 14 GiB / 1.5 GiB worker cap).
- **Direct raw `rgb24` pipe to `ffmpeg`:** zero JPEG/base64/CDP round-trip overhead, zero browser crashes.
- **Higher visual ceiling for stylized dark fantasy:** organic smooth-union SDF sculpting (`smin`/`smax`), soft penumbra shadows, ambient occlusion, raymarched volumetric light shafts & smoke, and a depth+normal Sobel graphic-novel ink-outline pass — avoiding the uncanny-valley trap of low-poly WebGL human meshes.
- **Sub-second 48 kHz stereo audio + Foley SFX:** pure-C++ orchestral synth (strings, brass, bells, war drums) plus dark-fantasy Foley (`sfxFire`, `sfxGrowl`, `sfxSteel`, `sfxWhisper`) and FDN hall reverb.

## Usage

Session films live outside this repository (e.g. `~/Library/Application Support/Panther/procedural-video/<session>/film.cpp`) and `#include "engine.hpp"`:

```sh
# macOS (Apple Silicon NEON)
clang++ -O3 -std=c++20 -march=native -ffast-math -pthread -I tools/procedural-video/native film.cpp -o film

# Linux / Kiwi (x86_64 AVX2, 12 threads)
g++ -O3 -std=c++20 -march=native -ffast-math -pthread -I tools/procedural-video/native film.cpp -o film
```

Stream raw RGB24 directly to `ffmpeg` with an ASS caption overlay and synthesized `score.wav`:

```sh
./film --audio out/score.wav
./film --render 1920 1080 30 | ffmpeg -y -f rawvideo -pix_fmt rgb24 -s 1920x1080 -r 30 -i pipe:0 \
  -i out/score.wav -vf "ass=out/captions.ass" \
  -c:v libx264 -preset medium -crf 18 -pix_fmt yuv420p -c:a aac -b:a 256k -shortest -movflags +faststart out/film.mp4
```
