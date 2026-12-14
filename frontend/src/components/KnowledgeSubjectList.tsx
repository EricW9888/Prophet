"use client";

import { useEffect, useState } from "react";
import { apiFetch, type GraphSubjectList } from "@/lib/api";
import { formatUserLabel } from "@/lib/formatting";

const PAGE = 20;
type Sort = "connected" | "recent" | "name";

/**
 * Every stored subject (company, person, theme...), paged by the server, with
 * connections counted over all stored relationships rather than a loaded map.
 */
export default function KnowledgeSubjectList({ onOpen }: { onOpen: (nodeType: string, nodeId: string) => void }) {
  const [kind, setKind] = useState("");
  const [sort, setSort] = useState<Sort>("connected");
  const [offset, setOffset] = useState(0);
  const [list, setList] = useState<GraphSubjectList | null>(null);
  const [failure, setFailure] = useState<{ key: string; message: string } | null>(null);
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const requestKey = JSON.stringify([kind, sort, offset]);
  const loading = loadedKey !== requestKey && failure?.key !== requestKey;
  const error = failure?.key === requestKey ? failure.message : null;

  useEffect(() => {
    const controller = new AbortController();
    const query = new URLSearchParams({ sort, offset: String(offset), limit: String(PAGE) });
    if (kind) query.set("kind", kind);
    const key = JSON.stringify([kind, sort, offset]);
    void apiFetch<GraphSubjectList>(`/graph/subjects?${query}`, { signal: controller.signal }).then(
      result => { setList(result); setLoadedKey(key); },
      err => { if (!controller.signal.aborted) setFailure({ key, message: err instanceof Error ? err.message : "Could not load subjects." }); },
    );
    return () => controller.abort();
  }, [kind, sort, offset]);

  const total = list?.total ?? 0;
  const all = list?.kinds.reduce((sum, entry) => sum + entry.count, 0) ?? 0;
  return <div className="mt-3">
    <div className="flex flex-wrap items-center gap-2">
      <label className="flex w-full min-w-0 items-center gap-2 text-sm text-muted sm:w-auto">
        Kind
        <select className="workspace-control min-w-0 flex-1 sm:flex-none" value={kind} onChange={event => { setKind(event.target.value); setOffset(0); }}>
          <option value="">All subjects{list ? ` · ${all.toLocaleString()}` : ""}</option>
          {list?.kinds.map(entry => <option key={entry.kind} value={entry.kind}>{formatUserLabel(entry.kind)} · {entry.count.toLocaleString()}</option>)}
        </select>
      </label>
      <label className="flex w-full min-w-0 items-center gap-2 text-sm text-muted sm:w-auto">
        Sort
        <select className="workspace-control min-w-0 flex-1 sm:flex-none" value={sort} onChange={event => { setSort(event.target.value as Sort); setOffset(0); }}>
          <option value="connected">Most connected</option>
          <option value="recent">Recently connected</option>
          <option value="name">Name A–Z</option>
        </select>
      </label>
    </div>
    {error ? <p role="alert" className="mt-3 text-sm text-muted">Could not load subjects. {error}</p> : null}
    {list && !error ? <>
      <p className="mt-3 text-sm text-muted" role="status">{loading ? "Loading…" : `${total.toLocaleString()} subjects. Connections count every stored relationship. Choose one to see its evidence and connections.`}</p>
      <ul className="mt-2 divide-y divide-line" aria-busy={loading}>{list.items.map(item => <li key={`${item.node_type}:${item.node_id}`}>
        <button className="flex w-full items-baseline justify-between gap-4 px-3 py-2 text-left hover:bg-panel-muted focus-visible:outline-2 focus-visible:outline-current" onClick={() => onOpen(item.node_type, item.node_id)}>
          <span className="min-w-0 truncate text-sm font-medium" title={item.label}>{item.label}</span>
          <span className="shrink-0 text-xs text-muted">{formatUserLabel(item.kind)} · {item.connections.toLocaleString()} {item.connections === 1 ? "connection" : "connections"}</span>
        </button>
      </li>)}</ul>
      {total > PAGE && <div className="mt-2 flex items-center gap-3 text-sm">
        <button className="workspace-control" disabled={!offset || loading} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</button>
        <span>{(offset + 1).toLocaleString()}–{Math.min(offset + PAGE, total).toLocaleString()} of {total.toLocaleString()}</span>
        <button className="workspace-control" disabled={offset + PAGE >= total || loading} onClick={() => setOffset(offset + PAGE)}>Next</button>
      </div>}
    </> : !error ? <p role="status" className="mt-3 text-sm text-muted">Loading subjects…</p> : null}
  </div>;
}
