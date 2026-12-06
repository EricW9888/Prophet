"use client";

import { labelText } from "@/lib/formatting";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { AlertTriangle, ArrowLeft, CheckCircle2, Clock3, ExternalLink, RotateCcw } from "lucide-react";

import WorkspaceState from "@/components/WorkspaceState";
import HintMarker from "@/components/HintMarker";
import { evidenceProcessingTone as processingTone } from "@/lib/evidence-state";
import EvidenceTranslationPanel from "@/components/EvidenceTranslationPanel";
import { safeExternalUrl } from "@/components/SourceProvenanceLinks";
import { apiFetch, EvidenceProcessingState, SourceEvidenceDetail } from "@/lib/api";
import { formatUserLabel } from "@/lib/formatting";
import { normalizeSourceOrigin } from "@/lib/sourceOrigin";
import { researchHref } from "@/lib/workflows";

export default function EvidenceReceipt({ evidenceId }: { evidenceId: string }) {
  return <Receipt key={evidenceId} evidenceId={evidenceId} />;
}

function Receipt({ evidenceId }: { evidenceId: string }) {
  const [receipt, setReceipt] = useState<SourceEvidenceDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [retrying, setRetrying] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [refreshVersion, setRefreshVersion] = useState(0);
  const primaryFilingUrl = safeExternalUrl(receipt?.primary_filing_url);
  const originalUrl = safeExternalUrl(receipt?.url);

  useEffect(() => {
    async function loadReceipt() {
      if (!evidenceId) return;
      try {
        setLoading(true);
        setReceipt(await apiFetch<SourceEvidenceDetail>(`/sources/evidence/${evidenceId}`));
        setError(null);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Unable to load evidence receipt.");
      } finally {
        setLoading(false);
      }
    }

    void loadReceipt();
  }, [evidenceId, refreshVersion]);

  const metadataRows = useMemo(() => evidenceMetadataRows(receipt?.metadata), [receipt?.metadata]);
  const origin = useMemo(() => normalizeSourceOrigin(receipt), [receipt]);
  const promotion = receipt?.metadata.knowledge_promotion_status;
  const assessment = receipt?.metadata.relevance_assessment;
  const excluded = promotion === "quarantined" || promotion === "reextraction_required";
  const relevanceReason = assessment && typeof assessment === "object" && "reason" in assessment && typeof assessment.reason === "string"
    ? assessment.reason
    : null;
  const intendedSubject = receipt?.metadata.subject_name;

  async function queueRetry() {
    if (!evidenceId) return;
    try {
      setRetrying(true);
      setActionError(null);
      await apiFetch(`/sources/evidence/${evidenceId}/retry-extraction`, {
        method: "POST",
      });
      setReceipt(await apiFetch<SourceEvidenceDetail>(`/sources/evidence/${evidenceId}`));
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Unable to schedule extraction retry.");
    } finally {
      setRetrying(false);
    }
  }

  return (
    <div className="workspace-frame py-6">
      <Link href="/sources" className="mb-6 inline-flex items-center gap-2 text-sm font-semibold text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-100">
        <ArrowLeft className="h-4 w-4" />
        Sources
      </Link>

      {loading ? (
        <WorkspaceState kind="loading" title="Loading source receipt" description="Reading the retained source and processing state." />
      ) : error || !receipt ? (
        <WorkspaceState kind="error" title="Source receipt is unavailable" description={error ?? "Evidence receipt not found."} actionLabel="Retry" onAction={() => setRefreshVersion(value => value + 1)} />
      ) : (
        <div className="space-y-6">
          <section className="rounded-lg border border-line bg-panel p-6">
            <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
              <div className="min-w-0">
                <div className="mb-3 flex flex-wrap items-center gap-2">
                  <StatusPill>{formatUserLabel(receipt.source_item_type)}</StatusPill>
                  <StatusPill>{receipt.source_name}</StatusPill>
                  <OriginPill kind={origin.origin_kind}>{origin.origin_label}</OriginPill>
                  <StatusPill tone={processingTone(receipt.processing?.overall_status)}>
                    {receipt.processing?.overall_status.replaceAll("_", " ") || (receipt.is_processed ? "processed" : "pending")}
                  </StatusPill>
                </div>
                <h1 className="text-2xl font-black tracking-tight sm:text-3xl">
                  {receipt.title || "Untitled evidence receipt"}
                </h1>
                <p className="mt-2 text-sm text-muted">
                  Evidence ID {receipt.id}
                </p>
              </div>
              <div className="flex flex-wrap gap-2">
              <Link href={researchHref(null, "", receipt.id)} className="workspace-control">
                Ask about this evidence
              </Link>
              {primaryFilingUrl ? (
                <a href={primaryFilingUrl} target="_blank" rel="noreferrer" className="workspace-control font-semibold text-action">
                  Read primary filing
                  <ExternalLink className="h-4 w-4" aria-hidden="true" />
                </a>
              ) : null}
              {originalUrl ? (
                <a
                  href={originalUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex shrink-0 items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 text-sm font-semibold text-slate-600 hover:border-slate-300 hover:text-slate-900 dark:border-slate-800 dark:text-slate-300 dark:hover:border-slate-700"
                >
                  {primaryFilingUrl ? "Filing index" : "Open source"}
                  <ExternalLink className="h-4 w-4" />
                </a>
              ) : null}
              </div>
            </div>

            {excluded ? (
              <section aria-label="Relevance decision" className="mt-4 border-l-2 border-caution pl-3 text-sm">
                <h2 className="font-semibold">Excluded from active knowledge</h2>
                {typeof intendedSubject === "string" && intendedSubject ? <p className="mt-1 text-muted">Research target · {intendedSubject}</p> : null}
                <p className="mt-1 text-muted">{relevanceReason || "The source is retained for inspection."}</p>
              </section>
            ) : null}

            <div className="mt-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <ReceiptMetric label="Source type" value={formatUserLabel(receipt.source_type)} />
              <ReceiptMetric label="Origin" value={origin.origin_label} />
              <ReceiptMetric label="Author" value={receipt.author || "Unknown"} />
              <ReceiptMetric label="Public time" value={formatReceiptDate(receipt.public_time)} />
              <ReceiptMetric label="Event time" value={formatReceiptDate(receipt.event_time)} />
            </div>
          </section>

          <ProcessingLifecycle
            processing={receipt.processing}
            retrying={retrying}
            actionError={actionError}
            onRetry={() => void queueRetry()}
          />

          <section className="grid gap-6 lg:grid-cols-[1.1fr_0.9fr]">
            <div className="rounded-lg border border-line bg-panel p-6">
              <h2 className="text-sm font-bold text-muted">
                Source excerpt
              </h2>
              <div className="mt-4 whitespace-pre-wrap break-words rounded-lg border border-slate-100 bg-slate-50 p-4 text-sm leading-relaxed text-slate-700 dark:border-slate-800 dark:bg-slate-950 dark:text-slate-300">
                {receipt.source_item_excerpt || "No source excerpt is attached to this receipt yet."}
              </div>
              {receipt.source_item_summary && receipt.source_item_summary !== receipt.source_item_excerpt ? (
                <details className="mt-4 border-t border-line pt-3 text-sm">
                  <summary className="cursor-pointer font-semibold">Prophet’s stored summary</summary>
                  <p className="mt-3 whitespace-pre-wrap break-words text-muted">{receipt.source_item_summary}</p>
                </details>
              ) : null}
            </div>

            <div className="rounded-lg border border-line bg-panel p-6">
              <h2 className="text-sm font-bold text-muted">
                Provenance metadata
              </h2>
              <div className="mt-4 space-y-2">
                <MetadataRow label="External ID" value={receipt.external_id} />
                <MetadataRow label="Origin detail" value={origin.origin_detail} />
                {typeof receipt.metadata.search_title === "string" && receipt.metadata.search_title !== receipt.title ? (
                  <MetadataRow label="Found while researching" value={receipt.metadata.search_title} />
                ) : null}
                <MetadataRow label="Captured content" value={captureDescription(receipt.metadata)} />
                <MetadataRow label="Ingested" value={formatReceiptDate(receipt.ingest_time)} />
                <MetadataRow label="Action eligible" value={formatReceiptDate(receipt.eligible_action_time)} />
                <MetadataRow label="Processing" value={formatUserLabel(receipt.source_item_processing_status)} />
                {metadataRows.map((row) => (
                  <MetadataRow key={row.label} label={formatUserLabel(row.label)} value={row.value} />
                ))}
              </div>
            </div>
          </section>
          <details className="rounded-lg border border-line bg-panel p-4">
            <summary className="cursor-pointer text-sm font-semibold">Original text and translated source view</summary>
            <div className="mt-4"><EvidenceTranslationPanel key={evidenceId} evidenceId={evidenceId} /></div>
          </details>
        </div>
      )}
    </div>
  );
}

function ProcessingLifecycle({
  processing,
  retrying,
  actionError,
  onRetry,
}: {
  processing?: EvidenceProcessingState | null;
  retrying: boolean;
  actionError: string | null;
  onRetry: () => void;
}) {
  if (!processing) return null;
  const stages = [
    { label: "Source content", status: processing.content_status },
    { label: "Transcript", status: processing.transcript_status },
    { label: "Structured extraction", status: processing.extraction_status },
    { label: "Investment objects", status: processing.investment_object_status },
    { label: "Temporary media cleanup", status: processing.cleanup_status },
  ];
  const canRetry = ["retry_scheduled", "retry_exhausted", "blocked_missing_content"].includes(processing.extraction_status);
  const textCoverage = processing.source_text_coverage;

  return (
    <section className="rounded-lg border border-line bg-panel p-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <h2 className="text-sm font-bold text-muted">
            Evidence processing
          </h2>
          <p className="mt-2 max-w-3xl text-sm leading-6 text-muted">
            The source transcript remains stored independently from model extraction. A provider failure pauses only the failed stage; it does not download or transcribe the source again.
          </p>
        </div>
        {canRetry ? (
          <button
            type="button"
            onClick={onRetry}
            disabled={retrying}
            className="inline-flex min-h-10 shrink-0 items-center justify-center gap-2 rounded-lg border border-amber-300 px-3 py-2 text-sm font-semibold text-amber-800 disabled:opacity-50 dark:border-amber-800 dark:text-amber-200"
          >
            <RotateCcw className={`h-4 w-4 ${retrying ? "animate-spin" : ""}`} />
            {retrying ? "Scheduling..." : "Queue retry now"}
          </button>
        ) : null}
      </div>

      <div className="mt-5 grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        {stages.map((stage) => (
          <ProcessingStage key={stage.label} label={stage.label} status={stage.status} />
        ))}
        {processing.subject_refresh_status ? (
          <ProcessingStage label="Subject analysis" status={processing.subject_refresh_status} />
        ) : null}
      </div>

      <div className="mt-4 border border-line p-3 text-sm" aria-label="Source text coverage">
        <div className="flex items-center gap-2">
          <p className="font-semibold">
            {textCoverage?.status === "all_text_submitted" ? "All stored text submitted for extraction" : textCoverage?.status === "partial" ? "Source text partly inspected" : "Source text coverage unknown"}
          </p>
          <HintMarker label="What source text coverage means">
            Which stored text was sent to the model. Facts in it may still have been missed, and images or material that couldn’t be fetched were not read.
          </HintMarker>
        </div>
        {textCoverage?.document_chars != null && (
          <p className="mt-1 text-muted">
            {textCoverage.submitted_chars?.toLocaleString() ?? 0} of {textCoverage.document_chars.toLocaleString()} characters · {textCoverage.windows?.length ?? 0} completed windows
            {textCoverage.remaining_chars ? ` · ${textCoverage.remaining_chars.toLocaleString()} characters remain` : ""}.
          </p>
        )}
      </div>

      <div className="mt-4 grid gap-3 text-sm sm:grid-cols-2 lg:grid-cols-4">
        <ReceiptMetric label="Attempts this cycle" value={String(processing.extraction_attempt_count)} />
        <ReceiptMetric label="Objects stored" value={String(processing.persisted_object_count)} />
        <ReceiptMetric label="Next retry" value={formatReceiptDate(processing.next_extraction_attempt_at)} />
        <ReceiptMetric label="Extraction completed" value={formatReceiptDate(processing.extraction_completed_at)} />
      </div>
      {processing.next_action ? (
        <p className="mt-4 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:border-amber-900 dark:bg-amber-950/20 dark:text-amber-200">
          {processing.next_action}
        </p>
      ) : null}
      {processing.last_error ? (
        <p className="mt-3 break-words rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800 dark:border-rose-900 dark:bg-rose-950/20 dark:text-rose-200">
          Last extraction error: {processing.last_error}
        </p>
      ) : null}
      {actionError ? (
        <p className="mt-3 break-words rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800 dark:border-rose-900 dark:bg-rose-950/20 dark:text-rose-200">
          {actionError}
        </p>
      ) : null}
    </section>
  );
}

