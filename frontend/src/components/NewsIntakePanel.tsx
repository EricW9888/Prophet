"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { useWorkspaceReads } from "@/lib/workspace-reads";
import { researchHref } from "@/lib/workflows";
import { WorkspaceRead, WorkspaceSkeleton } from "@/components/WorkspaceState";
import HintMarker from "@/components/HintMarker";

type Feed = { id: string; name: string; url: string; enabled: boolean; status: string; error: string | null; last_checked_at: string | null; last_success_at: string | null; entry_count: number; new_count: number };
type Arrival = {
  id: string;
  title: string;
  url: string;
  feed_url: string;
  published_date: string | null;
  updated_date: string | null;
  observed_at: string;
  outcome: string;
  error: string | null;
  evidence_id: string | null;
  fetched_at: string | null;
  linked_at: string | null;
  evidence_saved_at: string | null;
  extraction_status: string | null;
  extracted_at: string | null;
  text_submitted_chars?: number | null;
  text_total_chars?: number | null;
};
type Intake = { enabled: boolean; pending_count: number; oldest_pending_at: string | null; poll_seconds: number; capture_seconds?: number; fetch_batch_size: number; lookback_hours: number; feeds: Feed[]; total: number; match_count: number | null; query: string; current_only: boolean; offset: number; items: Arrival[] };

function displayTime(value: string | null, missing = "Not checked") {
  if (!value) return missing;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Time unverified" : date.toLocaleString();
}

const outcomes: Record<string, string> = {
  observed: "Awaiting source fetch", fetching: "Fetching source", ingested_evidence: "Source captured",
  fetch_failed: "Fetch retry pending", fetch_retry_exhausted: "Fetch needs review",
  fetch_access_required: "Source requires sign-in",
  fetch_content_unavailable: "Source content unavailable",
  fetch_size_limit: "Source exceeds storage size limit",
  publication_unverified: "Publication time unverified", publication_outside_window: "Outside intake window",
  feed_update_outside_window: "Feed update outside intake window",
  superseded_by_feed_update: "Publisher updated this item",
};

const extractionLabels: Record<string, string> = {
  pending: "Awaiting extraction", running: "Extracting evidence", completed: "Evidence extracted",
  retry_scheduled: "Extraction retry pending", retry_exhausted: "Extraction needs review",
  blocked_missing_content: "Extraction needs source text", not_applicable: "Extraction not applicable",
};

function extractionDetails(item: Arrival) {
  if (!item.extraction_status) return null;
  const status = extractionLabels[item.extraction_status] || item.extraction_status.replaceAll("_", " ");
  const submitted = item.text_submitted_chars ?? 0;
  const total = item.text_total_chars ?? 0;
  if (submitted <= 0 || submitted >= total) return status;
  const stage = item.extraction_status === "pending" ? "More source text queued" : status;
  return `${stage} · ${submitted.toLocaleString()} of ${total.toLocaleString()} characters submitted for extraction`;
}

