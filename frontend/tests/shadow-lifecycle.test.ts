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

test("a check where no model answered says so instead of counting decisions", () => {
  assert.equal(
    shadowCheckpointActivity({ plan_source: "fallback", plan_issue: "timeout", hold_decisions: 18, no_orders_submitted: true, paper_fills: null } as never),
    "The model ran out of time at the last check, so all 18 positions were kept.",
  );
  assert.equal(
    shadowCheckpointActivity({ plan_source: "fallback", plan_issue: null, hold_decisions: null } as never),
    "No model plan was available at the last check, so nothing was changed.",
  );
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
