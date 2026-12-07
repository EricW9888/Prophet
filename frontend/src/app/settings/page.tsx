"use client";

import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { usePlaidLink } from "react-plaid-link";
import { useWorkspaceReads } from "@/lib/workspace-reads";
import AppNav from "@/components/AppNav";
import DesktopAppSettings from "@/components/DesktopAppSettings";
import RunningBuilds from "@/components/RunningBuilds";
import LanguageSettings from "@/components/LanguageSettings";
import FloatingNotice from "@/components/FloatingNotice";
import FloatingSaveBar from "@/components/FloatingSaveBar";
import PageHeader from "@/components/PageHeader";
import PushNotificationSettings from "@/components/PushNotificationSettings";
import WorkspaceState, { WorkspaceRead, WorkspaceSkeleton } from "@/components/WorkspaceState";
import {
  API_BASE,
  apiFetch,
  AutomationStatus,
  IntegrationSettings,
  SetupStatus,
} from "@/lib/api";
import { readableMachineText } from "@/lib/formatting";
import { ArrowRight, Clock, Database, Landmark, Zap, Search, Shield, SlidersHorizontal, CheckCircle2, AlertCircle, Terminal } from "lucide-react";
import LiveLogConsole from "@/components/LiveLogConsole";
import MailboxIdentityReviews from "@/components/MailboxIdentityReviews";
import ModelConnections from "@/components/ModelConnections";
import SearchConnections from "@/components/SearchConnections";
import { automationJobPresentation, jobsSummary } from "@/lib/automation";

const settingsTabs = [
  { id: "general", label: "General", Icon: SlidersHorizontal },
  { id: "data", label: "Data", Icon: Database },
  { id: "models", label: "Models", Icon: Zap },
  { id: "search", label: "Web search", Icon: Search },
  { id: "status", label: "Status", Icon: CheckCircle2 },
] as const;
type SettingsTab = typeof settingsTabs[number]["id"];
type GmailTestResult = {
  matched_messages: number;
};
type GmailSyncResult = {
  transactions_created?: number;
  processed_messages?: number;
  status?: string;
  detail?: string;
  failed_messages?: number;
  remaining_messages?: number;
  deferred_messages?: number;
  review_messages?: number;
};

export default function SettingsPage() {
  return <Suspense fallback={<><AppNav active="settings" /><main className="workspace-frame py-8"><WorkspaceSkeleton label="Loading settings" rows={4} /></main></>}><SettingsWorkspace /></Suspense>;
}

function settingsTab(value: string | null): SettingsTab {
  if (value === "research") return "search";
  if (value === "system") return "status";
  return settingsTabs.find(tab => tab.id === value)?.id ?? "general";
}

