"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import AppNav from "@/components/AppNav";
import PageHeader from "@/components/PageHeader";
import { WorkspaceRead } from "@/components/WorkspaceState";
import type { WatchDetail } from "@/lib/api";
import { formatUserLabel, readableMachineText } from "@/lib/formatting";
import { useWorkspaceReads } from "@/lib/workspace-reads";
import { isRecordId, researchHref } from "@/lib/workflows";

function formatTime(value?: string | null) {
  const time = value ? new Date(value) : null;
  return time && !Number.isNaN(time.getTime())
    ? time.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })
    : null;
}

const CHECK_LABELS: Record<string, string> = {
  no_match: "Condition unconfirmed",
  deferred: "Waiting to retry",
  pending: "Awaiting evaluation",
  triggered: "Condition met",
};

function watchResult(watch: WatchDetail) {
  if (watch.status === "expired") return "This watch stopped at its deadline.";
  if (watch.status === "superseded") return "An equivalent watch took over this condition.";
  if (watch.trigger_detail) return readableMachineText(watch.trigger_detail);
  if (watch.evaluation_detail) return readableMachineText(watch.evaluation_detail);
  if (watch.status === "pending") return watch.is_active === false
    ? "This watch is inactive."
    : "Prophet is monitoring the saved condition.";
  return "No outcome was recorded.";
}

function watchOrigin(watch: WatchDetail) {
  if (isRecordId(watch.origin_session_id)) {
    return {
      label: watch.origin_kind === "autonomous_review" ? "Open originating review" : "Open originating Chat",
      href: `/chat?session_id=${watch.origin_session_id}`,
    };
  }
  if (watch.source === "shadow_experiment" && isRecordId(watch.source_id)) {
    return { label: "Open originating paper run", href: `/shadow#experiment-${watch.source_id}` };
  }
  return null;
}

