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
  const status = (state: string, last_probe_kind?: string) => ({
    state: "healthy",
    connections: [{ name: connection.name, model: connection.model, state, last_probe_kind }],
  });

  try {
    await act(async () => root.render(<ModelConnections value={[connection]} onChange={() => {}}
      settingsSaved localAllowed={false} />));
    await finish(0, status("unobserved"));
    assert.match(container.textContent ?? "", /Not checked yet/);
    const button = container.querySelector<HTMLButtonElement>('[aria-label="Test Test provider"]');
    assert.ok(button);
    await act(async () => button.click());
    assert.equal(pending[1].method, "POST");
    assert.match(pending[1].url, /connections\/Test%20provider\/probe$/);
    assert.match(container.textContent ?? "", /Testing connection/);
    await finish(1, { state: "recovering" });
    await finish(2, status("recovering", "real_work"));
    assert.match(container.textContent ?? "", /Ready.*Test read a real document.*No work since/);
    assert.doesNotMatch(container.textContent ?? "", /Testing connection/);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    globalThis.fetch = originalFetch;
  }
});

test("a long service message stays on the card's status line and shows in full when opened", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const originalFetch = globalThis.fetch;
  const said = "You exceeded your current quota, please check your plan and billing details. For more information on this error, read the provider's rate-limit page.";
  const connection = { ...newConnection([]), name: "Quota provider", base_url: "https://example.test", model: "m", api_key_set: true };
  globalThis.fetch = async () => Response.json({
    state: "open",
    connections: [{ name: connection.name, model: connection.model, state: "open", failure_code: "rate_limited", failure_detail: { kind: "provider_message", message: said } }],
  });
  try {
    await act(async () => root.render(<ModelConnections value={[connection]} onChange={() => {}} settingsSaved localAllowed={false} />));
    const line = container.querySelector<HTMLElement>('[role="status"]')!;
    assert.ok(line.classList.contains("truncate"), "the reason is clipped to one line");
    assert.match(line.getAttribute("title") ?? "", /You exceeded your current quota/);
    const edit = [...container.querySelectorAll("button")].find((item) => item.textContent === "Edit")!;
    await act(async () => edit.click());
    const body = document.getElementById(edit.getAttribute("aria-controls")!)!;
    assert.match(body.textContent ?? "", /read the provider's rate-limit page/);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    globalThis.fetch = originalFetch;
  }
});

test("an Ollama cloud tag is ready through local Ollama and can switch to Ollama Cloud", async () => {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => Response.json({ state: "healthy", connections: [] });
  const connection = { ...newConnection([]), provider: "ollama" as const, base_url: "http://127.0.0.1:11434", model: "gpt-oss:120b-cloud" };
  const changes: unknown[] = [];
  try {
    await act(async () => root.render(<ModelConnections value={[connection]} onChange={(next) => changes.push(next)} settingsSaved localAllowed />));
    assert.ok(!container.textContent?.includes("needs a hosted connection"), "a cloud tag is not refused");
    const edit = [...container.querySelectorAll("button")].find((item) => item.textContent === "Edit")!;
    await act(async () => edit.click());
    const button = [...container.querySelectorAll("button")].find((item) => item.textContent === "Switch to Ollama Cloud")!;
    assert.ok(button, "the open card offers the switch");
    await act(async () => button.click());
    const [next] = changes.at(-1) as Array<{ provider: string; model: string; base_url: string }>;
    assert.deepEqual([next.provider, next.model, next.base_url], ["ollama_cloud", "gpt-oss:120b", ""]);
  } finally {
    await act(async () => root.unmount());
    container.remove();
    globalThis.fetch = originalFetch;
  }
});
