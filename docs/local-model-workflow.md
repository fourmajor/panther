# Local, subscription-backed character models

AWS owns durable coordination, not inference. GitHub owns the generalized code, CDK, tests, and
modeling guidance. Private references, jobs, candidates, renders, and provenance never belong in Git.
This supersedes the paid-provider starting point in issue #35; full appearance timelines remain #37.

## Trigger and reference contract

Upload eight labeled PNG/JPEG/WebP views (up to 8 MiB each) through Panther. Use kind
`character-turnaround-view`; ordinary portraits, expression sheets, or unrelated images are not
automatically eligible. Prepare one private `character-turnaround` manifest and commit it with:

```sh
panther character show --game GAME_ID --character CHARACTER_ID
panther model references /private/path/turnaround.json
panther model jobs
panther model jobs --job-id JOB_ID
```

The manifest includes `kind`, `gameId`, `characterId`, `appearanceId`, `revisionId`,
`expectedRevision` (the exact 32-hex activation revision), and `views`. The eight view labels are
`front`, `front-right`, `right`, `back-right`, `back`, `back-left`, `left`, `front-left`.
Each maps to a distinct existing immutable Panther image key. The server checks type, size,
checksum, game, explicit character/appearance metadata, completeness, and current activation
revision before committing anything. Workflow v2 pins the exact appearance descriptor and
portrait/model/source selection; its job identity includes those immutable pins. Claims require
workerVersion=2, preventing an old worker from consuming the changed contract.

The completed-set commit is the event trigger: no separate generation command is needed.
Individual image uploads deliberately do not trigger partial builds. Updated images require a
new complete set revision; immutable old images may be reused. Do not silently switch a job's
inputs while it runs. An identical submission returns its original job rather than running twice.
This first release supports the current profile's appearance only (`original` for legacy profiles).
It does not infer in-story transformations or implement the full appearance-selection UI.

## Coordination

The API atomically writes an immutable input snapshot/job and advances the character's latest
reference pointer in a retained, on-demand DynamoDB table. Its stream is a durable outbox that
starts a named Step Functions **Standard** execution. Duplicate stream deliveries are harmless.
The state machine invokes a callback task that queues the work and waits up to 30 days; it does
not execute a polling loop, Lambda renderer, or AI API call. Callback tokens stay in AWS and
are never given to the laptop or included in public job responses/logs.

The owner/DM can register references and inspect jobs. Only the CDK-configured owner worker
(configured privately at deployment) can claim jobs. Workers use Panther authentication, 10-minute exclusive leases,
and one-minute heartbeats. A stopped machine can reclaim expired work; checkpoints stay on disk.
Usage-limit pauses defer a job for at least an hour and do not consume its crash retry allowance.
Three crashed attempts fail the job. A set expires after 30 days waiting/running; deliberately
register a new revision to restart expired/failed work. No automatic cloud compute fallback.

## Laptop worker

Requirements: native Blender, Google Antigravity CLI (`agy`) signed in to the owner's
subscription plan, a current Panther CLI sign-in, Docker, and a reviewed Panther checkout. Build
the credential-free browser QA image:

The image includes the editorial stage contract used while synthesizing the viewer's security
policy. Its build must successfully collect the viewer tests before it is installed or pinned;
missing runtime inputs must fail image preparation rather than consume a character job's retries.

```sh
bash ops/model-worker/build-qa.sh
panther model worker --repo /absolute/trusted/panther \
  --work-dir /absolute/private/panther-model-jobs --once --allow-unsandboxed-blender
```

Without `--once`, the worker polls every five minutes while awake. Run only one worker per work
directory; an OS lock enforces this. A macOS LaunchAgent can run `--once` at five-minute intervals
after user login. The installer below provides this. Keep it separate from the GitHub Actions runner. A stopped/asleep laptop is
expected; AWS waits. Do not mount personal directories, AWS/Antigravity credentials, or the Docker socket
into browser QA. Only the private candidate directory is mounted; its tests have networking disabled.
Keep QA screenshots private, never upload them to GitHub Actions artifacts.

Browser QA must validate embedded texture loading, not just the model-viewer `loaded` flag.
A GLB can load successfully with white surfaces after CSP blocks its embedded image blobs.
The viewer tests compare declared base-color textures with loaded materials, check CSP/texture
errors, and verify colored pixels using an embedded-image synthetic fixture. Desktop exercises
ImageBitmap fetch; mobile exercises the HTML image fallback. Both `connect-src` and `img-src`
need local `blob:` permission; script policy stays unchanged. Inspect the private candidate's
desktop/mobile screenshots before claiming visual readiness. Rebuild/reinstall the pinned QA
image after changing these tests or the hosting policy.

