import Link from "next/link";
import type { DashboardSummary } from "@/lib/api";
import { portfolioReviewHref, receiptReviewHref } from "@/lib/workflows";

export default function PortfolioReviewLinks({ summary }: { summary: DashboardSummary | null }) {
  const total = summary?.portfolio_data_review_total ?? 0;
  if (!total) return null;
  const emails = summary?.portfolio_data_review_type_counts?.mailbox_identity ?? 0;
  const holdings = summary?.portfolio_data_review_type_counts?.position ?? 0;
  const other = Math.max(0, total - emails - holdings);
  return <div className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
    {emails > 0 && <Link href={receiptReviewHref} className="font-medium text-action underline">{emails.toLocaleString()} brokerage {emails === 1 ? "email" : "emails"} to compare</Link>}
    {holdings > 0 && <Link href={portfolioReviewHref} className="font-medium text-action underline">{holdings.toLocaleString()} {holdings === 1 ? "holding" : "holdings"} to check</Link>}
    {other > 0 && <Link href={portfolioReviewHref} className="font-medium text-action underline">{other.toLocaleString()} portfolio {other === 1 ? "record" : "records"} to check</Link>}
  </div>;
}
