"use client";

import { Suspense, useEffect, useMemo, useState, useSyncExternalStore } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";

import AppNav from "@/components/AppNav";
import ModelAttemptHistory from "@/components/ModelAttemptHistory";
import PageHeader from "@/components/PageHeader";
import ProviderStatusLine from "@/components/ProviderStatusLine";
import WorkspaceState, { WorkspaceSkeleton } from "@/components/WorkspaceState";
import AlertInbox from "@/components/AlertInbox";
import { AgentActionLogItem, apiFetch } from "@/lib/api";
import { activityStatus, activityTrigger, answeredByDetail, answeredByLine, foldSteps, groupRepeats, isStep, researchActivity, stepsLine, type Repeated, type Tone } from "@/lib/activity-feed";
import { formatUserLabel, readableMachineText } from "@/lib/formatting";
import { activityAlertsHref, isRecordId, modelWorkHref } from "@/lib/workflows";
import { actionLabel, jobLabel } from "@/lib/job-copy";

const SOURCES = ["all", "automation", "chat", "research"] as const;
const STATUSES = ["all", "ok", "processed_with_errors", "deferred", "rejected", "skipped", "no_new_knowledge", "no_new_evidence", "error", "empty_result", "blocked"] as const;
type FeedItem = AgentActionLogItem & {
  displaySource: string;
  displayTitle: string;
  displayStatus: ReturnType<typeof activityStatus>;
  displaySummary: string;
  evidenceId?: string | null;
  evidenceLabel?: string;
  /** Other records of the same research question, merged into this row. */
  related?: FeedItem[];
};

const TONE_DOT: Record<Tone, string> = {
  positive: "bg-positive",
  caution: "bg-caution",
  negative: "bg-negative",
  neutral: "bg-muted",
};

