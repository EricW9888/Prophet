import assert from "node:assert/strict";
import test from "node:test";

import { reliabilityDetail, reliabilityLabel } from "../src/lib/source-reliability";

test("a rating from checked claims names how many", () => {
  const profile = { factual_reliability: "very_high", reliability_basis: "outcomes", outcome_claims: 18, outcome_accuracy: 0.9167 };
  assert.equal(reliabilityLabel(profile), "very high, from 18 checked claims");
  assert.match(reliabilityDetail(profile), /^Very high: 92% of 18 claims checked against what happened held up/);
});

test("a rating from reading documents says it is a judgement", () => {
  const profile = { factual_reliability: "high", reliability_basis: "document_review" };
  assert.equal(reliabilityLabel(profile), "high, from reading its documents");
  assert.match(reliabilityDetail(profile), /a judgement, not a record\.$/);
});

test("no rating says so", () => {
  assert.equal(reliabilityLabel(null), "not rated yet");
  assert.equal(reliabilityDetail({ factual_reliability: null }), "Not rated yet.");
});
