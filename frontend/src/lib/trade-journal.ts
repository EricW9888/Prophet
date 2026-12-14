import type { JournalTrade } from "@/lib/api";

/** "12.3 pts ahead" style gap between a decision and simply holding the benchmark. */
export function edgeText(edge: number | null): string {
  if (edge == null || !Number.isFinite(edge)) return "";
  const points = Math.abs(edge * 100).toFixed(1);
  if (points === "0.0") return "even with the index";
  return `${points} pts ${edge > 0 ? "ahead" : "behind"}`;
}

function pct(value: number | null): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return `${value >= 0 ? "+" : "−"}${Math.abs(value * 100).toFixed(1)}%`;
}

/** What the stock and the benchmark did since the trade, or why it is not measured. */
export function sinceText(trade: JournalTrade, benchmark: string | null): string {
  if (trade.edge == null) {
    if (trade.unavailable === "market_data_off") return "Not measured: market data is off in Settings.";
    if (trade.unavailable === "no_close_since_trade") return "Not measured yet: no market close since the trade.";
    return "Not measured: no price history for this ticker.";
  }
  const lead = trade.action === "sell" ? "Since the sale" : "Since the buy";
  return `${lead}: ${trade.ticker ?? "stock"} ${pct(trade.stock_return)}, ${benchmark ?? "index"} ${pct(trade.index_return)}.`;
}

/** Ahead and measured counts for one kind of trade. */
export function tally(trades: JournalTrade[], action?: JournalTrade["action"]) {
  const measured = trades.filter((trade) => trade.edge != null && (!action || trade.action === action));
  return { measured: measured.length, ahead: measured.filter((trade) => (trade.edge ?? 0) > 0).length };
}
