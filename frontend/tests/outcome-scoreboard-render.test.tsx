import "./helpers/dom.mjs";
import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import OutcomeScoreboard from "../src/components/OutcomeScoreboard";

let root: Root;
let container: HTMLDivElement;
const originalFetch = globalThis.fetch;

const summary = {
  generated_at: "2026-12-09T00:00:00Z",
  market_setups: { counts: { validated: 3, invalidated: 1 }, scored: 4, awaiting: 0, held_rate: 0.75, recent: [] },
  source_claims: {
    counts: { correct: 199, incorrect: 45, pending: 10 },
    scored: 244,
    awaiting: 10,
    overdue: 0,
    correct_rate: 199 / 244,
    forecasts: { counts: { correct: 17, incorrect: 6 }, correct_rate: 17 / 23 },
    recent: [],
  },
  shadow_experiments: { completed: 2, running: 1 },
};

beforeEach(() => {
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  globalThis.fetch = async () => new Response(JSON.stringify(summary), { status: 200, headers: { "Content-Type": "application/json" } });
});

afterEach(async () => {
  await act(async () => { root.unmount(); });
  container.remove();
  globalThis.fetch = originalFetch;
});

test("the source card leads with forecasts and keeps the all-claims rate beside it", async () => {
  await act(async () => { root.render(<OutcomeScoreboard />); });
  for (let attempt = 0; attempt < 20 && !container.textContent?.includes("Source forecasts"); attempt += 1) {
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  }
  const text = container.textContent ?? "";
  assert.match(text, /Source forecasts that proved right74% · 17 of 23 decided/);
  assert.match(text, /All source claims, reported facts included: 82% · 199 of 244 decided\./);
});
