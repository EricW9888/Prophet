import assert from "node:assert/strict";
import test from "node:test";

import { automaticLabel, shortModel, unavailableReason, type ModelChoice } from "../src/components/ChatModelMenu";

const base: ModelChoice = { key: "x", label: "x", kind: "nvidia_nim", state: "healthy", private_context: true, available: true };

test("a model is named without its vendor prefix; a connection keeps its name", () => {
  assert.equal(shortModel("vendor/large-model"), "large-model");
  assert.equal(shortModel("connection-1 · small:9b"), "connection-1 · small:9b");
});

test("why a model cannot answer now, in a few words", () => {
  assert.equal(unavailableReason(base), "");
  assert.equal(unavailableReason({ ...base, private_context: false, available: false }), "public documents only");
  assert.match(unavailableReason({ ...base, available: false, state: "open", failure_code: "http_429" }), /^it is rate-limiting requests/);
  assert.equal(unavailableReason({ ...base, available: false, state: "waiting_for_config", configuration_issue: "ollama_cloud_model" }), "Cloud tag needs a hosted connection");
  assert.equal(unavailableReason({ ...base, available: false, state: "recovering", failure_code: "http_429" }), "checking availability");
});

test("Automatic names the model it would use, or says none can answer now", () => {
  assert.equal(automaticLabel("vendor/large-model"), "Automatic · large-model");
  assert.equal(automaticLabel(null), "Automatic · no model available now");
});
