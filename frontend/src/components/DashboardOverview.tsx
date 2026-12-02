"use client";

import Link from "next/link";
import { type ReactNode, useCallback, useEffect, useState } from "react";

import type { DashboardSummary } from "@/lib/api";
import { useWorkspaceReads } from "@/lib/workspace-reads";
import { WorkspaceRead, WorkspaceSkeleton } from "@/components/WorkspaceState";
import ValuationCoverage from "@/components/ValuationCoverage";
import { safeFormatCurrency } from "@/lib/formatting";

function HeroMetric({ label, value, detail, href }: { label: string; value?: string; detail?: string; href?: string }) {
  const content = (
    <div className="h-full min-w-0 cursor-default border-t-2 border-line bg-panel px-1 py-3 transition-colors hover:border-line-strong sm:py-4">
      <p className="text-xs font-medium text-muted ">{label}</p>
      {value === undefined ? <WorkspaceSkeleton rows={1} /> : <>
        <p className="mt-1.5 break-words text-xl font-semibold text-foreground sm:text-2xl">{value}</p>
        <p className="mt-1 break-words text-sm leading-4 text-muted sm:text-xs">{detail}</p>
      </>}
    </div>
  );

  return href ? (
    <Link href={href} className="group block min-w-0">
       {content}
    </Link>
  ) : content;
}

/**
 * The account at a glance: value, cash and what waits for a decision, then
 * the chart and the watchlist. Everything else has one home elsewhere
 * (design pass 2026-12-02): system status in Activity, transactions and
 * broker statements in History, research questions in Review, experiments in
 * Simulate, risk and attribution in Risk.
 */
export default function DashboardOverview({ children, history }: { children?: ReactNode; history?: ReactNode }) {
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const { read, status } = useWorkspaceReads<"summary">();

  const loadSummary = useCallback(() => read<DashboardSummary>("summary", "/dashboard/summary", setSummary, false), [read]);

  useEffect(() => {
    void loadSummary();
    const interval = window.setInterval(() => {
      if (!document.hidden) void loadSummary();
    }, 15000);
    return () => window.clearInterval(interval);
  }, [loadSummary]);

  const metrics = (
      <section aria-label="Portfolio summary" className="grid min-w-0 grid-cols-2 gap-x-4 gap-y-3 lg:grid-cols-3">
          <HeroMetric
            label="Estimated account value"
            value={summary ? safeFormatCurrency(summary.total_value, 2) : undefined}
            detail={summary ? `${safeFormatCurrency(summary.total_market_value, 2)} holdings + recorded cash` : undefined}
          />
          <HeroMetric
            label="Recorded cash"
            value={summary ? safeFormatCurrency(summary.buying_power, 2) : undefined}
            detail="Reconstructed from recorded activity"
            href="/verification?domain=portfolio_data"
          />
          <HeroMetric
            label="Investment reviews"
            value={summary ? String(summary.review_queue_total ?? summary.review_queue?.length ?? 0) : undefined}
            detail={summary
              ? (summary.portfolio_data_review_total
                ? `Also ${summary.portfolio_data_review_total.toLocaleString()} brokerage emails to match, one task in Review`
                : "No brokerage emails waiting to be matched")
              : undefined}
            href="/verification"
          />
      </section>
  );

  return (
    <div className="min-w-0 space-y-6">
      <WorkspaceRead name="portfolio summary" state={status.summary} retry={() => void loadSummary()} placeholder={<>
        <p role="status" className="sr-only">Loading portfolio summary</p>
        {metrics}
      </>}>
        {metrics}
        {summary && <ValuationCoverage coverage={summary.valuation_coverage} />}
      </WorkspaceRead>

      <div className="space-y-6">
        {history ? <div id="portfolio-history" tabIndex={-1} className="space-y-4">{history}</div> : null}
        {children ? <div id="portfolio-holdings" tabIndex={-1}>{children}</div> : null}
      </div>
    </div>
  );
}
