import assert from "node:assert/strict";
import test from "node:test";
import { briefingResearchHref, readResearchEntry, researchHref, researchTurnContext, reviewRecordLink, reviewSubject, reviewResearchHref, reviewResearchQuestion, reviewChallengeHref, selectReviewContext } from "../src/lib/workflows.ts";

const subject = { subject_id: "11111111-1111-4111-8111-111111111111", subject_type: "entity", subject_name: "Synthetic A & B" };
const profile = "22222222-2222-4222-8222-222222222222";
const session = "33333333-3333-4333-8333-333333333333";

test("asking about a briefing carries the exact evidence ID and a short unsent question", () => {
  const story = { title: "Test licensing change", evidence_id: profile };
  const url = briefingResearchHref(story);
  const entry = readResearchEntry(new URL(url, "http://localhost").searchParams);
  assert.equal(entry.hasEntry, true);
  assert.equal(entry.subject, null);
  assert.equal(entry.evidenceId, profile);
  assert.equal(entry.question, "What changed, why does it matter, and what should I check next?");
  assert.equal(url.includes("licensing"), false);
  const fallback = readResearchEntry(new URL(briefingResearchHref({ ...story, evidence_id: null }), "http://localhost").searchParams);
  assert.equal(fallback.evidenceId, null);
  assert.match(fallback.question, /Test licensing change/);
});

test("a briefing's next check opens Chat with an explicit task, the development and attached evidence", () => {
  const story = {
    title: "Two developments",
    evidence_id: profile,
    lead_statement: "Supplier delayed equipment delivery.",
    next_check: "Supplier shipment schedule in its upcoming filing",
  };
  const entry = readResearchEntry(new URL(briefingResearchHref(story), "http://localhost").searchParams);
  assert.equal(entry.evidenceId, profile);
  assert.match(entry.question, /^What changed, why does it matter, and what should I check next\?/);
  assert.match(entry.question, /Development: Supplier delayed equipment delivery/);
  assert.match(entry.question, /Check this lead and explain what it can establish: Supplier shipment schedule/);
  const withoutCheck = readResearchEntry(new URL(briefingResearchHref({ ...story, next_check: null }), "http://localhost").searchParams);
  assert.match(withoutCheck.question, /Supplier delayed equipment delivery/);
  assert.doesNotMatch(withoutCheck.question, /Two developments/);
});

test("a concern travels from its profile into an unsent draft with exact subject identity", () => {
  const question = "What changed? Compare +12% with −3%. [source 1]";
  const entry = readResearchEntry(new URL(researchHref(subject, question), "http://localhost").searchParams);
  assert.deepEqual(entry.subject, subject);
  assert.equal(entry.question, question);
  assert.equal(entry.sessionId, null);
  assert.equal(entry.invalid, false);
  assert.deepEqual(researchTurnContext(entry.sessionId, entry.subject), { subject_id: subject.subject_id, subject_type: "entity" });
});

test("a conversation notice opens its exact session without carrying another subject into the turn", () => {
  const entry = readResearchEntry(new URLSearchParams({ session_id: session, ...subject }));
  assert.equal(entry.sessionId, session);
  assert.equal(entry.subject, null);
  assert.deepEqual(researchTurnContext(session, subject), { session_id: session });
});

test("unknown, incomplete and external-looking identifiers never become a pinned context", () => {
  for (const params of [{ subject_id: "javascript:alert(1)", subject_type: "entity" }, { subject_id: subject.subject_id }, { ...subject, subject_type: "raw_evidence" }, { session_id: "not-a-session" }]) {
    const entry = readResearchEntry(new URLSearchParams(params));
    assert.equal(entry.invalid, true);
    assert.equal(entry.subject, null);
    assert.equal(entry.sessionId, null);
  }
});

test("an ordinary chat and a legacy question link do not invent a subject or session", () => {
  const normal = readResearchEntry(new URLSearchParams());
  assert.equal(normal.hasEntry, false);
  const legacy = readResearchEntry(new URLSearchParams({ q: "Challenge my assumption" }));
  assert.equal(legacy.question, "Challenge my assumption");
  assert.deepEqual(researchTurnContext(legacy.sessionId, legacy.subject), {});
});

