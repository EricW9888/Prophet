"use client";

import { labelText, safeFormatCurrency, withoutRecordIds } from "@/lib/formatting";
import { evidenceTitle } from "@/lib/opportunity-evidence";
import Link from "next/link";
import {
  AlertTriangle,
  ArrowUpRight,
  Check,
  ChevronDown,
  CircleDot,
  Clock3,
  Database,
  Eye,
  FlaskConical,
  LoaderCircle,
  Play,
  Plus,
  Settings2,
  Trash2,
  X,
} from "lucide-react";
import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNow } from "@/lib/use-now";

import { useWorkspaceReads } from "@/lib/workspace-reads";
import WorkspaceState from "@/components/WorkspaceState";
import AppNav from "@/components/AppNav";
import DeferredDisclosure from "@/components/DeferredDisclosure";
import FloatingNotice from "@/components/FloatingNotice";
import PageHeader from "@/components/PageHeader";
import RecordFields from "@/components/RecordFields";
import ListingUniversePanel, { type ListingCoverage } from "@/components/ListingUniversePanel";
import { DISCOVERY_RUN_TIMEOUT_MS } from "@/lib/request-timeouts";
import {
  apiFetch,
  AutomationStatus,
  DashboardSummary,
  IntegrationSettings,
  OpportunityCandidate,
  OpportunityDiscoveryRun,
  OpportunityUniverseImportPreview,
  OpportunityUniverseImportResult,
  OpportunityUniverseImportSource,
  OpportunityUniverseMember,
} from "@/lib/api";
import { formatWhen } from "@/lib/dates";

type WorkspaceTab = "queue" | "universe" | "runs";
type CandidateFilter =
  | "all"
  | "new"
  | "monitoring"
  | "shadow_tested"
  | "rejected"
  | "expired";

const candidateFilters: Array<{ value: CandidateFilter; label: string }> = [
  { value: "all", label: "All" },
  { value: "new", label: "New" },
  { value: "monitoring", label: "Monitoring" },
  { value: "shadow_tested", label: "Tested in a paper run" },
  { value: "rejected", label: "Rejected" },
  { value: "expired", label: "Expired" },
];

const fieldClass =
  "w-full rounded-md border border-line-strong bg-white px-3 py-2 text-sm text-foreground outline-none transition focus:border-slate-500 focus:ring-2 focus:ring-line dark:bg-slate-950 dark:focus:border-slate-500";

function formatDate(value?: string | null): string {
  if (!value) return "Not yet";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Unknown" : formatWhen(date);
}

function formatDuration(seconds: number): string {
  if (seconds % 86400 === 0) return `${seconds / 86400}d`;
  if (seconds % 3600 === 0) return `${seconds / 3600}h`;
  return `${Math.round(seconds / 60)}m`;
}

function displayValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "Not recorded";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value).replaceAll("_", " ");
}

function statusTone(status: string): string {
  if (status === "new") return "border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-900 dark:bg-blue-950/40 dark:text-blue-300";
  if (status === "monitoring") return "border-amber-200 bg-amber-50 text-caution dark:border-amber-900 dark:bg-amber-950/40";
  if (status === "shadow_tested") return "border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-300";
  return "border-slate-200 bg-panel-muted text-slate-600 dark:border-slate-700 dark:text-slate-300";
}

