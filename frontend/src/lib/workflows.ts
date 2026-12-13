import type { AgentReviewReference, BriefingStory, ProfileListItem, ReviewQueueItem } from "./api";

export type ResearchSubject = { subject_id: string; subject_type: string; subject_name?: string };
const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export const isRecordId = (value: string | null | undefined): value is string => Boolean(value && uuidPattern.test(value));
const subjectTypes = new Set(["entity", "position", "theme", "portfolio"]);

export const activityAlertsHref = "/activity?view=alerts";
export const modelWorkHref = "/activity?view=model-work";

export const portfolioReviewHref = "/verification?domain=portfolio_data";
export const receiptReviewHref = `${portfolioReviewHref}#receipt-identity-review`;

export function riskCaptureReceiptHref(id: string, from?: "history") {
  return `/history/receipt/risk/${encodeURIComponent(id)}${from === "history" ? "?from=history" : ""}`;
}

export function knowledgeRecordHref(nodeType: string, nodeId: string) {
  return `/graph?${new URLSearchParams({ node_type: nodeType, node_id: nodeId })}`;
}

export function researchHref(subject: ResearchSubject | null, question = "", evidenceId?: string | null) {
  const params = new URLSearchParams();
  if (subject) {
    params.set("subject_id", subject.subject_id);
    params.set("subject_type", subject.subject_type);
    if (subject.subject_name) params.set("subject_name", subject.subject_name);
  }
  if (question) params.set("q", question);
  if (isRecordId(evidenceId)) params.set("evidence_id", evidenceId);
  return params.size ? `/chat?${params}` : "/chat";
}

export function briefingResearchHref(story: Pick<BriefingStory, "title" | "evidence_id" | "lead_statement" | "next_check">) {
  const evidenceId = isRecordId(story.evidence_id) ? story.evidence_id : null;
  // The source is attached; the story's own next check is offered as a suggestion.
  const nextCheck = story.next_check?.trim();
  const focus = !evidenceId ? story.lead_statement?.trim() || story.title?.trim() : null;
  const question = nextCheck || (focus ? `What does this mean for my portfolio? "${focus}"` : "");
  return researchHref(null, question, evidenceId);
}

export function readResearchEntry(params: URLSearchParams) {
  const session = params.get("session_id");
  const reviewItemId = params.get("review_item_id");
  const patternRunId = reviewItemId ? null : params.get("pattern_run_id");
  const evidenceId = params.get("evidence_id");
  const id = params.get("subject_id");
  const type = params.get("subject_type");
  const name = params.get("subject_name")?.slice(0, 200);
  const question = params.get("q")?.slice(0, 6000) ?? "";
  const invalid = Boolean((session && !isRecordId(session)) || (!session && (id || type) && !(isRecordId(id) && type && subjectTypes.has(type))));
  return {
    hasEntry: Boolean(session || id || type || question || evidenceId || reviewItemId || patternRunId),
    invalid,
    sessionId: isRecordId(session) ? session : null,
    subject: !session && !invalid && id && type ? { subject_id: id, subject_type: type, subject_name: name } as ResearchSubject : null,
    question,
    evidenceId,
    reviewItemId,
    patternRunId,
  };
}

export function researchTurnContext(sessionId: string | null, subject: ResearchSubject | null) {
  if (sessionId) return { session_id: sessionId };
  return subject ? { subject_id: subject.subject_id, subject_type: subject.subject_type } : {};
}

export function reviewSubject(item: ReviewQueueItem): ResearchSubject | null {
  return isRecordId(item.subject_id) && item.subject_type && subjectTypes.has(item.subject_type)
    ? { subject_id: item.subject_id, subject_type: item.subject_type, subject_name: item.item_label }
    : null;
}

export function reviewRecordLink(item: ReviewQueueItem): { href: string; label: string } | null {
  if (item.item_type === "source_claim_record" && isRecordId(item.evidence_id)) return { href: `/sources/evidence/${item.evidence_id}`, label: "Open source receipt" };
  if (isRecordId(item.evidence_id)) return { href: `/sources/evidence/${item.evidence_id}`, label: "Inspect original receipt" };
  if (item.review_domain === "portfolio_data" && ["position", "reconciliation"].includes(item.item_type)) return { href: "/positions?compare=statement#statement-reconcile", label: "Compare a broker statement" };
  if (isRecordId(item.profile_id)) return { href: `/profile/${item.profile_id}`, label: "Open linked research profile" };
  if (isRecordId(item.experiment_id)) return { href: `/shadow#experiment-${item.experiment_id}`, label: "Inspect paper run" };
  if (item.item_type === "reconciliation") return { href: "/positions", label: "Review portfolio reconciliation" };
  return null;
}

export function reviewResearchQuestion(item: ReviewQueueItem) {
  return `Concern: ${item.item_label}. ${item.why_now_summary || item.trigger_reason}\nNext check: ${item.next_action}`;
}

export function reviewResearchHref(item: Pick<ReviewQueueItem, "id">) {
  return `/chat?${new URLSearchParams({ review_item_id: item.id })}`;
}

export function reviewConcernHref(itemId: string) {
  return `/verification?${new URLSearchParams({ item_id: itemId })}`;
}

/** Where a record attached to a Chat question lives. */
export function attachedRecordHref(reference: Pick<AgentReviewReference, "kind" | "id">) {
  return reference.kind === "pattern" ? `/opportunities/patterns#${reference.id}` : reviewConcernHref(reference.id);
}

export function attachedRecordLabel(reference: Pick<AgentReviewReference, "kind" | "title">) {
  return `${reference.kind === "pattern" ? "Pattern proposal" : "Review concern"} · ${reference.title}`;
}

export function reviewChallengeHref(item: ReviewQueueItem) {
  return `${reviewConcernHref(item.id)}#manual-challenge`;
}

export function selectReviewContext(profiles: ProfileListItem[], queue: ReviewQueueItem[], params: URLSearchParams) {
  const itemId = params.get("item_id");
  const item = queue.find(candidate => candidate.id === itemId);
  const entry = readResearchEntry(params);
  if (item?.review_domain === "portfolio_data") {
    return { subject: null, profile: null, question: null, notice: null };
  }
  const initialSubject = item ? reviewSubject(item) : entry.subject;
  let subject = initialSubject;
  const profile = initialSubject ? profiles.find(candidate => candidate.subject_id === initialSubject.subject_id && candidate.subject_type === initialSubject.subject_type) ?? null : null;
  let notice: string | null = null;
  if ((!item && entry.invalid) || (itemId && !isRecordId(itemId))) {
    return { subject: null, profile: null, question: null, notice: "This review link is invalid. Choose a subject explicitly." };
  }
  if (!item && entry.subject && !profile) subject = null;
  if (itemId && !item) notice = subject && profile
    ? "This concern is no longer queued. Its subject and draft question are retained below; inspect current evidence before running a challenge."
    : "The linked concern is no longer queued. Open another concern or choose a subject to challenge.";
  else if (entry.subject && !subject) notice = "The linked subject is unavailable. Choose a subject explicitly.";
  return {
    subject: subject ?? (profile ? { subject_id: profile.subject_id, subject_type: profile.subject_type, subject_name: profile.subject_name } : null),
    profile,
    question: item ? reviewResearchQuestion(item) : entry.question || null,
    notice,
  };
}
