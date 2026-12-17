import assert from "node:assert/strict";
import test from "node:test";

import { budgetAnswer, money, percent, rangeAnswer } from "../src/components/PortfolioRangePanel";
import type { PortfolioRange } from "../src/lib/api";

function range(overrides: Partial<PortfolioRange> = {}): PortfolioRange {
  return {
    version: "portfolio-day-resampling-v1",
    status: "ready",
    paths: 10000,
    total_positions: 3,
    covered_positions: 3,
    covered_value: 100000,
    history_days: 1250,
    history_start: "2021-12-17",
    history_end: "2026-12-16",
    loss_budget: null,
    excluded: [],
    issues: [],
    horizons: [
      { label: "month", trading_days: 21, bad_case_pct: -8.43, bad_case_change: -8430, middle_pct: 1.2, middle_change: 1200, good_case_pct: 9.9, good_case_change: 9900, budget_reached_share: null },
      { label: "three_months", trading_days: 63, bad_case_pct: -14.1, bad_case_change: -14100, middle_pct: 3.4, middle_change: 3400, good_case_pct: 21.6, good_case_change: 21600, budget_reached_share: null },
    ],
    ...overrides,
  };
}

test("the answer names what a bad month and a bad quarter would cost", () => {
  assert.equal(
    rangeAnswer(range()),
    "In a bad month, the worst 1 in 20, your holdings would lose about $8,430 (8.4%). Over three months, a bad case would lose about $14,100 (14.1%).",
  );
});

test("a bad case that still gains is said as a gain, not a loss", () => {
  const steady = range();
  steady.horizons[0] = { ...steady.horizons[0], bad_case_pct: 0.5, bad_case_change: 500 };
  assert.match(rangeAnswer(steady) ?? "", /would still gain about \$500\./);
});

test("no range means no answer, so the page shows the reason instead", () => {
  assert.equal(rangeAnswer(range({ status: "insufficient_data", horizons: [] })), null);
});

test("the loss budget is reported as a share of replays", () => {
  const withBudget = range({ loss_budget: 10000 });
  withBudget.horizons[0] = { ...withBudget.horizons[0], budget_reached_share: 0.031 };
  withBudget.horizons[1] = { ...withBudget.horizons[1], budget_reached_share: 0.1842 };
  assert.equal(
    budgetAnswer(withBudget),
    "Your loss budget of $10,000 was reached at some point in 3% of one-month replays and 18% of three-month replays.",
  );
  assert.equal(budgetAnswer(range()), null);
});

test("amounts carry their sign and round to whole dollars", () => {
  assert.equal(money(-8430.4), "−$8,430");
  assert.equal(money(1200), "+$1,200");
  assert.equal(percent(-8.43), "−8.4%");
});
