"use client";

export type SearchConnection = {
  name: string;
  type: "searxng" | "tavily";
  base_url: string;
  monthly_credit_budget?: number | null;
  enabled: boolean;
  api_key_set?: boolean;
  api_key?: string;
};

const TYPES: Array<[SearchConnection["type"], string]> = [
  ["searxng", "SearXNG (free, self-hosted)"],
  ["tavily", "Tavily (metered)"],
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

function status(connection: SearchConnection): string {
  if (!connection.enabled) return "Off";
  if (connection.type === "searxng") return connection.base_url.trim() ? "Ready" : "Needs an address";
  return connection.api_key_set || connection.api_key?.trim() ? "Ready" : "Needs an API key";
}

/** Web search connections, tried top to bottom; the same provider can be added more than once (#299). */
export default function SearchConnections({ value, onChange }: { value: SearchConnection[]; onChange: (next: SearchConnection[]) => void }) {
  const update = (index: number, patch: Partial<SearchConnection>) => onChange(value.map((c, i) => (i === index ? { ...c, ...patch } : c)));
  return (
    <section aria-label="Search connections" className="space-y-3">
      <p className="text-xs leading-5 text-muted">
        Prophet searches with the first connection that is on and ready, and moves down the list when one finds nothing, is blocked, or has used its monthly credits. Add the same provider more than once to use several keys.
      </p>
      {value.length === 0 ? <p className="text-sm text-muted">No search connection. Prophet cannot search the web until you add one.</p> : null}
      <ol className="space-y-3">
        {value.map((connection, index) => (
          <li key={index} className="space-y-2 border border-line p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs text-muted">{index + 1}. {status(connection)}</span>
              <div className="flex flex-wrap gap-2">
                <button type="button" className="workspace-control" disabled={index === 0} onClick={() => onChange(moved(value, index, -1))} aria-label={`Move ${connection.name} up`}>Move up</button>
                <button type="button" className="workspace-control" disabled={index === value.length - 1} onClick={() => onChange(moved(value, index, 1))} aria-label={`Move ${connection.name} down`}>Move down</button>
                <button type="button" className="workspace-control" onClick={() => onChange(value.filter((_, i) => i !== index))}>Remove</button>
              </div>
            </div>
            <div className="grid gap-2 sm:grid-cols-2">
              <label className="text-xs text-muted">Name<input className={inputClass} value={connection.name} onChange={(e) => update(index, { name: e.target.value })} /></label>
              <label className="text-xs text-muted">Provider
                <select className={inputClass} value={connection.type} onChange={(e) => update(index, { type: e.target.value as SearchConnection["type"] })}>
                  {TYPES.map(([type, label]) => <option key={type} value={type}>{label}</option>)}
                </select>
              </label>
              {connection.type === "searxng" ? (
                <label className="text-xs text-muted sm:col-span-2">Address<input type="url" className={inputClass} value={connection.base_url} placeholder="http://127.0.0.1:8080" onChange={(e) => update(index, { base_url: e.target.value })} /></label>
              ) : (
                <>
                  <label className="text-xs text-muted">API key<input type="password" autoComplete="off" className={inputClass} value={connection.api_key ?? ""} placeholder={connection.api_key_set ? "Leave blank to keep the saved key" : "Paste the API key"} onChange={(e) => update(index, { api_key: e.target.value })} /></label>
                  <label className="text-xs text-muted">Monthly credit limit<input type="number" min={1} className={inputClass} value={connection.monthly_credit_budget ?? ""} placeholder="No limit" onChange={(e) => update(index, { monthly_credit_budget: e.target.value ? Math.max(1, Number(e.target.value)) : null })} /></label>
                </>
              )}
            </div>
            <label className="inline-flex items-center gap-1.5 text-sm"><input type="checkbox" checked={connection.enabled} onChange={(e) => update(index, { enabled: e.target.checked })} />On</label>
          </li>
        ))}
      </ol>
      <div className="flex flex-wrap gap-2">
        <button type="button" className="workspace-control" onClick={() => onChange([...value, newSearchConnection(value, "searxng")])}>Add SearXNG</button>
        <button type="button" className="workspace-control" onClick={() => onChange([...value, newSearchConnection(value, "tavily")])}>Add Tavily key</button>
      </div>
    </section>
  );
}
