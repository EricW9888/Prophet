import Link from "next/link";

export default function PortfolioDataReviewNotice({ count }: { count: number }) {
  if (!count) return null;
  return <aside className="min-w-0 rounded-lg border border-amber-200 bg-amber-50/50 p-4 text-sm dark:border-amber-900 dark:bg-amber-950/20">
    <p className="font-semibold">{count} portfolio {count === 1 ? "record needs" : "records need"} your check</p>
    <p className="mt-1 text-muted">These are brokerage records Prophet could not match with certainty, or entries it is holding back. Check them before relying on the records they affect. Research carries on meanwhile.</p>
    <Link href="/verification?domain=portfolio_data" className="mt-2 inline-block text-action underline">Check portfolio records</Link>
  </aside>;
}
