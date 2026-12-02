"use client";

import { labelText } from "@/lib/formatting";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";

import AppNav from "@/components/AppNav";
import QuestionBacklog from "@/components/QuestionBacklog";
import PageHeader from "@/components/PageHeader";
import WorkspaceState, { WorkspaceSkeleton } from "@/components/WorkspaceState";
import Link from "next/link";
import ReviewItemActions, { reviewFixLink } from "@/components/ReviewItemActions";
import { groupReviewItems } from "@/lib/review-groups";
import { reviewItemKind, reviewPriority, reviewTag } from "@/lib/review-labels";
import ReviewDomainFilters, { reviewDomain, reviewDomainLabel, reviewPagePath, reviewSelectionKey } from "@/components/ReviewDomainFilters";
import { isRecordId, reviewResearchQuestion, reviewSubject, selectReviewContext } from "@/lib/workflows";
import { API_BASE, apiFetch, ProfileListItem, ReviewDomain, ReviewQueueCounts, ReviewQueueItem, ReviewQueuePage, VerificationResult } from "@/lib/api";

/** Profiles, the domain's first queue page, and a linked item not on that page. */
async function readReviewWorkspace(domain: ReturnType<typeof reviewDomain>, requestedId: string | null) {
  const [items, page] = await Promise.all([
    apiFetch<ProfileListItem[]>("/profiles"),
    apiFetch<ReviewQueuePage>(reviewPagePath(domain)),
  ]);
  const linkedItem = isRecordId(requestedId) && !page.items.some(item => item.id === requestedId)
    ? await apiFetch<ReviewQueueItem | null>(`/review/queue/${requestedId}`) : null;
  return { items, page, linkedItem };
}

export default function VerificationPage() {
  return <Suspense fallback={<><AppNav active="review" /><main className="workspace-frame py-6"><WorkspaceSkeleton label="Loading review workspace" rows={4} /></main></>}><VerificationWorkspace /></Suspense>;
}

