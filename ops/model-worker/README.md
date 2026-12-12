# 3D Model Worker (Kiwi)

Runs unattended character-model jobs on Kiwi using the official Google Antigravity CLI (`agy`) on
Gemini 4 Neon subscription quota (`gemini-4-neon-medium` by default), native `/usr/bin/blender`,
and the local Docker browser-QA image. Nothing here calls a paid model API.

- **Allowlist**: `AGENT_MODEL` must match `^gemini-4-neon-(low|medium|high|xhigh)$`. Anything else
  is refused before claiming work.
- **No paid API keys**: `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `GOOGLE_APPLICATION_CREDENTIALS`,
  `GOOGLE_CLOUD_PROJECT`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`,
  `XAI_API_KEY`, webhook/session credential vars, and all `AWS_*` / `DISCORD_*` variables are
  stripped from the `agy` child environment.
- **Quota floor and exit codes**: Before claiming a job and before every `agy` stage, the worker
  checks `agy login --status` and `agy usage` and enforces `AGENT_MIN_REMAINING` (default `25`%).
  At startup, missing sign-in exits `3` and low quota exits `4` (`SuccessExitStatus=3 4` in
  `panther-model.service`). Mid-job, either condition defers the job via `/model-jobs/defer`.
- **Stage cap**: `AGENT_TIMEOUT` defaults to `45m`. `agy` runs inside its `--sandbox`; native
  Blender executes separately with `--allow-unsandboxed-blender`.

## Kiwi install (systemd user units, user `stu`)

1. Ensure native `/usr/bin/blender`, Docker, and `agy` (`/usr/local/bin/agy`) are installed on Kiwi,
   and Panther CLI authentication is stored in `~/.local/share/panther/session.cred` (mode `0600`).
2. Sign in `agy` once over SSH as the worker user (`stu`):
   ```sh
   agy login --no-browser
   ```
   Open the printed URL in a browser, sign in with the owner's Google account, and **paste the code
   back into the SSH prompt within 5 minutes**. Verify with:
   ```sh
   agy login --status
   agy usage
   ```
   Keep the Antigravity "AI Credit Overages" setting on **Never** so the plan cannot spend credits.
3. Configure the worker environment (no secrets):
   ```sh
   install -d -m 700 ~/.config/panther
   cp ops/model-worker/model-worker.env.example ~/.config/panther/model-worker.env
   chmod 600 ~/.config/panther/model-worker.env
   ```
4. Stage the site-outage webhook credential at
   `~/.local/share/panther-creds/site-outage-webhook.env` (directory `0700`, file `0600`, never
   print its contents):
   ```env
   SITE_OUTAGE_WEBHOOK_URL=https://...
   SITE_OUTAGE_WEBHOOK_KEY=...
   ```
5. Stop any loaded Kiwi units before upgrading, then install from a clean checkout of merged `main`
   matching `origin/main` (keeping `/srv/panther/model-worker` or the default state directory):
   ```sh
   systemctl --user stop panther-playback.timer panther-model.timer panther-playback.service panther-model.service
   .venv/bin/python ops/kiwi-workers/install.py \
     --repo "$PWD" \
     --model-state /srv/panther/model-worker \
     --allow-unsandboxed-blender \
     --start
   ```
   This installs `panther-model.service`, `panther-model-alert.service`, and `panther-model.timer`
   under `~/.config/systemd/user/` and reloads systemd.

## Test and failure alerts

`panther-model.service` sets `OnFailure=panther-model-alert.service`, which runs
`panther model alert --unit-failure --work-dir <state>/jobs`. That sends a `down`/`critical`
payload (`check: "panther-model-worker"`) to the site-outage webhook and writes a marker file in
the jobs directory; the next successful worker tick sends one `up`/`info` recovery alert and
removes the marker.

Send a test alert (uses `~/.local/share/panther-creds/site-outage-webhook.env` by default, or
`$PANTHER_WEBHOOK_CREDENTIAL_FILE`):

```sh
/srv/panther/model-worker/releases/<sha>/venv/bin/panther model alert --test
```

Or verify through systemd's `LoadCredential` (use absolute paths with `systemd-run -p`):

```sh
systemd-run --user --wait --pipe \
  -p LoadCredential=site-outage-webhook.env:/home/stu/.local/share/panther-creds/site-outage-webhook.env \
  /srv/panther/model-worker/releases/<sha>/venv/bin/panther model alert --test
```

Exit `0` means the webhook accepted the test payload (`details.test: true`).
