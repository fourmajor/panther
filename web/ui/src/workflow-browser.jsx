import React from "react";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ArrowLeft, ChevronRight, Check, CircleAlert, Workflow, File, Volume2, Film, ZoomIn } from "lucide-react";
import { Button } from "./components/ui/button.jsx";
import { Badge } from "./components/ui/badge.jsx";
import { Dialog, DialogTrigger, DialogContent, DialogHeader, DialogTitle, DialogDescription } from "./components/ui/dialog.jsx";
import { GlassCard } from "./components/liquid-glass/glass-card.tsx";
import { GlassBadge } from "./components/liquid-glass/glass-badge.tsx";
import { PANTHER_CARD_OPTICS } from "./components/ui/glass-theme.js";

const labels = { done: "Complete", failed: "Failed", running: "Running", queued: "Queued", paused: "Paused", pending: "Pending", unknown: "Unknown" };
function date(value) {
  if (!value) return "—";
  return new Date(typeof value === "number" ? value * 1000 : value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}
function Link({ href, onNavigate, children, ...props }) {
  return (
    <a
      href={href}
      {...props}
      onClick={(event) => {
        if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        onNavigate(href);
      }}
    >
      {children}
    </a>
  );
}
function outputKey(job) {
  return job.outputKey || job.stages?.find((stage) => stage.outputKey)?.outputKey;
}
function Output({ assetKey, scope, gameId, onLoadOutput, onPreview, compact = false, label = "Output" }) {
  const query = useQuery({
    queryKey: ["workflow-output", scope, gameId, assetKey],
    enabled: !!assetKey && !!onLoadOutput,
    queryFn: ({ signal }) => onLoadOutput(assetKey, { signal }),
    staleTime: 60000,
    retry: false,
  });
  const result = query.data,
    Icon = result?.kind === "audio" ? Volume2 : result?.kind === "video" ? Film : File;
  const media = result?.kind === "image" || result?.thumbnail ? result.url : null;
  const content = <>{media ? <img src={media} alt={compact ? "" : label} loading="lazy" /> : <Icon size={compact ? 22 : 36} />}</>;
  if (compact) return <span className="workflow-run-thumbnail" aria-hidden="true">{content}</span>;
  return (
    <GlassCard tint={0.54} blur={5} optics={PANTHER_CARD_OPTICS} className="rounded-[20px] p-0">
      <button
        type="button"
        className="workflow-output flex w-full cursor-pointer flex-col overflow-hidden rounded-[20px] border-0 bg-transparent text-left text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring"
        aria-label={`Preview ${label}`}
        onClick={() => onPreview(assetKey)}
      >
        <span className="workflow-output-media">
          {content}
          <ZoomIn size={18} className="workflow-output-zoom" />
        </span>
        <span className="workflow-output-label">{label}</span>
      </button>
    </GlassCard>
  );
}
function Loading() {
  return (
    <div className="workflow-loading" aria-label="Loading workflows">
      <div />
      <div />
      <div />
    </div>
  );
}
function ErrorNotice({ error, onRetry }) {
  return (
    <div>
      <p role="alert" className="workflow-error">
        <CircleAlert size={16} />
        {error?.message || "Workflows could not be loaded."}
      </p>
      {onRetry && (
        <Button variant="outline" onClick={onRetry}>
          Retry workflows
        </Button>
      )}
    </div>
  );
}
function StatusDetails({ job, stage, scope, gameId, onLoadWorkflow, onPreview }) {
  const [open, setOpen] = React.useState(false);
  const query = useQuery({
    queryKey: ["workflow-detail", scope, gameId, job.kind, job.id],
    enabled: open && !job.stages,
    queryFn: ({ signal }) => onLoadWorkflow(job.kind, job.id, { signal }),
    retry: false,
    refetchInterval: open ? 5000 : false,
  });
  const current = job.stages ? job : query.data?.workflow;
  const selected = stage ? current?.stages?.find((item) => item.id === stage.id) : current;
  const state = selected?.status || stage?.status || job.status;
  const title = stage?.label || job.title;
  const stages = current?.stages || [];
  const explanation = {
    done: "This work is complete. Review the saved outputs below when available.",
    failed: selected?.message || "This work did not complete successfully.",
    pending: "This step has not started. Dependencies below show which earlier steps it is waiting on.",
    queued: "This work is queued and has not started yet.",
    running: "This work is in progress. Timing and attempts below reflect the latest reported state.",
    paused: "This work is paused or waiting for intervention.",
    unknown: "The worker has not reported a recognized status.",
  };
  const parents = stage
    ? (current?.flow?.edges || [])
        .filter((edge) => edge.to === stage.id)
        .map((edge) => stages.find((item) => item.id === edge.from))
        .filter(Boolean)
    : [];
  const statusKey = stage?.status || job.status;
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button
          variant="outline"
          size="sm"
          className="workflow-status-button"
          aria-label={`${labels[statusKey] || "Unknown"} details: ${title}`}
          onClick={(event) => event.stopPropagation()}
        >
          {labels[statusKey] || "Unknown"}
        </Button>
      </DialogTrigger>
      <DialogContent className="workflow-status-dialog">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>
            {labels[state] || "Unknown"} · {stage ? "Stage details" : "Workflow details"}
          </DialogDescription>
        </DialogHeader>
        {query.error ? (
          <>
            <ErrorNotice error={query.error} />
            <Button variant="outline" onClick={() => query.refetch()}>
              Try again
            </Button>
          </>
        ) : !current ? (
          <Loading />
        ) : (
          <>
            <p>{explanation[state] || explanation.unknown}</p>
            <dl className="workflow-status-facts">
              {!stage && (
                <>
                  <dt>Completed stages</dt>
                  <dd>
                    {current.completedStages} of {current.totalStages}
                  </dd>
                  <dt>Started</dt>
                  <dd>{date(current.createdAt)}</dd>
                </>
              )}
              {selected?.attempts != null && (
                <>
                  <dt>Attempts</dt>
                  <dd>{selected.attempts}</dd>
                </>
              )}
              {selected?.notBefore && (
                <>
                  <dt>Next eligible start</dt>
                  <dd>{date(selected.notBefore)}</dd>
                </>
              )}
              {selected?.leaseUntil && (
                <>
                  <dt>Worker lease expires</dt>
                  <dd>{date(selected.leaseUntil)}</dd>
                </>
              )}
              {current.observedAt && (
                <>
                  <dt>Last observed</dt>
                  <dd>{date(current.observedAt)}</dd>
                </>
              )}
            </dl>
            {parents.length > 0 && (
              <section aria-label="Dependencies">
                <h3>Dependencies</h3>
                <ul className="workflow-status-steps">
                  {parents.map((item) => (
                    <li key={item.id}>
                      <span>{item.label}</span>
                      <Badge variant="outline">{labels[item.status] || "Unknown"}</Badge>
                    </li>
                  ))}
                </ul>
              </section>
            )}
            {!stage && stages.length > 0 && (
              <section aria-label="Reported stages">
                <h3>Stages</h3>
                <ul className="workflow-status-steps">
                  {stages.map((item) => (
                    <li key={item.id}>
                      <span>{item.label}</span>
                      <Badge variant="outline">{labels[item.status] || "Unknown"}</Badge>
                    </li>
                  ))}
                </ul>
              </section>
            )}
            {selected?.outputKey && (
              <Button
                variant="outline"
                onClick={() => {
                  setOpen(false);
                  queueMicrotask(() => onPreview(selected.outputKey));
                }}
              >
                View saved output
              </Button>
            )}
            {current.note && <p className="workflow-status-note">{current.note}</p>}
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

export function WorkflowBrowser({ gameId, scope, type, workflowId, onLoadTypes, onLoadRuns, onLoadWorkflow, onNavigate, onPreview, onLoadOutput }) {
  const base = `/games/${encodeURIComponent(gameId)}/workflows`;
  const types = useQuery({ queryKey: ["workflow-types", scope, gameId], queryFn: ({ signal }) => onLoadTypes({ signal }), refetchInterval: 15000 });
  const runs = useInfiniteQuery({
    queryKey: ["workflow-runs", scope, gameId, type],
    enabled: !!type && !workflowId,
    initialPageParam: null,
    queryFn: ({ pageParam, signal }) => onLoadRuns(type, pageParam, { signal }),
    getNextPageParam: (page) => page.cursor || undefined,
    refetchInterval: 15000,
  });
  const detail = useQuery({
    queryKey: ["workflow-detail", scope, gameId, type, workflowId],
    enabled: !!workflowId,
    queryFn: ({ signal }) => onLoadWorkflow(type, workflowId, { signal }),
    refetchInterval: (query) => (["done", "failed", "paused"].includes(query.state.data?.workflow?.status) ? false : 5000),
  });
  const name = types.data?.types?.find((item) => item.id === type)?.name || type?.replaceAll("-", " ");
  if (workflowId) {
    if (detail.isPending || detail.error)
      return (
        <section>
          <Link href={`${base}/${type}`} onNavigate={onNavigate} className="workflow-back" aria-label="Back to workflow runs">
            <ArrowLeft size={16} />
            {name || "Workflow runs"}
          </Link>
          {detail.isPending ? <Loading /> : <ErrorNotice error={detail.error} onRetry={() => detail.refetch()} />}
        </section>
      );
    const job = detail.data.workflow;
    if (job.kind !== type) return <ErrorNotice error={{ message: "This run belongs to another workflow type." }} />;
    const outputs = [...new Map(job.stages.filter((stage) => stage.outputKey).map((stage) => [stage.outputKey, stage])).values()];
    const active = job.stages.length === 1 && ["running", "queued", "pending"].includes(job.status);
    return (
      <section className="workflow-detail">
        <Link href={`${base}/${type}`} onNavigate={onNavigate} className="workflow-back">
          <ArrowLeft size={16} />
          {name}
        </Link>
        <GlassCard tint={0.54} blur={6} optics={PANTHER_CARD_OPTICS} className="rounded-[26px] p-6">
          <header>
            <h2>{job.title}</h2>
            {job.status === "running" && <GlassBadge className="w-20 bg-[#e6b75c] text-[#1c1406]">Running</GlassBadge>}
            <StatusDetails job={job} scope={scope} gameId={gameId} onLoadWorkflow={onLoadWorkflow} onPreview={onPreview} />
          </header>
          <p className="workflow-date">{date(job.createdAt)}</p>
          {(job.stages.length > 1 || active) && (
            <>
              <div className="workflow-stage-meter" aria-label={`${job.completedStages} of ${job.totalStages} stages complete`}>
                {job.stages.map((stage) => (
                  <span key={stage.id} data-status={stage.status} title={`${stage.label}: ${labels[stage.status] || "Unknown"}`} />
                ))}
              </div>
              <ul className="workflow-stages">
                {(active ? [] : job.stages).map((stage) => (
                  <li key={stage.id}>
                    <span>{stage.label}</span>
                    <StatusDetails job={job} stage={stage} scope={scope} gameId={gameId} onLoadWorkflow={onLoadWorkflow} onPreview={onPreview} />
                  </li>
                ))}
              </ul>
              {active && <p className="workflow-current-stage">{job.stages[0].label}</p>}
            </>
          )}
          {outputs.length > 0 && (
            <div className="workflow-outputs">
              {outputs.map((stage) => (
                <Output
                  key={stage.id}
                  assetKey={stage.outputKey}
                  scope={scope}
                  gameId={gameId}
                  onLoadOutput={onLoadOutput}
                  onPreview={onPreview}
                  label={outputs.length === 1 ? "Output" : stage.label}
                />
              ))}
            </div>
          )}
        </GlassCard>
      </section>
    );
  }
  if (type) {
    return (
      <section>
        <Link href={base} onNavigate={onNavigate} className="workflow-back">
          <ArrowLeft size={16} />
          Workflows
        </Link>
        <h2>{name}</h2>
        {runs.isPending ? (
          <Loading />
        ) : runs.error ? (
          <ErrorNotice error={runs.error} onRetry={() => runs.refetch()} />
        ) : (
          <>
            <div className="workflow-runs">
              {runs.data.pages
                .flatMap((page) => page.workflows)
                .map((job) => (
                  <GlassCard key={job.id} tint={0.54} blur={5} optics={PANTHER_CARD_OPTICS} className="workflow-run rounded-[22px] border-0">
                    <Link href={`${base}/${type}/${encodeURIComponent(job.id)}`} onNavigate={onNavigate} className="workflow-run-link">
                      <Output compact assetKey={outputKey(job)} scope={scope} gameId={gameId} onLoadOutput={onLoadOutput} />
                      <span className="workflow-run-description">
                        <strong>{job.title}</strong>
                        <small>{date(job.createdAt)}</small>
                      </span>
                      <ChevronRight size={18} className="workflow-drilldown" />
                    </Link>
                    {job.status === "running" && <GlassBadge className="w-20 bg-[#e6b75c] text-[#1c1406]">Running</GlassBadge>}
                    <StatusDetails job={job} scope={scope} gameId={gameId} onLoadWorkflow={onLoadWorkflow} onPreview={onPreview} />
                  </GlassCard>
                ))}
            </div>
            {!runs.data.pages.some((page) => page.workflows.length) && <p className="workflow-empty">No runs yet.</p>}
            {runs.hasNextPage && (
              <Button variant="outline" onClick={() => runs.fetchNextPage()} disabled={runs.isFetchingNextPage}>
                Load more
              </Button>
            )}
          </>
        )}
      </section>
    );
  }
  return (
    <section aria-label="Workflow types">
      <header className="page-heading">
        <h1>Workflows</h1>
      </header>
      {types.isPending ? (
        <Loading />
      ) : types.error ? (
        <ErrorNotice error={types.error} onRetry={() => types.refetch()} />
      ) : types.data.types.length ? (
        <div className="workflow-types">
          {types.data.types.map((item) => (
            <GlassCard key={item.id} tint={0.54} blur={5} optics={PANTHER_CARD_OPTICS} className="rounded-[22px] p-0">
              <Link href={`${base}/${item.id}`} onNavigate={onNavigate} className="workflow-type rounded-[22px] border-0 bg-transparent">
                <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl border border-[#e6b75c]/25 bg-[#e6b75c]/12 text-primary">
                  <Workflow size={18} className="workflow-type-icon text-primary" />
                </span>
                <div className="workflow-type-info">
                  <h2>{item.name}</h2>
                  <div className="workflow-type-counts">
                    <span>
                      {item.total} {item.total === 1 ? "run" : "runs"}
                    </span>
                    <span>
                      <Check size={14} />
                      {item.successful} Successful
                    </span>
                    <span>
                      <CircleAlert size={14} />
                      {item.failed} Failed
                    </span>
                  </div>
                </div>
                <time
                  className="workflow-latest"
                  dateTime={typeof item.latestRunAt === "number" ? new Date(item.latestRunAt * 1000).toISOString() : item.latestRunAt || undefined}
                >
                  {date(item.latestRunAt)}
                </time>
                <ChevronRight size={18} className="workflow-drilldown" />
              </Link>
            </GlassCard>
          ))}
        </div>
      ) : (
        <p className="workflow-empty">No workflows yet.</p>
      )}
    </section>
  );
}