function VerificationWorkspace() {
  const searchParams = useSearchParams();
  const targetKey = searchParams.toString();
  const selectionKeyRef = useRef<string | null>(null);
  const workspaceRequestRef = useRef(0);
  const [profiles, setProfiles] = useState<ProfileListItem[]>([]);
  const [queue, setQueue] = useState<ReviewQueueItem[]>([]);
  const [visibleQueueCount, setVisibleQueueCount] = useState(8);
  const [queueTotal, setQueueTotal] = useState(0);
  const [queueCounts, setQueueCounts] = useState<ReviewQueueCounts>({ investment: 0, portfolio_data: 0 });
  const [typeCounts, setTypeCounts] = useState<Record<string, number>>({});
  const [loadedDomain, setLoadedDomain] = useState<ReviewDomain | null>(null);
  const [queueOffset, setQueueOffset] = useState(0);
  const [loadingMore, setLoadingMore] = useState(false);
  const [selectedId, setSelectedId] = useState("");
  const [selectedSubjectId, setSelectedSubjectId] = useState("");
  const [selectedSubjectType, setSelectedSubjectType] = useState("entity");
  const [selectedSubjectName, setSelectedSubjectName] = useState("");
  const [contextNotice, setContextNotice] = useState<string | null>(null);
  const [challengeText, setChallengeText] = useState("Are you sure? Re-check contradictions, missing evidence, and whether the current stance should change.");
  const [result, setResult] = useState<VerificationResult | null>(null);
  // The view the last load settled on; loading means it is not the one asked for.
  const [settledKey, setSettledKey] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const loading = refreshing || settledKey !== targetKey;
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [expandedSignals, setExpandedSignals] = useState<Record<string, boolean>>({});

  const loadWorkspace = useCallback(() => {
    const request = ++workspaceRequestRef.current;
    const params = new URLSearchParams(targetKey);
    const domain = reviewDomain(params.get("domain") ?? "investment");
    const selectionKey = reviewSelectionKey(targetKey);
    return readReviewWorkspace(domain, params.get("item_id")).then(({ items, page, linkedItem }) => {
      const queueItems = page.items;
      if (request !== workspaceRequestRef.current) return;
      setProfiles(items);
      setQueue(queueItems);
      setQueueTotal(page.total);
      setQueueCounts(page.counts);
      setTypeCounts(page.type_counts ?? {});
      setLoadedDomain(domain);
      setVisibleQueueCount(8);
      setQueueOffset(queueItems.length);
      if (selectionKeyRef.current !== selectionKey) {
        selectionKeyRef.current = selectionKey;
        const context = selectReviewContext(items, linkedItem ? [...queueItems, linkedItem] : queueItems, new URLSearchParams(targetKey));
        const subject = context.subject;
        const selected = context.profile;
        setSelectedId(selected?.id ?? "");
        setSelectedSubjectId(selected?.subject_id ?? subject?.subject_id ?? "");
        setSelectedSubjectType(selected?.subject_type ?? subject?.subject_type ?? "entity");
        setSelectedSubjectName(selected?.subject_name ?? subject?.subject_name ?? "");
        setResult(null);
        if (context.question) setChallengeText(context.question);
        setContextNotice(context.notice);
        setError(null);
      }
      setLoaded(true);
      setLoadError(null);
    }, (err) => {
      if (request !== workspaceRequestRef.current) return;
      setLoadError(`${reviewDomainLabel(domain)} reviews could not be loaded. ${err instanceof Error ? err.message : "Unable to load the review workspace."}`);
    }).finally(() => {
      if (request !== workspaceRequestRef.current) return;
      setSettledKey(targetKey);
      // A "show more" from the previous view is superseded by this load.
      setLoadingMore(false);
    });
  }, [targetKey]);

  useEffect(() => {
    void loadWorkspace();
    return () => { workspaceRequestRef.current += 1; };
  }, [loadWorkspace]);

  useEffect(() => {
    if (loaded && window.location.hash === "#manual-challenge") {
      document.getElementById("manual-challenge")?.scrollIntoView({ block: "start" });
    }
  }, [loaded, targetKey]);

  async function refreshQueue() {
    setError(null);
    setRefreshing(true);
    try {
      await apiFetch<ReviewQueueItem[]>("/review/queue/refresh", { method: "POST" });
      await loadWorkspace();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to refresh review queue.");
    } finally {
      setRefreshing(false);
    }
  }

  // Repeated identical checks show as one entry; paging counts entries, not items.
  const queueEntries = groupReviewItems(queue);
  const shownEntries = queueEntries.slice(0, visibleQueueCount);
  const shownItemCount = shownEntries.reduce((sum, entry) => sum + (entry.kind === "item" ? 1 : entry.items.length), 0);

  async function showMoreConcerns() {
    if (visibleQueueCount < queueEntries.length) {
      setVisibleQueueCount(current => current + 8);
      return;
    }
    const request = workspaceRequestRef.current;
    setLoadingMore(true);
    try {
      const page = await apiFetch<ReviewQueuePage>(reviewPagePath(loadedDomain, queueOffset));
      if (request !== workspaceRequestRef.current) return;
      setQueue(current => [...current, ...page.items.filter(item => !current.some(existing => existing.id === item.id))]);
      setQueueOffset(current => current + page.items.length);
      setQueueTotal(page.items.length ? page.total : queueOffset);
      setQueueCounts(page.counts);
      setVisibleQueueCount(current => current + 8);
      setLoadError(null);
    } catch (err) {
      if (request === workspaceRequestRef.current) setLoadError(err instanceof Error ? err.message : "Unable to load more concerns.");
    } finally {
      if (request === workspaceRequestRef.current) setLoadingMore(false);
    }
  }

  function handleProfileChange(value: string) {
    setResult(null);
    setError(null);
    setContextNotice(null);
    setSelectedId(value);
    const profile = profiles.find((item) => item.id === value);
    if (profile) {
      setSelectedSubjectId(profile.subject_id);
      setSelectedSubjectType(profile.subject_type);
      setSelectedSubjectName(profile.subject_name);
    }
  }

  function prepareChallenge(item: ReviewQueueItem) {
    const subject = reviewSubject(item);
    if (!subject) return;
    const profile = profiles.find(candidate => candidate.subject_id === subject.subject_id && candidate.subject_type === subject.subject_type);
    setSelectedId(profile?.id ?? "");
    setSelectedSubjectId(subject.subject_id);
    setSelectedSubjectType(subject.subject_type);
    setSelectedSubjectName(profile?.subject_name ?? item.item_label);
    setChallengeText(reviewResearchQuestion(item));
    setResult(null);
    setError(null);
    setContextNotice(null);
    window.requestAnimationFrame(() => document.getElementById("challenge-text")?.focus());
  }

  async function runVerification(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedSubjectId) return;
    setRunning(true);
    setError(null);
    setResult(null);
    try {
      const response = await fetch(`${API_BASE}/verification`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          subject_id: selectedSubjectId,
          subject_type: selectedSubjectType,
          trigger: "user_challenge",
          challenge_text: challengeText,
        }),
      });
      if (!response.ok) {
        throw new Error(await response.text());
      }
      setResult(await response.json());
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to run verification.");
    } finally {
      setRunning(false);
    }
  }

  const renderReviewItem = (item: ReviewQueueItem) => (
                  <div key={item.id} className="rounded-lg border border-line p-4">
                    <div className="flex items-center justify-between gap-4">
                      <div>
                        <p className="font-medium">{item.item_label}</p>
                        <p className="mt-1 text-xs text-muted">{reviewItemKind(item.item_type)}</p>
                      </div>
                      <span className="shrink-0 text-xs text-muted">
                        {reviewPriority(item.priority_score)}
                      </span>
                    </div>
                    <div className="mt-2 border border-line bg-panel-muted px-3 py-2 text-sm text-foreground">
                      Next step: {item.next_action}
                    </div>
                    <div className="mt-3 flex flex-wrap gap-2">
                      {item.signal_tags.map((tag) => (
                        <span
                          key={tag}
                          className="rounded-none border border-line px-2.5 py-1 text-xs text-muted"
                        >
                          {reviewTag(tag)}
                        </span>
                      ))}
                    </div>
                    <ReviewItemActions item={item} disabled={running} onChallenge={() => prepareChallenge(item)} onResolved={() => void refreshQueue()} />
                    <button
                      type="button"
                      onClick={() =>
                        setExpandedSignals((current) => ({
                          ...current,
                          [item.id]: !current[item.id],
                        }))
                      }
                      className="mt-3 text-xs font-medium text-action hover:underline"
                    >
                      {expandedSignals[item.id] ? "Hide rationale and signals" : "View rationale and signals"}
                    </button>
                    {expandedSignals[item.id] ? (
                      <div className="mt-3 space-y-3 border-t border-slate-200 pt-3 dark:border-slate-800">
                        <p className="break-words text-sm leading-6 text-foreground">
                          {item.why_now_summary}
                        </p>
                        <div className="flex flex-wrap gap-2 text-xs text-slate-400">
                          <span>What raised it:</span>
                          <span>contradicting evidence {item.contradiction_pressure.toFixed(1)}</span>
                          <span>thin research {item.coverage_weakness.toFixed(1)}</span>
                          <span>drift from the accepted view {item.thesis_drift.toFixed(1)}</span>
                        </div>
                      </div>
                    ) : null}
                  </div>
  );

  return (
    <div className="min-h-screen bg-background text-foreground font-sans">
      <AppNav active="review" />
      <main className="workspace-frame space-y-6 py-8">
          <PageHeader
            eyebrow="Decision quality"
            title="Review queue"
            description="Review investment uncertainty and portfolio data integrity. Receipt and reconciliation holds remain separate from research priorities."
            actions={loaded ? <a href="#manual-challenge" className="workspace-control">Challenge a view</a> : undefined}
          />
        <div className="grid min-w-0 grid-cols-1 items-start gap-6 xl:grid-cols-[minmax(0,1fr)_minmax(320px,400px)]">
        <section className="min-w-0 space-y-6">
          {contextNotice && <WorkspaceState kind="degraded" compact title="Review context changed" description={contextNotice} />}
          {!loaded && loading ? (
            <WorkspaceSkeleton label="Loading review queue" rows={4} />
          ) : !loaded && loadError ? (
            <WorkspaceState
              kind="error"
              title="Review workspace is unavailable"
              description={loadError}
              actionLabel="Retry"
              onAction={() => void loadWorkspace()}
            />
          ) : null}
          {loaded && loadError ? (
            <WorkspaceState
              kind="degraded"
              compact
              title="Review refresh is delayed"
              description={`${loadError} The last loaded ${reviewDomainLabel(loadedDomain)} queue remains available.`}
              actionLabel="Retry refresh"
              onAction={() => void loadWorkspace()}
            />
          ) : null}
          {loaded ? (
            <>
          <section className="rounded-lg border border-line bg-panel p-6">
            <div className="flex items-center justify-between gap-4">
              <div>
                <p className="mt-1 text-sm text-muted">
                  Investment reviews cover evidence and views. Portfolio data reviews cover receipts, posting holds and reconciliation. Priority is ordered within the selected view.
                </p>
              </div>
              <button disabled={loading || loadingMore} onClick={() => void refreshQueue()} className="rounded-lg border border-line-strong px-3 py-2 text-sm disabled:opacity-50">
                Refresh queue
              </button>
            </div>
            <ReviewDomainFilters domain={loadedDomain} counts={queueCounts} targetKey={targetKey} />
            {loading && <p role="status" className="mt-3 text-sm text-muted">Loading the requested view; the last loaded queue remains visible.</p>}
            <div className="mt-4 space-y-3">
              {queue.length === 0 ? (
                <WorkspaceState
                  kind="empty"
                  compact
                  title={`No pending ${loadedDomain === "portfolio_data" ? "portfolio data" : loadedDomain === "investment" ? "investment" : "review"} items`}
                  description="No reviews are currently queued in this view. This does not establish complete coverage, reconciled balances or an absence of risk."
                />
              ) : (
                shownEntries.map((entry) => entry.kind === "item" ? renderReviewItem(entry.item) : (
                  <details key={entry.key} className="border border-line p-4">
                    <summary className="cursor-pointer">
                      <span className="font-medium">{(typeCounts[entry.items[0].item_type] && entry.key === entry.items[0].item_type ? typeCounts[entry.items[0].item_type] : entry.items.length).toLocaleString()} {entry.key === entry.items[0].item_type ? "" : "items: "}{entry.label}</span>
                      <span className="mt-1 block text-sm text-muted">{entry.key === entry.items[0].item_type ? "One task, done on one screen." : "The same check for each."} Next step: {entry.items[0].next_action}</span>
                      {reviewFixLink(entry.items[0]) ? <Link href={reviewFixLink(entry.items[0])!.href} className="mt-3 inline-block border border-line px-3 py-2 text-xs font-medium text-action hover:border-line-strong">{reviewFixLink(entry.items[0])!.label}</Link> : null}
                    </summary>
                    <div className="mt-3 space-y-3">{entry.items.map((item) => renderReviewItem(item))}</div>
                  </details>
                ))
              )}
            </div>
            {queue.length > 0 && <div className="mt-4 flex flex-wrap items-center gap-4 text-sm text-muted">
              <p>Showing {shownItemCount} of {Math.max(queueTotal, queue.length)} concerns.</p>
              {(visibleQueueCount < queueEntries.length || queueOffset < queueTotal) && <button type="button" disabled={loading || loadingMore} onClick={() => void showMoreConcerns()} className="text-action underline disabled:opacity-50">{loadingMore ? "Loading concerns…" : "Show more concerns"}</button>}
            </div>}
          </section>

            </>
          ) : null}
          {error ? (
            <WorkspaceState kind="error" compact title="The requested review action failed" description={error} />
          ) : null}
        </section>
        <aside className="min-w-0 space-y-5" aria-label="Challenge a view">
          {loaded ? profiles.length === 0 && !selectedSubjectId ? (
            <p className="border border-line p-4 text-sm text-muted">
              Manual challenges test an accepted view against fresh evidence. They need a research profile for a company, position, or theme, and none exists yet. The queue on the left does not depend on them.
            </p>
          ) : (
            <form id="manual-challenge" onSubmit={runVerification} className="rounded-lg border border-line bg-panel p-6  space-y-4">
              <h2 className="text-sm font-bold text-muted">Manual challenge</h2>
              <p className="text-sm text-muted">{selectedSubjectId ? `Subject: ${selectedSubjectName || selectedSubjectType}. Review the question before running verification.` : "Choose the subject you want to verify."}</p>
              <label htmlFor="challenge-subject" className="block text-xs text-muted">Subject</label>
              <select id="challenge-subject" disabled={running} value={selectedId} onChange={(e) => handleProfileChange(e.target.value)} className={inputClass}>
                {!selectedId && <option value="">{selectedSubjectId ? selectedSubjectName || "Linked subject" : "Choose a subject"}</option>}
                {profiles.map((profile) => (
                  <option key={profile.id} value={profile.id}>
                    {profile.subject_name} ({profile.subject_type})
                  </option>
                ))}
              </select>
              <label htmlFor="challenge-text" className="block text-xs text-muted">Question to verify</label>
              <textarea id="challenge-text" disabled={running} value={challengeText} onChange={(e) => setChallengeText(e.target.value)} rows={8} className={inputClass} />
              <p className="text-xs text-muted">Preparing a challenge does not run it. Run verification uses your configured research provider.</p>
              <button disabled={running || !selectedSubjectId} className="w-full rounded-lg bg-sky-600 px-4 py-3 text-white disabled:opacity-50">
                {running ? "Verifying..." : "Run verification"}
              </button>
            </form>
          ) : null}

        <section>
          {!result ? (
            <p role={running ? "status" : undefined} className="text-sm leading-relaxed text-muted">{running ? "Checking the selected view against its evidence. The result will appear here." : "Verification results appear here after you run a challenge: whether the accepted view held, narrowed, or changed."}</p>
          ) : (
            <article className="rounded-lg border border-line bg-panel p-6  space-y-5">
              <div className="flex items-center justify-between gap-4">
                <div>
                  <h2 className="text-xl font-semibold tracking-tight">{result.subject_type}</h2>
                  <p className="mt-1 text-sm text-muted">{new Date(result.verified_at).toLocaleString()}</p>
                </div>
                <span className={`text-xs ${result.conclusion_changed ? "text-amber-500" : "text-emerald-500"}`}>
                  {labelText(result.conclusion_changed ? "conclusion changed" : "stance held")}
                </span>
              </div>
              <div className="grid grid-cols-2 gap-4 text-sm">
                <div className="rounded-lg border border-line p-4">
                  <p className="text-muted">Prior stance</p>
                  <p className="mt-1 font-medium">{result.prior_stance}</p>
                </div>
                <div className="rounded-lg border border-line p-4">
                  <p className="text-muted">Verified stance</p>
                  <p className="mt-1 font-medium">{result.verified_stance} · {result.confidence_band}</p>
                </div>
              </div>
              <div className="rounded-lg border border-line p-4">
                <p className="text-sm text-muted">Coverage status</p>
                <p className="mt-1 font-medium">{result.contradiction_coverage_status}</p>
                {result.missing_classes_found.length ? (
                  <p className="mt-2 text-sm text-muted">Missing: {result.missing_classes_found.join(", ")}</p>
                ) : null}
              </div>
              <div>
                <h3 className="text-sm font-bold text-muted">Reasoning</h3>
                <p className="mt-2 text-sm text-foreground">{result.change_reasoning}</p>
              </div>
              {result.what_would_falsify.length ? (
                <div>
                  <h3 className="text-sm font-bold text-muted">Falsifiers</h3>
                  <ul className="mt-2 space-y-2 text-sm text-foreground">
                    {result.what_would_falsify.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </article>
          )}
        </section>
          <QuestionBacklog />
        </aside>
        </div>
      </main>
    </div>
  );
}

const inputClass =
  "w-full rounded-lg border border-line-strong bg-white dark:bg-slate-900 px-4 py-3";
