import Link from "next/link";
import type { ReviewDomain, ReviewQueueCounts, ReviewWork } from "@/lib/api";

export function reviewDomain(value: string | null): ReviewDomain | null {
  return value === "investment" || value === "portfolio_data" ? value : null;
}

// Review lists the owner's decisions; Prophet's own work is a separate view.
export function reviewWork(value: string | null): ReviewWork {
  return value === "prophet" ? "prophet" : "owner";
}

export function reviewPagePath(domain: ReviewDomain | null, offset = 0, work: ReviewWork = "owner") {
  const params = new URLSearchParams();
  if (domain) params.set("domain", domain);
  if (domain !== "investment") params.set("exclude_item_type", "mailbox_identity");
  if (offset) params.set("offset", String(offset));
  params.set("acted_on_by", work);
  return `/review/queue/page${params.size ? `?${params}` : ""}`;
}

// Filtering the queue must not replace the owner's prepared challenge draft.
export function reviewSelectionKey(targetKey: string) {
  const params = new URLSearchParams(targetKey);
  params.delete("domain");
  params.delete("work");
  return params.toString();
}

export function reviewDomainLabel(domain: ReviewDomain | null) {
  return domain === "investment" ? "Investment" : domain === "portfolio_data" ? "Portfolio data" : "All";
}

/** What an empty review list says. It never says nothing needs the owner while
 * the other purpose holds items for them. */
export function reviewEmptyState({ domain, work, counts, showReceipts }: {
  domain: ReviewDomain | null;
  work: ReviewWork;
  counts: ReviewQueueCounts;
  showReceipts: boolean;
}): { title: string; description: string; elsewhere?: ReviewDomain } {
  if (showReceipts) return { title: "No other checks pending", description: "Brokerage email comparisons are listed below." };
  if (work === "prophet") return { title: "Prophet has no work of its own queued", description: "New concerns will appear here." };
  const other: ReviewDomain | null = domain === "investment" ? "portfolio_data" : domain === "portfolio_data" ? "investment" : null;
  const waiting = other ? counts[other] : 0;
  if (other && waiting > 0) {
    return {
      title: domain === "investment" ? "No investment decisions pending" : "No portfolio records to confirm",
      description: `${waiting.toLocaleString()} ${other === "investment" ? "investment" : "portfolio data"} ${waiting === 1 ? "item waits" : "items wait"} for you.`,
      elsewhere: other,
    };
  }
  return { title: "Nothing needs your decision", description: "New concerns will appear here." };
}

export default function ReviewDomainFilters({ domain, counts, targetKey }: { domain: ReviewDomain | null; counts: ReviewQueueCounts; targetKey: string }) {
  return <nav aria-label="Review purpose" className="mt-4 flex flex-wrap gap-2">
    {([null, "investment", "portfolio_data"] as const).map(value => {
      const params = new URLSearchParams(targetKey);
      params.set("domain", value ?? "all");
      const count = value ? counts[value] : counts.investment + counts.portfolio_data;
      return <Link key={value ?? "all"} href={`/verification${params.size ? `?${params}` : ""}`} aria-current={domain === value ? "page" : undefined} className={`rounded border px-3 py-2 text-sm ${domain === value ? "border-action bg-action/10 text-action" : "border-line text-muted"}`}>
        {reviewDomainLabel(value)} · {count}
      </Link>;
    })}
  </nav>;
}
