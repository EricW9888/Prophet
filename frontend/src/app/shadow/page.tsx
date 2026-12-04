"use client";

import { labelText } from "@/lib/formatting";
import { useCallback, useEffect, useRef, useState } from "react";

import AppNav from "@/components/AppNav";
import FloatingNotice from "@/components/FloatingNotice";
import PageHeader from "@/components/PageHeader";
import ShadowLifecycleSummary from "@/components/ShadowLifecycleSummary";
import AdvisoryTrialPanel from "@/components/AdvisoryTrialPanel";
import ShadowEquityTimeline from "@/components/ShadowEquityTimeline";
import ShadowRunHistory from "@/components/ShadowRunHistory";
import RecordFields from "@/components/RecordFields";
import DeferredDisclosure from "@/components/DeferredDisclosure";
import { useWorkspaceReads } from "@/lib/workspace-reads";
import WorkspaceState from "@/components/WorkspaceState";
import { API_BASE, apiFetch, AutomationStatus, ShadowExperiment, ShadowFamily, ShadowLifecycleCounts } from "@/lib/api";
import { isRecordId } from "@/lib/workflows";
import { formatUserLabel, readableMachineText, safeFormatCurrency } from "@/lib/formatting";
import { shadowCheckpointActivity, shadowCheckpointStatus } from "@/lib/shadow-checkpoint";



