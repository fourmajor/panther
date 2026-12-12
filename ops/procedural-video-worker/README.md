# Procedural video worker (Kiwi)

Builds procedural recap sessions unattended: the official Antigravity CLI (`agy`) writes the
session code on Gemini 4 Neon (`gemini-4-neon-medium` by default) under the owner's own Antigravity
plan, then the plain-code renderer (`npm run render`) makes the MP4. It does not depend on any
bot or other computer. See `tools/procedural-video/tools/agent.py`.

- Only Gemini 4 Neon models are accepted (`AGENT_MODEL`); anything else is refused.
- API-key variables (Gemini, OpenRouter, OpenAI, Anthropic, xAI) and AWS credentials are stripped from the
  agent's environment, so inference can only bill the plan quota, never an API.
- Before each pass the worker checks `agy login --status` and `agy usage`; it waits
  (exit 4) when Gemini quota remaining is below `AGENT_MIN_REMAINING` (default 25 %). Keep the
  Antigravity "AI Credit Overages" setting on **Never** so the plan cannot spend credits.
- A sign-in problem leaves the job in the inbox and alerts the ops webhook once. Any other failure moves
  the job to `failed/` and alerts. A unit failure also alerts through `OnFailure=`.

## Spool

```
~/panther-procedural-video/spool/inbox/<job>/    a session folder with brief.md (and portraits); oldest first
                                running/<job>/  claimed
                                done/<job>/     out/<output>.mp4, out/agent/*.jsonl, out/render.log
                                failed/<job>/   same logs
```

A job that already has `out/agent/conversation.json` resumes that conversation in iterate mode
(put review notes in `out/review.md` and move it back to `inbox/`). Session folders are
game material: they stay on the host and with the session's other artifacts, never in this repository.

## Install (Ubuntu, systemd user units, linger on)

1. Node 20+, ffmpeg, python3, Google Chrome (the renderer's Puppeteer), then
   `npm ci` in `tools/procedural-video` of a clean checkout of merged main at
   `~/panther-procedural-video/repo`.
2. Install agy for the worker's user, then sign in once with the owner's Google account:
   `agy login --no-browser` (open the printed URL, sign in, paste the code). The token stays in agy's
   own store under `~/.gemini/antigravity-cli/`; never copy it elsewhere. Check with
   `agy login --status` and `agy models | grep gemini-4-neon-medium`.
3. Write the ops webhook URL to `~/.config/panther/alert-webhook` (mode 0600) and copy
   `procedural-video.env.example` to `~/.config/panther/procedural-video.env` with `%h` expanded.
4. Copy the three units to `~/.config/systemd/user/`, then
   `systemctl --user daemon-reload && systemctl --user enable --now panther-procedural-video.timer`.
5. Smoke: drop a tiny session with a one-shot brief in `inbox/` and watch
   `journalctl --user -u panther-procedural-video`.
