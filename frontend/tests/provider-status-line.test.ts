import assert from "node:assert/strict";
import test from "node:test";

import { failureWords, providerStatusSentence } from "../src/components/ProviderStatusLine";

test("a paused provider says why and that work resumes by itself", () => {
  const line = providerStatusSentence({ provider: "nvidia_nim", state: "open", failure_code: "http_503", last_success_at: null, next_probe_at: null });
  assert.equal(line.paused, true);
  assert.match(line.text, /^Analysis is paused: NVIDIA NIM is unavailable \(it returns server errors \(503\)\)\. Waiting work resumes by itself\.$/);
});

test("every recorded failure code reads as words", () => {
  assert.equal(failureWords("provider_timeout"), "requests time out");
  assert.equal(failureWords("http_429"), "it is rate-limiting requests");
  assert.equal(failureWords("http_401"), "the API key was rejected");
  assert.equal(failureWords("network_error"), "it cannot be reached");
  assert.equal(failureWords("something_new"), "it is not responding");
});

test("a responding provider is not reported as paused", () => {
  assert.equal(providerStatusSentence({ provider: "nvidia_nim", state: "healthy" }).paused, false);
});
