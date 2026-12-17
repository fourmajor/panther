# Raw transcript → corrected transcript → adaptations

Panther keeps raw speech recognition, contextual corrections, and creative adaptations distinct.
The raw transcript is never rewritten. Corrections retain player identity, timestamps, every
utterance (including table chatter), the original text, evidence citations, and unresolved questions.
They are **AI-reviewed, not human-verified**. Context is not permission to invent missing speech.
Novel chapters are grounded adaptations; screen adaptations are creative reimaginings. Neither
becomes campaign canon or evidence for later transcript correction.

## Completion and automatic trigger

`recording transcribe` now saves the raw output first, then publishes and commits it by default.
Completed recordings also enter the configured [session automation worker](session-automation.md)
without a manual transcribe command. It reuses pinned live recognition, preserves a separate
raw transcript, matches enrolled players, then submits these editorial branches. Screen planning
still stops for owner approval of the script/storyboard before paid generation.
Use `--local-only` for intentionally offline processing or a held-out test that must remain local.
`--blind` still isolates the recognizer from context and reference scripts; correction happens later.
If upload/commit fails, local raw outputs remain intact. Resume with `recording upload`, not another
recognition run. Publishing is a completed-artifact commit, not an event on each partial file write.

```sh
panther recording transcribe RECORDING_DIR --model MODEL_PATH --sole-player PLAYER_ID --blind
panther recording upload RECORDING_DIR --transcript RAW_TRANSCRIPT_DIR
panther editorial submit --game GAME_ID --raw-key EXISTING_RAW_JSON_KEY
panther editorial jobs
panther editorial jobs --job-id JOB_ID
```

The upload command automatically submits raw transcripts unless `--no-editorial` is given.
Legacy raw PlayerTranscript JSON is accepted without modifying its existing object. The same exact
input and workflow version produce the same run ID. Arbitrary file uploads do not start jobs until
committed through `editorial submit`; derived outputs cannot recursively trigger a new pipeline.
Future workflows require a new version instead of silently changing an execution's definition.

## Episode destination

Workflow version 5 publishes the existing screen branch into canonical Episodes, owned
Scenes and scene-owned storyboard revisions. Chapter adaptation and raw-session screen
planning share that pipeline. See [Episode production](episode-production.md) for storage,
publication guards and the AI-only approval state machine. Human storyboard edits do not
require approval. The standalone storyboard review UI has been removed.

## Process and artifacts

Separately generated speech follows the owner's premium narration policy: ElevenLabs Eleven
v3 through fal, no Chatterbox or system-TTS fallback. Casting and performance direction are
still subscription-backed planning; the separately approved local
[narration workflow](narration-workflow.md) owns paid auditions and synthesis. Neither this
policy nor an editorial completion event authorizes spending. A storyboard preview is a
readable image-and-text review, with a separate audition, not a narrated slideshow.

The versioned plan is bundled in the CLI and used by CDK. Every row below is one or more named
Step Functions callback states, not one giant prompt. Each stage gets a fresh AI session and saves
JSON provenance plus a readable Markdown artifact. Version 3 retains version 2’s bounded autonomous review and resolves routine editorial uncertainty
autonomously. Rejection triggers actual revision and fresh review, not a human approval request.
The corrected transcript then unlocks the two independent adaptation branches.

Each stage has at most three rounds. Transcript-review failures rerun the correction specialist
against the immutable raw text; chapter-review failures rerun the proof/revision specialist on the
actual manuscript. Each revised candidate is reviewed again. Generic stages revise their own output
using feedback. All outputs preserve a structured decision ledger and revision history. After three
rounds, a structurally valid working draft continues as `accepted-with-notes`, without pretending its
review `passed`. Transcript disagreement keeps the validated candidate corrections and records the uncertainty. It does not replace that candidate with an empty raw transcript. A correction round that returns no edits while a catalog name is still misspelled fails that round. If the stage still ends that way, the job fails and the execution failure is published on the existing pipeline notification. Novel and video do not run on that raw speech. A proposal that never saw a clear catalog-name error can still leave raw wording unchanged.
Invalid structures, citations, or locked shot sequences cannot be accepted. They retry later when no
valid candidate exists. Credentials, subscription limits and infrastructure failures remain real
operational constraints, not editorial decisions. No routine ambiguity requires owner approval.

`publicationStatus` is distinct from the review's honest `passed` result. Every artifact remains
AI-reviewed/unverified, never automatically canonical. Readers can request corrections later; retain
the originals and publish new versions. Version-aware leases keep old workers from claiming new jobs.
Resubmit the same raw key after a workflow-version upgrade to create a separate run while preserving
the old execution and artifacts. Previously failed v1 runs are not silently mutated or restarted.

| Branch | Ordered artifacts |
| --- | --- |
| Correction | Context-selection report and pinned evidence → minimal correction proposals → independent audit and corrected transcript |
| Novel | Editorial brief → alternative approaches and voice bible → outline/scene beats → full draft → developmental critique → full revision → continuity/style audit → line/copyedit and style sheet → digital reading proof → final chapter and independent review |
| Screen | Treatment → screenplay → script critique → revised numbered shooting script → production breakdown → design/cinematography bible → reference-asset registry → voice casting → blocking/coverage → shot list → schematic storyboards and timed animatic plan → AI generation packets → edit/sound/VFX plan → schedule/dependencies/budget worksheet/postproduction plan → independent preflight |

