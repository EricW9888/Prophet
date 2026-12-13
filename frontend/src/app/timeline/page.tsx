"use client";

import { labelText } from "@/lib/formatting";
import { Suspense, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import Link from "next/link";

import AppNav from "@/components/AppNav";
import DeferredDisclosure from "@/components/DeferredDisclosure";
import PageHeader from "@/components/PageHeader";
import WorkspaceState, { WorkspaceSkeleton } from "@/components/WorkspaceState";
import { loadMonitorSnapshot } from "@/lib/monitor";
import { feedDisplayTime, formatFeedCalendarDate, groupIntoStories } from "@/lib/feed-stories";
import SourceProvenanceLinks from "@/components/SourceProvenanceLinks";
import { apiFetch, TimelineItem, API_BASE, SourceRecord, KnowledgeChangeSummary } from "@/lib/api";
import { readableMachineText } from "@/lib/formatting";
import { briefingResearchHref, isRecordId, knowledgeRecordHref } from "@/lib/workflows";

function formatDateTime(value?: string | null) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString();
}

function KnowledgeCount({
  label,
  active,
  deprecated,
}: {
  label: string;
  active: number;
  deprecated: number;
}) {
  return (
    <div className="rounded-lg border border-line bg-slate-50 px-3 py-2 dark:bg-slate-900/50">
      <div className="text-xs font-bold text-muted">{labelText(label)}</div>
      <div className="mt-1 text-lg font-bold tabular-nums text-foreground">{active.toLocaleString()}</div>
      <div className="text-xs text-muted">{deprecated.toLocaleString()} archived</div>
    </div>
  );
}

function getChangeTone(changeType: string) {
  if (
    changeType === "deprecated" ||
    changeType.startsWith("deleted") ||
    changeType.startsWith("obsoleted") ||
    changeType.startsWith("closed") ||
    changeType.startsWith("reset")
  ) {
    return "border-amber-200 bg-amber-50 text-caution dark:border-amber-900 dark:bg-amber-950/30";
  }
  if (changeType === "updated") {
    return "border-sky-200 bg-sky-50 text-action-strong dark:border-sky-900 dark:bg-sky-950/30";
  }
  return "border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-900 dark:bg-emerald-950/30 dark:text-emerald-300";
}

const OPENABLE_CHANGE_NODE_TYPES = new Set([
  "fact",
  "claim",
  "event",
  "entity",
  "theme",
  "source_item",
  "raw_evidence",
  "source",
  "coverage_map",
  "unresolved_question",
  "conclusion",
  "review_item",
  "lesson",
  "shadow_experiment",
  "experiment_result",
  "position",
]);

function isOpenableChange(change: { node_type: string; change_type: string }) {
  return OPENABLE_CHANGE_NODE_TYPES.has(change.node_type) && !change.change_type.startsWith("deleted");
}

// How new an item is, and how close its source is, in plain words.
const NOVELTY_WORDS: Record<string, string> = {
  breaking: "new information",
  confirming: "confirms earlier reports",
  redundant: "repeats what is known",
  stale: "old news",
  historical: "background",
};
const DIRECTNESS_WORDS: Record<string, string> = {
  primary: "from the original source",
  secondary: "reported by others",
  tertiary: "third-hand",
};

/** Statements shown per story before "Show more". */
const STORY_PREVIEW = 3;

export default function TimelinePage() {
  return (
    <Suspense fallback={<><AppNav active="timeline" /><main className="workspace-frame py-8"><WorkspaceSkeleton label="Loading Feed" rows={4} /></main></>}>
      <FeedWorkspace />
    </Suspense>
  );
}

