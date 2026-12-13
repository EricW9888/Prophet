import "./helpers/dom.mjs";
import assert from "node:assert/strict";
import {test} from "node:test";
import React, {act} from "react";
import {createRoot} from "react-dom/client";
import ProviderWorkSummary from "../src/components/ProviderWorkSummary";

test("model diagnostics describe time limits without turning them into work results", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await act(async () => {
      root.render(<ProviderWorkSummary health={{
        provider: "nvidia_nim", state: "healthy", caller_timeout_count: 2,
        last_caller_timeout_seconds: 8, last_caller_timeout_at: "2026-01-02T21:00:00Z",
      }} />);
    });
    assert.equal(container.querySelector("summary")?.textContent, "Connection diagnostics");
    assert.match(container.textContent!, /2 requests reached their own time limit/);
    assert.match(container.textContent!, /8s request limit/);
    assert.doesNotMatch(container.textContent!, /Work completed|Provider:/);
  } finally {
    await act(async () => root.unmount());
    container.remove();
  }
});
