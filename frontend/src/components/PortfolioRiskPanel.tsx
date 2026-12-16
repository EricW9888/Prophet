"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";

import { API_BASE, apiFetch, PortfolioRiskState } from "@/lib/api";
import { riskCaptureReceiptHref } from "@/lib/workflows";
import PortfolioDataReviewNotice from "@/components/PortfolioDataReviewNotice";
import { formatWhen } from "@/lib/dates";

const money = (value: number | null | undefined) => value == null ? "Unavailable" : new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(value);
const date = (value: string | null | undefined) => value ? formatWhen(value) : "Not yet checked";
// A market session is a calendar date, not an instant: format it without a time zone shift.
const session = (value: string) => new Date(`${value}T00:00:00Z`).toLocaleDateString(undefined, { timeZone: "UTC", month: "short", day: "numeric", year: "numeric" });

type Result = NonNullable<PortfolioRiskState["assessment"]>["result"];

/** What "a bad day" means for this assessment, in words. */
function basis(result: Result) {
  return result.tail_days
    ? `the average of your worst ${result.tail_days} of the last ${result.matched_returns} trading days, replayed on today's holdings`
    : `the average of the worst days in the last ${result.matched_returns} trading days, replayed on today's holdings`;
}

/** The page's Refresh raises `refreshRequest`; each rise rechecks the holdings. */
export default function PortfolioRiskPanel({ refreshRequest = 0 }: { refreshRequest?: number }) {
  const [state, setState] = useState<PortfolioRiskState | null>(null);
  const [budget, setBudget] = useState("");
  const [age, setAge] = useState("96");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [identity, setIdentity] = useState({ securityId: "", newTicker: "", effectiveDate: "", reference: "", reason: "" });
  const [symbolReceipt, setSymbolReceipt] = useState<{ security_id: string; ticker: string } | null>(null);
  const requestSequence = useRef(0);
  const mutationPending = useRef(false);

  function load() {
    if (mutationPending.current) return Promise.resolve();
    const request = ++requestSequence.current;
    return apiFetch<PortfolioRiskState>("/risk/portfolio").then(
      (next) => { if (request === requestSequence.current) { setState(next); setError(null); } },
      (err) => { if (request === requestSequence.current) setError(err instanceof Error ? err.message : "Unable to load portfolio risk."); },
    );
  }

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => { void load(); }, 20000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (refreshRequest > 0) void mutate("/risk/portfolio/refresh", "POST");
    // A new request is the only trigger; mutate reads current state when it runs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshRequest]);

  async function mutate(path: string, method: string, body?: object, refreshAfter = false) {
    mutationPending.current = true;
    ++requestSequence.current;
    setBusy(true);
    setError(null);
    try {
      const response = await fetch(`${API_BASE}${path}`, {
        method, headers: { "Content-Type": "application/json" },
        ...(body ? { body: JSON.stringify(body) } : {}),
      });
      if (!response.ok) throw new Error(await response.text());
      if (refreshAfter) {
        setSymbolReceipt(await response.json());
        const refresh = await fetch(`${API_BASE}/risk/portfolio/refresh`, { method: "POST" });
        if (!refresh.ok) throw new Error(`Symbol saved; risk refresh failed: ${await refresh.text()}`);
        setState(await refresh.json());
      } else setState(await response.json());
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to update portfolio risk.");
    } finally {
      mutationPending.current = false;
      setBusy(false);
    }
  }

  const assessment = state?.assessment;
  const result = assessment?.result;
  const watch = state?.watch;
  const check = state?.budget_check;
  const paused = !!state && (!state.automation_enabled || !state.market_data_enabled);
  const stale = !!state && (!state.last_refresh_at || new Date(state.checked_at).getTime() - new Date(state.last_refresh_at).getTime() > state.refresh_interval_seconds * 3000);
  const ready = result?.status === "ready";
  const loss = ready ? result.historical_stress_loss : null;
  const drivers = [...(result?.positions ?? [])].sort((a, b) => (a.worst_session_impact ?? 0) - (b.worst_session_impact ?? 0));

  return (
    <section aria-labelledby="portfolio-risk-title" className="space-y-5 sm:rounded-xl sm:border sm:border-line sm:bg-surface sm:p-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="max-w-3xl">
          <p className="text-xs text-muted">Your holdings · bad-day check</p>
          <h2 id="portfolio-risk-title" className="mt-1 text-xl font-semibold">Could a bad day exceed your loss budget?</h2>
        </div>
        {busy && <p role="status" className="text-sm text-muted">Checking your holdings…</p>}
      </div>

      {error && <p role="alert" className="text-sm text-red-500">{error}</p>}
      {symbolReceipt && <p role="status" className="text-sm">Recorded symbol correction to {symbolReceipt.ticker}. <a className="underline" href={`${API_BASE}/portfolio/securities/${symbolReceipt.security_id}/symbol-history`} target="_blank" rel="noreferrer">Inspect symbol history and source</a></p>}
      {!state && !error && <p role="status" className="text-sm text-muted">Loading portfolio risk…</p>}
      {state && (
        <>
          <Answer result={result} loss={loss} check={check} hasBudget={!!watch} />

          {(paused || stale) && <p role="status" className="rounded-lg border border-amber-500/50 p-3 text-sm">{paused ? "Background checks are paused in settings, so this answer is not kept current." : "No recent successful check. Refresh the figures before relying on this answer."}</p>}

          {result && !ready && (
            <div className="space-y-2 text-sm">
              {result.issues.map(issue => <p key={issue} className="text-muted">{issue}</p>)}
              {result.excluded.length > 0 && <ul className="text-muted space-y-1">{result.excluded.map((item, index) => <li key={`${item.ticker}-${index}`}>{item.ticker}: {item.reason}</li>)}</ul>}
              {result.excluded.length > 0 && <Link href="/positions" className="inline-block underline">Review these holdings in Portfolio</Link>}
            </div>
          )}
          {result && (result.notes ?? []).map(note => <p key={note} className="text-sm text-muted">{note}</p>)}
          {result?.excluded.some(item => item.security_id) && <details className="rounded border border-line p-3 text-sm">
            <summary className="cursor-pointer font-medium">Correct a listed symbol</summary>
            <p className="mt-2 text-muted">Use this for a verified symbol change of the same instrument. The original receipt, position, quantity and cost basis remain attached to the same security. The source link and effective date are retained in history. Mergers, splits and share conversions need portfolio reconciliation.</p>
            <form className="mt-3 grid gap-3 sm:grid-cols-2" onSubmit={event => { event.preventDefault();
              const selected = result.excluded.find(item => item.security_id === identity.securityId);
              if (selected) void mutate(`/portfolio/securities/${identity.securityId}/symbol`, "POST", { expected_ticker: selected.ticker, new_ticker: identity.newTicker, effective_date: identity.effectiveDate, reference_url: identity.reference, reason: identity.reason, confirmed_same_instrument: true }, true);
            }}>
              <label>Holding<select aria-label="Holding to correct" required value={identity.securityId} onChange={event => setIdentity(current => ({...current, securityId:event.target.value}))} className="mt-1 block w-full rounded border border-line bg-background p-2"><option value="">Choose holding</option>{result.excluded.filter(item => item.security_id).map(item => <option key={item.security_id} value={item.security_id}>{item.ticker}</option>)}</select></label>
              <label>Current broker symbol<input aria-label="Current broker symbol" required maxLength={32} value={identity.newTicker} onChange={event => setIdentity(current => ({...current, newTicker:event.target.value.toUpperCase()}))} className="mt-1 block w-full rounded border border-line bg-background p-2" /></label>
              <label>Effective date<input aria-label="Symbol effective date" required type="date" value={identity.effectiveDate} onChange={event => setIdentity(current => ({...current, effectiveDate:event.target.value}))} className="mt-1 block w-full rounded border border-line bg-background p-2" /></label>
              <label>Exchange or issuer notice<input aria-label="Symbol change source" required type="url" value={identity.reference} onChange={event => setIdentity(current => ({...current, reference:event.target.value}))} className="mt-1 block w-full rounded border border-line bg-background p-2" /></label>
              <label className="sm:col-span-2">Why this is the same instrument<input aria-label="Symbol change reason" required minLength={10} maxLength={1000} value={identity.reason} onChange={event => setIdentity(current => ({...current, reason:event.target.value}))} className="mt-1 block w-full rounded border border-line bg-background p-2" /></label>
              <button disabled={busy} className="workspace-control justify-self-start">Save verified symbol correction</button>
            </form>
          </details>}

          {result && (result.worst_observed_loss ?? result.covered_worst_observed_loss) != null && (
            <dl className="grid gap-4 sm:grid-cols-3 text-sm">
              <Fact label={ready ? "Worst single day" : "Worst single day, priced holdings only"} value={`−${money(result.worst_observed_loss ?? result.covered_worst_observed_loss)}`} detail={result.worst_session ? session(result.worst_session[result.worst_session.length - 1]) : "No matching day"} />
              <Fact label="How closely they move" value={result.median_pair_correlation == null ? "Unavailable" : result.median_pair_correlation.toFixed(2)} detail="Typical correlation between two of your holdings: 1 means they always move together, 0 unrelated" />
              <Fact label="Holdings included" value={`${result.covered_positions} of ${result.total_positions}`} detail={`${money(result.covered_value)} invested · cash not included`} />
            </dl>
          )}

          {drivers.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <caption className="text-left pb-2"><span className="font-semibold">Which holdings drive it</span><span className="text-muted"> · each holding&apos;s part in the worst single day, largest first</span></caption>
                <thead><tr className="border-b border-line text-left"><th className="py-2 pr-4">Holding</th><th className="pr-4">Share of invested money</th><th className="pr-4">Loss on the worst day</th><th className="pr-4">{result?.latest_session_date ? `Move on ${session(result.latest_session_date)}` : "Last day\u2019s move"}</th><th>Trading volume vs usual</th></tr></thead>
                <tbody>{drivers.map((position, index) => <tr key={`${position.security_id}-${index}`} className="border-b border-line"><td className="py-2 pr-4 font-medium">{position.ticker}</td><td className="pr-4">{position.weight_pct.toFixed(1)}%</td><td className="pr-4">{money(position.worst_session_impact)}</td><td className="pr-4">{position.return_1d_pct == null ? "Unavailable" : `${position.return_1d_pct.toFixed(2)}%`}</td><td>{position.volume_ratio == null ? "Unavailable" : `${position.volume_ratio.toFixed(2)}×`}</td></tr>)}</tbody>
              </table>
            </div>
          )}

          <div id="loss-budget" className="border-t border-line pt-5 space-y-3">
            <h3 className="font-semibold">Budget alert</h3>
            {watch ? (
              <div className="rounded border border-line p-3 text-sm space-y-1">
                <p className="font-medium">{watch.enabled ? `On · ${money(watch.policy.loss_budget)} budget` : watch.status === "triggered" ? `Went off · ${money(watch.policy.loss_budget)} budget · rearm after review` : `Off · ${money(watch.policy.loss_budget)} budget`}</p>
                <p>{watch.detail ?? "Waiting for the next check."}</p>
                <p className="text-muted">Last evaluated: {date(watch.last_checked_at)}.{watch.triggered_at ? ` Went off: ${date(watch.triggered_at)}.` : ""}</p>
                {watch.assessment?.assessment_id && watch.assessment.assessment_id !== assessment?.id && <Link href={riskCaptureReceiptHref(watch.assessment.assessment_id)} className="underline">Inspect the check this alert used</Link>}
                <p className="text-muted">{state.delivery.length ? state.delivery.map(item => `${item.status}${item.delivered_at ? ` ${date(item.delivered_at)}` : ""}`).join(" · ") : "No push delivery recorded. Device notifications require opt-in in Settings."}</p>
              </div>
            ) : <p className="text-sm text-muted">Choose the most you would accept losing in one day. Prophet tells you once when a bad day would cost more. It places no orders.</p>}
            <form onSubmit={event => { event.preventDefault(); void mutate("/risk/portfolio/watch", "PUT", { enabled: true, loss_budget: Number(budget), max_age_hours: Number(age) }); }} className="flex flex-wrap items-end gap-3">
              <label className="text-sm">Loss budget (USD)<input aria-label="Loss budget (USD)" required type="number" min="0.01" step="0.01" value={budget} onChange={event => setBudget(event.target.value)} placeholder={watch ? String(watch.policy.loss_budget) : "Your budget"} className="block mt-1 w-48 rounded border border-line bg-background px-3 py-2" /></label>
              <label className="text-sm">Treat prices as too old after (hours)<input aria-label="Maximum close age (hours)" required type="number" min="1" max="168" value={age} onChange={event => setAge(event.target.value)} className="block mt-1 w-48 rounded border border-line bg-background px-3 py-2" /></label>
              <button disabled={busy || !Number.isFinite(Number(budget)) || Number(budget) <= 0} className="workspace-primary">{watch?.status === "triggered" ? "Rearm alert" : watch ? "Save budget" : "Set budget and turn on alert"}</button>
              {watch?.enabled && <button type="button" disabled={busy} onClick={() => { void mutate("/risk/portfolio/watch", "PUT", { ...watch.policy, enabled: false }); }} className="workspace-control">Turn off alert</button>}
            </form>
            <p className="text-xs text-muted">After it goes off, the alert stays off until you rearm it. If a bad day still costs more than the budget then, it goes off again at the next check. Holdings without recent prices block the answer rather than count as zero.</p>
          </div>

          <PortfolioDataReviewNotice count={state.portfolio_data_review_count ?? 0} />

          <details className="text-sm text-muted">
            <summary className="cursor-pointer">How this is worked out</summary>
            <p className="mt-3">Prophet takes the holdings you have today and replays the daily price moves they actually had together.{result?.status === "ready" ? ` “A bad day” is ${basis(result)}.` : ""} It shows how much your holdings fall together; it does not predict the next drop.</p>
            <p className="mt-2">Last check: {date(state.last_refresh_at)}. Prices through: {result?.latest_session_date ? session(result.latest_session_date) : "mixed or unavailable"}. Data captured: {date(result?.cutoff)}.</p>
            {result && <ul className="mt-3 list-disc pl-5 space-y-1">{result.limitations.map(item => <li key={item}>{item}</li>)}</ul>}
            {assessment && <Link href={riskCaptureReceiptHref(assessment.id)} className="inline-block mt-3 underline">Open risk capture receipt</Link>}
          </details>
        </>
      )}
    </section>
  );
}

