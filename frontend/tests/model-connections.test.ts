import assert from "node:assert/strict";
import test from "node:test";

import { movedAroundMain, newConnection, type ModelConnection } from "../src/components/ModelConnections";

const list: ModelConnection[] = [newConnection([]), { ...newConnection([]), name: "connection-2" }];

test("moving across the main provider moves the main provider instead", () => {
  // Main provider first; moving the first connection up puts it above the main provider.
  assert.deepEqual(movedAroundMain(list, 0, 0, -1), { connections: list, mainPosition: 1 });
  // Main provider between the two; moving the first connection down puts it below.
  assert.deepEqual(movedAroundMain(list, 1, 0, 1), { connections: list, mainPosition: 0 });
});

test("moving between two connections swaps them and leaves the main provider", () => {
  const next = movedAroundMain(list, 0, 0, 1);
  assert.equal(next.mainPosition, 0);
  assert.deepEqual(next.connections.map((c) => c.name), ["connection-2", "connection-1"]);
});

test("each kind says what it still needs", async () => {
  const { connectionStatus } = await import("../src/components/ModelConnections");
  const base = newConnection([]);
  assert.deepEqual(connectionStatus({ ...base, provider: "codex_cli" }, false), { ready: true, label: "Ready" });
  assert.equal(connectionStatus({ ...base, provider: "ollama", model: "m" }, false).label, "Local models off");
  assert.equal(connectionStatus({ ...base, provider: "ollama", model: "m" }, true).ready, true);
  assert.equal(connectionStatus({ ...base, provider: "nvidia_nim", base_url: "https://x.test/v1", model: "m" }, false).label, "Needs an API key");
  assert.equal(connectionStatus({ ...base, provider: "nvidia_nim", base_url: "https://x.test/v1", model: "m", api_key_set: true }, false).ready, true);
  assert.equal(connectionStatus({ ...base, enabled: false, provider: "codex_cli" }, true).label, "Off");
});

test("command-line kinds need no key; Gemini needs one like any API", async () => {
  const { connectionStatus } = await import("../src/components/ModelConnections");
  const base = newConnection([]);
  assert.equal(connectionStatus({ ...base, provider: "claude_code" }, false).ready, true);
  assert.equal(connectionStatus({ ...base, provider: "gemini", base_url: "https://g.test/v1", model: "m" }, false).label, "Needs an API key");
});

test("Ollama Cloud uses its hosted endpoint with local models off", async () => {
  const { connectionStatus } = await import("../src/components/ModelConnections");
  const cloud = { ...newConnection([]), provider: "ollama_cloud", model: "hosted-model" } as const;
  assert.equal(connectionStatus(cloud, false).label, "Needs an API key");
  assert.equal(connectionStatus({ ...cloud, api_key_set: true }, false).ready, true);
});
