"use client";

import { labelText } from "@/lib/formatting";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";

import { useWorkspaceReads } from "@/lib/workspace-reads";
import AppNav from "@/components/AppNav";
import CapturedHoldingsPanel from "@/components/CapturedHoldingsPanel";
import WorkspaceState from "@/components/WorkspaceState";
import PageHeader from "@/components/PageHeader";
import PortfolioRangePanel from "@/components/PortfolioRangePanel";
import PortfolioRiskPanel from "@/components/PortfolioRiskPanel";
import { API_BASE, apiFetch, BenchmarkRecord, PerformanceAttribution, RiskSummary } from "@/lib/api";
import { readableMachineText } from "@/lib/formatting";
import { formatDay } from "@/lib/dates";

export default function RiskPage() {
  const [summary, setSummary] = useState<RiskSummary | null>(null);
  const [attribution, setAttribution] = useState<PerformanceAttribution | null>(null);
  const [benchmarks, setBenchmarks] = useState<BenchmarkRecord[]>([]);
  const [attributionLoading, setAttributionLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const refreshingRef = useRef(false);
  const [riskRefresh, setRiskRefresh] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [attributionError, setAttributionError] = useState<string | null>(null);
  const [windowDays, setWindowDays] = useState("21");
  const [form, setForm] = useState({
    ticker: "",
    name: "",
    description: "",
    benchmark_type: "broad_market",
  });

  const { read, status } = useWorkspaceReads<"summary" | "benchmarks">();

  const readState = useCallback((refresh: boolean) => {
    void read<BenchmarkRecord[]>("benchmarks", "/benchmarks", setBenchmarks);
    return read<RiskSummary>("summary", "/risk/summary?refresh=" + refresh, setSummary);
  }, [read]);

  // A background or follow-up read; skipped while a requested refresh runs.
  const loadState = useCallback(
    () => (refreshingRef.current ? Promise.resolve() : readState(false)),
    [readState],
  );

  // Refresh recomputes the figures rather than rereading them, and shows progress.
  async function refreshState() {
    setRiskRefresh((count) => count + 1);
    refreshingRef.current = true;
    setRefreshing(true);
    try {
      await readState(true);
    } finally {
      refreshingRef.current = false;
      setRefreshing(false);
    }
  }

  // Attribution shows its loading state from the start, so only a later
  // re-analysis sets it again.
  function loadAttribution(days: number) {
    return apiFetch<PerformanceAttribution>(`/risk/performance-attribution?window_days=${days}`)
      .then(
        (result) => {
          setAttribution(result);
          setAttributionError(null);
        },
        (err) => setAttributionError(err instanceof Error ? err.message : "Unable to calculate performance attribution."),
      )
      .finally(() => setAttributionLoading(false));
  }

  function reanalyse(days: number) {
    setAttributionLoading(true);
    return loadAttribution(days);
  }

  useEffect(() => {
    void loadState();
    void loadAttribution(21);
    const interval = window.setInterval(() => {
      if (!document.hidden) void loadState();
    }, 20000);
    return () => window.clearInterval(interval);
  }, [loadState]);

  async function createBenchmark(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const response = await fetch(`${API_BASE}/benchmarks`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: form.ticker,
          name: form.name || null,
          description: form.description || null,
          benchmark_type: form.benchmark_type,
        }),
      });
      if (!response.ok) {
        throw new Error(await response.text());
      }
      setForm({
        ticker: "",
        name: "",
        description: "",
        benchmark_type: "broad_market",
      });
      await loadState();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to create benchmark.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="min-h-screen bg-background text-foreground font-sans">
      <AppNav active="risk" />
      <main className="workspace-frame space-y-8 py-8">
        <PageHeader
          eyebrow="Portfolio"
          title="Risk and benchmark"
          description="How much a bad day, month or quarter could cost you, where your money is concentrated, and how your holdings compare with the market."
          actions={(
            <button onClick={() => { void refreshState(); void reanalyse(Number(windowDays) || 21); }} disabled={refreshing} className="workspace-control">
              {refreshing ? "Refreshing…" : "Refresh figures"}
            </button>
          )}
        />

        {error ? (
          <div className="rounded-lg border border-red-200 bg-white px-4 py-3 text-sm text-red-600 dark:border-red-900 dark:bg-slate-950 dark:text-red-400">
            {error}
          </div>
        ) : null}

        <PortfolioRiskPanel refreshRequest={riskRefresh} />
        <PortfolioRangePanel />
        <p className="text-sm text-muted">Open the <Link href="/shadow#early-warning-trial" className="text-action underline">early-warning paper trial</Link>.</p>

        {status.benchmarks?.error ? (
          <WorkspaceState compact kind="degraded" title="Benchmark list unavailable" description={status.benchmarks.error} actionLabel="Retry" onAction={() => void loadState()} />
        ) : null}
        {status.summary?.error ? (
          <WorkspaceState compact kind={summary ? "degraded" : "error"} title="Benchmark context unavailable" description={status.summary.error} actionLabel="Retry" onAction={() => void loadState()} />
        ) : null}
        {!summary ? (
          status.summary?.error ? null : <WorkspaceState compact kind="loading" title="Loading benchmark context" description="Reading stored exposures and benchmark settings." />
        ) : (
          <>
            <PerformanceAttributionPanel
              attribution={attribution}
              loading={attributionLoading}
              error={attributionError}
              windowDays={windowDays}
              costBasisReturnPct={summary.portfolio_return_pct}
              onWindowDaysChange={setWindowDays}
              onAnalyze={() => {
                const days = Math.max(1, Math.min(1825, Number(windowDays) || 21));
                setWindowDays(String(days));
                void reanalyse(days);
              }}
            />

            <Panel eyebrow="Your holdings today" title="Where is your money concentrated?">
              <p className="max-w-3xl text-base text-foreground">{concentrationAnswer(summary)}</p>
              <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-3">
                <ExposureList title="Largest holdings" items={summary.top_positions} />
                <ExposureList title="Sectors" items={summary.sector_exposures} />
                <ExposureList title="Kinds of asset" items={summary.asset_class_exposures} />
              </div>
              <details className="mt-4 text-sm text-muted">
                <summary className="cursor-pointer">How this is worked out</summary>
                <p className="mt-2 max-w-3xl">
                  Shares are of invested money, without cash. The concentration index (HHI) is {summary.concentration_hhi.toFixed(0)}: the sum of each holding&apos;s squared share. 10,000 divided by it gives the number of equal-sized holdings that would be just as concentrated.
                </p>
              </details>
            </Panel>

            <Panel eyebrow="Hypothetical moves" title="What would a market move do?">
              <div className="space-y-3">
                {summary.scenarios.map((scenario) => (
                  <div key={scenario.name} className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 border-b border-line pb-3 last:border-b-0">
                    <div>
                      <p className="font-medium">{scenario.name.replace("AUTO: ", "")}</p>
                      <p className="text-sm text-muted">{scenario.scenario_description}</p>
                    </div>
                    <span className={`tabular-nums ${scenario.total_portfolio_impact < 0 ? "text-red-500" : "text-emerald-500"}`}>
                      {formatCurrency(scenario.total_portfolio_impact)}
                    </span>
                  </div>
                ))}
              </div>
              <div className="mt-4">
                <CapturedHoldingsPanel view="scenario" />
              </div>
              <p className="mt-4 text-sm text-muted">
                {summary.current_regime?.regime_type
                  ? `Over the last 30 days, ${summary.active_benchmark?.ticker ?? "the benchmark"} ${summary.current_regime.in_words ?? `was labelled ${readableMachineText(summary.current_regime.regime_type)}`}. This comes from a fixed rule and does not predict a fall.`
                  : "The market's last 30 days appear after the next snapshot."}
              </p>
            </Panel>
          </>
        )}

        <details className="rounded-lg border border-line bg-panel p-6">
          <summary className="cursor-pointer font-semibold">
            Benchmarks{summary?.active_benchmark?.ticker ? ` · comparing with ${summary.active_benchmark.ticker}` : ""}
          </summary>
          <div className="mt-4 grid grid-cols-1 gap-6 xl:grid-cols-2">
            <form onSubmit={createBenchmark} className="space-y-4">
              <p className="text-sm text-muted">Add a benchmark to compare your holdings with. Choose which one is used in <Link href="/settings" className="text-action">Settings</Link>.</p>
              <input value={form.ticker} onChange={(e) => setForm((current) => ({ ...current, ticker: e.target.value.toUpperCase() }))} placeholder="Ticker" className={inputClass} />
              <input value={form.name} onChange={(e) => setForm((current) => ({ ...current, name: e.target.value }))} placeholder="Name" className={inputClass} />
              <select value={form.benchmark_type} onChange={(e) => setForm((current) => ({ ...current, benchmark_type: e.target.value }))} className={inputClass}>
                <option value="broad_market">Broad market</option>
                <option value="sector">Sector</option>
                <option value="factor">Factor</option>
                <option value="custom">Custom</option>
              </select>
              <textarea value={form.description} onChange={(e) => setForm((current) => ({ ...current, description: e.target.value }))} rows={3} placeholder="Why this benchmark matters" className={inputClass} />
              <button disabled={saving || !form.ticker.trim()} className="workspace-primary">
                {saving ? "Saving..." : "Add benchmark"}
              </button>
            </form>
            <div className="space-y-3">
              {!status.benchmarks?.ready ? (
                <p className="text-sm text-muted">{status.benchmarks?.error ? "Benchmark list could not be loaded." : "Loading benchmark list…"}</p>
              ) : benchmarks.length === 0 ? (
                <p className="text-sm text-muted">No benchmarks saved yet.</p>
              ) : (
                benchmarks.map((benchmark) => (
                  <div key={benchmark.id} className="rounded-lg border border-line p-4">
                    <div className="flex items-center justify-between gap-4">
                      <p className="font-medium">{benchmark.name}</p>
                      <span className="text-xs text-muted">{labelText(benchmark.benchmark_type)}</span>
                    </div>
                    <p className="mt-1 text-sm text-muted">
                      {benchmark.ticker ?? "custom"} · added {formatDay(benchmark.created_at)}
                    </p>
                    {benchmark.description ? (
                      <p className="mt-2 text-sm text-foreground">{benchmark.description}</p>
                    ) : null}
                  </div>
                ))
              )}
            </div>
          </div>
        </details>
      </main>
    </div>
  );
}

