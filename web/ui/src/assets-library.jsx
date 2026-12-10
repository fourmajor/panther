import { createPortal } from "react-dom";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { FolderOpen, File, FileAudio, FileCode, FileText, FileVideo, Image, Trash2, Pencil, Play, Upload } from "lucide-react";
import { useQuery, useInfiniteQuery } from "@tanstack/react-query";
import { Button } from "./components/ui/button.jsx";
import { LibrarySearchFilters } from "./library-search-filters.jsx";
import { Input } from "./components/ui/input.jsx";
import { assetLibraryType, assetFileFormat, assetIsImage, assetTypeLabel, assetDisplayTypeLabel, assetVideoDuration, ordinaryLibraryAsset } from "./assets-library-data.js";
import { Dialog, DialogContent, DialogTitle, DialogDescription, DialogFooter } from "./components/ui/dialog.jsx";
import { AssetCreateForm } from "./asset-create-form.jsx";
import { GenerateAssetMenu } from "./generate-asset-menu.jsx";
import { AssetGenerationStatus } from "./asset-generation-status.jsx";
import { GlassCard } from "./components/liquid-glass/glass-card.tsx";
import { GlassTabs } from "./components/liquid-glass/glass-tabs.tsx";
import { GlassButtonGroup, GlassButtonGroupItem, GlassButtonGroupSeparator } from "./components/liquid-glass/glass-button-group.tsx";
import { GlassSlideToConfirm } from "./components/liquid-glass/glass-slide-to-confirm.tsx";
import { toast } from "./components/liquid-glass/glass-toast.tsx";
import { PANTHER_CARD_OPTICS } from "./components/ui/glass-theme.js";

const emptyJobs = [];
const baseFilters = [
  ["all", "All"],
  ["map", "Maps"],
  ["blueprint", "Blueprints"],
  ["location", "Locations"],
  ["portrait", "Portraits"],
  ["artwork", "Artwork"],
  ["video", "Videos"],
  ["audio", "Audio"],
  ["document", "Documents"],
  ["model-3d", "3D"],
  ["other", "Other"],
];

export function AssetThumbnail({ asset, onThumbnail, gameId, className = "" }) {
  const host = useRef(null);
  const [visible, setVisible] = useState(false),
    [failedUrl, setFailedUrl] = useState("");
  const image = assetIsImage(asset);
  const format = assetFileFormat(asset);
  const video = asset.contentType?.startsWith("video/") || ["MP4", "WEBM", "MOV", "M4V"].includes(format);
  const Icon = image
    ? Image
    : asset.contentType?.startsWith("audio/") || ["WAV", "MP3", "OGG", "FLAC", "M4A"].includes(format)
      ? FileAudio
      : video
        ? FileVideo
        : ["JSON", "XML", "YAML", "YML"].includes(format)
          ? FileCode
          : ["TXT", "MD", "PDF", "DOCX"].includes(format)
            ? FileText
            : File;
  useEffect(() => {
    setFailedUrl("");
    if (!image && !video) return;
    if (typeof IntersectionObserver === "undefined") {
      setVisible(true);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          setVisible(true);
          observer.disconnect();
        }
      },
      { rootMargin: "160px" },
    );
    observer.observe(host.current);
    return () => observer.disconnect();
  }, [asset.key, image, video]);
  const preview = useQuery({
    queryKey: ["asset-thumbnail", gameId, asset.key],
    queryFn: () => onThumbnail(asset),
    enabled: (image || video) && visible && !asset.previewUrl && Boolean(onThumbnail),
    staleTime: 240000,
    retry: false,
  });
  const url = asset.previewUrl || preview.data || "";
  const duration = video ? assetVideoDuration(asset) : null;
  return (
    <span ref={host} className={`assets-card-image ${className}`}>
      {url && url !== failedUrl ? <img src={url} alt="" loading="lazy" onError={() => setFailedUrl(url)} /> : <Icon size={32} aria-hidden="true" />}
      {video && (
        <>
          <span className="assets-video-play" aria-hidden="true">
            <Play size={22} fill="currentColor" />
          </span>
          {duration !== null && (
            <span
              className="assets-video-duration"
              aria-hidden="true"
              title={`Duration ${Math.floor(duration / 60)} minutes ${Math.floor(duration % 60)} seconds`}
            >
              {Math.floor(duration / 60)}:{String(Math.floor(duration % 60)).padStart(2, "0")}
            </span>
          )}
        </>
      )}
    </span>
  );
}

