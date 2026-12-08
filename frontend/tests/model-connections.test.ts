import assert from "node:assert/strict";
import test from "node:test";

import { newConnection } from "../src/components/ModelConnections";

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

test("an Ollama cloud tag maps to its model ID on Ollama Cloud", async () => {
  const { cloudModelId } = await import("../src/components/ModelConnections");
  assert.equal(cloudModelId("gpt-oss:120b-cloud"), "gpt-oss:120b");
  assert.equal(cloudModelId("deepseek-v4.1-flash:cloud"), "deepseek-v4.1-flash");
});