function SettingsWorkspace() {
  // Deep link to a tab, for example /settings?tab=data from a review item.
  const requestedTab = useSearchParams().get("tab");
  const activeTab = settingsTab(requestedTab);
  const [settings, setSettings] = useState<IntegrationSettings | null>(null);
  const [setup, setSetup] = useState<SetupStatus | null>(null);
  const [automation, setAutomation] = useState<AutomationStatus | null>(null);
  // The job the reader last ran by hand keeps its result open.
  const [ranJob, setRanJob] = useState<string | null>(null);
  const [runningJob, setRunningJob] = useState<string | null>(null);

  const [isDirty, setIsDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Gmail Form State
  const [gmailPassword, setGmailPassword] = useState("");
  const [plaidClientId, setPlaidClientId] = useState("");
  const [plaidSecret, setPlaidSecret] = useState("");

  // Reset State
  const [resetPhrase, setResetPhrase] = useState("");
  const [resetBusy, setResetBusy] = useState(false);

  // Gmail Actions State
  const [gmailBusy, setGmailBusy] = useState(false);
  const [gmailSyncResult, setGmailSyncResult] = useState<GmailSyncResult | null>(null);
  const [showLogs, setShowLogs] = useState(false);

  const dirtyRef = useRef(false);

  const { read, status } = useWorkspaceReads<"settings" | "setup" | "automation">();
  const loadError = status.settings?.error;
  const loading = !status.settings?.ready && !loadError;

  const loadState = useCallback(async () => {
    const reads = [read<IntegrationSettings>("settings", "/integrations/settings", data => setSettings(prev => prev && dirtyRef.current ? prev : data))];
    if (activeTab === "status") reads.push(read<SetupStatus>("setup", "/setup/status", setSetup));
    if (activeTab === "status") reads.push(read<AutomationStatus>("automation", "/automation/status", setAutomation));
    await Promise.all(reads);
  }, [activeTab, read]);

  useEffect(() => {
    void loadState();
    const interval = window.setInterval(() => {
      if (!document.hidden && !dirtyRef.current) void loadState();
    }, 20000);
    return () => window.clearInterval(interval);
  }, [loadState]);

  function markDirty() {
    dirtyRef.current = true;
    setIsDirty(true);
  }

  function updateSettings(updater: (current: IntegrationSettings) => IntegrationSettings) {
    markDirty();
    setSettings(current => current ? updater(current) : current);
  }

  async function runAutomationJob(name: string) {
    setError(null);
    setNotice(null);
    setRunningJob(name);
    setRanJob(name);
    try {
      setAutomation(await apiFetch<AutomationStatus>(`/automation/run/${encodeURIComponent(name)}`, { method: "POST" }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not run the automation job.");
    } finally {
      setRunningJob(null);
    }
  }

  async function handleSave() {
    if (!settings) return;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const response = await fetch(`${API_BASE}/integrations/settings`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ...settings,
          gmail: { ...settings.gmail, password: gmailPassword || undefined },
          plaid: {
            ...settings.plaid,
            client_id: plaidClientId || undefined,
            secret: plaidSecret || undefined,
          },
          llm: settings.llm,
          research: settings.research,
        }),
      });
      if (!response.ok) throw new Error(await response.text());

      setSettings(await response.json());
      dirtyRef.current = false;
      setIsDirty(false);
      setGmailPassword("");
      setPlaidClientId("");
      setPlaidSecret("");
      window.dispatchEvent(new Event("prophet:language-saved"));
      setNotice("Settings saved successfully.");
      await loadState();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save settings.");
    } finally {
      setSaving(false);
    }
  }

  function handleDiscard() {
    dirtyRef.current = false;
    setIsDirty(false);
    setGmailPassword("");
    setPlaidClientId("");
    setPlaidSecret("");
    void loadState();
  }

  async function handleGmailTest() {
    if (!settings) return;
    setGmailBusy(true);
    setError(null);
    try {
      const res = await apiFetch<GmailTestResult>("/integrations/gmail/test", {
        method: "POST",
        body: JSON.stringify({
          ...settings.gmail,
          password: gmailPassword || undefined,
        }),
      });
      setNotice(`Connection test successful. Matched ${res.matched_messages} sample messages.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gmail test failed.");
    } finally {
      setGmailBusy(false);
    }
  }

  async function handleGmailSync() {
    setGmailBusy(true);
    setError(null);
    try {
      const res = await apiFetch<GmailSyncResult>("/integrations/gmail/sync", { method: "POST" });
      setGmailSyncResult(res);
      setNotice(`Sync complete. Created ${res.transactions_created ?? 0} transactions.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gmail sync failed.");
    } finally {
      setGmailBusy(false);
    }
  }

  async function handleGmailBackfill() {
    if (!window.confirm("Perform a deep backfill of the scoped Gmail label? This may take a minute.")) return;
    setGmailBusy(true);
    setError(null);
    try {
      const res = await apiFetch<GmailSyncResult>("/integrations/gmail/backfill", { method: "POST" });
      setGmailSyncResult(res);
      setNotice(`Backfill started in background. Discoveries will appear in your portfolio automatically.`);
      setShowLogs(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gmail backfill failed.");
    } finally {
      setGmailBusy(false);
    }
  }

  async function handleHardReset() {
    if (resetPhrase.trim().toUpperCase() !== "RESET INVESTOS") {
      setError("Type RESET INVESTOS to confirm.");
      return;
    }
    if (!window.confirm("Permanently delete all portfolio history and reset Prophet?")) return;

    setResetBusy(true);
    try {
      const res = await fetch(`${API_BASE}/setup/reset`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confirmation_text: resetPhrase }),
      });
      if (!res.ok) throw new Error(await res.text());
      setNotice("System reset complete.");
      setResetPhrase("");
      await loadState();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Reset failed.");
    } finally {
      setResetBusy(false);
    }
  }

  function renderJob(job: AutomationJob, compact: boolean) {
    const statusView = automationStatusView(job);
    // The job's own sentence, as Activity shows it; the counters are a fallback.
    const detail = job.summary || (job.detail ? humanizeJobDetail(job.detail) : null);
    return (
      <div key={job.name} className="py-3 first:pt-0 last:pb-0">
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <span className="text-xs font-bold text-foreground">{formatJobName(job.name)}</span>
            {compact ? null : (
              <p className="mt-1 text-xs leading-relaxed text-muted">
                {automationJobDescription(job.name)} {statusView.meaning}
              </p>
            )}
          </div>
          <span className={`shrink-0 text-xs font-medium ${statusView.text}`} title={`Raw status: ${job.last_status}`}>
            {formatStatusText(job.last_status)}
          </span>
        </div>
        {detail && !compact ? (
          <p className="mt-2 border-l-2 border-line pl-2 text-xs text-muted">{detail}</p>
        ) : null}
        {detail && compact ? (
          <details className="mt-1 text-xs text-muted" open={ranJob === job.name}>
            <summary className="cursor-pointer">Last result</summary>
            <p className="mt-1 border-l-2 border-line pl-2">{automationJobDescription(job.name)} {detail}</p>
          </details>
        ) : null}
        <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted">
          <span className="inline-flex items-center gap-1">
            <Clock className="h-3 w-3" />
            {formatInterval(job.interval_seconds)}
          </span>
          <span>{formatJobTime(job.last_run_at)}</span>
          {automation?.automation_enabled && job.enabled ? <button type="button"
            disabled={runningJob !== null || job.is_running} onClick={() => void runAutomationJob(job.name)}
            aria-label={`Run ${formatJobName(job.name)} now`} className="workspace-control ml-auto">
            {runningJob === job.name || job.is_running ? "Running…" : "Run now"}
          </button> : null}
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-background text-foreground">
      <AppNav active="settings" />

      <main className="workspace-frame py-8">
        {error && <FloatingNotice tone="error" message={error} onDismiss={() => setError(null)} />}
        {notice && <FloatingNotice tone="success" message={notice} onDismiss={() => setNotice(null)} />}

        {settings && loadError ? (
          <WorkspaceState
            kind="degraded"
            compact
            className="mb-4"
            title="Some settings status is delayed"
            description={`${loadError} Your last loaded configuration remains available.`}
            actionLabel="Retry refresh"
            onAction={() => void loadState()}
          />
        ) : null}

        <PageHeader
          className="mb-4"
          title="Settings"
          actions={settings && (
            <button
              type="button"
              onClick={() => setShowLogs(!showLogs)}
              className={`mt-0.5 shrink-0 rounded p-2 transition-colors ${showLogs ? "bg-slate-100 text-slate-900 dark:bg-slate-800 dark:text-slate-100" : "text-slate-400 hover:text-slate-700 dark:hover:text-slate-200"}`}
              title="Show Live Logs"
              aria-label="Show live logs"
            >
              <Terminal className="w-4 h-4" />
            </button>
          )}
        />
        <nav aria-label="Settings sections" className="mb-6 grid grid-cols-3 border-b border-line sm:flex sm:flex-wrap">
          {settingsTabs.map(({ id, label, Icon }) => (
            <TabLink key={id} tab={id} active={activeTab === id} label={label} icon={<Icon className="size-4 shrink-0" />} />
          ))}
        </nav>

        {settings ? (
        <div className="space-y-6 animate-in fade-in duration-300">
          {activeTab === "general" && (
            <div className="max-w-4xl space-y-6">
              <LanguageSettings value={settings.presentation_language ?? "en"} onChange={language => updateSettings(current => ({ ...current, presentation_language: language }))} />
              <DesktopAppSettings />
              <PushNotificationSettings />
            </div>
          )}

          {activeTab === "status" && (
            <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
              <Card title="Background jobs">
                <WorkspaceRead name="Background jobs" state={status.automation} retry={() => void loadState()}>
                  {automation && !automation.automation_enabled ? <p className="mb-3 text-sm text-muted">Background automation is off.</p> : null}
                  {automation?.jobs.length ? (() => {
                    const attention = automation.jobs.filter(job => ["error", "warn"].includes(automationJobPresentation(job).tone));
                    const running = automation.jobs.filter(job => job.is_running && !attention.includes(job));
                    return (
                      <>
                        <p className="mb-4 text-sm text-foreground">{jobsSummary(automation.jobs.length, attention.length, running.length)}</p>
                        {attention.length ? <div className="divide-y divide-line">{attention.map(job => renderJob(job, false))}</div> : null}
                        <details className="mt-4 border-t border-line pt-3">
                          <summary className="cursor-pointer text-sm font-medium text-foreground">All background jobs ({automation.jobs.length})</summary>
                          <div className="mt-3 divide-y divide-line">{automation.jobs.map(job => renderJob(job, true))}</div>
                        </details>
                      </>
                    );
                  })() : <p className="text-sm text-muted">No background jobs are registered.</p>}
                </WorkspaceRead>
              </Card>
              <aside className="min-w-0 space-y-4">
                <Card title="Setup checks" icon={<Zap className="h-5 w-5 text-muted" />}>
                  <WorkspaceRead name="Setup checks" state={status.setup} retry={() => void loadState()}>
                    {setup?.completion_ratio === 1 ? (
                      <details>
                        <summary className="cursor-pointer text-sm text-foreground">All {setup.steps.length} setup steps are complete.</summary>
                        <div className="divide-y divide-line">
                          {setup?.steps.map(step => {
                            const tone = setupStepTone(step.status);
                            const targetTab = setupStepTargetTab(step.id);
                            return (
                              <div key={step.id} className="p-4">
                                <div className="flex items-start justify-between gap-4">
                                  <div className="flex items-start gap-3">
                                    {step.status === "complete" ? (
                                      <CheckCircle2 className={`mt-0.5 h-5 w-5 ${tone.icon}`} />
                                    ) : (
                                      <AlertCircle className={`mt-0.5 h-5 w-5 ${tone.icon}`} />
                                    )}
                                    <div className="min-w-0">
                                      <p className="text-sm font-bold">{step.label}</p>
                                      <p className="mt-1 text-xs leading-relaxed text-muted">{step.description}</p>
                                    </div>
                                  </div>
                                  <span className={`shrink-0 rounded px-2 py-1 text-xs font-medium ${tone.badge}`} title={`Raw status: ${step.status}`}>
                                    {step.status_label ?? formatStatusText(step.status)}
                                  </span>
                                </div>
                                {step.detail ? (
                                  <p className="mt-3 border-l-2 border-slate-200 pl-3 text-xs text-slate-600 dark:border-slate-700 dark:text-slate-300">
                                    {step.detail}
                                  </p>
                                ) : null}
                                {step.hint ? (
                                  <p className="mt-2 text-xs leading-relaxed text-muted">
                                    {step.hint}
                                  </p>
                                ) : null}
                                {targetTab ? (
                                  <Link
                                    href={`/settings?tab=${targetTab}`}
                                    className="mt-3 inline-flex items-center gap-1.5 text-xs font-medium text-slate-700 hover:text-slate-950 dark:text-slate-300 dark:hover:text-white"
                                  >
                                    {step.action_label ?? "Open settings"}
                                    <ArrowRight className="h-3.5 w-3.5" />
                                  </Link>
                                ) : step.href ? (
                                  <a
                                    href={step.href}
                                    className="mt-3 inline-flex items-center gap-1.5 text-xs font-medium text-slate-700 hover:text-slate-950 dark:text-slate-300 dark:hover:text-white"
                                  >
                                    {step.action_label ?? "Open"}
                                    <ArrowRight className="h-3.5 w-3.5" />
                                  </a>
                                ) : null}
                              </div>
                            );
                          })}
                        </div>
                      </details>
                    ) : (
                      <>
                        {setup?.next_recommended_step ? <p className="mb-3 text-sm text-foreground">{setup.next_recommended_step}</p> : null}
                        <div className="divide-y divide-line">
                          {setup?.steps.map(step => {
                            const tone = setupStepTone(step.status);
                            const targetTab = setupStepTargetTab(step.id);
                            return (
                              <div key={step.id} className="p-4">
                                <div className="flex items-start justify-between gap-4">
                                  <div className="flex items-start gap-3">
                                    {step.status === "complete" ? (
                                      <CheckCircle2 className={`mt-0.5 h-5 w-5 ${tone.icon}`} />
                                    ) : (
                                      <AlertCircle className={`mt-0.5 h-5 w-5 ${tone.icon}`} />
                                    )}
                                    <div className="min-w-0">
                                      <p className="text-sm font-bold">{step.label}</p>
                                      <p className="mt-1 text-xs leading-relaxed text-muted">{step.description}</p>
                                    </div>
                                  </div>
                                  <span className={`shrink-0 rounded px-2 py-1 text-xs font-medium ${tone.badge}`} title={`Raw status: ${step.status}`}>
                                    {step.status_label ?? formatStatusText(step.status)}
                                  </span>
                                </div>
                                {step.detail ? (
                                  <p className="mt-3 border-l-2 border-slate-200 pl-3 text-xs text-slate-600 dark:border-slate-700 dark:text-slate-300">
                                    {step.detail}
                                  </p>
                                ) : null}
                                {step.hint ? (
                                  <p className="mt-2 text-xs leading-relaxed text-muted">
                                    {step.hint}
                                  </p>
                                ) : null}
                                {targetTab ? (
                                  <Link
                                    href={`/settings?tab=${targetTab}`}
                                    className="mt-3 inline-flex items-center gap-1.5 text-xs font-medium text-slate-700 hover:text-slate-950 dark:text-slate-300 dark:hover:text-white"
                                  >
                                    {step.action_label ?? "Open settings"}
                                    <ArrowRight className="h-3.5 w-3.5" />
                                  </Link>
                                ) : step.href ? (
                                  <a
                                    href={step.href}
                                    className="mt-3 inline-flex items-center gap-1.5 text-xs font-medium text-slate-700 hover:text-slate-950 dark:text-slate-300 dark:hover:text-white"
                                  >
                                    {step.action_label ?? "Open"}
                                    <ArrowRight className="h-3.5 w-3.5" />
                                  </a>
                                ) : null}
                              </div>
                            );
                          })}
                        </div>
                      </>
                    )}
                  </WorkspaceRead>
                </Card>
                <RunningBuilds />
              </aside>
            </div>
          )}

          {activeTab === "data" && (
            <div className="max-w-4xl space-y-6">
              <section className="rounded-lg border border-line bg-panel p-6">
                <div className="flex items-center gap-3 mb-8">
                  <div className="rounded-md border border-line p-2">
                    <Database className="h-6 w-6 text-muted" />
                  </div>
                  <div>
                    <h2 className="text-xl font-semibold">Gmail Data Ingestion</h2>
                    <p className="text-sm text-muted">Prophet securely parses broker confirmations from a scoped label.</p>
                  </div>
                </div>

                <div className="mb-8 flex items-center justify-between border-y border-line py-3">
                  <div className="flex items-center gap-3">
                    <div className={`h-2.5 w-2.5 rounded-full ${settings.gmail.enabled ? "bg-emerald-500" : "bg-slate-400"}`} />
                    <span className="text-sm font-medium text-muted">Service status: {settings.gmail.enabled ? "Active" : "Disabled"}</span>
                  </div>
                  <button
                    onClick={() => updateSettings(c => ({ ...c, gmail: { ...c.gmail, enabled: !c.gmail.enabled }}))}
                    className={`rounded-md px-3 py-1.5 text-xs font-medium transition-colors ${
                      settings.gmail.enabled
                        ? "bg-red-50 text-red-600 hover:bg-red-100"
                        : "bg-emerald-50 text-emerald-600 hover:bg-emerald-100"
                    }`}
                  >
                    {settings.gmail.enabled ? "Disable Sync" : "Enable Sync"}
                  </button>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-6 mb-8">
                  <Field label="Gmail Username">
                    <input
                      value={settings.gmail.username}
                      onChange={e => updateSettings(c => ({ ...c, gmail: { ...c.gmail, username: e.target.value }}))}
                      className={inputClass}
                      placeholder="you@gmail.com"
                    />
                  </Field>
                  <Field label={`App Password ${settings.gmail.password_set ? "(set)" : ""}`}>
                    <input
                      type="password"
                      value={gmailPassword}
                      onChange={e => {
                        markDirty();
                        setGmailPassword(e.target.value);
                      }}
                      className={inputClass}
                      placeholder={settings.gmail.password_set ? "Leave blank to keep current" : "Enter Google app password"}
                    />
                    <SecretStatus saved={settings.gmail.password_set} pending={Boolean(gmailPassword.trim())} />
                  </Field>
                  <Field label="Gmail label">
                    <input
                      value={settings.gmail.folder}
                      onChange={e => updateSettings(c => ({ ...c, gmail: { ...c.gmail, folder: e.target.value }}))}
                      className={inputClass}
                    />
                  </Field>
                </div>

                <div className="flex flex-wrap gap-4 pt-6 border-t border-slate-100 dark:border-slate-800">
                  <button
                    onClick={handleGmailTest}
                    disabled={gmailBusy}
                    className="rounded-md border border-line-strong bg-white px-4 py-2.5 text-sm font-medium transition-colors hover:bg-slate-50 disabled:opacity-50 dark:bg-slate-900 dark:hover:bg-slate-800"
                  >
                    Test Connection
                  </button>
                  <button
                    onClick={handleGmailSync}
                    disabled={gmailBusy || !settings.gmail.enabled}
                    className="rounded-md bg-foreground px-4 py-2.5 text-sm font-medium text-white transition-colors hover:bg-slate-700 disabled:opacity-50 dark:text-slate-950 dark:hover:bg-slate-300"
                  >
                    {gmailBusy ? "Syncing..." : "Sync Recent"}
                  </button>
                  <button
                    onClick={handleGmailBackfill}
                    disabled={gmailBusy}
                    className="rounded-md border border-line-strong px-4 py-2.5 text-sm font-medium transition-colors hover:bg-slate-50 disabled:opacity-50 dark:hover:bg-slate-900"
                  >
                    Deep Backfill
                  </button>
                </div>
                {gmailSyncResult ? (
                  <div className="mt-5 rounded-md border border-line bg-slate-50 px-4 py-3 text-sm text-slate-700 dark:bg-slate-900/50 dark:text-slate-300">
                    <div className="font-semibold">Latest Gmail operation</div>
                    <div className="mt-1 text-xs text-muted">
                      {gmailSyncResult.status ? `${gmailSyncResult.status} · ` : ""}
                      processed {gmailSyncResult.processed_messages ?? 0} messages · created{" "}
                      {gmailSyncResult.transactions_created ?? 0} transactions
                    </div>
                    {(gmailSyncResult.remaining_messages ?? 0) > 0 ? (
                      <div className="mt-2 text-sm text-caution">
                        {gmailSyncResult.remaining_messages} receipts still awaiting scan
                      </div>
                    ) : null}
                    {(gmailSyncResult.deferred_messages ?? 0) > 0 ? (
                      <p className="text-sm text-caution">
                        {gmailSyncResult.deferred_messages} messages await a model retry; not marked imported
                      </p>
                    ) : null}
                    {(gmailSyncResult.failed_messages ?? 0) > 0 ? (
                      <div className="mt-2 text-sm text-red-700 dark:text-red-300">
                        {gmailSyncResult.failed_messages} failed receipts; import incomplete
                      </div>
                    ) : null}
                    {(gmailSyncResult.review_messages ?? 0) > 0 ? (
                      <a href="/verification" className="mt-2 block text-sm underline">
                        {gmailSyncResult.review_messages} receipts need reconciliation
                      </a>
                    ) : null}
                    {gmailSyncResult.detail ? (
                      <div className="mt-2 text-xs text-muted">
                        {gmailSyncResult.detail}
                      </div>
                    ) : null}
                  </div>
                ) : null}
                <MailboxIdentityReviews />
              </section>

              <section className="rounded-lg border border-line bg-panel p-6">
                <div className="mb-6 flex items-start justify-between gap-4">
                  <div className="flex items-center gap-3">
                    <div className="rounded-md border border-line p-2">
                      <Landmark className="h-6 w-6 text-muted" />
                    </div>
                    <div>
                      <h2 className="text-xl font-semibold">Paper Broker</h2>
                      <p className="text-sm text-muted">Deterministic orders and fills for Shadow Lab. This broker cannot route real trades.</p>
                    </div>
                  </div>
                  <label className="flex items-center gap-2 text-sm font-medium">
                    <input
                      type="checkbox"
                      checked={settings.paper_trading.enabled}
                      onChange={event => updateSettings(current => ({
                        ...current,
                        paper_trading: { ...current.paper_trading, enabled: event.target.checked },
                      }))}
                      className="h-4 w-4"
                    />
                    Enabled
                  </label>
                </div>

                <p className="mb-5 text-sm text-muted">{settings.paper_trading.status_message}</p>
                <div className="grid grid-cols-1 gap-6 md:grid-cols-3">
                  <Field label="Execution Provider">
                    <select
                      value={settings.paper_trading.provider}
                      onChange={event => updateSettings(current => ({
                        ...current,
                        paper_trading: { ...current.paper_trading, provider: event.target.value },
                      }))}
                      className={inputClass}
                    >
                      <option value="local_simulator">Built-in simulator</option>
                    </select>
                  </Field>
                  <Field label="Slippage (bps)">
                    <input
                      type="number"
                      min="0"
                      max="1000"
                      step="0.1"
                      value={settings.paper_trading.slippage_bps}
                      onChange={event => updateSettings(current => ({
                        ...current,
                        paper_trading: { ...current.paper_trading, slippage_bps: Number(event.target.value) || 0 },
                      }))}
                      className={inputClass}
                    />
                  </Field>
                  <Field label="Fee per Order ($)">
                    <input
                      type="number"
                      min="0"
                      step="0.01"
                      value={settings.paper_trading.fee_per_order}
                      onChange={event => updateSettings(current => ({
                        ...current,
                        paper_trading: { ...current.paper_trading, fee_per_order: Number(event.target.value) || 0 },
                      }))}
                      className={inputClass}
                    />
                  </Field>
                  <Field label="Maximum Buy Order (% Equity)">
                    <input
                      type="number"
                      min="0.1"
                      max="100"
                      step="0.1"
                      value={settings.paper_trading.max_buy_order_pct_equity}
                      onChange={event => updateSettings(current => ({
                        ...current,
                        paper_trading: { ...current.paper_trading, max_buy_order_pct_equity: Number(event.target.value) || 0.1 },
                      }))}
                      className={inputClass}
                    />
                  </Field>
                  <label className="flex items-center gap-3 rounded-md border border-line px-4 py-3 text-sm">
                    <input
                      type="checkbox"
                      checked={settings.paper_trading.allow_fractional}
                      onChange={event => updateSettings(current => ({
                        ...current,
                        paper_trading: { ...current.paper_trading, allow_fractional: event.target.checked },
                      }))}
                      className="h-4 w-4"
                    />
                    Allow fractional shares
                  </label>
                  <label className="flex items-center gap-3 rounded-md border border-line px-4 py-3 text-sm">
                    <input
                      type="checkbox"
                      checked={settings.paper_trading.require_regular_session}
                      onChange={event => updateSettings(current => ({
                        ...current,
                        paper_trading: { ...current.paper_trading, require_regular_session: event.target.checked },
                      }))}
                      className="h-4 w-4"
                    />
                    Fill only in regular session
                  </label>
                </div>
              </section>

              <section className="rounded-lg border border-line bg-panel p-6">
                <div className="mb-6 flex items-start justify-between gap-4">
                  <div className="flex items-center gap-3">
                    <div className="rounded-md border border-line p-2">
                      <Landmark className="h-6 w-6 text-muted" />
                    </div>
                    <div>
                      <h2 className="text-xl font-semibold">Brokerage Reconciliation</h2>
                      <p className="text-sm text-muted">Connect through Plaid Investments and compare broker holdings with Prophet&apos;s evidence-built ledger.</p>
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => updateSettings(c => ({ ...c, plaid: { ...c.plaid, enabled: !c.plaid.enabled } }))}
                    className={`rounded-md px-3 py-1.5 text-xs font-medium ${settings.plaid.enabled ? "bg-red-50 text-red-700 dark:bg-red-950/30 dark:text-red-300" : "bg-emerald-50 text-emerald-700 dark:bg-emerald-950/30 dark:text-emerald-300"}`}
                  >
                    {settings.plaid.enabled ? "Disable" : "Enable"}
                  </button>
                </div>

                <div className="mb-5 border-l-2 border-slate-200 pl-3 text-sm text-slate-600 dark:border-slate-700 dark:text-slate-300">
                  <p>{settings.plaid.status_message ?? "Brokerage status unavailable."}</p>
                  <p className="mt-1 text-xs text-muted">
                    Reconciliation never silently overwrites lots or cost basis. Differences become review items so broker truth and transaction evidence stay auditable.
                  </p>
                </div>

                <div className="grid gap-5 md:grid-cols-3">
                  <Field label="Plaid Environment">
                    <select
                      value={settings.plaid.environment}
                      onChange={event => updateSettings(c => ({ ...c, plaid: { ...c.plaid, environment: event.target.value } }))}
                      className={inputClass}
                    >
                      <option value="sandbox">Sandbox</option>
                      <option value="development">Development</option>
                      <option value="production">Production</option>
                    </select>
                  </Field>
                  <Field label={`Client ID ${settings.plaid.client_id_set ? "(set)" : ""}`}>
                    <input
                      type="password"
                      value={plaidClientId}
                      onChange={event => {
                        markDirty();
                        setPlaidClientId(event.target.value);
                      }}
                      className={inputClass}
                      placeholder={settings.plaid.client_id_set ? "Leave blank to keep current" : "Plaid client ID"}
                    />
                    <SecretStatus saved={settings.plaid.client_id_set} pending={Boolean(plaidClientId.trim())} />
                  </Field>
                  <Field label={`Secret ${settings.plaid.secret_set ? "(set)" : ""}`}>
                    <input
                      type="password"
                      value={plaidSecret}
                      onChange={event => {
                        markDirty();
                        setPlaidSecret(event.target.value);
                      }}
                      className={inputClass}
                      placeholder={settings.plaid.secret_set ? "Leave blank to keep current" : "Plaid secret"}
                    />
                    <SecretStatus saved={settings.plaid.secret_set} pending={Boolean(plaidSecret.trim())} />
                  </Field>
                </div>

                <div className="mt-6 border-t border-line pt-5">
                  <PlaidConnectionControl
                    enabled={settings.plaid.enabled}
                    credentialsReady={settings.plaid.client_id_set && settings.plaid.secret_set}
                    connected={settings.plaid.access_token_set}
                    onError={setError}
                    onNotice={setNotice}
                    onChanged={loadState}
                  />
                </div>
              </section>

              <section className="rounded-lg border border-line bg-panel p-6">
                <div className="flex items-center gap-3 mb-8">
                  <div className="rounded-md border border-line p-2">
                    <Shield className="h-6 w-6 text-muted" />
                  </div>
                  <div>
                    <h2 className="text-xl font-semibold">Portfolio Baseline</h2>
                    <p className="text-sm text-muted">Define your benchmark and available buying power.</p>
                  </div>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                  <Field label="Benchmark Ticker">
                    <input
                      value={settings.portfolio.default_benchmark_ticker}
                      onChange={e => updateSettings(c => ({ ...c, portfolio: { ...c.portfolio, default_benchmark_ticker: e.target.value.toUpperCase() }}))}
                      className={inputClass}
                    />
                  </Field>
                  <Field label="Remaining Buying Power ($)">
                    <input
                      type="number"
                      value={settings.portfolio.remaining_buying_power}
                      onChange={e => updateSettings(c => ({ ...c, portfolio: { ...c.portfolio, remaining_buying_power: Number(e.target.value) || 0 }}))}
                      className={inputClass}
                    />
                  </Field>
                </div>
              </section>

              <section className="rounded-lg border border-line bg-panel p-6">
                <div className="flex items-center gap-3 mb-8">
                  <div className="rounded-md border border-line p-2">
                    <Zap className="h-6 w-6 text-muted" />
                  </div>
                  <div>
                    <h2 className="text-xl font-semibold">Market Data</h2>
                    <p className="text-sm text-muted">Configure how Prophet retrieves live pricing and ticker info.</p>
                  </div>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                  <Field label="Data Provider">
                    <select
                      value={settings.market_data.provider}
                      onChange={e => updateSettings(c => ({ ...c, market_data: { ...c.market_data, provider: e.target.value }}))}
                      className={inputClass}
                    >
                      <option value="yahoo_finance">Yahoo Finance</option>
                      <option value="polygon">Polygon (API Key Req.)</option>
                    </select>
                  </Field>
                  <Field label="Refresh Interval (Seconds)">
                    <input
                      type="number"
                      value={settings.market_data.refresh_interval_seconds}
                      onChange={e => updateSettings(c => ({ ...c, market_data: { ...c.market_data, refresh_interval_seconds: Number(e.target.value) || 60 }}))}
                      className={inputClass}
                    />
                  </Field>
                </div>
              </section>
            </div>
          )}

          {activeTab === "search" && (
            <div className="mx-auto w-full max-w-6xl">
              <section className="rounded-lg border border-line bg-panel p-6">
                <div className="flex items-center gap-3 mb-8">
                  <div className="rounded-md border border-line p-2">
                    <Search className="h-6 w-6 text-muted" />
                  </div>
                  <div>
                    <h2 className="text-xl font-semibold">Web search</h2>
                    <p className="text-sm text-muted">The search services Prophet looks things up with, tried in order.</p>
                  </div>
                </div>

                <SearchConnections
                  value={settings.research.connections ?? []}
                  onChange={(connections) => updateSettings(c => ({ ...c, research: { ...c.research, connections } }))}
                />
                {settings.research.ready ? null : (
                  <p className="mt-5 text-sm text-caution">{settings.research.status_message}</p>
                )}
              </section>
            </div>
          )}
          {activeTab === "models" && (
            <div className="mx-auto w-full max-w-6xl">
              <section className="rounded-lg border border-line bg-panel p-6">
                <div className="flex items-center gap-3 mb-8">
                  <div className="rounded-md border border-line p-2">
                    <Zap className="h-6 w-6 text-muted" />
                  </div>
                  <div>
                    <h2 className="text-xl font-semibold">Models</h2>
                    <p className="text-sm text-muted">The AI services Prophet reads, researches and answers with, tried in order.</p>
                  </div>
                </div>

                <ModelConnections
                  settingsSaved={!isDirty && !saving}
                  value={settings.llm.connections ?? []}
                  onChange={(connections) => updateSettings(c => ({ ...c, llm: { ...c.llm, connections }}))}
                  localAllowed={Boolean(settings.llm.allow_local_models)}
                  onLocalAllowedChange={(allow_local_models) => updateSettings(c => ({ ...c, llm: { ...c.llm, allow_local_models }}))}
                />
              </section>
            </div>
          )}

          {activeTab === "status" && setup?.development_reset_enabled ? (
            <section className="max-w-4xl rounded-lg border border-negative p-6">
              <h2 className="text-xl font-semibold text-negative">Reset Prophet</h2>
              <p className="text-sm text-muted">Available only in a local development session.</p>
              <div className="border-t border-red-100 pt-6 dark:border-red-900/30">
                      <h3 className="font-bold text-red-700 dark:text-red-400">Hard System Reset</h3>
                      <p className="mt-2 text-sm text-muted">
                        This will delete all transaction history, research profiles, and knowledge nodes. This action cannot be undone.
                      </p>

                      <div className="mt-6 space-y-4">
                        <p className="text-xs font-bold text-muted">Type reset investos to confirm</p>
                        <input
                          value={resetPhrase}
                          onChange={e => setResetPhrase(e.target.value)}
                          className={`${inputClass} border-red-200 focus:ring-red-500`}
                          placeholder="RESET INVESTOS"
                        />
                        <button
                          onClick={handleHardReset}
                          disabled={resetBusy || resetPhrase !== "RESET INVESTOS"}
                          className="w-full rounded-md bg-red-600 py-3 text-white font-bold hover:bg-red-500 disabled:opacity-50 transition-all"
                        >
                          {resetBusy ? "Resetting..." : "Confirm Hard Reset"}
                        </button>
                      </div>
                    </div>
            </section>
          ) : null}
        </div>
        ) : loading ? (
          <WorkspaceState kind="loading" title="Loading configuration"
            description="Retrieving your saved settings." />
        ) : (
          <WorkspaceState kind="error" title="Settings are unavailable"
            description={loadError ?? "Prophet could not load the required integration settings."}
            actionLabel="Retry" onAction={() => void loadState()} />
        )}
        <FloatingSaveBar
          isDirty={isDirty}
          saving={saving}
          onSave={handleSave}
          onDiscard={handleDiscard}
        />
      </main>

      {showLogs && (
        <LiveLogConsole onClose={() => setShowLogs(false)} />
      )}
    </div>
  );
}