function ProcessingStage({ label, status }: { label: string; status: string }) {
  const tone = processingTone(status);
  const Icon = tone === "good" ? CheckCircle2 : ["bad", "warning"].includes(tone) ? AlertTriangle : Clock3;
  const styles =
    tone === "good"
      ? "border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-900 dark:bg-emerald-950/20 dark:text-emerald-200"
      : tone === "bad"
      ? "border-rose-200 bg-rose-50 text-rose-800 dark:border-rose-900 dark:bg-rose-950/20 dark:text-rose-200"
      : tone === "warning"
      ? "border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-900 dark:bg-amber-950/20 dark:text-amber-200"
      : "border-slate-200 bg-slate-50 text-slate-700 dark:border-slate-800 dark:bg-slate-950 dark:text-slate-300";
  return (
    <div className={`rounded-lg border px-3 py-3 ${styles}`}>
      <Icon className="h-4 w-4" />
      <p className="mt-3 text-xs font-bold">{labelText(label)}</p>
      <p className="mt-1 text-sm font-semibold">{formatUserLabel(status)}</p>
    </div>
  );
}

function ReceiptMetric({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg border border-slate-100 bg-slate-50 px-4 py-3 dark:border-slate-800 dark:bg-slate-950">
      <div className="text-xs font-bold text-slate-400">{labelText(label)}</div>
      <div className="mt-1 truncate text-sm font-bold text-foreground">{value}</div>
    </div>
  );
}