function timeOfDay(timestamp: string) {
  return new Date(timestamp).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function isResearchMiss(item: AgentActionLogItem) {
  return item.status === "empty_result" && ["research_loop", "external_research"].includes(item.action_type);
}

function questionId(item: AgentActionLogItem) {
  return typeof item.metadata?.question_id === "string" ? item.metadata.question_id : null;
}

function activityRepeatKey(item: FeedItem) {
  if (item.metadata?.briefing_publication) return item.id;
  // Steps done by different models are not one repeated step.
  return JSON.stringify([item.source, item.action_type, item.status, item.displayTitle, item.displaySummary, item.evidenceId, questionId(item), answeredByLine(item.metadata)]);
}

function mergeRelatedActions(items: AgentActionLogItem[]): FeedItem[] {
  const merged: FeedItem[] = [];
  const consumed = new Set<number>();
  for (let index = 0; index < items.length; index += 1) {
    if (consumed.has(index)) continue;
    const item = items[index];
    const next = items[index + 1];
    if (
      next &&
      isResearchMiss(item) &&
      isResearchMiss(next) &&
      questionId(item) &&
      questionId(item) === questionId(next)
    ) {
      merged.push(displayed({
        ...item,
        id: `${item.id}:${next.id}`,
        source: "research",
        action_type: "research_attempt",
        metadata: {
          ...item.metadata,
          paired_actions: [item.action_type, next.action_type],
        },
      }));
      index += 1;
      continue;
    }
    // One research operation logs a research-loop record and an external-
    // research record for the same question, sometimes with steps between
    // them; they read as one row.
    const partners = questionId(item) && !isStep(item) ? partnerIndexes(items, index, consumed) : [];
    if (partners.length) {
      partners.forEach((partner) => consumed.add(partner));
      merged.push({ ...displayed(item), related: partners.map((partner) => displayed(items[partner])) });
      continue;
    }
    merged.push(displayed(item));
  }
  return merged;
}

/** One research operation writes both of its records within about a minute. */
const SAME_OPERATION_MS = 5 * 60 * 1000;

/**
 * The other results about the same question written within a few minutes,
 * however many unrelated entries arrived in between. One research operation
 * writes three: the loop's record, its verdict on the question, and the
 * captured source.
 */
function partnerIndexes(items: AgentActionLogItem[], index: number, consumed: Set<number>): number[] {
  const id = questionId(items[index]);
  const at = Date.parse(items[index].timestamp);
  const found: number[] = [];
  for (let other = index + 1; other < items.length; other += 1) {
    if (Math.abs(at - Date.parse(items[other].timestamp)) > SAME_OPERATION_MS) break;
    if (!consumed.has(other) && !isStep(items[other]) && questionId(items[other]) === id) found.push(other);
  }
  return found;
}

function displayed(item: AgentActionLogItem): FeedItem {
  const research = item.source === "research" ? researchActivity(item) : null;
  return {
    ...item,
    displaySource: jobLabel(item.source),
    displayTitle: research?.title ?? (item.subject_name || actionLabel(item.action_type, item.source)),
    displayStatus: research?.status ?? activityStatus(item.status),
    displaySummary: research ? research.summary ?? "" : readableMachineText(item.summary),
    evidenceId: research?.evidenceId,
    evidenceLabel: research?.evidenceLabel,
  };
}

export default function ActivityPage() {
  return <Suspense fallback={<><AppNav active="activity" /><main className="workspace-frame py-8"><WorkspaceSkeleton label="Loading activity" rows={4} /></main></>}><ActivityWorkspace /></Suspense>;
}

const ACTIVITY_SECTIONS = [
  { id: "log", label: "Work log", href: "/activity" },
  { id: "alerts", label: "Alerts", href: activityAlertsHref },
  { id: "model-work", label: "Model work", href: modelWorkHref },
] as const;

function subscribeToActivityHash(listener: () => void) {
  window.addEventListener("hashchange", listener);
  return () => window.removeEventListener("hashchange", listener);
}

function ActivityWorkspace() {
  const params = useSearchParams();
  const hash = useSyncExternalStore(subscribeToActivityHash, () => window.location.hash.slice(1), () => "");
  const requested = params.get("view") ?? hash;
  const section = ACTIVITY_SECTIONS.find(({ id }) => id === requested) ?? ACTIVITY_SECTIONS[0];

  return (
    <div className="min-h-screen bg-background text-foreground">
      <AppNav active="activity" />
      <main className="workspace-frame py-8">
        <PageHeader title="Activity" />
        <nav aria-label="Activity sections" className="my-4 flex flex-wrap gap-2 border-b border-line pb-3">
          {ACTIVITY_SECTIONS.map(({ id, label, href }) => (
            <Link key={id} href={href} aria-current={section.id === id ? "page" : undefined}
              className={`workspace-control ${section.id === id ? "border-action text-action" : ""}`} prefetch={false}>{label}</Link>
          ))}
        </nav>
        {section.id === "alerts" ? <AlertInbox /> : section.id === "model-work" ? (
          <div className="space-y-4">
            <ModelAttemptHistory />
            <ProviderStatusLine />
          </div>
        ) : <ActivityLog sessionId={params.get("session_id")} />}
      </main>
    </div>
  );
}

function ActivityLog({ sessionId }: { sessionId: string | null }) {
  const [items, setItems] = useState<AgentActionLogItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [source, setSource] = useState<(typeof SOURCES)[number]>("all");
  const [status, setStatus] = useState<(typeof STATUSES)[number]>("all");
  const [includeRoutine, setIncludeRoutine] = useState(false);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      setLoading(true);
      setError(null);
      try {
        // Steps fold into one line each, so a longer window stays readable.
        const params = new URLSearchParams({ limit: "400", include_routine: String(includeRoutine) });
        if (source !== "all") params.set("source", source);
        if (status !== "all") params.set("status", status);
        if (sessionId) params.set("session_id", sessionId);
        const result = await apiFetch<AgentActionLogItem[]>(`/activity/agent?${params.toString()}`);
        if (!cancelled) {
          setItems(result);
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : "Unable to load activity.");
        }
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    }
    void load();
    const interval = window.setInterval(load, 8000);
    return () => {
      cancelled = true;
      window.clearInterval(interval);
    };
  }, [source, status, sessionId, includeRoutine]);

  const normalizedItems = useMemo(() => mergeRelatedActions(items), [items]);

  const groups = useMemo(() => {
    const byDay = new Map<string, FeedItem[]>();
    for (const item of normalizedItems) {
      const key = new Date(item.timestamp).toLocaleDateString([], {
        month: "short",
        day: "numeric",
        year: "numeric",
      });
      const current = byDay.get(key) ?? [];
      current.push(item);
      byDay.set(key, current);
    }
    return Array.from(byDay.entries());
  }, [normalizedItems]);

  return (
    <section aria-label="Work log">
        {sessionId ? (
          <p className="mb-3 text-sm text-muted">Showing activity from the linked chat. <Link href="/activity" className="text-action underline">Show all work</Link></p>
        ) : null}
        <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="Activity source"
              value={source}
              onChange={(event) => setSource(event.target.value as (typeof SOURCES)[number])}
              className="rounded-none border border-line-strong bg-white px-4 py-2 text-sm dark:bg-slate-950"
            >
              {SOURCES.map((value) => (
                <option key={value} value={value}>
                  {value === "all" ? "All sources" : jobLabel(value)}
                </option>
              ))}
            </select>
            <select
              aria-label="Activity status"
              value={status}
              onChange={(event) => setStatus(event.target.value as (typeof STATUSES)[number])}
              className="rounded-none border border-line-strong bg-white px-4 py-2 text-sm dark:bg-slate-950"
            >
              {STATUSES.map((value) => (
                <option key={value} value={value}>
                  {value === "all" ? "All statuses" : formatUserLabel(value)}
                </option>
              ))}
            </select>
            <label className="inline-flex items-center gap-2 px-2 text-sm text-muted">
              <input type="checkbox" checked={includeRoutine} onChange={(event) => setIncludeRoutine(event.target.checked)} />
              Include routine refreshes
            </label>
        </div>

        {error && items.length > 0 ? (
          <WorkspaceState
            kind="degraded"
            title="Activity refresh is delayed"
            description={`${error} The last successfully loaded activity remains visible, and Prophet will retry automatically.`}
            compact
            className="mt-8"
          />
        ) : null}

        {loading && items.length === 0 ? (
          <WorkspaceState
            kind="loading"
            title="Loading recent activity"
            description="Prophet is collecting dated research, reasoning, and automation actions."
            className="mt-8 min-h-48"
          />
        ) : error && items.length === 0 ? (
          <WorkspaceState
            kind="error"
            title="Activity unavailable"
            description={`${error} Prophet will retry automatically.`}
            className="mt-8 min-h-48"
          />
        ) : groups.length === 0 ? (
          <WorkspaceState
            kind="empty"
            title="No activity matches this view"
            description="Change the source or status filters, or return after Prophet has completed more work."
            className="mt-8 min-h-48"
          />
        ) : null}

        <div className="mt-8 space-y-8">
          {groups.map(([day, dayItems]) => (
            <section key={day} aria-label={day}>
              <h2 className="mb-2 text-sm font-semibold text-foreground">{day}</h2>
              <ul className="divide-y divide-line border-y border-line">
                {foldSteps(
                  groupRepeats(dayItems, activityRepeatKey).map((repeat) => ({ ...repeat, status: repeat.item.status, source: repeat.item.source, action_type: repeat.item.action_type })),
                  (repeat) => repeat.count,
                ).map((run) =>
                  run.kind === "result" ? (
                    <ActivityRow key={run.item.item.id} {...run.item} />
                  ) : (
                    <li key={`steps-${run.items[0].item.id}`} className="py-2">
                      <details>
                        <summary className="grid cursor-pointer list-none grid-cols-[4.25rem_minmax(0,1fr)] gap-x-3 text-xs text-muted [&::-webkit-details-marker]:hidden">
                          <time dateTime={run.items[0].item.timestamp} className="leading-5 tabular-nums">{timeOfDay(run.items[0].item.timestamp)}</time>
                          <span className="min-w-0 truncate">{stepsLine(run.counts)}</span>
                        </summary>
                        <ul className="mt-2 divide-y divide-line border-t border-line">
                          {run.items.map((repeat) => <ActivityRow key={repeat.item.id} {...repeat} />)}
                        </ul>
                      </details>
                    </li>
                  ),
                )}
              </ul>
            </section>
          ))}
        </div>
    </section>
  );
}

