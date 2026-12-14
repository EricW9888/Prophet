"use client";

import { useEffect, useState } from "react";

import { apiFetch, type JournalTrade, type TradeJournal as Journal } from "@/lib/api";
import { safeFormatCurrency, safeFormatQuantity } from "@/lib/formatting";
import { edgeText, sinceText, tally } from "@/lib/trade-journal";

const FIRST_ROWS = 10;

function TradeRow({ trade, benchmark, onSaved }: { trade: JournalTrade; benchmark: string | null; onSaved: (why: string | null) => void }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(trade.why ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const label = `${trade.action === "sell" ? "Sell" : "Buy"} ${trade.ticker ?? "holding"}`;

  async function save() {
    setSaving(true);
    setError(null);
    try {
      const saved = await apiFetch<{ why: string | null }>(`/decisions/trades/${trade.transaction_id}/why`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ why: draft }),
      });
      onSaved(saved.why);
      setEditing(false);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not save.");
    } finally {
      setSaving(false);
    }
  }

  const tone = trade.edge == null ? "text-muted" : trade.edge > 0 ? "text-positive" : "text-negative";
  return (
    <li className="py-3">
      <div className="flex items-baseline justify-between gap-3">
        <p className="min-w-0 font-medium">{label}</p>
        <p className={`shrink-0 text-sm font-medium tabular-nums ${tone}`}>{edgeText(trade.edge)}</p>
      </div>
      <p className="mt-0.5 text-xs text-muted">
        {new Date(trade.executed_at).toLocaleDateString(undefined, { dateStyle: "medium" })} · {safeFormatQuantity(trade.quantity)} {trade.quantity === 1 ? "share" : "shares"}
        {trade.price != null ? ` at ${safeFormatCurrency(trade.price, 2)}` : ""}
      </p>
      <p className="mt-0.5 text-sm text-muted">{sinceText(trade, benchmark)}</p>
      {editing ? (
        <div className="mt-2 flex flex-col gap-2 sm:flex-row">
          <input
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => { if (event.key === "Enter") void save(); if (event.key === "Escape") setEditing(false); }}
            aria-label={`Why: ${label}`}
            placeholder="Why you made this trade"
            className="workspace-control min-w-0 flex-1"
            autoFocus
          />
          <div className="flex gap-2">
            <button type="button" onClick={() => void save()} disabled={saving} className="workspace-control">{saving ? "Saving…" : "Save"}</button>
            <button type="button" onClick={() => { setDraft(trade.why ?? ""); setEditing(false); }} className="workspace-control">Cancel</button>
          </div>
        </div>
      ) : trade.why ? (
        <p className="mt-1 text-sm">
          <span className="text-muted">Why: </span>{trade.why}{" "}
          <button type="button" onClick={() => setEditing(true)} className="text-xs text-action hover:underline" aria-label={`Edit why: ${label}`}>Edit</button>
        </p>
      ) : (
        <button type="button" onClick={() => setEditing(true)} className="mt-1 text-xs text-action hover:underline" aria-label={`Add why: ${label}`}>Add why</button>
      )}
      {error ? <p role="alert" className="mt-1 text-xs text-negative">{error}</p> : null}
    </li>
  );
}

/** Your recorded buys and sales, each measured against simply holding the benchmark since. */
export default function TradeJournal() {
  const [journal, setJournal] = useState<Journal | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);

  useEffect(() => {
    let active = true;
    apiFetch<Journal>("/decisions/trades")
      .then((value) => { if (active) setJournal(value); })
      .catch((reason: unknown) => { if (active) setError(reason instanceof Error ? reason.message : "Trades unavailable"); });
    return () => { active = false; };
  }, []);

  function saved(transactionId: string, why: string | null) {
    setJournal((current) => current && {
      ...current,
      trades: current.trades.map((trade) => trade.transaction_id === transactionId ? { ...trade, why } : trade),
    });
  }

  if (error) return <p className="text-sm text-muted">Your trades are unavailable: {error}</p>;
  if (!journal) return <p className="text-sm text-muted">Loading your trades…</p>;
  const index = journal.benchmark ?? "the index";
  const buys = tally(journal.trades, "buy");
  const sales = tally(journal.trades, "sell");
  const rows = showAll ? journal.trades : journal.trades.slice(0, FIRST_ROWS);

  return (
    <section className="space-y-3" aria-labelledby="your-trades-heading">
      <div>
        <h2 id="your-trades-heading" className="text-lg font-semibold">Your trades against {index}</h2>
        {journal.trades.length ? (
          <p className="mt-1 text-sm">
            {journal.ahead} of {journal.compared} trades are ahead of simply holding {index} since. Buys: {buys.ahead} of {buys.measured}. Sales: {sales.ahead} of {sales.measured}.
          </p>
        ) : null}
        <p className="mt-1 text-xs text-muted">
          A buy is ahead when the stock has beaten {index} since; a sale is ahead when the stock has lagged {index} since you sold. Close to close, on prices adjusted for splits and dividends.
        </p>
      </div>
      {journal.trades.length ? (
        <>
          <ul className="divide-y divide-line border-y border-line">
            {rows.map((trade) => (
              <TradeRow key={trade.transaction_id} trade={trade} benchmark={journal.benchmark} onSaved={(why) => saved(trade.transaction_id, why)} />
            ))}
          </ul>
          {journal.trades.length > FIRST_ROWS ? (
            <button type="button" onClick={() => setShowAll((value) => !value)} className="text-sm text-action hover:underline">
              {showAll ? "Show the latest 10" : `Show all ${journal.trades.length} trades`}
            </button>
          ) : null}
        </>
      ) : (
        <p className="text-sm text-muted">No buys or sales recorded yet. Trades from your broker emails and the ones you add on Positions appear here.</p>
      )}
    </section>
  );
}
