import assert from "node:assert/strict";
import { test } from "node:test";
import { isFinishedPaperRun, shadowCheckpointActivity } from "../src/lib/shadow-checkpoint";

test("terminal paper runs belong to finished history regardless of visibility settings", () => {
  for (const run_status of ["completed", "failed", "skipped", "superseded"]) {
    assert.equal(isFinishedPaperRun({ run_status }), true, run_status);
  }
});

test("open paper accounts and scheduled checkpoints stay in active work", () => {
  for (const run_status of ["manual", "pending", "queued", "running"]) {
    assert.equal(isFinishedPaperRun({ run_status }), false, run_status);
  }
});

test("an older check where no model answered says nothing was decided", () => {
  assert.equal(
    shadowCheckpointActivity({ plan_source: "fallback", plan_issue: "timeout", hold_decisions: 18, no_orders_submitted: true, paper_fills: null } as never),
    "The model ran out of time at this check, so no decision was made and nothing was traded.",
  );
  assert.equal(
    shadowCheckpointActivity({ plan_source: "fallback", plan_issue: null, hold_decisions: null } as never),
    "No model plan was available at this check, so no decision was made and nothing was traded.",
  );
});

test("a checkpoint waiting for a model says so, whatever the last check did", () => {
  const line = shadowCheckpointActivity(
    { plan_source: "provider", hold_decisions: 18, no_orders_submitted: true, paper_fills: 0 } as never,
    { since: "2026-12-08T15:00:00Z", last_attempt_at: "2026-12-08T16:00:00Z", attempts: 3, reason: "provider_wait" },
  );
  assert.match(line, /^Checkpoint waiting for a model since .+ \(3 tries\)\. No model was available at the last try; nothing was traded\.$/);
});

test("a check the model planned says what it kept and traded", () => {
  assert.equal(
    shadowCheckpointActivity({ plan_source: "provider", hold_decisions: 18, no_orders_submitted: true, paper_fills: 0 } as never),
    "Kept 18 positions · no paper orders",
  );
  assert.equal(
    shadowCheckpointActivity({ plan_source: "provider", hold_decisions: 1, no_orders_submitted: false, paper_fills: 2 } as never),
    "Kept 1 position · 2 paper trades",
  );
});
