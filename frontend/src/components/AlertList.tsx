"use client";

import Link from "next/link";
import type { InboxAlert } from "@/lib/api";

const STATUS_TEXT: Record<string, string> = {
  triggered: "Condition met",
  expired: "Reached its deadline",
};

function when(value: string) {
  return new Date(value).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

/**
 * Alerts newest first, each with the watch it is about, what happened and the plan.
 * The compact menu shows only what needs you; the full list also keeps records.
 */
export default function AlertList({ items, onOpen, compact = false }: { items: InboxAlert[]; onOpen?: (alert: InboxAlert) => void; compact?: boolean }) {
  const shown = compact ? items.filter((alert) => alert.needs_reader !== false) : items;
  if (compact && !shown.length) return <p className="py-3 text-sm text-muted">Nothing needs you. Earlier watch records are under All alerts.</p>;
  return (
    <ul className="divide-y divide-line">
      {shown.map((alert) => (
        <li key={alert.id}>
          <Link href={alert.url} onClick={() => onOpen?.(alert)} className="block py-3 hover:text-action-strong">
            <span className="flex items-baseline gap-2 text-sm">
              {alert.read ? null : <span aria-label="Unread" className="h-2 w-2 shrink-0 translate-y-[-1px] rounded-full bg-action" />}
              <span className={`min-w-0 font-medium ${compact ? "line-clamp-3" : ""}`}>{alert.ticker ? `${alert.ticker} · ` : ""}{alert.headline}</span>
            </span>
            <span className="mt-1 block text-xs text-muted">
              {alert.paper_run ? "Paper run · " : ""}{alert.needs_reader === false ? "Record · " : ""}{STATUS_TEXT[alert.status] ?? "Needs review"} · <time dateTime={alert.created_at}>{when(alert.created_at)}</time>
            </span>
            {alert.what_happened ? <span className={`mt-1 text-sm text-foreground ${compact ? "line-clamp-2" : "block"}`}>{alert.what_happened}</span> : null}
            {alert.plan ? <span className={`mt-1 text-sm text-muted ${compact ? "line-clamp-2" : "block"}`}>Plan: {alert.plan}</span> : null}
          </Link>
        </li>
      ))}
    </ul>
  );
}
