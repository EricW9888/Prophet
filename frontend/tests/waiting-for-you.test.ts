import assert from "node:assert/strict";
import test from "node:test";

import type { ReviewQueueItem, ShadowExperiment } from "../src/lib/api";
import { ownerDecisions } from "../src/lib/waiting-for-you";

const item = (id: string, experiment_id: string | null = null) => ({ id, experiment_id }) as unknown as ReviewQueueItem;
const run = (id: string, initiated_by: string) => ({ id, initiated_by }) as unknown as ShadowExperiment;

test("checkpoints of runs Prophet started stay out of Today's list; the owner's own stay in", () => {
  const items = [item("a", "prophet-run"), item("b"), item("c", "owner-run"), item("d"), item("e")];
  const runs = [run("prophet-run", "shadow_investor"), run("owner-run", "user")];
  assert.deepEqual(ownerDecisions(items, runs, 3).map((entry) => entry.id), ["b", "c", "d"]);
});

test("without the experiment list nothing is hidden", () => {
  assert.deepEqual(ownerDecisions([item("a", "x"), item("b")], null, 3).map((entry) => entry.id), ["a", "b"]);
});