function Answer({ result, loss, check, hasBudget }: { result: Result | undefined; loss: number | null; check: PortfolioRiskState["budget_check"]; hasBudget: boolean }) {
  let tone = "border-line";
  let headline: string;
  let body: string | null = null;
  if (!result) {
    headline = "Not checked yet.";
    body = "Refresh the figures to replay your holdings over their recent daily prices.";
  } else if (result.status !== "ready" || loss == null) {
    tone = "border-amber-500/50";
    headline = "Can't tell yet.";
    body = result.excluded.length
      ? `${result.excluded.length} of ${result.total_positions} holdings can't be priced over enough days, so a bad day can't be measured for the whole portfolio. They are listed below.`
      : "Your holdings don't yet share enough matching daily prices to measure a bad day. The reason is below.";
  } else if (!hasBudget || !check) {
    headline = `A bad day would cost about ${money(loss)}. You haven't set a loss budget.`;
    body = `That is ${basis(result)}. Set a budget below to be told when it grows past it.`;
  } else if (check.state === "breached") {
    tone = "border-red-500/60";
    headline = `Yes. A bad day would cost about ${money(loss)}, more than your ${money(check.loss_budget)} budget.`;
    body = `That is ${basis(result)}.${check.uniform_reduction_to_budget_pct ? ` Cutting every holding by ${check.uniform_reduction_to_budget_pct.toFixed(0)}% would bring it within budget; that is arithmetic, not advice.` : ""}`;
  } else if (check.state === "within_sample_budget") {
    headline = `No. A bad day would cost about ${money(loss)}, within your ${money(check.loss_budget)} budget.`;
    body = `That is ${basis(result)}. A worse day than any in this sample is possible.`;
  } else {
    tone = "border-amber-500/50";
    headline = "Can't tell yet.";
    body = check.detail;
  }
  return (
    <div className={`rounded-lg border-2 ${tone} p-4`}>
      <p className="text-lg font-semibold">{headline}</p>
      {body && <p className="mt-1 text-sm text-muted">{body}</p>}
    </div>
  );
}

function Fact({ label, value, detail }: { label: string; value: string; detail: string }) {
  return <div className="rounded-lg border border-line p-3"><dt className="text-muted">{label}</dt><dd className="mt-1 text-lg font-semibold">{value}</dd><dd className="mt-1 text-xs text-muted">{detail}</dd></div>;
}
