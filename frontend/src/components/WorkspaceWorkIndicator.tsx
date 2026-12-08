"use client";

import Link from "next/link";
import { useContext, useEffect, useRef } from "react";
import { ArrowUpRight, ChevronDown, RefreshCw } from "lucide-react";
import { WorkStatusContext } from "@/components/WorkStatusProvider";
import ActivityIndicator from "@/components/ActivityIndicator";
import AlertList from "@/components/AlertList";
import { chatActivity, deferredBackgroundJobs, workspaceActivity } from "@/lib/work-status";
import { jobLabel } from "@/lib/job-copy";

export default function WorkspaceWorkIndicator() {
  const work = useContext(WorkStatusContext);
  const disclosure = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    const dismiss = (event: PointerEvent) => { if (!disclosure.current?.contains(event.target as Node)) disclosure.current?.removeAttribute("open"); };
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape" && disclosure.current?.open) { disclosure.current.removeAttribute("open"); disclosure.current.querySelector("summary")?.focus(); } };
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", escape);
    return () => { document.removeEventListener("pointerdown", dismiss); document.removeEventListener("keydown", escape); };
  }, []);
  if (!work) return null;
  const status = workspaceActivity(work.jobs, work.automation, work.jobsReady && work.automationReady, work.jobsError || work.automationError);
  const running = work.automation?.jobs.filter((job) => job.is_running) ?? [];
  const waiting = deferredBackgroundJobs(work.automation);
  const attention = work.automation?.jobs.filter((job) => job.enabled && !job.is_running && ["error", "waiting_for_config"].includes(job.last_status)) ?? [];
  return <details ref={disclosure} className="relative shrink-0">
    <summary className="flex min-h-9 max-w-40 cursor-pointer list-none items-center gap-2 border border-line px-2.5 text-xs font-medium hover:bg-panel-muted sm:max-w-none [&::-webkit-details-marker]:hidden" aria-label={`Workspace activity: ${status.label}`}>
      <ActivityIndicator state={status.state} />
      <span className="min-w-0 truncate">{status.label}</span>
      {work.alerts?.unread ? <span className="bg-action px-1.5 text-[11px] font-semibold tabular-nums text-white" aria-label={`${work.alerts.unread} unread ${work.alerts.unread === 1 ? "alert" : "alerts"}`}>{work.alerts.unread}</span> : null}
      <ChevronDown className="h-3 w-3 text-muted" aria-hidden="true" />
    </summary>
    <section aria-label="Workspace activity" className="fixed inset-x-3 top-[calc(var(--app-header-height)+0.25rem)] z-[80] max-h-[75dvh] overflow-y-auto border border-line-strong bg-panel p-4 shadow-xl sm:absolute sm:inset-x-auto sm:right-0 sm:top-[calc(100%+0.5rem)] sm:w-96">
      <div className="flex items-center justify-between gap-3"><h2 className="text-sm font-semibold">Activity</h2><button type="button" className="workspace-control" disabled={work.refreshing} onClick={() => void work.refresh()} aria-label="Refresh activity"><RefreshCw className={`h-3.5 w-3.5 ${work.refreshing ? "motion-safe:animate-spin" : ""}`} /></button></div>
      {work.jobsError || work.automationError ? <p role="status" className="mt-3 text-sm text-caution">Activity could not be refreshed. Previously loaded items may be out of date.</p> : null}
      {work.alerts?.items.length ? <>
        <div className="mt-4 flex items-center justify-between gap-3">
          <h3 className="text-xs font-semibold text-muted">Alerts{work.alerts.unread ? ` · ${work.alerts.unread} unread` : ""}</h3>
          {work.alerts.unread ? <button type="button" className="text-xs text-action-strong underline" onClick={() => void work.markAlertsRead()}>Mark all read</button> : null}
        </div>
        <AlertList compact items={work.alerts.items} onOpen={(alert) => { disclosure.current?.removeAttribute("open"); if (!alert.read) void work.markAlertsRead([alert.id]); }} />
        <Link href="/activity#alerts" className="text-xs text-action-strong underline" onClick={() => disclosure.current?.removeAttribute("open")}>All alerts</Link>
      </> : null}
      <h3 className="mt-4 text-xs font-semibold text-muted">Your chats{work.jobs.length ? ` · ${work.jobs.length}${work.jobs.length === 30 ? "+" : ""}` : ""}</h3>
      {work.jobs.length ? <ul className="mt-2 divide-y divide-line">{work.jobs.map((job) => {
        const activity = chatActivity(job);
        return <li key={job.job_id}><Link href={job.session_id ? `/chat?session_id=${job.session_id}` : "/chat"} className="block py-3 hover:text-action-strong" onClick={() => disclosure.current?.removeAttribute("open")}><span className="flex items-center gap-2 text-sm"><ActivityIndicator state={work.jobsError ? "reconnecting" : activity.state} /><span>{work.jobsError ? `Last known: ${activity.label}` : activity.label}</span><ArrowUpRight className="ml-auto h-3 w-3 shrink-0" /></span><span className="mt-1 block line-clamp-2 break-words text-xs text-muted">{job.request_message}</span></Link></li>;
      })}</ul> : <p className="mt-2 text-sm text-muted">{work.jobsError ? "Chat activity is unavailable." : work.jobsReady ? "No questions running." : "Checking chat questions…"}</p>}
      {work.answered.length ? <ul className="mt-1 divide-y divide-line">{work.answered.map((job) => <li key={job.job_id}><Link href={job.session_id ? `/chat?session_id=${job.session_id}` : "/chat"} className="block py-3 hover:text-action-strong" onClick={() => disclosure.current?.removeAttribute("open")}><span className="flex items-center gap-2 text-sm"><ActivityIndicator state="completed" /><span>Answered · <time dateTime={job.updated_at}>{new Date(job.updated_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}</time></span><ArrowUpRight className="ml-auto h-3 w-3 shrink-0" /></span><span className="mt-1 block line-clamp-2 break-words text-xs text-muted">{job.request_message}</span></Link></li>)}</ul> : null}
      <h3 className="mt-4 text-xs font-semibold text-muted">Background work</h3>
      {running.length ? <ul className="mt-2 space-y-2">{running.map((job) => <li key={job.name} className="flex items-center gap-2 text-sm"><ActivityIndicator state={work.automationError ? "reconnecting" : "working"} />{work.automationError ? "Last known: " : ""}{jobLabel(job.name)}</li>)}</ul> : <p className="mt-2 text-sm text-muted">{work.automationError ? "Background activity is unavailable." : !work.automationReady ? "Checking background work…" : work.automation?.automation_enabled ? "Enabled · no job running right now." : "Background work is off."}</p>}
      {attention.length ? <ul className="mt-3 space-y-2">{attention.map((job) => <li key={job.name} className="flex items-start gap-2 text-sm"><ActivityIndicator state="error" /><span>{jobLabel(job.name)}<span className="block text-xs text-muted">{job.summary || (job.last_status === "waiting_for_config" ? "Needs setup" : "Last attempt failed")}</span></span></li>)}</ul> : null}
      {waiting.length ? <ul className="mt-3 space-y-2">{waiting.map(job => <li key={job.name} className="flex items-start gap-2 text-sm">
        <ActivityIndicator state={work.automationError ? "reconnecting" : "waiting"} />
        <span>{jobLabel(job.name)}<span className="block text-xs text-muted">
          {work.automationError ? "Last known · " : ""}{job.summary || (job.provider_deferred ? "Waiting for a model" : "Paused")}
        </span></span>
      </li>)}</ul> : null}
      <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3 text-xs"><Link href="/activity" className="text-action-strong underline" onClick={() => disclosure.current?.removeAttribute("open")}>Open activity</Link>{work.checkedAt ? <span className="text-muted">Last check {new Date(work.checkedAt).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}</span> : null}</div>
    </section>
  </details>;
}
