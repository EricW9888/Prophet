import assert from "node:assert/strict";
import test from "node:test";
import { automationJobHealth, automationJobOutcome, automationJobPresentation, automationOverallHealth, jobsSummary } from "../src/lib/automation.ts";

const job = (last_status) => ({
  name: "gmail_sync", enabled: true, last_status,
  last_run_at: new Date().toISOString(), detail: "Synthetic status",
});

for (const status of ["warning", "partial", "busy", "waiting_for_config", "deferred", "rejected", "error"]) {
  test(`${status} does not become healthy merely because it has a run time`, () => {
    assert.equal(automationJobHealth([job(status)], "gmail_sync", "Inbox").tone, "warn");
    assert.notEqual(automationJobPresentation(job(status)).tone, "ok");
    assert.doesNotMatch(automationJobPresentation(job(status)).meaning, /Last run completed/);
  });
}

for (const status of ["running", "cancelled", "idle", "skipped", "no_new_evidence", "no_new_knowledge", "unexpected", ""]) {
  test(`${status || "empty status"} does not imply a completed run`, () => {
    assert.notEqual(automationJobOutcome(job(status)), "ok");
    assert.equal(automationJobHealth([job(status)], "gmail_sync", "Inbox").tone, "idle");
    assert.notEqual(automationJobPresentation(job(status)).tone, "ok");
    assert.doesNotMatch(automationJobPresentation(job(status)).meaning, /Last run completed/);
  });
}

test("a run in progress is described as running, whatever its last step reported", () => {
  for (const status of ["ok", "error", "deferred", "no_new_evidence"]) {
    const running = { ...job(status), is_running: true };
    assert.equal(automationJobOutcome(running), "running");
    assert.match(automationJobPresentation(running).meaning, /^Running now/);
    assert.equal(automationJobHealth([running], "gmail_sync", "Inbox").detail, "running");
  }
  assert.equal(automationJobOutcome({ ...job("ok"), is_running: true, enabled: false }), "disabled");
});

test("only a known successful result is healthy", () => {
  assert.equal(automationJobHealth([job("ok")], "gmail_sync", "Inbox").tone, "ok");
});

test("disabled jobs remain disabled even after an earlier success", () => {
  const disabled = { ...job("ok"), enabled: false };
  assert.equal(automationJobOutcome(disabled), "disabled");
  assert.equal(automationJobHealth([disabled], "gmail_sync", "Inbox").tone, "idle");
});


test("overall health distinguishes disabled, unobserved and deferred automation", () => {
  assert.equal(automationOverallHealth(false, []), "Disabled");
  assert.equal(automationOverallHealth(true, []), "Starting");
  assert.equal(automationOverallHealth(true, [job("deferred")]), "Needs review");
  assert.equal(automationOverallHealth(true, [job("no_new_evidence")]), "Operational");
});

test("the jobs summary leads with what needs the reader", () => {
  assert.equal(jobsSummary(30, 0, 0), "All 30 background jobs are working normally.");
  assert.equal(jobsSummary(30, 2, 3), "2 of 30 background jobs need attention. 3 running now.");
  assert.equal(jobsSummary(1, 1, 0), "1 of 1 background job needs attention.");
});
