"use client";

import Link from "next/link";
import { activityAlertsHref } from "@/lib/workflows";
import { useContext, useRef } from "react";
import { Bell } from "lucide-react";
import { WorkStatusContext } from "@/components/WorkStatusProvider";
import AlertList from "@/components/AlertList";
import { useDismissableDisclosure } from "@/lib/disclosure";

/** Alerts: things that happened and need you. They stay until read, apart from Prophet's current work. */
export default function AlertsMenu() {
  const work = useContext(WorkStatusContext);
  const disclosure = useRef<HTMLDetailsElement>(null);
  useDismissableDisclosure(disclosure);
  if (!work) return null;
  const unread = work.alerts?.unread ?? 0;
  const close = () => disclosure.current?.removeAttribute("open");
  return <details ref={disclosure} className="relative shrink-0">
    <summary className="relative flex h-9 w-9 cursor-pointer list-none items-center justify-center border border-line text-muted hover:bg-panel-muted hover:text-foreground [&::-webkit-details-marker]:hidden" aria-label={unread ? `Alerts: ${unread} unread` : "Alerts"}>
      <Bell className="h-4 w-4" aria-hidden="true" />
      {unread ? <span className="absolute -right-1.5 -top-1.5 min-w-4 bg-action px-1 text-center text-[11px] font-semibold leading-4 tabular-nums text-white" aria-label={`${unread} unread ${unread === 1 ? "alert" : "alerts"}`}>{unread}</span> : null}
    </summary>
    <section aria-label="Alerts" className="fixed inset-x-3 top-[calc(var(--app-header-height)+0.25rem)] z-[80] max-h-[75dvh] overflow-y-auto border border-line-strong bg-panel p-4 shadow-xl sm:absolute sm:inset-x-auto sm:right-0 sm:top-[calc(100%+0.5rem)] sm:w-96">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-sm font-semibold">Alerts{unread ? ` · ${unread} unread` : ""}</h2>
        {unread ? <button type="button" className="text-xs text-action-strong underline" onClick={() => void work.markAlertsRead()}>Mark all read</button> : null}
      </div>
      {work.alerts?.items.length
        ? <AlertList compact items={work.alerts.items} onOpen={(alert) => { close(); if (!alert.read) void work.markAlertsRead([alert.id]); }} />
        : <p className="mt-3 text-sm text-muted">{work.alerts ? "No alerts. When a watch or check needs you, it appears here and stays until you read it." : "Checking alerts…"}</p>}
      <div className="mt-4 border-t border-line pt-3 text-xs"><Link href={activityAlertsHref} className="text-action-strong underline" onClick={close}>All alerts</Link></div>
    </section>
  </details>;
}
