"use client";

import Link from "next/link";
import { modelWorkHref } from "@/lib/workflows";
import { useCallback, useEffect, useState } from "react";

import AppNav from "@/components/AppNav";
import PageHeader from "@/components/PageHeader";
import PortfolioReviewLinks from "@/components/PortfolioReviewLinks";
import ProviderStatusLine from "@/components/ProviderStatusLine";
import SourceProvenanceLinks from "@/components/SourceProvenanceLinks";
import TodayLeads from "@/components/TodayLeads";
import { WorkspaceRead, WorkspaceSkeleton } from "@/components/WorkspaceState";
import {
  apiFetch,
  type Briefing,
  type DashboardSummary,
  type PortfolioOverview,
  type ReviewQueuePage,
  type ShadowExperiment,
} from "@/lib/api";
import { safeFormatCurrency, safeFormatSignedCurrency } from "@/lib/formatting";
import { dayChangeTotal } from "@/lib/positions-table";
import { isFinishedPaperRun, shadowCheckpointActivity, shadowCheckpointFellBack, shadowCheckpointStatus } from "@/lib/shadow-checkpoint";
import { useWorkspaceReads } from "@/lib/workspace-reads";
import { formatWhen } from "@/lib/dates";
import { producedByName } from "@/lib/produced-by";
import { channelText, pricedInFigures, pricedInSummary } from "@/lib/priced-in";
import { briefingResearchHref, reviewChallengeHref, reviewConcernHref, reviewRecordLink, reviewSubject } from "@/lib/workflows";

const KIND_LABEL = { danger: "Potential risk", opportunity: "Potential opportunity", context: "Context" } as const;
const KIND_TONE = { danger: "text-negative", opportunity: "text-positive", context: "text-muted" } as const;
const CLAIM_LABEL: Record<string, string> = { forecast: "Source forecast", assessment: "Source assessment", reported_fact: "Reported" };
const BRIEFING_REFRESH = {
  running: "Refreshing the briefing.",
  waiting_for_model: "Refresh waiting for a model.",
  failed: "Latest briefing refresh failed.",
} as const;
const REVIEWS = 3;

type Reads = {
  stories: Briefing | null;
  summary: DashboardSummary | null;
  overview: PortfolioOverview | null;
  reviews: ReviewQueuePage | null;
  experiments: ShadowExperiment[] | null;
};

const paths: Record<keyof Reads, string> = {
  stories: "/briefing",
  summary: "/dashboard/summary",
  overview: "/portfolio/overview?refresh=false",
  // Only the owner's decisions; Prophet's own work stays in Review.
  reviews: `/review/queue/page?domain=investment&acted_on_by=owner&limit=${REVIEWS}`,
  experiments: "/shadow/experiments",
};

