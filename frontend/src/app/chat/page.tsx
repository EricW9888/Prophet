"use client";

import { labelText } from "@/lib/formatting";
import { Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useInBrowser, useStoredPreference } from "@/lib/workspace-preference";
import QuantityEvidence from "@/components/QuantityEvidence";
import WorkspaceDivider, { useWorkspacePane } from "@/components/WorkspaceDivider";
import { useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import { Archive, ArchiveRestore, ArrowUp, Check, Maximize2, PanelLeftOpen, Pencil, Square, X } from "lucide-react";
import ChatTurnStatus from "@/components/ChatTurnStatus";
import ActivityIndicator from "@/components/ActivityIndicator";
import WorkspaceState, { WorkspaceRead, WorkspaceSkeleton } from "@/components/WorkspaceState";
import { useChatWorkStatus } from "@/components/WorkStatusProvider";
import { chatActivity, isActiveChatJob as isActiveTurnJob, isMissingChatJob, sameChatJob } from "@/lib/work-status";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

import AppNav from "@/components/AppNav";
import ChatModelMenu from "@/components/ChatModelMenu";
import SwitchTrack from "@/components/SwitchTrack";
import DeferredDisclosure from "@/components/DeferredDisclosure";
import RecordFields from "@/components/RecordFields";
import SourceProvenanceLinks from "@/components/SourceProvenanceLinks";
import ResearchReceipt from "@/components/ResearchReceipt";
import { AttachmentButton, AttachmentDrafts, AttachmentReceipts, transferredFiles, useChatAttachments } from "@/components/ChatAttachments";
import {
  API_BASE,
  ApiError,
  AgentConversationHistory,
  AgentConversationList,
  AgentConversationSummary,
  AgentResearchReceipt,
  AgentReviewReference,
  AgentTurnJob,
  AgentTurn,
  ChatAttachment,
  ActiveWatcher,
  FinishedWatches,
  apiFetch,
  ReasoningTrace,
  ReviewQueueItem,
  SourceEvidenceDetail,
} from "@/lib/api";

import { formatModelUsedLabel, formatUserLabel, readableMachineText, sentence } from "@/lib/formatting";
import { isRecordId, readResearchEntry, researchTurnContext, reviewConcernHref, type ResearchSubject } from "@/lib/workflows";
import { ACTIVE_JOB_STORAGE_KEY, COMPLETED_JOB_NOTICE_KEY, clearActiveJobReference, clearCompletedJobNotice } from "@/lib/job-notifications";
import { useWorkspaceReads } from "@/lib/workspace-reads";
import { ARCHIVED_GROUP, groupConversations } from "@/lib/chat-sidebar";
import ChatActionsMenu from "@/components/ChatActionsMenu";

const MODEL_CHOICE_KEY = "prophet.chat.model";

const ALLOW_ACTIONS_STORAGE_KEY = "prophet:allow-agent-actions";
const RESEARCH_SIDEBAR_WIDTH = 320;
const RESEARCH_VIEWS = ["Chats", "Autonomous", "Watches"] as const;
const ANSWER_TEXT_CLASS = "prose prose-slate max-w-none break-words text-sm leading-7 dark:prose-invert md:text-base prose-headings:mb-2 prose-headings:mt-5 prose-headings:text-current prose-p:my-3 prose-li:my-1 prose-strong:text-current prose-a:text-sky-600 dark:prose-a:text-sky-400";
const ANSWER_COMPONENTS: Components = {
  table: ({ children }) => <div className="overflow-x-auto"><table>{children}</table></div>,
};

type Message = {
  role: "user" | "assistant" | "system";
  content: string;
  createdAt?: string;
  messageKind?: string;
  isArtifact?: boolean;
  meta?: {
    job_id?: string | null;
    process_mode?: string | null;
    attachments?: ChatAttachment[];
    resolution_reason?: string | null;
    stance?: string | null;
    confidence_band?: string | null;
    thesis_summary?: string | null;
    rationale_summary?: string | null;
    research_receipt?: AgentResearchReceipt | null;
    evidence_reference?: AgentTurn["evidence_reference"];
    review_reference?: AgentReviewReference | null;
    source_feedback_influence?: AgentTurn["source_feedback_influence"];
    historical_analogy_lenses?: AgentTurn["historical_analogy_lenses"];
    actions?: AgentTurn["actions"];
    reasoning_run_id?: string | null;
    subagents?: Record<string, string> | null;
  };
};

function stripInternalReasoningBlock(content: string) {
  return content.replace(/\n\n---\n\*\*CHAIN OF THOUGHT\*\*[\s\S]*$/i, "").trim();
}

function formatTimestamp(value?: string | null) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  }).format(date);
}

function formatCountdown(seconds?: number | null) {
  if (seconds == null) return null;
  if (seconds <= 0) return "Due now";
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  if (days > 0) return `${days}d ${hours}h left`;
  if (hours > 0) return `${hours}h ${minutes}m left`;
  return `${Math.max(1, minutes)}m left`;
}

type StructuredReasoningSummary = {
  stance: string | null;
  confidenceBand: string | null;
  thesisSummary: string | null;
  reasoningText: string | null;
  strengthen: string[];
  falsify: string[];
  contradictions: string[];
  gapFlags: string[];
  retrievalLayers: string[];
  researchPlan: {
    objective: string;
    mode: string;
    retrievalQuery: string;
    informationNeeds: string[];
    externalRequired: boolean;
    portfolioRole: string;
    reason: string;
  } | null;
  answerability: {
    status: string;
    reason: string;
    missingInformation: string[];
  } | null;
  corroboration: {
    status: string;
    independentSources: number;
    duplicateCopies: number;
    canPromote: boolean;
    blockedReason: string | null;
    assertions: Array<{
      statement: string;
      status: string;
      evidenceBasis: string;
      sourceCount: number;
      contradictionCount: number;
      contextPathCount: number;
      quantityVerification: Record<string, unknown> | null;
    }>;
    assumptions: Array<{ statement: string; status: string; falsifier: string | null }>;
  } | null;
  alternativeHypotheses: Array<{ hypothesis: string; decisiveTest: string }>;
  independentReview: {
    stance: string;
    summary: string;
    disagrees: boolean;
    answerability: string;
    answerabilityReason: string;
    quantitiesUnverified: boolean;
  } | null;
};

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function asRecordArray(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value)
    ? value.map(asRecord).filter((item): item is Record<string, unknown> => item !== null)
    : [];
}

function summarizeReasoningTrace(trace?: ReasoningTrace): StructuredReasoningSummary {
  const structured = trace?.structured_output_json ?? {};
  const corroboration = asRecord(structured.corroboration);
  const independentReview = asRecord(structured.independent_review);
  const researchPlan = asRecord(structured.research_plan);
  const answerability = asRecord(structured.answerability);
  return {
    stance: typeof structured.stance === "string" ? structured.stance : null,
    confidenceBand:
      typeof structured.confidence_band === "string" ? structured.confidence_band : null,
    thesisSummary:
      typeof structured.thesis_summary === "string" ? structured.thesis_summary : null,
    reasoningText: typeof structured.reasoning === "string" ? structured.reasoning : null,
    strengthen: Array.isArray(structured.what_would_strengthen)
      ? structured.what_would_strengthen.filter((item): item is string => typeof item === "string")
      : [],
    falsify: Array.isArray(structured.what_would_falsify)
      ? structured.what_would_falsify.filter((item): item is string => typeof item === "string")
      : [],
    contradictions: Array.isArray(structured.active_contradictions)
      ? structured.active_contradictions.filter((item): item is string => typeof item === "string")
      : [],
    gapFlags: trace?.evidence_packet?.gap_flags ?? [],
    retrievalLayers: trace?.evidence_packet?.retrieval_layers_used ?? [],
    researchPlan: researchPlan
      ? {
          objective:
            typeof researchPlan.research_objective === "string"
              ? researchPlan.research_objective
              : "",
          mode:
            typeof researchPlan.research_mode === "string"
              ? researchPlan.research_mode
              : "stored_context",
          retrievalQuery:
            typeof researchPlan.retrieval_query === "string"
              ? researchPlan.retrieval_query
              : "",
          informationNeeds: Array.isArray(researchPlan.information_needs)
            ? researchPlan.information_needs.filter(
                (item): item is string => typeof item === "string",
              )
            : [],
          externalRequired: researchPlan.external_research_required === true,
          portfolioRole:
            typeof researchPlan.portfolio_context_role === "string"
              ? researchPlan.portfolio_context_role
              : "not_needed",
          reason: typeof researchPlan.reason === "string" ? researchPlan.reason : "",
        }
      : null,
    answerability: answerability
      ? {
          status:
            typeof answerability.status === "string" ? answerability.status : "unknown",
          reason:
            typeof answerability.reason === "string" ? answerability.reason : "",
          missingInformation: Array.isArray(answerability.missing_information)
            ? answerability.missing_information.filter(
                (item): item is string => typeof item === "string",
              )
            : [],
        }
      : null,
    corroboration: corroboration
      ? {
          status:
            typeof corroboration.status === "string" ? corroboration.status : "unknown",
          independentSources:
            typeof corroboration.independent_supporting_source_count === "number"
              ? corroboration.independent_supporting_source_count
              : 0,
          duplicateCopies:
            typeof corroboration.duplicate_copy_count === "number"
              ? corroboration.duplicate_copy_count
              : 0,
          canPromote: corroboration.can_promote === true,
          blockedReason:
            typeof structured.state_update_blocked_reason === "string"
              ? structured.state_update_blocked_reason
              : null,
          assertions: asRecordArray(corroboration.assertions).map((item) => ({
            statement: typeof item.statement === "string" ? item.statement : "Unlabeled assertion",
            status: typeof item.status === "string" ? item.status : "unknown",
            evidenceBasis:
              typeof item.evidence_basis === "string"
                ? item.evidence_basis
                : "retrieved_source",
            sourceCount:
              typeof item.independent_supporting_source_count === "number"
                ? item.independent_supporting_source_count
                : 0,
            contradictionCount:
              typeof item.independent_contradicting_source_count === "number"
                ? item.independent_contradicting_source_count
                : 0,
            quantityVerification: asRecord(item.quantity_verification),
            contextPathCount: Array.isArray(item.valid_supporting_context_paths)
              ? item.valid_supporting_context_paths.length
              : 0,
          })),
          assumptions: asRecordArray(corroboration.material_assumptions).map((item) => ({
            statement: typeof item.statement === "string" ? item.statement : "Unlabeled assumption",
            status: typeof item.status === "string" ? item.status : "unknown",
            falsifier: typeof item.falsifier === "string" ? item.falsifier : null,
          })),
        }
      : null,
    alternativeHypotheses: asRecordArray(structured.alternative_hypotheses).map((item) => ({
      hypothesis: typeof item.hypothesis === "string" ? item.hypothesis : "Alternative explanation",
      decisiveTest: typeof item.decisive_test === "string" ? item.decisive_test : "",
    })),
    independentReview: independentReview
      ? {
          stance:
            typeof independentReview.candidate_stance === "string"
              ? independentReview.candidate_stance
              : "uncertain",
          summary:
            typeof independentReview.summary === "string" ? independentReview.summary : "",
          quantitiesUnverified: asRecord(independentReview.quantity_grounding)?.verified === false,
          disagrees: independentReview.stance_disagrees === true,
          answerability:
            typeof independentReview.question_answerability === "string"
              ? independentReview.question_answerability
              : "unknown",
          answerabilityReason:
            typeof independentReview.answerability_reason === "string"
              ? independentReview.answerability_reason
              : "",
        }
      : null,
  };
}

