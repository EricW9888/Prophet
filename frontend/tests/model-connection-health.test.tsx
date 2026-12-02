import "./helpers/dom.mjs";
import assert from "node:assert/strict";
import test from "node:test";
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import ModelConnections, { newConnection } from "../src/components/ModelConnections";

test("a Settings card shows a pending test and the returned result", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const originalFetch = globalThis.fetch;
  const pending: { url: string; method?: string; finish: (response: Response) => void }[] = [];
  globalThis.fetch = (url, init) => new Promise<Response>((finish) => pending.push({ url: String(url), method: init?.method, finish }));
  const connection = { ...newConnection([]), name: "Test provider", base_url: "https://example.test", model: "m", api_key_set: true };
  const finish = (index: number, response: object) => act(async () => pending[index].finish(Response.json(response)));
  const status = (state: string) => ({
    state: "healthy",
    connections: [{ name: connection.name, model: connection.model, state }],
  });

  try {
    await act(async () => root.render(<ModelConnections value={[connection]} onChange={() => {}}
      settingsSaved localAllowed={false} mainTitle="Main" mainStatus={{ ready: true, label: "Ready" }} mainFields={null} />));
    await finish(0, status("unobserved"));
    assert.match(container.textContent ?? "", /Not checked yet/);
    const button = container.querySelector<HTMLButtonElement>('[aria-label="Test Test provider"]');
    assert.ok(button);
    await act(async () => button.click());
    assert.equal(pending[1].method, "POST");
    assert.match(pending[1].url, /connections\/Test%20provider\/probe$/);
    assert.match(container.textContent ?? "", /Testing connection/);
    await finish(1, { state: "recovering" });
    await finish(2, status("recovering"));
    assert.match(container.textContent ?? "", /Test passed.*Waiting for a new work result/);
    assert.doesNotMatch(container.textContent ?? "", /Testing connection/);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    globalThis.fetch = originalFetch;
  }
});