function PlaidConnectionControl({
  enabled,
  credentialsReady,
  connected,
  onError,
  onNotice,
  onChanged,
}: {
  enabled: boolean;
  credentialsReady: boolean;
  connected: boolean;
  onError: (message: string | null) => void;
  onNotice: (message: string | null) => void;
  onChanged: () => Promise<void>;
}) {
  // A link token is requested only while linking is possible, and dropped as
  // soon as it is not, so a later link always uses a fresh token.
  const linkable = enabled && credentialsReady && !connected;
  const [fetchedToken, setFetchedToken] = useState<string | null>(null);
  const linkToken = linkable ? fetchedToken : null;
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!linkable) return;
    let cancelled = false;
    void apiFetch<{ link_token: string }>("/integrations/plaid/link-token", { method: "POST" })
      .then(result => {
        if (!cancelled) setFetchedToken(result.link_token);
      })
      .catch(err => {
        if (!cancelled) onError(err instanceof Error ? err.message : "Unable to initialize Plaid Link.");
      });
    return () => {
      cancelled = true;
      setFetchedToken(null);
    };
  }, [linkable, onError]);

  async function reconcile() {
    setBusy(true);
    onError(null);
    try {
      const result = await apiFetch<{ differences: unknown[]; review_items_created: number }>(
        "/integrations/plaid/reconcile",
        { method: "POST" },
      );
      onNotice(
        `Brokerage reconciliation complete: ${result.differences.length} difference(s), ${result.review_items_created} new review item(s).`,
      );
      await onChanged();
    } catch (err) {
      onError(err instanceof Error ? err.message : "Brokerage reconciliation failed.");
    } finally {
      setBusy(false);
    }
  }

  if (!enabled) {
    return <p className="text-sm text-muted">Enable broker sync, save, then connect an account.</p>;
  }
  if (!credentialsReady) {
    return <p className="text-sm text-caution">Save a Plaid client ID and secret before opening Plaid Link.</p>;
  }
  return (
    <div className="flex flex-wrap items-center gap-3">
      {!connected ? (
        <PlaidLinkLauncher
          linkToken={linkToken}
          busy={busy}
          onBusyChange={setBusy}
          onError={onError}
          onNotice={onNotice}
          onChanged={onChanged}
          onReconcile={reconcile}
        />
      ) : (
        <button
          type="button"
          onClick={() => void reconcile()}
          disabled={busy}
          className="rounded-md bg-foreground px-4 py-2.5 text-sm font-medium text-white disabled:opacity-50 dark:text-slate-950"
        >
          {busy ? "Reconciling..." : "Reconcile now"}
        </button>
      )}
      <span className="text-xs text-muted">
        {connected ? "Connected; an automatic check runs every 6 hours." : "Plaid Link opens in a secure provider flow."}
      </span>
    </div>
  );
}

