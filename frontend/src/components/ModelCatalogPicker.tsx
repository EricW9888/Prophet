"use client";

import { useId, useState } from "react";
import { useWorkspaceReads } from "@/lib/workspace-reads";

export default function ModelCatalogPicker({ connection, disabled, onSelect }: {
  connection?: string;
  disabled: boolean;
  onSelect: (model: string) => void;
}) {
  const [models, setModels] = useState<string[] | null>(null);
  const selectId = useId();
  const { read, status } = useWorkspaceReads<"catalog">();
  const pending = status.catalog?.pending;
  const path = `/integrations/settings/model-catalog${connection ? `?${new URLSearchParams({ connection })}` : ""}`;

  return <div className="space-y-2 text-xs text-muted">
    <button type="button" className="workspace-control" disabled={disabled || pending} onClick={() => void read<string[]>("catalog", path, setModels)}>
      {pending ? "Looking up model IDs…" : disabled ? "Save settings to browse models" : "Browse provider models"}
    </button>
    {status.catalog?.error && <p role="status">{status.catalog.error}</p>}
    {models && !models.length && <p role="status">The provider returned an empty model catalog.</p>}
    {models && models.length > 0 && <div>
      <label htmlFor={selectId}>Available API model IDs</label>
      <select id={selectId} className="mt-1 block w-full border border-line bg-panel px-3 py-2 text-sm text-foreground" value="" disabled={disabled} onChange={event => {
        if (!event.target.value) return;
        onSelect(event.target.value);
        setModels(null);
      }}>
        <option value="">Choose a model ID</option>
        {models.map(id => <option value={id} key={id}>{id}</option>)}
      </select>
    </div>}
  </div>;
}
