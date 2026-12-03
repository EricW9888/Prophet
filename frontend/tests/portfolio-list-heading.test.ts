import assert from "node:assert/strict";
import test from "node:test";

import { labelText } from "../src/lib/formatting";
import { listHeading } from "../src/components/PortfolioWatchlist";

test("the list's heading says what is in it", () => {
  assert.equal(listHeading(18, 18), "Holdings");
  assert.equal(listHeading(0, 4), "Watchlist");
  assert.equal(listHeading(3, 5), "Holdings and watchlist");
});

test("a tracked setup's machine name reads as words", () => {
  assert.equal(labelText("policy_relief_timing_mismatch"), "Policy relief timing mismatch");
  assert.equal(labelText("XYZ · post_earnings_guidance_miss"), "XYZ · post earnings guidance miss");
  assert.equal(labelText("AI revenue attribution gap"), "AI revenue attribution gap");
});