function PlaidLinkLauncher({
  linkToken,
  busy,
  onBusyChange,
  onError,
  onNotice,
  onChanged,
  onReconcile,
}: {
  linkToken: string | null;
  busy: boolean;
  onBusyChange: (busy: boolean) => void;
  onError: (message: string | null) => void;
  onNotice: (message: string | null) => void;
  onChanged: () => Promise<void>;
  onReconcile: () => Promise<void>;
}) {
  const { open, ready, error } = usePlaidLink({
    token: linkToken,
    onSuccess: publicToken => {
      onBusyChange(true);
      onError(null);
      void apiFetch<{ ok: boolean }>("/integrations/plaid/exchange", {
        method: "POST",
        body: JSON.stringify({ public_token: publicToken }),
      })
        .then(async () => {
          onNotice("Brokerage connected. Running the first holdings reconciliation now.");
          await onChanged();
          await onReconcile();
        })
        .catch(err => onError(err instanceof Error ? err.message : "Plaid token exchange failed."))
        .finally(() => onBusyChange(false));
    },
    onExit: plaidError => {
      if (plaidError) onError(plaidError.display_message ?? plaidError.error_message ?? "Plaid Link closed with an error.");
    },
  });

  return (
    <button
      type="button"
      onClick={() => open()}
      disabled={!ready || busy || !linkToken || Boolean(error)}
      className="rounded-md bg-foreground px-4 py-2.5 text-sm font-medium text-white disabled:opacity-50 dark:text-slate-950"
      title={error ? "Plaid Link is unavailable right now." : undefined}
    >
      {busy ? "Connecting..." : error ? "Plaid unavailable" : "Connect brokerage"}
    </button>
  );
}

