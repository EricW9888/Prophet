import assert from "node:assert/strict";
import test from "node:test";

import { shadowLifecycleLine } from "../src/components/ShadowLifecycleSummary";
import { shadowCheckpointActivity, shadowCheckpointStatus } from "../src/lib/shadow-checkpoint";

const zero = { total: 0, active: 0, queued: 0, running: 0, waiting: 0, due: 0, overdue: 0, completed: 0, failed: 0, superseded: 0, skipped: 0, manual: 0 };

test("names only states that hold runs", () => {
  const line = shadowLifecycleLine({ ...zero, total: 7, active: 5, running: 5, waiting: 5, completed: 2 });
  assert.equal(line.status, "5 active (5 waiting) · 2 completed");
  assert.equal(line.attention, null);
});

test("overdue and failed runs are called out", () => {
  const line = shadowLifecycleLine({ ...zero, active: 2, waiting: 1, overdue: 1, failed: 3 });
  assert.equal(line.status, "2 active (1 waiting)");
  assert.equal(line.attention, "Needs attention: 1 overdue, 3 failed");
});

test("an empty lab says so", () => {
  assert.equal(shadowLifecycleLine(zero).status, "No active experiments");
});

test("a waiting run reports its next checkpoint and recorded holds", () => {
  const next = "2026-08-12T21:00:00Z";
  const run = {
    execution_mode: "autonomous",
    lifecycle_state: "waiting",
    run_status: "running",
    start_point: "2026-08-01T21:00:00Z",
    run_details: {
      progress: { next_checkpoint_at: next },
      latest_checkpoint: { hold_decisions: 3, no_orders_submitted: true, paper_fills: 0 },
    },
  };
  const localTime = new Date(next).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  assert.equal(shadowCheckpointStatus(run), `Next scheduled check ${localTime}`);
  assert.equal(shadowCheckpointActivity(run.run_details.latest_checkpoint), "3 hold decisions · No paper orders submitted · 0 paper fills");
  assert.equal(shadowCheckpointStatus({ ...run, lifecycle_state: "due" }), "Checkpoint is due");
});

test("missing checkpoint receipt leaves the activity line empty", () => {
  assert.equal(shadowCheckpointActivity(undefined), "");
  assert.equal(shadowCheckpointActivity({ paper_fills: 0 }), "0 paper fills");
});
