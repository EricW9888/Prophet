import { labelText } from "@/lib/formatting";

/**
 * What an evidence item is, in words: its kind and where it came from
 * ("Profitability · eaton.com"). A record id is the last resort, never the
 * first (2026-12-03: every item was titled "fundamental:<uuid>").
 */
export function evidenceTitle(item: Record<string, unknown>, index: number): string {
  if (typeof item.title === "string" && item.title.trim()) return item.title;
  const kind = typeof item.kind === "string" && item.kind.trim() ? labelText(item.kind) : null;
  let where = typeof item.source_name === "string" && item.source_name.trim() ? item.source_name : null;
  if (!where && typeof item.source === "string" && item.source.trim() && !/^[a-z_]+:[0-9a-f-]{8,}/i.test(item.source)) where = item.source;
  if (!where && typeof item.url === "string") {
    try { where = new URL(item.url).hostname.replace(/^www\./, ""); } catch { where = null; }
  }
  const words = [kind, where].filter(Boolean).join(" · ");
  return words || String(item.ref ?? `Evidence ${index + 1}`);
}
