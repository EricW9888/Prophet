import assert from "node:assert/strict";
import test from "node:test";

import { withoutRecordIds } from "../src/lib/formatting";

const A = "2cd561c2-71bb-4f97-a7f5-8ec1ba9ccb91";
const B = "c43e0a7a-6630-4290-9d2b-1f0e6b3e3a11";

test("cited record identifiers leave model prose readable", () => {
  assert.equal(
    withoutRecordIds(`It yields 14.9% at $6.38 (setup:${A}) and fell 30% in a year (setup:${B}).`),
    "It yields 14.9% at $6.38 and fell 30% in a year.",
  );
  assert.equal(
    withoutRecordIds(`The +8% move (evidence: setup:${A}) shows the first reaction.`),
    "The +8% move shows the first reaction.",
  );
  assert.equal(
    withoutRecordIds(`5,000 job cuts tied to AI (evidence_ref: fundamental:${A}, fundamental:${B}). Next`),
    "5,000 job cuts tied to AI. Next",
  );
  assert.equal(withoutRecordIds(`Guidance tightened, evidence:${A}, by $3M.`), "Guidance tightened, by $3M.");
});

test("prose without record identifiers is unchanged", () => {
  const text = "Ratio : 3 , kept as written (see the Q3 call).";
  assert.equal(withoutRecordIds(text), text);
  assert.equal(withoutRecordIds(null), "");
});
