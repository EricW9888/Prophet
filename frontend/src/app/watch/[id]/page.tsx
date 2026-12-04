"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import AppNav from "@/components/AppNav";
import PageHeader from "@/components/PageHeader";
import { WorkspaceRead } from "@/components/WorkspaceState";
import type { ActiveWatcher } from "@/lib/api";
import { formatUserLabel } from "@/lib/formatting";
import { useWorkspaceReads } from "@/lib/workspace-reads";
import { isRecordId } from "@/lib/workflows";

function formatTime(value?: string | null) {
  return value ? new Date(value).toLocaleString() : "Not recorded";
}

export default function WatchPage() {
  const { id } = useParams<{ id: string }>();
  const [watch, setWatch] = useState<ActiveWatcher | null>(null);
  const { status, read } = useWorkspaceReads<"watch">();
  const load = useCallback(() => read<ActiveWatcher>("watch", `/watcher/${encodeURIComponent(id)}`, setWatch), [id, read]);
  useEffect(() => { void load(); }, [load]);

  return (
    <>
      <AppNav />
      <main className="workspace-frame max-w-3xl space-y-6 py-8">
        <PageHeader title={watch?.ticker ? `${watch.ticker} watch` : "Watch"} />
        <WorkspaceRead name="watch" state={status.watch} retry={() => void load()}>
          {watch && (
            <div className="space-y-6">
              <section className="space-y-2">
                <h2 className="text-lg font-semibold">{formatUserLabel(watch.status)}</h2>
                <p>{watch.trigger_detail || watch.evaluation_detail || "No result has been recorded for this watch."}</p>
                {isRecordId(watch.trigger_evidence_id) ? <Link className="text-action underline" href={`/sources/evidence/${watch.trigger_evidence_id}`}>Open supporting evidence</Link> : null}
              </section>
              <dl className="space-y-4 border-t border-line pt-4 text-sm">
                <div><dt className="font-medium text-muted">What Prophet was watching</dt><dd>{watch.objective}</dd></div>
                {watch.adjustment_plan ? <div><dt className="font-medium text-muted">Planned follow-up</dt><dd>{watch.adjustment_plan}</dd></div> : null}
                <div><dt className="font-medium text-muted">{watch.triggered_at ? "Recorded at" : "Last checked"}</dt><dd>{formatTime(watch.triggered_at ?? watch.last_checked_at)}</dd></div>
                {watch.deadline ? <div><dt className="font-medium text-muted">Deadline</dt><dd>{formatTime(watch.deadline)}</dd></div> : null}
              </dl>
              {watch.condition_type === "portfolio_loss_budget" ? <Link href="/risk" className="text-action underline">Open portfolio risk</Link> : null}
            </div>
          )}
        </WorkspaceRead>
      </main>
    </>
  );
}