function CorroborationPanel({ summary }: { summary: StructuredReasoningSummary }) {
  const assessment = summary.corroboration;
  if (!assessment) return null;
  const tone = assessment.canPromote
    ? "border-emerald-300 bg-emerald-50/60 text-emerald-950 dark:border-emerald-900 dark:bg-emerald-950/20 dark:text-emerald-100"
    : assessment.status === "disputed" || assessment.status === "analyst_disagreement"
      ? "border-rose-300 bg-rose-50/60 text-rose-950 dark:border-rose-900 dark:bg-rose-950/20 dark:text-rose-100"
      : "border-amber-300 bg-amber-50/60 text-amber-950 dark:border-amber-900 dark:bg-amber-950/20 dark:text-amber-100";

  return (
    <div className={`rounded-lg border p-3 ${tone}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs font-medium">Evidence confidence</p>
        <span className="rounded-none border border-current/25 px-2 py-1 text-xs font-medium">
          {labelText(formatUserLabel(assessment.status))}
        </span>
      </div>
      <p className="mt-2 text-sm">
        {assessment.independentSources} independent source{assessment.independentSources === 1 ? "" : "s"}
        {assessment.duplicateCopies > 0
          ? ` · ${assessment.duplicateCopies} copied or repeated item${assessment.duplicateCopies === 1 ? "" : "s"} ignored`
          : ""}
        {assessment.blockedReason ? " · accepted state unchanged" : ""}
      </p>
      {assessment.assertions.length > 0 ? (
        <div className="mt-3 space-y-2">
          {assessment.assertions.slice(0, 5).map((assertion, index) => (
            <div key={`${assertion.statement}-${index}`} className="border-t border-current/15 pt-2 text-sm">
              <div className="flex flex-wrap justify-between gap-2">
                <p className="font-medium">{assertion.statement}</p>
                <span className="text-xs opacity-75">{labelText(["portfolio_ledger", "market_data_calculation"].includes(assertion.evidenceBasis) && !assertion.quantityVerification ? "Numerical check unavailable" : formatUserLabel(assertion.status))}</span>
              </div>
              <p className="mt-1 text-xs opacity-75">
                {assertion.evidenceBasis === "portfolio_ledger"
                  ? `${assertion.contextPathCount} account-data reference${assertion.contextPathCount === 1 ? "" : "s"}`
                  : assertion.evidenceBasis === "market_data_calculation"
                    ? `${assertion.contextPathCount} calculation input reference${assertion.contextPathCount === 1 ? "" : "s"}`
                    : `${assertion.sourceCount} independent support`}
                {` · ${assertion.contradictionCount} contradiction${assertion.contradictionCount === 1 ? "" : "s"}`}
              </p>
              {["portfolio_ledger", "market_data_calculation"].includes(assertion.evidenceBasis) ? <QuantityEvidence check={assertion.quantityVerification} /> : null}
            </div>
          ))}
        </div>
      ) : null}
      {assessment.assumptions.length > 0 ? (
        <div className="mt-3 border-t border-current/15 pt-2">
          <p className="text-xs font-medium">Load-bearing assumptions</p>
          {assessment.assumptions.slice(0, 4).map((assumption, index) => (
            <div key={`${assumption.statement}-${index}`} className="mt-2 text-sm">
              <p>{assumption.statement}</p>
              <p className="mt-1 text-xs opacity-75">
                {formatUserLabel(assumption.status)}
                {assumption.falsifier ? ` · Falsifier: ${assumption.falsifier}` : ""}
              </p>
            </div>
          ))}
        </div>
      ) : null}
      {summary.independentReview ? (
        <div className="mt-3 border-t border-current/15 pt-2 text-sm">
          <p className="text-xs font-medium">
            Independent review · {labelText(formatUserLabel(summary.independentReview.stance))}
            {labelText(summary.independentReview.disagrees ? " · disagrees" : "")}
            {labelText(summary.independentReview.answerability !== "unknown"
              ? ` · ${formatUserLabel(summary.independentReview.answerability)} scope`
              : "")}
          </p>
          {summary.independentReview.summary ? (
            <p className="mt-1 opacity-80">{summary.independentReview.summary}</p>
          ) : null}
          {summary.independentReview.quantitiesUnverified ? <p className="mt-1 font-medium text-amber-300">This review contains unverified numerical claims.</p> : null}
          {summary.independentReview.answerabilityReason ? (
            <p className="mt-1 opacity-80">
              Scope check: {summary.independentReview.answerabilityReason}
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function LiveWatchers() {
  const [watchers, setWatchers] = useState<ActiveWatcher[]>([]);
  const [loadState, setLoadState] = useState<"loading" | "ready" | "error">("loading");
  const [showAll, setShowAll] = useState(false);

  useEffect(() => {
    const load = async () => {
      try {
        const data = await apiFetch<ActiveWatcher[]>("/watcher/active");
        setWatchers(data);
        setLoadState("ready");
      } catch {
        setLoadState("error");
      }
    };
    load();
    const interval = setInterval(load, 10000);
    return () => clearInterval(interval);
  }, []);

  if (watchers.length === 0) return (
    <p className="p-4 text-sm text-muted" role="status">
      {loadState === "loading" ? "Loading watches…" : loadState === "error" ? "Watches are unavailable. Prophet will retry." : "No active watches. When Prophet monitors a condition, it will appear here."}
    </p>
  );
  const visibleWatchers = showAll ? watchers : watchers.slice(0, 12);
  const overdueCount = watchers.filter((watcher) => watcher.is_overdue).length;

  const dismissWatcher = async (watcherId: string) => {
    await apiFetch(`/watcher/${watcherId}/deactivate`, { method: "POST" });
    setWatchers((current) => current.filter((watcher) => watcher.id !== watcherId));
  };

  return (
    <section className="shrink-0 border-b border-line">
      <h2 className="px-4 py-3 text-xs font-medium text-muted">
        <span>
          Live watches <span className="tabular-nums">({watchers.length})</span>
          {overdueCount > 0 ? (
            <span className="ml-2 text-rose-600 dark:text-rose-400">
              {overdueCount} overdue
            </span>
          ) : null}
        </span>
      </h2>
      <div className="space-y-3 px-4 pb-4">
        {visibleWatchers.map((w) => (
          <div key={w.id} className="rounded-lg border border-line bg-panel-muted p-3 text-xs">
            <div className="flex items-center justify-between">
              <Link href={`/watch/${w.id}`} className="font-semibold text-action underline">{w.ticker ? `${w.ticker} watch` : "Open watch"}</Link>
              <div className="flex items-center gap-1.5">
                <span className="text-xs text-slate-400 font-bold">
                  {labelText(w.condition_type.replaceAll("_", " "))}
                </span>
                <button
                  type="button"
                  title="Dismiss watch"
                  aria-label={`Dismiss ${w.ticker ?? "untargeted"} watch`}
                  onClick={() => void dismissWatcher(w.id)}
                  className="grid size-6 place-items-center text-slate-400 hover:text-slate-700 dark:hover:text-slate-200"
                >
                  <X size={13} aria-hidden="true" />
                </button>
              </div>
            </div>
            <p className="mt-1 font-medium">{w.objective}</p>
            {w.adjustment_plan ? (
              <p className="mt-1 line-clamp-2 text-xs text-muted">
                If it fires: {w.adjustment_plan}
              </p>
            ) : null}
            {!w.evaluation_status && !["price_above", "price_below", "deadline", "reminder"].includes(w.condition_type) ? (
              <p className="mt-1 text-xs text-slate-400">
                Monitoring new source-backed evidence
              </p>
            ) : null}
            {w.evaluation_status === "no_match" && w.last_checked_at ? (
              <p className="mt-1 text-xs text-slate-400" title={w.evaluation_detail ?? undefined}>
                Last evidence check {formatTimestamp(w.last_checked_at)} · condition unconfirmed
              </p>
            ) : null}
            {w.evaluation_status === "deferred" ? (
              <p className="mt-1 text-xs text-caution" title={w.evaluation_error ?? undefined}>
                Evidence check deferred · retry scheduled
              </p>
            ) : null}
            {w.deadline && (
              <p className={`mt-1 text-xs font-semibold ${w.is_overdue ? "text-rose-500" : "text-slate-400"}`}>
                {labelText(w.is_overdue ? "Overdue" : formatCountdown(w.countdown_seconds))}
                {labelText(" · ")}
                {labelText(formatTimestamp(w.deadline))}
              </p>
            )}
          </div>
        ))}
        {watchers.length > 12 ? (
          <button
            type="button"
            onClick={() => setShowAll((current) => !current)}
            className="w-full py-1 text-left text-xs font-semibold text-sky-600 hover:text-sky-500 dark:text-sky-400"
          >
            {showAll ? "Show fewer" : `Show ${watchers.length - 12} more`}
          </button>
        ) : null}
      </div>
    </section>
  );
}

function FinishedWatchers() {
  const [open, setOpen] = useState(false);
  const [offset, setOffset] = useState(0);
  const [finished, setFinished] = useState<FinishedWatches | null>(null);
  const { read, status } = useWorkspaceReads<"finishedWatches">();
  const load = useCallback(() => read<FinishedWatches>("finishedWatches", `/watcher/finished?offset=${offset}`, (page) => {
    setFinished((current) => {
      if (!offset || !current) return page;
      const previous = new Set(current.watches.map((watch) => watch.id));
      return {
        ...page,
        watches: [...current.watches, ...page.watches.filter((watch) => !previous.has(watch.id))],
      };
    });
  }), [offset, read]);
  useEffect(() => { if (open) void load(); }, [load, open]);
  const nextOffset = finished?.next_offset;

  return (
    <details className="px-4 py-3 text-sm" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer font-medium">Finished watches</summary>
      {open ? (
        <WorkspaceRead name="finished watches" state={status.finishedWatches} retry={() => void load()}>
          {finished?.watches.length === 0 ? <p className="py-2 text-muted">No finished watches.</p> : null}
          {finished?.watches.length ? (
            <ol className="divide-y divide-line">
              {finished.watches.map((watch) => (
                <li key={watch.id} className="space-y-1 py-2">
                  <Link href={`/watch/${watch.id}`} className="font-semibold text-action underline">{watch.ticker ? `${watch.ticker} watch` : "Open watch"}</Link>
                  <p className="text-xs text-muted">{formatUserLabel(watch.status === "pending" ? "inactive" : watch.status)}{watch.triggered_at ? ` · ${formatTimestamp(watch.triggered_at)}` : ""}</p>
                  <p className="break-words">{watch.objective}</p>
                </li>
              ))}
            </ol>
          ) : null}
          {nextOffset != null ? (
            <button type="button" className="workspace-control" disabled={status.finishedWatches?.pending || nextOffset === offset} onClick={() => setOffset(nextOffset)}>Load earlier watches</button>
          ) : null}
        </WorkspaceRead>
      ) : null}
    </details>
  );
}

function RunningChats({
  jobs,
  onFocus,
  onCancel,
  stoppingJobId,
}: {
  jobs: AgentTurnJob[];
  onFocus: (job: AgentTurnJob) => void;
  onCancel: (jobId: string) => void;
  stoppingJobId?: string | null;
}) {
  if (jobs.length === 0) return null;

  return (
    <div className="shrink-0 border-b border-slate-200 p-4 dark:border-slate-800">
      <p className="mb-3 text-xs font-medium text-muted">
        Active chats ({labelText(jobs.length)})
      </p>
      <div className="space-y-2">
        {jobs.slice(0, 5).map((job) => (
          <div key={job.job_id} className="border border-line bg-background p-3 text-xs">
            <button type="button" onClick={() => onFocus(job)} className="w-full text-left">
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-2 font-medium text-foreground">
                  <ActivityIndicator state={chatActivity(job).state} />{chatActivity(job).label}
                </span>
                <span className="text-xs text-slate-400">{formatTimestamp(job.updated_at)}</span>
              </div>
              <p className="mt-1 line-clamp-2 font-medium text-foreground">{job.request_message}</p>
            </button>
            <button
              type="button"
              onClick={() => onCancel(job.job_id)}
              disabled={Boolean(stoppingJobId)}
              className="mt-2 min-h-8 text-xs text-muted hover:text-negative disabled:opacity-50"
            >
              {stoppingJobId === job.job_id ? "Stopping…" : "Stop response"}
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}

export default function ChatPage() {
  return <Suspense fallback={<><AppNav active="research" /><main className="workspace-frame py-6"><WorkspaceSkeleton label="Opening Research" rows={4} /></main></>}><ChatForEntry /></Suspense>;
}

/** Each new research link opens a fresh workspace, started from that link.
 * Leaving a link (choosing a saved chat clears the URL) keeps the workspace. */
function ChatForEntry() {
  const entryKey = useSearchParams().toString();
  const hasEntry = readResearchEntry(new URLSearchParams(entryKey)).hasEntry;
  const [seenEntryKey, setSeenEntryKey] = useState(entryKey);
  const [generation, setGeneration] = useState(0);
  if (seenEntryKey !== entryKey) {
    setSeenEntryKey(entryKey);
    if (hasEntry) setGeneration((current) => current + 1);
  }
  return <ChatWorkspace key={generation} />;
}

type SavedJob = { job_id: string; session_id?: string | null; request_message?: string | null };

/** A question still running when the page was reloaded, if one was saved. */
function readSavedJob(): SavedJob | null {
  if (typeof window === "undefined") return null;
  try {
    const saved = JSON.parse(window.sessionStorage.getItem(ACTIVE_JOB_STORAGE_KEY) ?? "null") as Partial<SavedJob> | null;
    return saved?.job_id ? (saved as SavedJob) : null;
  } catch {
    return null;
  }
}

function ChatWorkspace() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const entryKey = searchParams.toString();
  const entry = useMemo(() => readResearchEntry(new URLSearchParams(entryKey)), [entryKey]);
  // The workspace starts from its research link, or else from a question saved
  // before a reload. It renders only in the browser (it waits on the URL inside
  // Suspense), so browser storage can be read once here.
  const [savedJob] = useState(() => (entry.hasEntry ? null : readSavedJob()));
  const [pinnedSubject, setPinnedSubject] = useState<ResearchSubject | null>(entry.hasEntry ? entry.subject : null);
  const conversationChosenRef = useRef(entry.hasEntry || Boolean(savedJob));
  const selectionEpochRef = useRef(0);
  const [messages, setMessages] = useState<Message[]>([]);
  const [referenceChoice, setReferenceChoice] = useState<string | null | undefined>(entry.evidenceId ?? undefined);
  const [referencePreview, setReferencePreview] = useState<{ id: string; title?: string | null; error?: string }>();
  const [referenceRetry, setReferenceRetry] = useState(0);
  const [reviewChoice, setReviewChoice] = useState<string | null | undefined>(entry.reviewItemId ?? undefined);
  const [reviewRead, setReviewRead] = useState<{ id: string; reference?: AgentReviewReference; error?: string }>();
  const [reviewRetry, setReviewRetry] = useState(0);
  const [draftMessagesBySession, setDraftMessagesBySession] = useState<Record<string, Message[]>>({});
  const [input, setInput] = useState(entry.hasEntry ? entry.question : "");
  const [isTyping, setIsTyping] = useState(Boolean(savedJob));
  const [conversations, setConversations] = useState<AgentConversationSummary[]>([]);
  const { read: readConversations, status: conversationReads } = useWorkspaceReads<"list">();
  const [autonomousReviews, setAutonomousReviews] = useState<AgentConversationSummary[]>([]);
  const [chatQuery, setChatQuery] = useState("");
  const [researchView, setResearchView] = useState<(typeof RESEARCH_VIEWS)[number]>("Chats");
  const [openReport, setOpenReport] = useState<AgentConversationSummary | null>(null);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(entry.hasEntry ? entry.sessionId : savedJob?.session_id ?? null);
  // The model chosen for Chat sticks for new chats, as Claude's picker does;
  // a per-browser convenience, so storage failures fall back to Automatic.
  const [modelChoice, setModelChoice] = useState<string | null>(() => {
    try { return window.localStorage.getItem(MODEL_CHOICE_KEY); } catch { return null; }
  });
  const chooseModel = useCallback((next: string | null) => {
    setModelChoice(next);
    try {
      if (next) window.localStorage.setItem(MODEL_CHOICE_KEY, next);
      else window.localStorage.removeItem(MODEL_CHOICE_KEY);
    } catch {
      // Not remembered; this chat still uses it.
    }
  }, []);
  const [selectedSubjectName, setSelectedSubjectName] = useState(entry.hasEntry ? entry.subject?.subject_name ?? "Portfolio" : "Portfolio");
  const [error, setError] = useState<string | null>(entry.hasEntry && entry.invalid ? "This research link has an invalid subject or conversation. Choose a chat or describe the subject before sending." : null);
  const fileInputs = useChatAttachments();
  const attachments = fileInputs.attachments;
  const [useSessionAttachments, setUseSessionAttachments] = useState(true);
  const sessionAttachments = [...messages].reverse().find((message) => message.role === "assistant")?.meta?.attachments ?? [];
  const usingSessionFiles = useSessionAttachments && sessionAttachments.length > 0;
  const [focusedAnswer, setFocusedAnswer] = useState<Message | null>(null);
  const answerDialog = useRef<HTMLDialogElement>(null);
  const allowActionsPreference = useStoredPreference(ALLOW_ACTIONS_STORAGE_KEY);
  const allowActions = allowActionsPreference.value === "true";
  const allowActionsLoaded = useInBrowser();
  const setAllowActions = (next: boolean | ((current: boolean) => boolean)) =>
    allowActionsPreference.write(String(typeof next === "function" ? next(allowActions) : next));
  const [openTraceRunId, setOpenTraceRunId] = useState<string | null>(null);
  const [traceCache, setTraceCache] = useState<Record<string, ReasoningTrace>>({});
  const [historyAttempt, retryHistory] = useState(0);
  // The last history load that finished, for which conversation and attempt.
  // Loading means it is not the current one; its error shows only while it is.
  const historyKey = activeSessionId ? `${activeSessionId}#${historyAttempt}` : null;
  const [settledHistory, setSettledHistory] = useState<{ key: string; error: string | null } | null>(null);
  const loadingHistory = historyKey !== null && settledHistory?.key !== historyKey;
  const historyError = historyKey !== null && settledHistory?.key === historyKey ? settledHistory.error : null;
  const [activeJob, setActiveJob] = useState<AgentTurnJob | null>(null);
  const lastAnswer = messages.findLast((message) => message.role === "assistant")?.meta;
  const savedReview = activeJob ? activeJob.request_review_reference : lastAnswer?.review_reference;
  const reviewId = reviewChoice === undefined ? savedReview?.id ?? null : reviewChoice;
  const review = savedReview?.id === reviewId ? savedReview : reviewRead?.id === reviewId ? reviewRead?.reference : undefined;
  const reviewError = reviewId && !isRecordId(reviewId) ? "This review link is invalid."
    : !review && reviewRead?.id === reviewId ? reviewRead?.error : undefined;
  const reviewBlocked = Boolean(reviewId && !review);
  useEffect(() => {
    if (!isRecordId(reviewId) || savedReview?.id === reviewId) return;
    const controller = new AbortController();
    void apiFetch<ReviewQueueItem | null>(`/review/queue/${reviewId}`, { signal: controller.signal })
      .then((item) => {
        if (controller.signal.aborted) return;
        if (!item || item.review_domain !== "investment" || !(item.subject_id || item.evidence_id)) {
          setReviewRead({ id: reviewId, error: "This investment concern is no longer available." });
          return;
        }
        setReviewRead({ id: reviewId, reference: { id: item.id, title: item.item_label, summary: item.why_now_summary || item.trigger_reason, next_action: item.next_action } });
      }, (error: unknown) => {
        if (!controller.signal.aborted) setReviewRead({
          id: reviewId,
          error: error instanceof ApiError && error.status === 404
            ? "This investment concern is no longer available."
            : "Could not open the review concern.",
        });
      });
    return () => controller.abort();
  }, [reviewId, savedReview?.id, reviewRetry]);
  const previousReference = lastAnswer?.review_reference ? null : lastAnswer?.evidence_reference;
  const evidenceId = referenceChoice === undefined
    ? (activeJob?.request_review_reference ? null : activeJob?.request_evidence_id) ?? previousReference?.id ?? null
    : referenceChoice;
  const preview = referencePreview?.id === evidenceId ? referencePreview : null;
  const referenceError = evidenceId && !isRecordId(evidenceId) ? "This evidence link is invalid." : preview?.error;
  const referenceBlocked = Boolean(evidenceId && (!preview || referenceError));
  useEffect(() => {
    if (!isRecordId(evidenceId)) return;
    const controller = new AbortController();
    void apiFetch<SourceEvidenceDetail>(`/sources/evidence/${evidenceId}`, { signal: controller.signal })
      .then((receipt) => {
        if (!controller.signal.aborted) setReferencePreview({ id: evidenceId, title: receipt.title });
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setReferencePreview({
          id: evidenceId,
          error: error instanceof ApiError && error.status === 404
            ? "This evidence record is no longer available."
            : "Could not open the evidence record.",
        });
      });
    return () => controller.abort();
  }, [evidenceId, referenceRetry]);
  const [restoringJobId, setRestoringJobId] = useState<string | null>(savedJob?.job_id ?? null);
  const [jobConnectionError, setJobConnectionError] = useState<string | null>(savedJob ? "Restoring your saved question. Checking its current status." : null);
  const [failedJob, setFailedJob] = useState<AgentTurnJob | null>(null);
  const work = useChatWorkStatus();
  const activeJobs = work.jobs;
  const updateJob = work.updateJob;
  const refreshWork = work.refresh;
  const observeJob = work.observeJob;
  const [stoppingJobId, setStoppingJobId] = useState<string | null>(null);
  const [turnStopped, setTurnStopped] = useState(false);
  // Another conversation has not been stopped (adjusted while rendering).
  const [turnStoppedSession, setTurnStoppedSession] = useState(activeSessionId);
  if (turnStoppedSession !== activeSessionId) {
    setTurnStoppedSession(activeSessionId);
    setTurnStopped(false);
  }
  const [activeJobRequestMessage, setActiveJobRequestMessage] = useState<string | null>(savedJob?.request_message ?? null);
  const [renamingSessionId, setRenamingSessionId] = useState<string | null>(null);
  const [renameTitle, setRenameTitle] = useState("");
  const [renameBusy, setRenameBusy] = useState(false);
  const [archivingSessionId, setArchivingSessionId] = useState<string | null>(null);
  const [archiveAnnouncement, setArchiveAnnouncement] = useState("");
  const [mobileWorkspaceOpen, setMobileWorkspaceOpen] = useState(false);
  const researchPane = useWorkspacePane("research-sidebar", RESEARCH_SIDEBAR_WIDTH);
  const endRef = useRef<HTMLDivElement>(null);
  const messagesScrollRef = useRef<HTMLDivElement>(null);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const activeJobsRef = useRef<AgentTurnJob[]>([]);
  const restorationRef = useRef<{ jobId: string } | null>(savedJob ? { jobId: savedJob.job_id } : null);
  const mobileWorkspacePanelRef = useRef<HTMLElement>(null);
  const mobileWorkspaceTriggerRef = useRef<HTMLButtonElement>(null);

  const closeMobileWorkspace = useCallback(() => {
    setMobileWorkspaceOpen(false);
    window.requestAnimationFrame(() => mobileWorkspaceTriggerRef.current?.focus());
  }, []);

  function resizeComposer(nextValue?: string) {
    if (!composerRef.current) return;
    const composer = composerRef.current;
    composer.style.height = "0px";
    if (!(nextValue ?? composer.value).trim()) {
      composer.style.height = "64px";
      composer.scrollTop = 0;
      return;
    }
    const nextHeight = Math.min(composer.scrollHeight, 220);
    composer.style.height = `${Math.max(nextHeight, 64)}px`;
  }

  const loadConversations = useCallback(async (replace = true) => {
    await readConversations<AgentConversationList>("list", "/agent/conversations", (result) => {
      setConversations(result.conversations);
      setAutonomousReviews(result.autonomous_reviews ?? []);
    }, replace);
  }, [readConversations]);

  function editDraft(value: string) {
    conversationChosenRef.current = true;
    setInput(value);
  }

  function persistActiveJob(job: AgentTurnJob | null) {
    if (typeof window === "undefined") return;
    if (!job || job.status === "completed" || job.status === "cancelled") {
      if (job) clearActiveJobReference(job.job_id);
      else window.sessionStorage.removeItem(ACTIVE_JOB_STORAGE_KEY);
      return;
    }
    const notice = window.sessionStorage.getItem(COMPLETED_JOB_NOTICE_KEY);
    if (notice) {
      try {if (JSON.parse(notice).jobId !== job.job_id) clearCompletedJobNotice();}
      catch {clearCompletedJobNotice();}
    }
    window.sessionStorage.setItem(
      ACTIVE_JOB_STORAGE_KEY,
      JSON.stringify({
        job_id: job.job_id,
        request_message: job.request_message,
        session_id: job.session_id ?? null,
      }),
    );
  }

  function upsertActiveJob(job: AgentTurnJob) {
    updateJob(job);
  }

  const loadActiveJobs = useCallback(async () => { await refreshWork(); }, [refreshWork]);

  function focusJob(job: AgentTurnJob) {
    setTurnStopped(false);
    setJobConnectionError(null);
    setFailedJob(null);
    selectionEpochRef.current += 1;
    restorationRef.current = null;
    setRestoringJobId(null);
    setPinnedSubject(null);
    setReferenceChoice(job.request_review_reference ? undefined : job.request_evidence_id ?? undefined);
    setReviewChoice(undefined);
    conversationChosenRef.current = true;
    if (entryKey) router.replace("/chat", { scroll: false });
    setActiveJob(job);
    setActiveJobRequestMessage(job.request_message);
    setIsTyping(isActiveTurnJob(job));
    if (job.session_id) {
      setActiveSessionId(job.session_id);
    } else {
      setActiveSessionId(null);
      setMessages([
        {
          role: "user",
          content: job.request_message,
          createdAt: job.created_at,
          meta: {attachments: job.request_attachments},
        },
      ]);
    }
  }

  async function cancelJob(jobId: string) {
    if (stoppingJobId) return;
    const cancellationEpoch = selectionEpochRef.current;
    setStoppingJobId(jobId);
    try {
      await apiFetch(`/agent/turn-jobs/${jobId}/cancel`, { method: "POST" });
      work.removeJob(jobId);
      if (cancellationEpoch === selectionEpochRef.current && (activeJob?.job_id === jobId || restoringJobId === jobId)) {
        selectionEpochRef.current += 1;
        clearActiveJobReference(jobId);
        restorationRef.current = null;
        setRestoringJobId(null);
        setActiveJob(null);
        setActiveJobRequestMessage(null);
        setIsTyping(false);
        setTurnStopped(true);
        setJobConnectionError(null);
      }
    } catch (err) {
      if (cancellationEpoch === selectionEpochRef.current) setError(err instanceof Error ? err.message : "Unable to cancel this chat turn.");
    } finally {
      setStoppingJobId(null);
    }
  }

  const mergeAssistantTurn = useCallback((turn: AgentTurn, requestMessage: string, requestCreatedAt?: string | null, jobId?: string) => {
    const assistantMessage: Message = {
      role: "assistant",
      content: stripInternalReasoningBlock(turn.assistant_message),
      createdAt: turn.responded_at,
      meta: {
        job_id: jobId,
        process_mode: turn.process_mode ?? (turn.reasoning_run_id ? "reasoning_analysis" : "operating_context_llm"),
        resolution_reason: turn.resolution_reason,
        stance: turn.stance,
        confidence_band: turn.confidence_band,
        thesis_summary: turn.thesis_summary,
        rationale_summary: turn.rationale_summary,
        research_receipt: turn.research_receipt,
        evidence_reference: turn.evidence_reference,
        review_reference: turn.review_reference,
        attachments: turn.attachments,
        source_feedback_influence: turn.source_feedback_influence,
        historical_analogy_lenses: turn.historical_analogy_lenses,
        actions: turn.actions,
        reasoning_run_id: turn.reasoning_run_id,
        subagents: turn.subagents,
      },
      };
    setMessages((prev) => {
      const restoredUserMessage: Message = {
        role: "user",
        content: requestMessage,
        createdAt: requestCreatedAt || turn.responded_at,
        meta: { attachments: turn.attachments, job_id: jobId },
      };
      const hasLatestUser =
        prev.length > 0 &&
        prev[prev.length - 1]?.role === "user" &&
        prev[prev.length - 1]?.content === requestMessage;
      const nextMessages = hasLatestUser
        ? [...prev.slice(0, -1), {...prev[prev.length - 1], meta: {...prev[prev.length - 1].meta, attachments: turn.attachments, job_id: jobId}}, assistantMessage]
        : [...prev, restoredUserMessage, assistantMessage];
      setDraftMessagesBySession((current) => ({
        ...current,
        [turn.session_id]: nextMessages,
      }));
      return nextMessages;
    });
    setActiveSessionId(turn.session_id);
    setSelectedSubjectName(turn.subject_name ?? turn.subject_type);
    if (turn.reasoning_run_id) {
      void apiFetch<ReasoningTrace>(`/reasoning/runs/${turn.reasoning_run_id}`)
        .then((trace) => setTraceCache((current) => ({ ...current, [turn.reasoning_run_id!]: trace })))
        .catch(() => undefined);
    }
    void loadConversations();
  }, [loadConversations]);

  useEffect(() => {
    void Promise.all([loadConversations(), loadActiveJobs()]).catch(() => undefined);
  }, [loadConversations, loadActiveJobs]);

  useEffect(() => {
    activeJobsRef.current = activeJobs;
  }, [activeJobs]);

  useEffect(() => {
    const previousHtmlOverflow = document.documentElement.style.overflow;
    const previousBodyOverflow = document.body.style.overflow;
    const previousBodyHeight = document.body.style.height;
    document.documentElement.style.overflow = "hidden";
    document.body.style.overflow = "hidden";
    document.body.style.height = "100dvh";
    return () => {
      document.documentElement.style.overflow = previousHtmlOverflow;
      document.body.style.overflow = previousBodyOverflow;
      document.body.style.height = previousBodyHeight;
    };
  }, []);

  useEffect(() => {
    if (!mobileWorkspaceOpen) return;

    const desktopMedia = window.matchMedia("(min-width: 1024px)");

    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        closeMobileWorkspace();
        return;
      }

      if (event.key !== "Tab") return;
      const focusable = mobileWorkspacePanelRef.current?.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      );
      if (!focusable?.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }

    function closeAtDesktopWidth(event: MediaQueryListEvent) {
      if (event.matches) {
        setMobileWorkspaceOpen(false);
      }
    }

    document.addEventListener("keydown", handleKeyDown);
    desktopMedia.addEventListener("change", closeAtDesktopWidth);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      desktopMedia.removeEventListener("change", closeAtDesktopWidth);
    };
  }, [closeMobileWorkspace, mobileWorkspaceOpen]);

  useEffect(() => {
    // A saved entry that cannot be read is discarded rather than retried.
    if (entry.hasEntry || savedJob) return;
    if (window.sessionStorage.getItem(ACTIVE_JOB_STORAGE_KEY) !== null) window.sessionStorage.removeItem(ACTIVE_JOB_STORAGE_KEY);
  }, [entry.hasEntry, savedJob]);


  // Adopt the server's running job for this conversation, or drop a running
  // job that belongs to another one, whenever the job list, the conversation
  // or the job changes (adjusted while rendering, not in an effect).
  const [jobSyncInputs, setJobSyncInputs] = useState<readonly unknown[] | null>(null);
  const currentJobSyncInputs = [activeJob, activeJobs, activeSessionId, pinnedSubject] as const;
  if (!jobSyncInputs || currentJobSyncInputs.some((value, index) => value !== jobSyncInputs[index])) {
    setJobSyncInputs(currentJobSyncInputs);
    (() => {
        if (pinnedSubject && !activeSessionId) return;
        const matchingJob = activeJobs.find((job) => {
          if (!isActiveTurnJob(job)) return false;
          if (job.session_id && activeSessionId) return job.session_id === activeSessionId;
          return !job.session_id && !activeSessionId && job.job_id === activeJob?.job_id;
        });
        if (matchingJob) {
          setActiveJob(matchingJob);
          setActiveJobRequestMessage(matchingJob.request_message);
          setIsTyping(true);
          return;
        }
        if (activeJob && isActiveTurnJob(activeJob)) {
          const stillCurrent =
            (activeJob.session_id && activeSessionId && activeJob.session_id === activeSessionId) ||
            (!activeJob.session_id && !activeSessionId);
          if (!stillCurrent) {
            setActiveJob(null);
            setActiveJobRequestMessage(null);
            setIsTyping(false);
          }
        }
    })();
  }


  useEffect(() => {
    if (!activeSessionId || !historyKey) return;
    const request = new AbortController();
    void apiFetch<AgentConversationHistory>(`/agent/history?session_id=${activeSessionId}`, { signal: request.signal })
      .then((history) => {
        if (request.signal.aborted) return;
        const historyMessages: Message[] = history.entries.map((entry): Message => ({
          role: entry.is_artifact
            ? "system"
            : entry.role === "assistant"
              ? "assistant"
              : entry.role === "user"
                ? "user"
                : "system",
          content: entry.role === "assistant" ? stripInternalReasoningBlock(entry.content) : entry.content,
          createdAt: entry.created_at,
          messageKind: entry.message_kind ?? "chat",
          isArtifact: Boolean(entry.is_artifact),
          meta:
            entry.role === "assistant" && !entry.is_artifact
              ? {
                  job_id: entry.job_id,
                  process_mode: entry.process_mode,
                  attachments: entry.attachments,
                  resolution_reason: entry.resolution_reason,
                  stance: entry.stance,
                  confidence_band: entry.confidence_band,
                  thesis_summary: entry.thesis_summary,
                  rationale_summary: entry.rationale_summary,
                  research_receipt: entry.research_receipt,
                  evidence_reference: entry.evidence_reference,
                  review_reference: entry.review_reference,
                  source_feedback_influence: entry.source_feedback_influence,
                  historical_analogy_lenses: entry.historical_analogy_lenses,
                  actions: entry.actions,
                  reasoning_run_id: entry.reasoning_run_id,
                  subagents: entry.subagents,
                }
              : entry.attachments?.length || entry.job_id ? {attachments: entry.attachments, job_id: entry.job_id} : undefined,
        }));
        const draftMessages = draftMessagesBySession[activeSessionId] ?? [];
        const preferredMessages =
          historyMessages.length >= draftMessages.length || draftMessages.length === 0
            ? historyMessages
            : draftMessages;
        const pending = activeJobsRef.current.find((job) => job.resumable && job.session_id === activeSessionId && isActiveTurnJob(job));
        setMessages(pending && !preferredMessages.some((message) => message.meta?.job_id === pending.job_id) ? [...preferredMessages, {role: "user", content: pending.request_message, createdAt: pending.created_at, meta: {job_id: pending.job_id, attachments: pending.request_attachments}}] : preferredMessages);
        const matchedConversation = conversations.find((item) => item.session_id === activeSessionId);
        setSelectedSubjectName(
          matchedConversation?.subject_name ?? history.subject_type ?? "Portfolio",
        );
        setSettledHistory({ key: historyKey, error: null });
      })
      .catch((err) => {
        if (request.signal.aborted) return;
        const draftMessages = draftMessagesBySession[activeSessionId] ?? [];
        if (draftMessages.length > 0) {
          setMessages(draftMessages);
        } else {
          setMessages([]);
        }
        setSettledHistory({ key: historyKey, error: err instanceof Error ? err.message : "Unable to load this conversation." });
      });
    return () => request.abort();
  }, [activeSessionId, conversations, draftMessagesBySession, historyKey]);

  useEffect(() => {
    const pendingRunIds = Array.from(
      new Set(
        messages
          .map((message) => message.meta?.reasoning_run_id)
          .filter((runId): runId is string => typeof runId === "string")
          .filter((runId) => !traceCache[runId]),
      ),
    ).slice(0, 6);
    if (pendingRunIds.length === 0) return;

    void Promise.all(
      pendingRunIds.map(async (runId) => {
        try {
          const trace = await apiFetch<ReasoningTrace>(`/reasoning/runs/${runId}`);
          return [runId, trace] as const;
        } catch {
          return null;
        }
      }),
    ).then((results) => {
      const loaded = results.filter((item): item is readonly [string, ReasoningTrace] => item !== null);
      if (loaded.length === 0) return;
      setTraceCache((current) => {
        const next = { ...current };
        for (const [runId, trace] of loaded) {
          next[runId] = trace;
        }
        return next;
      });
    });
  }, [messages, traceCache]);


  useEffect(() => {
    // Scroll the message list itself, never an ancestor — otherwise entering a
    // conversation can scroll the whole shell and strand the composer mid-screen.
    const container = messagesScrollRef.current;
    if (container) {
      container.scrollTop = container.scrollHeight;
    }
  }, [messages]);

  useLayoutEffect(() => {
    resizeComposer(input);
  }, [input]);

  const activeJobId = activeJob?.job_id ?? restoringJobId;
  const activeJobPending = Boolean((activeJob && isActiveTurnJob(activeJob)) || restoringJobId);
  const foregroundJobId = activeJobPending ? activeJobId : failedJob?.job_id ?? null;
  useEffect(() => {
    observeJob(foregroundJobId);
    return () => observeJob(null);
  }, [foregroundJobId, observeJob]);
  useEffect(() => {
    if (!activeJobId || !activeJobPending) return;
    let cancelled = false;
    const pollingEpoch = selectionEpochRef.current;
    let timer: number;
    const controller = new AbortController();
    const poll = async () => {
      try {
        const job = await apiFetch<AgentTurnJob>(`/agent/turn-jobs/${activeJobId}`, { signal: controller.signal });
        if (cancelled || pollingEpoch !== selectionEpochRef.current) return;
        if (restorationRef.current?.jobId === job.job_id) {
          if (job.session_id) setActiveSessionId(job.session_id);
          setActiveJobRequestMessage(job.request_message);
          restorationRef.current = null;
          setRestoringJobId(null);
        }
        setJobConnectionError(null);
        setIsTyping(isActiveTurnJob(job));
        setActiveJob((previous) => sameChatJob(previous, job) ? previous : job);
        updateJob(job);
        persistActiveJob(job);
        if (job.status === "completed" && job.result) {
          setError(null);
          setActiveJobRequestMessage(null);
          mergeAssistantTurn(job.result, job.request_message, job.created_at, job.job_id);
          setActiveJob(null);
          return;
        }
        if (job.status === "error" || job.status === "cancelled") {
          if (job.status === "error") { setError(job.error || "Unable to complete this turn."); setFailedJob(job); }
          else setTurnStopped(true);
          setActiveJobRequestMessage(null);
          setActiveJob(null);
          return;
        }
      } catch (error) {
        if (cancelled || pollingEpoch !== selectionEpochRef.current) return;
        if (isMissingChatJob(error)) {
          clearActiveJobReference(activeJobId);
          restorationRef.current = null;
          setRestoringJobId(null);
          setActiveJob(null);
          setIsTyping(false);
          setJobConnectionError(null);
          setError("This activity record is no longer available. Its saved conversation may still be available.");
          return;
        }
        setJobConnectionError("Connection interrupted. Checking for your saved question; its current progress is unknown until Prophet reconnects.");
      }
      if (!cancelled) timer = window.setTimeout(poll, 1200);
    };
    timer = window.setTimeout(poll, 1200);
    return () => { cancelled = true; controller.abort(); window.clearTimeout(timer); };
  }, [activeJobId, activeJobPending, mergeAssistantTurn, entryKey, updateJob]);


  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!input.trim() || fileInputs.blocked || referenceBlocked || reviewBlocked || isTyping || Boolean(activeJob && isActiveTurnJob(activeJob))) return;

    conversationChosenRef.current = true;
    const userMessage = input.trim();
    setJobConnectionError(null);
    setFailedJob(null);
    setTurnStopped(false);
    clearCompletedJobNotice();
    const submittedAttachments = attachments;
    const submissionEpoch = selectionEpochRef.current;
    setInput("");
    fileInputs.clear();
    resizeComposer("");
    setError(null);
    const optimisticUserMessage = { role: "user", content: userMessage, createdAt: new Date().toISOString(), meta: {attachments: submittedAttachments.flatMap((file) => file.receipt ? [file.receipt] : [])} } as Message;
    setMessages((prev) => [...prev, optimisticUserMessage]);
    setIsTyping(true);
    setActiveJobRequestMessage(userMessage);

    try {
      const response = await fetch(`${API_BASE}/agent/turn-jobs`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ...researchTurnContext(activeSessionId, pinnedSubject),
          message: userMessage,
          ...(evidenceId ? { evidence_id: evidenceId } : {}),
          ...(reviewId ? { review_item_id: reviewId } : {}),
          auto_execute: allowActions && !submittedAttachments.length && !usingSessionFiles,
          model_choice: modelChoice,
          attachment_ids: submittedAttachments.flatMap((file) => file.receipt ? [file.receipt.id] : []),
          use_session_attachments: useSessionAttachments,
        }),
      });
      if (!response.ok) {
        throw new Error(await response.text());
      }
      const job = (await response.json()) as AgentTurnJob;
      upsertActiveJob(job);
      if (submissionEpoch !== selectionEpochRef.current) return;
      setActiveJob(job);
      setMessages((current) => current.map((message) => message === optimisticUserMessage ? {...message, meta: {...message.meta, job_id: job.job_id, attachments: job.request_attachments}} : message));
      if (job.resumable && job.session_id && !activeSessionId) setActiveSessionId(job.session_id);
      persistActiveJob(job);
      if (entry.evidenceId || entry.reviewItemId) router.replace("/chat", { scroll: false });
    } catch (err) {
      if (submissionEpoch !== selectionEpochRef.current) return;
      setError(err instanceof Error ? err.message : "Unable to start this turn.");
      setMessages((previous) => previous.filter((item) => item !== optimisticUserMessage));
      setInput(userMessage);
      resizeComposer(userMessage);
      fileInputs.restore(submittedAttachments);
      setActiveJobRequestMessage(null);
      setIsTyping(false);
    }
  }

  function draftFollowUp(question: string) {
    setInput((current) => {
      const draft = current.trim() ? `${current}\n\n${question}` : question;
      return draft;
    });
    answerDialog.current?.close();
    window.requestAnimationFrame(() => {
      resizeComposer(composerRef.current?.value ?? "");
      composerRef.current?.focus();
    });
  }

  useLayoutEffect(() => {
    if (focusedAnswer && !answerDialog.current?.open) answerDialog.current?.showModal();
  }, [focusedAnswer]);

  function handleComposerKeyDown(event: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void handleSubmit(event);
    }
  }

  function startNewChat() {
    setTurnStopped(false);
    setJobConnectionError(null);
    setFailedJob(null);
    if (failedJob) persistActiveJob(null);
    setUseSessionAttachments(true);
    setResearchView("Chats");
    fileInputs.clear();
    selectionEpochRef.current += 1;
    restorationRef.current = null;
    setRestoringJobId(null);
    conversationChosenRef.current = true;
    setPinnedSubject(null);
    setReferenceChoice(undefined);
    setReviewChoice(undefined);
    setSelectedSubjectName("Portfolio");
    setInput("");
    setActiveJob(null);
    setActiveJobRequestMessage(null);
    setIsTyping(false);
    setActiveSessionId(null);
    setMessages([]);
    setError(null);
    if (entryKey) router.replace("/chat", { scroll: false });
  }

  async function toggleTrace(runId: string) {
    if (openTraceRunId === runId) {
      setOpenTraceRunId(null);
      return;
    }
    setOpenTraceRunId(runId);
    if (traceCache[runId]) return;
    try {
      const trace = await apiFetch<ReasoningTrace>(`/reasoning/runs/${runId}`);
      setTraceCache((current) => ({ ...current, [runId]: trace }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to load reasoning trace.");
    }
  }

  function startRename(conversation: AgentConversationSummary) {
    setRenamingSessionId(conversation.session_id);
    setRenameTitle(conversation.title);
    setError(null);
  }

  function cancelRename() {
    setRenamingSessionId(null);
    setRenameTitle("");
    setRenameBusy(false);
  }

  async function saveRename(sessionId: string) {
    const cleanTitle = renameTitle.trim();
    if (!cleanTitle || renameBusy) return;
    setRenameBusy(true);
    setError(null);
    try {
      const updated = await apiFetch<AgentConversationSummary>(`/agent/conversations/${sessionId}`, {
        method: "PATCH",
        body: JSON.stringify({ title: cleanTitle }),
      });
      setConversations((current) =>
        current
          .map((conversation) =>
            conversation.session_id === sessionId ? { ...conversation, ...updated } : conversation,
          )
          .sort(
            (a, b) =>
              new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime(),
          ),
      );
      cancelRename();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to rename this chat.");
      setRenameBusy(false);
    }
  }

  function archiveDisabled(sessionId: string) {
    return Boolean(archivingSessionId || renamingSessionId)
      || (isTyping && activeSessionId === sessionId)
      || activeJobs.some((job) => job.session_id === sessionId);
  }

  async function setArchived(sessionId: string, archived: boolean) {
    if (archiveDisabled(sessionId)) return;
    setArchivingSessionId(sessionId);
    setArchiveAnnouncement("");
    setError(null);
    try {
      const updated = await apiFetch<AgentConversationSummary>(`/agent/conversations/${sessionId}`, {
        method: "PATCH",
        body: JSON.stringify({ archived }),
      });
      setConversations((current) =>
        current.map((conversation) => (conversation.session_id === sessionId ? { ...conversation, ...updated } : conversation)),
      );
      setArchiveAnnouncement(archived ? "Chat moved to Archived." : "Chat restored to saved chats.");
    } catch (err) {
      setError(err instanceof Error ? err.message : archived ? "Unable to archive this chat." : "Unable to restore this chat.");
    } finally {
      setArchivingSessionId(null);
    }
  }

  const activeConversation = conversations.find((item) => item.session_id === activeSessionId) ?? null;
  const linkedReport = autonomousReviews.find((item) => item.session_id === activeSessionId) ?? null;
  const fileContextActive = attachments.length > 0 || usingSessionFiles || Boolean(activeJob?.request_attachments?.length);
  const executionActive = allowActionsLoaded && !fileContextActive ? allowActions : false;

  return (
    <div className="flex h-[100dvh] max-h-[100dvh] flex-col overflow-hidden bg-background font-sans text-foreground">
      <AppNav active="research" />
      <p role="status" className="sr-only">{archiveAnnouncement}</p>

      <main className="flex min-h-0 w-full flex-1 overflow-hidden" style={researchPane.style}>
        {mobileWorkspaceOpen ? (
          <button
            type="button"
            aria-label="Close research workspace"
            onClick={closeMobileWorkspace}
            className="fixed inset-0 z-[60] bg-slate-950/45 backdrop-blur-[1px] lg:hidden"
          />
        ) : null}
        <aside
          ref={mobileWorkspacePanelRef}
          id="research-workspace-panel"
          role={mobileWorkspaceOpen ? "dialog" : undefined}
          aria-modal={mobileWorkspaceOpen ? true : undefined}
          aria-label="Research workspace"
          className={`${
            mobileWorkspaceOpen
              ? "fixed inset-y-0 left-0 z-[70] flex w-[min(88vw,360px)] shadow-2xl"
              : "hidden"
          } h-full min-h-0 shrink-0 flex-col border-r border-line bg-panel lg:relative lg:inset-auto lg:z-auto lg:w-[clamp(260px,var(--pane-width),min(720px,50%))] lg:shadow-none ${researchPane.open ? "lg:flex" : "lg:hidden"}`}
        >
          {mobileWorkspaceOpen ? (
            <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3 dark:border-slate-800 lg:hidden">
              <p className="text-sm font-semibold">Research workspace</p>
              <button
                type="button"
                autoFocus
                onClick={closeMobileWorkspace}
                className="inline-flex h-9 w-9 items-center justify-center rounded border border-slate-200 text-slate-500 dark:border-slate-800 dark:text-slate-400"
                title="Close research workspace"
              >
                <X className="h-4 w-4" />
                <span className="sr-only">Close research workspace</span>
              </button>
            </div>
          ) : null}
          <div role="group" aria-label="Research views" className="grid grid-cols-3 gap-1 border-b border-line p-2">
            {RESEARCH_VIEWS.map((view) => (
              <button key={view} type="button" aria-pressed={view === researchView} className={`min-w-0 border px-1 py-2 text-xs font-medium ${view === researchView ? "border-line-strong bg-background text-foreground" : "border-transparent text-muted hover:text-foreground"}`}
                onClick={() => {
                  setResearchView(view);
                  if (view === "Autonomous") void loadConversations(false);
                }}>{view}</button>
            ))}
          </div>
          {researchView === "Watches" ? <div className="min-h-0 flex-1 overflow-y-auto"><LiveWatchers /><FinishedWatchers /></div> : null}
          {researchView === "Autonomous" ? <div className="min-h-0 flex-1 overflow-y-auto">
            <WorkspaceRead name="autonomous reviews" state={conversationReads.list} retry={() => void loadConversations()} placeholder={<div className="p-3"><WorkspaceSkeleton label="Loading autonomous reviews" /></div>}>
              <AutonomousReviewList reviews={autonomousReviews} onOpen={(report) => { setOpenReport(report); setMobileWorkspaceOpen(false); }} />
            </WorkspaceRead>
          </div> : null}
          {researchView === "Chats" ? <>
          <div className="border-b border-slate-200 p-4 dark:border-slate-800">
            <p className="mb-3 text-xs font-medium text-muted">
              Saved chats
            </p>
            <button
              type="button"
              onClick={() => {
                startNewChat();
                setMobileWorkspaceOpen(false);
              }}
              className="w-full rounded-lg bg-sky-600 px-4 py-3 text-sm font-medium text-white"
            >
              Start new chat
            </button>
          </div>
          <RunningChats
            jobs={activeJobs}
            stoppingJobId={stoppingJobId}
            onFocus={(job) => {
              focusJob(job);
              setMobileWorkspaceOpen(false);
            }}
            onCancel={(jobId) => void cancelJob(jobId)}
          />
          <div className="flex-1 overflow-y-auto p-3 space-y-2">
            <WorkspaceRead name="saved chats" state={conversationReads.list} retry={() => void loadConversations()}>
            {conversations.length > 0 ? (
              <input type="search" value={chatQuery} onChange={(event) => setChatQuery(event.target.value)}
                aria-label="Search chats" placeholder="Search chats" className="workspace-control w-full" />
            ) : null}
            {conversations.length === 0 ? (
              <p className="border border-dashed border-line p-4 text-sm text-muted">No saved chats yet.</p>
            ) : groupConversations(conversations, chatQuery).length === 0 ? (
              <p className="p-2 text-sm text-muted">No chats match this search.</p>
            ) : (
              groupConversations(conversations, chatQuery).map((group) => {
              const archivedGroup = group.label === ARCHIVED_GROUP;
              const list = group.items.map((conversation) => {
                const isActive = activeSessionId === conversation.session_id;
                const isRenaming = renamingSessionId === conversation.session_id;
                return (
                  <div
                    key={conversation.session_id}
                    className={`w-full border px-3 py-2 transition ${
                      isActive ? "border-action bg-panel-muted" : "border-transparent hover:bg-panel-muted"
                    }`}
                  >
                    {isRenaming ? (
                      <form
                        onSubmit={(event) => {
                          event.preventDefault();
                          void saveRename(conversation.session_id);
                        }}
                        className="space-y-2"
                      >
                        <input
                          autoFocus
                          value={renameTitle}
                          onChange={(event) => setRenameTitle(event.target.value)}
                          onKeyDown={(event) => {
                            if (event.key === "Escape") {
                              event.preventDefault();
                              cancelRename();
                            }
                          }}
                          className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm outline-none focus:border-sky-500 focus:ring-2 focus:ring-sky-500/20 dark:border-slate-700 dark:bg-slate-900"
                        />
                        <div className="flex justify-end gap-2">
                          <button
                            type="submit"
                            disabled={renameBusy || !renameTitle.trim()}
                            className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-sky-600 text-white disabled:opacity-50"
                            title="Save chat name"
                          >
                            <Check className="h-4 w-4" />
                            <span className="sr-only">Save chat name</span>
                          </button>
                          <button
                            type="button"
                            onClick={cancelRename}
                            className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-slate-200 text-slate-500 dark:border-slate-800"
                            title="Cancel rename"
                          >
                            <X className="h-4 w-4" />
                            <span className="sr-only">Cancel rename</span>
                          </button>
                        </div>
                      </form>
                    ) : (
                      <div className="flex items-start gap-2">
                        <button
                          type="button"
                          onClick={() => {
                            if (isActive) {
                              setMobileWorkspaceOpen(false);
                              return;
                            }
                            selectionEpochRef.current += 1;
                            restorationRef.current = null;
                            setRestoringJobId(null);
                            conversationChosenRef.current = true;
                            setPinnedSubject(null);
                            setReferenceChoice(undefined);
                            setReviewChoice(undefined);
                            setInput("");
                            setActiveJob(null);
                            setActiveJobRequestMessage(null);
                            setIsTyping(false);
                            setMessages([]);
                            setError(null);
                            setActiveSessionId(conversation.session_id);
                            if (entryKey) router.replace("/chat", { scroll: false });
                            setMobileWorkspaceOpen(false);
                          }}
                          className="min-w-0 flex-1 text-left"
                        >
                          <p className="line-clamp-2 text-sm font-medium" title={conversation.title}>{conversation.title}</p>
                          <p className="mt-1 truncate text-xs text-muted">
                            {[formatTimestamp(conversation.updated_at), conversation.subject_name].filter(Boolean).join(" · ")}
                          </p>
                        </button>
                        <ChatActionsMenu
                          title={conversation.title}
                          archived={Boolean(conversation.archived)}
                          archiveDisabled={archiveDisabled(conversation.session_id)}
                          onRename={() => startRename(conversation)}
                          onArchive={() => void setArchived(conversation.session_id, !conversation.archived)}
                        />
                      </div>
                    )}
                  </div>
                );
              });
              return archivedGroup ? (
                <details key={group.label} className="pt-2" open={Boolean(chatQuery.trim())}>
                  <summary className="cursor-pointer px-1 text-xs font-medium text-muted">{group.label} ({group.items.length})</summary>
                  <div className="mt-2 space-y-2">{list}</div>
                </details>
              ) : (
                <section key={group.label} aria-label={group.label} className="space-y-2">
                  <h3 className="px-1 pt-2 text-xs font-medium text-muted">{group.label}</h3>
                  {list}
                </section>
              );
              })
            )}
            </WorkspaceRead>
          </div>
          </> : null}
        </aside>
        {researchPane.open ? (
          <WorkspaceDivider side="left" controls="research-workspace-panel" label="Resize research sidebar" width={researchPane.width} defaultWidth={RESEARCH_SIDEBAR_WIDTH} onResize={researchPane.setWidth} />
        ) : null}

        <section className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
          <div className="shrink-0 border-b border-slate-200 bg-white/70 px-4 py-4 dark:border-slate-800 dark:bg-slate-950/70 sm:px-6">
            <div className="flex flex-col gap-4 xl:flex-row xl:items-start xl:justify-between">
              <div>
                {activeConversation && renamingSessionId === activeConversation.session_id ? (
                  <form
                    onSubmit={(event) => {
                      event.preventDefault();
                      void saveRename(activeConversation.session_id);
                    }}
                    className="flex max-w-xl items-center gap-2"
                  >
                    <input
                      autoFocus
                      value={renameTitle}
                      onChange={(event) => setRenameTitle(event.target.value)}
                      onKeyDown={(event) => {
                        if (event.key === "Escape") {
                          event.preventDefault();
                          cancelRename();
                        }
                      }}
                      className="min-w-0 flex-1 rounded-lg border border-slate-300 bg-white px-3 py-2 text-xl font-semibold tracking-tight outline-none focus:border-sky-500 focus:ring-2 focus:ring-sky-500/20 dark:border-slate-700 dark:bg-slate-900"
                    />
                    <button
                      type="submit"
                      disabled={renameBusy || !renameTitle.trim()}
                      className="inline-flex h-9 w-9 items-center justify-center rounded-lg bg-sky-600 text-white disabled:opacity-50"
                      title="Save chat name"
                    >
                      <Check className="h-4 w-4" />
                      <span className="sr-only">Save chat name</span>
                    </button>
                    <button
                      type="button"
                      onClick={cancelRename}
                      className="inline-flex h-9 w-9 items-center justify-center rounded-lg border border-slate-200 text-slate-500 dark:border-slate-800"
                      title="Cancel rename"
                    >
                      <X className="h-4 w-4" />
                      <span className="sr-only">Cancel rename</span>
                    </button>
                  </form>
                ) : (
                  <div className="flex items-center gap-2">
                    <h1 className="text-2xl font-semibold tracking-tight">
                      {activeConversation?.title ?? linkedReport?.title ?? "New chat"}
                    </h1>
                    {activeConversation ? (
                      <button
                        type="button"
                        onClick={() => startRename(activeConversation)}
                        className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-slate-400 transition hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-900 dark:hover:text-slate-200"
                        title="Rename chat"
                      >
                        <Pencil className="h-4 w-4" />
                        <span className="sr-only">Rename chat</span>
                      </button>
                    ) : null}
                    {activeConversation?.archived ? <span className="text-sm text-muted">Archived</span> : null}
                  </div>
                )}
                <p className="mt-1 text-sm text-muted">
                  {linkedReport
                    ? "Saved background review. Open the report to start a separate follow-up."
                    : fileContextActive
                    ? "Analyzing the attached files."
                    : activeConversation
                    ? sentence(`Talking with Prophet about ${activeConversation.subject_name ?? selectedSubjectName}`)
                    : pinnedSubject
                      ? `Research context: ${pinnedSubject.subject_name ?? pinnedSubject.subject_type}. Review the draft, then send when ready.`
                      : "Ask about your portfolio, a company, or anything you are researching."}
                </p>
                {!activeSessionId && pinnedSubject && <div className="mt-2 flex flex-wrap items-center gap-3 text-xs text-muted">
                  <span>No research has been started by opening this link.</span>
                  <button type="button" disabled={isTyping} onClick={() => { setPinnedSubject(null); setSelectedSubjectName("Portfolio"); if (entryKey) router.replace("/chat", { scroll: false }); }} className="text-action underline disabled:opacity-50">Release subject context</button>
                  <Link href="/verification" className="text-action underline">Return to review</Link>
                </div>}
              </div>
              <div className="flex flex-wrap gap-2">
                {activeConversation ? (
                  <button
                    type="button"
                    className="workspace-control"
                    disabled={archiveDisabled(activeConversation.session_id)}
                    onClick={() => void setArchived(activeConversation.session_id, !activeConversation.archived)}
                  >
                    {activeConversation.archived ? <ArchiveRestore size={16} aria-hidden="true" /> : <Archive size={16} aria-hidden="true" />}
                    {archivingSessionId === activeConversation.session_id
                      ? activeConversation.archived ? "Restoring…" : "Archiving…"
                      : activeConversation.archived ? "Restore chat" : "Archive chat"}
                  </button>
                ) : null}
                <button
                  ref={mobileWorkspaceTriggerRef}
                  type="button"
                  onClick={() => setMobileWorkspaceOpen(true)}
                  className="workspace-control lg:hidden"
                  aria-expanded={mobileWorkspaceOpen}
                  aria-controls="research-workspace-panel"
                >
                  <PanelLeftOpen className="h-4 w-4" aria-hidden="true" />
                  Browse research
                </button>
                <button
                  type="button"
                  onClick={researchPane.toggle}
                  className="workspace-control hidden lg:inline-flex"
                  aria-expanded={researchPane.open}
                  aria-controls="research-workspace-panel"
                >
                  <PanelLeftOpen size={16} aria-hidden="true" />
                  {researchPane.open ? "Hide sidebar" : "Show sidebar"}
                </button>
                <button
                  type="button"
                  onClick={startNewChat}
                  className="workspace-control lg:hidden"
                >
                  New chat
                </button>
              </div>
            </div>

            {/* Settings and Dossier quick create merged to Settings page */}

            {error ? <p role="alert" className="mt-3 text-sm text-red-500">{error}</p> : null}
            {failedJob ? <div className="mt-2 flex flex-wrap items-center gap-2 text-sm">
              <span className="text-muted">The failed question and its files are retained.</span>
              <button type="button" className="workspace-control" disabled={Boolean(input.trim() || attachments.length || isTyping)} onClick={() => {
                const job = failedJob;
                selectionEpochRef.current += 1;
                restorationRef.current = null;
                setRestoringJobId(null);
                conversationChosenRef.current = true;
                setPinnedSubject(job.request_subject_id && job.request_subject_type ? {subject_id: job.request_subject_id, subject_type: job.request_subject_type} : null);
                setReferenceChoice(job.request_review_reference ? null : job.request_evidence_id ?? null);
                setReviewChoice(job.request_review_reference?.id ?? null);
                setInput(job.request_message);
                fileInputs.restore((job.request_attachments ?? []).map((receipt) => ({key: receipt.id, name: receipt.name, bytes: receipt.size_bytes, state: "ready", receipt})));
                setUseSessionAttachments(job.use_session_attachments ?? true);
                setActiveSessionId(job.session_id ?? null);
                setMessages((current) => !job.session_id || job.session_id !== activeSessionId ? [] : current.at(-1)?.role === "user" && current.at(-1)?.content === job.request_message ? current.slice(0, -1) : current);
                setFailedJob(null); setError(null); persistActiveJob(null);
              }}>Restore question and files</button>
              {input.trim() || attachments.length ? <span className="text-xs text-muted">Send or clear your current draft first.</span> : null}
            </div> : null}
            {loadingHistory && messages.length > 0 ? (
              <p role="status" className="mt-2 flex items-center gap-2 text-xs text-muted"><ActivityIndicator state="working" />Loading saved conversation…</p>
            ) : null}
          </div>

          <div ref={messagesScrollRef} className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 pb-6 pt-6 sm:px-6">
            {historyError && <WorkspaceState compact kind={messages.length > 0 ? "degraded" : "error"} title="Could not load saved conversation" description={historyError} actionLabel="Retry" onAction={() => retryHistory((value) => value + 1)} />}
            {loadingHistory && messages.length === 0 && !isTyping ? <WorkspaceSkeleton label="Loading saved conversation" /> :
            messages.length === 0 && !historyError && !isTyping && !turnStopped ? (
              <div className="mx-auto mt-16 max-w-2xl text-center">
                <div className="inline-flex h-16 w-16 items-center justify-center rounded-lg bg-panel-muted">
                  <svg className="h-8 w-8 text-action" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M13 10V3L4 14h7v7l9-11h-7z" />
                  </svg>
                </div>
                <h2 className="mt-6 text-2xl font-semibold tracking-tight text-foreground">What would you like to investigate?</h2>
                <p className="mt-4 text-base text-muted">
                  Ask a question, attach evidence, or open a saved conversation. You can investigate a development, test a thesis, or review what changed.
                </p>
                <div className="mt-8 flex flex-wrap justify-center gap-3">
                  {(pinnedSubject ? ["What evidence would strengthen or weaken this view?", "What changed recently for this subject, and why does it matter?"] : ["What needs my attention in this portfolio?", "Which investment assumptions need checking?"]).map(question => <button key={question} type="button" onClick={() => editDraft(question)} className="border border-line bg-panel px-4 py-2 text-sm text-muted hover:border-line-strong hover:text-foreground">{question}</button>)}
                </div>
              </div>
            ) : (
              <div className="space-y-6">
                {messages.map((m, idx) => (linkedReport && m.role === "user" && m.content.startsWith("Autonomous review for ") ? null : (
                  <div key={idx} className={`flex w-full ${m.role === "user" ? "justify-end" : "justify-start"}`}>
                    <div className={`flex min-w-0 gap-4 ${m.role === "user" ? "w-fit max-w-[85%] flex-row-reverse" : "w-full flex-row"}`}>
                      {m.role === "system" ? <div aria-hidden="true" className="mt-1 shrink-0 font-mono text-xs text-muted">S</div> : null}
                      <div
                        className={`min-w-0 text-sm leading-relaxed md:text-base ${
                          m.role === "user"
                            ? "w-fit rounded-none bg-panel px-4 py-3 text-foreground"
                            : m.role === "system"
                              ? "border border-dashed border-slate-200 bg-slate-50 text-slate-700 dark:border-slate-800 dark:bg-slate-950 dark:text-slate-300"
                            : "w-full bg-transparent py-3 text-foreground"
                        }`}
                      >
                        {formatTimestamp(m.createdAt) || m.role === "assistant" ? (
                          <div className={`mb-2 flex flex-wrap items-center gap-2 ${m.role === "user" ? "justify-end" : "justify-between"}`}>
                            <p className="text-xs text-muted">{labelText(formatTimestamp(m.createdAt))}</p>
                            {m.role === "assistant" ? (
                              <button type="button" className="workspace-control" onClick={() => setFocusedAnswer(m)}><Maximize2 size={14} aria-hidden="true" /> Full screen</button>
                            ) : null}
                          </div>
                        ) : null}
                        {m.isArtifact ? (
                          <p className="mb-2 text-xs font-medium text-slate-400">
                            {labelText(formatUserLabel(m.messageKind ?? "system_artifact"))}
                          </p>
                        ) : null}
                        {m.content.includes("Enable state updates first") ? (
                          <div className="space-y-3">
                            <p>{m.content.replace("Enable state updates first.", "")}</p>
                            <button
                              onClick={() => setAllowActions(true)}
                              className="rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white transition hover:bg-sky-700"
                            >
                              Enable state updates
                            </button>
                          </div>
                        ) : m.role === "assistant" ? (
                          <div className={ANSWER_TEXT_CLASS}>
                            <ReactMarkdown remarkPlugins={[remarkGfm]} components={ANSWER_COMPONENTS}>
                              {m.content}
                            </ReactMarkdown>
                          </div>
                        ) : (
                          <div className="whitespace-pre-wrap break-words leading-7">{m.content}</div>
                        )}
                        {!linkedReport && m.role === "assistant" && (m.meta?.research_receipt || ["attached_text", "attached_files"].includes(m.meta?.process_mode ?? "")) && !messages.slice(idx + 1).some((entry) => entry.role === "assistant") ? (
                          <button type="button" className="workspace-control mt-3" onClick={() => draftFollowUp("What evidence would change your conclusion, and how would you check it?")}>Draft follow-up</button>
                        ) : null}
                        <AttachmentReceipts attachments={m.meta?.attachments} showReadStatus={m.role === "assistant"} />
                        {(() => {
                          // A source belongs to the question it was sent with, as an attached file does.
                          if (m.role !== "user") return null;
                          const next = messages[idx + 1];
                          const sent = next?.role === "assistant" ? next.meta?.evidence_reference
                            : !next && activeJob?.request_evidence_id && preview?.id === activeJob.request_evidence_id ? { id: preview.id, title: preview.title } : null;
                          return sent ? (
                            <Link className="mt-2 block max-w-full break-words text-xs text-action underline" href={`/sources/evidence/${sent.id}`}>
                              Source · {sent.title || "Open record"}
                            </Link>
                          ) : null;
                        })()}
                        {m.meta?.review_reference ? (
                          <Link className="mt-2 block max-w-full break-words text-xs text-action underline" href={reviewConcernHref(m.meta.review_reference.id)}>
                            Review concern · {m.meta.review_reference.title}
                          </Link>
                        ) : null}
                        {m.meta?.research_receipt ? <ResearchReceipt receipt={m.meta.research_receipt} /> : null}
                        {m.role === "assistant" && m.meta ? (
                          <div className="mt-4 space-y-3 border-t border-slate-200 pt-4 dark:border-slate-800">
                            <ActualProcessSummary
                              message={m}
                              trace={m.meta.reasoning_run_id ? traceCache[m.meta.reasoning_run_id] : undefined}
                            />
                            <div className="flex flex-wrap gap-2 text-xs">
                              {m.meta.stance ? (
                                <span className="rounded-none border border-slate-200 px-3 py-1 dark:border-slate-700">
                                  Stance: {formatUserLabel(m.meta.stance)}
                                </span>
                              ) : null}
                              {m.meta.confidence_band ? (
                                <span className="rounded-none border border-slate-200 px-3 py-1 dark:border-slate-700">
                                  Confidence: {formatUserLabel(m.meta.confidence_band)}
                                </span>
                              ) : null}
                            </div>
                            {m.meta.actions && m.meta.actions.length > 0 ? (
                              <details className="rounded-lg border border-slate-200 px-3 py-2 dark:border-slate-800">
                                <summary className="cursor-pointer text-xs font-medium text-muted">
                                  Agent actions · {labelText(m.meta.actions.length)}
                                </summary>
                                <div className="mt-3 space-y-2">
                                {m.meta.actions.map((action, actionIndex) => (
                                  <div key={`${action.action_type}-${actionIndex}`} className="rounded-lg border border-slate-200 px-3 py-2 text-sm dark:border-slate-800">
                                    <p className="font-medium">{action.action_type.replaceAll("_", " ")}</p>
                                    <p className="mt-1 text-muted">{action.summary}</p>
                                  </div>
                                ))}
                                </div>
                              </details>
                            ) : null}
                            {m.meta.subagents && Object.keys(m.meta.subagents).length > 0 ? (
                              <details className="rounded-lg border border-slate-200 px-3 py-2 dark:border-slate-800">
                                <summary className="cursor-pointer text-xs font-medium text-muted">
                                  Independent analysis lenses · {labelText(Object.keys(m.meta.subagents).length)}
                                </summary>
                                <div className="mt-3 space-y-2">
                                {Object.entries(m.meta.subagents).map(([label, insight]) => (
                                  <div key={label} className="rounded-lg border border-slate-200 px-3 py-2 text-sm dark:border-slate-800">
                                    <p className="font-medium">{label.replaceAll("_", " ")}</p>
                                    <p className="mt-1 text-muted">{insight}</p>
                                  </div>
                                ))}
                                </div>
                              </details>
                            ) : null}
                            {m.meta.reasoning_run_id ? (
                              <div className="space-y-2">
                                <button
                                  type="button"
                                  onClick={() => void toggleTrace(m.meta!.reasoning_run_id!)}
                                  className="rounded-lg border border-slate-200 px-3 py-2 text-sm dark:border-slate-800"
                                >
                                  {openTraceRunId === m.meta.reasoning_run_id ? "Hide analysis detail" : "View analysis detail"}
                                </button>
                                {openTraceRunId === m.meta.reasoning_run_id ? (
                                  <ReasoningTraceCard trace={traceCache[m.meta.reasoning_run_id]} />
                                ) : null}
                              </div>
                            ) : null}
                          </div>
                        ) : null}
                      </div>
                    </div>
                  </div>
                )))}
                {isTyping ? <ChatTurnStatus key={activeJob?.job_id ?? "sending"} job={activeJob} connectionError={jobConnectionError} requestMessage={activeJobRequestMessage && !messages.some((message) => message.role === "user" && message.content.startsWith(activeJobRequestMessage)) ? activeJobRequestMessage : null} /> : null}
                {turnStopped && !isTyping ? <p role="status" className="flex items-center gap-2 py-3 text-sm text-muted"><ActivityIndicator state="cancelled" />Response stopped.</p> : null}
                <div ref={endRef} />
              </div>
            )}
          </div>

          <div className="shrink-0 border-t border-line bg-background/90 px-4 py-3 backdrop-blur sm:px-6">
            {linkedReport ? <button type="button" className="workspace-control" onClick={() => setOpenReport(linkedReport)}>Open autonomous review</button> : <form onSubmit={handleSubmit} className="w-full" onPointerDownCapture={() => {conversationChosenRef.current = true;}} onKeyDownCapture={(event) => {if (event.key !== "Tab") conversationChosenRef.current = true;}} onDragOver={(event) => {if (event.dataTransfer.types.includes("Files")) event.preventDefault();}} onDrop={(event) => {if (event.dataTransfer.files.length) {event.preventDefault(); conversationChosenRef.current = true; fileInputs.addFiles(event.dataTransfer.files);}}}>
              {sessionAttachments.length ? <label className="mb-2 flex items-center gap-2 text-xs text-muted"><input type="checkbox" checked={useSessionAttachments} disabled={isTyping} onChange={(event) => setUseSessionAttachments(event.target.checked)} /> Include files from this chat: {sessionAttachments.map((file) => file.name).join(", ")}</label> : null}
              <AttachmentDrafts files={fileInputs} />
              {evidenceId ? (
                <div aria-label="Referenced evidence" className="mb-2 flex flex-wrap items-center gap-x-3 gap-y-1 rounded border border-line bg-panel px-3 py-2 text-xs">
                  {referenceError ? <span role="alert" className="text-negative">{referenceError}</span>
                    : preview ? <span className="min-w-0 max-w-full break-words text-muted">{referenceChoice === undefined && previousReference?.id === evidenceId ? "Follow-ups ask about" : "Asking about"} <Link className="text-action underline" href={`/sources/evidence/${evidenceId}`}>{preview.title || "Open record"}</Link></span>
                    : <span role="status" className="text-muted">Opening evidence record…</span>}
                  {preview?.error ? <button type="button" className="text-action underline" onClick={() => { setReferencePreview(undefined); setReferenceRetry((attempt) => attempt + 1); }}>Retry</button> : null}
                  <button type="button" className="text-action underline disabled:opacity-50" disabled={isTyping} onClick={() => { setReferenceChoice(null); if (entry.evidenceId) router.replace("/chat", { scroll: false }); }}>Remove</button>
                </div>
              ) : null}
              {reviewId ? (
                <div aria-label="Referenced review concern" className="mb-2 rounded border border-line bg-panel px-3 py-2 text-xs">
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                    {reviewError ? <span role="alert" className="text-negative">{reviewError}</span>
                      : review ? <Link className="min-w-0 max-w-full break-words text-action underline" href={reviewConcernHref(review.id)}>Review concern · {review.title}</Link>
                      : <span role="status" className="text-muted">Opening review concern…</span>}
                    {reviewError && isRecordId(reviewId) ? <button type="button" className="text-action underline" onClick={() => { setReviewRead(undefined); setReviewRetry((attempt) => attempt + 1); }}>Retry</button> : null}
                    <button type="button" className="text-action underline disabled:opacity-50" disabled={isTyping} onClick={() => {
                      setReviewChoice(null);
                      if (entry.reviewItemId) {
                        if (input === entry.question) setInput("");
                        router.replace("/chat", { scroll: false });
                      }
                    }}>Remove concern</button>
                  </div>
                  {review && <details className="mt-1 text-muted">
                    <summary className="cursor-pointer">Why it was raised</summary>
                    <p className="mt-1 break-words">{review.summary}</p>
                    <p className="mt-1 break-words">{review.next_action}</p>
                  </details>}
                </div>
              ) : null}
              <div className="rounded-lg border border-line-strong bg-panel transition-[border-color,box-shadow] focus-within:border-action focus-within:ring-2 focus-within:ring-action/20">
                <textarea
                  ref={composerRef}
                  value={input}
                  onChange={(e) => {
                    editDraft(e.target.value);
                    resizeComposer(e.target.value);
                  }}
                  onKeyDown={handleComposerKeyDown}
                  onPaste={(event) => {
                    const pastedFiles = transferredFiles(event.clipboardData);
                    if (!pastedFiles.length) return;
                    event.preventDefault();
                    conversationChosenRef.current = true;
                    fileInputs.addFiles(pastedFiles);
                    const pasted = event.clipboardData.getData("text/plain");
                    if (pasted) {const field = event.currentTarget; const position = field.selectionStart; const next = input.slice(0, position) + pasted + input.slice(field.selectionEnd); editDraft(next); resizeComposer(next); window.requestAnimationFrame(() => field.setSelectionRange(position + pasted.length, position + pasted.length));}
                  }}
                  placeholder="Tell Prophet what you think, what changed, or what to analyze next..."
                  rows={1}
                  className="block max-h-[40dvh] min-h-[3.25rem] w-full resize-none overflow-y-auto border-0 bg-transparent px-4 pt-3 pb-1 text-base outline-none placeholder:text-muted"
                />
                <div className="flex min-h-11 items-center gap-1 px-2 pb-2">
                  <div className="flex items-center">
                    <AttachmentButton files={fileInputs} disabled={isTyping} />
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={executionActive}
                    disabled={!allowActionsLoaded || fileContextActive}
                    onClick={() => setAllowActions((current) => !current)}
                    title={fileContextActive ? "File questions only analyze the attached files." : "Allow Prophet to use enabled research and system actions for new turns"}
                    className="inline-flex items-center gap-2 rounded px-2 py-1.5 text-xs font-medium text-muted transition-colors hover:border-line-strong hover:text-foreground disabled:cursor-wait disabled:opacity-60"
                  >
                    <SwitchTrack on={executionActive} />
                    Agent actions
                    <span className="w-5 text-left text-muted">{executionActive ? "On" : "Off"}</span>
                  </button>
                  <ChatModelMenu value={modelChoice} onChange={chooseModel} disabled={isTyping} />
                  <div className="ml-auto flex min-w-0 items-center gap-2">
                    {activeJob && isActiveTurnJob(activeJob) ? (
                      <button type="button" onClick={() => { const pane = messagesScrollRef.current; if (pane) pane.scrollTop = pane.scrollHeight; }} className="truncate text-xs text-muted hover:text-foreground" aria-label="Back to current work">{chatActivity(activeJob, jobConnectionError).label} · Current work</button>
                    ) : null}
                    {isTyping ? <button
                      type="button"
                      aria-label={stoppingJobId ? "Stopping response" : activeJobId ? "Stop response" : "Sending question"}
                      title={activeJobId ? "Stop this response" : "Sending question"}
                      disabled={!activeJobId || Boolean(stoppingJobId)}
                      onClick={() => { if (activeJobId) void cancelJob(activeJobId); }}
                      className="inline-flex h-9 w-9 shrink-0 items-center justify-center border border-line-strong bg-panel text-foreground hover:bg-panel-muted disabled:opacity-60"
                    >{!activeJobId || stoppingJobId ? <ActivityIndicator state="working" /> : <Square className="h-3.5 w-3.5 fill-current" aria-hidden="true" />}</button> : <button
                      type="submit"
                      aria-label="Send message"
                      disabled={fileInputs.blocked || referenceBlocked || reviewBlocked || Boolean(activeJob && isActiveTurnJob(activeJob)) || !input.trim()}
                      className="inline-flex h-9 w-9 shrink-0 items-center justify-center bg-foreground text-background hover:opacity-80 disabled:opacity-40"
                    ><ArrowUp className="h-4 w-4" aria-hidden="true" /></button>}
                  </div>
                </div>
              </div>
            </form>}
          </div>
        </section>
      </main>
      {openReport ? <AutonomousReport key={openReport.session_id} report={openReport} onClose={() => setOpenReport(null)} onDiscuss={(summary) => {
        startNewChat();
        if (openReport.subject_id && openReport.subject_type) {
          setPinnedSubject({ subject_id: openReport.subject_id, subject_type: openReport.subject_type, subject_name: openReport.subject_name ?? undefined });
          setReferenceChoice(undefined);
          setReviewChoice(undefined);
        }
        const draft = `Follow up on Prophet’s autonomous review of ${openReport.subject_name ?? "this subject"}. What evidence supports the finding, and what is still uncertain?\n\nFinding to check: ${summary}`;
        setInput(draft);
        setOpenReport(null);
        window.requestAnimationFrame(() => { resizeComposer(draft); composerRef.current?.focus(); });
      }} /> : null}
      <dialog ref={answerDialog} onClose={() => setFocusedAnswer(null)} aria-labelledby="focused-answer-title" className="fixed inset-0 m-0 h-dvh max-h-none w-screen max-w-none border-none bg-background p-0 text-foreground backdrop:bg-background">
        {focusedAnswer ? (
          <div className="flex min-h-full flex-col">
            <div className="sticky top-0 z-10 flex items-center justify-between border-b border-line bg-background px-4 py-3 sm:px-8">
              <h2 id="focused-answer-title" className="font-semibold">Prophet answer</h2>
              <button type="button" className="workspace-control" onClick={() => answerDialog.current?.close()}><X size={16} aria-hidden="true" /> Close full screen</button>
            </div>
            <article className="w-full px-4 py-6 sm:px-8">
              <div className={ANSWER_TEXT_CLASS}><ReactMarkdown remarkPlugins={[remarkGfm]} components={ANSWER_COMPONENTS}>{focusedAnswer.content}</ReactMarkdown></div>
              <AttachmentReceipts attachments={focusedAnswer.meta?.attachments} />
              {focusedAnswer.meta?.rationale_summary ? <p className="mt-5 border-t border-line pt-4 text-sm"><strong>Rationale:</strong> {focusedAnswer.meta.rationale_summary}</p> : null}
              {focusedAnswer.meta?.research_receipt ? <ResearchReceipt receipt={focusedAnswer.meta.research_receipt} /> : null}
              {focusedAnswer.meta?.reasoning_run_id && traceCache[focusedAnswer.meta.reasoning_run_id] ? <details className="mt-5 border-t border-line pt-3"><summary className="cursor-pointer text-sm">Evidence and numerical checks</summary><CorroborationPanel summary={summarizeReasoningTrace(traceCache[focusedAnswer.meta.reasoning_run_id])} /></details> : null}
            </article>
          </div>
        ) : null}
      </dialog>
    </div>
  );
}

function AutonomousReviewList({ reviews, onOpen }: { reviews: AgentConversationSummary[]; onOpen: (review: AgentConversationSummary) => void }) {
  const [query, setQuery] = useState("");
  const [expandedGroup, setExpandedGroup] = useState<string | null>(null);
  const grouped = useMemo(() => {
    const groups = new Map<string, AgentConversationSummary[]>();
    const term = query.trim().toLowerCase();
    for (const report of reviews) {
      if (term && ![report.subject_name, report.title, report.autonomous_reason, report.latest_message_preview].some((text) => text?.toLowerCase().includes(term))) continue;
      const key = report.subject_id ? `${report.subject_type}:${report.subject_id}` : report.subject_name ?? report.title;
      const group = groups.get(key) ?? [];
      group.push(report);
      groups.set(key, group);
    }
    return [...groups.entries()];
  }, [query, reviews]);
  function reportButton(report: AgentConversationSummary, earlier = false) {
    return (
      <button key={report.session_id} type="button" className="block w-full border border-line p-3 text-left hover:border-line-strong" onClick={() => onOpen(report)}>
        <span className="flex flex-wrap items-baseline justify-between gap-2">
          <strong className="text-sm">{earlier ? "Earlier review" : report.subject_name ?? report.title}</strong>
          <time className="text-xs text-muted" dateTime={report.updated_at}>{formatTimestamp(report.updated_at)}</time>
        </span>
        {report.autonomous_reason ? <span className="mt-1 line-clamp-2 text-xs text-muted">{report.autonomous_reason}</span> : null}
        {report.latest_message_preview ? <span className="mt-2 line-clamp-2 text-xs text-muted">{stripInternalReasoningBlock(report.latest_message_preview)}</span> : null}
      </button>
    );
  }
  return (
    <div className="min-h-0 flex-1 space-y-2 overflow-y-auto p-3">
      <p className="text-xs text-muted">Latest finding for each subject. Open it to see why Prophet looked and what it found.</p>
      {reviews.length ? <input value={query} onChange={(event) => setQuery(event.target.value)} aria-label="Search autonomous findings" placeholder="Search findings" className="w-full border border-line bg-background px-2 py-2 text-sm" /> : null}
      {!grouped.length ? <p className="text-sm text-muted">{reviews.length ? "No findings match this search." : "No saved autonomous reviews yet."}</p> : null}
      {grouped.map(([key, group]) => {
        const [latest, ...earlier] = group;
        return (
          <div key={key} className="space-y-1">
            {reportButton(latest)}
            {earlier.length ? <button type="button" aria-expanded={expandedGroup === key} className="w-full py-1 text-left text-xs text-action" onClick={() => setExpandedGroup(expandedGroup === key ? null : key)}>
              {expandedGroup === key ? "Hide earlier reviews" : `Show ${earlier.length} earlier ${earlier.length === 1 ? "review" : "reviews"}`}
            </button> : null}
            {expandedGroup === key ? <div className="space-y-1 border-l border-line pl-2">{earlier.map((report) => reportButton(report, true))}</div> : null}
          </div>
        );
      })}
    </div>
  );
}

function AutonomousReport({
  report,
  onClose,
  onDiscuss,
}: {
  report: AgentConversationSummary;
  onClose: () => void;
  onDiscuss: (summary: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [finding, setFinding] = useState<AgentConversationHistory["entries"][number] | null>(null);
  const [trace, setTrace] = useState<ReasoningTrace | null>(null);
  const [traceError, setTraceError] = useState(false);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  useLayoutEffect(() => { dialog.current?.showModal(); }, []);
  useEffect(() => {
    const controller = new AbortController();
    void apiFetch<AgentConversationHistory>(`/agent/history?session_id=${report.session_id}`, { signal: controller.signal })
      .then((history) => {
        if (controller.signal.aborted) return;
        setFinding(history.entries.find((entry) => entry.role === "assistant" && !entry.is_artifact) ?? null);
        setState("ready");
      }, () => { if (!controller.signal.aborted) setState("error"); });
    return () => controller.abort();
  }, [report.session_id]);
  useEffect(() => {
    const controller = new AbortController();
    if (finding?.reasoning_run_id) {
      void apiFetch<ReasoningTrace>(`/reasoning/runs/${finding.reasoning_run_id}`, { signal: controller.signal })
        .then((loaded) => { if (!controller.signal.aborted) setTrace(loaded); }, () => { if (!controller.signal.aborted) setTraceError(true); });
    }
    return () => controller.abort();
  }, [finding?.reasoning_run_id]);
  const summary = finding ? stripInternalReasoningBlock(finding.content) : "";
  return (
    <dialog ref={dialog} onClose={onClose} aria-labelledby="autonomous-report-title"
      className="fixed inset-0 m-0 h-dvh max-h-none w-screen max-w-none border-none bg-background p-0 text-foreground backdrop:bg-background">
      <article className="min-h-full w-full px-4 py-5 sm:px-8">
        <header className="mb-5 flex flex-wrap items-start justify-between gap-3 border-b border-line pb-4">
          <div>
            <p className="text-xs font-semibold text-muted">Autonomous finding · {labelText(formatTimestamp(report.updated_at))}</p>
            <h2 id="autonomous-report-title" className="mt-1 text-xl font-semibold">{report.subject_name ?? report.title}</h2>
          </div>
          <button type="button" className="workspace-control" onClick={() => dialog.current?.close()}><X size={15} aria-hidden="true" /> Close review</button>
        </header>
        {report.autonomous_reason ? <p className="mb-4 border-l-2 border-line-strong pl-3 text-sm"><strong>Why Prophet looked:</strong> {report.autonomous_reason}</p> : null}
        {state !== "ready" || !finding ? (
          <p role="status" className="text-sm text-muted">{state === "loading" ? "Loading the saved review…" : state === "error" ? "The saved review could not be loaded. Close and reopen it to retry." : "No completed finding was saved for this review."}</p>
        ) : (
          <>
            <div className={ANSWER_TEXT_CLASS}><ReactMarkdown remarkPlugins={[remarkGfm]} components={ANSWER_COMPONENTS}>{summary}</ReactMarkdown></div>
            {finding.rationale_summary ? <p className="mt-4 text-sm"><strong>Rationale:</strong> {finding.rationale_summary}</p> : null}
            {finding.research_receipt ? <ResearchReceipt receipt={finding.research_receipt} /> : null}
            {finding.reasoning_run_id ? <details className="mt-5 border-t border-line pt-3"><summary className="cursor-pointer text-sm">Evidence and numerical checks</summary>{trace ? <CorroborationPanel summary={summarizeReasoningTrace(trace)} /> : <p className="mt-2 text-sm text-muted">{traceError ? "The saved audit could not be loaded. Reopen this review to retry." : "Loading the saved audit…"}</p>}</details> : null}
            <div className="mt-5 flex flex-wrap gap-2 border-t border-line pt-4">
              <button type="button" className="workspace-control" onClick={() => onDiscuss(summary.replace(/\s+/g, " ").slice(0, 480))}>Discuss in a new chat</button>
              <Link href="/activity" className="workspace-control">See Activity</Link>
            </div>
          </>
        )}
      </article>
    </dialog>
  );
}

function ReasoningTraceCard({ trace }: { trace?: ReasoningTrace }) {
  if (!trace) {
    return (
      <div className="rounded-lg border border-slate-200 px-3 py-3 text-sm text-slate-500 dark:border-slate-800 dark:text-slate-400">
        Loading trace...
      </div>
    );
  }

  const {
    stance,
    confidenceBand,
    thesisSummary,
    reasoningText,
    strengthen,
    falsify,
    contradictions,
    gapFlags,
    retrievalLayers,
    researchPlan,
    answerability,
    alternativeHypotheses,
  } =
    summarizeReasoningTrace(trace);

  return (
    <div className="space-y-3 rounded-lg border border-slate-200 px-3 py-3 text-sm dark:border-slate-800">
      <div className="flex flex-wrap gap-2 text-xs">
        <span className="rounded-none border border-slate-200 px-2 py-1 dark:border-slate-800">{formatUserLabel(trace.run_type)}</span>
        <span className="rounded-none border border-slate-200 px-2 py-1 dark:border-slate-800">{formatModelUsedLabel(trace.model_used)}{trace.model_version ? ` · ${trace.model_version}` : ""}</span>
        <span className="rounded-none border border-slate-200 px-2 py-1 dark:border-slate-800">{trace.input_tokens ?? 0} in</span>
        <span className="rounded-none border border-slate-200 px-2 py-1 dark:border-slate-800">{trace.output_tokens ?? 0} out</span>
        <span className="rounded-none border border-slate-200 px-2 py-1 dark:border-slate-800">{trace.duration_ms ?? 0}ms</span>
      </div>
      {researchPlan ? (
        <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="font-medium">Question research plan</p>
            <span className="rounded-none border border-slate-200 px-2 py-1 text-xs dark:border-slate-800">
              {formatUserLabel(researchPlan.mode)}
            </span>
          </div>
          {researchPlan.objective ? (
            <p className="mt-2 text-muted">{researchPlan.objective}</p>
          ) : null}
          {researchPlan.informationNeeds.length > 0 ? (
            <ul className="mt-2 list-disc space-y-1 pl-5 text-muted">
              {researchPlan.informationNeeds.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          ) : null}
          <p className="mt-2 text-xs text-muted">
            {researchPlan.externalRequired ? "External check required" : "Stored context may be sufficient"}
            {researchPlan.portfolioRole
              ? ` · portfolio ${formatUserLabel(researchPlan.portfolioRole)}`
              : ""}
          </p>
        </div>
      ) : null}
      {trace.evidence_packet ? (
        <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
          <p className="font-medium">Evidence packet</p>
          <p className="mt-1 text-muted">
            direct {trace.evidence_packet.direct_evidence_count} · connected {trace.evidence_packet.connected_evidence_count} · historical {trace.evidence_packet.historical_evidence_count} · contradiction {trace.evidence_packet.contradiction_evidence_count}
          </p>
          {trace.evidence_packet.gap_flags.length > 0 ? (
            <p className="mt-1 text-muted">gaps: {trace.evidence_packet.gap_flags.join(", ")}</p>
          ) : null}
          <EvidenceSourceList sources={trace.evidence_packet.sources ?? []} />
        </div>
      ) : null}
      <CorroborationPanel summary={summarizeReasoningTrace(trace)} />
      {answerability ? (
        <div
          className={`rounded-lg border p-3 ${
            answerability.status === "adequate"
              ? "border-emerald-300 bg-emerald-50/50 dark:border-emerald-900 dark:bg-emerald-950/20"
              : "border-amber-300 bg-amber-50/60 dark:border-amber-900 dark:bg-amber-950/20"
          }`}
        >
          <p className="text-xs font-medium text-muted">
            Question scope · {labelText(formatUserLabel(answerability.status))}
          </p>
          {answerability.reason ? <p className="mt-2">{answerability.reason}</p> : null}
          {answerability.missingInformation.length > 0 ? (
            <ul className="mt-2 list-disc space-y-1 pl-5 text-muted">
              {answerability.missingInformation.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
        <p className="font-medium">Readable summary</p>
        <div className="mt-2 space-y-3 text-sm text-muted">
          {thesisSummary ? <p>{thesisSummary}</p> : null}
          {reasoningText ? (
            <p className="rounded-lg bg-slate-50 px-3 py-2 dark:bg-slate-900/40">{reasoningText}</p>
          ) : null}
          <div className="flex flex-wrap gap-2 text-xs">
            {stance ? (
              <span className="rounded-none border border-slate-200 px-2 py-1 dark:border-slate-800">
                stance {formatUserLabel(stance)}
              </span>
            ) : null}
            {confidenceBand ? (
              <span className="rounded-none border border-slate-200 px-2 py-1 dark:border-slate-800">
                confidence {formatUserLabel(confidenceBand)}
              </span>
            ) : null}
          </div>
          {strengthen.length > 0 ? (
            <div>
              <p className="text-xs font-medium text-muted">
                What would strengthen this view
              </p>
              <ul className="mt-2 list-disc space-y-1 pl-5">
                {strengthen.slice(0, 4).map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {gapFlags.length > 0 ? (
            <div>
              <p className="text-xs font-medium text-muted">
                What looks thin or missing
              </p>
              <div className="mt-2 flex flex-wrap gap-2">
                {gapFlags.slice(0, 5).map((item) => (
                  <span
                    key={item}
                    className="rounded-none border border-amber-300/60 bg-amber-50 px-2 py-1 text-xs text-amber-800 dark:border-amber-700/60 dark:bg-amber-950/30 dark:text-amber-200"
                  >
                    {formatUserLabel(item)}
                  </span>
                ))}
              </div>
            </div>
          ) : null}
          {falsify.length > 0 ? (
            <div>
              <p className="text-xs font-medium text-muted">
                What would change the conclusion
              </p>
              <ul className="mt-2 list-disc space-y-1 pl-5">
                {falsify.slice(0, 4).map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {retrievalLayers.length > 0 ? (
            <div>
              <p className="text-xs font-medium text-muted">
                Retrieval path
              </p>
              <div className="mt-2 flex flex-wrap gap-2">
                {retrievalLayers.map((item) => (
                  <span
                    key={item}
                    className="rounded-none border border-slate-200 px-2 py-1 text-xs dark:border-slate-800"
                  >
                    {formatUserLabel(item)}
                  </span>
                ))}
              </div>
            </div>
          ) : null}
          {contradictions.length > 0 ? (
            <div>
              <p className="text-xs font-medium text-muted">
                Active contradictions
              </p>
              <ul className="mt-2 list-disc space-y-1 pl-5">
                {contradictions.slice(0, 4).map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {alternativeHypotheses.length > 0 ? (
            <div>
              <p className="text-xs font-medium text-muted">
                Alternative explanations
              </p>
              <div className="mt-2 space-y-2">
                {alternativeHypotheses.slice(0, 4).map((item, index) => (
                  <div key={`${item.hypothesis}-${index}`} className="rounded-lg border border-slate-200 p-2 dark:border-slate-800">
                    <p>{item.hypothesis}</p>
                    {item.decisiveTest ? (
                      <p className="mt-1 text-xs text-muted">Test: {item.decisiveTest}</p>
                    ) : null}
                  </div>
                ))}
              </div>
            </div>
          ) : null}
        </div>
        <DeferredDisclosure title="Structured analysis record" className="mt-3 border border-dashed border-line px-3 py-2">
          <p className="mt-2 text-xs text-muted">
            Auditable evidence, assumptions, alternatives, scope checks, and actions. This is not a private token-by-token thought stream.
          </p>
          <RecordFields value={trace.structured_output_json} raw />
        </DeferredDisclosure>
      </div>
      {trace.critique ? (
        <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
          <p className="font-medium">Critique</p>
          <p className="mt-1 text-muted">{trace.critique.critique_text}</p>
          {trace.critique.issues_found.length > 0 ? (
            <p className="mt-1 text-muted">issues: {trace.critique.issues_found.join(" | ")}</p>
          ) : null}
        </div>
      ) : (
        <div className="rounded-lg border border-slate-200 p-3 text-slate-500 dark:border-slate-800 dark:text-slate-400">
          No critique stored for this interactive turn.
        </div>
      )}
    </div>
  );
}

function EvidenceSourceList({
  sources,
  compact = false,
}: {
  sources: NonNullable<ReasoningTrace["evidence_packet"]>["sources"];
  compact?: boolean;
}) {
  if (sources.length === 0) {
    return (
      <p className="mt-2 text-xs text-slate-400">
        No attributable source receipt is available for the stored packet items.
      </p>
    );
  }

  return (
    <details className="mt-3 border-t border-slate-200 pt-3 dark:border-slate-800" open={!compact}>
      <summary className="cursor-pointer text-xs font-medium text-muted">
        {sources.length} attributable source {sources.length === 1 ? "record" : "records"}
      </summary>
      <div className="mt-3 max-h-80 divide-y divide-slate-200 overflow-y-auto pr-1 dark:divide-slate-800">
        {sources.map((source) => (
          <div key={source.raw_evidence_id} className="py-3 first:pt-0 last:pb-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-semibold text-slate-800 dark:text-slate-100">{source.source_name}</span>
              <span className="rounded border border-slate-200 px-1.5 py-0.5 text-xs text-slate-500 dark:border-slate-700 dark:text-slate-400">
                {labelText(readableMachineText(source.origin_label) || source.source_type.replaceAll("_", " "))}
              </span>
              {source.evidence_roles.map((role) => (
                <span key={role} className="text-xs font-medium text-action">
                  {labelText(role)}
                </span>
              ))}
            </div>
            {source.title ? (
              <p className="mt-1 line-clamp-2 text-xs leading-relaxed text-muted">{source.title}</p>
            ) : null}
            <div className="mt-2">
              <SourceProvenanceLinks
                evidenceId={source.raw_evidence_id}
                sourceName={source.source_name}
                sourceType={source.source_type}
                url={source.url}
                urlKind={source.url_kind}
                compact
                showUnavailable
              />
            </div>
          </div>
        ))}
      </div>
    </details>
  );
}

function ActualProcessSummary({
  message,
  trace,
}: {
  message: Message;
  trace?: ReasoningTrace;
}) {
  // A conversational reply used no evidence; there is nothing to audit.
  if (!message.meta || message.meta.process_mode === "conversation") return null;
  const summary = summarizeReasoningTrace(trace);
  const displayedThesis = summary.thesisSummary ?? message.meta.thesis_summary ?? null;
  const displayedStance = summary.stance ?? message.meta.stance ?? null;
  const displayedConfidence = summary.confidenceBand ?? message.meta.confidence_band ?? null;
  const displayedRationale = message.meta.rationale_summary ?? null;
  const fileAnswer = ["attached_files", "attached_text"].includes(message.meta.process_mode ?? "");
  const sourceFeedbackSummary = message.meta.source_feedback_influence?.summary ?? null;
  const historicalLens = (message.meta.historical_analogy_lenses ?? []).find(
    (lens) => lens?.name || lens?.what_rhymes || lens?.dominant_channel_test,
  );
  const nextBestStep = summary.strengthen[0] ?? null;

  return (
    <details className="rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-3 text-sm dark:border-slate-800 dark:bg-slate-950/40">
      <summary className="flex cursor-pointer list-none items-center justify-between gap-3 text-xs font-medium text-muted">
        <span>{fileAnswer ? "File evidence" : "Sources and confidence"}</span>
        {labelText(displayedConfidence ? (
          <span className="rounded-none border border-slate-200 px-2 py-1 text-xs dark:border-slate-700">
            {formatUserLabel(displayedConfidence)}
          </span>
        ) : null)}
      </summary>
      <div className="mt-3 space-y-3">
      <p className="text-xs text-muted">{fileAnswer ? "Based on the supplied files and provisional visual readings." : "Check the original evidence and its dates before relying on this answer."}</p>
      <div className="space-y-1 text-muted">
        {message.meta.process_mode ? (
          <p>analysis path: {formatUserLabel(message.meta.process_mode)}</p>
        ) : null}
        {message.meta.resolution_reason ? <p>{message.meta.resolution_reason}</p> : null}
        {displayedRationale ? <p>{displayedRationale}</p> : null}
        {sourceFeedbackSummary ? <p>source feedback: {sourceFeedbackSummary}</p> : null}
        {trace ? (
          <details className="pt-1">
            <summary className="cursor-pointer text-xs text-slate-400">
              Technical trace
            </summary>
            <p className="mt-1">
              execution {formatModelUsedLabel(trace.model_used)}{trace.model_version ? ` · ${trace.model_version}` : ""} · {trace.duration_ms ?? 0}ms · {trace.input_tokens ?? 0} in · {trace.output_tokens ?? 0} out
            </p>
          </details>
        ) : null}
        {trace?.evidence_packet ? (
          <>
            <p>
              evidence used: direct {trace.evidence_packet.direct_evidence_count}, connected {trace.evidence_packet.connected_evidence_count}, historical {trace.evidence_packet.historical_evidence_count}, contradiction {trace.evidence_packet.contradiction_evidence_count}
            </p>
            <EvidenceSourceList
              sources={trace.evidence_packet.sources ?? []}
              compact
            />
          </>
        ) : null}
      </div>
      {summary.researchPlan ? (
        <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-xs font-medium text-muted">
              Research scope
            </p>
            <span className="text-xs text-muted">
              {formatUserLabel(summary.researchPlan.mode)}
            </span>
          </div>
          {summary.researchPlan.objective ? (
            <p className="mt-2 text-foreground">
              {summary.researchPlan.objective}
            </p>
          ) : null}
          {summary.researchPlan.informationNeeds.length > 0 ? (
            <ul className="mt-2 list-disc space-y-1 pl-5 text-muted">
              {summary.researchPlan.informationNeeds.slice(0, 4).map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      {summary.answerability ? (
        <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
          <p className="text-xs font-medium text-muted">
            Scope verdict · {labelText(formatUserLabel(summary.answerability.status))}
          </p>
          {summary.answerability.reason ? (
            <p className="mt-2 text-foreground">
              {summary.answerability.reason}
            </p>
          ) : null}
        </div>
      ) : null}
      <CorroborationPanel summary={summary} />
      {historicalLens ? (
        <div className="mt-3 rounded-lg border border-slate-200 p-3 dark:border-slate-800">
          <p className="text-xs font-medium text-muted">
            Historical rhyme
          </p>
          <p className="mt-2 font-medium text-slate-800 dark:text-slate-100">
            {[historicalLens.name, historicalLens.period].filter(Boolean).join(" · ")}
          </p>
          <div className="mt-2 space-y-2 text-muted">
            {historicalLens.lens_use_policy ? <p>Use policy: {historicalLens.lens_use_policy}</p> : null}
            {historicalLens.current_application_prompt ? (
              <p>Application prompt: {historicalLens.current_application_prompt}</p>
            ) : null}
            {historicalLens.what_rhymes ? <p>What rhymes: {historicalLens.what_rhymes}</p> : null}
            {historicalLens.dominant_channel_test ? (
              <p>Channel test: {historicalLens.dominant_channel_test}</p>
            ) : null}
            {historicalLens.where_analogy_breaks ? (
              <p>What would break it: {historicalLens.where_analogy_breaks}</p>
            ) : null}
            {historicalLens.portfolio_transmission ? (
              <p>Portfolio tie-in: {historicalLens.portfolio_transmission}</p>
            ) : null}
            {historicalLens.best_next_check ? <p>Next check: {historicalLens.best_next_check}</p> : null}
            {historicalLens.investor_questions?.length ? (
              <div>
                <p>Open investor questions:</p>
                <ul className="mt-1 list-disc space-y-1 pl-5">
                  {historicalLens.investor_questions.slice(0, 4).map((question) => (
                    <li key={question}>{question}</li>
                  ))}
                </ul>
              </div>
            ) : null}
          </div>
        </div>
      ) : null}
      {displayedThesis || summary.gapFlags.length > 0 || nextBestStep ? (
        <div className="mt-3 grid gap-3 md:grid-cols-3">
          {displayedThesis ? (
            <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
              <p className="text-xs font-medium text-muted">
                Current read
              </p>
              <p className="mt-2 text-foreground">{displayedThesis}</p>
              {(displayedStance || displayedConfidence) ? (
                <p className="mt-2 text-xs text-muted">
                  {[displayedStance ? `stance ${formatUserLabel(displayedStance)}` : null, displayedConfidence ? `confidence ${formatUserLabel(displayedConfidence)}` : null]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
              ) : null}
            </div>
          ) : null}
          {summary.gapFlags.length > 0 ? (
            <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
              <p className="text-xs font-medium text-muted">
                Missing or thin
              </p>
              <ul className="mt-2 space-y-1 text-foreground">
                {summary.gapFlags.slice(0, 3).map((item) => (
                  <li key={item}>• {formatUserLabel(item)}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {nextBestStep ? (
            <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
              <p className="text-xs font-medium text-muted">
                Best next check
              </p>
              <p className="mt-2 text-foreground">{nextBestStep}</p>
            </div>
          ) : null}
        </div>
      ) : null}
      </div>
    </details>
  );
}