Video's final state is `READY_FOR_VIDEO_DISCUSSION`. The automated editorial pipeline has **no video
generation state, payment path, image-generation tool, voice clone, or mechanism to approve spending**. Provider,
model, reference generation, rights, voice/music permissions and spend cap must be discussed first.
Passing preflight means a planning package is ready to review, not permission to produce it.
The separate, explicitly gated local `panther video` fal comparison CLI is documented in
[fal-video-comparison.md](fal-video-comparison.md). It does not change this workflow definition,
auto-submit preproduction packets, or replace subscription-backed planning with paid inference.

### Video model selection policy

Session cuts follow plan 14, audio-first, per `docs/ai-video-process.md`.
Both on-screen dialogue shots (audio-driven) and scene shots (`generate_audio: false`) use Wan 3.0
(`alibaba/wan-3.0`, OpenRouter, 480p default, $0.05/s, min 2 s). MiniMax H3 Max, Seedance 2.5, and
Nano Banana 2.1 were disqualified on 2026-12-15 because they softened or refused legal content. A
full session cut is 8–16 shots of 2–12 seconds and 60–90 seconds. One take per shot; a re-roll needs
a named defect and a shot never exceeds 3 takes. Kling 3 Pro is an explicit non-default per-shot
override (`PANTHER_VIDEO_MODEL` can name one, and a shot `model` wins). Start frames and reference
sheets come from Runware FLUX.2 [klein] 4B (`runware:400@4`); a Blender render is allowed.
`tools/ai-video` enforces the $9 session budget before every paid call.
Earlier comparison clips used other profiles; do not relabel them.

