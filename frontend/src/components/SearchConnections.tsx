"use client";

import ConnectionCard, { useOpenCards } from "@/components/ConnectionCard";

export type SearchConnection = {
  name: string;
  type: "searxng" | "tavily";
  base_url: string;
  monthly_credit_budget?: number | null;
  enabled: boolean;
  api_key_set?: boolean;
  api_key?: string;
};

const KINDS: Array<{ kind: SearchConnection["type"]; label: string; hint: string }> = [
  { kind: "searxng", label: "SearXNG (free, self-hosted)", hint: "A search server that asks several public engines at once. Prophet's launcher runs one for you." },
  { kind: "tavily", label: "Tavily (metered)", hint: "A paid search API with monthly credits. Needs an API key from tavily.com." },
];

const inputClass = "w-full border border-line bg-panel px-3 py-2 text-sm text-foreground";

export function newSearchConnection(existing: SearchConnection[], type: SearchConnection["type"]): SearchConnection {
  let n = existing.filter((c) => c.type === type).length + 1;
  while (existing.some((c) => c.name === `${type}-${n}`)) n += 1;
  return { name: `${type}-${n}`, type, base_url: "", monthly_credit_budget: null, enabled: true };
}

/** Move one item up (-1) or down (+1) in a list; the list order is the priority. */
export function moved<T>(items: T[], index: number, step: -1 | 1): T[] {
  const target = index + step;
  if (target < 0 || target >= items.length) return items;
  const next = [...items];
  [next[index], next[target]] = [next[target], next[index]];
  return next;
}

export function searchStatus(connection: SearchConnection): { ready: boolean; label: string } {
  if (!connection.enabled) return { ready: false, label: "Off" };
  if (connection.type === "searxng") return connection.base_url.trim() ? { ready: true, label: "Configured" } : { ready: false, label: "Needs an address" };
  return connection.api_key_set || connection.api_key?.trim() ? { ready: true, label: "Configured" } : { ready: false, label: "Needs an API key" };
}

/** Web search connections, tried top to bottom; the same provider can be added more than once (#299). */
export default function SearchConnections({ value, onChange }: { value: SearchConnection[]; onChange: (next: SearchConnection[]) => void }) {
  const openCards = useOpenCards();
  const update = (index: number, patch: Partial<SearchConnection>) => onChange(value.map((c, i) => (i === index ? { ...c, ...patch } : c)));
  return (
    <section aria-label="Search connections" className="space-y-3">
      <p className="text-xs leading-5 text-muted">
        Prophet tries enabled, configured connections in order. It tries the next one when a provider finds nothing, is blocked, or has used its monthly credits.
      </p>
      {value.length === 0 ? <p className="text-sm text-muted">No search connection. Prophet cannot search the web until you add one.</p> : null}
      <ol className="space-y-3">
        {value.map((connection, index) => {
          const kind = KINDS.find((item) => item.kind === connection.type);
          const status = searchStatus(connection);
          return (
            <ConnectionCard
              key={index}
              position={index + 1}
              title={connection.name === connection.type ? kind?.label ?? connection.type : `${kind?.label ?? connection.type} · ${connection.name}`}
              status={status.label}
              ready={status.ready}
              statusTone={status.ready || !connection.enabled ? "muted" : "caution"}
              open={openCards.isOpen(index, !status.ready && connection.enabled)}
              onOpenChange={(open) => openCards.setOpen(index, open)}
              enabled={connection.enabled}
              onEnabledChange={(enabled) => update(index, { enabled })}
              onMoveUp={index > 0 ? () => { openCards.move(index, -1); onChange(moved(value, index, -1)); } : undefined}
              onMoveDown={index < value.length - 1 ? () => { openCards.move(index, 1); onChange(moved(value, index, 1)); } : undefined}
              onRemove={() => { openCards.remove(index); onChange(value.filter((_, i) => i !== index)); }}
              advanced={<label className="block text-xs text-muted">Name<input className={inputClass} value={connection.name} onChange={(e) => update(index, { name: e.target.value })} /></label>}
            >
              <label className="block text-xs text-muted">
                Kind
                <select className={inputClass} value={connection.type} onChange={(e) => update(index, { type: e.target.value as SearchConnection["type"] })}>
                  {KINDS.map((item) => <option key={item.kind} value={item.kind}>{item.label}</option>)}
                </select>
              </label>
              {kind ? <p className="text-xs text-muted">{kind.hint}</p> : null}
              {connection.type === "searxng" ? (
                <label className="block text-xs text-muted">Address<input type="url" className={inputClass} value={connection.base_url} placeholder="http://127.0.0.1:8080" onChange={(e) => update(index, { base_url: e.target.value })} /></label>
              ) : (
                <div className="grid gap-3 sm:grid-cols-2">
                  <label className="text-xs text-muted">API key<input type="password" autoComplete="off" className={inputClass} value={connection.api_key ?? ""} placeholder={connection.api_key_set ? "Saved. Leave blank to keep it" : "Paste the API key"} onChange={(e) => update(index, { api_key: e.target.value })} /></label>
                  <label className="text-xs text-muted">Monthly credit limit<input type="number" min={1} className={inputClass} value={connection.monthly_credit_budget ?? ""} placeholder="No limit" onChange={(e) => update(index, { monthly_credit_budget: e.target.value ? Math.max(1, Number(e.target.value)) : null })} /></label>
                </div>
              )}
            </ConnectionCard>
          );
        })}
      </ol>
      <button type="button" className="workspace-control" onClick={() => onChange([...value, newSearchConnection(value, "searxng")])}>Add connection</button>
    </section>
  );
}
