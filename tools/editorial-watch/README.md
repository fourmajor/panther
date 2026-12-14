# Panther Editorial Watch

A small Python 3 standard-library tool that runs from a Linux systemd user timer every 5 minutes.
It replaces a periodic Grok Bot polling routine by:

1. Detecting Panther editorial stages waiting for the Grok Bot writer and waking Grok Bot through a
   signed webhook.
2. Posting one Discord alert per stuck-writer or watcher-failure incident, plus one recovery message
   when the incident clears.

## What it does not duplicate

AWS-side workflow monitoring in [`docs/stall-alerts.md`](../../docs/stall-alerts.md) (the
`PantherStallAlerts` Lambda) already alerts on failed/timed-out Step Functions executions, failed
job records, stalled runs, silent workers, and orphaned records. This tool intentionally does not
duplicate those alerts.

## Data source and limitations

- **Why the Panther CLI:** The timer host has no AWS credentials and cannot see the worker host's
  local `jobs/` directory. Instead, this tool calls `panther editorial jobs` and
  `panther editorial jobs --job-id JOB_ID` using a read-only Panther CLI session. Because the
  editorial worker heartbeats every 60 s while running a stage or waiting for the writer, a task in
  status `RUNNING` with `leaseUntil > now` that persists past the grace period indicates work
  waiting for the writer. A task in status `QUEUED` with `notBefore > now` and `attempts > 0`
  indicates a stage the worker deferred after waiting without an answer.
- **Stage-level detection:** Detection is per `(jobId, stage, attempts)` rather than per individual
  request ID. When woken, the writer drains every pending request via `grok-bot.sh` until `pending`
  is empty.
- **Data hygiene:** CLI output is never printed to logs or alerts. Logs, Discord alerts, and wake
  payloads contain only job IDs (first 12 characters in human messages, full ID in the wake
  payload), stage names, counts, and durations—never game IDs, session IDs, raw keys, or titles.

## Configuration

Place runtime settings in `~/.config/panther-editorial-watch/watch.env` (see
[`watch.env.example`](watch.env.example)).

| Variable | Default | Purpose |
| --- | --- | --- |
| `WATCH_CONFIG_DIR` | `~/.config/panther-editorial-watch` | Base directory for secret/URL files. |
| `WATCH_STATE_FILE` | `~/.local/state/panther-editorial-watch/state.json` | Dedupe and incident state (dir `0700`, file `0600`, written atomically). |
| `WAKE_WEBHOOK_URL` | *(required for wake)* | HTTPS endpoint that receives signed `POST` wake payloads. |
| `WAKE_SECRET_FILE` | `<WATCH_CONFIG_DIR>/webhook-signing-secret` | File containing the HMAC-SHA256 signing secret (stripped). |
| `DISCORD_WEBHOOK_FILE` | `<WATCH_CONFIG_DIR>/discord-webhook.url` | File containing the bare Discord webhook URL. `$CREDENTIALS_DIRECTORY/discord-webhook.url` is checked first when present. |
| `PANTHER_BIN` | `panther` | Panther CLI binary name or path. |
| `WATCH_GRACE_SECONDS` | `180` | Seconds a live-leased `RUNNING` stage must persist before it counts as waiting. |
| `WATCH_REWAKE_SECONDS` | `7200` | Minimum seconds between repeat wakes for the same `(jobId, stage, attempts)`. |
| `WATCH_STUCK_SECONDS` | `21600` | Seconds since `firstSeen` before a woken stage opens a stuck Discord incident. |
| `WATCH_FAILURES_BEFORE_ALERT` | `3` | Consecutive failed ticks (`unit-failure`) before opening the watcher Discord incident. |
| `WATCH_JOBS_FIXTURE` | *(unset)* | Optional path to a JSON fixture `{"jobs":[...],"tasks":{"JOBID":[...]}}` replacing CLI calls (for tests and dry runs). |

Signed wake requests send compact sorted-key JSON with `User-Agent: panther-editorial-watch/1` and
`X-Panther-Signature: t=<unix_seconds>,v1=<hex_hmac_sha256(secret, "<t>.<raw_body>")>`.

## Install on a Linux user-timer host

1. Clone the repository under the watch directory:

   ```sh
   mkdir -p ~/panther-editorial-watch
   git clone https://github.com/fourmajor/panther.git ~/panther-editorial-watch/repo
   ```

