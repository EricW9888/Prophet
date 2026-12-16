import assert from "node:assert/strict";
import test from "node:test";

import { modelName, producedByName } from "../src/lib/produced-by";

test("a model is named without its vendor prefix", () => {
  assert.equal(modelName("vendor/large-model"), "large-model");
  assert.equal(modelName("small:9b"), "small:9b");
  assert.equal(modelName(null), "");
});

test("a result names the model that produced it, or the person who set it", () => {
  assert.equal(producedByName({ model: "vendor/large-model", connection: "connection-1", provider: "nvidia_nim", model_call_id: "x" }), "large-model");
  assert.equal(producedByName({ person: true }), "you");
  assert.equal(producedByName({ model: null }), "");
  assert.equal(producedByName(null), "");
});
