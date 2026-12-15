import type { BriefingChannel, BriefingPricedIn, PricedInJudgement } from "./api";

export const PRICED_IN_LABEL: Record<string, string> = {
  not_priced: "not yet priced in",
  partially_priced: "partly priced in",
  fully_priced: "already priced in",
  overreaction: "moved more than this implies",
  cannot_tell: "can't tell from prices",
};

/** "Partly priced in" */
export function judgementLabel(assessment: string): string {
  const text = PRICED_IN_LABEL[assessment] ?? assessment.replaceAll("_", " ");
  return `${text[0]?.toUpperCase() ?? ""}${text.slice(1)}`;
}

const DIRECTION: Record<string, string> = {
  positive: "raises value",
  negative: "lowers value",
  neutral: "little net effect",
  uncertain: "direction unclear",
};
const MAGNITUDE: Record<string, string> = { low: "small", medium: "moderate", high: "large" };
const ORDER: Record<string, string> = { first: "direct", second: "second-order", third: "third-order" };
const HORIZON: Record<string, string> = {
  intraday: "within a day",
  multi_day: "over days",
  multi_week: "over weeks",
  multi_month: "over months",
  multi_year: "over years",
};

function signed(value: number): string {
  const text = `${Math.abs(value * 100).toFixed(1)}%`;
  return value < 0 ? `−${text}` : `+${text}`;
}

function joined(items: string[]): string {
  return items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

/** "Partly priced in for INTC; can't tell from prices for SKHY and MU." */
export function pricedInSummary(entries: BriefingPricedIn[]): string {
  const groups = new Map<string, string[]>();
  for (const entry of entries) groups.set(entry.assessment, [...(groups.get(entry.assessment) ?? []), entry.ticker]);
  const text = [...groups]
    .map(([assessment, tickers]) => `${PRICED_IN_LABEL[assessment] ?? assessment.replaceAll("_", " ")} for ${joined(tickers)}`)
    .join("; ");
  return text ? `${text[0].toUpperCase()}${text.slice(1)}.` : "";
}

/**
 * "INTC −3.1% against SPY +0.4% since the Dec 12 close; it usually differs
 * from SPY by 2.0% over as many days."
 */
export function pricedInFigures(entry: BriefingPricedIn): string {
  if (entry.stock_return == null || entry.benchmark_return == null) return `${entry.ticker}: no measured move.`;
  const since = entry.measured_from
    ? ` since the ${new Date(entry.measured_from).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" })} close`
    : "";
  const against = entry.benchmark ? ` against ${entry.benchmark} ${signed(entry.benchmark_return)}` : "";
  const usual =
    entry.typical_excess != null && entry.benchmark
      ? `; it usually differs from ${entry.benchmark} by ${(entry.typical_excess * 100).toFixed(1)}% over as many days`
      : "";
  return `${entry.ticker} ${signed(entry.stock_return)}${against}${since}${usual}.`;
}

/** "Demand: lowers value · large · direct · over months" */
export function channelText(channel: BriefingChannel): string {
  return [
    channel.name + (channel.dominant ? " (dominant)" : ""),
    [DIRECTION[channel.direction], MAGNITUDE[channel.magnitude], ORDER[channel.order], HORIZON[channel.time_horizon]]
      .filter(Boolean)
      .join(" · "),
  ].join(": ");
}

/**
 * "Held: +8.1% against SPY over the next 20 closes, beyond its usual 5.2%."
 * A "can't tell" is not a call and is never checked.
 */
export function judgementOutcomeText(judgement: PricedInJudgement): string {
  if (judgement.assessment === "cannot_tell") return "Not a call, so not checked.";
  if (!judgement.outcome_status) return "Checked 20 closes after the judgement.";
  const label = { validated: "Held", invalidated: "Did not hold", indeterminate: "Unclear" }[judgement.outcome_status] ?? judgement.outcome_status;
  if (judgement.outcome_excess == null) return `${label}.`;
  const against = judgement.benchmark ? ` against ${judgement.benchmark}` : "";
  const usual = judgement.outcome_typical_excess != null
    ? `, ${Math.abs(judgement.outcome_excess) > judgement.outcome_typical_excess ? "beyond" : "inside"} its usual ${(judgement.outcome_typical_excess * 100).toFixed(1)}%`
    : "";
  return `${label}: ${signed(judgement.outcome_excess)}${against} over the next 20 closes${usual}.`;
}
