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

test("a model server on this computer is local: no key, and Allow local models applies", async () => {
  const { connectionStatus, isLoopbackUrl } = await import("../src/components/ModelConnections");
  const local = { ...newConnection([]), base_url: "http://127.0.0.1:8080/v1", model: "qwen4-35b-a3b" };
  assert.deepEqual(connectionStatus(local, true), { ready: true, label: "Ready" });
  assert.equal(connectionStatus(local, false).label, "Local models off");
  const hosted = { ...local, base_url: "https://api.example.com/v1" };
  assert.equal(connectionStatus(hosted, true).label, "Needs an API key");
  for (const url of ["http://localhost:1234/v1", "http://[::1]:8000/v1", "http://127.9.9.9/v1"]) assert.equal(isLoopbackUrl(url), true, url);
  for (const url of ["http://192.168.1.20:8080/v1", "http://localhost.example.com/v1", "not a url", ""]) assert.equal(isLoopbackUrl(url), false, url);
});

test("requests at once: found from a hosted provider's answers, fixed for a server on this computer", async () => {
  const { requestsAtOnceHint } = await import("../src/components/ModelConnections");
  const hosted = { ...newConnection([]), provider: "nvidia_nim", base_url: "https://x.test/v1", max_concurrency: 2 } as const;
  assert.match(requestsAtOnceHint(hosted, null), /starts at this many/);
  assert.doesNotMatch(requestsAtOnceHint(hosted, { name: "c", model: "m", requests_at_once: 2 }), /Now/);
  assert.match(requestsAtOnceHint(hosted, { name: "c", model: "m", requests_at_once: 7 }), /Now 7\.$/);
  const local = { ...newConnection([]), provider: "openai_compatible", base_url: "http://127.0.0.1:8080/v1" } as const;
  assert.match(requestsAtOnceHint({ ...local, max_concurrency: 4 }, { name: "c", model: "m", requests_at_once: 4 }), /as many as it was started with\. Prophet sends fewer[^.]*\.$/);
  assert.match(requestsAtOnceHint({ ...local, max_concurrency: 4 }, { name: "c", model: "m", requests_at_once: 2 }), /Now 2\.$/);
});

test("a server Prophet runs says what Prophet is doing with it", async () => {
  const { serverStatusWords } = await import("../src/components/ModelConnections");
  assert.equal(serverStatusWords("running"), "Prophet is running this server.");
  assert.match(serverStatusWords("gave_up") ?? "", /stopped starting it/);
  assert.match(serverStatusWords("external") ?? "", /does not stop it/);
  assert.equal(serverStatusWords(null), null);
});
