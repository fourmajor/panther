You are planning a procedural recap video session for the framework in this directory.
Session folder: {{SESSION}}

Read `README.md` first for the session contract (`timeline.json`, `lines.json`, `voices.json`, and the style token schema). Then read `{{SESSION}}/brief.md`.

Your job in this stage (plan only — NO scene code yet):
1. Write `{{SESSION}}/timeline.json` (the storyboard: title, subtitle, output, fps/width/height/letterbox, total_range, title_card, end_card, and shots with name/set/duration/min/transition/slug/camera/beats).
2. Write `{{SESSION}}/lines.json` (spoken lines mapped to shots with canonical text and target durations).
3. Write `{{SESSION}}/voices.json` (speaker voice presets and delivery notes).
4. Write THREE distinct style directions as complete style token JSON files:
   - `{{SESSION}}/style/directions/a.json`
   - `{{SESSION}}/style/directions/b.json`
   - `{{SESSION}}/style/directions/c.json`

Each style direction file MUST match this exact JSON schema:
```json
{
  "id": "a",
  "name": "Short Direction Title",
  "colors": {
    "background": "#rrggbb",
    "key": "#rrggbb",
    "fill": "#rrggbb",
    "rim": "#rrggbb",
    "fog": "#rrggbb",
    "accent": "#rrggbb",
    "text": "#rrggbb",
    "caption": "#rrggbb"
  },
  "fonts": {
    "title": "Georgia, serif",
    "caption": "Baskerville, Georgia, serif",
    "slug": "Optima, sans-serif"
  },
  "spacing": {
    "margin": 120,
    "captionBottom": 48,
    "titleTop": 380,
    "lineGap": 14
  },
  "timings": {
    "cutMin": 2.0,
    "dissolve": 0.9,
    "dip": 0.32,
    "captionFade": 0.25,
    "titleHold": 3.0
  },
  "grade": {
    "exposure": 1.0,
    "bloom": 0.55,
    "fogDensity": 0.04,
    "grain": 0.03,
    "vignette": 0.7
  }
}
```
Additional named palette colors may be added under `colors` (all `#rrggbb` hex). Fonts MUST use locally available families or CSS generic families only (never web fonts or URLs).

{{NOTES}}

Rules:
- Write only inside `{{SESSION}}`. Never edit `scene/`, `tools/`, `prompts/`, package files or anything else in the framework.
- Do NOT write `scene/index.js` or any 3D scene code in this stage; scene building begins only after a direction and storyboard revision are approved.
- Rendering stays deterministic: never introduce wall-clock time or `Math.random`.
- Do not use the network, API keys, paid services or image/video/music models. Voices are optional and are not your job.
- Do not run the full render; the worker renders styleboards and video after you finish.
- Finish with a short plain-text summary of the storyboard and the three style directions.
