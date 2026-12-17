"use client";

import { useEffect, useState } from "react";

import { apiFetch, PortfolioRange, PortfolioRangeHorizon } from "@/lib/api";
import { formatDay } from "@/lib/dates";

const HORIZON_NAMES: Record<PortfolioRangeHorizon["label"], string> = {
  month: "Next month",
  three_months: "Next three months",
};

function sign(value: number): string {
  return value > 0 ? "+" : value < 0 ? "−" : "";
}

function dollars(value: number): string {
  return `$${Math.abs(value).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
}

export function money(value: number): string {
  return `${sign(value)}${dollars(value)}`;
}

export function percent(value: number): string {
  return `${sign(value)}${Math.abs(value).toFixed(1)}%`;
}

/** The answer in one sentence: what a bad month and a bad quarter would cost. */
export function rangeAnswer(range: PortfolioRange): string | null {
  const month = range.horizons.find((h) => h.label === "month");
  const quarter = range.horizons.find((h) => h.label === "three_months");
  if (!month || !quarter) return null;
  const outcome = (h: PortfolioRangeHorizon) =>
    h.bad_case_change < 0
      ? `lose about ${dollars(h.bad_case_change)} (${Math.abs(h.bad_case_pct).toFixed(1)}%)`
      : `still gain about ${dollars(h.bad_case_change)}`;
  return `In a bad month, the worst 1 in 20, your holdings would ${outcome(month)}. Over three months, a bad case would ${outcome(quarter)}.`;
}

export function budgetAnswer(range: PortfolioRange): string | null {
  if (!range.loss_budget) return null;
  const month = range.horizons.find((h) => h.label === "month")?.budget_reached_share;
  const quarter = range.horizons.find((h) => h.label === "three_months")?.budget_reached_share;
  if (month == null || quarter == null) return null;
  const share = (value: number) => `${(value * 100).toFixed(value > 0 && value < 0.01 ? 1 : 0)}%`;
  return `Your loss budget of ${dollars(range.loss_budget)} was reached at some point in ${share(month)} of one-month replays and ${share(quarter)} of three-month replays.`;
}

export default function PortfolioRangePanel() {
  const [range, setRange] = useState<PortfolioRange | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    apiFetch<PortfolioRange>("/risk/portfolio/range", undefined, 120_000)
      .then((value) => {
        if (!cancelled) setRange(value);
      })
      .catch((reason: unknown) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : "The range could not be worked out.");
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const answer = range ? rangeAnswer(range) : null;
  const budget = range ? budgetAnswer(range) : null;

  return (
    <section className="rounded-lg border border-line bg-panel p-6" aria-labelledby="portfolio-range-title">
      <p className="text-sm font-medium text-muted">From your holdings&apos; own history</p>
      <h2 id="portfolio-range-title" className="mt-1 text-xl font-semibold tracking-tight">
        How much could your holdings move in a month or three?
      </h2>
      <div className="mt-4 space-y-4">
        {error ? (
          <p className="text-sm text-red-500">{error}</p>
        ) : !range ? (
          <p className="text-sm text-muted">Replaying your holdings&apos; history…</p>
        ) : !answer ? (
          <p className="text-sm text-muted">{range.issues.join(" ") || "Not enough shared price history yet."}</p>
        ) : (
          <>
            <p className="max-w-3xl text-base text-foreground">{answer}</p>
            {budget ? <p className="max-w-3xl text-sm text-foreground">{budget}</p> : null}
            <div className="overflow-x-auto">
              <table className="w-full min-w-[30rem] text-sm">
                <thead>
                  <tr className="text-left text-muted">
                    <th className="py-2 pr-4 font-medium" scope="col">
                      <span className="sr-only">Period</span>
                    </th>
                    <th className="py-2 pr-4 font-medium" scope="col">Bad case (1 in 20)</th>
                    <th className="py-2 pr-4 font-medium" scope="col">Middle</th>
                    <th className="py-2 font-medium" scope="col">Good case (1 in 20)</th>
                  </tr>
                </thead>
                <tbody>
                  {range.horizons.map((h) => (
                    <tr key={h.label} className="border-t border-line">
                      <th className="py-2 pr-4 text-left font-medium" scope="row">{HORIZON_NAMES[h.label]}</th>
                      {[
                        [h.bad_case_change, h.bad_case_pct],
                        [h.middle_change, h.middle_pct],
                        [h.good_case_change, h.good_case_pct],
                      ].map(([change, pct], i) => (
                        <td key={i} className={`py-2 pr-4 tabular-nums ${change < 0 ? "text-red-500" : "text-emerald-500"}`}>
                          {money(change)} <span className="text-muted">({percent(pct)})</span>
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {range.excluded.length ? (
              <p className="text-sm text-muted">
                Covers {range.covered_positions} of {range.total_positions} holdings. Left out:{" "}
                {range.excluded.map((item) => `${item.ticker} (${item.reason})`).join(", ")}. Their risk is not
                zero; it is not in these figures.
              </p>
            ) : null}
            <details className="text-sm text-muted">
              <summary className="cursor-pointer">How this is worked out, and how far to trust it</summary>
              <div className="mt-2 max-w-3xl space-y-2">
                <p>
                  Prophet replays your holdings&apos; own daily moves from the last{" "}
                  {range.history_days.toLocaleString("en-US")} trading days
                  {range.history_start ? ` (since ${formatDay(range.history_start)})` : ""}. Each replay draws past days
                  at random, {range.paths.toLocaleString("en-US")} times for each period. On each drawn day, every
                  holding moves as it did that day, so holdings that tend to fall together still do. Today&apos;s
                  amounts are kept, and cash is left out.
                </p>
                <p>
                  Tested on three funds and five large stocks over 22 to 52 years of months: real months fell below the bad-case
                  line 2 to 7% of the time, against the 5% it claims. History cannot show a crash it does not contain,
                  so read the bad case as a usual bad month, not the worst possible one. This is not a forecast.
                </p>
              </div>
            </details>
          </>
        )}
      </div>
    </section>
  );
}