function PerformanceAttributionPanel({
  attribution,
  loading,
  error,
  windowDays,
  costBasisReturnPct,
  onWindowDaysChange,
  onAnalyze,
}: {
  attribution: PerformanceAttribution | null;
  loading: boolean;
  error: string | null;
  windowDays: string;
  costBasisReturnPct?: number | null;
  onWindowDaysChange: (value: string) => void;
  onAnalyze: () => void;
}) {
  const losses = attribution?.items.filter((item) => item.gain < 0).slice(0, 6) ?? [];
  const gains = attribution?.items.filter((item) => item.gain > 0).slice(-6).reverse() ?? [];
  const sectors = summarizeSectors(attribution?.items ?? []);

  return (
    <section className="border-y border-line py-6">
      <div className="flex flex-col gap-4 md:flex-row md:items-end md:justify-between">
        <div>
          <p className="text-sm font-medium text-muted">Your holdings, recent period</p>
          <h2 className="mt-1 text-xl font-semibold">How did your holdings do?</h2>
          {attribution ? <p className="mt-2 max-w-3xl text-base text-foreground">{performanceAnswer(attribution)}</p> : null}
          {costBasisReturnPct != null ? (
            <p className="mt-1 max-w-3xl text-sm text-muted">
              Against what you paid, the holdings you still own are {costBasisReturnPct < 0 ? "down" : "up"} {Math.abs(costBasisReturnPct).toFixed(2)}%.
            </p>
          ) : null}
        </div>
        <div className="flex items-end gap-2">
          <label className="block">
            <span className="text-xs font-medium text-muted">Look back (days)</span>
            <input
              type="number"
              min={1}
              max={1825}
              value={windowDays}
              onChange={(event) => onWindowDaysChange(event.target.value)}
              className="mt-1 w-28 rounded-md border border-line-strong bg-white px-3 py-2 text-sm dark:bg-slate-900"
            />
          </label>
          <button onClick={onAnalyze} disabled={loading} className="workspace-primary">
            {loading ? "Calculating..." : "Recalculate"}
          </button>
        </div>
      </div>

      {error ? <p className="mt-4 text-sm text-red-600 dark:text-red-400">{error}</p> : null}
      {loading && !attribution ? <p className="mt-6 text-sm text-muted">Calculating how your holdings did…</p> : null}

      {attribution ? (
        <>
          <div className="mt-6 grid grid-cols-2 gap-x-6 gap-y-4 border-y border-line py-5 md:grid-cols-5">
            <AttributionStat label="Return" value={formatPct(attribution.return_pct)} />
            <AttributionStat label="Gain or loss" value={formatCurrency(attribution.gain)} tone={attribution.gain} />
            <AttributionStat label="Money added or taken out" value={formatCurrency(attribution.net_flow)} detail="Buys less sells and dividends" />
            <AttributionStat label={`Compared with ${attribution.benchmark_ticker ?? "the benchmark"}`} value={formatPoints(attribution.active_return_pct)} tone={attribution.active_return_pct} />
            <AttributionStat label="Holdings measured" value={`${attribution.covered_positions} of ${attribution.total_positions}`} />
          </div>

          <div className="mt-6 grid grid-cols-1 gap-8 lg:grid-cols-3">
            <AttributionList title="Hurt most" items={losses} empty="No holding lost money in this period." />
            <AttributionList title="Helped most" items={gains} empty="No holding made money in this period." />
            <div>
              <h3 className="text-sm font-semibold">By sector</h3>
              <div className="mt-3 divide-y divide-line border-y border-line">
                {sectors.map((sector) => (
                  <div key={sector.label} className="flex items-center justify-between gap-4 py-3 text-sm">
                    <span>{sector.label}</span>
                    <span className={sector.gain < 0 ? "text-red-600 dark:text-red-400" : "text-emerald-600 dark:text-emerald-400"}>
                      {formatCurrency(sector.gain)}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          </div>

          <details className="mt-5 text-xs leading-5 text-muted">
            <summary className="cursor-pointer text-sm">How this is worked out</summary>
            <p className="mt-2">
              From {formatDay(attribution.period_start)} to {formatDay(attribution.as_of)}. {attribution.method} Under each holding&apos;s dollar figure is its own return on the money in it; hover a name for its share of the whole return, in points.
            </p>
          </details>
          <div className="text-xs leading-5 text-muted">
            {attribution.unavailable_tickers.length > 0 ? (
              <p className="mt-1 text-caution">
                Excluded pending complete price or corporate-action history: {attribution.unavailable_tickers.join(", ")}.
              </p>
            ) : null}
          </div>
        </>
      ) : null}
    </section>
  );
}

function AttributionStat({ label, value, detail, tone }: { label: string; value: string; detail?: string; tone?: number | null }) {
  const toneClass = tone == null ? "" : tone < 0 ? "text-red-600 dark:text-red-400" : tone > 0 ? "text-emerald-600 dark:text-emerald-400" : "";
  return (
    <div>
      <p className="text-xs text-muted">{labelText(label)}</p>
      <p className={`mt-1 text-xl font-semibold ${toneClass}`}>{value}</p>
      {detail ? <p className="mt-1 text-xs text-muted">{detail}</p> : null}
    </div>
  );
}

function AttributionList({ title, items, empty }: { title: string; items: PerformanceAttribution["items"]; empty: string }) {
  return (
    <div>
      <h3 className="text-sm font-semibold">{title}</h3>
      <div className="mt-3 divide-y divide-line border-y border-line">
        {items.length === 0 ? <p className="py-3 text-sm text-muted">{empty}</p> : items.map((item) => (
          <div key={item.ticker} className="flex items-center justify-between gap-4 py-3">
            <div className="min-w-0">
              <p className="text-sm font-medium">{item.ticker}</p>
              <p className="truncate text-xs text-muted" title={`${formatPoints(item.contribution_pct)} of the whole return`}>{item.name}</p>
            </div>
            <div className="text-right">
              <p className={`text-sm font-medium ${item.gain < 0 ? "text-red-600 dark:text-red-400" : "text-emerald-600 dark:text-emerald-400"}`}>
                {formatCurrency(item.gain)}
              </p>
              <p className="text-xs text-muted">{formatPct(item.capital_return_pct)}</p>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function performanceAnswer(attribution: PerformanceAttribution) {
  const days = attribution.window_days;
  const change = attribution.return_pct == null
    ? `changed by ${formatCurrency(attribution.gain)}`
    : `${attribution.return_pct < 0 ? "lost" : "gained"} ${Math.abs(attribution.return_pct).toFixed(2)}% (${formatCurrency(attribution.gain)})`;
  const active = attribution.active_return_pct;
  const versus = active == null || !attribution.benchmark_ticker
    ? ""
    : `, ${Math.abs(active).toFixed(2)} points ${active < 0 ? "behind" : "ahead of"} ${attribution.benchmark_ticker}`;
  return `Over the last ${days} days your holdings ${change}${versus}.`;
}

function concentrationAnswer(summary: RiskSummary) {
  const parts: string[] = [];
  if (summary.top_holding) {
    parts.push(`Your largest holding, ${summary.top_holding}, is ${summary.top_holding_weight_pct.toFixed(1)}% of the money invested`);
  }
  if (summary.top_sector) {
    parts.push(`${summary.top_sector_weight_pct.toFixed(1)}% is in one sector, ${summary.top_sector}`);
  }
  const effective = summary.concentration_hhi > 0 ? 10000 / summary.concentration_hhi : null;
  const lead = parts.length ? parts.join("; ") + "." : "No holdings are measured yet.";
  return effective == null
    ? lead
    : `${lead} Overall, that is as concentrated as owning about ${Math.round(effective)} equal-sized holdings.`;
}

function formatPoints(value?: number | null) {
  if (value == null) {
    return "n/a";
  }
  const prefix = value > 0 ? "+" : "";
  return `${prefix}${value.toFixed(2)} points`;
}

function summarizeSectors(items: PerformanceAttribution["items"]) {
  const totals = new Map<string, number>();
  for (const item of items) {
    totals.set(item.sector, (totals.get(item.sector) ?? 0) + item.gain);
  }
  return Array.from(totals, ([label, gain]) => ({ label, gain })).sort((left, right) => left.gain - right.gain);
}

function Panel({
  title,
  eyebrow,
  children,
}: {
  title: string;
  eyebrow: string;
  children: ReactNode;
}) {
  return (
    <section className="rounded-lg border border-line bg-panel p-6">
      <p className="text-sm font-medium text-muted">{eyebrow}</p>
      <h2 className="mt-1 text-xl font-semibold tracking-tight">{title}</h2>
      <div className="mt-4">{children}</div>
    </section>
  );
}

function ExposureList({ title, items }: { title: string; items: RiskSummary["sector_exposures"] }) {
  return (
    <div className="rounded-lg border border-line p-4">
      <p className="text-xs text-muted">{labelText(title)}</p>
      <div className="mt-3 space-y-2">
        {items.length === 0 ? (
          <p className="text-sm text-muted">No exposure data yet.</p>
        ) : (
          items.map((item) => (
            <div key={item.label} className="flex items-center justify-between gap-4 text-sm">
              <span className="text-foreground">{labelText(item.label)}</span>
              <span className="font-medium">{item.weight_pct.toFixed(1)}%</span>
            </div>
          ))
        )}
      </div>
    </div>
  );
}

function formatPct(value?: number | null) {
  if (value == null) {
    return "n/a";
  }
  const prefix = value > 0 ? "+" : "";
  return `${prefix}${value.toFixed(2)}%`;
}

function formatCurrency(value: number) {
  const prefix = value > 0 ? "+" : value < 0 ? "-" : "";
  return `${prefix}$${Math.abs(value).toFixed(2)}`;
}

const inputClass =
  "w-full rounded-lg border border-line-strong bg-white dark:bg-slate-900 px-4 py-3";