export default function NewsIntakePanel() {
  const [data, setData] = useState<Intake | null>(null);
  const [offset, setOffset] = useState(0);
  const [showAll, setShowAll] = useState(false);
  const [queryDraft, setQueryDraft] = useState("");
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const { read, status } = useWorkspaceReads<"news">();
  const load = useCallback((replace = true) => {
    const params = new URLSearchParams({ offset: String(offset), current_only: String(!showAll) });
    if (query) params.set("query", query);
    return read<Intake>("news", `/news-intake?${params}`, setData, replace);
  }, [offset, query, read, showAll]);
  const shownItems = data?.items.slice(0, data.current_only ? 5 : data.items.length) ?? [];
  const pageTotal = data?.match_count ?? data?.total ?? 0;
  const changingView = Boolean(status.news?.pending && data && (data.current_only === showAll || data.offset !== offset || (data.query ?? "") !== query));
  const feedNames = new Map(data?.feeds.map(feed => [feed.url, feed.name]));

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => { if (!document.hidden) void load(false); }, 60_000);
    return () => window.clearInterval(timer);
  }, [load]);

  async function changeFeed(feed: Feed) {
    setBusy(true); setError(null);
    try {
      await apiFetch(`/news-intake/feeds/${feed.id}`, { method: "PATCH", body: JSON.stringify({ enabled: !feed.enabled }) });
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : "Feed change failed."); }
    finally { setBusy(false); }
  }

  async function addFeed(event: React.FormEvent) {
    event.preventDefault(); setBusy(true); setError(null);
    try {
      await apiFetch("/news-intake/feeds", { method: "POST", body: JSON.stringify({ name, url }) });
      setName(""); setUrl(""); await load();
    } catch (e) { setError(e instanceof Error ? e.message : "Feed could not be added."); }
    finally { setBusy(false); }
  }

  return <section className="mb-6 border border-line bg-panel p-4" aria-label="Current news intake">
    <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
      <div className="flex items-center gap-2"><h2 className="font-semibold">Current news intake</h2>
        <HintMarker label="About news intake">Publisher headlines are provisional leads. Captured means the source page was fetched, not that its claims or portfolio impact were verified. Feed dates come from the publisher’s feed metadata. The discovery timestamp records when Prophet saw this version.</HintMarker>
      </div>
      <button type="button" className="workspace-control" disabled={status.news?.pending} onClick={() => void load()}>{status.news?.pending && data ? "Refreshing…" : "Refresh"}</button>
    </div>
    <WorkspaceRead name="news intake" state={status.news} retry={() => void load()} placeholder={<WorkspaceSkeleton label="Loading news intake" rows={5} />}>
      {data ? <>
        <p className="mb-3 text-sm text-muted">{data.enabled ? "Automatic intake on" : "Automatic intake off"} · {data.pending_count} in capture queue · {data.total} retained observations
          <HintMarker label="Intake coverage and backlog">The queue covers enabled feeds and discoveries from the past {data.lookback_hours} hours, including active fetches and retries. Paused feeds and older discoveries stay in history. Prophet checks feeds every {data.poll_seconds} seconds and tries up to {data.fetch_batch_size} queued source pages every {data.capture_seconds ?? data.poll_seconds} seconds. {data.oldest_pending_at ? `Oldest queued discovery ${displayTime(data.oldest_pending_at)}.` : "The capture queue is empty."} This feed set provides partial market coverage.</HintMarker>
        </p>
        <details className="mb-3 border border-line p-3">
          <summary className="cursor-pointer text-sm">Publisher feeds · {data.feeds.filter(f => f.enabled).length} enabled</summary>
          <div className="mt-3 space-y-3">{data.feeds.map(feed => <div key={feed.id} className="flex flex-wrap items-start justify-between gap-2 border-t border-line pt-2 text-sm">
            <div className="min-w-0"><a href={feed.url} target="_blank" rel="noreferrer" className="break-all text-action underline">{feed.name}</a>
              <p className={feed.status === "error" ? "text-red-400" : "text-muted"}>{feed.enabled ? feed.status === "ok" ? `${feed.entry_count} entries · ${feed.new_count} new on last check` : feed.status.replaceAll("_", " ") : "Paused"}</p>
              <p className="text-xs text-muted">Last checked {displayTime(feed.last_checked_at)} · last successful {displayTime(feed.last_success_at)}</p>
              {feed.error ? <p className="max-w-prose break-words text-red-400">{feed.error}</p> : null}
            </div><button type="button" disabled={busy} className="border border-line px-3 py-1 disabled:opacity-50" onClick={() => void changeFeed(feed)}>{feed.enabled ? "Pause" : "Resume"}</button>
          </div>)}</div>
          <form onSubmit={addFeed} className="mt-4 grid gap-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,2fr)_auto]">
            <input aria-label="Feed name" placeholder="Publisher name" required maxLength={120} className="min-w-0 border border-line bg-background px-2 py-2 text-sm" value={name} onChange={e => setName(e.target.value)} />
            <input aria-label="Feed URL" placeholder="RSS or Atom URL" required type="url" maxLength={2000} className="min-w-0 border border-line bg-background px-2 py-2 text-sm" value={url} onChange={e => setUrl(e.target.value)} />
            <button disabled={busy} className="border border-line px-3 py-1 text-sm disabled:opacity-50">Add feed</button>
          </form>
        </details>
        {error ? <p role="alert" className="mb-3 text-sm text-red-400">{error}</p> : null}
        <form className="mb-2 flex flex-wrap items-center gap-2" onSubmit={event => {
          event.preventDefault();
          setQuery(queryDraft.trim());
          setOffset(0);
          setShowAll(true);
        }}>
          <input type="search" aria-label="Search publisher observations" placeholder="Search by title, publisher feed, or URL" maxLength={200} className="min-w-0 flex-1 basis-56 border border-line bg-background px-2 py-2 text-sm" value={queryDraft} onChange={event => setQueryDraft(event.target.value)} />
          <button className="workspace-control" disabled={changingView}>Search</button>
        </form>
        <div className="min-h-5 text-xs text-muted" role="status">
          {changingView ? "Loading requested results…" : data.query ? `${pageTotal} ${pageTotal === 1 ? "match" : "matches"} for “${data.query}”` : null}
        </div>
        <div className="divide-y divide-line">{shownItems.map(item => <article key={item.id} className="py-3">
          <div className="flex flex-wrap items-start justify-between gap-2"><a className="min-w-0 flex-1 break-words text-sm font-medium text-action underline" href={item.url} target="_blank" rel="noreferrer">{item.title}</a>
            {item.evidence_id ? <Link className="text-sm text-action underline" href={`/sources/evidence/${item.evidence_id}`}>Evidence receipt</Link> : null}
            <Link className="text-sm text-action underline" href={researchHref(null, item.evidence_id
              ? "What changed in this source, what evidence would confirm or challenge it, and why does it matter?"
              : `Investigate this provisional publisher report: ${JSON.stringify(item.title)}. Source: ${item.url}. Check the original report, contrary evidence, publication and discovery times, and any material direct or indirect portfolio implications. Separate reported claims from confirmed facts and hypotheses.`, item.evidence_id)}>Research draft</Link>
          </div>
          <p className="mt-1 text-xs text-muted">{outcomes[item.outcome] || item.outcome.replaceAll("_", " ")} · Discovered {displayTime(item.observed_at)} · Feed date {displayTime(item.published_date, "Unknown")}{item.updated_date && <> · Feed updated {displayTime(item.updated_date)}</>}</p>
          <p className="mt-1 break-words text-xs text-muted">
            {[
              item.feed_url && `Feed: ${feedNames.get(item.feed_url) || item.feed_url}`,
              item.fetched_at && `Fetched ${displayTime(item.fetched_at)}`,
              item.linked_at && `Linked to saved evidence ${displayTime(item.linked_at)}`,
              item.evidence_saved_at && `Evidence saved ${displayTime(item.evidence_saved_at)}`,
              extractionDetails(item),
              item.extracted_at && displayTime(item.extracted_at),
            ].filter(Boolean).join(" · ")}
          </p>
          {item.error ? <p className="mt-1 break-words text-xs text-red-400">{item.error}</p> : null}
        </article>)}</div>
        {shownItems.length === 0 ? <p className="py-3 text-sm text-muted">{data.query ? "No publisher observations match your search." : data.current_only ? "No current publisher leads. Check feed status or browse retained observations." : "No publisher observations retained yet."}</p> : null}
        {(!data.current_only || data.total > 0) ? <button type="button" className="workspace-control mt-3" disabled={changingView} onClick={() => { setOffset(0); setQuery(""); setQueryDraft(""); setShowAll(data.current_only); }}>{data.current_only ? "Browse all retained observations" : "Show current leads"}</button> : null}
        {!data.current_only && pageTotal > 20 ? <div className="mt-3 flex flex-wrap items-center gap-3 text-sm">
          <button type="button" className="workspace-control" disabled={changingView || data.offset === 0} onClick={() => setOffset(Math.max(0, data.offset - 20))}>Previous</button>
          <span className="text-muted">{data.offset + 1}–{data.offset + data.items.length} of {pageTotal}</span>
          <button type="button" className="workspace-control" disabled={changingView || data.offset + 20 >= pageTotal} onClick={() => setOffset(data.offset + 20)}>Next</button>
        </div> : null}
      </> : null}
    </WorkspaceRead>
  </section>;
}
