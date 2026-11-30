"use client";

import { moved } from "@/components/SearchConnections";

export type ModelConnection = {
  name: string;
  base_url: string;
  model: string;
  roles: string[];
  enabled: boolean;
  rate_per_minute: number;
  max_concurrency: number;
  private_context?: boolean;
  /** The model this connection reads images with; blank: it does not read them. */
  vision_model?: string;
  api_key_set?: boolean;
  api_key?: string;
};

const KINDS: Array<[string, string]> = [
  ["chat", "Quick replies"],
  ["bulk", "Reading documents"],
  ["planning", "Everything else"],
];

const inputClass = "w-full border border-line bg-panel px-3 py-2 text-sm text-foreground";

export function newConnection(existing: ModelConnection[]): ModelConnection {
  let n = existing.length + 1;
  while (existing.some((c) => c.name === `connection-${n}`)) n += 1;
  return { name: `connection-${n}`, base_url: "", model: "", roles: ["chat", "bulk", "planning"], enabled: true, rate_per_minute: 30, max_concurrency: 2, private_context: false };
}

/**
 * Move a connection one place while the main provider holds a place in the same list.
 * Crossing the main provider's row moves the main provider instead of swapping two connections.
 */
export function movedAroundMain(value: ModelConnection[], mainPosition: number, index: number, step: -1 | 1): { connections: ModelConnection[]; mainPosition: number } {
  if (step === -1 && index === mainPosition) return { connections: value, mainPosition: mainPosition + 1 };
  if (step === 1 && index === mainPosition - 1) return { connections: value, mainPosition: mainPosition - 1 };
  return { connections: moved(value, index, step), mainPosition };
}

