import assert from "node:assert/strict";
import test from "node:test";

import { trackRecordSentence, type TrackRecord } from "../src/lib/track-record";

const base: TrackRecord = { runs: 35, ahead: 15, mean_gap: 0.0129, median_gap: 0, groups: 16, chance_share: 0.238, verdict: "chance" };

test("an average that chance explains is said plainly", () => {
  assert.equal(
    trackRecordSentence(base),
    "Across 35 finished runs, the paper run beat your portfolio in 15. The average gap is +1.3%, the middle one 0.0%. A gap this size turns up by chance 24% of the time, so these runs have not shown an edge yet.",
  );
});

test("too few start days says so instead of a verdict", () => {
  assert.match(trackRecordSentence({ ...base, groups: 3, chance_share: null, verdict: "too_few" }) ?? "", /Runs from 3 start days are too few to tell an edge from luck; that takes at least 6\.$/);
});

test("a real edge or shortfall is named, with a tiny chance said as under 1%", () => {
  assert.match(trackRecordSentence({ ...base, chance_share: 0.004, verdict: "ahead" }) ?? "", /by chance under 1% of the time: the runs have been ahead by more than luck explains\.$/);
  assert.match(trackRecordSentence({ ...base, mean_gap: -0.02, chance_share: 0.03, verdict: "behind" }) ?? "", /by chance 3% of the time: the runs have trailed/);
});

test("no finished runs gives no sentence", () => {
  assert.equal(trackRecordSentence({ ...base, runs: 0, mean_gap: null, median_gap: null }), null);
});