export default function ShadowPage() {
  const [experiments, setExperiments] = useState<ShadowExperiment[]>([]);
  const [showSystemRuns, setShowSystemRuns] = useState(false);
  const [showArchived, setShowArchived] = useState(false);
  const [linkedExperimentId, setLinkedExperimentId] = useState("");
  const [counts, setCounts] = useState<ShadowLifecycleCounts | null>(null);
  const [families, setFamilies] = useState<ShadowFamily[]>([]);
  const [familyId, setFamilyId] = useState("");
  const [mechanism, setMechanism] = useState("");
  const [counterfactual, setCounterfactual] = useState("");
  const [horizonDays, setHorizonDays] = useState("7");
  const [automation, setAutomation] = useState<AutomationStatus | null>(null);
  const [name, setName] = useState("Custom shadow review");
  const [operatorPrompt, setOperatorPrompt] = useState("");
  const [autoRun, setAutoRun] = useState(true);
  const [accountBasis, setAccountBasis] = useState<"clone_portfolio" | "cash_only">("clone_portfolio");
  const [startingCash, setStartingCash] = useState("100000");
  const [saving, setSaving] = useState(false);
  const [runningJob, setRunningJob] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [expandedZones, setExpandedZones] = useState<Set<string>>(new Set());
  const [loadingDetailIds, setLoadingDetailIds] = useState<Set<string>>(new Set());
  // Which experiments have their checkpoints loaded. The ref serves the
  // asynchronous merges; the state copy is what rendering reads.
  const detailedExperimentIds = useRef<Set<string>>(new Set());
  const [detailedIds, setDetailedIds] = useState<ReadonlySet<string>>(new Set());
  function markDetailed(id: string, detailed: boolean) {
    if (detailed) detailedExperimentIds.current.add(id);
    else detailedExperimentIds.current.delete(id);
    setDetailedIds(new Set(detailedExperimentIds.current));
  }
  const lastLinkedRunRef = useRef("");

  function toggleZone(key: string) {
    setExpandedZones(prev => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  const { read, status } = useWorkspaceReads<"runs" | "automation" | "lifecycle" | "families" | "linked">();
  const linkedRun = useRef<ShadowExperiment | null>(null);
  const loadedOnce = Boolean(status.runs?.ready);
  const loadError = status.runs?.error;
  const loading = !loadedOnce && !loadError;

  const loadState = useCallback(async (options?: { background?: boolean }) => {
    const replace = !options?.background;
    const requests = [
      read<AutomationStatus>("automation", "/automation/status", setAutomation, replace),
      read<ShadowLifecycleCounts>("lifecycle", "/shadow/lifecycle", setCounts, replace),
      read<ShadowFamily[]>("families", "/shadow/families", setFamilies, replace),
      read<ShadowExperiment[]>("runs", "/shadow/experiments", data => {
        const linkedId = window.location.hash.replace(/^#experiment-/, "");
        setLinkedExperimentId(isRecordId(linkedId) ? linkedId : "");
        const missing = isRecordId(linkedId) && !data.some(item => item.id === linkedId);
        const shadowData = missing && linkedRun.current?.id === linkedId ? [linkedRun.current, ...data] : data;
        if (missing && linkedRun.current?.id !== linkedId) {
          void read<ShadowExperiment>("linked", "/shadow/experiments/" + linkedId, item => {
            linkedRun.current = item;
            setExperiments(current => current.some(run => run.id === item.id) ? current : [item, ...current]);
          }, replace);
        }
      setExperiments((previous) =>
        shadowData.map((summary) => {
          if (!detailedExperimentIds.current.has(summary.id)) return summary;
          const detail = previous.find((item) => item.id === summary.id);
          if (!detail) return summary;
          return {
            ...detail,
            ...summary,
            run_details: { ...detail.run_details, ...summary.run_details },
            report: { ...detail.report, ...summary.report },
            actions: detail.actions,
            orders: detail.orders,
            fills: detail.fills,
            account_events: detail.account_events,
            paper_positions: detail.paper_positions,
          };
        }),
      );
      }, replace),
    ];
    await Promise.all(requests);
  }, [read]);

  useEffect(() => {
    void loadState();
    function navigateToRun() {
      lastLinkedRunRef.current = "";
      const hash = window.location.hash;
      const id = hash.startsWith("#experiment-") ? hash.slice("#experiment-".length) : "";
      setLinkedExperimentId(isRecordId(id) ? id : "");
      if (isRecordId(id)) void loadState({ background: true });
    }
    window.addEventListener("hashchange", navigateToRun);
    return () => window.removeEventListener("hashchange", navigateToRun);
  }, [loadState]);

  useEffect(() => {
    const hash = window.location.hash;
    if (!hash.startsWith("#experiment-") || hash === lastLinkedRunRef.current) return;
    const element = document.getElementById(hash.slice(1));
    if (element) {
      element.scrollIntoView({ block: "start" });
      lastLinkedRunRef.current = hash;
    }
  }, [experiments, linkedExperimentId]);

  async function loadExperimentDetails(id: string, force = false) {
    if ((!force && detailedExperimentIds.current.has(id)) || loadingDetailIds.has(id)) return;
    setLoadingDetailIds((previous) => new Set(previous).add(id));
    try {
      const detail = await apiFetch<ShadowExperiment>(`/shadow/experiments/${id}`);
      markDetailed(id, true);
      setExperiments((previous) =>
        previous.map((item) => item.id === id
          ? { ...detail, archived_at: item.archived_at ?? null }
          : item),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to load experiment details.");
    } finally {
      setLoadingDetailIds((previous) => {
        const next = new Set(previous);
        next.delete(id);
        return next;
      });
    }
  }

  const hasActiveExperiment = experiments.some((experiment) =>
    experiment.lifecycle_state !== "waiting" &&
    ["queued", "running", "pending"].includes(experiment.run_status),
  );

  useEffect(() => {
    const interval = window.setInterval(() => {
      if (!document.hidden) void loadState({ background: true });
    }, hasActiveExperiment ? 3000 : 15000);
    return () => window.clearInterval(interval);
  }, [hasActiveExperiment, loadState]);

  async function createExperiment(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setError(null);
    setNotice(autoRun ? "Creating shadow clone and queueing the experiment." : "Opening a manual paper account from the current portfolio snapshot.");
    try {
      const startedAt = new Date();
      const response = await fetch(`${API_BASE}/shadow/experiments`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name,
          policy_description: operatorPrompt.trim() || "Custom policy experiment.",
          trigger_type: "manual_review",
          trigger_reason: "User requested an explicit shadow review from the Shadow Lab.",
          horizon_label: "short_term",
          start_point: startedAt.toISOString(),
          end_point: new Date(startedAt.getTime() + Number(horizonDays) * 86400000).toISOString(),
          family_identity: autoRun ? { mechanism: mechanism.trim(), counterfactual: counterfactual.trim(), existing_family_id: familyId || undefined } : undefined,
          initiated_by: "user",
          operator_prompt: operatorPrompt.trim() || undefined,
          auto_run: autoRun,
          account_basis: autoRun ? "clone_portfolio" : accountBasis,
          starting_cash: !autoRun && accountBasis === "cash_only" ? Number(startingCash) : undefined,
        }),
      });
      if (!response.ok) {
        throw new Error(await response.text());
      }
      await response.json();
      setOperatorPrompt("");
      setNotice(
        autoRun
          ? "Shadow experiment queued. It will move to running once execution begins."
          : "Manual paper account opened. Orders remain simulated and can never reach a real broker.",
      );
      await loadState();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to create experiment.");
      setNotice(null);
    } finally {
      setSaving(false);
    }
  }

  async function runExperiment(id: string) {
    const response = await fetch(`${API_BASE}/shadow/experiments/${id}/run`, {
      method: "POST",
    });
    if (!response.ok) {
      throw new Error(await response.text());
    }
    return (await response.json()) as ShadowExperiment;
  }

  async function rerunExperiment(id: string) {
    setRunningJob(`experiment:${id}`);
    setError(null);
    setNotice("Queueing shadow experiment re-run.");
    try {
      const queued = await runExperiment(id);
      markDetailed(id, false);
      await loadState();
      setNotice(queued.id === id ? "Active experiment retained and scheduled." : "A new run was queued. The previous run and paper ledger remain available.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to rerun experiment.");
      setNotice(null);
    } finally {
      setRunningJob(null);
    }
  }

  async function cancelPaperOrder(experimentId: string, orderId: string) {
    setRunningJob(`order:${orderId}`);
    setError(null);
    try {
      const updated = await apiFetch<ShadowExperiment>(`/shadow/experiments/${experimentId}/orders/${orderId}/cancel`, {
        method: "POST",
      });
      markDetailed(experimentId, true);
      setExperiments((previous) =>
        previous.map((item) => (item.id === experimentId ? updated : item)),
      );
      setNotice("Paper order canceled and reserved buying power released.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to cancel paper order.");
    } finally {
      setRunningJob(null);
    }
  }

  async function submitManualPaperOrder(
    experimentId: string,
    order: ManualOrderDraft,
  ) {
    setRunningJob(`manual-order:${experimentId}`);
    setError(null);
    try {
      const updated = await apiFetch<ShadowExperiment>(
        `/shadow/experiments/${experimentId}/orders`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(order),
        },
      );
      const latest = updated.orders.find((item) => item.client_order_id === `manual:${experimentId}:${order.client_request_id}`);
      setNotice(
        latest?.status === "filled"
          ? `Paper order filled by the simulator: ${latest.side.toUpperCase()} ${latest.requested_quantity.toFixed(4)} ${latest.ticker}.`
          : latest?.status === "accepted"
            ? `Paper order accepted and waiting for a regular-session quote: ${latest.ticker}.`
            : `Paper order recorded as ${latest?.status ?? "unknown"}: ${latest?.rejection_reason?.replaceAll("_", " ") ?? "review the ledger"}.`,
      );
      markDetailed(experimentId, true);
      setExperiments((previous) =>
        previous.map((item) => (item.id === experimentId ? updated : item)),
      );
      if (!latest) throw new Error("The simulator did not return a receipt. Retry to check this order.");
      return latest.status;
    } finally {
      setRunningJob(null);
    }
  }

  async function triggerAutomation(jobName: string) {
    setRunningJob(jobName);
    setError(null);
    setNotice(null);
    try {
      const response = await fetch(`${API_BASE}/automation/run/${jobName}`, { method: "POST" });
      if (!response.ok) {
        throw new Error(await response.text());
      }
      setAutomation(await response.json());
      setNotice(
        jobName === "shadow_refresh"
          ? "Queued shadow runs refreshed."
          : `${jobName} completed.`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to trigger automation.");
    } finally {
      setRunningJob(null);
    }
  }

  async function changeArchive(experiment: ShadowExperiment) {
    if (runningJob !== null) return;
    const archived = !experiment.archived_at;
    setRunningJob(`archive:${experiment.id}`);
    setError(null);
    setNotice(null);
    try {
      const updated = await apiFetch<ShadowExperiment>(`/shadow/experiments/${experiment.id}`, {
        method: "PATCH",
        body: JSON.stringify({ archived }),
      });
      setExperiments((current) => current.map((run) => run.id === updated.id
        ? { ...run, archived_at: updated.archived_at, can_archive: updated.can_archive }
        : run));
      setNotice(archived ? "Paper run moved to Archived." : "Paper run restored to experiments.");
      await loadState();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to change the paper run archive.");
    } finally {
      setRunningJob(null);
    }
  }

  const archivedCount = experiments.filter((experiment) => experiment.archived_at).length;
  const systemRuns = experiments.filter((experiment) => !experiment.archived_at && experiment.initiated_by !== "user");
  const visibleRuns = experiments
    .filter((experiment) =>
      experiment.id === linkedExperimentId
      || (showArchived ? Boolean(experiment.archived_at)
        : !experiment.archived_at && (experiment.initiated_by === "user" || showSystemRuns)))
    .sort((left, right) => Number(right.initiated_by === "user") - Number(left.initiated_by === "user"));

  return (
    <div className="min-h-screen bg-background font-sans text-foreground">
      <AppNav active="experiments" />

      <main className="workspace-frame grid grid-cols-1 items-start gap-6 py-8 xl:grid-cols-[minmax(0,1.28fr)_minmax(360px,0.72fr)]">
        {error ? (
          <FloatingNotice tone="error" message={error} onDismiss={() => setError(null)} />
        ) : null}
        {!error && notice ? (
          <FloatingNotice tone="success" message={notice} onDismiss={() => setNotice(null)} />
        ) : null}
        <PageHeader
          className="xl:col-span-2"
          eyebrow="Paper experiments"
          title="Simulate"
          description="Run a paper copy of your portfolio, or a paper account, and compare it with the real one. Nothing here reaches a broker."
          actions={<a href="#launch-experiment" onClick={() => {
            const disclosure = document.querySelector<HTMLDetailsElement>("#launch-experiment details");
            if (disclosure) disclosure.open = true;
            disclosure?.querySelector("summary")?.focus({ preventScroll: true });
          }} className="border border-line px-3 py-2 text-sm font-medium text-action hover:bg-panel">Launch an experiment</a>}
        />

        {(["lifecycle", "families", "automation", "linked"] as const).some(key => status[key]?.error) ? (
          <WorkspaceState className="xl:col-span-2" compact kind="degraded" title="Some simulation details are unavailable"
            description={"Unavailable: " + (["lifecycle", "families", "automation", "linked"] as const).filter(key => status[key]?.error).join(", ")}
            actionLabel="Retry" onAction={() => void loadState()} />
        ) : null}
        <section className="min-w-0 space-y-4 overflow-hidden">
          <div className="flex min-h-9 flex-wrap items-center justify-between gap-2 border-b border-line pb-3">
            <h2 className="text-sm font-semibold text-foreground">{showArchived ? "Archived experiments" : "Your experiments"}</h2>
            <div className="flex flex-wrap items-center gap-2">
              {!showArchived && systemRuns.length ? (
                <button type="button" aria-pressed={showSystemRuns} onClick={() => setShowSystemRuns((current) => !current)} className="workspace-control">
                  {showSystemRuns ? "Hide" : "Show"} {systemRuns.length} system {systemRuns.length === 1 ? "run" : "runs"}
                </button>
              ) : null}
              {archivedCount > 0 || showArchived ? (
                <button type="button" onClick={() => setShowArchived((current) => !current)} className="workspace-control">
                  {showArchived ? "Back to experiments" : `Archived (${archivedCount})`}
                </button>
              ) : null}
            </div>
          </div>
          {loadedOnce && loadError ? (
            <WorkspaceState
              kind="degraded"
              compact
              title="Experiment refresh is delayed"
              description={`${loadError} The last loaded experiment state remains visible.`}
              actionLabel="Retry refresh"
              onAction={() => void loadState({ background: true })}
            />
          ) : null}
          {!loadedOnce && loading ? (
            <WorkspaceState
              kind="loading"
              title="Loading shadow experiments"
              description="Retrieving paper accounts, experiment checkpoints, and automation status."
            />
          ) : !loadedOnce && loadError ? (
            <WorkspaceState
              kind="error"
              title="Simulate is unavailable"
              description={loadError}
              actionLabel="Retry"
              onAction={() => void loadState()}
            />
          ) : visibleRuns.length === 0 ? (
            <WorkspaceState
              kind="empty"
              title={showArchived ? "No archived experiments" : "No experiments of your own here"}
              description={showArchived ? "Finished paper runs appear here when you archive them." : "Launch an experiment to compare a paper portfolio with your real one."}
            />
          ) : (
            visibleRuns.map((experiment) => (
              <article id={`experiment-${experiment.id}`} key={experiment.id} className="min-w-0 overflow-hidden rounded-lg border border-line bg-panel p-5 [overflow-wrap:anywhere] target:border-action">
                <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <h2 className="text-xl font-semibold tracking-tight">{experiment.name}</h2>
                      <StatusBadge status={experiment.lifecycle_state ?? experiment.run_status} />
                      {experiment.archived_at ? <span className="text-sm text-muted">Archived</span> : null}
                    </div>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {!experiment.archived_at && experiment.execution_mode !== "manual" ? (
                      <button
                        onClick={() => {
                          if (experiment.lifecycle_state === "waiting") void loadState();
                          else void rerunExperiment(experiment.id);
                        }}
                        disabled={runningJob !== null}
                        className="workspace-control"
                      >
                        {runningJob === `experiment:${experiment.id}` ? "Queueing…" : experiment.lifecycle_state === "waiting" ? "Refresh status" : ["queued", "running", "pending"].includes(experiment.run_status) ? "Request checkpoint" : "Start new run"}
                      </button>
                    ) : null}
                    {experiment.archived_at || experiment.can_archive ? (
                      <button type="button" className="workspace-control" disabled={runningJob !== null}
                        onClick={() => void changeArchive(experiment)}>
                        {runningJob === `archive:${experiment.id}`
                          ? experiment.archived_at ? "Restoring…" : "Archiving…"
                          : experiment.archived_at ? "Restore paper run" : "Archive paper run"}
                      </button>
                    ) : null}
                  </div>
                </div>

                <ExperimentJourney experiment={experiment} />
                <details className="mt-3 min-w-0 border border-line p-3" onToggle={(event) => { if (event.currentTarget.open) void loadExperimentDetails(experiment.id, true); }}>
                  <summary className="cursor-pointer text-sm font-semibold">Checkpoint decisions and paper equity</summary>
                  {detailedIds.has(experiment.id) ? <>
                    <LatestCheckpointDecisions experiment={experiment} />
                    <ShadowEquityTimeline experiment={experiment} />
                  </> : null}
                  {loadingDetailIds.has(experiment.id) ? <p className="mt-2 text-xs text-muted" role="status">Loading retained checkpoints…</p> : (
                    <button type="button" className="workspace-control mt-3" onClick={() => void loadExperimentDetails(experiment.id, true)}>
                      {detailedIds.has(experiment.id) ? "Reload checkpoints" : "Load checkpoints"}
                    </button>
                  )}
                </details>
                <ExperimentSetup experiment={experiment} />
                <ShadowRunHistory experiment={experiment} experiments={experiments} loadDetails={(id) => loadExperimentDetails(id, true)} refresh={() => loadState()} />

                {experiment.execution_mode === "manual" ? (
                  <details className="mt-3 border border-line bg-panel p-3" onToggle={(event) => { if (event.currentTarget.open) void loadExperimentDetails(experiment.id); }}>
                    <summary className="cursor-pointer text-sm font-semibold">Paper order ticket and ledger</summary>
                    {detailedIds.has(experiment.id) ? (
                      <PaperBrokerLedger
                        experiment={experiment}
                        cancelingOrderId={runningJob?.startsWith("order:") ? runningJob.slice(6) : null}
                        submittingOrder={runningJob === `manual-order:${experiment.id}`}
                        onCancel={cancelPaperOrder}
                        onSubmitManual={submitManualPaperOrder}
                      />
                    ) : <p className="mt-3 text-sm text-muted">{loadingDetailIds.has(experiment.id) ? "Loading order ticket…" : "Open to load the paper account."}</p>}
                  </details>
                ) : null}

                {experiment.operator_prompt ? (
                  <details
                    className="mt-3 rounded-lg border border-slate-200 p-3 dark:border-slate-800"
                    open={expandedZones.has(`${experiment.id}:operator`)}
                    onToggle={(e) => {
                      const isOpen = (e.target as HTMLDetailsElement).open;
                      const key = `${experiment.id}:operator`;
                      if (isOpen !== expandedZones.has(key)) toggleZone(key);
                    }}
                  >
                    <summary className="cursor-pointer text-xs font-bold text-muted">
                      {experiment.execution_mode === "manual" ? "Account note (Prophet does not act on it)" : "Your instructions"}
                    </summary>
                    <p className="mt-3 whitespace-pre-wrap text-sm text-muted">
                      {experiment.operator_prompt}
                    </p>
                  </details>
                ) : null}

                {experiment.run_status === "completed" && experiment.result ? (
                  <div className="mt-4">
                    <ShadowComparisonChart experiment={experiment} />
                  </div>
                ) : null}

                {experiment.skip_reason ? (
                  <div className="mt-4 rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-800 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-300">
                    {experiment.skip_reason}
                  </div>
                ) : null}

                {experiment.run_status === "completed" && experiment.report?.policy_assessment ? (
                  <div className="mt-4 rounded-lg border border-slate-200 p-4 dark:border-slate-800">
                    <div className="flex items-start justify-between gap-3">
                      <p className="text-xs text-slate-400">Experiment report</p>
                    </div>
                    <p className="mt-3 text-sm text-muted">
                      {experiment.report.policy_assessment}
                    </p>
                    {experiment.report.key_lesson ? (
                      <p className="mt-3 rounded-lg border border-line bg-panel-muted px-3 py-2 text-sm text-foreground">
                        {experiment.report.key_lesson}
                      </p>
                    ) : null}
                    {experiment.lesson ? (
                      <div className="mt-4 border-t border-slate-200 pt-4 dark:border-slate-800">
                        <div className="flex flex-wrap items-center justify-between gap-3">
                          <div>
                            <p className="text-xs font-semibold text-slate-500">
                              Learning state
                            </p>
                            <p className="mt-1 text-sm font-medium text-foreground">
                              {experiment.lesson.title}
                            </p>
                          </div>
                          <span
                            className="rounded-none border border-slate-300 px-2.5 py-1 text-xs font-semibold text-slate-600 dark:border-slate-700 dark:text-slate-300"
                            title="Provisional means fewer than the configured minimum repeated experiments. Validated requires repeated, directionally consistent outcomes. Mixed means the family has meaningful counterexamples."
                          >
                            {labelText(experiment.lesson.maturity_status)}
                          </span>
                        </div>
                        <p className="mt-3 text-sm text-muted">
                          {experiment.lesson.summary}
                        </p>
                        <dl className="mt-4 grid grid-cols-2 gap-x-5 gap-y-3 text-sm sm:grid-cols-4">
                          <div>
                            <dt className="text-xs text-slate-400">Confidence</dt>
                            <dd className="mt-1 font-medium">
                              {formatPct(experiment.lesson.confidence_score)}
                            </dd>
                          </div>
                          <div>
                            <dt className="text-xs text-slate-400">Supportive</dt>
                            <dd className="mt-1 font-medium">{experiment.lesson.supporting_observations}</dd>
                          </div>
                          <div>
                            <dt className="text-xs text-slate-400">Contradictory</dt>
                            <dd className="mt-1 font-medium">{experiment.lesson.contradicting_observations}</dd>
                          </div>
                          <div>
                            <dt className="text-xs text-slate-400">Immaterial</dt>
                            <dd className="mt-1 font-medium">{experiment.lesson.neutral_observations}</dd>
                          </div>
                        </dl>
                      </div>
                    ) : null}
                  </div>
                ) : null}

                <details
                  className="mt-3 rounded-lg border border-slate-200 p-3 dark:border-slate-800"
                  open={expandedZones.has(`${experiment.id}:details`)}
                  onToggle={(e) => {
                    const isOpen = (e.target as HTMLDetailsElement).open;
                    const key = `${experiment.id}:details`;
                    if (isOpen) void loadExperimentDetails(experiment.id);
                    if (isOpen !== expandedZones.has(key)) toggleZone(key);
                  }}
                >
                  <summary className="cursor-pointer text-xs font-bold text-slate-500">
                    Run details
                  </summary>
                  {loadingDetailIds.has(experiment.id) ? (
                    <p className="mt-4 text-sm text-muted">
                      Loading the full checkpoint, order, and decision history...
                    </p>
                  ) : null}
                  {experiment.report?.learning_summary ? (
                    <div className="mt-4 rounded-lg border border-slate-200 p-4 dark:border-slate-800">
                      <p className="text-xs text-slate-400">How the system should learn from this</p>
                      <p className="mt-3 text-sm text-muted">
                        {experiment.report.learning_summary.why_this_matters}
                      </p>
                      <p className="mt-2 text-sm text-muted">
                        Baseline: {experiment.report.learning_summary.baseline_description}
                      </p>
                    </div>
                  ) : null}

                  {experiment.report?.thesis_context?.length ? (
                    <div className="mt-4 rounded-lg border border-slate-200 p-4 dark:border-slate-800">
                      <div className="flex items-start justify-between gap-3">
                        <p className="text-xs text-slate-400">Thesis context used by the run</p>
                      </div>
                      <div className="mt-3 space-y-3">
                        {experiment.report.thesis_context.map((item, index) => (
                          <div key={`${experiment.id}-thesis-${index}`} className="rounded-lg border border-slate-200 p-3 text-sm dark:border-slate-800">
                            <p className="font-medium text-slate-800 dark:text-slate-100">
                              {item.ticker} {item.entity_name ? `· ${item.entity_name}` : ""}
                            </p>
                            <p className="mt-1 text-muted">
                              stance {readableMachineText(item.stance) || "not set"} · confidence {readableMachineText(item.confidence_band) || "not set"} · action {readableMachineText(item.action) || "none"}
                            </p>
                            {item.thesis_summary ? (
                              <p className="mt-2 text-muted">{readableMachineText(item.thesis_summary)}</p>
                            ) : null}
                            {item.rationale ? (
                              <p className="mt-2 text-muted">{readableMachineText(item.rationale)}</p>
                            ) : null}
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  <div className="mt-4 grid gap-4 lg:grid-cols-2">
                    <div className="rounded-lg border border-slate-200 p-4 text-sm dark:border-slate-800">
                      <div className="flex items-start justify-between gap-3">
                        <p className="text-xs text-slate-400">Run state</p>
                      </div>
                      <div className="mt-3 space-y-2 text-muted">
                        <p>
                          progress:{" "}
                          {experiment.run_details.progress?.step_count == null
                            ? "not started"
                            : `${experiment.run_details.progress.step_count} / ${experiment.run_details.progress.target_steps ?? "?"} checkpoints`}
                        </p>
                        {experiment.run_status === "running" && experiment.run_details.progress?.next_checkpoint_at ? (
                          <p>
                            next scheduled checkpoint: {formatDate(experiment.run_details.progress.next_checkpoint_at)}
                          </p>
                        ) : null}
                        <p>
                          observation window: {formatDate(experiment.start_point)} to {formatDate(experiment.end_point)}
                        </p>
                        <p>starting buying power: {formatCurrency(experiment.run_details.starting_buying_power)}</p>
                        <p>ending buying power: {formatCurrency(experiment.run_details.ending_buying_power)}</p>
                        <p>cash reserve target: {formatCurrency(experiment.run_details.reserve_target)}</p>
                        <p>
                          max position multiplier:{" "}
                          {experiment.run_details.guidance?.max_position_multiplier == null
                            ? "n/a"
                            : `${experiment.run_details.guidance.max_position_multiplier.toFixed(2)}x`}
                        </p>
                      </div>
                    </div>
                    <div className="rounded-lg border border-slate-200 p-4 text-sm dark:border-slate-800">
                      <div className="flex items-start justify-between gap-3">
                        <p className="text-xs text-slate-400">What the run concluded</p>
                      </div>
                      {experiment.run_status === "completed" && experiment.result ? (
                        <p className="mt-3 text-muted">{experiment.result.reasoning}</p>
                      ) : experiment.execution_mode === "manual" ? (
                        <p className="mt-3 text-muted">
                          This account has no autonomous conclusion. Its durable order and fill ledger is the record of what was actually simulated.
                        </p>
                      ) : (
                        <p className="mt-3 text-muted">
                          The run is still gathering checkpoints. Prophet will only lock in a final comparison and lesson once the planned live observation window completes.
                        </p>
                      )}
                    </div>
                  </div>

                  {experiment.run_details.pending_evidence_events?.length ||
                  experiment.run_details.evidence_event_log?.length ? (
                    <div className="mt-4 rounded-lg border border-slate-200 p-4 dark:border-slate-800">
                      <div className="flex flex-wrap items-start justify-between gap-3">
                        <div>
                          <p className="text-xs text-slate-400">
                            Evidence wake-ups
                          </p>
                          <p className="mt-2 text-sm text-muted">
                            New source-backed evidence can wake an active experiment. Pending items remain queued until a provider-backed checkpoint evaluates them.
                          </p>
                        </div>
                        <span
                          className="rounded border border-slate-300 px-2 py-1 text-xs text-slate-600 dark:border-slate-700 dark:text-slate-300"
                          title="Waiting for the model provider. This checkpoint runs when it responds."
                        >
                          {experiment.run_details.pending_evidence_events?.length ?? 0} pending
                        </span>
                      </div>
                      <div className="mt-4 divide-y divide-line">
                        {[
                          ...(experiment.run_details.pending_evidence_events ?? []).map((event) => ({
                            ...event,
                            state: "pending" as const,
                          })),
                          ...(experiment.run_details.evidence_event_log ?? []).map((event) => ({
                            ...event,
                            state: "consumed" as const,
                          })),
                        ].map((event) => (
                          <div key={`${experiment.id}-evidence-event-${event.event_id}`} className="py-3 text-sm">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="font-medium text-slate-800 dark:text-slate-100">
                                {readableMachineText(event.trigger_reason)}
                              </span>
                              <span className="rounded border border-slate-300 px-2 py-0.5 text-xs text-slate-500 dark:border-slate-700 dark:text-slate-400">
                                {event.state}
                              </span>
                            </div>
                            <p className="mt-1 text-muted">
                              {event.state === "consumed" && event.consumed_at
                                ? `evaluated ${formatDate(event.consumed_at)}${event.checkpoint_index ? ` at checkpoint ${event.checkpoint_index}` : ""}`
                                : event.queued_at
                                  ? `queued ${formatDate(event.queued_at)}`
                                  : "queued time unavailable"}
                              {event.metadata?.triggers?.length
                                ? ` · ${event.metadata.triggers.join(", ").replaceAll("_", " ")}`
                                : ""}
                            </p>
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  {experiment.run_details.checkpoint_log?.length ? (
                    <div className="mt-4 rounded-lg border border-slate-200 p-4 dark:border-slate-800">
                      <div className="flex items-start justify-between gap-3">
                        <p className="text-xs text-slate-400">Checkpoint timeline</p>
                      </div>
                      <div className="mt-3 space-y-3">
                        {experiment.run_details.checkpoint_log.map((checkpoint, index) => (
                          <div key={`${experiment.id}-checkpoint-${index}`} className="rounded-lg border border-slate-200 p-3 text-sm dark:border-slate-800">
                            <p className="font-medium text-slate-800 dark:text-slate-100">
                              Checkpoint {checkpoint.step_index}
                              {checkpoint.captured_at ? ` · ${formatDate(checkpoint.captured_at)}` : ""}
                            </p>
                            <p className="mt-2 text-muted">
                              {checkpoint.summary}
                            </p>
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  {experiment.run_details.decision_history?.length ? (
                    <div className="mt-4 rounded-lg border border-slate-200 p-4 dark:border-slate-800">
                      <div className="flex items-start justify-between gap-3">
                        <p className="text-xs text-slate-400">Decision history</p>
                      </div>
                      <div className="mt-3 space-y-3">
                        {experiment.run_details.decision_history.map((entry, index) => (
                          <div key={`${experiment.id}-decision-${index}`} className="rounded-lg border border-slate-200 p-3 text-sm dark:border-slate-800">
                            <p className="font-medium text-slate-800 dark:text-slate-100">
                              Checkpoint {entry.step_index}
                              {entry.observed_at ? ` · ${formatDate(entry.observed_at)}` : ""}
                            </p>
                            {entry.checkpoint_objective ? (
                              <p className="mt-2 text-foreground">{entry.checkpoint_objective}</p>
                            ) : null}
                            {entry.portfolio_view ? (
                              <p className="mt-2 text-muted">{readableMachineText(entry.portfolio_view)}</p>
                            ) : null}
                            {entry.planned_posture ? (
                              <p className="mt-2 text-muted">posture: {entry.planned_posture}</p>
                            ) : null}
                            {entry.prior_realization ? (
                              <p className="mt-2 text-muted">{readableMachineText(entry.prior_realization)}</p>
                            ) : null}
                            {entry.research_goal ? (
                              <p className="mt-2 text-muted">
                                research goal: {entry.research_goal}
                              </p>
                            ) : null}
                            {entry.shadow_research?.title ? (
                              <p className="mt-2 text-muted">
                                research run: {entry.shadow_research.title} · {entry.shadow_research.reason}
                              </p>
                            ) : null}
                            {entry.baseline_comparison ? (
                              <p className="mt-2 text-muted">
                                baseline check: shadow {formatPct(entry.baseline_comparison.shadow_return)} · real {formatPct(entry.baseline_comparison.real_portfolio_return)} · alpha {formatPct(entry.baseline_comparison.alpha)}
                              </p>
                            ) : null}
                            {entry.decisions?.length ? (
                              <div className="mt-3 space-y-2">
                                {entry.decisions.map((decision, decisionIndex) => (
                                  <div key={`${experiment.id}-decision-item-${decisionIndex}`} className="rounded-lg bg-slate-50 p-3 dark:bg-slate-900/40">
                                    <p className="font-medium text-slate-800 dark:text-slate-100">
                                      {decision.ticker}
                                      {decision.entity_name ? ` · ${decision.entity_name}` : ""}
                                      {decision.action ? ` · ${readableMachineText(decision.action)}` : ""}
                                    </p>
                                    {decision.observed_signal ? (
                                      <p className="mt-1 text-muted">Signal: {readableMachineText(decision.observed_signal)}</p>
                                    ) : null}
                                    {decision.expected_outcome ? (
                                      <p className="mt-1 text-muted">Expected: {readableMachineText(decision.expected_outcome)}</p>
                                    ) : null}
                                    {decision.risk_guardrail ? (
                                      <p className="mt-1 text-muted">Guardrail: {readableMachineText(decision.risk_guardrail)}</p>
                                    ) : null}
                                    {decision.rationale ? (
                                      <p className="mt-1 text-muted">{readableMachineText(decision.rationale)}</p>
                                    ) : null}
                                  </div>
                                ))}
                              </div>
                            ) : null}
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  {experiment.execution_mode !== "manual" ? <PaperBrokerLedger
                    experiment={experiment}
                    cancelingOrderId={runningJob?.startsWith("order:") ? runningJob.slice(6) : null}
                    submittingOrder={runningJob === `manual-order:${experiment.id}`}
                    onCancel={cancelPaperOrder}
                    onSubmitManual={submitManualPaperOrder}
                  /> : null}

                  <div className="mt-4 rounded-lg border border-slate-200 p-4 dark:border-slate-800">
                    <div className="flex items-start justify-between gap-3">
                      <p className="text-xs text-slate-400">Run log</p>
                    </div>
                    {experiment.run_details.run_log?.length ? (
                      <div className="mt-3 space-y-3">
                        {experiment.run_details.run_log.map((entry, index) => (
                          <div key={`${experiment.id}-${entry.ticker}-${index}`} className="rounded-lg border border-slate-200 p-3 text-sm dark:border-slate-800">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="font-medium">{entry.ticker}</span>
                              {entry.entity_name ? <span className="text-muted">{entry.entity_name}</span> : null}
                              <span className="text-muted">{entry.action.toUpperCase()}</span>
                              <span className="text-muted">
                                {entry.quantity.toFixed(2)} @ {formatCurrency(entry.price)}
                              </span>
                            </div>
                            <p className="mt-2 text-muted">{readableMachineText(entry.rationale)}</p>
                            <p className="mt-2 text-muted">
                              stance {readableMachineText(entry.stance) || "not set"} · confidence {readableMachineText(entry.confidence_band) || "not set"}
                              {entry.actual_weight_pct != null ? ` · actual weight ${entry.actual_weight_pct.toFixed(2)}%` : ""}
                            </p>
                            {entry.thesis_summary ? (
                              <p className="mt-2 text-muted">{readableMachineText(entry.thesis_summary)}</p>
                            ) : null}
                            <p className="mt-2 text-muted">
                              buying power after trade: {formatCurrency(entry.post_trade_buying_power)}
                            </p>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <p className="mt-3 text-sm text-muted">No detailed run log stored yet.</p>
                    )}
                  </div>
                </details>
              </article>
            ))
          )}
        </section>
        <section id="launch-experiment" className="scroll-mt-[calc(var(--app-header-height)+1rem)] self-start space-y-6 xl:sticky xl:top-[calc(var(--app-header-height)+1rem)] xl:max-h-[calc(100vh-var(--app-header-height)-2rem)] xl:overflow-y-auto xl:pr-1">

          {/* Runs lead the page; the launch form opens on demand, or by itself when there are no runs. */}
          <DeferredDisclosure key={loadedOnce && experiments.length === 0 ? "empty" : "runs"} initiallyOpen={loadedOnce && experiments.length === 0}
            className="rounded-lg border border-line bg-panel p-5" contentClassName="mt-4"
            title={<h2 className="inline text-sm font-semibold text-foreground">Launch a new experiment</h2>}>
          <form onSubmit={createExperiment} className="space-y-5">
            <div className="flex items-start justify-between gap-4">
              <div>
                <p className="text-sm text-muted">
                  Describe how the paper portfolio should behave, then define the mechanism, comparison policy and observation window.
                </p>
              </div>
              {!autoRun ? (
                <div>
                  <p className="text-xs font-medium text-muted">Starting book</p>
                  <div className="mt-2 grid grid-cols-2 rounded-md border border-slate-300 p-1 dark:border-slate-700" role="group" aria-label="Paper account starting book">
                    <button
                      type="button"
                      onClick={() => setAccountBasis("clone_portfolio")}
                      className={`rounded px-3 py-2 text-sm font-medium ${accountBasis === "clone_portfolio" ? "bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-950" : "text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white"}`}
                    >
                      Clone live book
                    </button>
                    <button
                      type="button"
                      onClick={() => setAccountBasis("cash_only")}
                      className={`rounded px-3 py-2 text-sm font-medium ${accountBasis === "cash_only" ? "bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-950" : "text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white"}`}
                    >
                      Cash only
                    </button>
                  </div>
                  {accountBasis === "cash_only" ? (
                    <label className="mt-3 block text-xs font-medium text-muted">
                      Starting paper cash
                      <input
                        value={startingCash}
                        onChange={(event) => setStartingCash(event.target.value)}
                        type="number"
                        min="0.01"
                        step="0.01"
                        className="mt-2 block w-full rounded-md border border-slate-300 bg-white px-3 py-2.5 text-sm text-slate-900 focus:border-slate-500 focus:outline-none dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                      />
                    </label>
                  ) : null}
                  <p className="mt-2 text-xs text-muted">
                    {accountBasis === "clone_portfolio"
                      ? "Starts with a deterministic copy of current tracked positions and buying power."
                      : "Starts with only the paper cash entered above."}
                  </p>
                </div>
              ) : null}
            </div>

            <div className="space-y-4">
              <div>
                <p className="text-xs font-medium text-muted">Account mode</p>
                <div className="mt-2 grid grid-cols-2 rounded-md border border-slate-300 p-1 dark:border-slate-700" role="group" aria-label="Paper account mode">
                  <button
                    type="button"
                    onClick={() => setAutoRun(true)}
                    className={`rounded px-3 py-2 text-sm font-medium ${autoRun ? "bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-950" : "text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white"}`}
                  >
                    Autonomous
                  </button>
                  <button
                    type="button"
                    onClick={() => setAutoRun(false)}
                    className={`rounded px-3 py-2 text-sm font-medium ${!autoRun ? "bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-950" : "text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white"}`}
                  >
                    Manual
                  </button>
                </div>
                <p className="mt-2 text-xs text-muted">
                  {autoRun
                    ? "Prophet proposes bounded target weights; the paper broker alone validates and fills orders."
                    : "You submit simulated orders through a ticket. No model action and no real-broker routing."}
                </p>
              </div>
              <div>
                <label className="block text-xs font-medium text-muted">Experiment name</label>
                <input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  className="mt-2 block w-full rounded-md border border-slate-300 bg-white px-3 py-2.5 text-sm text-slate-900 focus:border-slate-500 focus:outline-none focus:ring-2 focus:ring-slate-900/10 dark:border-slate-700 dark:bg-slate-900 dark:text-white dark:focus:ring-white/10"
                />
              </div>

              {autoRun ? <div className="space-y-3 text-xs">
                <label className="block">Hypothesis family
                  <select value={familyId} onChange={event => {
                    const id = event.target.value; setFamilyId(id);
                    const identity = families.find(row => row.id === id)?.identity;
                    if (identity) { setMechanism(identity.mechanism ?? ""); setCounterfactual(identity.counterfactual ?? ""); setHorizonDays(String((identity.horizon_seconds ?? 604800) / 86400)); }
                  }} className="mt-2 w-full rounded border border-slate-300 bg-transparent p-2 dark:border-slate-700">
                    <option value="">Define a new family</option>
                    {families.filter(row => row.identity.identity_status === "structured" && row.identity.subjects?.length === 1 && row.identity.subjects[0] === "portfolio").map(row => <option key={row.id} value={row.id}>{row.description}</option>)}
                  </select>
                </label>
                <label className="block">Underlying mechanism<input required value={mechanism} readOnly={Boolean(familyId)} onChange={event => setMechanism(event.target.value)} className="mt-1 w-full rounded border border-slate-300 bg-transparent p-2 dark:border-slate-700" /></label>
                <label className="block">Counterfactual to test<input required value={counterfactual} readOnly={Boolean(familyId)} onChange={event => setCounterfactual(event.target.value)} className="mt-1 w-full rounded border border-slate-300 bg-transparent p-2 dark:border-slate-700" /></label>
                <label className="block">Observation horizon in days<input type="number" min="0.0000115741" max="1825" step="any" required value={horizonDays} readOnly={Boolean(familyId)} onChange={event => setHorizonDays(event.target.value)} className="mt-1 w-full rounded border border-slate-300 bg-transparent p-2 dark:border-slate-700" /></label>
                <p className="text-slate-500">Reuse the family when only the wording changes. Different mechanisms, counterfactuals or horizons create separate tests.</p>
              </div> : null}
              <div>
                <label className="block text-xs font-medium text-muted">{autoRun ? "Policy prompt" : "Account note (for you; Prophet does not act on it)"}</label>
                <textarea
                  value={operatorPrompt}
                  onChange={(e) => setOperatorPrompt(e.target.value)}
                  rows={4}
                  placeholder={autoRun ? "Example: Act more defensively if the thesis is thin, keep 20% cash, and test exiting non-conviction positions." : "Optional note describing what this manual paper account is testing."}
                  className="mt-2 block min-h-[140px] w-full rounded-md border border-slate-300 bg-white px-3 py-2.5 text-sm text-slate-900 focus:border-slate-500 focus:outline-none focus:ring-2 focus:ring-slate-900/10 dark:border-slate-700 dark:bg-slate-900 dark:text-white dark:focus:ring-white/10"
                />
              </div>
            </div>

            <button disabled={saving || (autoRun && (!operatorPrompt.trim() || !mechanism.trim() || !counterfactual.trim() || !(Number(horizonDays) > 0 && Number(horizonDays) <= 1825))) || (!autoRun && accountBasis === "cash_only" && !(Number(startingCash) > 0))} className="w-full rounded-md bg-slate-900 px-4 py-2.5 text-sm font-medium text-white hover:bg-slate-700 disabled:opacity-50 dark:bg-slate-100 dark:text-slate-950 dark:hover:bg-slate-300">
              {saving ? "Creating..." : autoRun ? "Start shadow run" : "Open paper account"}
            </button>
          </form>
          </DeferredDisclosure>

          <details className="rounded-lg border border-line bg-panel p-5">
            <summary className="list-none cursor-pointer">
              <div className="flex items-start justify-between gap-4">
                <div>
                  <h2 className="text-sm font-semibold text-foreground">Automation</h2>
                  <p className="mt-2 text-sm text-muted">
                    Shadow refresh and agent reflection keep parallel experiments moving even when you are not on this page.
                  </p>
                </div>
                <div className="flex items-center gap-3">
                  <button onClick={() => void loadState()} className="text-xs font-medium text-slate-600 hover:text-slate-950 dark:text-slate-300 dark:hover:text-white">
                    Refresh
                  </button>
                </div>
              </div>
            </summary>
            <div className="mt-4 divide-y divide-line">
              {automation?.jobs.map((job) => (
                <div key={job.name} className="py-4 first:pt-0 last:pb-0">
                  <div className="flex flex-col items-start gap-3 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
                    <div className="min-w-0">
                      <p className="font-medium">{job.name}</p>
                      <p className="text-sm text-muted">{readableMachineText(job.detail) || "No detail yet."}</p>
                    </div>
                    <button
                      onClick={() => void triggerAutomation(job.name)}
                      disabled={runningJob !== null}
                      className="shrink-0 rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-50 dark:border-slate-700"
                    >
                      Run now
                    </button>
                  </div>
                  <p className="mt-2 text-xs font-mono text-slate-400">
                    status={job.last_status} interval={job.interval_seconds ?? 0}s last={job.last_run_at ?? "never"}
                  </p>
                </div>
              ))}
            </div>
          </details>
        </section>

        <div id="early-warning-trial" className="scroll-mt-[calc(var(--app-header-height)+1rem)] xl:col-span-2"><AdvisoryTrialPanel /></div>
        <div className="xl:col-span-2"><ShadowLifecycleSummary counts={counts} reviewLink={false} /></div>
        <ShadowLabProcess />

      </main>
    </div>
  );
}

type ManualOrderDraft = { ticker: string; side: "buy" | "sell"; quantity: number; rationale: string; client_request_id: string };

function PaperBrokerLedger({
  experiment,
  cancelingOrderId,
  submittingOrder,
  onCancel,
  onSubmitManual,
}: {
  experiment: ShadowExperiment;
  cancelingOrderId: string | null;
  submittingOrder: boolean;
  onCancel: (experimentId: string, orderId: string) => Promise<void>;
  onSubmitManual: (
    experimentId: string,
    order: ManualOrderDraft,
  ) => Promise<string>;
}) {
  const [ticker, setTicker] = useState("");
  const [side, setSide] = useState<"buy" | "sell">("buy");
  const [quantity, setQuantity] = useState("");
  const [rationale, setRationale] = useState("");
  const [orderError, setOrderError] = useState<string | null>(null);
  const pendingDraft = useRef<{ signature: string; id: string } | null>(null);
  const account = experiment.run_details.paper_account;
  const orders = experiment.orders ?? [];
  const fills = experiment.fills ?? [];
  const accountEvents = experiment.account_events ?? [];
  const paperPositions = experiment.paper_positions ?? [];
  const isManual = experiment.execution_mode === "manual";
  if (!isManual && !account && orders.length === 0) return null;

  async function submitOrder(event: React.FormEvent) {
    event.preventDefault();
    const parsedQuantity = Number(quantity);
    if (!ticker.trim() || !Number.isFinite(parsedQuantity) || parsedQuantity <= 0) return;
    if (submittingOrder) return;
    const draft = {
      ticker: ticker.trim().toUpperCase(),
      side,
      quantity: parsedQuantity,
      rationale: rationale.trim() || "User-submitted paper order.",
    };
    const signature = JSON.stringify(draft);
    if (pendingDraft.current?.signature !== signature) pendingDraft.current = { signature, id: crypto.randomUUID() };
    setOrderError(null);
    try {
      const status = await onSubmitManual(experiment.id, { ...draft, client_request_id: pendingDraft.current.id });
      pendingDraft.current = null;
      if (status === "accepted" || status === "filled") {
        setQuantity("");
        setRationale("");
      }
    } catch (error) {
      setOrderError(error instanceof Error ? error.message : "The simulator did not confirm the order. Retry this draft.");
    }
  }

  return (
    <section className="mt-5 border-t border-slate-200 pt-5 dark:border-slate-800">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-xs font-semibold text-slate-500 dark:text-slate-300">Paper broker ledger</p>
          <p className="mt-1 text-sm text-muted">{isManual ? "Only simulated fills change this account." : "Prophet proposes orders. Only simulated fills change this account."}</p>
        </div>
        <span className="rounded border border-slate-300 px-2 py-1 text-xs text-slate-600 dark:border-slate-700 dark:text-slate-300">
          {account?.provider?.replaceAll("_", " ") ?? "local simulator"} · {fills.length} fill{fills.length === 1 ? "" : "s"}
        </span>
      </div>

      {isManual ? (
        <form onSubmit={submitOrder} className="mt-4 border-y border-slate-200 py-4 dark:border-slate-800">
          <div className="flex flex-wrap items-end gap-3">
            <label className="min-w-[120px] flex-1 text-xs font-medium text-muted">
              Ticker
              <input
                value={ticker}
                onChange={(event) => setTicker(event.target.value.toUpperCase())}
                placeholder="EXMPL"
                maxLength={24}
                className="mt-2 block w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm uppercase text-slate-900 focus:border-slate-500 focus:outline-none dark:border-slate-700 dark:bg-slate-900 dark:text-white"
              />
            </label>
            <div className="text-xs font-medium text-muted">
              Side
              <div className="mt-2 flex rounded-md border border-slate-300 p-1 dark:border-slate-700" role="group" aria-label="Paper order side">
                {(["buy", "sell"] as const).map((value) => (
                  <button
                    key={value}
                    type="button"
                    onClick={() => setSide(value)}
                    className={`rounded px-3 py-1.5 text-sm font-medium ${side === value ? "bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-950" : "text-muted"}`}
                  >
                    {value === "buy" ? "Buy" : "Sell"}
                  </button>
                ))}
              </div>
            </div>
            <label className="min-w-[140px] flex-1 text-xs font-medium text-muted">
              Quantity
              <input
                value={quantity}
                onChange={(event) => setQuantity(event.target.value)}
                type="number"
                min="0"
                step="any"
                placeholder="0.00"
                className="mt-2 block w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-slate-500 focus:outline-none dark:border-slate-700 dark:bg-slate-900 dark:text-white"
              />
            </label>
            <button
              type="submit"
              disabled={submittingOrder || !ticker.trim() || !(Number(quantity) > 0)}
              className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-slate-100 dark:text-slate-950"
            >
              {submittingOrder ? "Submitting..." : "Submit paper order"}
            </button>
          </div>
          <label className="mt-3 block text-xs font-medium text-muted">
            Rationale
            <input
              value={rationale}
              onChange={(event) => setRationale(event.target.value)}
              placeholder="What this simulated order is testing"
              maxLength={1000}
              className="mt-2 block w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-slate-500 focus:outline-none dark:border-slate-700 dark:bg-slate-900 dark:text-white"
            />
          </label>
          <p className="mt-3 text-xs text-muted">
            Market/day simulation only. The broker rejects untracked tickers, oversells, insufficient buying power, and buys above the configured per-order equity cap. Outside regular hours, valid orders wait without changing positions.
          </p>
          {orderError ? <p role="alert" className="mt-2 text-sm text-red-500">{orderError}</p> : null}
        </form>
      ) : null}

      {account ? (
        <div className="mt-4 grid grid-cols-2 gap-x-6 gap-y-3 border-y border-slate-200 py-4 text-sm md:grid-cols-3 dark:border-slate-800">
          <Metric label="Equity" value={formatCurrency(account.equity)} />
          <Metric label="Cash" value={formatCurrency(account.cash)} />
          <Metric label="Reserved" value={formatCurrency(account.cash_reserved)} />
          <Metric label="Buying power" value={formatCurrency(account.buying_power)} />
          <Metric label="Positions value" value={formatCurrency(account.market_value)} />
          <Metric label="Paper positions" value={String(account.position_count ?? 0)} />
        </div>
      ) : null}

      {paperPositions.length ? (
        <div className="mt-4 overflow-x-auto">
          <table className="w-full min-w-[720px] border-collapse text-left text-sm">
            <thead className="border-b border-slate-200 text-xs text-slate-500 dark:border-slate-800 dark:text-slate-400">
              <tr>
                <th className="py-2 pr-4 font-medium">Position</th>
                <th className="px-4 py-2 text-right font-medium">Quantity</th>
                <th className="px-4 py-2 text-right font-medium">Average cost</th>
                <th className="px-4 py-2 text-right font-medium">Last mark</th>
                <th className="px-4 py-2 text-right font-medium">Market value</th>
                <th className="py-2 pl-4 text-right font-medium">Unrealized P&amp;L</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {paperPositions.map(position => (
                <tr key={position.security_id}>
                  <td className="py-3 pr-4">
                    <p className="font-medium text-foreground">{position.ticker}</p>
                    <p className="mt-1 text-xs text-muted">
                      {position.weight_pct.toFixed(2)}% of paper equity
                      {position.marked_at ? ` · marked ${formatDate(position.marked_at)}` : ""}
                    </p>
                  </td>
                  <td className="px-4 py-3 text-right tabular-nums">{position.quantity.toFixed(4)}</td>
                  <td className="px-4 py-3 text-right tabular-nums">{formatCurrency(position.avg_cost_basis)}</td>
                  <td className="px-4 py-3 text-right tabular-nums">{formatCurrency(position.current_price)}</td>
                  <td className="px-4 py-3 text-right tabular-nums">{formatCurrency(position.market_value)}</td>
                  <td className={`py-3 pl-4 text-right tabular-nums ${position.unrealized_pnl >= 0 ? "text-emerald-700 dark:text-emerald-300" : "text-red-700 dark:text-red-300"}`}>
                    {formatCurrency(position.unrealized_pnl)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : isManual ? (
        <p className="mt-4 text-sm text-muted">This paper account does not hold any positions yet.</p>
      ) : null}

      {accountEvents.length ? (
        <div className="mt-5 border-t border-slate-200 pt-4 dark:border-slate-800">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <p className="text-xs font-semibold text-slate-500 dark:text-slate-300">
              Account events
            </p>
            <p className="text-xs text-muted">
              Settled portfolio events applied once to this paper account
            </p>
          </div>
          <div className="mt-2 divide-y divide-line">
            {accountEvents.map(event => (
              <div key={event.id} className="grid gap-2 py-3 text-sm md:grid-cols-[minmax(0,1fr)_auto] md:gap-6">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-foreground">{event.ticker}</span>
                    <span className="capitalize text-foreground">{event.event_type}</span>
                    <AccountEventStatus status={event.status} />
                  </div>
                  <p className="mt-1 text-muted">{readableMachineText(event.detail)}</p>
                  <p
                    className="mt-1 text-xs text-muted"
                    title="Derivation records whether the amount came directly from broker provenance or was reconstructed from the settled transaction ledger."
                  >
                    {event.derivation.replaceAll("_", " ")}
                  </p>
                </div>
                <div className="text-left text-xs tabular-nums text-slate-500 md:text-right dark:text-slate-400">
                  <p>{formatDate(event.occurred_at)}</p>
                  {event.event_type === "split" ? (
                    <p className="mt-1">{event.quantity_before.toFixed(4)} → {event.quantity_after.toFixed(4)} shares</p>
                  ) : (
                    <p className="mt-1">cash {formatCurrency(event.cash_before)} → {formatCurrency(event.cash_after)}</p>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      ) : null}

      {orders.length ? (
        <div className="mt-3 divide-y divide-line">
          {orders.map(order => {
            const fill = fills.find(item => item.order_id === order.id);
            const intent = order.source_decision_json ?? {};
            const targetWeight = typeof intent.model_target_weight_pct === "number" ? intent.model_target_weight_pct : null;
            const adjustments = Array.isArray(intent.size_adjustments) ? intent.size_adjustments.filter(item => typeof item === "string") as string[] : [];
            return (
              <div key={order.id} className="grid gap-2 py-4 text-sm md:grid-cols-[minmax(0,1fr)_auto] md:gap-6">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-foreground">{order.ticker}</span>
                    <span>{order.side.toUpperCase()} {order.requested_quantity.toFixed(4)}</span>
                    <OrderStatus status={order.status} reason={order.rejection_reason} />
                    {order.status === "accepted" ? (
                      <button
                        type="button"
                        onClick={() => void onCancel(experiment.id, order.id)}
                        disabled={cancelingOrderId === order.id}
                        className="text-xs font-medium text-slate-600 underline-offset-4 hover:underline disabled:opacity-50 dark:text-slate-300"
                      >
                        {cancelingOrderId === order.id ? "Canceling..." : "Cancel"}
                      </button>
                    ) : null}
                  </div>
                  <p className="mt-1 text-muted">
                    submitted {formatDate(order.submitted_at)} · {order.order_type} / {order.time_in_force}
                    {targetWeight == null ? "" : ` · target ${targetWeight.toFixed(2)}%`}
                  </p>
                  {fill ? (
                    <p className="mt-1 text-foreground">
                      filled {fill.quantity.toFixed(4)} @ {formatCurrency(fill.price)} · notional {formatCurrency(fill.gross_notional)} · slippage {fill.slippage_bps.toFixed(1)} bps
                    </p>
                  ) : null}
                  {order.rejection_reason ? <p className="mt-1 text-red-600 dark:text-red-300">{order.rejection_reason.replaceAll("_", " ")}</p> : null}
                  {adjustments.map((adjustment, index) => <p key={`${order.id}-adjustment-${index}`} className="mt-1 text-caution">{adjustment}</p>)}
                  <p className="mt-2 text-muted">{readableMachineText(order.rationale)}</p>
                </div>
                <div className="text-left text-xs text-slate-500 md:text-right dark:text-slate-400">
                  <p>reference {formatCurrency(order.reference_price)}</p>
                  <p className="mt-1">session {order.quote_session?.replaceAll("_", " ") ?? "unknown"}</p>
                  {order.evidence_refs_json.length ? <p className="mt-1">{order.evidence_refs_json.length} evidence ref{order.evidence_refs_json.length === 1 ? "" : "s"}</p> : null}
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        <p className="mt-4 text-sm text-muted">No paper orders have been submitted for this run.</p>
      )}
    </section>
  );
}

function OrderStatus({ status, reason }: { status: string; reason?: string | null }) {
  const tone = status === "filled"
    ? "border-emerald-300 text-emerald-700 dark:border-emerald-800 dark:text-emerald-300"
    : status === "rejected"
      ? "border-red-300 text-red-700 dark:border-red-800 dark:text-red-300"
      : "border-amber-300 text-amber-700 dark:border-amber-800 dark:text-amber-300";
  return <span title={reason ?? undefined} className={`rounded border px-2 py-0.5 text-xs font-medium ${tone}`}>{status}</span>;
}

function AccountEventStatus({ status }: { status: string }) {
  const tone = status === "applied"
    ? "border-emerald-300 text-emerald-700 dark:border-emerald-800 dark:text-emerald-300"
    : status === "rejected"
      ? "border-red-300 text-red-700 dark:border-red-800 dark:text-red-300"
      : status === "needs_reconciliation"
        ? "border-amber-300 text-amber-700 dark:border-amber-800 dark:text-amber-300"
        : "border-slate-300 text-slate-600 dark:border-slate-700 dark:text-slate-300";
  return (
    <span className={`rounded border px-2 py-0.5 text-xs font-medium ${tone}`}>
      {status.replaceAll("_", " ")}
    </span>
  );
}

function ExperimentSetup({ experiment }: { experiment: ShadowExperiment }) {
  const profile = experiment.report?.opportunity_summary ?? experiment.discovery_profile;
  const snapshot = experiment.snapshot_summary;
  const manual = experiment.execution_mode === "manual";
  const currency = (value?: number | null) => value == null ? "Unavailable" : safeFormatCurrency(value, 2);
  const facts = [
    ["Started by", [experiment.trigger_type, experiment.initiated_by].filter(Boolean).map(formatUserLabel).join(" · ") || "Unspecified"],
    ["Starting paper account", snapshot.paper_starting_cash != null
      ? `${currency(snapshot.paper_starting_cash)} in cash`
      : snapshot.holding_count == null ? "Holdings count unavailable" : `${snapshot.holding_count} live holdings cloned`],
    ["Guidance mode", manual ? "User directed" : experiment.guidance_mode ? formatUserLabel(experiment.guidance_mode) : "Follow existing policy"],
    ["Decision horizon", experiment.horizon_label ? formatUserLabel(experiment.horizon_label) : "Unspecified"],
  ];
  return <section aria-label="Experiment setup" className="mt-5 min-w-0 space-y-3">
    <dl className="grid gap-x-5 gap-y-3 border-y border-line py-3 text-sm sm:grid-cols-2 xl:grid-cols-4">
      {facts.map(([label, value]) => <div key={label}><dt className="text-muted">{label}</dt><dd className="mt-1 font-medium">{value}</dd></div>)}
    </dl>
    <OpportunitySummary profile={profile} />
    {!profile?.investable_thesis && experiment.trigger_reason && <p className="max-w-[76ch] whitespace-pre-wrap text-sm leading-relaxed">{readableMachineText(experiment.trigger_reason)}</p>}
    <details className="border border-line p-3">
      <summary className="cursor-pointer text-sm font-medium">Starting balances, policy, and setup record</summary>
      <div className="mt-3 space-y-4 text-sm">
        <dl className="flex flex-wrap gap-x-6 gap-y-2 tabular-nums">
          {snapshot.paper_starting_cash == null && <>
            <div><dt className="text-muted">Starting market value</dt><dd>{currency(snapshot.total_market_value)}</dd></div>
            <div><dt className="text-muted">Starting buying power</dt><dd>{currency(snapshot.remaining_buying_power)}</dd></div>
          </>}
          <div><dt className="text-muted">Created</dt><dd>{formatDate(experiment.created_at)}</dd></div>
          {experiment.completed_at && <div><dt className="text-muted">Completed</dt><dd>{formatDate(experiment.completed_at)}</dd></div>}
        </dl>
        <div className="max-w-[76ch] space-y-4">
          {experiment.policy_description && <div><h3 className="mb-1 font-medium">Recorded policy</h3><p className="whitespace-pre-wrap leading-relaxed text-muted">{experiment.policy_description}</p></div>}
          {(manual || experiment.guidance_summary) && <div><h3 className="mb-1 font-medium">Guidance in this run</h3><p className="whitespace-pre-wrap leading-relaxed text-muted">{manual ? "Orders submitted through the manual ticket change this paper account." : experiment.guidance_summary}</p></div>}
          {profile?.investable_thesis && experiment.trigger_reason && <details>
            <summary className="cursor-pointer font-medium">Original trigger record</summary>
            <p className="mt-2 whitespace-pre-wrap leading-relaxed text-muted">{readableMachineText(experiment.trigger_reason)}</p>
          </details>}
        </div>
      </div>
    </details>
  </section>;
}

function OpportunitySummary({
  profile,
}: {
  profile?: ShadowExperiment["discovery_profile"] | null;
}) {
  if (!profile || !profile.investable_thesis) return null;
  const evidence = profile.evidence_to_check ?? [];
  const falsifiers = profile.falsification_tests ?? [];
  const controls = profile.risk_controls ?? [];
  const leading = profile.leading_indicators ?? [];
  const lagging = profile.lagging_confirmations ?? [];
  const uncertainties = profile.uncertainties ?? [];
  const evidenceSnapshot = profile.evidence_snapshot ?? [];
  const stage = profile.signal_stage?.replaceAll("_", " ");
  const pricedIn = profile.priced_in_assessment?.replaceAll("_", " ");
  return (
    <div className="min-w-0 space-y-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="font-semibold">Experiment hypothesis</h3>
        <p className="text-muted">{[stage, profile.opportunity_type?.replaceAll("_", " "), profile.priority_score == null ? null : `Priority ${(profile.priority_score * 100).toFixed(0)}%`].filter(Boolean).join(" · ")}</p>
      </div>
      <dl className="grid gap-4 leading-relaxed lg:grid-cols-2">
        <div className="max-w-[76ch]"><dt className="font-medium">Thesis</dt><dd className="text-muted">{profile.investable_thesis}</dd></div>
        {profile.why_now && <div className="max-w-[76ch]"><dt className="font-medium">Why now</dt><dd className="text-muted">{profile.why_now}</dd></div>}
      </dl>
      <details className="border border-line p-3">
        <summary className="cursor-pointer font-medium">Evidence, assumptions, and risk controls</summary>
        <dl className="mt-3 grid gap-4 leading-relaxed lg:grid-cols-2">
          {pricedIn && <div className="max-w-[76ch]"><dt className="font-medium">What may be priced in</dt><dd className="text-muted">{pricedIn}</dd></div>}
          {profile.portfolio_transmission && <div className="max-w-[76ch]"><dt className="font-medium">Portfolio impact</dt><dd className="text-muted">{profile.portfolio_transmission}</dd></div>}
          {profile.expected_edge && <div className="max-w-[76ch]"><dt className="font-medium">Expected edge</dt><dd className="text-muted">{profile.expected_edge}</dd></div>}
        </dl>
      <div className="mt-3 grid gap-3 lg:grid-cols-3">
        {leading.length ? <CompactList title="Leading evidence" items={leading} /> : null}
        {lagging.length ? <CompactList title="Still unconfirmed" items={lagging} /> : null}
        {uncertainties.length ? <CompactList title="Uncertainty" items={uncertainties} /> : null}
        {evidence.length ? <CompactList title="Evidence to check" items={evidence} /> : null}
        {falsifiers.length ? <CompactList title="Falsifies if" items={falsifiers} /> : null}
        {controls.length ? <CompactList title="Risk controls" items={controls} /> : null}
      </div>
      {evidenceSnapshot.length ? (
        <details className="mt-4 border-t border-slate-200 pt-3 dark:border-slate-800">
          <summary className="cursor-pointer text-xs font-medium text-muted">
            Point-in-time evidence ({evidenceSnapshot.length})
            {profile.captured_at ? ` · captured ${formatDate(profile.captured_at)}` : ""}
          </summary>
          <div className="mt-3 space-y-2 text-xs text-muted">
            {evidenceSnapshot.map((item) => (
              <div key={item.ref} className="min-w-0 border-l-2 border-slate-200 pl-3 dark:border-slate-700">
                <p className="font-medium text-foreground">
                  {[item.ticker, item.kind?.replaceAll("_", " "), item.source].filter(Boolean).join(" · ") || item.ref}
                </p>
                <div className="mt-1 leading-relaxed [overflow-wrap:anywhere]">
                  <RecordFields value={item.summary ?? item.ref} />
                </div>
                <p className="mt-1">
                  {item.as_of ? formatDate(item.as_of) : "Date not supplied"} · {item.ref}
                  {item.url ? (
                    <> · <a href={item.url} target="_blank" rel="noreferrer" className="text-sky-600 hover:underline dark:text-sky-300">source</a></>
                  ) : null}
                </p>
              </div>
            ))}
          </div>
        </details>
      ) : null}
      </details>
    </div>
  );
}

function ShadowLabProcess() {
  const steps = [
    ["1", "Snapshot", "Freeze the starting portfolio and evidence state."],
    ["2", "Policy", "State the behavior, expected edge, and guardrails."],
    ["3", "Paper path", "Simulate orders through the paper broker only."],
    ["4", "Observe", "Record checkpoints, evidence changes, and decisions."],
    ["5", "Compare", "Measure against the live book and retain the lesson."],
  ];
  return (
    <section className="border-y border-line py-3 xl:col-span-2">
      <p className="mb-2 text-xs text-muted">Paper accounts only · No real orders or money movement</p>
      <DeferredDisclosure title="How shadow experiments work">
      <p className="text-sm text-muted">Every run preserves its starting point, simulated decisions, comparison, and learning trail.</p>
      <ol className="mt-4 grid gap-4 sm:grid-cols-5">
        {steps.map(([number, label, detail]) => (
          <li key={label} className="min-w-0 border-l-2 border-slate-300 pl-2 sm:pl-3 dark:border-slate-700">
            <p className="text-xs font-semibold text-slate-400">{number}</p>
            <p className="mt-1 break-words text-xs font-semibold leading-4 text-slate-800 sm:text-sm dark:text-slate-100">{label}</p>
            <p className="mt-1 text-xs leading-5 text-muted">{detail}</p>
          </li>
        ))}
      </ol>
      </DeferredDisclosure>
    </section>
  );
}

function ExperimentJourney({ experiment }: { experiment: ShadowExperiment }) {
  if (experiment.execution_mode === "manual") {
    return (
      <p className="mt-4 border-t border-line pt-3 text-sm text-muted">
        Manual paper account. Open the paper order ticket below to place an order.
      </p>
    );
  }

  const checkpoint = experiment.run_details.latest_checkpoint;
  const progress = experiment.run_details.progress;
  const live = experiment.report?.actual_outcome?.actual_portfolio_return;
  const paper = experiment.report?.actual_outcome?.shadow_portfolio_return;
  const final = experiment.run_status === "completed";
  const nextStatus = shadowCheckpointStatus(experiment);
  const failureLabels: Record<string, string> = {
    timeout: "The model analysis timed out.",
    provider_wait: "Prophet was waiting for the model provider.",
    request_budget: "The request time limit was too short for the available model.",
  };
  const failure = failureLabels[checkpoint?.plan_issue ?? ""] ?? "No validated analysis plan was available.";
  const activity = shadowCheckpointActivity(checkpoint);

  return (
    <section className="mt-4 space-y-3 border-y border-line py-4 text-sm">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h3 className="font-semibold">{final ? "Final checkpoint" : "Latest checkpoint"}</h3>
        {checkpoint?.captured_at ? (
          <p className="text-xs text-muted">
            {formatDate(checkpoint.captured_at)}
            {progress?.target_steps ? ` · ${checkpoint.step_index ?? progress.step_count} of ${progress.target_steps}` : ""}
          </p>
        ) : null}
      </div>
      {checkpoint?.plan_source === "fallback" ? <p className="text-caution">{failure} New decisions defaulted to hold.</p> : null}
      {checkpoint?.plan_source === "window_closed" ? <p>The planned paper window ended. This checkpoint recorded closing values.</p> : null}
      {activity ? <p>{activity}</p> : null}
      {!checkpoint ? <p className="text-muted">{progress?.step_count ? "Open the stored checkpoints for details." : "No checkpoint recorded yet."}</p> : null}
      {checkpoint?.research_goal ? <p className="text-muted">Research question · {checkpoint.research_goal}</p> : null}
      {paper != null && live != null ? (
        <div className="space-y-1 text-muted">
          <p>{final ? "Final comparison" : "Returns so far"} · Paper {formatPct(paper)} · Live {formatPct(live)}</p>
          {experiment.run_details.actual_cash_basis === "starting_cash" ? (
            <p className="text-xs">The live comparison uses this run&apos;s starting cash balance.</p>
          ) : experiment.run_details.actual_cash_basis === "cash_ledger" ? (
            <p className="text-xs">The live comparison includes deposits and withdrawals.</p>
          ) : null}
        </div>
      ) : null}
      {!final && ["waiting", "due", "overdue", "queued", "running", "failed"].includes(experiment.lifecycle_state) ? (
        <p className="text-muted">
          {nextStatus}{experiment.lifecycle_state === "waiting" && progress?.next_checkpoint_at ? ". New relevant evidence can bring it forward." : ""}
        </p>
      ) : null}
    </section>
  );
}

function LatestCheckpointDecisions({ experiment }: { experiment: ShadowExperiment }) {
  const latest = experiment.run_details.latest_checkpoint;
  const entries = experiment.run_details.run_log?.filter(
    (entry) => entry.step_index != null && entry.step_index === latest?.step_index,
  ) ?? [];
  if (!entries.length) return null;
  const holds = new Map<string, string[]>();
  const otherDecisions = entries.filter((entry) => {
    if (entry.action !== "hold" || entry.order_status !== "not_submitted") return true;
    const names = holds.get(entry.rationale) ?? [];
    if (!names.includes(entry.ticker)) names.push(entry.ticker);
    holds.set(entry.rationale, names);
    return false;
  });

  return (
    <section className="my-4">
      <h4 className="mb-2 font-medium">What the latest checkpoint recorded</h4>
      <ul className="divide-y divide-line border-y border-line text-sm">
        {[...holds].map(([reason, names]) => (
          <li key={reason} className="space-y-1 py-2">
            <p className="font-medium">Hold · {names.join(", ")}</p>
            {reason ? <p className="text-muted">{readableMachineText(reason)}</p> : null}
          </li>
        ))}
        {otherDecisions.map((entry, index) => (
          <li key={`${entry.ticker}-${index}`} className="grid gap-x-3 gap-y-1 py-2 sm:grid-cols-[7rem_minmax(0,1fr)]">
            <span className="font-medium">{entry.ticker} · {labelText(entry.action)}</span>
            <div className="min-w-0 text-muted">
              <p>{readableMachineText(entry.rationale)}</p>
              {entry.order_status && entry.order_status !== "not_submitted" ? (
                <p className="mt-1 text-xs">Paper broker · {labelText(entry.order_status)}{entry.order_status === "filled" ? ` · ${entry.quantity} shares` : ""}</p>
              ) : null}
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

function CompactList({ title, items }: { title: string; items: string[] }) {
  return (
    <div className="min-w-0 border-l-2 border-slate-200 pl-3 [overflow-wrap:anywhere] dark:border-slate-700">
      <p className="text-xs font-medium text-muted">{title}</p>
      <ul className="mt-2 space-y-1 text-muted">
        {items.slice(0, 4).map((item) => (
          <li key={item}>• {item}</li>
        ))}
      </ul>
    </div>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="border-l-2 border-slate-200 py-1 pl-3 dark:border-slate-700">
      <p className="text-xs text-muted">{label}</p>
      <p className="mt-1 text-xl font-semibold">{value}</p>
    </div>
  );
}

function StatusBadge({ status }: { status: string }) {
  const normalized = status === "pending" ? "queued" : status;
  const className =
    normalized === "completed"
      ? "bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300"
      : normalized === "running"
      ? "bg-sky-50 text-sky-700 dark:bg-sky-950/40 dark:text-sky-300"
      : normalized === "queued"
      ? "bg-sky-50 text-sky-700 dark:bg-sky-950/40 dark:text-sky-300"
      : normalized === "failed"
      ? "bg-rose-50 text-rose-700 dark:bg-rose-950/40 dark:text-rose-300"
      : normalized === "skipped"
      ? "bg-amber-50 text-amber-700 dark:bg-amber-950/40 dark:text-amber-300"
      : "bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300";
  return <span className={`rounded px-2 py-1 text-xs font-medium ${className}`}>{normalized}</span>;
}

function ShadowComparisonChart({ experiment }: { experiment: ShadowExperiment }) {
  if (!experiment.result) return null;

  const shadow = experiment.result.shadow_return;
  const actual = experiment.result.actual_return;
  const maxAbs = Math.max(Math.abs(shadow), Math.abs(actual), Math.abs(experiment.result.alpha), 0.01);

  return (
    <div className="rounded-lg border border-slate-200 p-4 dark:border-slate-800">
      <div className="flex items-start justify-between gap-3">
        <p className="text-xs text-slate-400">Shadow vs real portfolio</p>
      </div>
      <div className="mt-4 grid gap-4 md:grid-cols-3">
        <ComparisonBar label="Shadow" value={shadow} maxAbs={maxAbs} tone="sky" />
        <ComparisonBar label="Actual" value={actual} maxAbs={maxAbs} tone="slate" />
        <ComparisonBar label="Alpha" value={experiment.result.alpha} maxAbs={maxAbs} tone={experiment.result.alpha >= 0 ? "emerald" : "rose"} />
      </div>
      <div className="mt-4 grid gap-3 sm:grid-cols-2">
        <Metric label="Observed max drawdown" value={experiment.result.max_drawdown == null ? "Unavailable" : formatPct(experiment.result.max_drawdown)} />
        <Metric label="Sharpe per observed interval" value={experiment.result.sharpe_ratio == null ? "Unavailable" : experiment.result.sharpe_ratio.toFixed(2)} />
      </div>
      <p className="mt-3 text-xs text-muted">
        {experiment.result.performance_metrics_json?.observation_count ?? 0} captured equity observations.
        Drawdown covers observed checkpoints; declines between them may be missed.
        Sharpe uses simple returns against zero-return paper cash and is not annualized.
        {experiment.result.performance_metrics_json?.cadence_seconds != null && ` Observed interval: ${(experiment.result.performance_metrics_json.cadence_seconds / 3600).toFixed(1)} hours.`}
      </p>
      {experiment.result.performance_metrics_json?.first_observed_at && experiment.result.performance_metrics_json?.last_observed_at && (
        <p className="mt-1 text-xs text-muted">
          Measured window: {formatDate(experiment.result.performance_metrics_json.first_observed_at)} to {formatDate(experiment.result.performance_metrics_json.last_observed_at)}.
        </p>
      )}
      {experiment.result.max_drawdown == null && <p className="mt-1 text-xs text-slate-500">Drawdown unavailable: {metricUnavailableReason(experiment.result.performance_metrics_json?.drawdown_reason)}.</p>}
      {experiment.result.sharpe_ratio == null && <p className="mt-1 text-xs text-slate-500">Sharpe unavailable: {metricUnavailableReason(experiment.result.performance_metrics_json?.sharpe_reason)}.</p>}
    </div>
  );
}

function metricUnavailableReason(reason?: string | null): string {
  switch (reason) {
    case "legacy_unverified_metrics": return "this older result lacks verified measurement inputs";
    case "insufficient_observations": return "at least two dated equity observations are needed";
    case "insufficient_returns": return "at least two return intervals are needed";
    case "irregular_observation_cadence": return "equity observations are not equally spaced";
    case "zero_return_variance": return "observed returns have no measurable variation";
    case "unsupported_external_cash_flows": return "external cash flows are present or unknown";
    case "account_history_rebuilt": return "the account history was corrected after observations were captured";
    case "nonpositive_starting_equity": return "starting equity is not positive";
    default: return "the captured inputs do not support this measurement";
  }
}

function ComparisonBar({
  label,
  value,
  maxAbs,
  tone,
}: {
  label: string;
  value: number;
  maxAbs: number;
  tone: "sky" | "slate" | "emerald" | "rose";
}) {
  const pct = `${Math.min(100, Math.max(8, (Math.abs(value) / maxAbs) * 100))}%`;
  const toneClass =
    tone === "sky"
      ? "bg-sky-500"
      : tone === "slate"
      ? "bg-slate-500"
      : tone === "emerald"
      ? "bg-emerald-500"
      : "bg-rose-500";
  return (
    <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
      <p className="text-xs text-slate-400">{labelText(label)}</p>
      <p className="mt-2 text-lg font-semibold">{formatPct(value)}</p>
      <div className="mt-3 h-2 rounded-none bg-slate-200 dark:bg-slate-800">
        <div className={`h-2 rounded-none ${toneClass}`} style={{ width: pct }} />
      </div>
    </div>
  );
}

function formatCurrency(value?: number | null) {
  if (value == null) return "n/a";
  return `$${value.toFixed(2)}`;
}

function formatPct(value?: number | null) {
  if (value == null) return "n/a";
  const displayed = Number((value * 100).toFixed(2));
  return `${displayed.toFixed(2)}%`;
}

function formatDate(value: string) {
  return new Date(value).toLocaleString();
}
