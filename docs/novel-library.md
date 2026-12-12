# Private stories, books and reading editions

## Optional chapter artwork

`ChapterIllustrations` schema 1 is a separate private selection, not a manuscript amendment.
`GET/POST /novel-illustrations` uses the same publisher authorization, retained metadata table,
immutable revision history, exact-operation replay and conflict guards as books. The identity is
the completed chapter's exact 64-character job ID. It pins `chapterKey`, `status` (`draft` or
`approved`) and at most twelve distinct existing indexed image revisions. Each entry has exactly
`assetKey`, `placement` (`before-chapter` or `after-chapter`), nonempty `altText` (1–1000 characters)
and `caption` (0–1000 characters). The common envelope still includes `gameId`, `id`, `title`,
`synopsis`, `expectedRevision`, a stable 32-character `operationId` and `reason`.

Use `panther novels save-illustrations PRIVATE_MANIFEST.json`, then
`panther novels illustrations --game GAME --id CHAPTER_ID [--revision REVISION]` to inspect it.
An empty entry list explicitly removes current artwork without deleting earlier selections or
image bytes. Images must be finished, same-game PNG/JPEG/WebP/AVIF, at most 8 MiB each. Chapter
completion and source catalog observations are transaction guards. A selected image may be curated
reference art; association does not fabricate a derivation or change its generation metadata.

The reader fetches only the selected chapter's set and one bounded image-link batch, never an image
inventory scan. Artwork is labeled illustrative, responsive and optional. Draft art starts hidden;
an approved private selection starts visible. Readers can switch to text-only and inspect the
previous selection. Image errors offer fresh-access retries without hiding prose. Artwork stays
outside prose blocks, preserving paragraph reading progress, chapter text and manuscript downloads.
Inline placement, automatic generation, provider/model choice and spending are intentionally
not implemented or authorized by this capability. Source-pinned planning is a separate local
operation described below; it does not populate the reader or modify a selection.

### Planning chapter illustrations

`panther novels plan-illustrations --game GAME --id CHAPTER_ID --work-dir /private/path/plans`
plans optional art from an exact completed chapter. It works with existing and future chapter
editions without changing their bytes, workflow versions or approval state. Planning is an explicit
local command, not a new completion trigger or a changed in-flight editorial execution.

Panther downloads and verifies the immutable chapter, snapshots the game's persisted visual style
and pins current complete official artwork pairs by character. The planning specialist and a fresh
review specialist run via Antigravity CLI (`agy`) on Gemini 4 Neon subscription quota (Neon-only
allowlist, 25% quota floor, 45m stage cap, deferring when signed out or low on quota; sign in once
on the host with `agy login --no-browser` and paste the browser code within 5 minutes); inference
is hosted by Google while coordination and evidence stay on the host. Player/account rosters and
signed media URLs are excluded. No image bytes are sent by this text-and-metadata planning stage,
and its review must not claim visual inspection.

The schema-1 `ChapterIllustrationPlan` is saved locally with its exact input references, a sealed
input snapshot, subscription generation metadata and retained revisions/reviews. Each proposal
includes an exact manuscript excerpt, depicted character IDs, selected portrait references,
composition/lighting/palette, before/after-chapter placement, alt text, caption, continuity notes,
missing references and separately labeled creative staging. Up to six proposals are supported;
zero is valid when pictures would add little. Current references do not prove historical appearance.

Up to three planning/review rounds resolve routine choices without owner approval. Unresolved
quality concerns produce `accepted-with-notes`, never a falsely passed review. Structurally invalid
plans fail closed. Subscription failures retain private attempts without an API-key fallback.
Rerunning the same directory reuses a completed plan and its pinned snapshot; it does not quietly
adopt newer artwork/style or run more inference. For a deliberate new planning revision, use a new
private work directory and retain the old one.

Planning never uploads images, alters manuscript/illustration selections, chooses an image model,
or authorizes spend. Generated plates, visual inspection, sharing permissions, generation budget
and guarded reader selection remain later steps. A local plan is a new independent artifact; older
chapters and curated artwork retain their existing valid contracts, not a compatibility exception.

