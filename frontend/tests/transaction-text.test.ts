import assert from "node:assert/strict";
import test from "node:test";

import { splitRatioText } from "../src/lib/transaction-text";

test("a split reads as its ratio, never as a number of shares", () => {
  assert.equal(splitRatioText(8), "8-for-1");
  assert.equal(splitRatioText(1.5), "1.5-for-1");
  assert.equal(splitRatioText(0.1), "1-for-10");
  assert.equal(splitRatioText(0.25), "1-for-4");
  assert.equal(splitRatioText(0), "Split");
});
