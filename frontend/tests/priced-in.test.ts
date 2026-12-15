import assert from "node:assert/strict";
import test from "node:test";

import { channelText, judgementLabel, judgementOutcomeText, pricedInFigures, pricedInSummary } from "../src/lib/priced-in";

test("groups tickers by judgement in one line", () => {
  const entry = (ticker: string, assessment: string) => ({ ticker, assessment, reasoning: "" });
  assert.equal(
    pricedInSummary([entry("AAA", "partially_priced"), entry("BBB", "cannot_tell"), entry("CCC", "cannot_tell"), entry("DDD", "cannot_tell")]),
    "Partly priced in for AAA; can't tell from prices for BBB, CCC and DDD.",
  );
});

test("gives the measured move, the close it starts from, and the usual difference", () => {
  assert.equal(
    pricedInFigures({
      ticker: "AAA",
      assessment: "partially_priced",
      reasoning: "",
      benchmark: "IDX",
      stock_return: -0.031,
      benchmark_return: 0.004,
      measured_from: "2026-12-11T21:00:00+00:00",
      typical_excess: 0.02,
    }),
    "AAA −3.1% against IDX +0.4% since the Dec 11 close; it usually differs from IDX by 2.0% over as many days.",
  );
  assert.equal(pricedInFigures({ ticker: "AAA", assessment: "cannot_tell", reasoning: "" }), "AAA: no measured move.");
});

test("describes a channel in plain words and marks the dominant one", () => {
  assert.equal(
    channelText({
      name: "Demand",
      direction: "negative",
      magnitude: "high",
      order: "second",
      time_horizon: "multi_month",
      reasoning: "",
      dominant: true,
    }),
    "Demand (dominant): lowers value · large · second-order · over months",
  );
});

test("says how a judgement turned out, against the usual range", () => {
  const base = { ticker: "AAA", reasoning: "", assessed_at: "2026-12-01T00:00:00Z", benchmark: "IDX" };
  assert.equal(
    judgementOutcomeText({ ...base, assessment: "not_priced", outcome_status: "validated", outcome_excess: 0.081, outcome_typical_excess: 0.052 }),
    "Held: +8.1% against IDX over the next 20 closes, beyond its usual 5.2%.",
  );
  assert.equal(
    judgementOutcomeText({ ...base, assessment: "fully_priced", outcome_status: "validated", outcome_excess: -0.01, outcome_typical_excess: 0.052 }),
    "Held: −1.0% against IDX over the next 20 closes, inside its usual 5.2%.",
  );
  assert.equal(judgementOutcomeText({ ...base, assessment: "partially_priced" }), "Checked 20 closes after the judgement.");
  assert.equal(judgementOutcomeText({ ...base, assessment: "cannot_tell" }), "Not a call, so not checked.");
  assert.equal(judgementLabel("partially_priced"), "Partly priced in");
});