function MetadataRow({ label, value }: { label: string; value?: string | null }) {
  if (!value) return null;
  return (
    <div className="rounded-lg border border-slate-100 px-3 py-2 text-sm dark:border-slate-800">
      <div className="text-xs font-bold text-slate-400">{labelText(label)}</div>
      <div className="mt-1 break-words text-foreground">{value}</div>
    </div>
  );
}

function StatusPill({ children, tone = "neutral" }: { children: string; tone?: "neutral" | "good" | "bad" | "warning" }) {
  const className =
    tone === "good"
      ? "border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-900 dark:bg-emerald-950/30 dark:text-emerald-300"
      : tone === "bad"
      ? "border-rose-200 bg-rose-50 text-rose-700 dark:border-rose-900 dark:bg-rose-950/30 dark:text-rose-300"
      : tone === "warning"
      ? "border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-300"
      : "border-slate-200 bg-slate-50 text-slate-600 dark:border-slate-800 dark:bg-slate-950 dark:text-slate-300";
  return (
    <span className={`rounded-none border px-2.5 py-1 text-xs font-bold ${className}`}>
      {labelText(children)}
    </span>
  );
}


function OriginPill({ children, kind }: { children: string; kind?: string | null }) {
  const normalized = (kind || "").toLowerCase();
  const className =
    normalized === "manual"
      ? "border-sky-200 bg-sky-50 text-sky-700 dark:border-sky-900 dark:bg-sky-950/30 dark:text-sky-300"
      : normalized === "email"
      ? "border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-300"
      : normalized === "automation"
      ? "border-teal-200 bg-teal-50 text-teal-700 dark:border-teal-900 dark:bg-teal-950/30 dark:text-teal-300"
      : normalized === "discovery"
      ? "border-cyan-200 bg-cyan-50 text-cyan-700 dark:border-cyan-900 dark:bg-cyan-950/30 dark:text-cyan-300"
      : normalized === "chat"
      ? "border-amber-200 bg-amber-50 text-amber-700 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-300"
      : normalized === "disclosure"
      ? "border-orange-200 bg-orange-50 text-orange-700 dark:border-orange-900 dark:bg-orange-950/30 dark:text-orange-300"
      : "border-slate-200 bg-slate-50 text-slate-600 dark:border-slate-800 dark:bg-slate-950 dark:text-slate-300";
  return (
    <span className={`rounded-none border px-2.5 py-1 text-xs font-bold ${className}`}>
      {labelText(children)}
    </span>
  );
}

