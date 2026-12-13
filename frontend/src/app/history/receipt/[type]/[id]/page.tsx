"use client";

import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import AppNav from "@/components/AppNav";
import PageHeader from "@/components/PageHeader";
import { API_BASE, type PortfolioHistory, type PortfolioRiskState, type Transaction } from "@/lib/api";
import { formatUserLabel, safeFormatCurrency } from "@/lib/formatting";
import { useWorkspaceReads } from "@/lib/workspace-reads";
import { isRecordId } from "@/lib/workflows";

const endpoints = {
  statement: "/portfolio/broker-equity/",
  transaction: "/portfolio/transactions/",
  cash: "/portfolio/cash-entries/",
  calculation: "/risk/portfolio/history/",
  risk: "/risk/portfolio/packets/",
} as const;
type ReceiptType = keyof typeof endpoints;
const ledgerHeader = {
  title: "Ledger receipt",
  description: "Review the recorded event and its ledger status.",
};
const receiptHeaders = {
  statement: {
    title: "Broker statement receipt",
    description: "Review the statement values and the reconciliation recorded when they were saved.",
  },
  calculation: {
    title: "Portfolio calculation receipt",
    description: "See the saved valuation and which prices went into it.",
  },
  risk: {
    title: "Risk capture receipt",
    description: "See the holdings and price observations saved for this risk check.",
  },
  cash: ledgerHeader,
  transaction: ledgerHeader,
} satisfies Record<ReceiptType, typeof ledgerHeader>;

function isReceiptType(type: string): type is ReceiptType {
  return Object.hasOwn(endpoints, type);
}

type StatementReceipt = {
  recorded_at: string;
  statement_hash: string;
  statement: { as_of: string; equity: string; cash: string | null; holdings: Array<{ ticker: string; quantity: string }> };
  reconciliation_at_import: { reasons: string[]; ledger_hash: string; ledger_cash: string | null };
  other_receipts_at_this_time: Array<{ id: string; recorded_at: string }>;
};
type CalculationReceipt = { response: PortfolioHistory };
type CashReceipt = { entry_type: string; amount: string; executed_at: string };

type RiskReceipt = {
  result?: NonNullable<PortfolioRiskState["assessment"]>["result"];
  packet: {
    cutoff: string;
    portfolio_captured_at?: string | null;
    positions: Array<{
      security_id: string;
      ticker: string;
      quantity: number;
      direction?: string | null;
      share_basis_issue?: string | null;
    }>;
    snapshots: Record<string, {
      as_of?: string | null;
      available_at?: string | null;
      currency?: string | null;
      provider?: string | null;
      current_price?: number | null;
      daily_observations?: Array<{ close: number }>;
    }>;
  };
};

function time(value: string) {
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(new Date(value));
}

function money(value: string | number | null | undefined) {
  return value == null ? "Unavailable" : safeFormatCurrency(Number(value), 2);
}

function CalculationDetails({ history, id, at }: { history: PortfolioHistory; id: string; at: string | null }) {
  const point = history.points.find((entry) => entry.at === at) ?? history.points.at(-1);
  return (
    <div className="space-y-4">
      <dl className="grid gap-3 sm:grid-cols-2">
        <div><dt className="text-muted">Calculated</dt><dd>{time(history.computed_at)}</dd></div>
        <div><dt className="text-muted">Lookback</dt><dd>{history.window_days} days</dd></div>
      </dl>
      {point ? (
        <section className="space-y-3 border-t border-line pt-3">
          <h2 className="font-semibold">Holdings at {time(point.at)}</h2>
          {at && point.at !== at ? <p role="status" className="text-sm text-muted">This receipt does not contain the selected close. Showing the latest close it contains.</p> : null}
          <dl className="grid gap-3 sm:grid-cols-3">
            <div><dt className="text-muted">Holdings value</dt><dd>{money(point.value)}</dd></div>
            <div><dt className="text-muted">Gain / loss</dt><dd>{money(point.gain)}</dd></div>
            <div><dt className="text-muted">Price coverage</dt><dd>{point.covered_positions} of {point.total_positions} holdings</dd></div>
          </dl>
          {point.unavailable_tickers.length ? <p>Missing prices for {point.unavailable_tickers.join(", ")}.</p> : null}
          {point.retained_close_tickers?.length ? <p>Used an earlier close for {point.retained_close_tickers.join(", ")}.</p> : null}
          {point.reasons.map((reason) => <p key={reason} className="text-muted">{reason}</p>)}
        </section>
      ) : <p>No closing valuations were recorded in this calculation.</p>}
      {history.reasons.map((reason) => <p key={reason} className="text-muted">{reason}</p>)}
      <a className="inline-block text-action underline" href={API_BASE + endpoints.calculation + id} target="_blank" rel="noreferrer">View saved calculation inputs (JSON)</a>
    </div>
  );
}

