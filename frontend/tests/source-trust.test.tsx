import "./helpers/dom.mjs";
import assert from "node:assert/strict";
import { test } from "node:test";
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import SourcesWorkspace from "../src/components/SourcesWorkspace";
import type { SourceRecord } from "../src/lib/api";

function assessedSource(id: string, name: string, isTrusted: boolean): SourceRecord {
  return {
    id,
    name,
    source_type: "news",
    is_trusted: isTrusted,
    trust_origin: "learned",
    trust_review_status: "current",
    evidence_count: 1,
    quality_segments: [],
    performance_history: [],
    claim_queue: { total: 0, pending: 0, deferred: 0, assessed: 0 },
    recent_items: [],
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  };
}

test("source rows distinguish an assessment from active trust", async (context) => {
  const sources = [
    assessedSource("assessed", "Synthetic candidate", false),
    assessedSource("trusted", "Synthetic promoted source", true),
  ];
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const fetchBefore = globalThis.fetch;
  context.after(async () => {
    await act(async () => root.unmount());
    container.remove();
    globalThis.fetch = fetchBefore;
  });
  globalThis.fetch = async (input) => {
    const path = new URL(String(input), "http://localhost").pathname;
    if (path.endsWith("/sources")) return Response.json(sources);
    if (path.endsWith("/sources/discoveries")) return Response.json([]);
    throw new Error(`Unexpected request ${path}`);
  };

  await act(async () => root.render(<SourcesWorkspace />));

  const rows = [...container.querySelectorAll("li")];
  const assessed = rows.find((row) => row.textContent?.includes(sources[0].name));
  const trusted = rows.find((row) => row.textContent?.includes(sources[1].name));
  assert.ok(assessed && trusted, "both source records should render");
  assert.match(assessed.textContent ?? "", /assessed by Prophet/);
  assert.doesNotMatch(assessed.textContent ?? "", /trusted by Prophet/);
  assert.match(trusted.textContent ?? "", /trusted by Prophet/);
});