2. Create the private config directory and files with owner-only permissions:

   ```sh
   mkdir -m 0700 -p ~/.config/panther-editorial-watch
   cp ~/panther-editorial-watch/repo/tools/editorial-watch/watch.env.example \
     ~/.config/panther-editorial-watch/watch.env
   chmod 0600 ~/.config/panther-editorial-watch/watch.env
   ```

   Edit `~/.config/panther-editorial-watch/watch.env` to set `WAKE_WEBHOOK_URL` and `PANTHER_BIN`.
   Then create `~/.config/panther-editorial-watch/webhook-signing-secret` and
   `~/.config/panther-editorial-watch/discord-webhook.url` (each `chmod 0600`).

3. Sign in with a read-only Panther account that is in the catalog-readers list (not a worker or
   publisher account) using the same session file path configured in the unit:

   ```sh
   PANTHER_SESSION_CREDENTIAL_FILE=~/.local/share/panther/session.cred \
     panther login --username READ_ONLY_ACCOUNT
   ```

4. Install and enable the systemd user units:

   ```sh
   mkdir -p ~/.config/systemd/user
   cp ~/panther-editorial-watch/repo/tools/editorial-watch/systemd/panther-editorial-watch.service \
      ~/panther-editorial-watch/repo/tools/editorial-watch/systemd/panther-editorial-watch.timer \
      ~/panther-editorial-watch/repo/tools/editorial-watch/systemd/panther-editorial-watch-failure.service \
      ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user enable --now panther-editorial-watch.timer
   ```

5. Enable lingering so user timers run without an active login session:

   ```sh
   sudo loginctl enable-linger "$USER"
   ```

## Commands

Invoke with `python3 tools/editorial-watch/editorial_watch.py <command>`:

- `run` *(default)*: Run one watch tick, update state, and print one summary line to stdout
  (`tick ok: active=... running=... waiting=... woke=... alerts=...`). Exits non-zero on any
  data-source, config, wake, or Discord error.
- `run --dry-run`: Read data and print planned wakes/alerts without sending HTTP requests or
  modifying state.
- `unit-failure`: Invoked by `panther-editorial-watch-failure.service` via `OnFailure=`. Increments
  `consecutiveFailures`, alerts once at `WATCH_FAILURES_BEFORE_ALERT`, and exits 0 even if Discord
  is unreachable.
- `test-wake`: Send one signed wake with `event: "editorial-watch-test"`, `jobId: "test"`,
  `stage: "test"` and print only the HTTP status code. Touches no state.
- `test-alert`: Post a `[TEST ONLY]` Discord alert followed after 2 seconds by a `[TEST ONLY]`
  recovery message. Touches no state.

## How to test

- **Offline dry run with a fixture:**

  ```sh
  WATCH_JOBS_FIXTURE=/path/to/fixture.json \
    python3 tools/editorial-watch/editorial_watch.py run --dry-run
  ```

- **Live read-only dry run:**

  ```sh
  PANTHER_SESSION_CREDENTIAL_FILE=~/.local/share/panther/session.cred \
    python3 tools/editorial-watch/editorial_watch.py run --dry-run
  ```

- **Verify webhook connectivity:**

  ```sh
  set -a; source ~/.config/panther-editorial-watch/watch.env; set +a
  python3 tools/editorial-watch/editorial_watch.py test-wake
  python3 tools/editorial-watch/editorial_watch.py test-alert
  ```

- **Check timer and logs:**

  ```sh
  systemctl --user status panther-editorial-watch.timer
  journalctl --user -u panther-editorial-watch -n 50
  ```

## Alert semantics

| Incident key | Opens when | Frequency | Recovers when |
| --- | --- | --- | --- |
| `stuck:<jobId>:<stage>:<attempts>` | A woken stage has waited `>= WATCH_STUCK_SECONDS` since `firstSeen`, **or** a previously woken stage is now deferred (`QUEUED` with `notBefore > now` and `attempts > 0`). | Once per incident (only marked sent after Discord returns 2xx). | The stage is `DONE`/gone/no longer waiting or deferred, or the job reaches a terminal status (`FAILED`, `READY_FOR_VIDEO_DISCUSSION`, `NOVEL_READY`). |
| `watcher` | `panther-editorial-watch.service` fails `WATCH_FAILURES_BEFORE_ALERT` times in a row (via `OnFailure=` -> `unit-failure`). | Once per outage (only marked sent after Discord returns 2xx). | The next clean `run` tick resets `consecutiveFailures` to 0 and posts one recovery message. |