export default function TodayPage() {
  const [reads, setReads] = useState<Reads>({ stories: null, summary: null, overview: null, reviews: null, experiments: null });
  const { read, status } = useWorkspaceReads<keyof Reads>();
  const refresh = useCallback(<K extends keyof Reads>(key: K, replace = true) => (
    read<NonNullable<Reads[K]>>(key, paths[key], (data) => setReads((current) => ({ ...current, [key]: data })), replace)
  ), [read]);

  useEffect(() => {
    const load = () => {
      if (document.hidden) return;
      void refresh("stories", false);
      void refresh("summary", false);
      void refresh("overview", false);
      void refresh("reviews", false);
      void refresh("experiments", false);
    };
    void load();
    const timer = window.setInterval(load, 60000);
    document.addEventListener("visibilitychange", load);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", load);
    };
  }, [refresh]);

  const briefing = reads.stories;
  const [dismissed, setDismissed] = useState<string[]>([]);
  const [dismissal, setDismissal] = useState<Record<string, "saving" | "error">>({});
  const stories = briefing?.stories.filter((story) => !dismissed.includes(story.key));
  const dismissStory = async (key: string) => {
    setDismissal((state) => ({ ...state, [key]: "saving" }));
    try {
      await apiFetch("/briefing/feedback", { method: "POST", body: JSON.stringify({ key, action: "dismissed" }) });
      setDismissed((keys) => [...keys, key]);
    } catch {
      setDismissal((state) => ({ ...state, [key]: "error" }));
    }
  };
  // Track opens a watch for the story's follow-up question; the server checks
  // each new source about the company against it.
  const [tracking, setTracking] = useState<Record<string, "saving" | "tracked" | string>>({});
  const track = async (key: string) => {
    setTracking((state) => ({ ...state, [key]: "saving" }));
    try {
      await apiFetch("/briefing/track", { method: "POST", body: JSON.stringify({ key }), headers: { "Content-Type": "application/json" } });
      setTracking((state) => ({ ...state, [key]: "tracked" }));
    } catch (error) {
      setTracking((state) => ({ ...state, [key]: error instanceof Error ? error.message : "Could not start the watch." }));
    }
  };
  const day = reads.overview ? dayChangeTotal(reads.overview.holdings ?? []) : null;
  const mine = (reads.experiments ?? []).filter((experiment) => experiment.initiated_by === "user" && !isFinishedPaperRun(experiment));

  return (
    <div className="min-h-screen bg-background text-foreground">
      <AppNav />
      <main className="workspace-frame space-y-6 py-8">
        <PageHeader title="Today" />
        <ProviderStatusLine compact>
          <Link href={modelWorkHref} className="hover:underline">Model work</Link>
        </ProviderStatusLine>

        <section aria-labelledby="today-account" className="flex flex-wrap items-baseline gap-x-6 gap-y-1 border-y border-line py-3">
          <h2 id="today-account" className="text-sm font-semibold">Estimated account value</h2>
          <WorkspaceRead inline name="Account value" state={status.summary} retry={() => void refresh("summary")} placeholder={<span className="text-sm text-muted">Loading estimate…</span>}>
            <span className="text-lg font-semibold tabular-nums">{safeFormatCurrency(reads.summary?.total_value, 2)}</span>
          </WorkspaceRead>
          {day?.covered ? (
            <span className="text-sm text-muted">
              <span className={`font-medium tabular-nums ${day.total >= 0 ? "text-positive" : "text-negative"}`}>{safeFormatSignedCurrency(day.total)}</span>
              {` holdings day change${day.covered < day.count ? ` · ${day.covered}/${day.count} covered` : ""}${status.overview?.error ? " · last loaded" : ""}`}
            </span>
          ) : status.overview?.error ? <span className="text-sm text-muted">Holdings change unavailable.</span> : null}
          <Link href="/" className="ml-auto text-sm font-medium text-action hover:underline">Portfolio</Link>
        </section>

        <div className="grid gap-6 xl:grid-cols-[1.4fr_1fr]">
          <div className="min-w-0 space-y-6">
          <section aria-labelledby="today-stories" className="min-w-0 space-y-3">
            <div className="flex items-baseline justify-between gap-3">
              <div>
                <h2 id="today-stories" className="text-lg font-semibold">What matters now</h2>
                {briefing ? (
                  <p className="text-xs text-muted" role="status">
                    {briefing.refresh_state ? (
                      <span className="font-medium text-foreground">{BRIEFING_REFRESH[briefing.refresh_state]}{" "}</span>
                    ) : null}
                    {briefing.basis === "model" && briefing.generated_at
                      ? `Ranked for investment relevance${producedByName(briefing.produced_by) ? ` by ${producedByName(briefing.produced_by)}` : ""} ${formatWhen(briefing.generated_at)}`
                      : "Recent developments are awaiting a ranking."}
                  </p>
                ) : null}
              </div>
              <Link href="/timeline" className="text-sm font-medium text-action hover:underline">Feed</Link>
            </div>
            <WorkspaceRead name="Feed" state={status.stories} retry={() => void refresh("stories")} placeholder={<WorkspaceSkeleton label="Loading Feed" rows={4} />}>
            {stories?.length ? (
              <ol className="divide-y divide-line border-y border-line">
                {stories.map((story) => {
                  const lead = story.lead_statement ?? story.statements[0];
                  const claimLabel = story.lead_claim_kind
                    ? CLAIM_LABEL[story.lead_claim_kind]
                    : story.evidence_id ? "Reported" : undefined;
                  const when = story.when ? new Date(story.when).toLocaleDateString([], { month: "short", day: "numeric" }) : null;
                  const upcoming = story.upcoming;
                  const context = [story.subjects.slice(0, 3).join(", "), story.source_name].filter(Boolean).join(" · ");
                  const related = story.related_reporting?.filter((report) => report.evidence_id) ?? [];
                  return (
                    <li key={`${story.key}:${lead ?? ""}`} className="py-3">
                      <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted">
                        {story.kind ? <span className={`font-semibold ${KIND_TONE[story.kind]}`}>{KIND_LABEL[story.kind]}</span> : null}
                        {context ? <span>{context}</span> : null}
                        {when ? <span>{story.when_label} {when}</span> : null}
                      </p>
                      {lead ? <p className="mt-1 font-medium leading-relaxed text-foreground">{claimLabel ? <span className="text-muted">{claimLabel} · </span> : null}{lead}</p> : null}
                      {story.decision_relevance && story.relevance_basis?.evidence_id ? (
                        <p className="mt-1 text-sm leading-relaxed text-muted">
                          <span className="font-medium text-foreground">Why it matters</span>{" "}{story.decision_relevance}{" "}
                          <Link href={`/sources/evidence/${story.relevance_basis.evidence_id}`} prefetch={false} className="text-xs font-medium text-action hover:underline">Evidence for relevance</Link>
                        </p>
                      ) : null}
                      {story.why_it_matters ? (
                        <p className="mt-1 text-sm leading-relaxed text-muted">
                          <span className="font-medium text-foreground">What it could change</span>{" "}{story.why_it_matters}
                        </p>
                      ) : null}
                      {story.implication?.priced_in.length ? (
                        <div className="mt-1 text-sm leading-relaxed text-muted">
                          <p>
                            <span className="font-medium text-foreground">Priced in?</span>{" "}
                            {pricedInSummary(story.implication.priced_in)}
                          </p>
                          <details className="mt-1 text-xs">
                            <summary className="cursor-pointer font-medium text-action">How it could act</summary>
                            {story.implication.summary ? <p className="mt-1">{story.implication.summary}</p> : null}
                            <ul className="mt-1 space-y-1">
                              {story.implication.channels.map((channel) => (
                                <li key={channel.name}>
                                  <span className="font-medium text-foreground">{channelText(channel)}.</span> {channel.reasoning}
                                </li>
                              ))}
                            </ul>
                            {story.implication.priced_in.map((entry) => (
                              <p key={entry.ticker} className="mt-1"><span className="font-medium text-foreground">{pricedInFigures(entry)}</span> {entry.reasoning}</p>
                            ))}
                            {story.implication.evidence_needed ? <p className="mt-1"><span className="font-medium text-foreground">Would settle it:</span> {story.implication.evidence_needed}</p> : null}
                            <p className="mt-1">Moves are close to close against the benchmark since the source became public. Prices move for many reasons, so a move is compared with what this development implies and with how much the security usually moves, not taken as its effect.</p>
                          </details>
                        </div>
                      ) : null}
                      {story.next_check ? (
                        <p className="mt-1 text-sm leading-relaxed text-muted">
                          <span className="font-medium text-foreground">Check next</span>{" "}{story.next_check}
                        </p>
                      ) : null}
                      {upcoming ? (
                        <p className="mt-1 text-sm leading-relaxed text-muted">
                          <span className="font-medium text-foreground">Upcoming for this issuer</span>{" "}
                          {upcoming.statement}{" "}
                          <Link href={`/sources/evidence/${upcoming.evidence_id}`} prefetch={false} className="font-medium text-action hover:underline">
                            Schedule source · {upcoming.source_name}
                          </Link>
                        </p>
                      ) : null}
                      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-2 text-xs">
                        <Link href={briefingResearchHref(story)} prefetch={false} className="font-medium text-action hover:underline">{story.next_check ? "Investigate in Chat" : "Ask in Chat"}</Link>
                        {story.next_check && story.subject_type === "entity" ? (
                          story.tracked || tracking[story.key] === "tracked" ? (
                            <Link href="/chat?view=Watches" prefetch={false} className="text-muted hover:text-foreground hover:underline">Tracking · see watch</Link>
                          ) : (
                            <button type="button" className="font-medium text-action hover:underline disabled:opacity-60" disabled={tracking[story.key] === "saving"} title="Watch new sources about this company for the answer" onClick={() => void track(story.key)}>
                              {tracking[story.key] === "saving" ? "Tracking…" : "Track"}
                            </button>
                          )
                        ) : null}
                        <button type="button" className="text-muted hover:text-foreground hover:underline disabled:opacity-60" disabled={dismissal[story.key] === "saving"} onClick={() => void dismissStory(story.key)}>
                          {dismissal[story.key] === "saving" ? "Saving…" : "Not relevant"}
                        </button>
                        {dismissal[story.key] === "error" ? <span role="status" className="text-caution">Could not save feedback. Try again.</span> : null}
                        {tracking[story.key] && !["saving", "tracked"].includes(tracking[story.key]) ? <span className="text-caution">{tracking[story.key]}</span> : null}
                        {story.evidence_id ? <SourceProvenanceLinks evidenceId={story.evidence_id} sourceName={story.source_name ?? "Source"} url={story.url ?? null} urlKind={story.url ? "evidence_item" : "unavailable"} compact /> : null}
                      </div>
                      {story.relevance_basis || story.impact_basis || related.length ? (
                        <details className="mt-2 text-xs leading-relaxed text-muted">
                          <summary className="cursor-pointer font-medium text-action">Evidence and related reporting</summary>
                          {story.relevance_basis?.source_passage && story.relevance_basis.source_passage !== story.impact_basis?.source_passage ? (
                            <blockquote className="my-2 border-l-2 border-line pl-2">{story.relevance_basis.source_passage}</blockquote>
                          ) : null}
                          {story.impact_basis ? (
                            <blockquote className="my-2 border-l-2 border-line pl-2">
                              {story.impact_basis.source_passage ?? story.impact_basis.statement}
                              {story.impact_basis.evidence_id ? <Link href={`/sources/evidence/${story.impact_basis.evidence_id}`} prefetch={false} className="ml-2 font-medium text-action hover:underline">{story.impact_basis.source_name ?? "Impact evidence"}</Link> : null}
                            </blockquote>
                          ) : null}
                          {related.map((report) => (
                            <p key={report.evidence_id} className="mt-1">
                              <Link href={`/sources/evidence/${report.evidence_id}`} prefetch={false} className="font-medium text-action hover:underline">{report.title ?? report.source_name ?? "Related evidence"}</Link>
                            </p>
                          ))}
                        </details>
                      ) : null}
                    </li>
                  );
                })}
              </ol>
            ) : (
              <p className="text-sm text-muted">No developments in the current briefing.</p>
            )}
            </WorkspaceRead>
          </section>
          <TodayLeads />
          </div>

          {/* Decisions waiting for the owner come first on a narrow screen; beside the briefing on a wide one. */}
          <div className="order-first min-w-0 space-y-6 xl:order-none">
            <section aria-labelledby="today-review" className="space-y-3">
              <div className="flex items-baseline justify-between gap-3">
                <h2 id="today-review" className="text-lg font-semibold">Waiting for you</h2>
                <Link href="/verification" className="text-sm font-medium text-action hover:underline">Review</Link>
              </div>
              <PortfolioReviewLinks summary={reads.summary} />
              <WorkspaceRead name="Review" state={status.reviews} retry={() => void refresh("reviews")}>
              {reads.reviews ? (
                <>
                  <p className="text-sm text-muted">
                    {reads.reviews.total ? `${reads.reviews.total} investment ${reads.reviews.total === 1 ? "decision" : "decisions"} pending` : "No investment decisions pending"}
                  </p>
                  {reads.reviews.items.length ? (
                    <ol className="divide-y divide-line border-y border-line">
                      {reads.reviews.items.map((item) => {
                        const record = reviewRecordLink(item);
                        const run = item.experiment_id && reads.experiments?.find(experiment => experiment.id === item.experiment_id);
                        return (
                          <li key={item.id} className="py-2">
                            <p className="text-sm font-medium text-foreground">{item.item_label}</p>
                            {run && <p className="mt-0.5 text-xs text-muted">{shadowCheckpointStatus(run)} · Run created {new Date(run.created_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}</p>}
                            {item.next_action ? <p className="mt-0.5 text-xs text-muted">{item.next_action}</p> : null}
                            {record || reviewSubject(item) || item.source_claim ? <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-xs">
                              {item.source_claim ? <Link href={reviewConcernHref(item.id)} className="font-medium text-action hover:underline">Review claim</Link> : null}
                              {record ? <Link href={record.href} className="text-action hover:underline">{record.label}</Link> : null}
                              {reviewSubject(item) ? <Link href={reviewChallengeHref(item)} prefetch={false} className="font-medium text-action hover:underline">Challenge with evidence</Link> : null}
                            </div> : null}
                          </li>
                        );
                      })}
                    </ol>
                  ) : null}
                </>
              ) : null}
              </WorkspaceRead>
            </section>

            <section aria-labelledby="today-experiments" className="space-y-3">
              <div className="flex items-baseline justify-between gap-3">
                <h2 id="today-experiments" className="text-lg font-semibold">Your active simulations</h2>
                <div className="flex flex-wrap justify-end gap-x-4 gap-y-1 text-sm font-medium text-action">
                  <Link href="/shadow" className="hover:underline">Simulate</Link>
                  <Link href="/shadow#finished-runs" className="hover:underline">Finished runs</Link>
                </div>
              </div>
              <WorkspaceRead name="experiments" state={status.experiments} retry={() => void refresh("experiments")}>
              {mine.length === 0 ? (
                <p className="text-sm text-muted">No active simulations.</p>
              ) : (
                <ol className="divide-y divide-line border-y border-line">
                  {mine.map((experiment) => {
                    const checkpoint = experiment.run_details.latest_checkpoint;
                    const deferral = experiment.run_details.checkpoint_deferral;
                    const activity = shadowCheckpointActivity(checkpoint, deferral);
                    return (
                      <li key={experiment.id} className="space-y-1 py-2">
                        <Link href={`/shadow#experiment-${experiment.id}`} className="text-sm font-medium text-action hover:underline">{experiment.name}</Link>
                        {activity ? (
                          <p className={`text-xs ${shadowCheckpointFellBack(checkpoint, deferral) ? "text-caution" : "text-muted"}`}>{activity}</p>
                        ) : null}
                        <p className="text-xs text-muted">{shadowCheckpointStatus(experiment)}</p>
                      </li>
                    );
                  })}
                </ol>
              )}
              </WorkspaceRead>
            </section>
          </div>
        </div>
      </main>
    </div>
  );
}
