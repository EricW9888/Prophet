import assert from "node:assert/strict";
import test from "node:test";

import type { TimelineItem } from "../src/lib/api";
import { groupIntoStories } from "../src/lib/feed-stories";

function item(id: string, evidence: string | null, subject = "Synthetic Co"): TimelineItem {
  return {
    id, item_type: "fact", text: `Synthetic statement ${id}`, tier: "hard_fact", signal_score: 1,
    subject_name: subject,
    sources: evidence ? [{ raw_evidence_id: evidence, source_id: "s", source_name: "synthetic.test", source_type: "news", title: `Document ${evidence}`, created_at: "2026-12-01T00:00:00Z" }] : [],
    display_time: "2026-12-01T00:00:00Z", display_time_label: "published", temporal_status: "current", temporal_explanation: "", created_at: "2026-12-01T00:00:00Z",
  } as unknown as TimelineItem;
}

test("items from one document form one story, placed where its first item ranked", () => {
  const stories = groupIntoStories([item("1", "A"), item("2", "B"), item("3", "A", "Other Co"), item("4", "A")]);
  assert.deepEqual(stories.map((s) => s.key), ["evidence:A", "evidence:B"]);
  assert.deepEqual(stories[0].items.map((i) => i.id), ["1", "3", "4"]);
  assert.equal(stories[0].title, "Document A");
  assert.deepEqual(stories[0].subjects, ["Synthetic Co", "Other Co"]);
});

test("an item without a source document stands alone", () => {
  const stories = groupIntoStories([item("1", null), item("2", null)]);
  assert.equal(stories.length, 2);
});

function reported(id: string, evidence: string, title: string, outlet: string): TimelineItem {
  const base = item(id, evidence);
  return { ...base, sources: [{ ...base.sources![0], title, source_name: outlet }] } as TimelineItem;
}

test("the same headline from several outlets is one story, naming the others", () => {
  const headline = "Synthetic Co counsel contradicted its chief executive in testimony";
  const stories = groupIntoStories([
    reported("1", "A", headline, "first.test"),
    reported("2", "B", `${headline.toUpperCase()}!`, "second.test"),
    reported("3", "C", "A different story about Synthetic Co entirely", "third.test"),
  ]);
  assert.equal(stories.length, 2);
  assert.deepEqual(stories[0].items.map((entry) => entry.id), ["1", "2"]);
  assert.deepEqual(stories[0].alsoReportedBy, ["second.test"]);
});

test("short titles are not merged: they are too generic to be the same story", () => {
  const stories = groupIntoStories([reported("1", "A", "Market update", "x.test"), reported("2", "B", "Market update", "y.test")]);
  assert.equal(stories.length, 2);
});