Deploy the CDK API/web changes after successful owned-runner browser verification. There are no
earlier `ChapterIllustrations` records to migrate: older chapters have no selection until explicitly
curated, not a fallback schema. Existing image contracts and generation/version/storage migrations
still apply to any selected image. Verify all games' existing catalog readiness before rollout.

Chapters remain immutable editorial assets. Organization is separate structured application data
in the retained on-demand catalog: `NarrativeStory` and `NarrativeBook`, schema 1. No new S3 paths,
manuscript edits, paid generation, public sharing or provisioned compute are needed.

A story has an explicit title and synopsis. A book belongs to an existing same-game story and has
title, synopsis, nullable authorship credit and selected cover, creative classification, private
`draft`/`approved` status, book order, ordered volumes and exact immutable chapter keys. A volume
has an ID, title and chapter order. Limits are ten volumes/forty chapters per book and ten explicitly
related finished assets. Covers must be indexed PNG/JPEG/WebP/AVIF under 8 MiB. Related media can
include existing illustrations, narration, documents and video, not workflow internals.
Missing art/credits stay null; do not invent them.

Classifications are `grounded-adaptation`, `creative-reimagining`, `playful-derivative` and
`unclassified`. A grounded adaptation is not automatically canon. `approved` means an explicit
private reading selection, not public publication, AI review acceptance or source canon. Chapter
review status, generation evidence and provenance stay independent. New chapter editions never
silently replace pinned book selections.

## Panther operations

Run `panther instructions` before organizing actual game data. Keep manifests outside Git.

- `panther novels stories --game GAME_ID` and `panther novels books --game GAME_ID` follow every
  bounded page. `--id ID` selects one record; `--revision REVISION` reads immutable earlier history.
- `panther novels save-story /private/path/story.json` and `save-book /private/path/book.json`
  submit complete envelopes. Keep identical `operationId` and bytes for uncertain-response retries.
  Changed requests need a new operation ID; conflicts require rereading the current revision.

Common envelope fields: `gameId`, `id`, `title`, `synopsis`, `expectedRevision`, `operationId`
(32 hexadecimal characters), and descriptive `reason`. Creation uses null `expectedRevision`;
edits use the exact current revision. Books also require `storyId`, `authorCredit`, `coverAssetKey`,
`classification`, `status`, integer `order`, `volumes` and `relatedAssetKeys`. Every volume is
`{ "id": "volume-one", "title": "Volume One", "chapterKeys": ["EXACT_ASSET_KEY"] }`.
No field derives facts, identity, chronology or approval from filenames or upload dates.

Authenticated `/novel-stories` and `/novel-books` GET/POST writes atomically retain immutable history
and an operation fingerprint with a compare-and-swap current pointer. Book commits guard observed
source-index revisions, exact DONE editorial outputs and the parent story revision. Old operation
retries return the current record plus that operation's actual committed revision, not a new edit.
History is accessible by exact revision; the web offers previous-book-revision links.
The separate organization Lambda cannot mutate S3, editorial jobs, workflows or spend.

## Reader

The library displays stories, covers/synopses/credits, volumes, classification, approval and revisions.
Source session editions remain separately accessible, explicitly not an approved book order. Book
URLs pin the organization revision; unavailable chapters are reported, never replaced. Chapter
details retain sessions, review notes, immutable source lineage and generation evidence outside prose.
Reading position is local to this browser/device, scoped to the signed-in account and game. It records
immutable chapter ID, paragraph and approximate paragraph-based percentage, not manuscript text or
a claim of cross-device synchronization. Resume is explicit; refresh never jumps unexpectedly.
Another account does not see the previous account's position. Blocked storage reports a warning
without preventing reading.

## Rollout

Deploy through CDK after inspecting private account/region diffs. Complete catalog-v3 all-game
dry-run/apply/verify/activation in `asset-browse-index.md` before declaring readiness. Existing
chapters receive the same observed summary contract. The new organization types have no earlier
records to migrate; an unorganized source edition is a valid current state, not a legacy exception.
Do not invent book membership, approval, cover or chronology to populate them. Create explicit
reading arrangements through guarded operations when actual context supports them. Verify deployed
source chapters, private draft/approved selections, history, covers, keyboard/mobile navigation and
reading position before closing #17. Generated in-book illustrations remain separate work (#52).
