import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { AUTOMATION_JOB_COPY, actionLabel } from "../src/lib/job-copy";

test("every job the backend schedules has a plain name and description", () => {
  const source = readFileSync(new URL("../../backend/investos/services/automation.py", import.meta.url), "utf8");
  const scheduled = [...source.matchAll(/_register_job\(\s*"(\w+)"/g)].map((match) => match[1]);
  assert.ok(scheduled.length >= 30);
  assert.deepEqual(scheduled.filter((name) => !AUTOMATION_JOB_COPY[name]), []);
});

test("logged actions are named by the job's plain name, not its identifier", () => {
  assert.equal(actionLabel("investment_object_backfill", "automation"), AUTOMATION_JOB_COPY.investment_object_backfill.label);
  assert.equal(actionLabel("briefing_refresh", "automation"), "What matters now");
  assert.equal(actionLabel("trigger", "watcher"), "Watch alert");
});
