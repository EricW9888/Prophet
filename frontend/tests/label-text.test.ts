import assert from "node:assert/strict";
import test from "node:test";

import { labelText, sentence } from "../src/lib/formatting";

test("labels read in sentence case without lowercasing anything", () => {
  assert.equal(labelText("web_research"), "Web research");
  assert.equal(labelText("TSLA · Tesla, Inc."), "TSLA · Tesla, Inc.");
  assert.equal(labelText("scheduled"), "Scheduled");
  assert.equal(labelText(42), 42);
  assert.equal(labelText(null), null);
});

test("a sentence ending in a company name gets one full stop", () => {
  assert.equal(sentence("Talking with Prophet about ACME · Acme, Inc."), "Talking with Prophet about ACME · Acme, Inc.");
  assert.equal(sentence("Talking with Prophet about Portfolio"), "Talking with Prophet about Portfolio.");
  assert.equal(sentence("Is this ready? "), "Is this ready?");
});
