# Procedural video worker (Kiwi)

Builds procedural recap sessions unattended through a staged pipeline: the official Antigravity CLI (`agy`)
runs on Gemini 4 Neon (`gemini-4-neon-medium` by default via `AGENT_MODEL`, and `gemini-4-neon-xhigh` for
the final whole-video review via `AGENT_REVIEW_MODEL`) under the owner's own Antigravity plan, while
styleboards and video rendering (`npm run render`) stay plain code. It does not depend on any bot or other
computer. See `tools/procedural-video/tools/agent.py`.

- Only Gemini 4 Neon models are accepted (`AGENT_MODEL` and `AGENT_REVIEW_MODEL`); anything else is refused.
- API-key variables (Gemini, OpenRouter, OpenAI, Anthropic, xAI) and AWS credentials are stripped from the
  agent's environment, so inference can only bill the plan quota, never an API.
- Immediately before **every** `agy` call the worker checks `agy login --status` and `agy usage`; it waits
  (exit 4) when Gemini quota remaining is below `AGENT_MIN_REMAINING` (default 25 %) and leaves job state
  unchanged so the step retries on a later tick. Keep the Antigravity "AI Credit Overages" setting on
  **Never** so the plan cannot spend credits.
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

### Approval Alerts (Discord only)

When a job waits in `spool/awaiting-approval/<job>/` for a style-direction pick (`a|b|c`), the
worker sends a plain-text Discord alert containing the job ID and the exact `approve` command with
its `storyboardRevision` (no images attached, no game/session title). Approval alerts go to Discord
only and never call the site-outage webhook, keeping Valkyrie's outage state machine untouched.

- Sent once when a job enters `awaiting-approval/` (or if an unalerted job is already waiting), and
  re-reminded at most once every 24 hours while still waiting (or immediately if the revision changes).
- Tracked per job in `spool/approval-alerts.json`, separate from `alert-state.json`; entries are
  dropped once the job leaves `awaiting-approval/`. Failed posts are not recorded and retry next tick.
- If the Discord credential is missing or empty, the alert is skipped without failing the tick.
- Credential file: `~/.local/share/panther-creds/discord-webhook.url` (mode `0600`, containing a
  bare Discord webhook URL). Loaded via
  `LoadCredential=discord-webhook.url:%h/.local/share/panther-creds/discord-webhook.url` in
  `panther-procedural-video.service` (`$CREDENTIALS_DIRECTORY/discord-webhook.url`), with fallbacks
  `$PANTHER_DISCORD_WEBHOOK_FILE` and `~/.local/share/panther-creds/discord-webhook.url`. Never
  logged or passed into `agy`.

Staging the Discord credential on Kiwi (for Haley, assuming worker user `penelope`; never `cat` or
print the file):

```
sudo install -d -o penelope -g penelope -m 700 /home/penelope/.local/share/panther-creds
sudo install -o penelope -g penelope -m 600 /etc/unicorn-crew/secrets/discord-webhook.url /home/penelope/.local/share/panther-creds/discord-webhook.url
```

Then copy the updated `panther-procedural-video.service` to `/home/penelope/.config/systemd/user/`,
run `systemctl --user daemon-reload`, and verify with (note: `systemd-run -p` does not expand `%h`,
so pass absolute paths here; the unit files keep `%h`):

```
systemd-run --user --wait --pipe -p LoadCredential=discord-webhook.url:/home/penelope/.local/share/panther-creds/discord-webhook.url /usr/bin/python3 /home/penelope/panther-procedural-video/repo/tools/procedural-video/tools/agent.py alert --test-approval --spool /home/penelope/panther-procedural-video/spool
```
Exit 0 means Discord accepted the test message.

## Spool and Stages

```
~/panther-procedural-video/spool/inbox/<job>/             session folder with brief.md; oldest first
                                 running/<job>/           claimed for one step
                                 awaiting-approval/<job>/ styleboards rendered; waiting on owner approval
                                 done/<job>/              out/<output>.mp4, out/review/findings.json, out/state.json, logs
                                 failed/<job>/            failed or flagged jobs + logs
                                 alert-state.json
                                 approval-alerts.json
```

Each 5-minute timer tick claims the oldest job in `inbox/`, advances it by **one** stage (tracked in
`<job>/out/state.json`), and returns it to `inbox/` until it reaches `awaiting-approval/`, `done/`, or `failed/`:

1. **`plan`** (`agy`, `AGENT_MODEL`): writes `timeline.json`, `lines.json`, `voices.json`, and three style
   directions `style/directions/{a,b,c}.json` (no scene code yet).
2. **`directions`** (local three.js, no `agy`): renders `out/style/direction-{a,b,c}.png` and side-by-side
   `out/style/directions.png`, writes `out/approval-request.json` and `out/approval.md`, and moves the job to
   `spool/awaiting-approval/<job>/`.
3. **Approval gate**: inspect `out/approval.md` and `out/style/directions.png`, then approve an exact
   `timeline.json` SHA-256 revision or request changes:
   ```
   python3 ~/panther-procedural-video/repo/tools/procedural-video/tools/agent.py approve \
     --spool ~/panther-procedural-video/spool --job <job> --direction a|b|c --revision <sha256>

   python3 ~/panther-procedural-video/repo/tools/procedural-video/tools/agent.py approve \
     --spool ~/panther-procedural-video/spool --job <job> --changes "notes"
   ```
   Approving copies `style/directions/<id>.json` to `style.json`, writes `out/approval.json`, sets stage
   `shots`, and moves the job back to `inbox/`. Requesting `--changes` writes `out/review.md`, returns the
   job to `plan` (resuming the plan conversation), and moves it back to `inbox/`. Every later stage re-checks
   `out/approval.json` against the current `timeline.json` SHA-256 and bounces mismatches back to
   `awaiting-approval/`.
4. **`shots`**: builds one shot per tick in its own `agy` conversation using `style.json` tokens, renders
   only that shot, extracts timestamped stills into `out/check/<shot>/pass-<n>/`, runs the token linter, and
   runs a fresh visual self-check (`verdict.json`). Failed checks get up to 3 fix passes (`MAX_FIX_PASSES = 3`)
   resuming that shot's conversation. Failing after the 3rd fix pass marks the shot and job `flagged`, moves
   the job to `failed/`, and fires a `down` alert with `details.flaggedShot` and the top issue notes; flagged
   shots are never rendered or shipped.
5. **`render`**: runs `npm run render` once all shots pass.
6. **`review`** (`agy`, `AGENT_REVIEW_MODEL`, default `gemini-4-neon-xhigh`, fresh conversation): extracts
   timestamped stills of the final MP4 every 2 s and at shot boundaries into `out/review/stills/`, validates
   and keeps `out/review/findings.json` (plus `out/review/findings.md`), and moves the job to `done/`.

To iterate on a finished job, put review notes in `out/review.md` and move it from `done/` back to `inbox/`:
the worker resets every shot's `fixPasses` to `0` and runs fixes in each shot's existing conversation.
Session folders are game material: they stay on the host and with the session's other artifacts, never in
this repository.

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
   ```
   systemd-run --user --wait --pipe -p LoadCredential=site-outage-webhook.env:/home/penelope/.local/share/panther-creds/site-outage-webhook.env python3 ~/panther-procedural-video/repo/tools/procedural-video/tools/agent.py alert --test
   ```
   Note: `systemd-run -p` does not expand `%h`, so pass the absolute credential path here (the unit files keep `%h`).
   Exit 0 means the webhook accepted it.
6. Smoke: drop a tiny session with a one-shot brief in `inbox/` and watch
   `journalctl --user -u panther-procedural-video`.