function FeedWorkspace() {
  const filters = useSearchParams();
  const view = filters.get("view");
  const feedMode = view === "all" || view === "history" ? view : "attention";
  const scope = filters.get("scope") === "holdings" ? "holdings" : "all";
  const requestKey = `${feedMode}:${scope}`;
  const [feed, setFeed] = useState<{ key: string; items: TimelineItem[] } | null>(null);
  const [feedFailure, setFeedFailure] = useState<{ key: string; message: string } | null>(null);
  const [changesWarning, setChangesWarning] = useState<string | null>(null);
  const [expandedStories, setExpandedStories] = useState<Set<string>>(() => new Set());
  const [feedReload, setFeedReload] = useState(0);
  const retry = () => setFeedReload((revision) => revision + 1);
  const visibleItems = feed?.key === requestKey ? feed.items : null;
  const feedError = feedFailure?.key === requestKey ? feedFailure.message : null;
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const [urlTitle, setUrlTitle] = useState("");
  const [urlValue, setUrlValue] = useState("");
  const [sources, setSources] = useState<SourceRecord[]>([]);
  const [knowledgeChanges, setKnowledgeChanges] = useState<KnowledgeChangeSummary | null>(null);
  const [selectedSourceId, setSelectedSourceId] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  function changeFilter(name: "view" | "scope", value: string) {
    const params = new URLSearchParams(filters);
    if (value === (name === "view" ? "attention" : "all")) params.delete(name);
    else params.set(name, value);
    window.history.pushState(null, "", params.size ? `?${params}` : window.location.pathname);
  }

  useEffect(() => {
    const controller = new AbortController();
    const options = { signal: controller.signal };
    const query = new URLSearchParams({ limit: "50", view: feedMode, scope });
    let refreshing = false;
    async function refresh() {
      if (refreshing) return;
      refreshing = true;
      try {
        const snapshot = await loadMonitorSnapshot(
          () => apiFetch<TimelineItem[]>(`/timeline?${query}`, options),
          () => apiFetch<KnowledgeChangeSummary>("/timeline/knowledge-changes?limit=12", options),
          (items) => {
            if (controller.signal.aborted) return;
            setFeed({ key: requestKey, items });
            setFeedFailure(null);
          },
        );
        if (controller.signal.aborted) return;
        if (snapshot.changes) setKnowledgeChanges(snapshot.changes);
        setChangesWarning(snapshot.warning);
      } catch (err) {
        if (!controller.signal.aborted) {
          setFeedFailure({ key: requestKey, message: err instanceof Error ? err.message : "Unable to load the feed." });
        }
      } finally {
        refreshing = false;
      }
    }
    void refresh();
    const interval = window.setInterval(() => {
      if (!document.hidden) void refresh();
    }, 15000);
    return () => {
      controller.abort();
      window.clearInterval(interval);
    };
  }, [feedMode, scope, requestKey, feedReload]);

  useEffect(() => {
    void apiFetch<SourceRecord[]>("/sources")
      .then((data) => {
        setSources(data);
        if (data[0]) {
          setSelectedSourceId(data[0].id);
        }
      })
      .catch(() => undefined);
  }, []);

  async function handleNoteSubmit(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const response = await fetch(`${API_BASE}/ingestion/notes`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title,
          source_id: selectedSourceId || null,
          source_item_type: "manual_note",
          metadata_json: { content_type: "text/plain" },
          content,
        }),
      });
      if (!response.ok) {
        throw new Error(await response.text());
      }
      setTitle("");
      setContent("");
      retry();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to save note.");
    } finally {
      setSaving(false);
    }
  }

  const provenanceSummary = (item: TimelineItem) => {
    const parts = [
      item.importance ? `${item.importance} importance` : null,
      item.novelty ? NOVELTY_WORDS[item.novelty] ?? item.novelty : null,
      item.directness ? DIRECTNESS_WORDS[item.directness] ?? item.directness : null,
      item.contradiction_role && item.contradiction_role !== "neutral"
        ? item.contradiction_role.replaceAll("_", " ")
        : null,
    ].filter(Boolean);
    return parts.join(" · ");
  };

  const outcomeLabel = (status?: string | null) => {
    if (!status) return null;
    const labels: Record<string, string> = {
      pending: "Outcome review due",
      scheduled: "Outcome review scheduled",
      retry_scheduled: "Waiting to recheck the outcome",
      correct: "Later evidence supported this",
      incorrect: "Later evidence challenged this",
      partially_correct: "Later evidence was mixed",
      indeterminate: "Outcome remains inconclusive",
    };
    return labels[status] ?? status.replaceAll("_", " ");
  };

  const scoreLabel = (item: TimelineItem) => {
    if (item.outcome_status === "pending") return "review priority";
    return "timeline priority";
  };

  return (
    <div className="min-h-screen bg-background text-foreground font-sans">
      <AppNav active="timeline" />

      <main className="workspace-frame grid grid-cols-1 gap-8 py-8 xl:grid-cols-[1.15fr_0.85fr]">
        <section className="space-y-8">
          <PageHeader
            title="Feed"
            description="Recent facts, claims and events Prophet has recorded. Open a record to trace its evidence and connections."
          />

          <section aria-label="Feed filters" className="space-y-2">
            <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
              <label className="flex items-center gap-2 text-sm">
                <span className="text-muted">Scope</span>
                <select className="workspace-control" value={scope} onChange={(event) => changeFilter("scope", event.target.value)}>
                  <option value="all">All subjects</option>
                  <option value="holdings">Holdings</option>
                </select>
              </label>
              <label className="flex items-center gap-2 text-sm">
                <span className="text-muted">View</span>
                <select className="workspace-control" value={feedMode} onChange={(event) => changeFilter("view", event.target.value)}>
                  <option value="attention">Needs attention</option>
                  <option value="all">Newest</option>
                  <option value="history">History &amp; outcomes</option>
                </select>
              </label>
            </div>
            <p className="text-xs text-muted">
              {feedMode === "attention" ? "Current developments and reviews that are due, ranked for investment relevance." : feedMode === "history" ? "Past events and how earlier claims turned out." : "Up to 50 recent records, ordered by when Prophet received them."}
              {scope === "holdings" ? " Includes records directly linked to a current holding." : ""}
            </p>
          </section>

          {visibleItems && feedError ? <WorkspaceState kind="degraded" title="Feed refresh failed" description="Showing the previous results for these filters." actionLabel="Retry" onAction={retry} compact /> : null}
          <section className="relative ml-3 space-y-4 border-l border-line py-4 md:ml-4">
            {!visibleItems && feedError ? (
              <WorkspaceState kind="error" title="Feed unavailable" description={feedError} actionLabel="Retry" onAction={retry} className="ml-6" />
            ) : !visibleItems ? (
              <div className="ml-6"><WorkspaceSkeleton label="Loading Feed" rows={4} /></div>
            ) : visibleItems.length === 0 ? (
              <div className="pl-6 text-sm text-muted">
                {scope === "holdings" ? "No records for your current holdings in this view." : feedMode === "attention" ? "Nothing needs your attention right now." : feedMode === "history" ? "No past events or assessed claims are available in this view." : "No evidence has been processed yet."}
              </div>
            ) : (
              groupIntoStories(visibleItems).map((story) => {
                const lead = story.items[0];
                const document = lead.sources?.[0];
                const expanded = expandedStories.has(story.key);
                const shown = expanded ? story.items : story.items.slice(0, STORY_PREVIEW);
                return (
                  <article key={story.key} className="relative ml-6 border border-line bg-panel md:ml-8">
                    <span aria-hidden="true" className="absolute -left-[29px] top-5 h-2.5 w-2.5 rounded-full bg-action md:-left-[37px]" />
                    <header className="border-b border-line px-4 py-3">
                      <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted">
                        {story.subjects.length ? <span className="text-action">{story.subjects.slice(0, 3).join(", ")}{story.subjects.length > 3 ? ` +${story.subjects.length - 3}` : ""}</span> : null}
                        {story.sourceName ? <><span aria-hidden="true">·</span><span>{story.sourceName}</span></> : null}
                        {story.alsoReportedBy.length ? <span>also {story.alsoReportedBy.slice(0, 3).join(", ")}{story.alsoReportedBy.length > 3 ? ` +${story.alsoReportedBy.length - 3}` : ""}</span> : null}
                        <span aria-hidden="true">·</span>
                        <span>{story.items.length} {story.items.length === 1 ? "item" : "items"}</span>
                      </p>
                      {story.title ? <h3 className="mt-1 text-sm font-semibold text-foreground">{story.title}</h3> : null}
                      {document ? (
                        <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1">
                          <SourceProvenanceLinks
                            evidenceId={document.raw_evidence_id}
                            sourceName={document.source_name}
                            sourceType={document.source_type}
                            url={document.url}
                            urlKind={document.url_kind}
                            compact
                            showUnavailable
                          />
                          {isRecordId(document.raw_evidence_id) ? (
                            <Link href={briefingResearchHref({ title: story.title, evidence_id: document.raw_evidence_id })} prefetch={false} className="text-xs font-medium text-action hover:underline">
                              Ask in Chat
                            </Link>
                          ) : null}
                        </div>
                      ) : <p className="mt-1 text-xs text-muted">No source receipt attached</p>}
                    </header>
                    <ol className="divide-y divide-line">
                      {shown.map((item) => {
                const when = feedDisplayTime(item);
                const sources = item.sources ?? [];
                const status = item.temporal_status === "outcome_due" && item.outcome_status !== "pending"
                  ? "past target"
                  : item.temporal_status.replaceAll("_", " ");
                const outcome = outcomeLabel(item.outcome_status);
                const provenance = provenanceSummary(item);
                                        return (
                          <li key={item.id} className="p-4">
                    <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted">
                      <span className="font-semibold text-foreground first-letter:uppercase">{item.item_type}</span>
                      {item.subject_name && story.subjects.length > 1 ? <><span>about <span className="text-action">{item.subject_name}</span></span><span aria-hidden="true">·</span></> : null}
                      <time title={`${item.display_time_label}; recorded ${formatDateTime(item.created_at)}`}>{item.display_time_label} {when}</time>
                      {item.temporal_status !== "current" ? (
                        <span className={`border px-1.5 py-0.5 first-letter:uppercase ${item.temporal_status === "outcome_due" ? "border-caution text-caution" : "border-line"}`}>{status}</span>
                      ) : null}
                    </p>
                    <p className="mt-2 font-medium leading-relaxed text-foreground">{item.text}</p>
                    {provenance ? <p className="mt-1 text-xs text-muted">{provenance}</p> : null}
                    {outcome ? <p className="mt-2 text-sm text-caution">{outcome}</p> : null}
                    <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2">
                      <Link href={knowledgeRecordHref(item.item_type, item.id)} prefetch={false} className="text-xs font-medium text-action hover:underline">
                        Open in Knowledge
                      </Link>
                    </div>
                    <DeferredDisclosure className="mt-3 border-t border-line pt-2" title={<span className="text-xs text-muted">Details</span>}>
                      <dl className="grid gap-3 text-xs sm:grid-cols-2">
                        <div>
                          <dt className="font-semibold text-muted">Time context</dt>
                          <dd className="mt-1 leading-relaxed text-muted">{item.temporal_explanation}</dd>
                          {item.display_time !== item.created_at ? <dd className="mt-1 text-muted">Recorded {formatDateTime(item.created_at)}</dd> : null}
                          {item.item_type === "claim" && item.valid_until ? <dd className="mt-1 text-muted">Target date: {formatFeedCalendarDate(item.valid_until)}</dd> : null}
                        </div>
                        <div>
                          <dt className="font-semibold text-muted first-letter:uppercase">{scoreLabel(item)}</dt>
                          <dd className="mt-1 tabular-nums text-foreground">{item.signal_score.toFixed(2)}</dd>
                        </div>
                        {outcome ? (
                          <div>
                            <dt className="font-semibold text-muted">Outcome</dt>
                            <dd className="mt-1 text-foreground">{outcome}</dd>
                            {item.outcome_assessed_at ? (
                              <dd className="mt-1 text-muted">Assessed {formatDateTime(item.outcome_assessed_at)}</dd>
                            ) : item.outcome_next_review_at || item.outcome_due_at ? (
                              <dd className="mt-1 text-muted">
                                {item.outcome_status === "retry_scheduled" ? "Recheck from" : item.outcome_status === "scheduled" ? "Review available from" : "Review eligible since"} {formatDateTime(item.outcome_next_review_at ?? item.outcome_due_at)}
                              </dd>
                            ) : null}
                            {item.outcome_notes ? <dd className="mt-1 leading-relaxed text-muted">{item.outcome_notes}</dd> : null}
                          </div>
                        ) : null}
                        {sources.length ? (
                          <div className="sm:col-span-2">
                            <dt className="font-semibold text-muted">Sources</dt>
                            {sources.slice(0, 3).map((source) => (
                              <dd key={source.raw_evidence_id} className="mt-2 min-w-0">
                                <span className="font-medium text-foreground">{source.source_name}</span>
                                <span className="text-muted"> · {readableMachineText(source.origin_label) || source.source_type.replaceAll("_", " ")}</span>
                                <SourceProvenanceLinks
                                  evidenceId={source.raw_evidence_id}
                                  sourceName={source.source_name}
                                  sourceType={source.source_type}
                                  url={source.url}
                                  urlKind={source.url_kind}
                                  compact
                                  showUnavailable
                                />
                              </dd>
                            ))}
                          </div>
                        ) : null}
                      </dl>
                    </DeferredDisclosure>
                          </li>
                        );
                      })}
                    </ol>
                    {story.items.length > STORY_PREVIEW ? (
                      <button type="button" aria-expanded={expanded} className="w-full border-t border-line px-4 py-2 text-left text-xs font-medium text-action hover:underline" onClick={() => setExpandedStories((current) => { const next = new Set(current); if (next.has(story.key)) next.delete(story.key); else next.add(story.key); return next; })}>
                        {expanded ? "Show fewer" : `Show ${story.items.length - STORY_PREVIEW} more from this document`}
                      </button>
                    ) : null}
                  </article>
                );
              })
            )}
          </section>
        </section>

        <aside className="space-y-6 xl:sticky xl:top-[calc(var(--app-header-height)+1rem)] self-start xl:max-h-[calc(100vh-var(--app-header-height)-2rem)] xl:overflow-y-auto xl:pr-1">
          <DeferredDisclosure title="Knowledge change log" className="border border-line bg-panel p-4">
          <section>
            <div className="flex items-start justify-between gap-4">
              <div>
                <h2 className="text-sm font-bold text-muted">Knowledge changes</h2>
                <p className="mt-1 text-sm text-muted">Audit events when available; older rows are marked as derived.</p>
              </div>
              {knowledgeChanges ? (
                <span className="rounded-none border border-line px-2.5 py-1 text-xs font-bold text-muted">
                  {labelText(knowledgeChanges.changes.length)} latest
                </span>
              ) : null}
            </div>
            {changesWarning ? <p className="mt-2 text-sm text-caution">Could not refresh the knowledge change log. <button type="button" className="text-action underline" onClick={retry}>Retry</button></p> : null}
            {knowledgeChanges ? (
              <div className="mt-4 space-y-4">
                <div className="grid grid-cols-3 gap-2">
                  <KnowledgeCount label="Facts" active={knowledgeChanges.active_facts} deprecated={knowledgeChanges.deprecated_facts} />
                  <KnowledgeCount label="Claims" active={knowledgeChanges.active_claims} deprecated={knowledgeChanges.deprecated_claims} />
                  <KnowledgeCount label="Events" active={knowledgeChanges.active_events} deprecated={knowledgeChanges.deprecated_events} />
                </div>
                <div className="space-y-2">
                  {knowledgeChanges.changes.slice(0, 6).map((change) => {
                    const openable = isOpenableChange(change);
                    return (
                    <div key={`${change.change_id ?? "derived"}:${change.node_type}:${change.id}:${change.change_type}`} className="border border-line px-3 py-2">
                      <div className="mb-1 flex flex-wrap items-center gap-2">
                        <span className={`rounded-none border px-2 py-0.5 text-xs font-bold ${getChangeTone(change.change_type)}`}>
                          {labelText(change.change_type)}
                        </span>
                        <span className="text-xs font-bold text-muted">{labelText(change.node_type)}</span>
                        <span className="rounded-none border border-slate-200 px-2 py-0.5 text-xs font-bold text-muted dark:border-slate-700">
                          {labelText(change.change_source === "audit_event" ? "audit" : "derived")}
                        </span>
                        <span className="ml-auto text-xs text-muted">{formatDateTime(change.changed_at)}</span>
                      </div>
                      <p className="line-clamp-2 text-xs leading-relaxed text-foreground">{change.text}</p>
                      {change.reason ? (
                        <p className="mt-1 line-clamp-1 text-xs text-muted">{change.reason}</p>
                      ) : null}
                      {change.deprecated_reason ? (
                        <p className="mt-1 line-clamp-1 text-xs text-caution">{change.deprecated_reason}</p>
                      ) : null}
                      {change.actor ? (
                        <p className="mt-1 text-xs text-muted">{labelText(change.actor.replaceAll("_", " "))}</p>
                      ) : null}
                      {openable ? <Link href={knowledgeRecordHref(change.node_type, change.id)} prefetch={false} className="mt-2 inline-block text-xs text-action hover:underline">Open in Knowledge</Link> : null}
                    </div>
                  );
                  })}
                </div>
              </div>
            ) : changesWarning ? null : <p role="status" className="mt-4 text-sm text-muted">Loading knowledge changes…</p>}
          </section>
          </DeferredDisclosure>

          <DeferredDisclosure title="Add a note or URL" className="border border-line bg-panel p-4" contentClassName="mt-3 space-y-6">
          {error ? <WorkspaceState kind="error" title="Could not save the source" description={error} compact /> : null}
          <section className="rounded-lg border border-line bg-panel p-6">
            <h2 className="text-sm font-bold text-muted mb-4">Add research note</h2>
            <form onSubmit={handleNoteSubmit} className="space-y-4">
              <select value={selectedSourceId} onChange={(e) => setSelectedSourceId(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-line-strong bg-white dark:bg-slate-900">
                <option value="">Manual Research Inbox</option>
                {sources.map((source) => (
                  <option key={source.id} value={source.id}>{readableMachineText(source.name)} ({readableMachineText(source.source_type)})</option>
                ))}
              </select>
              <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Title" className="w-full px-3 py-2 rounded-lg border border-line-strong bg-white dark:bg-slate-900" />
              <textarea value={content} onChange={(e) => setContent(e.target.value)} rows={10} placeholder="Paste notes, article text, or transcript excerpts here." className="w-full px-3 py-2 rounded-lg border border-line-strong bg-white dark:bg-slate-900" />
              <button disabled={saving || !content.trim()} className="w-full rounded-lg bg-sky-600 px-4 py-2 text-white disabled:opacity-50">
                {saving ? "Processing..." : "Store and Extract"}
              </button>
            </form>
          </section>

          <section className="rounded-lg border border-line bg-panel p-6">
            <h2 className="text-sm font-bold text-muted mb-4">Add a web page</h2>
            <form
              onSubmit={async (e) => {
                e.preventDefault();
                setSaving(true);
                setError(null);
                try {
                  const response = await fetch(`${API_BASE}/ingestion/url`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                      url: urlValue,
                      title: urlTitle || null,
                      source_id: selectedSourceId || null,
                      source_item_type: "web_research",
                    }),
                  });
                  if (!response.ok) {
                    throw new Error(await response.text());
                  }
                  setUrlTitle("");
                  setUrlValue("");
                  retry();
                } catch (err) {
                  setError(err instanceof Error ? err.message : "Could not add the page.");
                } finally {
                  setSaving(false);
                }
              }}
              className="space-y-4"
            >
              <input value={urlTitle} onChange={(e) => setUrlTitle(e.target.value)} placeholder="Optional title override" className="w-full px-3 py-2 rounded-lg border border-line-strong bg-white dark:bg-slate-900" />
              <input value={urlValue} onChange={(e) => setUrlValue(e.target.value)} placeholder="https://example.com/article" className="w-full px-3 py-2 rounded-lg border border-line-strong bg-white dark:bg-slate-900" />
              <button disabled={saving || !urlValue.trim()} className="w-full rounded-lg border border-sky-300 bg-sky-50 px-4 py-2 text-action-strong dark:border-sky-800 dark:bg-sky-950/40 disabled:opacity-50">
                {saving ? "Fetching..." : "Fetch, Store, and Extract"}
              </button>
            </form>
          </section>

          <section className="rounded-lg border border-line bg-panel p-6">
            <h2 className="text-sm font-bold text-muted mb-3">Research discipline</h2>
            <p className="text-sm text-muted">Every note is saved as evidence first, then read into claims, facts and events, with its source kept.</p>
            <Link href="/sources" className="mt-3 inline-block text-sm text-action">Manage trusted sources</Link>
          </section>
          </DeferredDisclosure>
        </aside>
      </main>
    </div>
  );
}
