You are building a procedural recap video session for the framework in this directory.
Mode: {{MODE}}. Session folder: {{SESSION}}

Read README.md first: it defines the session contract (timeline.json, lines.json, voices.json,
scene/index.js, optional score.js) and the review loop. Then read {{SESSION}}/brief.md, which holds
the story, cast and any portraits for this session.

Rules:
- Write only inside {{SESSION}}. Never edit scene/, tools/, package files or anything else in the framework.
- Rendering must stay deterministic: every frame a pure function of t, no wall clock, no Math.random.
- Do not use the network, API keys, paid services or image/video/music models. Voices are optional and
  are not your job; without voice clips the timing step uses target durations.
- build mode: create every required session file from the brief. iterate mode: read
  {{SESSION}}/out/review.md if present and fix what it names, otherwise improve the weakest shots.
- Review your work: run "SESSION={{SESSION}} npm run stills" and inspect the contact sheet
  ({{SESSION}}/out/contact-sheet.png); for faces run the close-up review described in the README.
  Follow the face-pass count from defaults.json unless timeline.json overrides it. Stop early when a
  pass shows no visible improvement.
- Do not run the full render; the worker renders after you finish.
- Finish with a short plain-text summary of what you built or changed and what still looks weak.