function EvidenceItem({ item, index }: { item: Record<string, unknown>; index: number }) {
  const title = evidenceTitle(item, index);
  const url = typeof item.url === "string" ? item.url : null;
  const detail = item.summary ?? item.text ?? item.claim ?? item.detail;
  const timestamp = item.public_time ?? item.as_of ?? item.captured_at ?? item.created_at;

  return (
    <li className="min-w-0 border-l-2 border-slate-200 pl-3 dark:border-slate-700">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <p className="min-w-0 break-words text-sm font-medium text-foreground">{title}</p>
        {url ? (
          <a
            href={url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 text-xs text-blue-600 hover:underline dark:text-blue-400"
          >
            Source <ArrowUpRight className="h-3 w-3" />
          </a>
        ) : null}
      </div>
      {detail != null && detail !== "" ? <div className="mt-1 break-words text-sm text-muted">{typeof detail === "object" ? <RecordFields value={detail} raw /> : displayValue(detail)}</div> : null}
      {timestamp ? <p className="mt-1 text-xs text-muted">{formatDate(String(timestamp))}</p> : null}
    </li>
  );
}

export default function OpportunitiesPage() {
  const now = useNow();
  const [tab, setTab] = useState<WorkspaceTab>("queue");
  const [filter, setFilter] = useState<CandidateFilter>("all");
  const [candidates, setCandidates] = useState<OpportunityCandidate[]>([]);
  const [universe, setUniverse] = useState<OpportunityUniverseMember[]>([]);
  const [listingCoverage, setListingCoverage] = useState<ListingCoverage | null>(null);
  const [importPreview, setImportPreview] = useState<OpportunityUniverseImportPreview | null>(null);
  const [runs, setRuns] = useState<OpportunityDiscoveryRun[]>([]);
  const [settings, setSettings] = useState<IntegrationSettings | null>(null);
  const [automation, setAutomation] = useState<AutomationStatus | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const detailRef = useRef<HTMLElement | null>(null);
  const [expandedRun, setExpandedRun] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [reviewReason, setReviewReason] = useState("");
  const [ticker, setTicker] = useState("");
  const [entityName, setEntityName] = useState("");
  const [priority, setPriority] = useState("0.5");
  const [shadowBasis, setShadowBasis] = useState<"cash_only" | "clone_portfolio">("cash_only");
  const [startingCash, setStartingCash] = useState("10000");
  const [cashSummary, setCashSummary] = useState<DashboardSummary | null>(null);

  const { read, status } = useWorkspaceReads<WorkspaceTab | "settings" | "automation" | "import" | "cash">();
  const importPreviewError = status.import?.error;
  const loading = !status[tab]?.ready && !status[tab]?.error;

  const loadState = useCallback(async () => {
    const requests = [
      read<OpportunityUniverseMember[]>("universe", "/opportunities/universe", setUniverse),
      read<OpportunityDiscoveryRun[]>("runs", "/opportunities/runs?limit=50", setRuns),
      read<AutomationStatus>("automation", "/automation/status", setAutomation),
    ];
    if (tab === "queue") {
      requests.push(read<OpportunityCandidate[]>("queue", "/opportunities/candidates?limit=500", data => {
        setCandidates(data);
        setSelectedId(current => current && data.some(candidate => candidate.id === current)
          ? current : data[0]?.id ?? null);
      }));
      requests.push(read<DashboardSummary>("cash", "/dashboard/summary", setCashSummary));
    } else if (tab === "universe") {
      requests.push(
        read<OpportunityUniverseImportPreview>("import", "/opportunities/universe/import-preview", setImportPreview),
        read<IntegrationSettings>("settings", "/integrations/settings", setSettings),
      );
    }
    await Promise.all(requests);
  }, [read, tab]);

  useEffect(() => {
    void loadState();
    const timer = window.setInterval(() => { if (!document.hidden) void loadState(); }, 30000);
    return () => window.clearInterval(timer);
  }, [loadState]);

  // The model rates each idea itself; when every rating is the same the number
  // ranks nothing, so it is not shown (2026-12-03: all seven read 100).
  const prioritiesDiffer = new Set(candidates.map((candidate) => candidate.priority_score)).size > 1;
  const filteredCandidates = useMemo(
    () => candidates.filter((candidate) => filter === "all" || candidate.status === filter),
    [candidates, filter],
  );
  const selected = candidates.find((candidate) => candidate.id === selectedId) ?? null;
  const latestRun = runs[0] ?? null;
  const job = automation?.jobs.find((item) => item.name === "opportunity_discovery");
  const dueCount = universe.filter((member) => {
    if (!member.enabled) return false;
    if (!member.next_inspection_at) return true;
    return new Date(member.next_inspection_at).getTime() <= now;
  }).length;

  function updateDiscoverySettings(
    field: keyof IntegrationSettings["opportunity_discovery"],
    value: boolean | number,
  ) {
    setSettings((current) =>
      current
        ? {
            ...current,
            opportunity_discovery: {
              ...current.opportunity_discovery,
              [field]: value,
            },
          }
        : current,
    );
  }

  async function saveDiscoverySettings() {
    if (!settings) return;
    setBusy("settings");
    setError(null);
    try {
      const updated = await apiFetch<IntegrationSettings>("/integrations/settings", {
        method: "PUT",
        body: JSON.stringify({ opportunity_discovery: settings.opportunity_discovery }),
      });
      setSettings(updated);
      setAutomation(await apiFetch<AutomationStatus>("/automation/status"));
      setNotice("Discovery controls saved and applied to the scheduler.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to save discovery controls.");
    } finally {
      setBusy(null);
    }
  }

  async function runDiscovery() {
    setBusy("run");
    setError(null);
    try {
      await apiFetch<AutomationStatus>(
        "/automation/run/opportunity_discovery",
        { method: "POST" },
        DISCOVERY_RUN_TIMEOUT_MS,
      );
      await loadState();
      setNotice("Discovery status updated. Review coverage, provider usage, and any new candidates.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to run opportunity discovery.");
    } finally {
      setBusy(null);
    }
  }

  async function reviewCandidate(status: "new" | "monitoring" | "rejected" | "expired") {
    if (!selected) return;
    setBusy(`review-${status}`);
    setError(null);
    try {
      const updated = await apiFetch<OpportunityCandidate>(
        `/opportunities/candidates/${selected.id}/review`,
        {
          method: "POST",
          body: JSON.stringify({ status, reason: reviewReason.trim() || null }),
        },
      );
      setCandidates((current) => current.map((item) => (item.id === updated.id ? updated : item)));
      setReviewReason(updated.review_reason ?? "");
      setNotice(`Candidate moved to ${displayValue(status)}.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to update candidate review state.");
    } finally {
      setBusy(null);
    }
  }

  async function startShadowTest() {
    if (!selected) return;
    setBusy("shadow");
    setError(null);
    try {
      const cash = shadowBasis === "cash_only" ? Number(startingCash) : undefined;
      const updated = await apiFetch<OpportunityCandidate>(
        `/opportunities/candidates/${selected.id}/shadow-test`,
        {
          method: "POST",
          body: JSON.stringify({ account_basis: shadowBasis, starting_cash: cash }),
        },
      );
      setCandidates((current) => current.map((item) => (item.id === updated.id ? updated : item)));
      setNotice("Paper-only shadow experiment started. No real holding or order was created.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to start shadow test.");
    } finally {
      setBusy(null);
    }
  }

  async function addUniverseMember(event: FormEvent) {
    event.preventDefault();
    setBusy("add-member");
    setError(null);
    try {
      await apiFetch<OpportunityUniverseMember>("/opportunities/universe", {
        method: "POST",
        body: JSON.stringify({
          ticker: ticker.trim().toUpperCase(),
          entity_name: entityName.trim() || null,
          priority: Number(priority),
          enabled: true,
        }),
      });
      setTicker("");
      setEntityName("");
      setPriority("0.5");
      await loadState();
      setNotice("Security added to the bounded discovery universe.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to add universe member.");
    } finally {
      setBusy(null);
    }
  }

  async function updateUniverseMember(
    member: OpportunityUniverseMember,
    update: { enabled?: boolean; priority?: number },
  ) {
    setBusy(`member-${member.id}`);
    setError(null);
    try {
      const updated = await apiFetch<OpportunityUniverseMember>(
        `/opportunities/universe/${member.id}`,
        { method: "PATCH", body: JSON.stringify(update) },
      );
      setUniverse((current) => current.map((item) => (item.id === updated.id ? updated : item)));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to update universe member.");
    } finally {
      setBusy(null);
    }
  }

  async function removeUniverseMember(member: OpportunityUniverseMember) {
    setBusy(`member-${member.id}`);
    setError(null);
    try {
      await apiFetch<void>(`/opportunities/universe/${member.id}`, { method: "DELETE" });
      setUniverse((current) => current.filter((item) => item.id !== member.id));
      setNotice(`${member.ticker} removed from the discovery universe.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to remove universe member.");
    } finally {
      setBusy(null);
    }
  }

  async function importUniverseSource(source: OpportunityUniverseImportSource) {
    setBusy(`import-${source}`);
    setError(null);
    try {
      const result = await apiFetch<OpportunityUniverseImportResult>(
        "/opportunities/universe/import",
        { method: "POST", body: JSON.stringify({ sources: [source] }) },
      );
      await loadState();
      setNotice(
        result.imported_count
          ? `${result.imported_count} eligible securities added. Existing priorities and paused states were preserved.`
          : "Every eligible security is already listed, with its source.",
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to import universe source.");
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="min-h-screen min-w-0 overflow-x-clip bg-background text-foreground">
      <AppNav active="opportunities" />
      {error ? <FloatingNotice tone="error" message={error} onDismiss={() => setError(null)} /> : null}
      {!error && notice ? <FloatingNotice tone="success" message={notice} onDismiss={() => setNotice(null)} /> : null}

      <main className="workspace-frame py-7">
        <PageHeader
          eyebrow="Research"
          title="Ideas"
          description="Candidates Prophet found in the companies you let it watch. Monitor one, reject it, or test it on paper before it affects a view."
          actions={(
            <>
            <button
              type="button"
              onClick={() => void runDiscovery()}
              disabled={busy === "run" || !(universe.some((item) => item.enabled) || (listingCoverage?.scope === "us_listed" && listingCoverage.eligible > 0))}
              className="inline-flex h-9 items-center gap-2 rounded-md bg-foreground px-3 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50 dark:text-slate-950 dark:hover:bg-white"
            >
              {busy === "run" ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />}
              Check due companies now
            </button>
            </>
          )}
        />


        <div className="flex flex-wrap gap-1 border-b border-line py-4">
          <div className="flex flex-wrap gap-1" role="tablist" aria-label="Opportunity workspace views">
          {([
            ["queue", "Queue"],
            ["universe", "Universe"],
            ["runs", "Run history"],
          ] as Array<[WorkspaceTab, string]>).map(([value, label]) => (
            <button
              key={value}
              type="button"
              role="tab"
              aria-selected={tab === value}
              onClick={() => setTab(value)}
              className={`rounded-md px-3 py-2 text-sm font-medium ${tab === value ? "bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-950" : "text-slate-500 hover:bg-slate-100 hover:text-slate-900 dark:hover:bg-slate-900 dark:hover:text-slate-100"}`}
            >
              {label}
            </button>
          ))}
          </div>
          <Link href="/opportunities/patterns" className="rounded-md px-3 py-2 text-sm font-medium text-slate-500 hover:bg-slate-100 hover:text-slate-900 dark:hover:bg-slate-900 dark:hover:text-slate-100">Pattern reviews</Link>
        </div>

        {status.universe?.ready && !universe.some((item) => item.enabled) && listingCoverage?.scope !== "us_listed" && (
          <p className="mt-4 rounded border border-line p-3 text-sm text-muted">
            Discovery needs an enabled universe. Open Universe to preview eligible holdings and watchlist names or add a security.
          </p>
        )}

        {/* How Prophet finds ideas: kept with the views about it, so the queue
            opens on the ideas themselves. Mounted on every tab, because the
            run button uses the scope's coverage. */}
        <div hidden={tab === "queue"} className="pt-4">
          <ListingUniversePanel onCoverage={setListingCoverage} />


          <section className="grid grid-cols-2 gap-px border-b border-line bg-line sm:grid-cols-4">
            {[
              ["Companies queued for research", status.universe?.ready ? `${universe.filter((item) => item.enabled).length} active of ${universe.length}` : "Unavailable"],
              ["Due for a check", status.universe?.ready ? String(dueCount) : "—"],
              ["Last check", latestRun ? `${latestRun.inspected_count} of ${latestRun.universe_size} companies checked` : status.runs?.ready ? "None yet" : "—"],
              ["Model cost of last check", latestRun ? `${latestRun.estimated_credits} estimated credits` : "Not recorded"],
            ].map(([label, value]) => (
              <div key={label} className="bg-panel-muted px-4 py-4">
                <p className="text-xs font-semibold text-muted">{labelText(label)}</p>
                <p className="mt-1 break-words text-sm font-semibold text-foreground">{value}</p>
              </div>
            ))}
          </section>
        </div>

        {status[tab]?.error ? (
          <WorkspaceState compact kind={status[tab]?.ready ? "degraded" : "error"} title="Could not load this discovery view" description={status[tab]?.error ?? ""} actionLabel="Retry" onAction={() => void loadState()} />
        ) : null}
        {tab === "universe" && status.settings?.error ? (
          <WorkspaceState compact kind="degraded" title="Discovery controls unavailable" description={status.settings.error} actionLabel="Retry" onAction={() => void loadState()} />
        ) : null}
        {loading ? (
          <div className="flex min-h-64 items-center justify-center text-sm text-muted">
            <LoaderCircle className="mr-2 h-4 w-4 animate-spin" /> Loading opportunity state
          </div>
        ) : null}

        {status.queue?.ready && tab === "queue" ? (
          <div className="grid min-h-[620px] min-w-0 grid-cols-1 gap-6 py-6 xl:grid-cols-[380px_minmax(0,1fr)]">
            <aside className="min-w-0 border-r-0 border-line xl:border-r xl:pr-6">
              <div className="flex max-w-full flex-wrap gap-1 pb-3" aria-label="Candidate status filters">
                {candidateFilters.map((item) => {
                  const count = candidates.filter((candidate) => item.value === "all" || candidate.status === item.value).length;
                  return (
                    <button
                      key={item.value}
                      type="button"
                      onClick={() => {
                        const nextCandidates = candidates.filter(
                          (candidate) => item.value === "all" || candidate.status === item.value,
                        );
                        setFilter(item.value);
                        setSelectedId(nextCandidates[0]?.id ?? null);
                        setReviewReason(nextCandidates[0]?.review_reason ?? "");
                      }}
                      className={`shrink-0 rounded-md border px-2.5 py-1.5 text-xs font-medium ${filter === item.value ? "border-slate-900 bg-slate-900 text-white dark:border-slate-100 dark:bg-slate-100 dark:text-slate-950" : "border-line bg-panel text-slate-600  dark:text-slate-300"}`}
                    >
                      {item.label} {count}
                    </button>
                  );
                })}
              </div>
              <div className="space-y-2">
                {filteredCandidates.length === 0 ? (
                  <div className="min-w-0 border border-dashed border-line-strong px-4 py-8 text-center">
                    <CircleDot className="mx-auto h-5 w-5 text-muted" />
                    <p className="mt-2 text-sm font-medium">No candidates in this state</p>
                    <p className="mt-1 break-words text-xs text-muted">Inspect Run history for completed coverage and any failures. A prepared subject becomes a candidate only after investigation.</p>
                  </div>
                ) : (
                  filteredCandidates.map((candidate) => (
                    <button
                      key={candidate.id}
                      type="button"
                      onClick={() => {
                        setSelectedId(candidate.id);
                        setReviewReason(candidate.review_reason ?? "");
                        // Below the wide layout the details sit under the whole list: bring them into view.
                        if (!window.matchMedia("(min-width: 1280px)").matches) {
                          requestAnimationFrame(() => detailRef.current?.scrollIntoView({ block: "start" }));
                        }
                      }}
                      className={`w-full border p-4 text-left transition ${selectedId === candidate.id ? "border-slate-900 bg-white dark:border-slate-100 dark:bg-slate-950" : "border-slate-200 bg-transparent hover:border-slate-400 dark:border-slate-800 dark:hover:border-slate-600"}`}
                    >
                      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                        <div className="min-w-0">
                          <p className="text-sm font-semibold text-blue-700 dark:text-blue-300">{candidate.ticker}</p>
                          <p className="mt-1 line-clamp-2 break-words text-sm font-medium">{candidate.title}</p>
                        </div>
                        {prioritiesDiffer ? <span className="shrink-0 text-xs text-muted">Priority <span className="text-sm font-semibold tabular-nums text-foreground">{Math.round(candidate.priority_score * 100)}</span></span> : null}
                      </div>
                      <div className="mt-3 flex flex-wrap items-center gap-2">
                        <span className={`rounded border px-2 py-0.5 text-xs font-medium ${statusTone(candidate.status)}`}>
                          {displayValue(candidate.status)}
                        </span>
                        {candidate.signal_stage ? <span className="text-xs text-muted">{displayValue(candidate.signal_stage)}</span> : null}
                      </div>
                      <p className="mt-3 line-clamp-2 break-words text-xs leading-5 text-muted">{withoutRecordIds(candidate.why_now)}</p>
                    </button>
                  ))
                )}
              </div>
            </aside>

            <section ref={detailRef} className={`min-w-0 scroll-mt-[calc(var(--app-header-height)+1rem)] ${filteredCandidates.length === 0 ? "hidden xl:block" : ""}`}>
              {!selected ? (
                <div className="flex min-h-64 items-center justify-center border border-dashed border-line-strong text-sm text-muted">Select a candidate to inspect its evidence and thesis.</div>
              ) : (
                <div className="min-w-0 space-y-6">
                  <header className="border-b border-line pb-5">
                    <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-sm font-semibold text-blue-700 dark:text-blue-300">{selected.ticker}</span>
                          <span className={`rounded border px-2 py-0.5 text-xs font-medium ${statusTone(selected.status)}`}>{displayValue(selected.status)}</span>
                          {selected.signal_stage ? <span className="text-xs text-muted">Stage: {displayValue(selected.signal_stage)}</span> : null}
                        </div>
                        <h2 className="mt-2 break-words text-xl font-semibold sm:text-2xl">{selected.title}</h2>
                        <p className="mt-2 text-xs text-muted">Captured {formatDate(selected.captured_at)} · expires {formatDate(selected.expires_at)}</p>
                      </div>
                      {prioritiesDiffer ? (
                        <div className="shrink-0 text-left sm:text-right">
                          <p className="text-xs font-semibold text-muted">Priority score</p>
                          <p className="mt-1 text-2xl font-semibold tabular-nums">{Math.round(selected.priority_score * 100)}</p>
                        </div>
                      ) : null}
                    </div>
                  </header>

                  <div className="grid gap-6 lg:grid-cols-2">
                    <section className="min-w-0">
                      <h3 className="text-xs font-semibold text-muted">Why now</h3>
                      <p className="mt-2 break-words text-sm leading-6 text-foreground">{withoutRecordIds(selected.why_now)}</p>
                    </section>
                    <section className="min-w-0">
                      <h3 className="text-xs font-semibold text-muted">Investable thesis</h3>
                      <p className="mt-2 break-words text-sm leading-6 text-foreground">{withoutRecordIds(selected.investable_thesis)}</p>
                    </section>
                    <section className="min-w-0">
                      <h3 className="text-xs font-semibold text-muted">Expected edge</h3>
                      <p className="mt-2 break-words text-sm leading-6 text-foreground">{withoutRecordIds(selected.expected_edge)}</p>
                    </section>
                  </div>

                  <dl className="grid gap-x-6 gap-y-3 border-y border-line py-4 text-sm sm:grid-cols-2">
                    <div>
                      <dt className="font-medium text-muted">Portfolio buying power now</dt>
                      <dd className="mt-1 tabular-nums">
                        <span>{status.cash?.error ? "Current balance unavailable" : cashSummary ? safeFormatCurrency(cashSummary.buying_power, 2) : "Loading balance…"}</span>
                        {status.cash?.error ? <button type="button" className="ml-2 text-action underline" onClick={() => void read<DashboardSummary>("cash", "/dashboard/summary", setCashSummary)}>Retry</button> : null}
                        <Link href="/positions" className="ml-2 text-action hover:underline">Open Portfolio</Link>
                      </dd>
                    </div>
                    <div>
                      <dt className="font-medium text-muted">Buying power used in this idea</dt>
                      <dd className="mt-1 tabular-nums">
                        <span>{selected.buying_power_at_capture == null ? "Unavailable in saved snapshot" : safeFormatCurrency(selected.buying_power_at_capture, 2)}</span>
                        {selected.buying_power_at_capture == null ? null : <span className="ml-2 text-xs text-muted">
                          {selected.cash_basis_at_capture === "cash_ledger" ? "Recorded ledger" : selected.cash_basis_at_capture === "settings" ? "Settings estimate at capture" : "Historical input · balance source unrecorded"}
                        </span>}
                      </dd>
                    </div>
                  </dl>

                  <div className="space-y-4">
                    <ListSection title="Falsification tests" items={selected.falsification_tests} tone="neutral" />
                    <DeferredDisclosure title="Model notes from capture" className="border border-line px-3 py-2" contentClassName="mt-3 grid gap-4 lg:grid-cols-3">
                      <section className="min-w-0">
                        <h3 className="text-xs font-semibold text-muted">Portfolio impact</h3>
                        <p className="mt-2 break-words text-sm leading-6">{withoutRecordIds(selected.portfolio_transmission)}</p>
                      </section>
                      <ListSection title="Assumptions" items={selected.assumptions} tone="warning" />
                      <ListSection title="Uncertainties" items={selected.uncertainties} tone="warning" />
                    </DeferredDisclosure>
                  </div>

                  <OutcomeSection observations={selected.observations} ticker={selected.ticker} />

                  <section>
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <h3 className="text-xs font-semibold text-muted">Evidence snapshot</h3>
                      <span className="text-xs text-muted">{selected.evidence_snapshot.length} items · {selected.evidence_refs.length} refs</span>
                    </div>
                    {selected.evidence_snapshot.length ? (
                      <ul className="mt-4 space-y-4">
                        {selected.evidence_snapshot.map((item, index) => <EvidenceItem key={`${displayValue(item.ref)}-${index}`} item={item} index={index} />)}
                      </ul>
                    ) : (
                      <p className="mt-3 border-l-2 border-red-300 pl-3 text-sm text-red-600 dark:text-red-400">No evidence snapshot is attached. This candidate should not be promoted or acted on.</p>
                    )}
                  </section>

                  <section className="grid gap-6 border-t border-line pt-6 lg:grid-cols-[minmax(0,1fr)_minmax(280px,0.7fr)]">
                    <div>
                      <label htmlFor="review-reason" className="text-xs font-semibold text-muted">Review note</label>
                      <textarea id="review-reason" rows={4} value={reviewReason} onChange={(event) => setReviewReason(event.target.value)} className={`${fieldClass} mt-2`} placeholder="Why this should be monitored, rejected, or revisited" />
                      {selected.status !== "shadow_tested" ? (
                        <div className="mt-3 flex flex-wrap gap-2">
                          <ActionButton icon={Eye} label="Monitor" busy={busy === "review-monitoring"} onClick={() => void reviewCandidate("monitoring")} />
                          <ActionButton icon={X} label="Reject" busy={busy === "review-rejected"} onClick={() => void reviewCandidate("rejected")} />
                          <ActionButton icon={Clock3} label="Expire" busy={busy === "review-expired"} onClick={() => void reviewCandidate("expired")} />
                          {selected.status !== "new" ? <ActionButton icon={CircleDot} label="Return to new" busy={busy === "review-new"} onClick={() => void reviewCandidate("new")} /> : null}
                        </div>
                      ) : null}
                    </div>
                    <div className="border-l-0 border-line lg:border-l lg:pl-6">
                      <div className="flex items-center gap-2">
                        <FlaskConical className="h-4 w-4" />
                        <h3 className="text-sm font-semibold">Paper-only test</h3>
                      </div>
                      {selected.shadow_experiment_id ? (
                        <div className="mt-3">
                          <p className="text-sm text-emerald-700 dark:text-emerald-300">A paper trading run for this idea is active or finished.</p>
                          <Link href="/shadow" className="mt-2 inline-flex items-center gap-1 text-sm text-blue-600 hover:underline dark:text-blue-400">Open paper trading <ArrowUpRight className="h-3 w-3" /></Link>
                        </div>
                      ) : (
                        <>
                          <div className="mt-3 grid grid-cols-2 gap-1 rounded-md border border-slate-200 p-1 dark:border-slate-700" role="group" aria-label="Paper account starting point">
                            {(["cash_only", "clone_portfolio"] as const).map((basis) => (
                              <button key={basis} type="button" onClick={() => setShadowBasis(basis)} className={`rounded px-2 py-1.5 text-xs font-medium ${shadowBasis === basis ? "bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-950" : "text-slate-500"}`}>{basis === "cash_only" ? "Cash only" : "Clone portfolio"}</button>
                            ))}
                          </div>
                          {shadowBasis === "cash_only" ? <input aria-label="Starting cash" type="number" min="1" value={startingCash} onChange={(event) => setStartingCash(event.target.value)} className={`${fieldClass} mt-2`} /> : null}
                          <button type="button" onClick={() => void startShadowTest()} disabled={busy === "shadow" || selected.status === "rejected" || selected.status === "expired" || (shadowBasis === "cash_only" && Number(startingCash) <= 0)} className="mt-2 inline-flex w-full items-center justify-center gap-2 rounded-md border border-foreground px-3 py-2 text-sm font-medium hover:bg-foreground hover:text-white disabled:cursor-not-allowed disabled:opacity-40 dark:hover:text-slate-950">
                            {busy === "shadow" ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <FlaskConical className="h-4 w-4" />} Start shadow test
                          </button>
                          <p className="mt-2 text-xs leading-5 text-muted">Creates a simulated account only. It cannot place a real order or add a real holding.</p>
                        </>
                      )}
                    </div>
                  </section>
                </div>
              )}
            </section>
          </div>
        ) : null}

        {status.universe?.ready && tab === "universe" ? (
          <div className="grid gap-8 py-6 lg:grid-cols-[minmax(320px,0.45fr)_minmax(0,1fr)]">
            <div className="space-y-6">
              <section className="border border-line bg-panel p-5">
                <div className="flex items-center gap-2"><Database className="h-4 w-4" /><h2 className="text-sm font-semibold">Build from Prophet</h2></div>
                <p className="mt-2 text-xs leading-5 text-muted">
                  Preview eligible active equities and ETFs from durable Prophet state, then import one source at a time. Imports are additive and never remove, re-enable, or reprioritize existing members.
                </p>
                <div className="mt-4 divide-y divide-line">
                  {importPreview?.source_summaries.map((source) => (
                    <div key={source.source_type} className="py-3 first:pt-0 last:pb-0">
                      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                        <div className="min-w-0">
                          <p className="text-sm font-medium">{source.label}</p>
                          <p className="mt-1 break-words text-xs text-muted">
                            {source.eligible_count} eligible · {source.existing_count} present · {source.missing_count} missing
                            {source.skipped_count ? ` · ${source.skipped_count} skipped` : ""}
                          </p>
                        </div>
                        <button
                          type="button"
                          onClick={() => void importUniverseSource(source.source_type)}
                          disabled={!source.missing_count || busy === `import-${source.source_type}`}
                          title={`Import missing securities from ${source.label}`}
                          className="inline-flex h-9 shrink-0 items-center gap-2 rounded-md border border-line-strong px-3 text-xs font-medium hover:border-slate-500 disabled:cursor-not-allowed disabled:opacity-40"
                        >
                          {busy === `import-${source.source_type}` ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Plus className="h-4 w-4" />}
                          Import {source.missing_count}
                        </button>
                      </div>
                      <details className="mt-2 text-xs">
                        <summary className="cursor-pointer select-none text-muted hover:text-slate-800 dark:hover:text-slate-200">
                          Review eligible securities
                        </summary>
                        <div className="mt-2 max-h-48 overflow-y-auto border-l border-line pl-3">
                          {importPreview.candidates
                            .filter((candidate) => candidate.origins.some((origin) => origin.source_type === source.source_type))
                            .map((candidate) => (
                              <div key={`${source.source_type}-${candidate.security_id}`} className="flex items-baseline justify-between gap-3 py-1.5">
                                <p className="min-w-0 truncate">
                                  <span className="font-semibold text-foreground">{candidate.ticker}</span>
                                  <span className="ml-2 text-muted">{candidate.entity_name}</span>
                                </p>
                                <span className="shrink-0 text-muted">
                                  {candidate.status === "present" ? "Present" : "Will add"}
                                </span>
                              </div>
                            ))}
                          {!source.eligible_count ? <p className="py-2 text-muted">No eligible stored securities.</p> : null}
                        </div>
                      </details>
                    </div>
                  ))}
                  {!importPreview && !importPreviewError ? <p className="py-3 text-xs text-muted">Loading import preview...</p> : null}
                  {importPreviewError ? <p className="py-3 text-xs text-red-600 dark:text-red-400">Import preview unavailable: {importPreviewError}</p> : null}
                </div>
                <p className="mt-4 border-t border-line pt-3 text-xs leading-5 text-muted">
                  Tracked positions include holdings, watchlists, and considering lists. Research catalog entries require an entity profile. Benchmark imports use only each benchmark&apos;s latest stored constituent snapshot.
                </p>
              </section>

              <form onSubmit={addUniverseMember} className="border border-line bg-panel p-5">
                <div className="flex items-center gap-2"><Plus className="h-4 w-4" /><h2 className="text-sm font-semibold">Add security</h2></div>
                <div className="mt-4 grid gap-3">
                  <input required value={ticker} onChange={(event) => setTicker(event.target.value)} className={fieldClass} placeholder="Ticker" aria-label="Ticker" />
                  <input value={entityName} onChange={(event) => setEntityName(event.target.value)} className={fieldClass} placeholder="Company name (optional)" aria-label="Company name" />
                  <label className="text-xs font-medium text-muted">Priority 0–1<input required type="number" min="0" max="1" step="0.05" value={priority} onChange={(event) => setPriority(event.target.value)} className={`${fieldClass} mt-1`} /></label>
                  <button disabled={busy === "add-member"} className="inline-flex items-center justify-center gap-2 rounded-md bg-foreground px-3 py-2 text-sm font-medium text-white disabled:opacity-50 dark:text-slate-950">{busy === "add-member" ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Plus className="h-4 w-4" />} Add to universe</button>
                </div>
              </form>

              {settings ? (
                <section className="border border-line bg-panel p-5">
                  <div className="flex items-center gap-2"><Settings2 className="h-4 w-4" /><h2 className="text-sm font-semibold">Discovery controls</h2></div>
                  <p className="mt-2 text-xs leading-5 text-muted">These limits apply to scheduled scans and are recorded on each run. Manual scans use the same per-run limits.</p>
                  <label className="mt-4 flex items-center justify-between gap-4 text-sm"><span>Scheduled discovery</span><input type="checkbox" checked={settings.opportunity_discovery.enabled} onChange={(event) => updateDiscoverySettings("enabled", event.target.checked)} className="h-4 w-4 accent-slate-900" /></label>
                  <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <NumberSetting label="Cadence (hours)" value={settings.opportunity_discovery.interval_seconds / 3600} min={1} max={168} onChange={(value) => updateDiscoverySettings("interval_seconds", Math.round(value * 3600))} />
                    <NumberSetting label="Subjects / run" value={settings.opportunity_discovery.max_subjects_per_run} min={1} max={100} onChange={(value) => updateDiscoverySettings("max_subjects_per_run", value)} />
                    <NumberSetting label="Revisit (hours)" value={settings.opportunity_discovery.revisit_hours} min={1} max={8760} onChange={(value) => updateDiscoverySettings("revisit_hours", value)} />
                    <NumberSetting label="Candidate TTL (days)" value={settings.opportunity_discovery.candidate_ttl_days} min={1} max={365} onChange={(value) => updateDiscoverySettings("candidate_ttl_days", value)} />
                  </div>
                  <button type="button" onClick={() => void saveDiscoverySettings()} disabled={busy === "settings"} className="mt-4 inline-flex w-full items-center justify-center gap-2 rounded-md border border-foreground px-3 py-2 text-sm font-medium hover:bg-foreground hover:text-white disabled:opacity-50 dark:hover:text-slate-950">{busy === "settings" ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />} Apply controls</button>
                  <div className="mt-4 border-t border-line pt-3 text-xs text-muted">
                    Scheduler: {job?.enabled ? `active every ${formatDuration(job.interval_seconds ?? settings.opportunity_discovery.interval_seconds)}` : "disabled"}. Last status: {displayValue(job?.last_status)}.
                  </div>
                </section>
              ) : null}
            </div>

            <section>
              <div className="flex flex-wrap items-end justify-between gap-4 border-b border-line pb-3">
                <div className="min-w-0"><h2 className="text-lg font-semibold">Investable universe</h2><p className="mt-1 break-words text-sm text-muted">This list is the explicit boundary of discovery coverage.</p></div>
                <span className="text-xs text-muted">{dueCount} due</span>
              </div>
              <div className="divide-y divide-line">
                {universe.map((member) => (
                  <div key={member.id} className="grid gap-4 py-4 sm:grid-cols-[minmax(0,1fr)_160px_auto] sm:items-center">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2"><p className="font-semibold text-blue-700 dark:text-blue-300">{member.ticker}</p><span className="truncate text-sm text-muted">{member.entity_name}</span></div>
                      <p className="mt-1 text-xs text-muted">Last inspected: {formatDate(member.last_inspected_at)} · Next: {formatDate(member.next_inspection_at)}</p>
                      <p className="mt-1 truncate text-xs text-muted" title={member.origins.map((origin) => origin.label).join(", ")}>
                        Sources: {member.origins.length ? member.origins.map((origin) => origin.label).join(" · ") : displayValue(member.source)}
                      </p>
                    </div>
                    <label className="text-xs font-medium text-muted">Priority<input type="number" min="0" max="1" step="0.05" defaultValue={member.priority} onBlur={(event) => { const value = Number(event.target.value); if (value !== member.priority) void updateUniverseMember(member, { priority: value }); }} className={`${fieldClass} mt-1`} /></label>
                    <div className="flex items-center justify-end gap-2">
                      <button type="button" onClick={() => void updateUniverseMember(member, { enabled: !member.enabled })} disabled={busy === `member-${member.id}`} title={member.enabled ? "Pause discovery for this security" : "Enable discovery for this security"} className={`inline-flex h-9 items-center gap-2 rounded-md border px-3 text-sm font-medium ${member.enabled ? "border-emerald-300 text-emerald-700 dark:border-emerald-800 dark:text-emerald-300" : "border-slate-300 text-slate-500 dark:border-slate-700"}`}>{member.enabled ? <Check className="h-4 w-4" /> : <CircleDot className="h-4 w-4" />}{member.enabled ? "Enabled" : "Paused"}</button>
                      <button type="button" onClick={() => void removeUniverseMember(member)} disabled={busy === `member-${member.id}`} title={`Remove ${member.ticker} from discovery`} aria-label={`Remove ${member.ticker} from discovery`} className="inline-flex h-9 w-9 items-center justify-center rounded-md border border-line-strong text-muted hover:border-red-300 hover:text-red-600"><Trash2 className="h-4 w-4" /></button>
                    </div>
                  </div>
                ))}
                {!universe.length ? <p className="py-12 text-center text-sm text-muted">No securities are in the discovery universe.</p> : null}
              </div>
            </section>
          </div>
        ) : null}

        {status.runs?.ready && tab === "runs" ? (
          <section className="py-6">
            <div className="border-b border-line pb-3">
              <h2 className="text-lg font-semibold">Run history</h2>
              <p className="mt-1 text-sm text-muted">Point-in-time coverage, provider attempts, skips, failures, and the exact limits used.</p>
            </div>
            <div className="divide-y divide-line">
              {runs.map((run) => {
                const expanded = expandedRun === run.id;
                return (
                  <article key={run.id} className="py-4">
                    <button type="button" onClick={() => setExpandedRun(expanded ? null : run.id)} className="grid w-full gap-3 text-left sm:grid-cols-[minmax(200px,1fr)_repeat(4,minmax(90px,auto))_auto] sm:items-center">
                      <div><div className="flex items-center gap-2"><span className={`h-2 w-2 rounded-full ${run.failed_count ? "bg-red-500" : run.status === "completed" ? "bg-emerald-500" : "bg-amber-500"}`} /><p className="text-sm font-semibold">{displayValue(run.status)}</p></div><p className="mt-1 text-xs text-muted">{formatDate(run.captured_at)}</p></div>
                      <RunMetric label="Coverage" value={`${run.inspected_count}/${run.universe_size}`} />
                      <RunMetric label="Skipped" value={String(run.skipped_count)} />
                      <RunMetric label="Failed" value={String(run.failed_count)} />
                      <RunMetric label="Credits" value={String(run.estimated_credits)} />
                      <ChevronDown className={`h-4 w-4 justify-self-end transition ${expanded ? "rotate-180" : ""}`} />
                    </button>
                    {expanded ? (
                      <div className="mt-4 grid gap-5 border-l-2 border-slate-200 pl-4 lg:grid-cols-3 dark:border-slate-700">
                        <section><h3 className="mb-3 text-sm font-semibold">Limits and context</h3><RecordFields value={run.limits} raw /></section>
                        <RunDetail title="Provider attempts" items={run.provider_attempts.map((item) => ({ label: displayValue(item.provider ?? item.status), detail: `${displayValue(item.status)} · ${displayValue(item.estimated_credits)} credits · ${displayValue(item.query)}` }))} />
                        <RunDetail title="Skips and failures" items={[...run.skipped, ...run.failures].map((item) => ({ label: displayValue(item.ticker ?? item.stage ?? item.member_id ?? "Run item"), detail: displayValue(item.reason ?? item.error) }))} />
                        <p className="text-xs text-muted lg:col-span-3">Detail: {displayValue(run.detail)} · started {formatDate(run.started_at)} · completed {formatDate(run.completed_at)}</p>
                      </div>
                    ) : null}
                  </article>
                );
              })}
              {!runs.length ? <p className="py-12 text-center text-sm text-muted">No discovery runs have been recorded.</p> : null}
            </div>
          </section>
        ) : null}
      </main>
    </div>
  );
}

function ListSection({ title, items, tone }: { title: string; items: string[]; tone: "neutral" | "warning" }) {
  return (
    <section>
      <h3 className={`text-xs font-semibold ${tone === "warning" ? "text-caution" : "text-slate-400"}`}>{labelText(title)}</h3>
      {items.length ? <ul className="mt-3 space-y-2 text-sm text-foreground">{items.map((item, index) => <li key={`${item}-${index}`} className="flex min-w-0 gap-2">{tone === "warning" ? <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-500" /> : <CircleDot className="mt-1 h-3 w-3 shrink-0 text-muted" />}<span className="min-w-0 break-words">{item}</span></li>)}</ul> : <p className="mt-3 text-sm text-muted">None recorded.</p>}
    </section>
  );
}

function ActionButton({ icon: Icon, label, busy, onClick }: { icon: typeof Eye; label: string; busy: boolean; onClick: () => void }) {
  return <button type="button" onClick={onClick} disabled={busy} className="inline-flex items-center gap-2 rounded-md border border-line-strong px-3 py-2 text-sm font-medium hover:bg-panel-muted disabled:opacity-50">{busy ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Icon className="h-4 w-4" />}{label}</button>;
}

function NumberSetting({ label, value, min, max, onChange }: { label: string; value: number; min: number; max: number; onChange: (value: number) => void }) {
  return <label className="text-xs font-medium text-muted">{label}<input type="number" min={min} max={max} value={value} onChange={(event) => onChange(Number(event.target.value))} className={`${fieldClass} mt-1`} /></label>;
}

function RunMetric({ label, value }: { label: string; value: string }) {
  return <div><p className="text-xs font-medium text-muted">{label}</p><p className="mt-0.5 text-sm font-medium tabular-nums">{value}</p></div>;
}

function RunDetail({ title, items }: { title: string; items: Array<{ label: string; detail: string }> }) {
  return <section><h3 className="text-sm font-semibold">{title}</h3>{items.length ? <ul className="mt-3 space-y-3">{items.map((item, index) => <li key={`${item.label}-${index}`}><p className="text-sm font-medium">{item.label}</p><p className="mt-1 break-words text-sm leading-6 text-muted">{item.detail}</p></li>)}</ul> : <p className="mt-3 text-sm text-muted">None recorded.</p>}</section>;
}

function OutcomeSection({
  observations,
  ticker,
}: {
  observations: OpportunityCandidate["observations"];
  ticker: string;
}) {
  const observation = observations[0] ?? null;
  if (!observation) {
    return (
      <section className="border-b border-line pb-6">
        <h3 className="text-xs font-semibold text-muted">How this idea is doing</h3>
        <p className="mt-2 text-sm text-muted">
          This idea was saved before Prophet recorded predictions, so it has no prediction to check. Prophet does not add one after the fact.
        </p>
      </section>
    );
  }

  const evaluated = observation.status === "evaluated";
  const index = indexName(observation.benchmark_ticker);
  const direction =
    observation.expected_relative_direction === "outperform"
      ? "beat"
      : observation.expected_relative_direction === "underperform"
        ? "trail"
        : "move against";
  const verdict = evaluated
    ? observation.result_label === "supported"
      ? "Right"
      : observation.result_label === "challenged"
        ? "Wrong"
        : displayValue(observation.result_label)
    : `Due ${formatDate(observation.due_at)}`;
  const resultTone =
    observation.result_label === "supported"
      ? "text-emerald-700 dark:text-emerald-300"
      : observation.result_label === "challenged"
        ? "text-red-700 dark:text-red-300"
        : "text-muted";
  const soFar = !evaluated && observation.latest_mark_time ? observation : null;
  const difference = (own?: number | null, control?: number | null) =>
    own == null || control == null ? null : own - control;

  return (
    <section className="border-b border-line pb-6">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <h3 className="text-xs font-semibold text-muted">How this idea is doing</h3>
          <p className="mt-2 text-sm font-medium">
            Prophet expected {ticker} to {direction} the {index} over {observation.horizon_days} days.
          </p>
          <p className="mt-1 text-xs text-muted">
            Predicted {formatDate(observation.captured_at)} · checked against the market close on or after {formatDate(observation.due_at)}
          </p>
        </div>
        <p className={`text-sm font-semibold ${resultTone}`}>{verdict}</p>
      </div>

      {evaluated ? (
        <div className="mt-4 grid grid-cols-3 gap-px bg-line">
          <OutcomeMetric label={ticker} value={formatPct(observation.candidate_return_pct)} />
          <OutcomeMetric label={index} value={formatPct(observation.benchmark_return_pct)} />
          <OutcomeMetric label="Difference" value={formatPoints(observation.excess_return_pct)} />
        </div>
      ) : soFar ? (
        <>
          <p className="mt-4 text-xs font-semibold text-muted">So far, to the {formatDate(soFar.latest_mark_time)} close</p>
          <div className="mt-2 grid grid-cols-3 gap-px bg-line">
            <OutcomeMetric label={ticker} value={formatPct(soFar.latest_candidate_return_pct)} />
            <OutcomeMetric label={index} value={formatPct(soFar.latest_benchmark_return_pct)} />
            <OutcomeMetric label="Difference" value={formatPoints(difference(soFar.latest_candidate_return_pct, soFar.latest_benchmark_return_pct))} />
          </div>
        </>
      ) : (
        <p className="mt-4 text-sm text-muted">
          {observation.candidate_start_time
            ? `Measured from the ${formatDate(observation.candidate_start_time)} close. The first result appears after the next market close.`
            : "Measured from the first market close after the prediction, which has not happened yet."}
        </p>
      )}

      <p className="mt-3 text-xs leading-5 text-muted">
        Uses adjusted closing prices from {displayValue(observation.market_data_provider)}, counting only trading days that have finished.
      </p>
      {observation.last_error ? (
        <p className="mt-2 text-xs text-caution">
          Price data: {displayValue(observation.last_error)}
        </p>
      ) : null}
      {observations.length > 1 ? (
        <div className="mt-4 border-t border-line pt-3">
          <p className="text-xs font-semibold text-muted">Earlier predictions</p>
          <div className="mt-2 divide-y divide-line">
            {observations.slice(1).map((item) => (
              <div key={item.id} className="grid gap-1 py-2 text-xs sm:grid-cols-[1fr_auto_auto] sm:items-center sm:gap-4">
                <span className="text-muted">Predicted {formatDate(item.captured_at)}</span>
                <span>{item.status === "evaluated" ? displayValue(item.result_label) : `Due ${formatDate(item.due_at)}`}</span>
                <span className="tabular-nums text-muted">{earlierResult(item)}</span>
              </div>
            ))}
          </div>
        </div>
      ) : null}
    </section>
  );
}

function earlierResult(item: OpportunityCandidate["observations"][number]) {
  if (item.status === "evaluated") return `${formatPoints(item.excess_return_pct)} vs the index`;
  if (item.latest_candidate_return_pct == null || item.latest_benchmark_return_pct == null) return "No result yet";
  return `${formatPoints(item.latest_candidate_return_pct - item.latest_benchmark_return_pct)} vs the index so far`;
}

function indexName(ticker: string) {
  return ticker === "SPY" ? "S&P 500" : ticker;
}

function formatPoints(value?: number | null): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "Not available";
  return `${value >= 0 ? "+" : ""}${value.toFixed(1)} points`;
}

function OutcomeMetric({ label, value }: { label: string; value: string }) {
  return (
    <div className="bg-panel-muted px-3 py-3">
      <p className="text-xs font-semibold text-muted">{labelText(label)}</p>
      <p className="mt-1 text-sm font-semibold tabular-nums">{value}</p>
    </div>
  );
}

function formatPct(value?: number | null): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "Not available";
  return `${value >= 0 ? "+" : ""}${value.toFixed(2)}%`;
}
