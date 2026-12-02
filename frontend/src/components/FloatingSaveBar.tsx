"use client";

import { RotateCcw, Save } from "lucide-react";

interface FloatingSaveBarProps {
  isDirty: boolean;
  onSave: () => void;
  onDiscard: () => void;
  saving?: boolean;
}

/**
 * Save and discard for unsaved settings. It sits at the end of the page's
 * content and sticks to the bottom of the window while there is more to
 * scroll, so it takes its own space and never covers the last field (the
 * owner, 2026-12-01, on the bar floating over the model settings). Place it
 * as the last child of the page's scrolling content.
 */
export default function FloatingSaveBar({ isDirty, onSave, onDiscard, saving }: FloatingSaveBarProps) {
  if (!isDirty) return null;

  return (
    <div role="region" aria-label="Unsaved changes" className="sticky bottom-0 z-40 mt-6 border-t border-line bg-panel py-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="flex items-center gap-2 text-sm font-medium text-foreground">
          <span aria-hidden="true" className="h-2 w-2 rounded-full bg-caution" />
          Unsaved changes
        </p>
        <div className="flex items-center gap-2">
          <button type="button" onClick={onDiscard} disabled={saving} className="workspace-control inline-flex items-center gap-2">
            <RotateCcw className="h-4 w-4" aria-hidden="true" />
            Discard
          </button>
          <button
            type="button"
            onClick={onSave}
            disabled={saving}
            className="inline-flex items-center gap-2 rounded-md bg-action px-4 py-2 text-sm font-semibold text-background hover:bg-action-strong disabled:opacity-50"
          >
            {saving ? <span aria-hidden="true" className="h-4 w-4 animate-spin rounded-full border-2 border-background border-t-transparent" /> : <Save className="h-4 w-4" aria-hidden="true" />}
            {saving ? "Saving…" : "Save changes"}
          </button>
        </div>
      </div>
    </div>
  );
}
