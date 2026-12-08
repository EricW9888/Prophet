"use client";

import { useCallback, useEffect, useState } from "react";
import AlertList from "@/components/AlertList";
import { apiFetch, type AlertInbox as Inbox, type InboxAlert } from "@/lib/api";

/** Every retained alert, newest first, with older ones a click away. */
export default function AlertInbox() {
  const [items, setItems] = useState<InboxAlert[]>([]);
  const [unread, setUnread] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");

  const load = useCallback((before?: string) => {
    const query = new URLSearchParams({ limit: "20", ...(before ? { before } : {}) });
    return apiFetch<Inbox>(`/notifications/inbox?${query}`).then(
      (page) => {
        setItems((current) => (before ? [...current, ...page.items] : page.items));
        setUnread(page.unread);
        setHasMore(page.has_more);
        setState("ready");
      },
      () => setState("error"),
    );
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const markRead = async (ids?: string[]) => {
    await apiFetch("/notifications/inbox/read", { method: "POST", body: JSON.stringify({ ids: ids ?? null }) }).catch(() => undefined);
    setItems((current) => current.map((item) => (!ids || ids.includes(item.id) ? { ...item, read: true } : item)));
    setUnread((count) => (ids ? Math.max(0, count - ids.length) : 0));
  };

  if (state === "ready" && !items.length) return null;
  return (
    <section id="alerts" aria-labelledby="alerts-heading" className="mt-8 scroll-mt-24">
      <div className="flex items-center justify-between gap-3 border-b border-line pb-2">
        <h2 id="alerts-heading" className="text-base font-semibold">Alerts{unread ? ` · ${unread} unread` : ""}</h2>
        {unread ? <button type="button" className="workspace-control" onClick={() => void markRead()}>Mark all read</button> : null}
      </div>
      {state === "error" ? <p role="status" className="mt-3 text-sm text-caution">Alerts could not be loaded.</p> : null}
      <AlertList items={items} onOpen={(alert) => { if (!alert.read) void markRead([alert.id]); }} />
      {hasMore ? <button type="button" className="workspace-control mt-2" onClick={() => void load(items[items.length - 1]?.created_at)}>Show older alerts</button> : null}
    </section>
  );
}
