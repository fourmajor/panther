import React, { useId, useState, useEffect } from "react";
import { Pencil, Plus, ThumbsUp, ThumbsDown, Sparkles, Hammer } from "lucide-react";
import { Button } from "./components/ui/button.jsx";
import { Input } from "./components/ui/input.jsx";
import { Textarea } from "./components/ui/textarea.jsx";
import { Field, FieldGroup, FieldLabel } from "./components/ui/field.jsx";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "./components/ui/dialog.jsx";
import { useQuery, useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { Select, SelectTrigger, SelectValue, SelectContent, SelectItem } from "./components/ui/select.jsx";
import { GlassCard } from "./components/liquid-glass/glass-card.tsx";
import { GlassActionButton } from "./components/liquid-glass/glass-action-button.tsx";
import { GlassBadge } from "./components/liquid-glass/glass-badge.tsx";
import { PANTHER_CARD_OPTICS } from "./components/ui/glass-theme.js";

function hashHue(value) {
  const text = String(value || "");
  let hash = 2166136261;
  for (let i = 0; i < text.length; i += 1) {
    hash ^= text.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return (hash >>> 0) % 360;
}

function escapeRegExp(text) {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function characterDisplayName(id) {
  return String(id || "")
    .trim()
    .split(/[-_\s]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1).toLowerCase())
    .join(" ");
}

function truncateText(text, max) {
  const clean = String(text || "").replace(/\s+/g, " ").trim();
  return clean.length > max ? `${clean.slice(0, max - 1).trimEnd()}…` : clean;
}

export function ShotSketch({ shot, index, characters }) {
  const hue = hashHue(shot?.shotId || `shot-${index}`);
  const description = typeof shot?.description === "string" ? shot.description : "";
  const matched = [];
  const seen = new Set();
  for (const raw of Array.isArray(characters) ? characters : []) {
    const full = String(raw || "").trim();
    if (!full || seen.has(full.toLowerCase())) continue;
    const first = full.split(/\s+/)[0];
    const terms = first && first !== full ? [full, first] : [full];
    let earliest = -1;
    for (const term of terms) {
      const match = new RegExp(`\\b${escapeRegExp(term)}\\b`, "i").exec(description);
      if (match && (earliest < 0 || match.index < earliest)) earliest = match.index;
    }
    if (earliest >= 0) {
      seen.add(full.toLowerCase());
      matched.push({ name: full, pos: earliest });
    }
  }
  matched.sort((a, b) => a.pos - b.pos);
  const figures = matched.slice(0, 6);
  const duration =
    shot?.durationSeconds !== null && shot?.durationSeconds !== "" && Number.isFinite(Number(shot?.durationSeconds))
      ? `${shot.durationSeconds}s`
      : "";
  const header = duration ? `Shot ${index + 1} · ${duration}` : `Shot ${index + 1}`;
  const camera = truncateText(shot?.camera, 70);
  return (
    <svg viewBox="0 0 640 310" role="img" aria-label={`Sketch for shot ${index + 1}`} className="w-full rounded-xl border border-white/15">
      <rect width="640" height="310" fill={`hsl(${hue} 22% 18%)`} />
      <text x="20" y="28" fill="#ffffff" fontSize="14" fontWeight="600">
        {header}
      </text>
      {figures.map((figure, i) => {
        const x = figures.length === 1 ? 320 : Math.round(90 + ((550 - 90) * i) / (figures.length - 1));
        const y = 132 + (i % 2 === 0 ? 0 : 12);
        return (
          <g key={figure.name}>
            <circle cx={x} cy={y} r="12" fill="none" stroke="#ffffff" strokeWidth="4" />
            <path
              d={`M ${x} ${y + 12} v 38 m -15 -20 h 30 M ${x} ${y + 50} l -14 32 M ${x} ${y + 50} l 14 32`}
              fill="none"
              stroke="#ffffff"
              strokeWidth="4"
              strokeLinecap="round"
            />
            <text x={x} y={y + 102} textAnchor="middle" fill="#ffffff" fontSize="12">
              {figure.name}
            </text>
          </g>
        );
      })}
      {camera && (
        <text x="20" y="290" fill="#cbd5e1" fontSize="12">
          {camera}
        </text>
      )}
    </svg>
  );
}

export function SceneStoryboard({ scene, scope, initialError = "", onSave, onLoadFrames, onOpenFrame, onLoadTakes, onLoadVideo, onGenerateShot, onLoadJobs, onAssemble }) {
  const board = scene.storyboard;
  const characters = (scene.generationInputs?.characterIds || []).map(characterDisplayName).filter(Boolean);
  const keys = (board?.shots || []).map((shot) => shot.frameKey).filter(Boolean);
  const frames = useQuery({
    queryKey: ["storyboard-frames", scope, scene.gameId, keys],
    queryFn: () => onLoadFrames(keys),
    enabled: keys.length > 0,
    staleTime: 240000,
    retry: 1,
  });
  const [editing, setEditing] = useState(false),
    [draft, setDraft] = useState([]),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(initialError);
  const prefix = useId();
  const cache = useQueryClient();
  const jobs = useQuery({
    queryKey: ["storyboard-jobs", scope, scene.gameId, scene.episodeId, scene.id],
    queryFn: onLoadJobs,
    enabled: Boolean(onLoadJobs),
    staleTime: 10000,
    refetchInterval: (query) =>
      query.state.data?.jobs?.some((job) => ["QUEUED", "COMPOSING", "RUNNING", "SUBMITTED", "IN_QUEUE", "IN_PROGRESS"].includes(job.status)) ? 3000 : false,
  });
  const previousRequest = jobs.data?.jobs?.[0];
  const previousFailure =
    previousRequest && !previousRequest.storyboardShotRef && ["FAILED", "UNKNOWN"].includes(previousRequest.status) ? previousRequest : null;
  const completed = (jobs.data?.jobs || [])
    .filter((job) => job.status === "DONE")
    .map((job) => job.jobId)
    .join(",");
  useEffect(() => {
    if (completed) void cache.invalidateQueries({ queryKey: ["storyboard-takes", scope, scene.gameId, scene.episodeId, scene.id] });
  }, [completed, cache, scope, scene.gameId, scene.episodeId, scene.id]);
  const takes = useInfiniteQuery({
    queryKey: ["storyboard-takes", scope, scene.gameId, scene.episodeId, scene.id],
    initialPageParam: null,
    queryFn: ({ pageParam }) => onLoadTakes(pageParam),
    getNextPageParam: (page) => page.cursor || undefined,
    enabled: Boolean(onLoadTakes),
    staleTime: 10000,
  });
  const assets = (takes.data?.pages || [])
    .flatMap((page) => page.assets || [])
    .filter(
      (asset) =>
        asset.metadata?.extra?.sceneRef?.episodeId === scene.episodeId &&
        asset.metadata?.extra?.sceneRef?.sceneId === scene.id &&
        !asset.metadata?.extra?.sceneAssembly,
    );
  const selectedKeys = Object.values(scene.shotTakes || {}).map((take) => take.assetKey);
  const videos = useQuery({
    queryKey: ["storyboard-videos", scope, selectedKeys],
    queryFn: async () => Object.fromEntries(await Promise.all(selectedKeys.map(async (key) => [key, await onLoadVideo(key)]))),
    enabled: Boolean(onLoadVideo) && selectedKeys.length > 0,
    staleTime: 240000,
  });
  const needsReview = board?.origin === "ai" && (!board.decision || board.decision.revision !== board.revision || board.decision.action !== "approved");
  const edit = () => {
    setError("");
    setDraft(
      structuredClone(
        board?.shots || [{ shotId: "shot-" + crypto.randomUUID().slice(0, 8), description: "", camera: "", durationSeconds: 8, frameKey: null, narration: "" }],
      ),
    );
    setEditing(true);
  };
  const save = async (body) => {
    setBusy(true);
    setError("");
    try {
      await onSave(body);
      setEditing(false);
    } catch (cause) {
      setError(cause.message || "The storyboard could not be saved.");
      throw cause;
    } finally {
      setBusy(false);
    }
  };
  const field = (index, key, value) => setDraft((items) => items.map((shot, i) => (i === index ? { ...shot, [key]: value } : shot)));
  const generate = async (shot) => {
    setBusy(true);
    setError("");
    try {
      await onGenerateShot(shot);
      await cache.invalidateQueries({ queryKey: ["storyboard-jobs", scope, scene.gameId, scene.episodeId, scene.id] });
    } catch (cause) {
      setError(cause.message);
    } finally {
      setBusy(false);
    }
  };
  const assemble = async () => {
    setBusy(true);
    setError("");
    try {
      await onAssemble();
    } catch (cause) {
      setError(cause.message);
      throw cause;
    } finally {
      setBusy(false);
    }
  };
  return (
    <section aria-label="Scene storyboard" className="flex flex-col gap-4 border-t border-white/10 pt-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h4 className="text-base font-semibold">Storyboard</h4>
        <div role="group" aria-label="Storyboard actions" className="flex flex-wrap items-center gap-2">
          {needsReview && (
            <span className="text-sm text-muted-foreground">{board.decision?.action === "changes-requested" ? "Changes requested" : "Needs approval"}</span>
          )}
          <Button variant="outline" className="ui-action-button" onClick={edit} disabled={busy}>
            <Pencil /> {board ? "Edit" : "Create storyboard"}
          </Button>
          {onAssemble && board && (
            <GlassActionButton
              material="tinted"
              size="sm"
              className="bg-[#e6b75c] text-[#1c1406]"
              icon={<Hammer size={14} />}
              pendingLabel="Assembling"
              successLabel="Assembled"
              resetAfter={2500}
              disabled={busy || needsReview || board.shots.some((shot) => !scene.shotTakes?.[shot.shotId])}
              onAction={assemble}
            >
              Assemble
            </GlassActionButton>
          )}
          {needsReview && (
            <>
              <Button variant="outline" size="sm" disabled={busy} onClick={() => void save({ storyboardDecision: { revision: board.revision, action: "changes-requested" } })}>
                <ThumbsDown />
                Request changes
              </Button>
              <GlassActionButton
                material="tinted"
                size="sm"
                className="bg-[#e6b75c] text-[#1c1406]"
                icon={<ThumbsUp size={14} />}
                pendingLabel="Approving"
                successLabel="Approved"
                resetKey={board.revision}
                disabled={busy}
                onAction={() => save({ storyboardDecision: { revision: board.revision, action: "approved" } })}
              >
                Approve
              </GlassActionButton>
            </>
          )}
        </div>
      </div>
      {!editing && error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {previousFailure && (
        <p role="status" className="text-sm text-muted-foreground">
          Previous scene generation: {previousFailure.message || "No take was produced."}
        </p>
      )}
      {board && (
        <ol className="grid items-start gap-4 sm:grid-cols-2">
          {board.shots.map((shot, index) => {
            const take = scene.shotTakes?.[shot.shotId];
            const job = (jobs.data?.jobs || []).find((job) => job.storyboardShotRef?.revision === board.revision && job.storyboardShotRef?.shotId === shot.shotId);
            const generating = job && ["QUEUED", "COMPOSING", "RUNNING", "SUBMITTED", "IN_QUEUE", "IN_PROGRESS"].includes(job.status);
            const candidates = assets.filter((asset) => {
              const pin = asset.metadata.extra.storyboardShotRef;
              return pin ? pin.revision === board.revision && pin.shotId === shot.shotId : board.shots.length === 1;
            });
            return (
              <li key={shot.shotId} className="min-w-0">
                <GlassCard tint={0.54} blur={5} optics={PANTHER_CARD_OPTICS} className="flex min-w-0 flex-col gap-2.5 rounded-[22px] p-4">
                  {shot.frameKey ? (
                    <button
                      type="button"
                      className="aspect-video w-full overflow-hidden rounded-xl border border-white/15 transition-colors hover:border-primary focus-visible:outline-2 focus-visible:outline-ring"
                      aria-label={`Open storyboard frame for shot ${index + 1}`}
                      onClick={() => onOpenFrame(shot.frameKey)}
                    >
                      {frames.data?.images?.[shot.frameKey]?.url ? (
                        <img className="h-full w-full object-contain" src={frames.data.images[shot.frameKey].url} alt={shot.description} />
                      ) : (
                        <span className="text-sm text-muted-foreground">{frames.isPending ? "Loading frame…" : "Open frame"}</span>
                      )}
                    </button>
                  ) : (
                    <ShotSketch shot={shot} index={index} characters={characters} />
                  )}
                  <div className="flex items-center justify-between gap-2">
                    <p className="text-sm font-medium">
                      Shot {index + 1} · {shot.durationSeconds}s
                    </p>
                    {generating && <GlassBadge className="w-22 bg-[#e6b75c] text-[#1c1406]">Generating</GlassBadge>}
                  </div>
                  <p>{shot.description}</p>
                  {shot.camera && <p className="text-sm text-muted-foreground">{shot.camera}</p>}
                  {shot.narration && <p className="text-sm">{shot.narration}</p>}
                  {take && (
                    <video
                      className="aspect-video w-full rounded-xl"
                      controls
                      playsInline
                      preload="metadata"
                      aria-label={`Shot ${index + 1} video`}
                      src={videos.data?.[take.assetKey]?.url}
                      onLoadedMetadata={(event) => {
                        event.currentTarget.currentTime = take.startSeconds;
                      }}
                      onPlay={(event) => {
                        const video = event.currentTarget;
                        if (video.currentTime < take.startSeconds || video.currentTime >= take.startSeconds + take.durationSeconds)
                          video.currentTime = take.startSeconds;
                      }}
                      onTimeUpdate={(event) => {
                        const video = event.currentTarget;
                        if (video.currentTime >= take.startSeconds + take.durationSeconds) {
                          video.pause();
                          video.currentTime = take.startSeconds;
                        }
                      }}
                    />
                  )}
                  {onLoadTakes && (take || candidates.length > 0) && (
                    <Select
                      value={take?.assetKey || "none"}
                      disabled={busy}
                      onValueChange={(key) =>
                        void save({ shotSelection: { storyboardRevision: board.revision, shotId: shot.shotId, assetKey: key === "none" ? null : key, startSeconds: 0 } })
                      }
                    >
                      <SelectTrigger aria-label={`Take for shot ${index + 1}`}>
                        <SelectValue placeholder="Choose a take" />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="none">No selected take</SelectItem>
                        {candidates.map((asset, i) => {
                          const duration = Number(asset.metadata.extra.mediaProbe?.format?.duration) || 0;
                          return (
                            <SelectItem key={asset.key} value={asset.key} disabled={!Number.isFinite(duration) || duration <= 0 || duration + 0.001 < shot.durationSeconds * 0.8}>
                              Take {i + 1} · {Number.isFinite(duration) && duration > 0 ? `${Number(duration.toFixed(3))}s` : "unverified duration"}
                              {duration + 0.001 < shot.durationSeconds * 0.8 ? ` — needs ${shot.durationSeconds}s` : ""}
                            </SelectItem>
                          );
                        })}
                      </SelectContent>
                    </Select>
                  )}
                  {onLoadTakes && !take && !takes.isPending && !takes.isError && !takes.hasNextPage && candidates.length === 0 && !generating && (
                    <p className="text-sm text-muted-foreground">No take available for this shot.</p>
                  )}
                  {take && take.durationSeconds < shot.durationSeconds && (
                    <p className="text-sm text-muted-foreground">
                      Cut: {Number(take.durationSeconds.toFixed(3))}s · planned {shot.durationSeconds}s
                    </p>
                  )}
                  {take && (
                    <Field>
                      <FieldLabel htmlFor={`${prefix}-${index}-trim`}>Trim start (seconds)</FieldLabel>
                      <Input
                        id={`${prefix}-${index}-trim`}
                        type="number"
                        min={0}
                        step="0.1"
                        defaultValue={take.startSeconds}
                        disabled={busy}
                        onBlur={(event) => {
                          const start = Number(event.currentTarget.value);
                          if (start !== take.startSeconds)
                            void save({ shotSelection: { storyboardRevision: board.revision, shotId: shot.shotId, assetKey: take.assetKey, startSeconds: start } });
                        }}
                      />
                    </Field>
                  )}
                  {job && job.status !== "DONE" && (
                    <p role="status" className="text-sm text-muted-foreground">
                      {generating ? "Generating…" : job.message || "This take could not be completed."}
                    </p>
                  )}
                  {onGenerateShot && (
                    <Button variant="outline" size="sm" className="self-end" disabled={busy || generating || needsReview} onClick={() => void generate(shot)}>
                      <Sparkles />
                      Generate shot {index + 1}
                    </Button>
                  )}
                </GlassCard>
              </li>
            );
          })}
        </ol>
      )}
      {takes.hasNextPage && (
        <Button variant="outline" disabled={takes.isFetchingNextPage} onClick={() => void takes.fetchNextPage()}>
          More takes
        </Button>
      )}
      {takes.isError && (
        <p role="alert" className="text-sm text-destructive">
          Takes could not be loaded.
        </p>
      )}
      <Dialog
        open={editing}
        onOpenChange={(value) => {
          if (!busy) setEditing(value);
        }}
      >
        <DialogContent className="max-w-3xl">
          <DialogHeader>
            <DialogTitle>{board ? "Edit storyboard" : "Create storyboard"}</DialogTitle>
          </DialogHeader>
          <form
            className="flex min-h-0 flex-col gap-6"
            onSubmit={(event) => {
              event.preventDefault();
              void save({ storyboardShots: draft });
            }}
          >
            <FieldGroup data-slot="dialog-body">
              {draft.map((shot, index) => (
                <fieldset key={shot.shotId} className="flex flex-col gap-4 rounded-2xl border border-white/15 bg-white/[0.04] p-4">
                  <legend className="px-1 text-sm font-medium">Shot {index + 1}</legend>
                  <Field>
                    <FieldLabel htmlFor={`${prefix}-${index}-description`}>Action and composition</FieldLabel>
                    <Textarea
                      id={`${prefix}-${index}-description`}
                      required
                      maxLength={5000}
                      value={shot.description}
                      disabled={busy}
                      onChange={(e) => field(index, "description", e.target.value)}
                    />
                  </Field>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <Field>
                      <FieldLabel htmlFor={`${prefix}-${index}-camera`}>Camera</FieldLabel>
                      <Input
                        id={`${prefix}-${index}-camera`}
                        maxLength={5000}
                        value={shot.camera}
                        disabled={busy}
                        onChange={(e) => field(index, "camera", e.target.value)}
                      />
                    </Field>
                    <Field>
                      <FieldLabel htmlFor={`${prefix}-${index}-duration`}>Duration (seconds)</FieldLabel>
                      <Input
                        id={`${prefix}-${index}-duration`}
                        type="number"
                        min={1}
                        max={120}
                        step="0.1"
                        required
                        value={shot.durationSeconds}
                        disabled={busy}
                        onChange={(e) => field(index, "durationSeconds", Number(e.target.value))}
                      />
                    </Field>
                  </div>
                  <Field>
                    <FieldLabel htmlFor={`${prefix}-${index}-narration`}>Narration</FieldLabel>
                    <Textarea
                      id={`${prefix}-${index}-narration`}
                      maxLength={5000}
                      value={shot.narration}
                      disabled={busy}
                      onChange={(e) => field(index, "narration", e.target.value)}
                    />
                  </Field>
                  {draft.length > 1 && (
                    <Button type="button" variant="ghost" size="sm" className="self-end" disabled={busy} onClick={() => setDraft((items) => items.filter((_, i) => i !== index))}>
                      Remove shot
                    </Button>
                  )}
                </fieldset>
              ))}
              <Button
                type="button"
                variant="outline"
                className="self-start"
                disabled={busy || draft.length >= 24}
                onClick={() =>
                  setDraft((items) => [...items, { shotId: "shot-" + crypto.randomUUID().slice(0, 8), description: "", camera: "", durationSeconds: 8, frameKey: null, narration: "" }])
                }
              >
                <Plus />
                Add shot
              </Button>
              {error && (
                <p role="alert" className="text-sm text-destructive">
                  {error}
                </p>
              )}
            </FieldGroup>
            <DialogFooter>
              <Button type="button" variant="outline" disabled={busy} onClick={() => setEditing(false)}>
                Cancel
              </Button>
              <Button type="submit" disabled={busy}>
                {busy ? "Saving…" : "Save storyboard"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </section>
  );
}
