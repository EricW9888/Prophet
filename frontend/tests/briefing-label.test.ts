import assert from "node:assert/strict";
import test from "node:test";

import { rankedBy } from "../src/lib/briefing-label";

test("the main model is named without its vendor prefix", () => {
  assert.equal(rankedBy({ model: "vendor/large-model", connection: null, provider: "nvidia_nim" }), " by large-model");
});

test("a fallback is marked, and a local one as local", () => {
  assert.equal(rankedBy({ model: "small:9b", connection: "connection-1", provider: "ollama" }), " by small:9b (local fallback)");
  assert.equal(rankedBy({ model: "hosted-model", connection: "connection-2", provider: "gemini" }), " by hosted-model (fallback)");
});

test("nothing is said when the model is unknown (rankings stored before this field)", () => {
  assert.equal(rankedBy({ model: null, connection: null, provider: null }), "");
});
