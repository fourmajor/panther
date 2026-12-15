# Panther Editorial Worker (systemd user service)

Run `panther editorial worker` as a long-running Linux **user** systemd service on a home server,
while editorial writing remains with an external agent that answers file-based requests
(`grok-bot` inference handoff).

> **One worker at a time:** Run at most one editorial worker claiming jobs for your deployment.
> Running two workers against the same saved session or job queue can race on Cognito refresh
> token rotation and duplicate work. `install.py --start` refuses to start if another editorial
> worker already holds `worker.lock` for the same work directory.

## 1. Create the private environment file

Create `~/.config/panther-editorial-worker/worker.env` with mode `0600` (directory `0700`).
Use placeholder-style paths adapted to your host; never commit this file or any secret file.

```ini
# Session storage (headless Linux without an OS keyring):
# Choose either encrypted credential file or box-file store.
PANTHER_SESSION_CREDENTIAL_FILE=/home/YOUR_USER/.local/share/panther/editorial-session.cred
# PANTHER_SESSION_STORE=box-file

# Optional: allow ExecStartPre (session.py) to re-sign-in if the saved session expires.
# The password file must be a regular, non-symlink file owned by the user with mode 0600.
PANTHER_WORKER_USERNAME=WORKER_USERNAME
PANTHER_WORKER_PASSWORD_FILE=/home/YOUR_USER/.secrets/panther-worker.password

# Optional: game ID queried by stuck_check.py against /workflows?view=session-pipeline.
# Leave unset to skip the Panther last-seen age signal (journal loop detection still runs).
PANTHER_HEALTH_GAME_ID=GAME_ID

# Optional: path to a regular, non-symlink 0600 file containing a Discord webhook URL
# for stuck-worker and unit-failure alerts.
PANTHER_DISCORD_WEBHOOK_FILE=/home/YOUR_USER/.secrets/discord-webhook.url

# Optional: storyboard panel image generation during video-storyboards.
# PANTHER_STORYBOARD_PANEL_IMAGES=1
# PANTHER_RUNWARE_KEY_FILE=/home/YOUR_USER/.secrets/runware.key

# Optional: exit 75 (EX_TEMPFAIL) if idle API polling fails for this many monotonic seconds
# (default 900; 0 disables). systemd restarts the service after RestartSec=60.
PANTHER_WORKER_MAX_UNREACHABLE_SECONDS=900
```

Sign in once with the same session env var (or let `session.py` sign in on first start if
`PANTHER_WORKER_USERNAME` and `PANTHER_WORKER_PASSWORD_FILE` are configured).

## 2. Install and start

From a clean checkout of merged `main` matching `origin/main`:

```sh
git fetch origin main
git checkout main
git pull --ff-only origin main

# Preview the rendered units without changing anything:
python3 ops/editorial-worker/systemd/install.py --dry-run

# Install release under ~/.local/state/panther/editorial-worker/releases/<sha>,
# swap the `current` symlink, write user units, and start the worker + stuck timer:
python3 ops/editorial-worker/systemd/install.py --repo . --start

# Allow user services to keep running without an active login session:
sudo loginctl enable-linger "$USER"
```

Installed user units (`~/.config/systemd/user/`):
- `panther-editorial-worker.service`: long-running `panther editorial worker` with `ExecStartPre`
  session check (`session.py`), `Restart=on-failure`, `MemoryMax=1G`, and `OnFailure=panther-editorial-alert.service`.
- `panther-editorial-stuck.timer` / `panther-editorial-stuck.service`: runs `stuck_check.py --restart`
  every 5 minutes to detect stale heartbeats (with monotonic uptime + busy-stage guards) or
  sustained claim-refused journal loops, restarting at most once per 15 minutes and alerting once
  after 3 failed restarts.
- `panther-editorial-alert.service`: runs `stuck_check.py alert --unit-failure` when the worker unit
  fails or hits its start limit.

## 3. Upgrade

Fetch merged `main`, re-run the installer (without `--start` if the worker is already enabled),
then restart the worker service so it picks up the new `current` symlink:

```sh
git fetch origin main
git pull --ff-only origin main
python3 ops/editorial-worker/systemd/install.py --repo .
systemctl --user restart panther-editorial-worker.service
```

## 4. Retire

Disable and stop all four units without deleting releases, jobs, or logs:

```sh
python3 ops/editorial-worker/systemd/install.py --retire
```

## 5. Answering requests from a remote agent over SSH

The worker writes file-based requests under
`~/.local/state/panther/editorial-worker/jobs/agent-requests/`. A remote agent can list, fetch,
and answer requests over SSH without copying files manually:

```sh
PANTHER='$HOME/.local/state/panther/editorial-worker/current/venv/bin/panther'
WORK_DIR='$HOME/.local/state/panther/editorial-worker/jobs'

# 1. List pending requests (oldest first) and worker status as JSON:
ssh WORKER_HOST "$PANTHER editorial agent-requests --work-dir $WORK_DIR"

# 2. Fetch one request's prompt text, JSON schema, and optional image path in one call:
ssh WORKER_HOST "$PANTHER editorial agent-request --work-dir $WORK_DIR --request REQUEST_ID"

# 3. Validate and install an answer JSON object from stdin:
ssh WORKER_HOST "$PANTHER editorial agent-answer --work-dir $WORK_DIR --request REQUEST_ID --file -" < answer.json
```
