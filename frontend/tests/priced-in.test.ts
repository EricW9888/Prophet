import assert from "node:assert/strict";
import test from "node:test";

import { channelText, pricedInFigures, pricedInSummary } from "../src/lib/priced-in";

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
