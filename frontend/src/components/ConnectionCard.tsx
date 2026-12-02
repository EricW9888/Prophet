"use client";

import type { ReactNode } from "react";

import SwitchTrack from "@/components/SwitchTrack";

/**
 * One entry in an ordered list of service connections (models, web search).
 *
 * The same frame everywhere, so every service is added and arranged the same
 * way (the owner, 2026-12-01: "add new connection ... select from a dropdown
 * ... for everything ... wheres the consistency"). The kind comes first and
 * the body shows only that kind's fields, the pattern Open WebUI's "Add
 * Connection" and Raycast's provider dropdown use (read 2026-12-01).
 */
export default function ConnectionCard({
  position,
  title,
  status,
  ready,
  statusTone,
  statusDetail,
  statusAction,
  enabled,
  onEnabledChange,
  onMoveUp,
  onMoveDown,
  onRemove,
  children,
  advanced,
}: {
  position: number;
  title: string;
  status: string;
  ready: boolean;
  statusTone?: "positive" | "negative" | "caution" | "muted";
  statusDetail?: string;
  statusAction?: ReactNode;
  enabled?: boolean;
  onEnabledChange?: (enabled: boolean) => void;
  onMoveUp?: () => void;
  onMoveDown?: () => void;
  onRemove?: () => void;
  children: ReactNode;
  advanced?: ReactNode;
}) {
  const tone = statusTone ?? (ready ? "positive" : "caution");
  const statusClass = { positive: "text-positive", negative: "text-negative", caution: "text-caution", muted: "text-muted" }[tone];
  return (
    <li className="border border-line bg-panel">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-line px-4 py-2.5">
        <span className="inline-flex h-6 min-w-6 items-center justify-center border border-line text-xs font-semibold text-muted" aria-label={`Position ${position}`}>
          {position}
        </span>
        <span className="min-w-[10rem] flex-1 truncate text-sm font-semibold text-foreground">{title}</span>
        <div className="flex flex-col text-xs" role={statusTone ? "status" : undefined}>
          <span className={`font-medium ${statusClass}`}>{status}</span>
          {statusDetail ? <span className="text-muted">{statusDetail}</span> : null}
        </div>
        {statusAction}
        {onEnabledChange ? (
          <button
            type="button"
            role="switch"
            aria-checked={enabled}
            aria-label={`${title} ${enabled ? "on" : "off"}`}
            onClick={() => onEnabledChange(!enabled)}
            className="inline-flex items-center gap-2 text-xs font-medium text-muted"
          >
            <SwitchTrack on={Boolean(enabled)} />
            {enabled ? "On" : "Off"}
          </button>
        ) : null}
      </div>
      <div className="space-y-3 px-4 py-3">
        {children}
        {advanced ? (
          <details className="text-sm">
            <summary className="cursor-pointer text-xs font-medium text-muted">Advanced</summary>
            <div className="mt-3 space-y-3">{advanced}</div>
          </details>
        ) : null}
      </div>
      {onMoveUp || onMoveDown || onRemove ? (
        <div className="flex flex-wrap justify-end gap-2 border-t border-line px-4 py-2">
          {onMoveUp ? <button type="button" className="workspace-control" onClick={onMoveUp} aria-label={`Move ${title} up`}>Move up</button> : null}
          {onMoveDown ? <button type="button" className="workspace-control" onClick={onMoveDown} aria-label={`Move ${title} down`}>Move down</button> : null}
          {onRemove ? <button type="button" className="workspace-control" onClick={onRemove}>Remove</button> : null}
        </div>
      ) : null}
    </li>
  );
}
