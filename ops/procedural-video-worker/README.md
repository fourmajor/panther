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
- `Slice=panther.slice` in this **user** unit creates a user-scoped slice; it does not share the
  system `panther.slice` 3G limit used by the other Kiwi workers. The unit's own `MemoryMax=1.5G`
  still applies.

## Alerts

Alerts go to the site-outage ops webhook with `Authorization: Bearer <SITE_OUTAGE_WEBHOOK_KEY>`.

| Event | status | severity |
|---|---|---|
| Job failed, or the unit failed (`OnFailure=`) | `down` | `critical` |
| Waiting for an agy sign-in, or Gemini quota below the floor | `degraded` | `warning` |
| Recovery after a job failure: only when a later job succeeds | `up` | `info` |
| Recovery after a unit failure: the next tick that completes cleanly (an empty inbox counts) | `up` | `info` |
| Recovery after degraded: the sign-in/quota condition clears and a pass can proceed (a waiting job runs, or the inbox is empty and the preflight passes) | `up` | `info` |
| `alert --test` | `up` | `info`, `details.test: true` |

Payload: `{"source":"kiwi","check":"panther-video-worker","status":...,"severity":...,"summary":"one line","timestamp":ISO 8601 UTC,"details":{...}}`.
The spool keeps `alert-state.json`: a repeat of the same status is not sent, and recovery is sent
once, under the rules above; a failed job stays unrecovered through an empty inbox or a later
degraded spell until a later job succeeds. The webhook URL and key are never logged. If a post fails, the state is not advanced, so the
next tick tries again.

Credential file: `~/.local/share/panther-creds/site-outage-webhook.env`, owned by the worker's user,
directory mode 0700, file mode 0600, in env-file format:

```
SITE_OUTAGE_WEBHOOK_URL=https://...
SITE_OUTAGE_WEBHOOK_KEY=...
```

The units load it with `LoadCredential=site-outage-webhook.env:%h/.local/share/panther-creds/site-outage-webhook.env`,
and `agent.py` reads it from `$CREDENTIALS_DIRECTORY`. Run by hand, it falls back to
`$PANTHER_WEBHOOK_CREDENTIAL_FILE` or the path above. `WEBHOOK_URL`/`URL` and
`VALKYRIE_WEBHOOK_SECRET` are accepted as fallbacks for the URL and key names.

## Spool

```
~/panther-procedural-video/spool/inbox/<job>/    a session folder with brief.md (and portraits); oldest first
                                running/<job>/  claimed
                                done/<job>/     out/<output>.mp4, out/agent/*.jsonl, out/render.log
                                failed/<job>/   same logs
                                alert-state.json
```

A job that already has `out/agent/conversation.json` resumes that conversation in iterate mode
(put review notes in `out/review.md` and move it back to `inbox/`). Session folders are
game material: they stay on the host and with the session's other artifacts, never in this repository.

## Install (Ubuntu, systemd user units, linger on)

1. Node 20+, ffmpeg, python3, Google Chrome (the renderer's Puppeteer), then
   `npm ci` in `tools/procedural-video` of a clean checkout of merged main at
   `~/panther-procedural-video/repo`.
2. Install agy for the worker's user with the official installer (user-level, into `~/.local/bin`;
   verify the downloaded script's checksum against the value published on the download page before
   running it):
   ```
   curl -fsSL https://antigravity.google/cli/install.sh -o /tmp/agy-install.sh
   sha256sum /tmp/agy-install.sh
   bash /tmp/agy-install.sh
   ```
   Then sign in once with the owner's Google account: `agy login --no-browser` (open the printed URL,
   sign in, paste the code). The token stays in agy's own store under `~/.gemini/antigravity-cli/`;
   never copy it elsewhere. Check with `agy login --status` and `agy models | grep gemini-4-neon-medium`.
3. Create the credential file above (copy it from the host's root-owned site-outage env file with
   `sudo install -o "$USER" -g "$USER" -m 600 ...`, without printing it), and copy
   `procedural-video.env.example` to `~/.config/panther/procedural-video.env` with `%h` expanded.
4. Copy the three units to `~/.config/systemd/user/`, then
   `systemctl --user daemon-reload && systemctl --user enable --now panther-procedural-video.timer`.
5. Test alert (by hand, uses the fallback credential path):
   ```
   python3 ~/panther-procedural-video/repo/tools/procedural-video/tools/agent.py alert --test
   ```
   or through the unit's credential:
   `systemd-run --user --wait --pipe -p LoadCredential=site-outage-webhook.env:%h/.local/share/panther-creds/site-outage-webhook.env python3 ~/panther-procedural-video/repo/tools/procedural-video/tools/agent.py alert --test`.
   Exit 0 means the webhook accepted it.
6. Smoke: drop a tiny session with a one-shot brief in `inbox/` and watch
   `journalctl --user -u panther-procedural-video`.