function RiskDetails({ data, id }: { data: RiskReceipt; id: string }) {
  const { cutoff, portfolio_captured_at: holdingsTime, positions, snapshots } = data.packet;
  const result = data.result;
  const exclusions = new Map(result?.excluded.map(({ security_id, reason }) => [security_id, reason]));
  return (
    <div className="space-y-4">
      <dl className="grid gap-3 sm:grid-cols-2">
        <div><dt className="text-muted">Data cutoff</dt><dd>{time(cutoff)}</dd></div>
        <div><dt className="text-muted">Holdings captured</dt><dd>{holdingsTime ? time(holdingsTime) : "Unavailable"}</dd></div>
        {result && <>
          <div><dt className="text-muted">Value of holdings included</dt><dd>{result.covered_positions > 0 ? money(result.covered_value) : "Unavailable"}</dd></div>
          <div><dt className="text-muted">Holdings included</dt><dd>{result.covered_positions} of {result.total_positions}</dd></div>
          <div><dt className="text-muted">Common closing session</dt><dd>{result.latest_session_date ?? "Mixed or unavailable"}</dd></div>
        </>}
      </dl>
      <section className="space-y-3 border-t border-line pt-3">
        <h2 className="font-semibold">Holdings and saved prices</h2>
        {positions.length ? (
          <ul className="divide-y divide-line">
            {positions.map((position) => {
              const quote = snapshots[position.ticker];
              const close = quote?.daily_observations?.at(-1)?.close ?? quote?.current_price;
              const excluded = exclusions.get(position.security_id);
              return (
                <li key={position.security_id} className="space-y-2 py-3">
                  <h3 className="font-medium">{position.ticker}</h3>
                  <dl className="grid gap-2 sm:grid-cols-3">
                    <div><dt className="text-muted">Quantity</dt><dd>{position.quantity} {position.direction ? formatUserLabel(position.direction) : ""}</dd></div>
                    <div><dt className="text-muted">Latest saved close</dt><dd>{close != null ? [close, quote?.currency].filter(value => value != null).join(" ") : "Unavailable"}</dd></div>
                    <div><dt className="text-muted">Price observed</dt><dd>{quote?.as_of ? time(quote.as_of) : "Unavailable"}</dd></div>
                    {quote?.available_at ? <div><dt className="text-muted">Available by</dt><dd>{time(quote.available_at)}</dd></div> : null}
                    {quote?.provider ? <div><dt className="text-muted">Price source</dt><dd>{formatUserLabel(quote.provider)}</dd></div> : null}
                    {quote?.daily_observations ? <div><dt className="text-muted">Daily observations saved</dt><dd>{quote.daily_observations.length}</dd></div> : null}
                  </dl>
                  {excluded ? <p className="text-caution">Excluded from the check · {excluded}</p> : null}
                  {position.share_basis_issue && position.share_basis_issue !== excluded ? <p className="text-caution">{position.share_basis_issue}</p> : null}
                </li>
              );
            })}
          </ul>
        ) : <p>No positions were recorded in this capture.</p>}
      </section>
      <a className="inline-block text-action underline" href={API_BASE + endpoints.risk + id} target="_blank" rel="noreferrer">View saved risk inputs (JSON)</a>
    </div>
  );
}

