"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { WorkspaceRead, WorkspaceSkeleton } from "@/components/WorkspaceState";
import { apiFetch } from "@/lib/api";
import { withoutRecordIds } from "@/lib/formatting";
import { useWorkspaceReads } from "@/lib/workspace-reads";
import { researchHref } from "@/lib/workflows";

type Lead = {
  id: string;
  entity_id: string;
  ticker: string;
  title: string;
  why_now: string;
  captured_at: string;
};

export default function TodayLeads() {
  const [leads, setLeads] = useState<Lead[]>([]);
  const [updating, setUpdating] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const { read, status } = useWorkspaceReads<"leads">();
  const refresh = useCallback((replace = true) => read<Lead[]>("leads", "/opportunities/leads", setLeads, replace), [read]);

  useEffect(() => {
    void refresh(false);
    const timer = window.setInterval(() => {
      if (!document.hidden) void refresh(false);
    }, 60000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  async function review(lead: Lead, next: "monitoring" | "rejected") {
    setUpdating(lead.id);
    setNotice(null);
    setError(null);
    try {
      await apiFetch(`/opportunities/candidates/${lead.id}/review`, {
        method: "POST",
        body: JSON.stringify({ status: next, expected_status: "new" }),
      });
      setLeads((current) => current.filter((candidate) => candidate.id !== lead.id));
      setNotice(next === "monitoring" ? `${lead.ticker} moved to Monitoring in Ideas.` : `${lead.ticker} dismissed. You can revisit it in Ideas.`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not update this lead.");
    } finally {
      await refresh();
      setUpdating(null);
    }
  }

  return (
    <section aria-labelledby="today-leads" className="space-y-3">
      <div className="flex items-baseline justify-between gap-3">
        <h2 id="today-leads" className="text-lg font-semibold">New research leads</h2>
        <Link href="/opportunities" className="text-sm font-medium text-action hover:underline">Ideas</Link>
      </div>
      {notice ? <p role="status" className="text-sm text-muted">{notice}</p> : null}
      {error ? <p role="alert" className="text-sm text-negative">{error}</p> : null}
      <WorkspaceRead name="leads" state={status.leads} retry={() => void refresh()}
        placeholder={<WorkspaceSkeleton label="Loading leads" rows={2} />}>
        {leads.length ? (
          <ul className="divide-y divide-line border-y border-line">
            {leads.map((lead) => (
              <li key={lead.id} className="space-y-2 py-3">
                <p className="text-xs text-muted">
                  {lead.ticker} · <time dateTime={lead.captured_at}>{new Date(lead.captured_at).toLocaleDateString(undefined, { dateStyle: "medium" })}</time>
                </p>
                <p className="font-medium">{lead.title}</p>
                <p className={`text-sm leading-relaxed text-muted ${expanded === lead.id ? "" : "line-clamp-3"}`}>{withoutRecordIds(lead.why_now)}</p>
                {withoutRecordIds(lead.why_now).length > 240 ? (
                  <button type="button" className="text-xs font-medium text-action hover:underline" aria-expanded={expanded === lead.id}
                    onClick={() => setExpanded(expanded === lead.id ? null : lead.id)}>{expanded === lead.id ? "Show less" : "Show more"}</button>
                ) : null}
                <div className="flex flex-wrap gap-2">
                  <Link className="self-center text-xs font-medium text-action hover:underline" href={researchHref({ subject_id: lead.entity_id, subject_type: "entity", subject_name: lead.ticker },
                    `Investigate this lead: ${lead.title}. Verify what changed and when, why it could matter, and what evidence would rule it out.`)}>Investigate in Chat</Link>
                  <button type="button" className="workspace-control" disabled={updating !== null} onClick={() => void review(lead, "monitoring")}>Monitor in Ideas</button>
                  <button type="button" className="workspace-control" disabled={updating !== null} onClick={() => void review(lead, "rejected")}>Dismiss</button>
                  {updating === lead.id ? <span role="status" className="self-center text-xs text-muted">Saving…</span> : null}
                </div>
              </li>
            ))}
          </ul>
        ) : <p className="text-sm text-muted">No new ideas with saved evidence outside the companies you follow.</p>}
      </WorkspaceRead>
    </section>
  );
}
