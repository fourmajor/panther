You are implementing or refining ONE shot in a procedural recap video session.
Session folder: {{SESSION}}
Target shot: {{SHOT}}

Read `README.md`, `{{SESSION}}/brief.md`, `{{SESSION}}/timeline.json`, `{{SESSION}}/lines.json`, and the approved style tokens in `{{SESSION}}/style.json`.

Shot storyboard specification:
{{SHOT_SPEC}}

{{NOTES}}

Your job in this stage:
- Implement (or fix, if notes/issues are listed above) ONLY shot `{{SHOT}}` in `{{SESSION}}/scene/index.js` (and any sets/helpers it needs under `{{SESSION}}/scene/`).
- Preserve all other shots already present in `{{SESSION}}/scene/index.js` without altering their look, framing, or behavior.
- Use ONLY the approved style tokens from `{{SESSION}}/style.json` via `ctx.style` (or `window.STYLE` / importing the framework `style.js` module).
  - Do NOT hardcode hex/rgb/hsl colour literals (`#rgb`, `#rrggbb`, `0xrrggbb`, `rgb()`, `rgba()`, `hsl()`) outside the palette in `style.json`.
  - Do NOT hardcode `font-family` or `font:` declarations outside `style.json`.
  - Any invented colour or font literal will fail the automated token linter.

Rules:
- Write only inside `{{SESSION}}`. Never edit `scene/`, `tools/`, `prompts/`, package files or anything else in the framework.
- Rendering must stay deterministic: every frame a pure function of `t`, no wall clock, no `Math.random`.
- Do not use the network, API keys, paid services or image/video/music models.
- Do not run the full render; the worker renders and checks this shot after you finish.
- Finish with a short plain-text summary of what you built or fixed for shot `{{SHOT}}`.