type SetupTone = {
  border: string;
  badge: string;
  icon: string;
};

function setupStepTone(status: string): SetupTone {
  if (status === "complete") {
    return {
      border: "border-emerald-100 dark:border-emerald-900/40",
      badge: "bg-emerald-50 text-emerald-700 dark:bg-emerald-950/30 dark:text-emerald-300",
      icon: "text-emerald-500",
    };
  }
  if (status === "in_progress") {
    return {
      border: "border-amber-100 dark:border-amber-900/40",
      badge: "bg-amber-50 text-caution dark:bg-amber-950/30",
      icon: "text-amber-500",
    };
  }
  return {
    border: "border-line",
    badge: "bg-panel-muted text-slate-600 dark:text-slate-300",
    icon: "text-muted",
  };
}

function setupStepTargetTab(stepId: string): SettingsTab | null {
  if (["gmail_scope", "brokerage_sync", "live_prices"].includes(stepId)) return "data";
  if (stepId === "llm_provider") return "models";
  if (["research_provider", "research_memory"].includes(stepId)) return "search";
  return null;
}

function formatStatusText(value?: string | null): string {
  if (!value) return "Unknown";
  return value.replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase());
}

const AUTOMATION_JOB_COPY: Record<string, { label: string; description: string }> = {
  news_intake: { label: "Publisher feed checks", description: "Checks subscribed feeds for new or updated headlines." },
  news_capture: { label: "Publisher source capture", description: "Fetches queued source pages independently of feed checks and model availability. Captured articles still require evidence and relevance checks." },
  listing_directory: { label: "Research listing directory", description: "Refreshes the list of U.S.-listed companies Prophet may research." },
  provider_health_probe: { label: "Provider health probe", description: "Verifies structured generation when recovery is eligible, then wakes waiting model-dependent work." },
  database_backup: { label: "Database backup", description: "Creates a recoverable database snapshot." },
  integrity_audit: { label: "Integrity and graph repair", description: "Validates stored rows, preserves unknown graph types for review, and restores missing metric or market-signal links from canonical records." },
  research_loop: { label: "Research queue", description: "Advances the highest-priority unresolved research question." },
  question_resolution: { label: "Question resolution", description: "Tests whether new evidence directly resolves an open investor question." },
  relation_review: { label: "Relationship review", description: "Reviews candidate links between holdings, entities, themes, and evidence." },
  agent_reflection: { label: "Portfolio review", description: "Looks across current evidence for blind spots, contradictions, and useful next actions." },
  shadow_refresh: { label: "Paper portfolio refresh", description: "Marks and advances active shadow-investment checkpoints without touching real positions." },
  evidence_processing: { label: "Evidence processing", description: "Extracts pending source material into dated, attributable research records." },
  evidence_subject_refresh: { label: "Publisher subject analysis", description: "Reviews subjects after publisher evidence is extracted, including coverage, conclusions, and paper experiments." },
  strategist_cycle: { label: "Strategy review", description: "Reassesses portfolio-level risks, opportunities, and research priorities." },
  shadow_discovery: { label: "Paper idea discovery", description: "Looks for evidence-backed ideas worth testing in the shadow portfolio." },
  pattern_discovery: { label: "Pattern and cycle review", description: "Looks across independently sourced signals, portfolio relationships, the current regime, and historical rhymes to create provisional hypotheses with falsifiers and next checks." },
  watcher_loop: { label: "Catalyst monitors", description: "Evaluates active event, price, filing, and thesis-change monitors." },
  owner_notifications: { label: "Owner notifications", description: "Delivers opt-in private alerts when a durable monitor changes state." },
  entity_hygiene: { label: "Entity reconciliation", description: "Reconciles duplicate entities and reclassifies non-investable artifacts while preserving audit history." },
  theme_hygiene: { label: "Theme reconciliation", description: "Reconciles duplicate or placeholder themes while preserving useful evidence and progression." },
  ark_trades_refresh: { label: "ARK Invest trades", description: "Compares ARK's published daily holdings for its active ETFs and records what Cathie Wood's funds bought and sold, with shares and approximate value. A new position is sent to Ideas to be researched." },
  insider_filings_refresh: { label: "Insider trades", description: "Reads SEC Form 4 filings for the companies you hold or watch and records each trade by an officer, director or 10% owner: who, bought or sold, shares, price and date." },
  industry_refresh: { label: "Company industries", description: "Records each listed company's industry and sector from its SEC registration, so companies in the same industry can be linked. Fills only empty fields; rechecks every 90 days." },
  review_queue_refresh: { label: "Review queue", description: "Rebuilds Review from stored evidence, claims, holdings and simulations every 15 minutes. It needs no AI model, so Review stays current while the provider is busy." },
  market_insider_buying_refresh: { label: "Insider buying, market-wide", description: "Reads every insider filing the SEC published each day and keeps open-market purchases above a set size ($100,000 by default). Each company is sent to Ideas to be researched first; several insiders buying ranks it higher." },
  company_filings_refresh: { label: "Company filings", description: "Reads each held, watched and researched company's own SEC filing list every 30 minutes and queues new reports, earnings releases and current reports for reading, so none scroll past between checks of the market-wide feed." },
  sec_financials_refresh: { label: "Company financial statements", description: "Reads each company's reported revenue, profit, cash flow, cash and debt from its SEC filings, so Chat and research work from the company's own numbers. Holdings first; re-read weekly." },
  business_map_refresh: { label: "Company revenue maps", description: "Reads each company's latest annual report and records where its revenue comes from: segments, products, regions and major customers. Holdings first; each company is re-checked monthly." },
  media_cleanup: { label: "Temporary media cleanup", description: "Deletes expired temporary media files. What Prophet read from them, and where it came from, is kept." },
  youtube_channel_review: { label: "YouTube source review", description: "Checks operator-trusted channels for new uploads, records provisional discovery, and runs a bounded number through caption-first investigation." },
  source_claim_assessment: { label: "Source calibration", description: "Tests due source claims against later evidence, defers inconclusive reviews with a visible retry time, and can launch one bounded follow-up research pass." },
  market_setup_assessment: { label: "Setup outcome review", description: "Revisits due expectations against later evidence, defers uncertain cases with retry timing, and can launch bounded follow-up research." },
  fundamental_freshness: { label: "Metric freshness", description: "Marks financial metrics current or stale based on their dates and reporting cadence." },
  investment_object_backfill: { label: "Historical research reindex", description: "Gradually converts older evidence into dated metrics and market-setup signals." },
  market_data_refresh: { label: "Market data", description: "Refreshes security prices used by positions, risk, and watcher calculations." },
  risk_refresh: { label: "Risk model", description: "Recomputes concentration, correlation, benchmark, and scenario risk." },
  gmail_sync: { label: "Inbox transaction sync", description: "Reads only the configured Gmail scope and imports supported broker confirmations." },
  brokerage_reconcile: { label: "Brokerage reconciliation", description: "Compares linked brokerage holdings with Prophet and queues material differences for review." },
};