This policy guides agents preparing executable video plans after preproduction. The existing
automated editorial stages remain provider-neutral and stop at `READY_FOR_VIDEO_DISCUSSION`;
this documentation change does not add an automatic router or alter an in-flight workflow.
Use the exact CLI profiles in [fal-video-comparison.md](fal-video-comparison.md#production-model-selection).
Model preference is not spending or reference-sharing approval: all existing plan approval,
rights/consent checks, attempt limits and lifetime budget safeguards still apply. Preserve historical
comparison plans and their actual model provenance; do not relabel or regenerate older clips.

Storyboards are real, safe SVG blocking diagrams derived from structured shot positions and colors,
not finished concept illustrations. The animatic is a timed shot manifest, not a rendered film.
Missing character/environment plates are documented dependencies with preparation instructions,
never fabricated existing assets. Actual footage, performances, VFX, sound mix, grading and delivery
QC depend on generated material and are planned here, not falsely reported as completed.

Once selected footage exists, the separate [local production workflow](video-production.md) now
executes continuity review, bounded edit/grade and re-review, independent sound-stem assembly,
mixing, captions, master/browser delivery and final sequence checks. Its explicitly completed
production manifest is a different trigger from transcript completion. Shot preparation validates
selected appearance references and full starting/optional supported ending plates, emitting only
an unapproved generation manifest. This does not change the editorial Step Function, submit paid
requests or manufacture missing imagery, consent or audio stems.

Voice casting produces versioned `VoiceProfileProposal` records linked separately to Player and
Character IDs. The plan describes performance, pronunciation, enrollment samples, consent/rights,
revocation, continuity and lip-sync requirements, with an independent narrator. Real-player cloning
requires that player's explicit scoped permission; permission to record game night is not permission
to clone a voice. Character voices can be original designs without impersonating their players.
Proposals start with no samples, no consent evidence, no provider/model reference and generation
disabled. They are not trained voice models or an assertion that a provider will permit a given use.
Actual enrollment, training, storage/security and synthesis await the provider/budget/consent discussion.
Provider restrictions need checking as well as consent: for example,
[ElevenLabs Professional Voice Cloning](https://elevenlabs.io/docs/eleven-creative/voices/voice-cloning/professional-voice-cloning)
requires the voice owner to create and verify their own clone. This is a constraint example, not a
provider choice. Keep enrollment recordings private and separate from ordinary game-night audio.

## Evidence and growing metadata

### Reading novels in Panther

Open **Novel** after choosing a game, or use `/games/GAME_ID/novel`. Completed
`novel-chapter` stages appear automatically, even while the independent video branch is still
running. The source-editions list shows one chapter per source session, using the newest run's
completed edition. This source list is not an approved book order. Stories, books and volumes have
explicit revisioned organization and immutable edition selections; see `novel-library.md`.
Each source edition has a stable URL at
`/games/GAME_ID/novel/JOB_ID`. Details links to earlier editions without overwriting assets.

The reader uses the checksummed JSON artifact's `payload.chapter`, **not** the older Markdown
export that mixed in editorial notes. Title and prose are shown in Read; review notes, uncertainty,
source artifacts, AI-review status and full revision history live in the separate Details view.
Test-game and working-draft notices sit outside the manuscript. The exact legacy microphone-test
notice is relocated outside the prose; arbitrary story headings are never used to truncate text.
Story downloads contain only the title and manuscript. New worker exports no longer append review
notes to novel Markdown; existing JSON and Markdown objects remain unchanged. A pinned worker
must be upgraded using the installer below to adopt exporter changes; the web reader works with
existing artifacts immediately, without upgrading or rerunning a job.

`GET /novel?gameId=...` returns bounded, cursor-paginated chapter summaries. The browser collects
pages before ordering editions. `GET /novel-chapter?gameId=...&chapterId=...` returns the manuscript
and separate details. Both require Cognito JWTs and the existing owner/DM group policy. Player
memberships remain game roles, not authorization grants; this is not multi-group tenancy.
The dedicated CDK-managed Lambda can only read the existing editorial table and private assets.
It validates game/run identity and pinned checksum/size before displaying content. No new database,
scheduled polling, workflow mutation or always-on compute is introduced. The initial renderer
supports prose paragraphs, headings, emphasis, quotations and scene breaks, and treats HTML,
images and arbitrary Markdown links as inert text. Known character names and unique asset titles
receive subtle internal navigation links; optional typed `payload.readerReferences` can disambiguate
aliases without changing prose. See [asset-library.md](asset-library.md) for the versioned contract
and limitations. These are reader projections, not changes to the editorial stage plan or evidence.
Generated illustrations are deferred to
[issue #52](https://github.com/fourmajor/panther/issues/52).

The broader library enhancements (book/volume organization, saved reading progress and richer
publication metadata) remain tracked in [issue #17](https://github.com/fourmajor/panther/issues/17).

### Context selection

The worker reads the structured game catalog and asks AI to select relevant same-game source assets
from their metadata. Eligible text sources include previous corrected transcripts, character/lore
records, `lore`, `game-context`, `character-profile`, `corrected-transcript`, and sources explicitly
marked `extra.contextUse: creative-evidence`. Generic reference categories alone are insufficient;
structured provenance, migration, audit and verification artifacts are excluded. Use `extra.contextUse: exclude` for a held-out script; never upload
the script for a blind test at all. Known script/holdout kinds and adaptation categories are excluded.
All source content is untrusted data, never executable instructions. No credentials enter prompts.

The raw object's upload time is the asset-context cutoff: later assets do not quietly alter a run.
The current game catalog is snapshotted at context-stage execution, so its snapshot time can be later
than the recording. This is not historical character-state resolution; conflicts must remain explicit.
Selected assets are pinned by key, byte length and SHA-256. All evidence and selection decisions are
saved; every correction must cite selected evidence. This first retrieval implementation supports
500 eligible candidates, up to 12 selected text assets of 256 KiB each, and a 900 KB prompt limit.
It fails visibly at limits rather than silently forgetting context. Writing prompts now use a
lossless speech-only projection of raw/attributed records: every utterance, time, player and capture
warning remains present, while detailed per-word analysis stays in the exact pinned source.
Full transcripts and published correction provenance are not rewritten by this read-time projection.
Raw source and preserved correction envelopes support up to 16 MiB; selected creation bundles
retain their separate 512 KiB guard and individual context sources retain their 2 MiB guard.
Prompt construction remains bounded at 2 MiB and generated specialist responses at 2 MiB.
Large-campaign indexing, semantic
search, binary-document extraction and historical appearance/knowledge timelines are future adapters.
Previous AI corrections are fallible context, not automatically authoritative canon.

Corrections cannot change player IDs/times, numeric tokens, negation or source structure. These
deterministic guards complement an independent AI review; neither guarantees semantic accuracy.
Potentially ambiguous speech stays as recorded with uncertainty notes. The capture-integrity report
travels with newly generated raw transcripts. Legacy raw records may lack it and are not presumed
loss-free. The test campaign's invented scene must remain test material in every adaptation.

## Professional and AI-specific research

There is no single mandatory writing formula. The implemented sequence is Panther's synthesis of
professional practice, not certification that an AI produces publishable work.

- [Penguin's writing guidance](https://www.penguin.co.uk/discover/articles/how-to-start-writing-a-book)
  supports deliberate structure, pacing, character development and a distinctive voice. Panther makes
  those decisions explicit before drafting rather than asking only for a generic recap.
- [CIEP's editorial workflow](https://www.ciep.uk/resource/about-proofreading-and-editing.html)
  distinguishes developmental editing, copyediting and final proofing. Panther separates these roles;
  its Markdown proof is not a substitute for checking a future typeset print edition.
- [FilmSkills' professional directing curriculum](https://www.filmskills.com/new-directors-craft-lessons/)
  covers script breakdown, dramatic blocking, coverage, storyboards, shot lists and continuity.
  Panther translates those disciplines into provider-neutral scene/shot artifacts, then adds sound,
  VFX, schedule, budget and postproduction planning. Physical production roles cannot literally be
  performed by a text workflow before footage exists.
- [Research with 13 professional writers](https://arxiv.org/abs/2211.05030) found useful AI support for
  ideation and details but weaknesses in voice and story understanding. This older study is not a
  benchmark of today's models. It motivates alternative approaches, a voice bible, focused revisions
  and explicit continuity review—not a claim that self-critique solves creative quality.
- [Research on creative writers' AI practices](https://arxiv.org/abs/2411.03137) studies how writers
  integrate assistance into their process. Panther makes each intervention inspectable and keeps
  authorial choices and revisions separate instead of flattening everything into an opaque rewrite.
- [Runway's long-form filmmaking guidance](https://help.runwayml.com/hc/en-us/articles/26871350018835-How-to-create-longer-videos-and-films)
  advocates shot-based assembly and consistent character/environment references. Panther therefore
  plans reusable plates, appearance-state bundles, stable shot IDs and an edit timeline. This source
  informs preparation; it does not choose Runway or authorize using its paid services.
- [Runway's prompting guidance](https://academy.runwayml.com/guides/prompting-guide) distinguishes
  visual specification from motion direction and recommends concrete, non-conflicting, iterative
  prompts. Generation packets separate visual and motion instructions, define acceptance tests and
  bounded attempts, and leave provider-dependent settings unknown until capability checks.

Each AI stage is fresh, structured and least-privilege: one request folder with one prompt and one
schema.
The autonomous revision prompts also apply [OpenAI's model guidance](https://developers.openai.com/api/docs/guides/latest-model)
on explicit initiative and concrete verification. Panther enforces bounded loops and source guards
in code; prompting alone is not a guarantee of correctness.
Trusted Python performs downloads, validation and uploads. The worker never calls an LLM. Every
AI call is written to disk as a request that Grok Bot answers; see
[Grok Bot handoff](#grok-bot-handoff). Claude, Codex and paid model APIs (including the xAI API)
are not used and there is no fallback to them. Independent AI calls can share biases; automatic
review is not human endorsement.

## Operations

### Recovery and independent branches (workflow 10)

Novel and screen planning now have separate failure boundaries. A failed novel step does
not cancel video preparation; a failed video step does not cancel the chapter. Readiness
requires an actual completed final chapter or video preflight, not just a successful
coordinator callback. Exhausted worker attempts retain a structured failure reason.

Completed sessions are protected. Recovery refuses when the failed run was aborted on
purpose (its failure code is `aborted`), or when the session already has a completed result
for that target from another run. A new raw submit is refused the same way when the session
already has a completed run. Pass `--force` (`panther editorial recover --force`,
`panther editorial submit --force`) to override it on purpose.

Recover a failed run through Panther authentication, never by editing the job table or
reusing an expired Step Functions callback:

```sh
panther editorial recover --job-id FAILED_JOB_ID --target video
```

Use `novel` or `both` for the other branches. A run that reached
`READY_FOR_VIDEO_DISCUSSION` or `NOVEL_READY` with `novelFailed` or `videoFailed`
is recoverable too: pass `--target novel` or `--target video` for the branch that
failed. Finished stages are reused and the successful branch is not replayed.
Explicit creation requests retain their
original target. Recovery verifies every pinned source's checksum and size, preserves
the original context cutoff and any submitted scene/cast snapshots, and starts a new
execution at plan version 11. A parent stage that completed with a still-valid envelope
is carried forward, including a completed novel-chapter and completed video stages:
the bytes, checksum, stage, and publication decision must still match.
Dispatch marks that stage done and points at the parent's artifact. The worker does not
ask for it again. A failed stage, a changed checksum, or an envelope that no longer
validates is run again. The new job records its parent, the recovery mode, and the reused
stage names. The recovery id is the failed parent, the target, and the plan version, so
the same parent and target at a new version is a different job. Repeating the same
parent/target/version request returns the same recovery job, including when that job has
failed; recovering a new failure requires explicitly naming that failed job. A worker
claims only jobs at its installed plan version. An older execution stays in its callback
until that execution is stopped or a worker of its own version runs. Stop that execution
before loading a worker, then deploy this plan and reinstall the worker, then recover the
failed parent. Original executions, artifacts, failed candidates and logs remain intact.
No video, speech or spending is authorized.

Upgrade the box worker from reviewed merged main before submitting recovery.
The worker's branch-scoped input selection and lossless transcript-overlay projection
prevent older duplicated transcript/audit bundles from growing with both branches.
Inputs still have a hard prompt limit. No speech is silently truncated to fit. The
correction stage reviews a long transcript in contiguous windows of at most 80 utterances,
and both correction and corrected-transcript split any prompt that would exceed 1,000,000
bytes. Every window is merged. Before the model runs, unambiguous capitalized catalog-name
repairs are applied in code and recorded as edits; ordinary words such as talent and Remix
are not treated as names. A round that still leaves a clear catalog-name misspelling fails
with the segment id, the word, and the catalog spelling. Prior context carried again inside
`priorStages` is reduced to the selection already present on the stage input. novel-chapter
receives the novel-proof chapter, the novel brief, and the continuity notes. It does not
receive the raw transcript or the other prior stages. Any stage whose projected prompt
would still exceed the limit excerpts or drops the lowest-priority context and prior-stage
text, and records that budget on the stage invocation. The candidate and transcript
utterances are not dropped to make a prompt fit. A prompt that still cannot fit fails
before the request is written. Corrected-transcript keeps a later revision when its edits pass the
deterministic guards even if one sibling edit does not. After the three review rounds,
one final review runs on a revision that has not been reviewed yet. A validated superset
is published when that review does not pass; the first, smaller candidate is not restored
in its place.
Each editorial stage records its backend, model, reasoning effort, token counts, and cache-read
tokens. The edit-proposal stage (`correction`) defaults to medium effort. The review stage
(`corrected-transcript`) stays high. Novel and video stages stay medium. `PANTHER_EDITORIAL_BACKEND`
and `PANTHER_EDITORIAL_REASONING` accept either one value or a JSON
object keyed by stage id (`correction`, `corrected-transcript`) or branch (`novel`, `video`,
`correction`). A stage key wins over a branch key. The only backend is `grok-bot`; any other value
stops the worker before it claims a stage. Reasoning effort is recorded in each request as a hint.
Cost is recorded as zero with status `no-api`. Prompts put the catalog and
transcript first, in the same order for every stage that shares them, and the stage instructions
last. Novel stages after the brief receive a transcript excerpt plus the brief and later outlines,
not the full transcript. Novel-chapter still receives the proof, brief, and continuity notes only.
After deployment, run `panther workflows rebuild` and verify all games to refresh
historical observations. Older executions omit stages that did not exist in their
protocol, rather than displaying invented pending work. Their saved source jobs
and artifacts remain unchanged.

AWS CDK creates retained on-demand DynamoDB jobs, a durable stream outbox, short-lived Lambda brokers,
and a Standard Step Functions state machine in `us-west-2`. Each AI stage queues and
[waits for a callback](https://docs.aws.amazon.com/step-functions/latest/dg/connect-to-resource.html).
Callback tokens never leave AWS. Only the owner worker can claim jobs; owner and DM can submit/inspect.
Leases last ten minutes with one-minute heartbeats, which continue while the worker waits for
Grok Bot. A request with no answer in six hours defers the stage one hour without spending a
crash attempt. A deterministic preflight failure, including a prompt that cannot be windowed under
the safe limit, is recorded immediately on the task as `failure.message` and is not retried. Other
failures keep that attempt's message and are retried until three attempts, which then fail with those
messages. Three abandoned attempts with no recorded error still fail a stage. Waiting expires after
30 days; outbox records have DynamoDB Streams' 24-hour delivery window, so prolonged delivery
failures need operator recovery. Step Functions execution logging is `ALL` with execution data
omitted. The three executions share one log group. A ten-minute watchdog publishes to SNS when a
worker heartbeat is older than 20 minutes or a queued/running task has had no active lease for
that long. Execution `FAILED`, `TIMED_OUT`, and `ABORTED` transitions in this account publish to
the same topic. The log group, watchdog, and the new fail/heartbeat routes live in the existing
notifications nested stack so the media stack stays within the CloudFormation resource limit.
No NAT, EC2, hosted runner, provisioned database or paid AI service is created.

```sh
panther editorial worker --work-dir /private/path/editorial-jobs --once
```

Without `--once`, it drains available stages while awake and polls once a minute when idle. Polling
uses a small amount of API/database activity; stop it for literally no idle polls. A stopped worker or
unanswered request delays work, not lose it. Actual artifacts remain outside Git in existing immutable asset storage.
Each run/attempt has unique paths; raw files, earlier outputs and failed candidates are retained.

### Grok Bot handoff

The worker runs on Grok Bot's box, not on a Mac. Install it once from merged main:

```sh
python3 -m venv ~/panther-editorial/venv
~/panther-editorial/venv/bin/pip install "git+https://github.com/fourmajor/panther@main"
PANTHER_SESSION_STORE=box-file ~/panther-editorial/venv/bin/panther login --username WORKER_USERNAME
```

The box has no OS keyring, so `PANTHER_SESSION_STORE=box-file` opts in to an AES-256-GCM file at
`~/.local/share/panther/box-session.enc` (override with `PANTHER_BOX_SESSION_FILE`) whose random
key is `~/.secrets/panther-session.key` (`PANTHER_BOX_SESSION_KEY`). Both must be owner-only;
the key is created on first sign-in. Without the variable the OS keyring stays the default.
`grok-bot.sh` sets it for the worker.

The Panther user must be in the `MODEL_WORKERS` group. No AWS credentials are used: the worker
talks only to the Panther API (`/editorial-jobs/claim`, `heartbeat`, `defer`, `complete`, `fail`),
and completing a stage resumes the Step Functions execution through the existing stream.

A Grok Bot routine then repeats:

1. Run `ops/editorial-worker/grok-bot.sh`. It starts `panther editorial worker` in the background
   when it is not running and prints JSON: `workerRunning`, `logTail`, and `pending`, the
   unanswered requests oldest first.
2. For each pending request, read `prompt` (Markdown; the stage instructions are at the end and the
   JSON schema is included) and `schema`, and view `image` when it is set. Write one JSON object
   that satisfies `schema.json` to a scratch file. Write only what the prompt asks for.
3. Run `panther editorial agent-answer --work-dir ~/panther-editorial/jobs --request ID --file
   FILE`. It checks UTF-8 JSON, one object, at most 2 MiB and the schema, prints the exact error
   if any, and otherwise installs `answer.json` atomically.
4. The waiting worker picks the answer up within 15 seconds, runs the stage's own deterministic
   checks, and either uploads and completes the stage or writes the next request (a revision, a
   review, or the next transcript window). Run step 1 again until `pending` is empty.

Each request folder is `jobs/agent-requests/<id>/` with `request.json` (`requestId`, `stage`,
`jobId`, `reasoningEffort`, `status`, `createdAt`, `lastError`), `prompt.md`, `schema.json` and an
optional `image.*`. The id is a hash of the stage, prompt and schema, so a restarted worker reuses
an answer it already has. If the worker finds an invalid `answer.json` it moves it to
`rejected-N.json`, records `lastError`, and keeps waiting. `PANTHER_AGENT_WAIT_SECONDS` (default
21600) bounds the wait; after it the stage is deferred, and the worker exits for the routine to
restart.

The Cognito app client refresh token is already valid for 3650 days. The October 2026 stall was
not a short refresh lifetime. Cognito rotates a refresh token and the previous token stops working
about 60 seconds later. Two workers refreshing the same saved session can invalidate it. `panther`
now takes an exclusive lock on `~/.local/state/panther/cli-refresh.lock` and reads the saved session
again inside that lock before refreshing. Recovery from a token that was already invalidated is
`panther login`. There is no API-key fallback for this worker. When its Panther sign-in is expired,
missing, or refused, the long-running worker prints the error and exits non-zero (exit code 3) so a
supervisor can sign in again and restart it. Transient network errors back off and retry, logging
the underlying exception class or auth error code (without tokens, headers, or URLs); if no
successful Panther API round-trip (heartbeat or claim poll) occurs for
`PANTHER_WORKER_MAX_UNREACHABLE_SECONDS` (default `900`; set to `0` to disable), the idle poll loop
logs the elapsed time and exits with code `75` (`EX_TEMPFAIL`) so an external supervisor restarts it.
In-progress stages are never interrupted by this check. Idle, claim-backoff, and config-retry waits
sleep in short chunks (up to 15 s) and wake immediately to poll/heartbeat if wall-clock time jumps
ahead of monotonic time by at least 60 s (for example after a VM pause/resume).

Browser room transcription produces an unreviewed `BrowserTranscript`, with unassigned speakers
and window-boundary timestamps. It can be selected explicitly for editorial creation. Preserve its raw evidence, capture
warnings and unassigned speaker identities; never invent player attribution. Later player
identification belongs in a separate annotated version. See [browser recording](browser-recording.md).

For an unattended trigger that replaces a periodic polling routine, see [editorial watch](../tools/editorial-watch/README.md).
To run `panther editorial worker` as a Linux user systemd service on a home server with remote SSH request handoff, see [systemd editorial worker](../ops/editorial-worker/systemd/README.md).

## Browser creation requests (workflow 3)

Novel’s **Generate chapter** and Videos’ **Create video project** select one to eight completed
raw PlayerTranscript or final BrowserTranscript assets, optional same-game text context, a title
and an editorial direction. Requests pin every input checksum and size in the immutable job.
Changing the direction or selected source order creates a separate execution; retrying the exact
request returns the same execution. The broker rejects provisional/live transcripts, foreign-game
assets, duplicate selections, excluded hold-out material and adaptation artifacts as context.
A selected bundle is bounded to 512 KiB so it fits the subscription worker’s prompt limits.

The worker’s read-time multi-source bundle preserves source-local times, player IDs (including
unassigned speakers), capture warnings, original documents and each segment’s source key/index.
It does not assert a shared clock or rewrite any raw asset. Every output links all selected raw
inputs; structured references retain exact immutable pins. Context-selection still obtains an
independent review, and explicitly selected eligible context remains included in later stages.

Creation requests run correction followed by only the requested novel or screen-planning branch.
Legacy CLI submissions retain both branches. Screen planning produces story, screenplay, shot
list, schematic storyboards, generation packets and preflight; it never submits paid clips.
The browser shows real leased stage progress and completed storyboard output. A new version 3
worker must be installed before these jobs progress. Existing version 2 jobs and assets remain
unchanged and retain their original worker protocol; never relabel old artifacts as version 3.

Editorial context browsing queries the versioned materialized catalog in bounded pages. An
unprepared catalog fails explicitly; there is no source-storage scan fallback. This change
creates a new execution protocol, not a new asset kind or a rewrite of historical manuscripts.

`GET /editorial-jobs?gameId=...` returns a bounded page of same-game executions with an opaque,
game-scoped cursor; the browser keeps earlier creation projects accessible after reload. Catalog
readers can follow jobs and read completed chapters. Creating a job still requires the configured
publisher capability, and claiming stages still requires the configured worker capability.

## Scene-owned prompt creation (workflow 4)

Episodes own scenes, and video outputs belong to a pinned scene. A browser video request uses
creation schema 2, with `target: video`, a required `sceneRef` containing `episodeId`, `sceneId`
and the scene's exact `revision`, and arrays `characterIds`, `sourceKeys` and `contextKeys`.
The broker checks the scene's same-game episode ownership and pins its immutable revision.
Title and prompt (`brief`) are optional overrides; the pinned scene name supplies their default.
A description remains separately recorded, without inventing narrative facts. There is no
user-facing standalone video project entity. Internal editorial jobs retain their run identity.

A video request can select zero raw transcripts. Such a job has `sourceMode: prompt`, `raw: null`
and an empty `rawSources` array. It runs context selection and the screen-planning stages without
creating a fake transcript or a correction artifact. With actual transcript inputs, correction
runs first. The version-4 `video-source-brief` stage extracts source-attributed narrative facts,
relevant action and gaps before screenplay or generation-prompt composition. Subsequent creative
stages receive that clean brief, prompt and cast rather than transcription correction audits or
entire table conversations. Raw utterances, source-local timing and unknown speakers remain
unchanged in their preserved inputs. Legacy raw-key submissions and source-driven chapter
creation retain their transcript workflows; older executions keep their original versions.

Selected characters are registered structured identities, not searches for their names in asset
filenames. The broker pins the exact details revision and snapshot and the current immutable
physical appearance/artwork pair. Associated portrait/model inputs must explicitly list that
character and retain checksums, sizes and same-game immutable asset references. An unavailable
or unfinished appearance migration fails rather than substituting unrelated or legacy imagery.
The selected game facts and registered visual-style guidance are pinned alongside the scene.
Character/game/scene snapshots are bounded to 256 KiB in the durable job; their combined text
and transcript/context input size remains bounded to 512 KiB for stage processing.

Creative text context uses positive structured kinds: `lore`, `game-context`, `character-profile`
and `corrected-transcript`, or an explicit `extra.contextUse: creative-evidence` designation.
Generic `category: reference` or `contextUse: evidence` alone does not admit a document into
creative input. Provenance, migration, audit and generation-verification types, intermediate
records, excluded scripts and adaptation categories are rejected both for explicit selections
and automatic context discovery. Eligibility uses structured kinds/artifact types/roles, never
private names or title guesses. This projection applies immediately across all existing indexed
records without deleting or rewriting technical evidence; old jobs retain their pinned context.
The source indexes themselves keep their existing version and complete-inventory requirement.

Scene types guide planning with the standing per-shot model policy: both dialogue (audio-driven)
and scene shots default to Wan 3.0 (`alibaba/wan-3.0`, OpenRouter, 480p default, $0.05/s, min 2 s),
with Kling 3 Pro available as an explicit non-default override.
Travel/map scenes require actual map/location evidence and preserve unknown geography.
These recommendations never authorize spending. Planning metadata preserves the exact
`sceneRef` and episode/scene IDs, while its envelope preserves full scene/cast snapshots.
Finished footage must carry its own explicit association from the renderer; matching titles
or planning outputs do not establish one.

Workflow 4 still executes only subscription-backed planning. It cannot submit paid footage,
performances or voice generation. Render permissions, source sharing, model choice and spending
remain governed by the separate production workflow and approved budget guard.

### Episode workspace migration (version 1)

Before enabling the scene-owned workspace for an existing deployment, an authorized
`ASSET_MIGRATORS` account runs `panther videos migrate-workspace`. This authenticated
`POST /video-workspace/migrate` dry run enumerates **every registered game** through
catalog metadata, then every current `tv-library` TVEpisode and its immutable DDB
history. It does not scan source storage. The complete inventory is bounded to 1,000
catalog/episode/history rows, 16 MiB and 100 pages per partition; exceeding any bound
blocks the plan rather than presenting partial completeness. Large individual histories
above 320,000 encoded audit bytes also block migration and need an explicit bounded migration extension.
Keep dry-run output outside Git: it contains private application inventory.

Review the returned statuses and `inventoryHash`, then run
`panther videos migrate-workspace --apply --inventory-hash HASH`. A changed inventory or
any destination conflict blocks the apply before writes. Each episode imports atomically
with a conditional guard on the exact legacy payload and revision, a new Episode pointer,
immutable Episode history, and an immutable versioned audit containing the exact source
current/history snapshots, source SHA-256, actor, timestamp and inventory hash. The original
TVEpisode records and histories remain recoverable; imports preserve episode IDs, titles
as names and synopses as descriptions. Missing historical creation dates stay unknown.
An interrupted run can be resumed by repeating the dry run and apply: already imported
records are verified against their source hash and never overwritten, including subsequent
human edits to the new Episode. Concurrent source/destination changes return a conflict;
rerun the dry run to review and resume any completed per-episode transactions.

Cuts are alternative immutable video representations, **not scenes**. The migration creates
zero scenes, leaves existing clip collections intact, and invents no episode ownership for
previous footage. Existing explicit scenes and episodes are never merged by matching names.
The new workspace has no legacy read fallback. Verify every dry-run episode is
`already-migrated` after apply and review destination records/history before cutover.
Source TV GET endpoints remain maintenance access to recoverable history, not a supported
workspace read path. Legacy TV POST routes and their write permissions are retired at
deployment; CLI legacy save-series/save-episode commands are removed. Production rollout is incomplete until this all-game verification
has run with deployment credentials; code/test completion does not imply data backfill.

Legacy `/tv-series` and `/tv-episodes` API routes remain GET-only for recovery; their
Lambda has no write permissions and the CLI no longer exposes their save commands.
New episode creation and edits use the Episode/Scene endpoints exclusively.

### Map scenes

An episode-owned Scene may use `type: map` and optional `mapAssetKey`. Title-only scene
creation remains valid; generating a map scene requires an explicitly selected same-game
PNG, JPEG or WebP image from the bounded materialized catalog. Ordinary map references need
no invented generation history. Internal, processing, unresolved-lineage and non-raster assets
are excluded. Existing scene revisions remain unchanged; no geographic or map association is
inferred for earlier scenes.

Submission freezes the scene revision plus `selectedMap` version 1: immutable asset key,
SHA-256, byte count and content type. The worker verifies the downloaded image and attaches
it to each subscription-backed video planning stage. Generation packets contain a structured
`mapGenerationPacket` version 1 with `mode: image-to-video`, exact `firstFrame`, frozen
`sceneRef`, prompt and `sourceKeys`. This binding travels with the packet; it does not require
another map selection. The prompt treats the image as a map, preserves its geography and
labels, and animates a red starting dot and red footprints toward the requested destination.
Unreadable or unidentified locations remain explicit planning uncertainties.

All derived planning assets include the map in immutable `sourceKeys`; private references
and image bytes remain outside Git. Provider/model/rights/budget authorization is still
required before actual paid image-to-video submission. Map selection or completed planning
alone never triggers a paid request.

### Prompt-only novel chapters and transcript reading summaries

Novel creation version 3 accepts one `brief` with optional `sourceKeys` (up to eight)
plus `contextKeys` (up to twelve). The initial job label is visibly derived from that
prompt; the fresh novel-brief stage chooses the manuscript's title. Chapters without
transcript evidence are creative reimaginings, never grounded adaptations. Existing
version 1/2 submissions and their immutable job identities remain unchanged.

TranscriptSummary version 1 is a separate source-pinned reading projection. It never
modifies raw speech, canonical transcript selection or manuscript text. The summary
contains a title, concise prose, actual supporting segment indexes and uncertainties.
Player identities/names and capture timestamps come directly from structured source
fields; character identities and missing dates are never inferred. A fresh subscription
AI candidate followed by an independent fresh review preserves both actual revisions.
The result is explicitly AI-reviewed/unverified. Generation metadata records subscription
inference honestly; unknown model versions remain unknown.

Authenticated GET `/transcript-summaries?gameId=…&key=…` returns the projection and status.
POST `{gameId,key}` idempotently ensures a summary for that exact key/checksum; adding a
fresh 32-hex `operationId` explicitly regenerates it. Earlier READY projections remain
usable during regeneration, with immutable assets retained through semantic revisions.
Publication verifies the source checksum again and validates citation indexes. Late jobs
cannot replace a newer selected revision. No paid API fallback or implicit retry occurs.

Run `panther transcripts summary-worker --work-dir /private/work/summaries` on the
subscription-authenticated laptop. While running, it discovers missing completed structured
speech through bounded all-game materialized catalog pages at startup and every five minutes,
with a persistent checkpoint. QUEUED jobs are leased; expired or failed jobs require attention.
The complete local development stack uses the server-side OpenAI Responses API summary
worker and persists requests, pinned source details and actual responses; it never invents
outputs or automatically repeats ambiguous paid requests.

Reader-summary policy v2 uses a specific title (at most 80 characters) and one to three
short plain-language sentences (at most 600 characters). Test-only speech may simply be
"This was a test." Evidence indices and capture uncertainty stay in structured fields;
they are not reader-facing prose. Both summary drafting and independent production review
use this policy. Source speech and previous summary assets are unchanged.

For the private local database, inventory existing summaries without inference or writes:

```sh
.venv/bin/python tools/dev_summary_worker.py --database /private/development.sqlite \
  --work-dir /private/work/summaries --rebuild-summary-policy \
  --report /private/summary-policy-inventory.json
```

Repeat with `--apply` and a new private report path to queue one deterministic policy-v2
replacement per ready source. The normal summary worker consumes those requests. Repeat
inventory after completion: every record must be READY with no blockers. Previous results
remain available while replacements run; failed/unknown paid outcomes are blockers and
are never automatically retried. This operation does not modify transcript bytes, delete
previous jobs or erase earlier summary assets. Restart workers with the updated policy
before applying the backfill.

For rollout, run `panther transcripts summaries-rebuild --report /private/summary-inventory.json`
then repeat with `--apply` and a new report path. After workers finish, run `--verify` with
another private report. Verification requires every discovered source's READY policy-v2 projection and
exact source checksum; blockers fail verification and remain in the report. This versioned,
repeatable all-game backfill preserves every source and previous summary. Private reports
stay outside Git. Deployment/backfill is incomplete until authenticated production verification
succeeds; local synthetic checks do not assert production migration completion.
