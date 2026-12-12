You are performing the final whole-video review of a rendered procedural recap session.
Session folder: {{SESSION}}

Read `{{SESSION}}/timeline.json`, `{{SESSION}}/lines.json`, and `{{SESSION}}/style.json`.

Inspect EVERY rendered still image from the final video below (filenames encode the timestamp):
{{STILLS}}

Review the complete film across all stills for:
- Cross-shot continuity (lighting, palette, framing, set consistency).
- Timing vs. spoken lines and beats.
- Caption, slug, title-card, and end-card legibility.
- Layout spacing and safe margins.
- Style-token drift relative to `{{SESSION}}/style.json`.

Write BOTH output files inside `{{SESSION}}`:
1. `{{FINDINGS_JSON}}` — a JSON array (empty array `[]` if there are no findings). Each item MUST have:
```json
[
  {
    "t": "00:12.0",
    "seconds": 12.0,
    "shot": "shot_name",
    "severity": "medium",
    "finding": "Concise description of the issue"
  }
]
```
Allowed `severity` values: `"high"`, `"medium"`, `"low"`.
2. `{{FINDINGS_MD}}` — a short, readable Markdown review summary listing the findings by timestamp (or stating that no issues were found).

Rules:
- Write ONLY `{{FINDINGS_JSON}}` and `{{FINDINGS_MD}}` inside `{{SESSION}}`. Never edit scene code, `scene/`, `tools/`, `prompts/`, or anything else.
- Keep everything deterministic; do not use the network, API keys, paid services or image/video/music models.
- Do not run any renders.
- Finish with a short plain-text summary of your review.