function ReceiptBody({ type, id }: { type: ReceiptType; id: string }) {
  const at = useSearchParams().get("at");
  const [data, setData] = useState<StatementReceipt | CashReceipt | CalculationReceipt | RiskReceipt | Transaction | null>(null);
  const { read, status } = useWorkspaceReads<"receipt">();
  useEffect(() => {
    const endpoint = endpoints[type] + id;
    void read("receipt", type === "risk" ? `${endpoint}?include_result=true` : endpoint, setData);
  }, [type, id, read]);
  if (status.receipt?.error) return <p role="alert" className="text-sm text-muted">{status.receipt.error}</p>;
  if (!data) return <p role="status" className="text-sm text-muted">Loading receipt…</p>;

  if ("packet" in data) return <RiskDetails data={data} id={id} />;

  if ("response" in data) return <CalculationDetails history={data.response} id={id} at={at} />;

  if ("statement" in data) {
    const { statement, reconciliation_at_import: check } = data;
    return <div className="space-y-4">
      <dl className="grid gap-3 sm:grid-cols-2">
        <div><dt className="text-muted">Statement time</dt><dd>{time(statement.as_of)}</dd></div>
        <div><dt className="text-muted">Saved</dt><dd>{time(data.recorded_at)}</dd></div>
        <div><dt className="text-muted">Reported account equity</dt><dd>{money(statement.equity)}</dd></div>
        <div><dt className="text-muted">Reported cash</dt><dd>{money(statement.cash)}</dd></div>
      </dl>
      <section className="space-y-2 border-t border-line pt-3">
        <h2 className="font-semibold">Reconciliation when saved</h2>
        {check.reasons.length
          ? <ul className="list-disc pl-4">{check.reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>
          : <p>Holdings and cash matched the ledger.</p>}
        <p className="text-muted">Ledger cash {money(check.ledger_cash)}. The chart checks the current ledger, including later corrections.</p>
      </section>
      <section className="space-y-2 border-t border-line pt-3">
        <h2 className="font-semibold">Reported holdings</h2>
        {statement.holdings.length
          ? <ul className="divide-y divide-line">
            {statement.holdings.map((item) => <li key={item.ticker} className="flex justify-between py-1"><span>{item.ticker}</span><span>{item.quantity}</span></li>)}
          </ul>
          : <p>Cash only.</p>}
      </section>
      {data.other_receipts_at_this_time.length > 0 && <section className="space-y-2 border-t border-line pt-3">
        <h2 className="font-semibold">Other receipts for this statement time</h2>
        <ul className="space-y-1">{data.other_receipts_at_this_time.map((other) => (
          <li key={other.id}><Link className="text-action underline" href={`/history/receipt/statement/${other.id}`}>Saved {time(other.recorded_at)}</Link></li>
        ))}</ul>
      </section>}
      <details className="border-t border-line pt-3">
        <summary className="cursor-pointer text-muted">Receipt fingerprints</summary>
        <dl className="mt-2 space-y-2 break-all">
          <div><dt>Statement</dt><dd className="font-mono">{data.statement_hash}</dd></div>
          <div><dt>Ledger at import</dt><dd className="font-mono">{check.ledger_hash}</dd></div>
        </dl>
      </details>
    </div>;
  }
  if ("entry_type" in data) {
    return <dl className="space-y-2">
      <div><dt className="text-muted">Cash activity</dt><dd>{formatUserLabel(data.entry_type)} · {money(data.amount)}</dd></div>
      <div><dt className="text-muted">Recorded time</dt><dd>{time(data.executed_at)}</dd></div>
    </dl>;
  }
  return <div className="space-y-3">
    <dl className="space-y-2">
      <div><dt className="text-muted">Action</dt><dd>{formatUserLabel(data.action)} {data.ticker}</dd></div>
      <div><dt className="text-muted">Recorded time</dt><dd>{time(data.executed_at)}</dd></div>
      <div><dt className="text-muted">Status</dt><dd>{formatUserLabel(data.status ?? "settled")}</dd></div>
      <div><dt className="text-muted">{data.position_id ? "Quantity and price" : "Recorded amount"}</dt><dd>{data.position_id ? `${data.quantity} · ` : ""}{money(data.price)}</dd></div>
    </dl>
    {data.notes && <p className="text-muted">{data.notes}</p>}
    {data.superseded_by_id && <Link className="text-action underline" href={`/history/receipt/transaction/${data.superseded_by_id}`}>Open replacement receipt</Link>}
  </div>;
}

export default function PortfolioReceiptPage() {
  const { type, id } = useParams<{ type: string; id: string }>();
  const fromHistory = useSearchParams().get("from") === "history";
  const known = isReceiptType(type) && isRecordId(id);
  const header = known ? receiptHeaders[type] : { title: "Receipt unavailable" };
  let back = { href: "/", text: "Return to portfolio" };
  if (type === "risk") {
    back = fromHistory ? { href: "/history", text: "Return to history" } : { href: "/risk", text: "Return to risk" };
  }
  return <div className="min-h-screen bg-background text-foreground">
    <AppNav active="portfolio" />
    <main className="workspace-frame space-y-4 py-6">
      <PageHeader {...header} actions={<Link href={back.href} className="workspace-control">{back.text}</Link>} />
      {known && <section className="border border-line bg-panel p-4 text-sm sm:p-5">
        <ReceiptBody key={type + id} type={type} id={id} />
      </section>}
    </main>
  </div>;
}
