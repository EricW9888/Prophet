import assert from "node:assert/strict";
import test from "node:test";

import { automaticLabel, choiceNames, meanwhileLine, shortModel, unavailableReason, type ModelChoice } from "../src/components/ChatModelMenu";

const base: ModelChoice = { key: "x", label: "x", kind: "nvidia_nim", state: "healthy", private_context: true, available: true };

test("a model is named without its vendor prefix; a connection keeps its name", () => {
  assert.equal(shortModel("vendor/large-model"), "large-model");
  assert.equal(shortModel("connection-1 · small:9b"), "connection-1 · small:9b");
});

test("why a model cannot answer now, in the words Settings uses", () => {
  assert.deepEqual(unavailableReason(base), { label: "", detail: "" });
  assert.equal(unavailableReason({ ...base, private_context: false, available: false }).label, "public documents only");
  assert.match(unavailableReason({ ...base, available: false, state: "open", failure_code: "http_429" }).label, /^unavailable \(it is rate-limiting requests\)/);
  assert.equal(unavailableReason({ ...base, available: false, state: "waiting_for_config", configuration_issue: "credential_missing" }).label, "needs an API key");
  // Its wait is over and nothing is checking it: the next request tries it.
  const due = unavailableReason({ ...base, available: false, state: "recovering", failure_code: "network_error", health: { state: "recovering", failure_code: "network_error", trial_due: true } });
  assert.equal(due.label, "trying again");
  assert.match(due.detail, /cannot be reached\. The next request tests it\./);
});

test("a chosen model that cannot answer says why and which model answers instead", () => {
  const down: ModelChoice = { ...base, available: false, state: "recovering", health: { state: "recovering", failure_code: "network_error", trial_due: true } };
  assert.equal(meanwhileLine(down, "vendor/large-model"), "Last failed because it cannot be reached. The next request tests it. large-model answers meanwhile.");
  assert.equal(meanwhileLine(down, null), "Last failed because it cannot be reached. The next request tests it. No model can answer now.");
  assert.equal(meanwhileLine(base, "vendor/large-model"), "");
  assert.equal(meanwhileLine(undefined, "vendor/large-model"), "");
});

test("Automatic names the model it would use, or says none can answer now", () => {
  assert.equal(automaticLabel("vendor/large-model"), "Automatic · large-model");
  assert.equal(automaticLabel(null), "Automatic · no model available now");
});

test("two choices that would read the same are told apart by their place in Settings", () => {
  const names = choiceNames([
    { ...base, key: "a", label: "gemini-4-hydrogen", position: 2 },
    { ...base, key: "b", label: "gemini-4-hydrogen", position: 3 },
    { ...base, key: "c", label: "vendor/large-model", position: 1 },
  ]);
  assert.equal(names.get("a"), "gemini-4-hydrogen · #2 in Settings");
  assert.equal(names.get("b"), "gemini-4-hydrogen · #3 in Settings");
  assert.equal(names.get("c"), "large-model");
});
