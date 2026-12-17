/** Finished paper runs judged against chance (GET /shadow/track-record). */
export type TrackRecord = {
  runs: number;
  ahead: number;
  mean_gap: number | null;
  median_gap: number | null;
  groups: number;
  chance_share: number | null;
  verdict: "too_few" | "chance" | "ahead" | "behind";
};

function points(value: number): string {
  const sign = value > 0 ? "+" : value < 0 ? "−" : "";
  return `${sign}${Math.abs(value * 100).toFixed(1)}%`;
}

/** One sentence: how finished runs did against the portfolio, and whether that is more than chance. */
export function trackRecordSentence(record: TrackRecord): string | null {
  if (!record.runs || record.mean_gap == null || record.median_gap == null) return null;
  const tally = `Across ${record.runs} finished ${record.runs === 1 ? "run" : "runs"}, the paper run beat your portfolio in ${record.ahead}. The average gap is ${points(record.mean_gap)}, the middle one ${points(record.median_gap)}.`;
  if (record.verdict === "too_few") {
    return `${tally} Runs from ${record.groups} start ${record.groups === 1 ? "day" : "days"} are too few to tell an edge from luck; that takes at least 6.`;
  }
  const chance = record.chance_share ?? 0;
  const share = chance < 0.01 ? "under 1%" : `${Math.round(chance * 100)}%`;
  if (record.verdict === "chance") {
    return `${tally} A gap this size turns up by chance ${share} of the time, so these runs have not shown an edge yet.`;
  }
  return record.verdict === "ahead"
    ? `${tally} A gap this size turns up by chance ${share} of the time: the runs have been ahead by more than luck explains.`
    : `${tally} A gap this size turns up by chance ${share} of the time: the runs have trailed by more than luck explains.`;
}
