import assert from "node:assert/strict";
import { test } from "node:test";
import { isFinishedPaperRun } from "../src/lib/shadow-checkpoint";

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
