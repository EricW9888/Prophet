import { readableMachineText } from "@/lib/formatting";
import { readableSourceTitle } from "@/lib/source-title";
import { isRecordId } from "@/lib/workflows";
import { modelName } from "@/lib/produced-by";
import type { AgentActionLogItem } from "@/lib/api";

export type Tone = "positive" | "caution" | "negative" | "neutral";

const STATUS_WORDS: Record<string, [string, Tone]> = {
  ok: ["Done", "positive"],
  deferred: ["Waiting", "caution"],
  pending: ["Pending", "neutral"],
  partial: ["Partly done", "caution"],
  processed_with_errors: ["Partly done", "caution"],
  warning: ["Needs a look", "caution"],
  error: ["Failed", "negative"],
  blocked: ["Blocked", "caution"],
  rejected: ["Rejected", "caution"],
  skipped: ["Skipped", "neutral"],
  empty_result: ["No usable result", "caution"],
  no_new_knowledge: ["Nothing new", "neutral"],
  no_new_evidence: ["Nothing new", "neutral"],
  retained_source_assessed: ["Checked, not answered yet", "neutral"],
  duplicate_recent_research: ["Already researched recently", "neutral"],
  research_provider_limit_exceeded: ["Search limit reached", "caution"],
  extraction_pending: ["Reading the source", "neutral"],
  resolution_assessment_deferred: ["Waiting", "caution"],
  resolution_provider_unavailable: ["Waiting for the AI provider", "caution"],
  retry_scheduled: ["Will retry", "caution"],
  answered: ["Answered", "positive"],
};

/** A status code in words, with the tone its colour should carry. */
export function activityStatus(status: string): { label: string; tone: Tone } {
  const known = STATUS_WORDS[status.toLowerCase()];
  if (known) return { label: known[0], tone: known[1] };
  const label = readableMachineText(status);
  return { label: label.charAt(0).toUpperCase() + label.slice(1), tone: /error|fail/.test(status) ? "negative" : "neutral" };
}

const RESEARCH_RESULTS: Record<string, { label: string; summary: string; tone: Tone }> = {
  knowledge_promoted: { label: "Knowledge added", summary: "Prophet added information from the saved source to Knowledge.", tone: "positive" },
  enriched: { label: "Source read", summary: "Prophet processed the saved source.", tone: "positive" },
  fetched: { label: "Source saved", summary: "Prophet captured the source for inspection.", tone: "neutral" },
  answered: { label: "Question answered", summary: "Prophet recorded an answer for the research question.", tone: "positive" },
  partial_answer: { label: "Partial answer", summary: "Prophet answered part of the research question and left the rest open.", tone: "caution" },
  insufficient_evidence: { label: "Question still open", summary: "The evidence was insufficient to answer the research question.", tone: "neutral" },
  question_still_open: { label: "Question still open", summary: "The research question remains open after this attempt.", tone: "neutral" },
  unbound_source_answer: { label: "Question still open", summary: "Prophet could not tie an answer to a retained source.", tone: "neutral" },
  deferred: { label: "Waiting", summary: "Prophet deferred further processing.", tone: "caution" },
  duplicate_recent_research: { label: "Already checked", summary: "Prophet found an earlier record for this research.", tone: "neutral" },
  rejected_irrelevant: { label: "Source irrelevant", summary: "Prophet recorded that the source did not answer the research question.", tone: "neutral" },
  rejected: { label: "Source rejected", summary: "Prophet rejected the source for this research.", tone: "caution" },
  quarantined_uncertain: { label: "Source needs review", summary: "Prophet held the source for review because its relevance was uncertain.", tone: "caution" },
  empty_result: { label: "No usable result", summary: "The research attempt produced no usable source content.", tone: "caution" },
  no_result: { label: "No sources found", summary: "The search returned no sources.", tone: "neutral" },
};

