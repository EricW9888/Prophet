import assert from "node:assert/strict";
import test from "node:test";

import { activityStatus, activityTrigger, answeredByDetail, answeredByLine, foldSteps, groupRepeats, stepsLine } from "../src/lib/activity-feed";

test("statuses read as words with a tone; unknown codes stay readable", () => {
  assert.deepEqual(activityStatus("ok"), { label: "Done", tone: "positive" });
  assert.deepEqual(activityStatus("retained_source_assessed"), { label: "Checked, not answered yet", tone: "neutral" });
  assert.deepEqual(activityStatus("brand_new_state"), { label: "Brand new state", tone: "neutral" });
  assert.equal(activityStatus("upload_failed").tone, "negative");
});

test("triggers finish the sentence 'Ran because ...'", () => {
  assert.equal(activityTrigger("signal:provider_recovered"), "the AI provider came back");
  assert.equal(activityTrigger("interval"), "on schedule");
  assert.equal(activityTrigger(undefined), null);
});

test("identical events collapse to the latest, with a count and the earliest time", () => {
  const items = [
    { id: "a", timestamp: "2026-11-27T05:29:00Z", kind: "news", summary: "Checked" },
    { id: "b", timestamp: "2026-11-27T05:28:00Z", kind: "evidence", summary: "Waiting" },
    { id: "c", timestamp: "2026-11-27T05:10:00Z", kind: "news", summary: "Checked" },
    { id: "d", timestamp: "2026-11-27T04:50:00Z", kind: "news", summary: "Checked" },
  ];
  const grouped = groupRepeats(items, (item) => `${item.kind}|${item.summary}`);
  assert.deepEqual(grouped.map((g) => [g.item.id, g.count, g.earliest]), [
    ["a", 3, "2026-11-27T04:50:00Z"],
    ["b", 1, "2026-11-27T05:28:00Z"],
  ]);
});

test("results stay one row each; each run of steps folds into one entry with its counts", () => {
  const items = [
    { status: "ok", id: 1 },
    { status: "extraction_pending", id: 2 },
    { status: "extraction_pending", id: 3 },
    { status: "deferred", id: 4 },
    { status: "error", id: 5 },
    { status: "duplicate_recent_research", id: 6 },
  ];
  const runs = foldSteps(items);
  assert.deepEqual(runs.map((run) => run.kind), ["result", "steps", "result", "steps"]);
  const first = runs[1];
  assert.ok(first.kind === "steps");
  assert.deepEqual(first.items.map((item) => item.id), [2, 3, 4]);
  assert.deepEqual(first.counts, [["reading the source", 2], ["waiting", 1]]);
  assert.equal(stepsLine(first.counts), "3 steps: 2 reading the source, 1 waiting");
});

test("failures, warnings and partial results are results, never folded", () => {
  for (const status of ["error", "warning", "partial", "processed_with_errors", "empty_result", "blocked", "answered", "ok"]) {
    assert.equal(foldSteps([{ status }])[0].kind, "result", status);
  }
});

test("a completed housekeeping run is a step named by its job; a flagged one is a result", () => {
  const runs = foldSteps([
    { status: "ok", source: "automation", action_type: "news_capture" },
    { status: "ok", source: "automation", action_type: "entity_hygiene" },
    { status: "extraction_pending", source: "automation", action_type: "question_resolution" },
    { status: "warning", source: "automation", action_type: "news_capture" },
    { status: "ok", source: "automation", action_type: "agent_reflection" },
  ]);
  assert.deepEqual(runs.map((run) => run.kind), ["steps", "result", "result"]);
  const first = runs[0];
  assert.ok(first.kind === "steps");
  assert.deepEqual(first.counts.map(([label]) => label).sort(), ["entity hygiene", "news capture", "reading the source"]);
});

test("a step names the models that did it, and a step no model did names none", () => {
  const one = { answered_by: [{ connection: "connection-2", provider: "openai_compatible", model: "synthetic-large", calls: 2 }] };
  assert.equal(answeredByLine(one), "synthetic-large");
  assert.equal(answeredByDetail(one), "Answered by synthetic-large (2 answers)");
  const two = { answered_by: [
    { connection: "a", provider: "x", model: "synthetic-large", calls: 1 },
    { connection: "b", provider: "y", model: null, calls: 1 },
  ] };
  assert.equal(answeredByLine(two), "synthetic-large and b");
  assert.equal(answeredByDetail(two), "Answered by synthetic-large (1 answer), b (1 answer)");
  const many = { answered_by: ["m1", "m2", "m3"].map((model) => ({ model, calls: 1 })) };
  assert.equal(answeredByLine(many), "m1 and 2 other models");
  // Named the way every other screen names a model: without its vendor prefix.
  assert.equal(answeredByLine({ answered_by: [{ model: "vendor/synthetic-large", calls: 1 }] }), "synthetic-large");
  assert.equal(answeredByLine({}), null);
  assert.equal(answeredByDetail({ answered_by: "not a list" }), null);
});