export default function WatchPage() {
  const { id } = useParams<{ id: string }>();
  const [detail, setWatch] = useState<WatchDetail | null>(null);
  const [page, setPage] = useState({ id, offset: 0 });
  const watch = detail?.id === id ? detail : null;
  const offset = page.id === id ? page.offset : 0;
  const { status, read } = useWorkspaceReads<"watch">();
  const load = useCallback(() => read<WatchDetail>("watch", `/watcher/${encodeURIComponent(id)}?offset=${offset}`, setWatch), [id, offset, read]);
  useEffect(() => { void load(); }, [load]);

  const origin = watch ? watchOrigin(watch) : null;
  const checks = watch?.evidence_checks ?? [];
  const checkedCount = watch?.evidence_check_count ?? checks.length;
  const deadline = formatTime(watch?.deadline);
  const state = watch?.status === "pending" && watch.is_active === false ? "inactive" : watch?.status;
  const times = watch ? [
    ["Created", formatTime(watch.created_at)],
    ["Deadline", deadline],
    watch.triggered_at
      ? [watch.status === "expired" ? "Expiry recorded" : "Outcome recorded", formatTime(watch.triggered_at)]
      : ["Last activity", formatTime(watch.last_checked_at)],
  ] : [];
  const subject = watch && isRecordId(watch.entity_id) ? { subject_id: watch.entity_id, subject_type: "entity", subject_name: watch.ticker ?? undefined } : null;
  const question = watch ? [
    `Review this ${watch.ticker ? watch.ticker + " " : ""}watch.`,
    watch.objective,
    deadline ? `The saved deadline was ${watch.deadline}.` : null,
    `Prophet recorded it as ${formatUserLabel(state).toLowerCase()}. What evidence shows whether the condition was met, and what should I check next?`,
  ].filter(Boolean).join("\n\n") : "";
  const research = watch ? researchHref(subject, question, watch.trigger_evidence_id ?? watch.latest_evidence_id) : "";
  const threshold = watch?.condition_params_json?.threshold;

  return (
    <>
      <AppNav />
      <main className="workspace-frame max-w-3xl space-y-6 py-8">
        <PageHeader title={watch?.ticker ? `${watch.ticker} watch` : "Watch"} />
        <WorkspaceRead name="watch" state={status.watch} retry={() => void load()}>
          {watch && (
            <div className="min-w-0 space-y-6">
              <section className="space-y-2" aria-label="Watch outcome">
                <h2 className="text-lg font-semibold">{formatUserLabel(state)}</h2>
                <p>{watchResult(watch)}</p>
                <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
                  {isRecordId(watch.trigger_evidence_id) ? <Link className="text-action underline" href={`/sources/evidence/${watch.trigger_evidence_id}`}>Open supporting evidence</Link> : null}
                  <Link href={research} prefetch={false} className="text-action underline">Investigate in Chat</Link>
                  {watch.condition_type === "portfolio_loss_budget" ? <Link href="/risk" className="text-action underline">Open portfolio risk</Link> : null}
                </div>
              </section>
              <section className="space-y-2 border-t border-line pt-4 text-sm" aria-labelledby="watch-condition">
                <h2 id="watch-condition" className="font-semibold">Why this watch was created</h2>
                <p className="break-words leading-relaxed">{watch.objective}</p>
                <p className="text-muted">
                  {typeof threshold === "number" && (watch.condition_type === "price_above" || watch.condition_type === "price_below")
                    ? `Price at or ${watch.condition_type === "price_above" ? "above" : "below"} ${threshold.toLocaleString()}`
                    : formatUserLabel(watch.condition_type)}
                  {watch.source ? ` · ${watch.source === "chat" ? (watch.origin_kind === "autonomous_review" ? "Background review" : "Saved analysis") : formatUserLabel(watch.source)}` : ""}
                </p>
                {watch.origin_evidence_count != null ? (
                  <p className="text-muted">
                    {watch.origin_evidence_count === 0
                      ? "The original analysis has no linked records in its saved evidence packet."
                      : `The original analysis linked ${watch.origin_evidence_count} saved knowledge ${watch.origin_evidence_count === 1 ? "record" : "records"}.`}
                  </p>
                ) : null}
                {origin ? <Link className="text-action underline" href={origin.href}>{origin.label}</Link> : null}
                {watch.origin_question || watch.origin_model ? (
                  <details>
                    <summary className="cursor-pointer font-medium text-action">Originating analysis</summary>
                    {watch.origin_question ? <p className="mt-1 whitespace-pre-wrap break-words">{watch.origin_question}</p> : null}
                    {watch.origin_model ? <p className="mt-1 break-words text-muted">Model · {watch.origin_model}</p> : null}
                  </details>
                ) : null}
                {watch.adjustment_plan ? (
                  <details>
                    <summary className="cursor-pointer font-medium text-action">Saved response plan</summary>
                    <p className="mt-1 whitespace-pre-wrap break-words">{watch.adjustment_plan}</p>
                  </details>
                ) : null}
              </section>
              <section className="space-y-2 border-t border-line pt-4 text-sm" aria-labelledby="watch-checks">
                <h2 id="watch-checks" className="font-semibold">Evidence checks{checkedCount ? ` (${checkedCount})` : ""}</h2>
                {!checkedCount ? <p className="text-muted">Prophet has no saved evidence check for this watch.</p> : null}
                {checks.length ? (
                  <ol className="divide-y divide-line">
                    {checks.map((check) => {
                      const checkedAt = formatTime(check.evaluated_at);
                      const updatedAt = formatTime(check.updated_at);
                      return (
                        <li key={check.evidence_id} className="space-y-1 py-2">
                          <Link className="break-words font-medium text-action underline" href={`/sources/evidence/${check.evidence_id}`}>{check.title || check.source_name}</Link>
                          <p className="text-xs text-muted">
                            {[CHECK_LABELS[check.status] ?? formatUserLabel(check.status), check.title ? check.source_name : null, checkedAt ? `Checked ${checkedAt}` : updatedAt ? `Updated ${updatedAt}` : null].filter(Boolean).join(" · ")}
                          </p>
                          {check.detail ? <p className="break-words">{readableMachineText(check.detail)}</p> : null}
                          {check.error && check.error !== check.detail ? <p className="break-words text-muted">{readableMachineText(check.error)}</p> : null}
                        </li>
                      );
                    })}
                  </ol>
                ) : null}
                {offset || watch.evidence_check_has_more ? (
                  <div className="flex flex-wrap gap-3">
                    {offset ? <button type="button" className="workspace-control" disabled={status.watch?.pending} onClick={() => setPage({ id, offset: 0 })}>Latest checks</button> : null}
                    {watch.evidence_check_has_more ? <button type="button" className="workspace-control" disabled={status.watch?.pending} onClick={() => setPage({ id, offset: (watch.evidence_check_offset ?? offset) + checks.length })}>Earlier checks</button> : null}
                  </div>
                ) : null}
              </section>
              {times.some(([, value]) => value) ? (
                <dl className="grid gap-3 border-t border-line pt-4 text-sm sm:grid-cols-3">
                  {times.map(([label, value]) => value ? <div key={label}><dt className="font-medium text-muted">{label}</dt><dd>{value}</dd></div> : null)}
                </dl>
              ) : null}
            </div>
          )}
        </WorkspaceRead>
      </main>
    </>
  );
}
