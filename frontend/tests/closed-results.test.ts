import assert from "node:assert/strict";
import test from "node:test";

import { closedResults } from "../src/lib/closed-results";

test("positions without recorded trades are counted apart, never as zero", () => {
  const result = closedResults([{ realized_pnl: 10 }, { realized_pnl: -5 }, { realized_pnl: null }, { realized_pnl: undefined }]);
  assert.deepEqual(result, { known: 2, unknown: 2, gains: 1, total: 5, gainRate: 50 });
});

test("with no known result there is no rate", () => {
  assert.equal(closedResults([{ realized_pnl: null }]).gainRate, null);
});
