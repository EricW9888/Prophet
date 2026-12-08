"use client";

import type { ReactNode } from "react";
import { useId, useState } from "react";

/**
 * Which cards the person opened or closed, by position. Moving or removing a
 * card carries its choice with it. A card nobody has touched follows its
 * status: open when it needs something, closed when it works.
 */
export function useOpenCards() {
  const [choices, setChoices] = useState<(boolean | undefined)[]>([]);
  return {
    isOpen: (index: number, needsAttention: boolean) => choices[index] ?? needsAttention,
    setOpen: (index: number, open: boolean) =>
      setChoices((current) => {
        const next = [...current];
        next[index] = open;
        return next;
      }),
    move: (index: number, step: -1 | 1) =>
      setChoices((current) => {
        const next = [...current];
        [next[index], next[index + step]] = [next[index + step], next[index]];
        return next;
      }),
    remove: (index: number) => setChoices((current) => current.filter((_, i) => i !== index)),
  };
}

import SwitchTrack from "@/components/SwitchTrack";

/**
 * One entry in an ordered list of service connections (models, web search).
 *
 * Every service uses the same frame: pick the kind, then fill in only that
 * kind's fields, as Open WebUI's "Add Connection" does. A card is one line
 * (position, name, status, on/off) until it is opened to edit. It opens by
 * itself when something must be filled in; a failure shows its reason on the
 * line, since there is nothing to edit.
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
  open,
  onOpenChange,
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
  open: boolean;
  onOpenChange: (open: boolean) => void;
  children: ReactNode;
  advanced?: ReactNode;
}) {
  const tone = statusTone ?? (ready ? "positive" : "caution");
  const statusClass = { positive: "text-positive", negative: "text-negative", caution: "text-caution", muted: "text-muted" }[tone];
  const bodyId = useId();
  return (
    <li className="border border-line bg-panel">
      {/* One line: the status and the service's reason sit under the title,
          clipped, so a long message never pushes the controls onto a new row.
          Opening the card shows the reason in full. */}
      <div className={`flex items-center gap-3 px-4 py-2.5${open ? " border-b border-line" : ""}`}>
        <span className="inline-flex h-6 min-w-6 shrink-0 items-center justify-center border border-line text-xs font-semibold text-muted" aria-label={`Position ${position}`}>
          {position}
        </span>
        <div className="min-w-0 flex-1">
          <span className="line-clamp-2 text-sm font-semibold text-foreground [overflow-wrap:anywhere]">{title}</span>
          {enabled === false ? null : (
            <span className="block truncate text-xs" role={statusTone ? "status" : undefined} title={statusDetail ? `${status} · ${statusDetail}` : undefined}>
              <span className={`font-medium ${statusClass}`}>{status}</span>
              {statusDetail ? <span className="text-muted"> · {statusDetail}</span> : null}
            </span>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-3">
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
            <span className="hidden sm:inline">{enabled ? "On" : "Off"}</span>
          </button>
        ) : null}
        <button type="button" className="workspace-control" aria-expanded={open} aria-controls={bodyId} aria-label={`${open ? "Close" : "Edit"} ${title}`} onClick={() => onOpenChange(!open)}>
          {open ? "Done" : "Edit"}
        </button>
        </div>
      </div>
      {open ? (
        <div id={bodyId}>
      <div className="space-y-3 px-4 py-3">
        {enabled !== false && statusDetail && tone !== "positive" ? <p className="break-words text-xs text-muted"><span className={`font-medium ${statusClass}`}>{status}.</span> {statusDetail}</p> : null}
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
        </div>
      ) : null}
    </li>
  );
}
