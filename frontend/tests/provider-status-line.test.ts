import assert from "node:assert/strict";
import test from "node:test";

import { describeModelHealth, failureWords, providerStatusSentence } from "../src/components/ProviderStatusLine";

test("the main model's error is distinct from eligible fallback work", () => {
  const line = providerStatusSentence({ provider: "nvidia_nim", state: "open", failure_code: "http_503", last_success_at: null, next_probe_at: null });
  assert.equal(line.paused, true);
  assert.match(line.text, /Main connection · NVIDIA NIM · Unavailable \(it returns server errors \(503\)\)/);
  const alternate = providerStatusSentence({
    provider: "nvidia_nim", state: "open", failure_code: "http_503",
    connections: [{ name: "alternate", model: "m", state: "healthy" }],
  });
  assert.equal(alternate.paused, false);
  assert.match(alternate.text, /Other connections can serve eligible work/);
});

test("a saved connection, a passing test, and work success are distinct", () => {
  assert.equal(describeModelHealth({ state: "unobserved" }).label, "Not checked yet");
  assert.equal(describeModelHealth({ state: "recovering", failure_code: "http_503" }).label, "Ready");
  assert.equal(describeModelHealth({ state: "recovering", failure_code: "http_503" }).tone, "positive");
  assert.match(
    describeModelHealth({ state: "open", failure_code: "http_403", failure_detail: { kind: "provider_message", message: "Access denied. Please check your network settings." } }).detail ?? "",
    /The service says: "Access denied\. Please check your network settings\."/,
  );
  assert.equal(describeModelHealth({ state: "healthy" }).label, "Available");
  assert.equal(describeModelHealth({ state: "storage_unavailable" }).label, "Health record unavailable");
});

test("every recorded failure code reads as words", () => {
  assert.equal(failureWords("provider_timeout"), "requests time out");
  assert.equal(failureWords("http_429"), "it is rate-limiting requests");
  assert.equal(failureWords("http_401"), "the service could not authenticate this connection");
  assert.equal(failureWords("http_403"), "the service denied access (403)");
  assert.equal(failureWords("network_error"), "it cannot be reached");
  assert.equal(failureWords("something_new"), "it is not responding");
});

test("a responding provider is not reported as paused", () => {
  assert.equal(providerStatusSentence({ provider: "nvidia_nim", state: "healthy" }).paused, false);
});