The native execution flag is an explicit authorization gate, not a default sandbox bypass.
`agy` runs in its `--sandbox` to write `build.py`; the separately authorized worker runs that
script in native Blender outside the sandbox. Generated scripts have the worker user's file access,
so run this only on trusted jobs under the owner's explicit authorization. Timeouts, a clean
environment, and dedicated work directories reduce mistakes but are not an OS security boundary.
Without that authorization the worker refuses to claim jobs. `agy` itself runs in its `--sandbox`.

The worker invokes `agy -p ... --model <model> --output-format stream-json --print-timeout 45m
--dangerously-skip-permissions --sandbox --add-dir <folder>` on the owner's Antigravity
subscription quota (never a paid API):

- **Model allowlist**: `AGENT_MODEL` defaults to `gemini-4-neon-medium` and is restricted by
  `^gemini-4-neon-(low|medium|high|xhigh)$`; any other model name is refused.
- **Environment stripping**: API keys (`GEMINI_API_KEY`, `GOOGLE_API_KEY`,
  `GOOGLE_APPLICATION_CREDENTIALS`, `GOOGLE_CLOUD_PROJECT`, `OPENAI_API_KEY`,
  `OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, `XAI_API_KEY`), webhook/session credential variables,
  and any `AWS_*` / `DISCORD_*` variables are stripped from the `agy` child environment while
  keeping `PATH`/`HOME` so `agy` finds its own sign-in.
- **Sign-in and quota floor**: Before startup claim and before every `agy` stage, the worker runs
  `agy login --status` and `agy usage` and enforces `AGENT_MIN_REMAINING` (default `25`% Gemini
  quota remaining). At startup, missing sign-in exits with code `3` and quota below the floor exits
  with code `4` (both configured as `SuccessExitStatus=3 4` in systemd). During a job, either
  condition defers the job via `/model-jobs/defer` with no paid fallback.
- **Stage cap**: `AGENT_TIMEOUT` defaults to `45m`, enforced by `--print-timeout` plus a short
  hard-kill grace window in the worker process group.
- **Alerts**: `panther model alert --unit-failure` (triggered via systemd `OnFailure=`) sends a
  `down`/`critical` alert to the site-outage webhook (`check: "panther-model-worker"`, Bearer auth
  from `$CREDENTIALS_DIRECTORY/site-outage-webhook.env` or
  `~/.local/share/panther-creds/site-outage-webhook.env`) and writes a recovery marker in the work
  directory. The next clean worker tick sends one `up`/`info` recovery alert and removes the
  marker. Use `panther model alert --test` to verify delivery without modifying recovery state.

Blender runs on this machine; Google performs Gemini 4 Neon inference remotely under the owner's
subscription. The CLI may need user reauthentication (`agy login --no-browser`) when that login
expires. Subscription capacity is shared with other work. No credit purchase, other provider, or
API-key fallback is authorized.

### Unattended Linux workers

On an Ubuntu host with systemd 259 or newer, set
`PANTHER_SESSION_CREDENTIAL_FILE` to an absolute path in a user-owned directory
with mode `0700`, such as `/home/stu/.local/share/panther/session.cred`. Run
`panther login` once with that environment variable set. Panther stores the
session in a systemd user-scoped, host-key-encrypted file with mode `0600`.
Workers using the same setting can read and atomically replace the encrypted
session when Cognito rotates its refresh token. A private file lock prevents
two workers from refreshing the same token concurrently. No GUI keyring unlock
is needed after boot. The normal OS keyring remains the default for interactive
CLI use when the variable is absent.

Back up the ciphertext, not a decrypted token. The host encryption key is not
portable, so a replacement host or rebuilt system requires a new Panther login.
Do not copy the encryption key into Git or a general backup. Keep the worker
environment variable in the user systemd units, and verify authentication
after each deployment and after any approved reboot.

### Install the macOS background worker

After merging, deploying, and verifying CLI authentication, use clean `main` matching fetched
`origin/main`. This creates a fixed source snapshot and non-editable virtual environment in
`~/Library/Application Support/Panther/model-worker/releases/<commit>`, builds its QA image,
and pins the image by immutable ID. Working-tree edits and later image-tag changes do not
change a running release. No AWS credentials are used by the installed worker.

```sh
.venv/bin/python ops/model-worker/install.py --repo "$PWD" --allow-unsandboxed-blender --start
```

Omit `--start` to prepare without activating. Its plist stays in the private state directory,
outside macOS LaunchAgents, so it cannot auto-start at a later login. The user-scoped service is
`place.panther.model-worker`; it processes at most one job every five minutes while logged in
and awake. Docker must be running and Panther/`agy` must be signed in. Missing prerequisites
fail before claiming work. Private logs and job checkpoints are under the state directory.
It neither wakes a sleeping computer nor runs an always-on cloud worker.

Inspect with `launchctl print gui/$(id -u)/place.panther.model-worker`. Stop with
`launchctl bootout gui/$(id -u)/place.panther.model-worker`; stopping during work lets its lease
expire for recovery. To upgrade, stop the old service, preserve its plist, and install reviewed
main again. The installer refuses to overwrite a differing service or incomplete release.
Old releases and logs are retained for explicit cleanup, not silently deleted.

On Kiwi, install both the playback and model workers with
`.venv/bin/python ops/kiwi-workers/install.py --repo "$PWD" --allow-unsandboxed-blender`.
The host is a 14 GiB household server, so the installer does not raise
`panther.slice` MemoryMax=3G, the per-worker MemoryMax=1.5G, or
OOMScoreAdjust=900. A tick waits when MemAvailable is below 1.5 GiB or the
other worker holds `~/.local/state/panther/workers.lock`. Stop the loaded units
before upgrading. If a unit file differs, move it aside; the installer will not
overwrite it. `--retire` disables the units and leaves every release, including
`32de295` and `2bb9136`, on disk.

## Candidate, checks, and publication

1. Download and checksum-verify the eight pinned references into a private job directory.
2. `agy` (Gemini 4 Neon) writes a native Blender build script using the saved lessons. The
   authorized worker executes it locally. It saves editable source, scripts,
   modeling notes, and a self-contained GLB. Each agent stage is limited to 45 minutes (`AGENT_TIMEOUT`).
   A durable script-hash checkpoint separates inference from native execution. After a native
   interruption the worker resumes that exact saved script, not a second inference request;
   changes to the script stop recovery rather than silently executing different code.
   Recovery also compares the original immutable job/reference/appearance pins before reusing
   any candidate. A bounded second candidate retains the first candidate and its critique.
3. Trusted code reopens the source with auto-execution disabled, fresh-imports the GLB, checks
   finite geometry/dimensions/embedded dependencies, enforces 200,000 triangles and 5 MiB, and
   renders the actual GLB from eight angles. Blender validation is limited to 15 minutes.
4. An isolated owned Docker environment runs the actual Panther viewer regression tests against
   this GLB at desktop/mobile sizes, including loading, rotation, reset, and failure fallback.
5. A separate subscription-backed `agy` (Gemini 4 Neon) visual review compares the references and
   inspection renders. At most two candidates are tried; failed quality leaves the old model current.
   Source/model bytes, the fresh-import report and all eight inspection renders are checksum
   pinned before review. A changed or missing evidence file blocks publication on recovery.
   Older two-file evidence checkpoints are archived locally and revalidated/reviewed under
   this complete evidence contract; they are not a permanent weaker publication path.
   A final rejected candidate completes the cloud job as failed without uploading candidate
   artwork or advancing semantic asset versions. Its source, renders and review remain in the
   private checkpoint directory for diagnosis. Keep this directory when cleaning temporary files.
6. Upload candidate files, inspection renders, evidence, and provenance through Panther. The broker
   verifies the evidence matches the candidate, locks reference advancement briefly, checks that
   this is still the latest job and the original activation revision, then publishes a new
   immutable artwork pair. It preserves the portrait, earlier selections, and source assets.

### Repair earlier model output metadata

Run `panther assets model-output-inputs --directory /private/path/model-inputs` to prepare
small private JSON input manifests from explicit recorded jobs across all games. Upload each
with `panther upload`, its paired metadata JSON, kind `model-provenance`, and the game/asset ID
in the generated `input-map.json`. The manifest keeps the full eight-reference lineage outside
S3's limited metadata headers. Verify existing objects after an interrupted upload rather than
overwriting them.

Run `panther assets model-output-plan --input-map /private/path/model-inputs/input-map.json
--output /private/path/model-output-v1.json` to checksum-verify those uploaded inputs and join
explicit output job IDs to the recorded immutable reference sets. Dry-run and
apply it with `panther assets migrate`, then prepare another plan to verify zero remaining changes.
This adds exact reference lineage and marks unpublished candidates and inspection evidence as
intermediate; it preserves bytes and existing version records. Missing job identities or reference
assets block the migration rather than being inferred from filenames. Retain private audit reports.
If a role correction changes an inspection image's physical folder, the metadata-only operation
must reject it. Split those exact-version moves into the reviewed temporary
[indexed relocation v1](asset-relocation-v1.md) rollout, preserving stable references and original
bytes. Verify every affected file and every game's index, retire former entries recoverably after
issued links expire, and remove the temporary capability. Do not exempt old renders or bypass
the Panther operation with S3 writes.

Before deploying the appearance cutover, inspect the complete model-job inventory through
Panther authentication and stop old workers. Unpinned nonterminal jobs are explicit rollout
blockers: do not guess their selected source, rewrite checksum pins, or silently process them
using today's artwork. Historical completed job documents retain actual generation provenance.

The quality judgment remains fallible. Successful rendering alone is not proof of likeness.
Input contradictions, structural failures, browser failures, or low visual quality stop publication.
No routine human approval gate is added. Profile conflicts produce a retained candidate, not an
automatic overwrite. Interrupted publication retries reconcile exact output keys before writing.

## Operations and cost

### Character animation playback

The character viewer discovers clips embedded in the selected immutable GLB. An explicitly
authored `Panther Idle` clip loops automatically while visible unless reduced motion is enabled.
Other embedded clips are opt-in, not assumed to be appropriate idle performances. Play/pause
keeps camera controls available; hidden pages and offscreen models pause without losing the
user's playback choice. Changing appearance/model resets that choice. Static models remain
static and are labeled as such; camera rotation is not character animation.

Creating an idle performance is separate Blender asset work: animate character parts or a rig,
inspect deformation/equipment attachment and the loop seam, preserve editable source and exact
input revisions, then export and verify the actual animated GLB. Publish a new asset version
and artwork pair through Panther. Viewer capability does not prove existing models are rigged
or animation-ready, and does not authorize a paid animation provider.

#### Local animation review gate

Start from the exact selected model and portrait downloaded through Panther with their checksums
and selection/profile revisions retained privately. Preserve the original GLB and make a separate
editable scene and delivery candidate. Do not silently replace geometry or promote a candidate
because it has an animation clip. Motion direction is an adaptation choice, not new character canon.

Review the fresh-imported exported GLB, not just the authored scene. Read its sampler input
accessor time bounds and map those seconds to the review scene's actual frame rate; do not assume
that every export begins at time zero. Comparing the authored frame numbers
after import can falsely report a seam mismatch. Configure the desired review frame rate **before**
import: the importer converts seconds to keyframe positions using the scene's frame rate. Changing
FPS afterward does not rescale those keys and can sample the wrong phase or endpoint. Check finite
evaluated (deformed) mesh positions,
actual moving vertices, start/end positional agreement and stationary body/equipment where intended.
An embedded clip with no evaluated movement is not a successful idle animation. Record the sampled
times and tolerance, and retain failed checks when correcting a test assumption.

Inspect at least front/three-quarter and profile renders at the rest and opposing motion extremes.
Check all face, ear, beard/hair and costume attachments, including small separate detail meshes;
skinning the main head does not bind those pieces automatically. Sampled positional equality is not
proof of a smooth velocity seam, natural performance or faithful anatomy. Inspect the loop in motion
before promoting it, and disclose any sampled-only coverage. Base-model quality and animation quality
are independent: preserve the current static official selection when either required gate fails.

Character-specific scripts, source files, renders, pins and review reports remain outside Git.
Unactivated local studies are not published assets or completed workflow coverage. Future generalized
worker integration must preserve these gates and immutable input pins, rather than blindly adding a
head-turn to every current model. This guidance does not change an in-flight job or authorize spending.

No EC2, NAT, provisioned database, hosted runner, or always-on inference service is introduced.
Costs are retained storage, API/queue activity, and state transitions. Laptop polling is usage,
not literally zero; stop the worker to eliminate idle polls. Step Functions waiting itself does
not add duration charges for Standard workflows. Retain referenced job/artwork history; do not
apply automatic asset expiry. Cloud resources are entirely CDK-managed in `us-west-2`.

Inspect job status through Panther, private worker logs/checkpoints for local failures, and AWS
deployment/stream health administratively. Stream records last 24 hours; persistent outbox
delivery failures require operator recovery, not blind creation of duplicate generation jobs.

Sources: [Step Functions callback tasks](https://docs.aws.amazon.com/step-functions/latest/dg/connect-to-resource.html),
[Step Functions pricing](https://aws.amazon.com/step-functions/pricing/).