export function AssetsLibrary({
  gameId,
  assets = [],
  loading = false,
  error = "",
  hasMore = false,
  onMore,
  onRetry,
  onOpen,
  onUpload,
  onGenerate,
  onThumbnail,
  onGenerationStatus,
  initialJobs = emptyJobs,
  browseFilesHref,
  onBrowseFiles,
  onCapabilities,
  onGenerationOptions,
  actionsHost,
  onDelete,
  characters = [],
  onCharacters,
  onTags,
  onRename,
}) {
  const [renamed, setRenamed] = useState(new Map());
  const [rename, setRename] = useState(null),
    [renamePending, setRenamePending] = useState(false),
    [renameError, setRenameError] = useState("");
  const renameAsset = async (event) => {
    event.preventDefault();
    setRenamePending(true);
    setRenameError("");
    const request = { ...rename, title: rename.title.trim(), submitted: true };
    setRename(request);
    try {
      const asset = await onRename(request.asset, request.title, request.operationId);
      setRenamed((previous) =>
        new Map(previous).set(request.asset.key, {
          ...request.asset,
          ...asset,
          title: request.title,
          metadata: { ...request.asset.metadata, ...asset?.metadata, title: request.title },
        }),
      );
      setRename(null);
      toast.success("Asset renamed", { description: request.title });
    } catch (error) {
      setRenameError("The name could not be saved. Try again.");
      if (Number(error?.status) === 400)
        setRename({ ...request, submitted: false, operationId: crypto.randomUUID().replaceAll("-", "") });
    } finally {
      setRenamePending(false);
    }
  };
  const [deletion, setDeletion] = useState(null),
    [deletePending, setDeletePending] = useState(false),
    [deleteError, setDeleteError] = useState("");
  const deleteAsset = async () => {
    setDeletePending(true);
    setDeleteError("");
    try {
      const label = deletion.asset.title || deletion.asset.name || deletion.asset.key.split("/").at(-1);
      await onDelete(deletion.asset, deletion.operationId);
      setCreated((items) => items.filter((item) => item.key !== deletion.asset.key));
      setDeletion(null);
      toast.success("Asset deleted", { description: label });
    } catch (error) {
      setDeleteError(error.message || "The asset could not be deleted.");
      throw error;
    } finally {
      setDeletePending(false);
    }
  };
  const capabilities = useQuery({
    queryKey: ["asset-generation-options", gameId],
    queryFn: onGenerationOptions,
    enabled: Boolean(onGenerationOptions),
    staleTime: 10000,
    refetchInterval: 15000,
    retry: false,
  });
  const generationUnavailable =
    Boolean(onGenerationOptions) &&
    (capabilities.isPending || capabilities.isError || !capabilities.data?.generationTypes?.some((type) => type.available !== false));
  const [selectedTags, setSelectedTags] = useState([]),
    [selectedCharacters, setSelectedCharacters] = useState([]);
  const tagsQuery = useQuery({
    queryKey: ["asset-filter-tags", gameId],
    queryFn: onTags,
    enabled: Boolean(onTags),
    staleTime: 30000,
    retry: false,
  });
  const charactersQuery = useInfiniteQuery({
    queryKey: ["asset-filter-characters", gameId],
    queryFn: ({ pageParam }) => onCharacters(pageParam),
    initialPageParam: undefined,
    getNextPageParam: (page) => page.cursor || undefined,
    enabled: Boolean(onCharacters),
    staleTime: 30000,
    retry: false,
  });
  const [type, setType] = useState("all"),
    [search, setSearch] = useState(""),
    [form, setForm] = useState(null),
    [jobs, setJobs] = useState([]),
    [created, setCreated] = useState([]);
  useEffect(() => {
    setJobs((previous) => [...initialJobs, ...previous.filter((job) => !initialJobs.some((incoming) => incoming.jobId === job.jobId))]);
  }, [initialJobs]);
  const published = useCallback((job) => {
    setCreated((previous) =>
      previous.some((asset) => asset.key === job.assetKey) ? previous : [...previous, job.asset || { key: job.assetKey, title: job.name, kind: job.type }],
    );
  }, []);
  const allAssets = useMemo(
    () =>
      [...assets, ...created.filter((asset) => !assets.some((existing) => existing.key === asset.key))]
        .map((asset) => renamed.get(asset.key) || asset)
        .filter(ordinaryLibraryAsset),
    [assets, created, renamed],
  );
  const filters = useMemo(
    () => [
      ...baseFilters,
      ...[...new Set(allAssets.map(assetLibraryType))]
        .filter((type) => !baseFilters.some(([known]) => known === type))
        .sort()
        .map((type) => [type, assetTypeLabel(type)]),
    ],
    [allAssets],
  );
  const completed = (result, payload) => {
    if (form.mode === "upload") {
      setCreated((previous) => [...previous, result.asset || result]);
      toast.success("Asset uploaded");
    } else {
      setJobs((previous) => [
        { ...result, name: result.name || payload.name, type: result.type || payload.type, openDetails: true },
        ...previous.filter((job) => job.jobId !== result.jobId),
      ]);
      toast("Generation started", { description: result.name || payload.name });
    }
    setForm(null);
  };
  useEffect(() => {
    setRenamed(new Map());
    setRename(null);
    setType("all");
    setSearch("");
    setSelectedTags([]);
    setSelectedCharacters([]);
    setForm(null);
    setCreated([]);
    setJobs(initialJobs);
  }, [gameId]);
  const tagOptions = useMemo(
    () =>
      [...new Set([...(tagsQuery.data?.tags || []), ...allAssets.flatMap((asset) => (Array.isArray(asset.tags) ? asset.tags : asset.metadata?.tags || []))])].sort().map(
        (name) => ({ id: name, name }),
      ),
    [tagsQuery.data, allAssets],
  );
  const castOptions = charactersQuery.data ? charactersQuery.data.pages.flatMap((page) => page.characters || []) : characters;
  const visible = useMemo(
    () =>
      allAssets.filter((asset) => {
        const tags = Array.isArray(asset.tags) ? asset.tags : asset.metadata?.tags || [],
          cast = Array.isArray(asset.metadata?.characterIds) ? asset.metadata.characterIds : [];
        return (
          (type === "all" || assetLibraryType(asset) === type) &&
          selectedTags.every((tag) => tags.includes(tag)) &&
          selectedCharacters.every((id) => cast.includes(id)) &&
          (!search || [asset.title, asset.name, ...tags].filter(Boolean).join(" ").toLocaleLowerCase().includes(search.toLocaleLowerCase()))
        );
      }),
    [allAssets, type, search, selectedTags, selectedCharacters],
  );
  const actions = (
    <div className="assets-actions">
      {browseFilesHref && (
        <a className="assets-browse-files" aria-label="Browse files" title="Browse files" href={browseFilesHref} onClick={onBrowseFiles}>
          <FolderOpen size={16} aria-hidden="true" />
          <span>Browse files</span>
        </a>
      )}
      {onUpload && (
        <Button data-action-role="upload" className="ui-action-button" variant="outline" disabled={Boolean(form)} onClick={() => setForm({ mode: "upload", type })}>
          <Upload size={16} aria-hidden="true" />
          Upload
        </Button>
      )}
      {onGenerate && (
        <GenerateAssetMenu
          types={capabilities.data?.generationTypes || []}
          disabled={Boolean(form) || generationUnavailable}
          title={generationUnavailable ? "Generation is unavailable" : undefined}
          onSelect={(kind) => setForm({ mode: "generate", type: kind })}
        />
      )}
    </div>
  );
  return (
    <section className="assets-library" aria-label="Assets">
      {actionsHost && createPortal(actions, actionsHost)}
      {!actionsHost && <div className="assets-toolbar">{actions}</div>}
      <LibrarySearchFilters
        label="Search assets"
        search={search}
        onSearch={setSearch}
        tags={tagOptions}
        selectedTags={selectedTags}
        onTags={setSelectedTags}
        characters={castOptions.map((character) => ({ id: character.id || character.characterId, name: character.name }))}
        selectedCharacters={selectedCharacters}
        onCharacters={setSelectedCharacters}
      />
      {charactersQuery.hasNextPage && (
        <Button variant="outline" className="assets-more-character-options" disabled={charactersQuery.isFetchingNextPage} onClick={() => void charactersQuery.fetchNextPage()}>
          More character options
        </Button>
      )}
      {(tagsQuery.error || charactersQuery.error) && <p role="alert">Some filter options could not be loaded.</p>}
      {form && (
        <AssetCreateForm
          key={`${gameId}:${form.mode}:${form.type}`}
          gameId={gameId}
          mode={form.mode}
          lockType={form.mode === "generate"}
          generationTypes={capabilities.data?.generationTypes || []}
          imageAssets={allAssets.filter(assetIsImage)}
          hasMoreAssets={hasMore}
          onMoreAssets={onMore}
          loadingAssets={loading}
          characters={characters}
          onCharacters={onCharacters}
          uploadTypes={filters.filter(([value]) => value !== "all").map(([value]) => value)}
          initialType={form.type}
          initialName={form.name}
          initialPrompt={form.prompt}
          onUpload={onUpload}
          onGenerate={onGenerate}
          onComplete={completed}
          onClose={() => setForm(null)}
        />
      )}
      {jobs.length > 0 && (
        <div className="assets-generation-jobs" aria-label="Generation progress">
          {jobs.map((job) => (
            <AssetGenerationStatus
              key={job.jobId}
              gameId={gameId}
              job={job}
              onGenerationStatus={onGenerationStatus}
              onOpen={onOpen}
              onPublished={published}
              onRetry={(job) => setForm({ mode: "generate", type: job.type, name: job.name, prompt: job.prompt })}
            />
          ))}
        </div>
      )}
      <div className="assets-filters-scroll overflow-x-auto pb-1">
        <GlassTabs
          aria-label="Asset type"
          size="sm"
          value={type}
          onValueChange={setType}
          options={filters.map(([value, label]) => ({ value, label }))}
          highlightClassName="bg-[#2c2619] border border-[#e6b75c]/55"
          className="border border-white/14 bg-white/[0.06] backdrop-blur-lg"
        />
      </div>
      {error && (
        <div className="assets-error">
          <p role="alert">{error}</p>
          {onRetry && (
            <Button variant="outline" disabled={loading} onClick={onRetry}>
              Retry assets
            </Button>
          )}
        </div>
      )}
      <div className="assets-grid" aria-busy={loading}>
        {loading && !allAssets.length
          ? Array.from({ length: 6 }, (_, i) => (
              <GlassCard key={i} tint={0.5} blur={4} optics={PANTHER_CARD_OPTICS} className="assets-card assets-card-placeholder rounded-[22px]" aria-hidden="true">
                <span className="assets-card-image ui-skeleton rounded-t-[22px]" />
                <span className="ui-skeleton assets-title-skeleton" />
              </GlassCard>
            ))
          : visible.map((asset) => {
              const label = asset.title || asset.name || asset.key.split("/").at(-1);
              const canRename = onRename && capabilities.isSuccess && capabilities.data?.renameSupported !== false;
              return (
                <GlassCard
                  key={asset.key}
                  tint={0.54}
                  blur={5}
                  optics={PANTHER_CARD_OPTICS}
                  className="assets-card-shell group relative rounded-[22px] transition-transform duration-200 hover:-translate-y-0.5"
                >
                  <button
                    type="button"
                    className="assets-card flex h-full w-full cursor-pointer flex-col overflow-hidden rounded-[22px] border-0 bg-transparent p-0 text-left text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    onClick={() => onOpen?.(asset)}
                  >
                    <AssetThumbnail asset={asset} gameId={gameId} onThumbnail={onThumbnail} />
                    <span className="assets-card-body">
                      <span className="assets-card-title">{label}</span>
                      <span className="assets-card-type">
                        {assetDisplayTypeLabel(asset)} · <span className="assets-card-format">{assetFileFormat(asset)}</span>
                      </span>
                    </span>
                  </button>
                  {(canRename || onDelete) && (
                    <div className="absolute right-2.5 top-2.5 z-20">
                      <GlassButtonGroup aria-label={`Actions for ${label}`} material="clear" size="sm">
                        {canRename && (
                          <GlassButtonGroupItem
                            aria-label={`Rename ${label}`}
                            title="Rename asset"
                            onClick={() => {
                              setRenameError("");
                              setRename({
                                asset,
                                title: asset.title || asset.metadata?.title || asset.name || "",
                                operationId: crypto.randomUUID().replaceAll("-", ""),
                              });
                            }}
                          >
                            <Pencil size={14} aria-hidden="true" />
                          </GlassButtonGroupItem>
                        )}
                        {canRename && onDelete && <GlassButtonGroupSeparator />}
                        {onDelete && (
                          <GlassButtonGroupItem
                            aria-label={`Delete ${label}`}
                            title="Delete asset"
                            onClick={() => {
                              setDeleteError("");
                              setDeletion({ asset, operationId: crypto.randomUUID().replaceAll("-", "") });
                            }}
                          >
                            <Trash2 size={14} aria-hidden="true" />
                          </GlassButtonGroupItem>
                        )}
                      </GlassButtonGroup>
                    </div>
                  )}
                </GlassCard>
              );
            })}
      </div>
      {!loading && !visible.length && !error && (
        <p className="assets-empty">
          {search || selectedTags.length || selectedCharacters.length
            ? "No matching assets."
            : type === "all"
              ? "No assets yet."
              : `No ${filters.find(([value]) => value === type)[1].toLowerCase()} yet.`}
        </p>
      )}
      {rename && (
        <Dialog
          open
          onOpenChange={(open) => {
            if (!open && !renamePending) setRename(null);
          }}
        >
          <DialogContent className="asset-delete-dialog">
            <form onSubmit={renameAsset} className="flex flex-col gap-4">
              <DialogTitle>Rename asset</DialogTitle>
              <DialogDescription className="sr-only">Change the asset name.</DialogDescription>
              <label htmlFor="asset-rename-title" className="grid gap-2 text-sm font-medium">
                <span>Name</span>
                <Input
                  id="asset-rename-title"
                  value={rename.title}
                  required
                  maxLength={160}
                  disabled={renamePending || rename.submitted}
                  onChange={(event) => setRename({ ...rename, title: event.target.value })}
                />
              </label>
              {renameError && <p role="alert">{renameError}</p>}
              <DialogFooter className="assets-form-actions">
                <Button variant="outline" disabled={renamePending} onClick={() => setRename(null)}>
                  Cancel
                </Button>
                <Button type="submit" disabled={renamePending || !rename.title.trim()}>
                  {renamePending ? "Saving…" : rename.submitted ? "Retry" : "Save"}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      )}
      {deletion && (
        <Dialog
          open
          onOpenChange={(open) => {
            if (!open && !deletePending) setDeletion(null);
          }}
        >
          <DialogContent className="asset-delete-dialog">
            <DialogTitle>Delete asset?</DialogTitle>
            <DialogDescription>Remove this asset from the library?</DialogDescription>
            <p className="asset-delete-name">{deletion.asset.title || deletion.asset.name || deletion.asset.key.split("/").at(-1)}</p>
            {deleteError && (
              <p role="alert" className="asset-progress-error">
                {deleteError}
              </p>
            )}
            <div className="pt-2">
              <GlassSlideToConfirm
                size="md"
                pendingLabel="Deleting…"
                successLabel="Deleted"
                errorLabel="Slide again to retry"
                fillClassName="bg-[#c9473e] text-white"
                disabled={deletePending}
                onConfirm={deleteAsset}
              >
                Slide to delete asset
              </GlassSlideToConfirm>
            </div>
            <DialogFooter className="assets-form-actions">
              <Button variant="outline" disabled={deletePending} onClick={() => setDeletion(null)}>
                Cancel
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
      {hasMore && (selectedTags.length > 0 || selectedCharacters.length > 0 || search || type !== "all") && (
        <p className="assets-filter-scope">Filtering loaded assets. Load more to include the remaining assets.</p>
      )}
      {hasMore && (
        <Button variant="outline" disabled={loading} className="assets-more" onClick={onMore}>
          {loading ? "Loading…" : "Load more"}
        </Button>
      )}
    </section>
  );
}
