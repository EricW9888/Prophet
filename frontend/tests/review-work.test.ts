import assert from "node:assert/strict";
import test from "node:test";

import { reviewPagePath, reviewSelectionKey, reviewWork } from "../src/components/ReviewDomainFilters";

test("Review asks for the owner's decisions unless Prophet's own work is chosen", () => {
  assert.equal(reviewWork(null), "owner");
  assert.equal(reviewWork("anything"), "owner");
  assert.equal(reviewWork("prophet"), "prophet");
  assert.match(reviewPagePath("investment"), /acted_on_by=owner/);
  assert.match(reviewPagePath("investment", 20, "prophet"), /offset=20&acted_on_by=prophet/);
});

test("switching between the two views keeps the challenge draft", () => {
  assert.equal(reviewSelectionKey("domain=investment&work=prophet&subject_id=x"), "subject_id=x");
});
