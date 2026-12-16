"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch } from "@/lib/api";
import Link from "next/link";
import RecordFields from "./RecordFields";
import { formatWhen } from "@/lib/dates";
import { producedByName, type ProducedBy } from "@/lib/produced-by";

type Question = {
  id: string; question_text: string; status: string; owner: string;
  next_action: string | null; next_review_at: string | null;
  last_material_outcome: string; research_attempt_count: number;
  lead_evidence_id?: string | null;
};
type QuestionView = "active" | "answered" | "history";
type Backlog = {
  historical: number; eligible_active: number; eligible_due: number;
  max_research_attempts: number; outcomes_last_24h: Record<string, number>;
  view: QuestionView; total: number; offset: number;
  items: Question[];
};
type History = { total: number; items: Array<{ id: string; event_type: string; detail: Record<string, unknown>; created_at: string }> };
const label = (value: string) => value.replaceAll("_", " ");

export default function QuestionBacklog() {
  const [data, setData] = useState<Backlog | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [history, setHistory] = useState<History | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [view, setView] = useState<QuestionView>("active");
  const [offset, setOffset] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);
  const requestVersion = useRef(0);
  const details = useRef<HTMLDetailsElement>(null);
  const page = data?.view === view && data.offset === offset ? data : null;
  const load = useCallback(() => {
    const version = ++requestVersion.current;
    return apiFetch<Backlog>(`/automation/questions?view=${view}&offset=${offset}`).then(
      (result) => {
        if (version !== requestVersion.current) return false;
        // A response of another shape is reported, not rendered: this panel
        // shares its page with others and must not take them down.
        if (!result || !Array.isArray(result.items) || typeof result.outcomes_last_24h !== "object" || result.outcomes_last_24h === null) {
          setError("Research questions came back in an unexpected form.");
          return false;
        }
        setData(result); setError(null); return true;
      },
      (err) => { if (version === requestVersion.current) setError(err instanceof Error ? err.message : "Could not load research work"); return false; },
    );
  }, [view, offset]);
  useEffect(() => { void load(); }, [load]);
  function changeView(next: QuestionView) {
    setView(next);
    setOffset(0);
    setSelected(null);
    setHistory(null);
  }
  function showAnswers() {
    if (details.current) details.current.open = true;
    changeView("answered");
  }
  async function show(id: string, more = false) {
    setBusy(true); setError(null);
    if (!more) { setSelected(id); setHistory(null); setReason(""); }
    try {
      const result = await apiFetch<History>(`/automation/questions/${id}/history?offset=${more ? history?.items.length ?? 0 : 0}`);
      setHistory(current => more && current ? { ...result, items: [...current.items, ...result.items] } : result);
    } catch (err) { setError(err instanceof Error ? err.message : "Could not load question history"); }
    finally { setBusy(false); }
  }
  async function decide(id: string, action: "renew" | "retire") {
    setBusy(true); setError(null); setNotice(null);
    try {
      await apiFetch(`/automation/questions/${id}/decision`, { method: "POST", body: JSON.stringify({ action, reason }) });
      setNotice(action === "renew" ? "Research budget renewed. The question is scheduled in eligible active work." : "Question retired. Its history remains available in Retained question history.");
      if (await load()) await show(id);
    } catch (err) { setError(err instanceof Error ? err.message : "Decision could not be saved"); }
    finally { setBusy(false); }
  }
  return <section className="min-w-0 rounded-lg border border-line bg-panel p-4 md:p-5">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div><h2 className="text-sm font-semibold">Research work</h2>
        <p className="mt-1 text-xs text-muted">Open investigations and their next actions. Older prompts remain in history.</p></div>
      <button onClick={() => void load()} className="text-xs text-sky-600">Refresh work</button>
    </div>
    {error && <p role="alert" className="mt-3 text-sm text-amber-600">{error}</p>}
    {notice && <p role="status" className="mt-3 text-sm text-sky-600">{notice}</p>}
    {!data && !error && <p className="mt-3 text-sm text-muted">Loading research work…</p>}
    {data && <>
      <div className="my-4 grid grid-cols-3 gap-3 text-sm">
        <p><strong>{data.eligible_due}</strong><span className="block text-xs text-muted">Due now</span></p>
        <p><strong>{data.eligible_active}</strong><span className="block text-xs text-muted">Eligible active</span></p>
        <p><strong>{data.historical}</strong><span className="block text-xs text-muted">All retained questions</span></p>
      </div>
      <div className="mb-3 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs">
        <p className="text-muted">Last 24 hours: {Object.entries(data.outcomes_last_24h).map(([key, count]) => `${count} ${label(key)}`).join(" · ") || "No material outcomes recorded"}.</p>
        <button onClick={showAnswers} className="text-sky-600">See answered questions</button>
      </div>
      <details ref={details}><summary className="cursor-pointer text-xs text-sky-600">Inspect questions and history</summary>
        <label className="mt-3 block text-xs">Question view
          <select value={view} onChange={event => changeView(event.target.value as QuestionView)} className="ml-2 rounded border border-line bg-panel p-2">
            <option value="active">Eligible active work</option><option value="answered">Answered questions</option><option value="history">Retained question history</option>
          </select>
        </label>
        {!page && !error && <p role="status" className="mt-3 text-sm text-muted">Loading questions…</p>}
        {page?.items.length === 0 && <p className="mt-3 text-sm text-muted">{view === "answered" ? "No answered questions yet." : "No questions in this view yet."}</p>}
        <div className="mt-3 space-y-3">{page?.items.map(question => <article key={question.id} className="min-w-0 border-t border-line pt-3">
          <p className="break-words text-sm">{question.question_text}</p>
          <p className="mt-1 text-xs text-muted">{label(question.status)} · {label(question.last_material_outcome)} · {question.research_attempt_count}/{data.max_research_attempts} research attempts</p>
          <p className="mt-1 text-xs text-muted">Owner: {label(question.owner)} · Next: {question.next_action ? label(question.next_action) : "No scheduled work"}{question.next_review_at ? ` · ${formatWhen(question.next_review_at)}` : ""}</p>
          {question.lead_evidence_id && <Link href={`/sources/evidence/${question.lead_evidence_id}`} className="mt-2 mr-4 inline-block text-xs text-sky-600">See what started this</Link>}
          <button disabled={busy} onClick={() => void show(question.id)} className="mt-2 text-xs text-sky-600 disabled:opacity-50">View history and manage</button>
          {selected === question.id && <div className="mt-3 space-y-3">
            {busy && !history && <p className="text-xs text-muted">Loading history…</p>}
            {history && <><ol className="max-h-64 space-y-2 overflow-auto text-xs">{history.items.map(item => <li key={item.id}>
              <p className="font-medium">{label(item.event_type)} · {formatWhen(item.created_at)}{producedByName(item.detail.produced_by as ProducedBy | undefined) ? ` · by ${producedByName(item.detail.produced_by as ProducedBy | undefined)}` : ""}</p>
              <p className="mt-1 break-words text-muted">{[item.detail.question_text, item.detail.assessment_summary, item.detail.remaining_uncertainty, item.detail.reason, item.detail.evidence_title].filter(value => typeof value === "string" && value).join(" · ") || label(String(item.detail.outcome ?? item.detail.action ?? "Recorded lifecycle event"))}</p>
              {typeof item.detail.evidence_id === "string" && <Link href={`/sources/evidence/${item.detail.evidence_id}`} className="mt-1 inline-block text-sky-600">Open evidence record</Link>}
              <details className="mt-1 text-muted"><summary className="cursor-pointer">Where this came from</summary>
                <RecordFields value={item.detail} raw />
              </details>
            </li>)}</ol>{history.items.length < history.total && <button disabled={busy} onClick={() => void show(question.id, true)} className="text-xs text-sky-600">Load older history</button>}</>}
            <label className="block text-xs">Reason for changing this question
              <input value={reason} onChange={event => setReason(event.target.value)} maxLength={500} className="mt-1 w-full rounded border border-line bg-transparent p-2" />
            </label>
            <div className="flex flex-wrap gap-3 text-xs">
              <button disabled={busy || !reason.trim()} onClick={() => void decide(question.id, "renew")} className="rounded border border-line px-3 py-2 disabled:opacity-50">Renew research budget</button>
              <button disabled={busy || !reason.trim()} onClick={() => void decide(question.id, "retire")} className="rounded border border-line px-3 py-2 disabled:opacity-50">Retire to history</button>
            </div>
            <p className="text-xs text-muted">Renewal schedules another research attempt. Retirement keeps the investigation in history.</p>
          </div>}
        </article>)}</div>
        {page && page.total > 0 && <div className="mt-4 flex flex-wrap items-center gap-3 text-xs">
          <span>{`${page.offset + 1}–${page.offset + page.items.length} of ${page.total}`}</span>
          <button disabled={offset === 0} onClick={() => { setOffset(value => Math.max(0, value - 20)); setSelected(null); }} className="text-sky-600 disabled:opacity-50">Previous questions</button>
          <button disabled={page.offset + page.items.length >= page.total} onClick={() => { setOffset(value => value + 20); setSelected(null); }} className="text-sky-600 disabled:opacity-50">Next questions</button>
        </div>}
      </details>
    </>}
  </section>;
}