function formatJobName(name: string): string {
  return AUTOMATION_JOB_COPY[name]?.label ?? formatStatusText(name);
}

function automationJobDescription(name: string): string {
  return AUTOMATION_JOB_COPY[name]?.description ?? "Runs a scheduled Prophet maintenance or research workflow.";
}

type AutomationJob = AutomationStatus["jobs"][number];

function automationStatusView(job: AutomationJob) {
  const presentation = automationJobPresentation(job);
  const colors = {
    ok: { bg: "bg-emerald-50/70 dark:bg-emerald-950/20", border: "border-emerald-100 dark:border-emerald-900/40", text: "text-emerald-600 dark:text-emerald-300" },
    warn: { bg: "bg-amber-50/70 dark:bg-amber-950/20", border: "border-amber-100 dark:border-amber-900/40", text: "text-caution" },
    error: { bg: "bg-red-50/70 dark:bg-red-950/20", border: "border-red-100 dark:border-red-900/40", text: "text-red-600 dark:text-red-300" },
    idle: { bg: "bg-slate-50 dark:bg-slate-900", border: "border-slate-100 dark:border-slate-800", text: "text-muted" },
  };
  return { ...colors[presentation.tone], meaning: presentation.meaning };
}

function humanizeJobDetail(detail: string): string {
  const known: Record<string, string> = {
    no_open_questions: "No open research questions are ready for this job.",
    research_provider_not_configured: "External research is waiting for a SearXNG endpoint or Tavily fallback key.",
    no_investigating_questions_ready: "No investigating questions are ready to resolve.",
    no_relation_review_candidate: "No relation-review candidate currently needs graph linking.",
    no_pending_evidence: "No pending evidence is waiting for extraction.",
    no_active_experiments: "No active shadow experiments need advancement.",
    runtime_disabled: "Disabled by integration settings.",
    shutdown_cancelled: "Cancelled because the app was shutting down.",
    gmail_credentials_missing: "Gmail sync is enabled but missing a username or app password.",
    insufficient_tracked_universe: "Pattern review needs at least two tracked holdings or watchlist names before it can compare relationships.",
    insufficient_independent_pattern_evidence: "Pattern review did not have enough independently sourced, current evidence to form a defensible hypothesis.",
    model_found_no_actionable_pattern: "The review found no sufficiently strong, portfolio-relevant pattern in the current evidence window.",
    duplicate_pattern_hypothesis: "The proposed pattern already exists, so Prophet kept the current hypothesis instead of creating a duplicate.",
    validated_pattern_preview: "A pattern passed validation in preview mode; no stored state was changed.",
  };
  if (detail.startsWith("already_advancing=")) {
    return "Another runner is already advancing this shadow experiment; no duplicate checkpoint was created.";
  }
  if (/ForeignKeyViolationError|IntegrityError|violates foreign key constraint/i.test(detail)) {
    return "This run stopped because another stored record still referenced an item being cleaned up. See the activity log for technical detail.";
  }
  if (/^(?:[a-z_]+=[^\s]+\s*)+$/.test(detail.trim())) {
    return detail
      .trim()
      .split(/\s+/)
      .map(part => {
        const [key, ...valueParts] = part.split("=");
        return `${formatStatusText(key)}: ${valueParts.join("=") || "0"}`;
      })
      .join(" · ");
  }
  return known[detail] ?? readableMachineText(detail);
}