function ActivityRow({ item, count, earliest }: Repeated<FeedItem>) {
  const state = item.displayStatus;
  const raw = item.source === "research" ? item.summary : null;
  const publication = item.metadata?.briefing_publication as {
    stories?: Array<{ evidence_id: string | null; title: string | null; statement: string | null; relevance_evidence_id?: string | null }>;
  } | undefined;
  const trigger = activityTrigger(item.metadata?.automation_trigger, item.source === "research" ? item.metadata?.trigger : null);
  const who = answeredByLine(item.metadata);
  const whoDetail = answeredByDetail(item.metadata);
  return (
    <li key={item.id} className="py-2">
      <details>
        <summary className="grid cursor-pointer list-none grid-cols-[4.25rem_minmax(0,1fr)] gap-x-3 gap-y-0.5 text-sm sm:grid-cols-[4.25rem_minmax(0,15rem)_minmax(0,1fr)] [&::-webkit-details-marker]:hidden">
          <time dateTime={item.timestamp} className="text-xs leading-5 text-muted tabular-nums">{timeOfDay(item.timestamp)}</time>
          <span className="min-w-0 truncate font-medium">{item.displayTitle}</span>
          <span className="col-start-2 flex min-w-0 items-start gap-2 text-muted sm:col-start-3 sm:items-center">
            <span aria-hidden="true" className={`mt-1.5 h-2 w-2 shrink-0 rounded-full sm:mt-0 ${TONE_DOT[state.tone]}`} />
            <span className="shrink-0">{state.label}</span>
            <span className="min-w-0 line-clamp-2 sm:line-clamp-1">{item.displaySummary}</span>
            {count > 1 ? <span className="shrink-0 tabular-nums">×{count}</span> : null}
            {who ? <span className="max-w-[16rem] shrink-0 truncate text-xs leading-5" title={whoDetail ?? who}>{who}</span> : null}
          </span>
        </summary>
        <div className="mt-2 space-y-2 text-sm sm:pl-[5.5rem]">
          {item.displaySummary ? <p className="leading-relaxed text-foreground">{item.displaySummary}</p> : null}
          {Array.isArray(publication?.stories) && publication.stories.length > 0 ? (
            <ul className="space-y-2">
              {publication.stories.map((story, index) => (
                <li className="min-w-0" key={story.evidence_id ?? index}>
                  <p className="break-words">{story.statement ?? story.title}</p>
                  {isRecordId(story.evidence_id) ? (
                    <Link className="text-action underline" href={`/sources/evidence/${story.evidence_id}`}>{story.title ?? "Open source record"}</Link>
                  ) : null}
                  {isRecordId(story.relevance_evidence_id) && story.relevance_evidence_id !== story.evidence_id ? (
                    <Link className="ml-2 text-action underline" href={`/sources/evidence/${story.relevance_evidence_id}`}>Evidence for relevance</Link>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : null}
          {item.related?.map((other) => (
            <p key={other.id} className="leading-relaxed text-muted">
              {timeOfDay(other.timestamp)} · {other.displayStatus.label}{other.displaySummary ? ` · ${other.displaySummary}` : ""}
              {other.evidenceId && other.evidenceId !== item.evidenceId ? <Link className="ml-2 text-action underline" href={`/sources/evidence/${other.evidenceId}`}>{other.evidenceLabel}</Link> : null}
            </p>
          ))}
          <p className="text-xs text-muted">
            {item.displaySource}
            {trigger ? ` · ran because ${trigger}` : ""}
            {whoDetail ? ` · ${whoDetail}` : ""}
            {count > 1 ? ` · happened ${count} times between ${timeOfDay(earliest)} and ${timeOfDay(item.timestamp)}` : ""}
          </p>
          {raw || Object.keys(item.metadata || {}).length > 0 ? (
            <details>
              <summary className="cursor-pointer text-xs text-action">Technical details</summary>
              {raw ? <p className="mt-2 whitespace-pre-wrap break-words text-xs leading-relaxed text-muted">{raw}</p> : null}
              {item.metadata && Object.keys(item.metadata).length > 0 ? (
                <pre className="mt-2 overflow-x-auto whitespace-pre-wrap text-xs leading-relaxed text-muted">
                  {JSON.stringify(item.metadata, null, 2)}
                </pre>
              ) : null}
            </details>
          ) : null}
        </div>
      </details>
      {item.evidenceId ? <Link className="ml-[5rem] inline-block py-1 text-xs font-medium text-action underline" href={`/sources/evidence/${item.evidenceId}`}>{item.evidenceLabel}</Link> : null}
    </li>
  );
}