function textField(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

export function researchActivity(item: Pick<AgentActionLogItem, "subject_name" | "metadata" | "status">) {
  const metadata = item.metadata ?? {};
  const evidence = textField(metadata.evidence_id);
  const earlierEvidence = textField(metadata.duplicate_evidence_id);
  const evidenceId = isRecordId(evidence) ? evidence : isRecordId(earlierEvidence) ? earlierEvidence : null;
  const outcome = textField(metadata.outcome);
  const title = readableSourceTitle(textField(metadata.page_title) ?? textField(metadata.search_title))
    ?? textField(item.subject_name) ?? textField(metadata.subject_name) ?? textField(metadata.ticker)
    ?? "Source research";
  // Prefer the specific review or rejection when the ingestion record only says "rejected".
  const result = outcome === "rejected" ? RESEARCH_RESULTS[item.status] ?? RESEARCH_RESULTS.rejected
    : (outcome && RESEARCH_RESULTS[outcome]) || RESEARCH_RESULTS[item.status];
  return {
    title,
    status: result ?? activityStatus(item.status),
    summary: result?.summary ?? (evidenceId ? "A source record is available for this research." : null),
    evidenceId,
    evidenceLabel: evidenceId === earlierEvidence ? "Open earlier evidence" : "Open evidence",
  };
}

const TRIGGER_WORDS: Record<string, string> = {
  interval: "on schedule",
  manual: "you asked",
  provider_recovered: "the AI provider came back",
  evidence_ready: "evidence was ready to process",
  evidence_arrived: "new evidence arrived",
  evidence_backlog: "evidence was waiting",
  subject_refresh_ready: "a company's new evidence was ready",
  question_actionable: "a research question became ready",
  research_loop: "a research question was queued",
  chat_auto_research_gap: "a Chat question needed more evidence",
  market_setup_assessment_followup: "a market idea needed a follow-up",
  source_claim_assessment_followup: "a source claim needed a follow-up",
};

/** Why a job ran, as the end of the sentence "Ran because …". */
export function activityTrigger(trigger: unknown, researchTrigger?: unknown): string | null {
  if (typeof trigger !== "string" || !trigger) {
    return typeof researchTrigger === "string" ? TRIGGER_WORDS[researchTrigger] ?? null : null;
  }
  const key = trigger.startsWith("signal:") ? trigger.slice(7) : trigger;
  return TRIGGER_WORDS[key] ?? readableMachineText(key);
}

export type Repeated<T> = { item: T; count: number; earliest: string };

/**
 * Identical events (same kind, status and summary) within one list become one
 * entry at the latest time, with how many times it happened and since when.
 * Items arrive newest first.
 */
export function groupRepeats<T extends { timestamp: string }>(items: T[], key: (item: T) => string): Repeated<T>[] {
  const groups = new Map<string, Repeated<T>>();
  for (const item of items) {
    const k = key(item);
    const existing = groups.get(k);
    if (existing) {
      existing.count += 1;
      existing.earliest = item.timestamp;
    } else {
      groups.set(k, { item, count: 1, earliest: item.timestamp });
    }
  }
  return Array.from(groups.values());
}

/**
 * Statuses that are a step on the way, not a result: the work is reading,
 * waiting, skipping a repeat, or found nothing new. Activity folds runs of them
 * into one line so results lead (2026-12-03: 138 rows in about 25 minutes,
 * most of them "reading the source", buried the questions answered and the
 * warnings).
 */
const STEP_STATUSES = new Set([
  "deferred",
  "pending",
  "skipped",
  "no_new_knowledge",
  "no_new_evidence",
  "retained_source_assessed",
  "duplicate_recent_research",
  "extraction_pending",
  "resolution_assessment_deferred",
  "resolution_provider_unavailable",
  "retry_scheduled",
  "extraction_unavailable",
]);

/**
 * Automation jobs that keep intake and data current rather than produce a
 * finding. A completed run of one is a step; a failed or flagged run is a
 * result like any other.
 */
const HOUSEKEEPING_JOBS = new Set([
  "news_capture",
  "news_intake",
  "evidence_processing",
  "evidence_subject_refresh",
  "listing_directory",
  "integrity_audit",
  "media_cleanup",
  "theme_hygiene",
  "entity_hygiene",
  "fundamental_freshness",
  "gmail_sync",
]);

type StepInput = { status: string; source?: string | null; action_type?: string | null };

function isHousekeeping(item: StepInput): boolean {
  return item.source === "automation" && item.status.toLowerCase() === "ok" && HOUSEKEEPING_JOBS.has(item.action_type ?? "");
}

export function isStep(item: string | StepInput): boolean {
  const entry = typeof item === "string" ? { status: item } : item;
  return STEP_STATUSES.has(entry.status.toLowerCase()) || isHousekeeping(entry);
}

/** What a folded step is counted as: its job for housekeeping, else its status. */
function stepLabel(item: StepInput): string {
  if (isHousekeeping(item)) return readableMachineText(item.action_type ?? "").toLowerCase();
  return activityStatus(item.status).label.toLowerCase();
}

export type FeedRun<T> = { kind: "result"; item: T } | { kind: "steps"; items: T[]; counts: Array<[string, number]> };

/**
 * Results stay one row each; each run of consecutive steps becomes one entry
 * with how many of each kind it holds, most common first. Order is kept.
 */
export function foldSteps<T extends StepInput>(items: T[], weight: (item: T) => number = () => 1): FeedRun<T>[] {
  const runs: FeedRun<T>[] = [];
  for (const item of items) {
    if (!isStep(item)) {
      runs.push({ kind: "result", item });
      continue;
    }
    const last = runs[runs.length - 1];
    if (last && last.kind === "steps") last.items.push(item);
    else runs.push({ kind: "steps", items: [item], counts: [] });
  }
  for (const run of runs) {
    if (run.kind !== "steps") continue;
    const counts = new Map<string, number>();
    for (const item of run.items) {
      const label = stepLabel(item);
      counts.set(label, (counts.get(label) ?? 0) + weight(item));
    }
    run.counts = Array.from(counts.entries()).sort((a, b) => b[1] - a[1]);
  }
  return runs;
}

/** "23 steps: 14 reading the source, 6 waiting, 3 already researched recently" */
export function stepsLine(counts: Array<[string, number]>): string {
  const total = counts.reduce((sum, [, n]) => sum + n, 0);
  return `${total} step${total === 1 ? "" : "s"}: ${counts.map(([label, n]) => `${n} ${label}`).join(", ")}`;
}

type Answer = { connection?: string | null; provider?: string | null; model?: string | null; calls?: number };

function answers(metadata: Record<string, unknown> | undefined): Answer[] {
  const value = metadata?.answered_by;
  return Array.isArray(value) ? value.filter((item): item is Answer => typeof item === "object" && item !== null) : [];
}

const answerName = (answer: Answer) => modelName(answer.model) || answer.connection || answer.provider || "an unnamed model";

/** Who did a step: the models that answered for it ("qwen4-35b-a3b"), or
 * null when no model was asked. */
export function answeredByLine(metadata: Record<string, unknown> | undefined): string | null {
  const names = [...new Set(answers(metadata).map(answerName))];
  if (names.length === 0) return null;
  return names.length <= 2 ? names.join(" and ") : `${names[0]} and ${names.length - 1} other models`;
}

/** The same, with how many answers each gave: "Answered by qwen4-35b-a3b (2 answers)". */
export function answeredByDetail(metadata: Record<string, unknown> | undefined): string | null {
  const parts = answers(metadata).map((answer) => {
    const calls = Number(answer.calls ?? 0);
    return calls > 0 ? `${answerName(answer)} (${calls} ${calls === 1 ? "answer" : "answers"})` : answerName(answer);
  });
  return parts.length ? `Answered by ${parts.join(", ")}` : null;
}
