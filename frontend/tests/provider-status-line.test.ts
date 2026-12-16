import assert from "node:assert/strict";
import test from "node:test";

import { describeModelChecks, describeModelHealth, describeModelWork, failureWords, providerStatusSentence } from "../src/components/ProviderStatusLine";

test("the model work waits for names its error", () => {
  const line = providerStatusSentence({ provider: "nvidia_nim", state: "open", failure_code: "http_503", last_success_at: null, next_probe_at: null });
  assert.equal(line.paused, true);
  assert.match(line.text, /Model routing · NVIDIA NIM · Unavailable \(it returns server errors \(503\)\)/);
  const alternate = providerStatusSentence({
    provider: "nvidia_nim", state: "open", failure_code: "http_503",
    connections: [{ name: "alternate", model: "m", state: "healthy" }],
  });
  assert.equal(alternate.paused, false);
  assert.match(alternate.text, /Other connections can serve eligible work/);
});

test("a saved connection, a passing test, and work success are distinct", () => {
  assert.equal(describeModelHealth({ state: "unobserved" }).label, "Not checked yet");
  // Only a test that read a real document says Ready; a one-line check says Reachable.
  assert.equal(describeModelHealth({ state: "recovering", failure_code: "http_503", last_probe_kind: "real_work" }).label, "Ready");
  assert.equal(describeModelHealth({ state: "recovering", failure_code: "http_503", last_probe_kind: "real_work" }).tone, "positive");
  assert.equal(describeModelHealth({ state: "recovering", last_probe_kind: "reachability" }).label, "Reachable");
  assert.equal(describeModelHealth({ state: "recovering" }).tone, "caution");
  assert.match(
    describeModelHealth({ state: "open", failure_code: "http_403", failure_detail: { kind: "provider_message", message: "Access denied. Please check your network settings." } }).detail ?? "",
    /The service says: "Access denied\. Please check your network settings\."/,
  );
  assert.equal(describeModelHealth({ state: "healthy" }).label, "Available");
  // A wait that has ended is not a passed test: the next request tries it.
  const due = describeModelHealth({ state: "recovering", trial_due: true, failure_code: "http_429" });
  assert.equal(due.label, "Trying again");
  assert.equal(due.tone, "caution");
  assert.match(due.detail ?? "", /rate-limiting.*next request tests it/);
  assert.match(describeModelHealth({ state: "open", failure_code: "http_503", next_probe_at: "2026-12-08T17:30:00Z" }).detail ?? "", /^Tries again /);
  assert.equal(describeModelHealth({ state: "open", failure_code: "http_401", next_probe_at: null }).detail, "Fix it in Settings, then press Test");
  assert.equal(describeModelHealth({ state: "storage_unavailable" }).label, "Health record unavailable");
});

test("every recorded failure code reads as words", () => {
  assert.equal(failureWords("provider_timeout"), "requests time out");
  assert.equal(failureWords("http_429"), "it is rate-limiting requests");
  assert.equal(failureWords("http_402"), "the account has no credit left");
  assert.equal(failureWords("http_401"), "the service could not authenticate this connection");
  assert.equal(failureWords("http_403"), "the service denied access (403)");
  assert.equal(failureWords("network_error"), "it cannot be reached");
  assert.equal(failureWords("something_new"), "it is not responding");
});

test("a responding provider is not reported as paused", () => {
  assert.equal(providerStatusSentence({ provider: "nvidia_nim", state: "healthy" }).paused, false);
});

test("a connection says what it is working on, or what it last answered", () => {
  const at = "2026-12-08T16:00:00Z";
  assert.equal(describeModelWork({ working_on: [{ job: "briefing_refresh", role: "planning", started_at: at }] }), "Working on What matters now");
  assert.equal(
    describeModelWork({ working_on: [{ job: "chat", role: "chat", started_at: at }, { job: "news_intake", started_at: at }] }),
    "Working on a Chat question and 1 more",
  );
  assert.match(describeModelWork({ working_on: [], last_work: { job: "shadow_refresh", at } }) ?? "", /^Last answered Paper trading runs \d/);
  // Calls recorded before jobs were named say only when.
  assert.match(describeModelWork({ last_work: { job: null, at } }) ?? "", /^Last answered \d/);
  assert.equal(describeModelWork({ working_on: [], last_work: null }), undefined);
});

test("a reachable connection whose requests mostly time out says so", () => {
  const slow = describeModelHealth({ state: "healthy", rarely_answers: true, recent_attempt_count: 50, recent_answered_count: 7 });
  assert.equal(slow.label, "Usually times out");
  assert.equal(slow.tone, "caution");
  assert.match(slow.detail ?? "", /Answered 7 of its last 50 requests/);
  assert.equal(describeModelHealth({ state: "healthy", rarely_answers: false, recent_attempt_count: 50, recent_answered_count: 48 }).label, "Available");
});

test("a connection's checked work reads as the share that held up", () => {
  assert.equal(
    describeModelChecks({ relationship_checks: { kept: 1050, rejected: 450 }, quote_checks: { found: 95, missing: 5 } }),
    "This week 95% of its 100 quotes were found word for word in the source; 70% of its 1,500 proposed relationships passed Prophet's checks",
  );
  assert.equal(
    describeModelChecks({ relationship_checks: null, quote_checks: { found: 3, missing: 1 } }),
    "This week 75% of its 4 quotes were found word for word in the source",
  );
  assert.equal(describeModelChecks({ relationship_checks: null, quote_checks: null }), undefined);
  assert.equal(describeModelChecks({ relationship_checks: { kept: 0, rejected: 0 } }), undefined);
});

test("with several models the line counts those taking work and names the last to answer", () => {
  const line = providerStatusSentence({
    provider: "nvidia_nim", state: "healthy",
    connections: [
      { name: "a", model: "example/first-model", state: "open", available: false, last_success_at: "2026-12-14T08:00:00Z" },
      { name: "b", model: "example/second-model", state: "healthy", available: true, last_success_at: "2026-12-14T08:30:00Z" },
      { name: "c", model: "third-model", state: "healthy", available: true, last_success_at: null },
    ],
  });
  assert.equal(line.paused, false);
  assert.match(line.text, /^Models · 2 of 3 taking work · Last answer .+ from second-model$/);
  const none = providerStatusSentence({
    provider: "nvidia_nim", state: "open",
    connections: [
      { name: "a", model: "m1", state: "open", available: false },
      { name: "b", model: "m2", state: "open", available: false },
    ],
  });
  assert.equal(none.paused, true);
  assert.equal(none.text, "Models · 0 of 2 taking work");
});

test("a connection a request is testing now says so, and one that answered never says it has not", () => {
  const soon = new Date(Date.now() + 60_000).toISOString();
  const testing = describeModelHealth({ state: "recovering", failure_code: "http_429", lease_until: soon, last_success_at: "2026-12-16T06:04:35Z" });
  assert.equal(testing.label, "Trying again");
  assert.match(testing.detail ?? "", /^A request is testing it now\. It last failed because /);
  const past = new Date(Date.now() - 60_000).toISOString();
  const checked = describeModelHealth({ state: "recovering", last_probe_kind: "reachability", lease_until: past, last_success_at: "2026-12-16T06:04:35Z" });
  assert.equal(checked.label, "Reachable");
  assert.doesNotMatch(checked.detail ?? "", /not yet done real work/);
  assert.match(checked.detail ?? "", /^The key and address work\. Last answered /);
  assert.equal(describeModelHealth({ state: "recovering", last_probe_kind: "reachability" }).detail, "The key and address work. It has not yet done real work.");
});