function formatReceiptDate(value?: string | null): string {
  if (!value) return "Unknown";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Unknown";
  return date.toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
}

function captureDescription(metadata?: Record<string, unknown>) {
  if (metadata?.representation === "pdf_text") {
    const coverage = metadata.source_coverage;
    if (coverage && typeof coverage === "object" && "page_count" in coverage && "pages_with_text" in coverage
      && typeof coverage.page_count === "number" && typeof coverage.pages_with_text === "number") {
      return `PDF text · ${coverage.pages_with_text} of ${coverage.page_count} pages with readable text`;
    }
    return "PDF text";
  }
  if (metadata?.representation === "caption_transcript") {
    const language = typeof metadata.caption_language === "string" ? metadata.caption_language : null;
    return ["YouTube captions", language, metadata.captions_generated === true ? "Auto-generated" : null]
      .filter(Boolean).join(" · ");
  }
  return null;
}

function evidenceMetadataRows(metadata?: Record<string, unknown>) {
  if (!metadata) return [];
  const preferredKeys = ["sender", "uid", "document_type", "confidence", "parser", "subject"];
  return preferredKeys
    .map((key) => ({ label: key, value: metadataValue(metadata[key]) }))
    .filter((row): row is { label: string; value: string } => Boolean(row.value));
}

function metadataValue(value: unknown): string | null {
  if (value == null) return null;
  if (typeof value === "string") return value.trim() || null;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}
