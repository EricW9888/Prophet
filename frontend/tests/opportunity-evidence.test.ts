import assert from "node:assert/strict";
import test from "node:test";

import { evidenceTitle } from "../src/lib/opportunity-evidence";

test("an evidence item is named by its kind and where it came from", () => {
  assert.equal(evidenceTitle({ kind: "profitability", ref: "fundamental:9e54561c-7a2d", url: "https://www.example.com/news/q3" }, 0), "Profitability · example.com");
  assert.equal(evidenceTitle({ kind: "growth", source_name: "Example Wire" }, 0), "Growth · Example Wire");
  assert.equal(evidenceTitle({ title: "Q3 results", kind: "growth" }, 0), "Q3 results");
});

test("a record id is the last resort", () => {
  assert.equal(evidenceTitle({ ref: "setup:abc" }, 2), "setup:abc");
  assert.equal(evidenceTitle({}, 2), "Evidence 3");
});