/** Model connections, tried top to bottom with the main provider in its place (#299). */
export default function ModelConnections({ value, onChange, mainPosition = 0, onMainPositionChange, mainLabel = "Main provider" }: {
  value: ModelConnection[];
  onChange: (next: ModelConnection[]) => void;
  mainPosition?: number;
  onMainPositionChange?: (position: number) => void;
  mainLabel?: string;
}) {
  const update = (index: number, patch: Partial<ModelConnection>) => onChange(value.map((c, i) => (i === index ? { ...c, ...patch } : c)));
  const position = Math.min(Math.max(0, mainPosition), value.length);
  const move = (index: number, step: -1 | 1) => {
    const next = movedAroundMain(value, position, index, step);
    if (next.mainPosition !== position) onMainPositionChange?.(next.mainPosition);
    else onChange(next.connections);
  };
  const remove = (index: number) => {
    if (index < position) onMainPositionChange?.(position - 1);
    onChange(value.filter((_, i) => i !== index));
  };
  const mainRow = (
    <div key="main" className="flex flex-wrap items-center justify-between gap-2 border border-line bg-panel-muted p-3 text-sm">
      <span><span className="font-medium">{mainLabel}</span> <span className="text-xs text-muted">(set above; takes every kind of work, including private context)</span></span>
      {onMainPositionChange ? (
        <div className="flex flex-wrap gap-2">
          <button type="button" className="workspace-control" disabled={position === 0} onClick={() => onMainPositionChange(position - 1)} aria-label="Move the main provider up">Move up</button>
          <button type="button" className="workspace-control" disabled={position === value.length} onClick={() => onMainPositionChange(position + 1)} aria-label="Move the main provider down">Move down</button>
        </div>
      ) : null}
    </div>
  );
  return (
    <section aria-label="Model connections" className="space-y-3 border-t border-line pt-4">
      <div>
        <h3 className="text-sm font-semibold">Model connections, in the order they are tried</h3>
        <p className="mt-1 text-xs leading-5 text-muted">
          Work goes to the first entry that takes it, and moves down the list when one is rate-limited or cooling down. The main provider is one of the entries; move it like the others. Each connection has its own health and request limits, and the same service can be added more than once, for example with a second key.
          Any OpenAI-compatible service works (base URL ending in <code>/v1</code>). A connection reads only public documents unless you allow it private context; allow that only for services whose terms you accept for your portfolio, mail and chats.
        </p>
      </div>
      {position === 0 ? mainRow : null}
      {value.map((connection, index) => [
        index === position && index > 0 ? mainRow : null,
        <fieldset key={index} className="space-y-2 border border-line p-3">
          <legend className="px-1 text-xs text-muted">Connection {index + 1}</legend>
          <div className="grid gap-2 sm:grid-cols-2">
            <label className="text-xs text-muted">Name<input className={inputClass} value={connection.name} onChange={(e) => update(index, { name: e.target.value })} /></label>
            <label className="text-xs text-muted">Model<input className={inputClass} value={connection.model} placeholder="provider/model-name" onChange={(e) => update(index, { model: e.target.value })} /></label>
            <label className="text-xs text-muted sm:col-span-2">Base URL<input className={inputClass} value={connection.base_url} placeholder="https://api.example.com/v1" onChange={(e) => update(index, { base_url: e.target.value })} /></label>
            <label className="text-xs text-muted sm:col-span-2">API key<input type="password" autoComplete="off" className={inputClass} value={connection.api_key ?? ""} placeholder={connection.api_key_set ? "Leave blank to keep the saved key" : "Paste the service's API key"} onChange={(e) => update(index, { api_key: e.target.value })} /></label>
            <label className="text-xs text-muted sm:col-span-2">Image model<input className={inputClass} value={connection.vision_model ?? ""} placeholder="Blank: this connection does not read images" onChange={(e) => update(index, { vision_model: e.target.value })} /></label>
            <label className="text-xs text-muted">Requests per minute<input type="number" min={1} className={inputClass} value={connection.rate_per_minute} onChange={(e) => update(index, { rate_per_minute: Math.max(1, Number(e.target.value) || 1) })} /></label>
            <label className="text-xs text-muted">Requests at once<input type="number" min={1} className={inputClass} value={connection.max_concurrency} onChange={(e) => update(index, { max_concurrency: Math.max(1, Number(e.target.value) || 1) })} /></label>
          </div>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
            <span className="text-xs text-muted">Takes:</span>
            {KINDS.map(([kind, label]) => (
              <label key={kind} className="inline-flex items-center gap-1.5">
                <input type="checkbox" checked={connection.roles.includes(kind)} onChange={(e) => update(index, { roles: e.target.checked ? [...connection.roles, kind] : connection.roles.filter((r) => r !== kind) })} />
                {label}
              </label>
            ))}
          </div>
          <label className="flex items-start gap-1.5 text-sm">
            <input type="checkbox" className="mt-1" checked={Boolean(connection.private_context)} onChange={(e) => update(index, { private_context: e.target.checked })} />
            <span>May receive private context <span className="text-xs text-muted">(your portfolio, mail, chats and what you research). Off: it only reads public documents such as filings and news.</span></span>
          </label>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <label className="inline-flex items-center gap-1.5 text-sm"><input type="checkbox" checked={connection.enabled} onChange={(e) => update(index, { enabled: e.target.checked })} />On</label>
            <div className="flex flex-wrap gap-2">
              <button type="button" className="workspace-control" disabled={index === 0 && position > 0} onClick={() => move(index, -1)} aria-label={`Move ${connection.name} up`}>Move up</button>
              <button type="button" className="workspace-control" disabled={index === value.length - 1 && position <= index} onClick={() => move(index, 1)} aria-label={`Move ${connection.name} down`}>Move down</button>
              <button type="button" className="workspace-control" onClick={() => remove(index)}>Remove</button>
            </div>
          </div>
        </fieldset>,
      ])}
      {position === value.length && value.length > 0 ? mainRow : null}
      <button type="button" className="workspace-control" onClick={() => onChange([...value, newConnection(value)])}>Add connection</button>
    </section>
  );
}
