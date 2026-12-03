import assert from "node:assert/strict";
import test from "node:test";

import { readableSourceTitle } from "../src/lib/source-title";

test("an SEC feed title reads as the issuer and what the filing is", () => {
  assert.equal(readableSourceTitle("6-K - SK HYNIX INC. (0002120882) (Filer)"), "SK Hynix Inc. · 6-K, report from a foreign issuer");
  assert.equal(readableSourceTitle("8-K - CORNING INC /NY (0000024741) (Filer)"), "Corning Inc /NY · 8-K, current report");
  assert.equal(readableSourceTitle("10-Q - EXAMPLE CORP (0000000001) (Filer)"), "Example Corp · 10-Q, quarterly report");
  assert.equal(readableSourceTitle("N-PX - SOME FUND TRUST (0000000002) (Filer)"), "Some Fund Trust · N-PX filing");
});

test("other titles pass through unchanged", () => {
  assert.equal(readableSourceTitle("Company raises guidance"), "Company raises guidance");
  assert.equal(readableSourceTitle(null), null);
});
