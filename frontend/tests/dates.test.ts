import assert from "node:assert/strict";
import test from "node:test";

import { formatDay, formatWhen } from "../src/lib/dates";

test("a moment and a day are written the one way Prophet writes them", () => {
  const moment = new Date(2026, 11, 14, 15, 0, 12);
  const expected = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(moment);
  assert.equal(formatWhen(moment), expected);
  assert.equal(formatWhen(moment.toISOString()), expected);
  assert.ok(!formatWhen(moment).includes(":12"), "no seconds");
  assert.equal(formatDay(moment), new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(moment));
});

test("a missing or unreadable date gives the caller's fallback", () => {
  assert.equal(formatWhen(null, "Not yet checked"), "Not yet checked");
  assert.equal(formatWhen("not a date", "Unknown"), "Unknown");
  assert.equal(formatDay(undefined), "");
});