test("review navigation uses resolved profile and receipt IDs rather than queue or subject IDs", () => {
  const item = { id: session, item_id: subject.subject_id, item_type: "position", item_label: subject.subject_name, ...subject, profile_id: profile };
  assert.deepEqual(reviewRecordLink(item), { href: `/profile/${profile}`, label: "Open linked research profile" });
  assert.equal(reviewSubject(item).subject_id, subject.subject_id);
  assert.equal(reviewRecordLink({ ...item, profile_id: null }), null);
  assert.deepEqual(reviewRecordLink({ ...item, evidence_id: profile }), { href: `/sources/evidence/${profile}`, label: "Inspect original receipt" });
});

test("unresolved records keep their concern without guessing a profile or treating paper runs as subjects", () => {
  assert.equal(reviewSubject({ item_type: "entity", item_id: subject.subject_id }), null);
  assert.equal(reviewRecordLink({ item_type: "unknown", item_id: subject.subject_id }), null);
  assert.deepEqual(reviewRecordLink({ experiment_id: profile }), { href: `/shadow#experiment-${profile}`, label: "Inspect paper run" });
});

test("a prepared research question retains why now and the requested check", () => {
  const question = reviewResearchQuestion({ item_label: "Synthetic subject", why_now_summary: "Dated evidence contradicts the view", trigger_reason: "older summary", next_action: "Inspect the original filing" });
  assert.match(question, /Dated evidence contradicts the view/);
  assert.match(question, /Inspect the original filing/);
  assert.match(question, /contrary evidence/);
  assert.doesNotMatch(question, /older summary/);
});

test("a Review handoff carries a record ID and leaves the saved concern out of the URL", () => {
  const item = { id: session, item_label: "Synthetic dated conflict" };
  const url = new URL(reviewResearchHref(item), "http://localhost");
  assert.deepEqual([...url.searchParams], [["review_item_id", session]]);
  const entry = readResearchEntry(url.searchParams);
  assert.equal(entry.reviewItemId, session);
  assert.equal(entry.hasEntry, true);
  assert.equal(entry.question, "What should I understand or check about this concern?");
  const challenge = new URL(reviewChallengeHref(item), "http://localhost");
  assert.deepEqual([...challenge.searchParams], [["item_id", session]]);
  assert.equal(challenge.hash, "#manual-challenge");
});

test("a legacy challenge link can still restore its saved draft for an exact profile", () => {
  const item = { id: session, item_id: subject.subject_id, item_type: "entity", ...subject, profile_id: profile, item_label: subject.subject_name, why_now_summary: "Synthetic dated conflict", next_action: "Check original source" };
  const params = new URLSearchParams({ item_id: item.id, ...subject, q: reviewResearchQuestion(item) });
  const profiles = [{ id: profile, ...subject }, { id: session, subject_id: profile, subject_type: "theme", subject_name: "Other subject" }];
  const context = selectReviewContext(profiles, [], params);
  assert.equal(context.subject.subject_id, subject.subject_id);
  assert.equal(context.profile.id, profile);
  assert.match(context.question, /Synthetic dated conflict/);
  assert.match(context.notice, /no longer queued/);
});

test("a missing review never silently selects another subject", () => {
  const context = selectReviewContext([{ id: profile, ...subject }], [], new URLSearchParams({ item_id: session }));
  assert.equal(context.subject, null);
  assert.equal(context.profile, null);
  assert.match(context.notice, /choose a subject to challenge/);
});

test("a live queue item overrides stale subject and question parameters", () => {
  const item = { id: session, ...subject, item_label: subject.subject_name, why_now_summary: "Current evidence", next_action: "Current next check" };
  const context = selectReviewContext([{ id: profile, ...subject }], [item], new URLSearchParams({ item_id: session, subject_id: profile, subject_type: "theme", q: "Old question" }));
  assert.equal(context.subject.subject_id, subject.subject_id);
  assert.match(context.question, /Current evidence/);
  assert.doesNotMatch(context.question, /Old question/);
  assert.equal(context.notice, null);
});