function formatInterval(seconds?: number | null): string {
  if (!seconds) return "Manual";
  if (seconds < 60) return `Every ${seconds}s`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `Every ${minutes}m`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `Every ${hours}h`;
  const days = Math.round(hours / 24);
  return `Every ${days}d`;
}

function formatJobTime(value?: string | null): string {
  if (!value) return "Not run yet";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Last run time unknown";
  return `Last run ${date.toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}`;
}

function TabLink({ tab, active, label, icon }: { tab: SettingsTab; active: boolean; label: string; icon: React.ReactNode }) {
  return (
    <Link
      href={`/settings?tab=${tab}`}
      aria-current={active ? "page" : undefined}
      scroll={false}
      className={`flex min-w-0 items-center justify-center gap-2 border-b-2 px-2 py-2.5 text-sm font-medium transition-colors sm:shrink-0 sm:justify-start sm:px-4 ${
        active
          ? "border-slate-900 text-slate-950 dark:border-slate-100 dark:text-slate-100"
          : "border-transparent text-slate-500 hover:border-slate-300 hover:text-slate-900 dark:hover:border-slate-700 dark:hover:text-slate-100"
      }`}
    >
      {icon}
      {label}
    </Link>
  );
}

function Card({ title, icon, children }: { title: string; icon?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="rounded-lg border border-line bg-panel p-5">
      <div className="mb-5 flex items-center gap-2 border-b border-slate-100 pb-3 dark:border-slate-800">
        {icon}
        <h2 className="text-sm font-semibold text-foreground">{title}</h2>
      </div>
      {children}
    </section>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="space-y-2">
      <label className="text-xs font-medium text-muted">{label}</label>
      {children}
    </div>
  );
}

function SecretStatus({ saved, pending }: { saved: boolean; pending: boolean }) {
  const tone = pending ? "text-caution" : saved ? "text-emerald-600 dark:text-emerald-300" : "text-muted";
  const label = pending ? "New credential pending save" : saved ? "Saved credential will be kept" : "Missing credential";
  return (
    <p className={`text-xs font-medium ${tone}`}>
      {label}
    </p>
  );
}

const inputClass = "w-full rounded-md border border-line-strong bg-white px-3 py-2.5 text-sm transition-colors focus:border-slate-500 focus:outline-none focus:ring-2 focus:ring-slate-900/10 dark:bg-slate-900 dark:focus:border-slate-500 dark:focus:ring-white/10";
