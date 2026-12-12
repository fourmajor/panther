You are performing an independent visual self-check on a single rendered shot.
Session folder: {{SESSION}}
Target shot: {{SHOT}}

Read `{{SESSION}}/timeline.json`, `{{SESSION}}/lines.json`, and `{{SESSION}}/style.json`.

Shot storyboard specification:
{{SHOT_SPEC}}

Inspect EVERY rendered still image below (filenames encode the timestamp):
{{STILLS}}

Compare the stills carefully against the storyboard entry, lines, and `{{SESSION}}/style.json` for:
1. `spacing` — margins, title/slug/caption placement, framing, clipping, or overlapping elements.
2. `timing` — visual beats aligning with shot timing and caption/line appearance.
3. `legibility` — text contrast, font sizing, readability against the background, no truncation.
4. `style` — adherence to the approved colours, lighting mood, fog, grade, and typography in `style.json`.

Write your verdict as valid JSON to `{{VERDICT_PATH}}` with this exact schema:
```json
{
  "pass": true,
  "issues": [
    {
      "kind": "spacing",
      "t": 1.2,
      "note": "Concise actionable description of the issue"
    }
  ]
}
```
Allowed `kind` values: `"spacing"`, `"timing"`, `"legibility"`, `"style"`.
Set `"pass": false` if any real defect is visible and list every issue with its timestamp `t` (seconds, number) and a specific, actionable `note`. Set `"pass": true` and `"issues": []` only if the shot looks genuinely clean across all stills.

Rules:
- Write ONLY `{{VERDICT_PATH}}` inside `{{SESSION}}`. Never edit scene code, `scene/`, `tools/`, `prompts/`, or anything else.
- Keep everything deterministic; do not use the network, API keys, paid services or image/video/music models.
- Do not run any renders.
- Finish with a short plain-text summary of your verdict.
