"use client";

import { labelText } from "@/lib/formatting";
import { use, useEffect, useState } from "react";
import Link from "next/link";
import { Activity, Clock3, ExternalLink, Gauge, SearchCheck } from "lucide-react";

import AppNav from "@/components/AppNav";
import { apiFetch, ProfileDetail } from "@/lib/api";
import { researchHref } from "@/lib/workflows";
import WorkspaceState from "@/components/WorkspaceState";
import { readableName } from "@/lib/readable-name";
import BusinessMapSummary from "@/components/BusinessMapSummary";
import { judgementLabel, judgementOutcomeText, pricedInFigures } from "@/lib/priced-in";

function compactDate(value?: string | null) {
  if (!value) return "date unavailable";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" }).format(date);
}

function metricDisplay(metric: ProfileDetail["fundamental_metrics"][number]) {
  if (metric.value_text) return metric.value_text;
  if (metric.numeric_value == null) return "value not recorded";
  const suffix = metric.unit ? ` ${metric.unit}` : "";
  const prefix = metric.currency === "USD" ? "$" : "";
  return `${prefix}${metric.numeric_value.toLocaleString()}${suffix}`;
}

export default function ProfilePage({ params }: { params: Promise<{ id: string }> }) {
  const resolvedParams = use(params);
  return <ProfileWorkspace key={resolvedParams.id} profileId={resolvedParams.id} />;
}

function ProfileWorkspace({ profileId }: { profileId: string }) {
  const [profile, setProfile] = useState<ProfileDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [retryVersion, setRetryVersion] = useState(0);

  useEffect(() => {
    let cancelled = false;
    void apiFetch<ProfileDetail>(`/profiles/${profileId}`)
      .then((data) => {
        if (cancelled) return;
        setProfile(data);
        setError(null);
      })
      .catch((err) => { if (!cancelled) setError(err instanceof Error ? err.message : "Unable to load profile."); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [profileId, retryVersion]);

  const getStanceColor = (stance: string | null | undefined) => {
    switch (stance) {
      case "bullish":
        return "text-emerald-600 dark:text-emerald-400 bg-emerald-50 dark:bg-emerald-950/30 border-emerald-200 dark:border-emerald-800/50";
      case "bearish":
        return "text-red-600 dark:text-red-400 bg-red-50 dark:bg-red-950/30 border-red-200 dark:border-red-800/50";
      default:
        return "text-muted bg-slate-50 dark:bg-slate-800/50 border-slate-200 dark:border-slate-700";
    }
  };

  if (loading) {
    return (
      <div className="min-h-screen bg-background">
        <AppNav active="research" />
        <main className="workspace-frame py-6"><WorkspaceState kind="loading" title="Loading subject and evidence" description="Reading the retained view, contrary evidence and unresolved questions." /></main>
      </div>
    );
  }

  if (!profile || error) {
    return (
      <div className="min-h-screen bg-background">
        <AppNav active="research" />
        <main className="workspace-frame py-6"><WorkspaceState kind="error" title="Subject is unavailable" description={error ?? "This profile could not be found."} actionLabel="Retry" onAction={() => { setLoading(true); setRetryVersion(value => value + 1); }} /></main>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-background text-foreground font-sans pb-20">
      <AppNav active="research" />

      <header className="workspace-frame pt-8 pb-5 border-b border-line">
        <div className="flex flex-col md:flex-row md:items-start justify-between gap-6">
          <div className="space-y-2">
            <div className="flex items-center gap-3">
              <span className="px-2.5 py-0.5 text-xs font-bold text-muted bg-panel-muted border border-line rounded">
                {labelText(profile.subject_type)} PROFILE
              </span>
            </div>
            <h1 className="text-4xl sm:text-5xl font-extrabold tracking-tight text-foreground">{profile.subject_name}</h1>
            <div className="flex flex-wrap gap-3 pt-2 text-sm">
              <Link href={researchHref(profile, `Review the current view on ${profile.subject_name}. What changed, what evidence contradicts it, and what should I check next?`)} className="rounded border border-line px-3 py-2 text-action">Research this subject</Link>
              <Link href={`/verification?${new URLSearchParams({ subject_id: profile.subject_id, subject_type: profile.subject_type, subject_name: profile.subject_name })}#manual-challenge`} className="rounded border border-line px-3 py-2 text-action">Prepare a challenge</Link>
            </div>
            <details className="text-xs text-muted"><summary className="cursor-pointer">Record identity</summary>{profile.subject_id}</details>
          </div>
          <div className="flex flex-col sm:flex-row items-start sm:items-center gap-4">
            <div className={`flex flex-col p-3 rounded-lg border ${getStanceColor(profile.current_stance)} min-w-[140px]`}>
              <span className="text-xs font-bold opacity-70 mb-1">System stance</span>
              <span className="text-xl font-bold leading-none">{labelText(profile.current_stance ?? "no_view")}</span>
              <span className="text-xs font-medium mt-2 opacity-80">Confidence: {profile.confidence_band ?? "unknown"}</span>
            </div>
            <div className="flex flex-col p-3 bg-white dark:bg-[#111] border border-line rounded-lg min-w-[140px]">
              <span className="text-xs font-bold text-muted mb-1">Coverage score</span>
              <div className="flex items-baseline gap-1">
                <span className="text-2xl font-bold tracking-tight text-foreground leading-none">{profile.coverage_score == null ? "Not assessed" : profile.coverage_score.toFixed(1)}</span>
                {profile.coverage_score != null && <span className="text-sm text-muted">/ 100</span>}
              </div>
            </div>
          </div>
        </div>
      </header>

      <main className="workspace-frame py-6 grid grid-cols-1 lg:grid-cols-3 gap-8">
        <div className="lg:col-span-2 space-y-8">
          <section className="bg-white dark:bg-[#111] border border-line rounded-lg p-6">
            <h2 className="text-sm font-bold text-muted mb-4">Current view</h2>
            <p className="text-lg md:text-xl font-medium text-foreground leading-snug">
              {profile.current_thesis_summary ?? profile.executive_summary ?? "No current view yet."}
            </p>
          </section>

          {profile.subject_type === "entity" ? (
            <BusinessMapSummary entityId={profile.subject_id} className="border border-line bg-panel p-6" />
          ) : null}

          {(profile.fundamental_metrics?.length || profile.market_setup_signals?.length) ? (
            <section className="border-y border-line bg-white dark:bg-[#111]">
              {profile.fundamental_metrics?.length ? (
                <div className="px-6 py-6">
                  <div className="mb-4 flex items-start gap-3">
                    <Gauge className="mt-0.5 h-5 w-5 text-action" aria-hidden="true" />
                    <div>
                      <h2 className="text-sm font-bold text-muted">Fundamentals & valuation</h2>
                      <p className="mt-1 text-sm text-muted">
                        Source-dated measurements tied to this profile. Stale and contradictory values remain visible for review.
                      </p>
                    </div>
                  </div>
                  <div className="divide-y divide-line">
                    {profile.fundamental_metrics.map((metric) => (
                      <article key={metric.id} className="grid gap-3 py-4 first:pt-0 md:grid-cols-[minmax(0,0.7fr)_minmax(0,1.3fr)]">
                        <div>
                          <div className="flex flex-wrap items-center gap-2">
                            <h3 className="font-semibold text-foreground">{readableName(metric.metric_name)}</h3>
                            <span className="rounded bg-panel-muted px-2 py-0.5 text-xs font-medium text-muted">
                              {metric.metric_family.replaceAll("_", " ")}
                            </span>
                          </div>
                          <p className="mt-2 text-lg font-semibold text-foreground">{metricDisplay(metric)}</p>
                          <p className="mt-1 text-xs text-muted">
                            {[metric.ticker, metric.period_label, compactDate(metric.as_of ?? metric.public_time)].filter(Boolean).join(" · ")}
                          </p>
                        </div>
                        <div className="text-sm leading-relaxed text-foreground">
                          <p>{metric.investment_relevance ?? "Investment relevance has not been recorded yet."}</p>
                          {metric.next_test ? <p className="mt-2 text-muted">Next check: {metric.next_test}</p> : null}
                          <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted">
                            <span>{metric.freshness_status?.replaceAll("_", " ") ?? "freshness unscored"}</span>
                            <span aria-hidden="true">·</span>
                            <span>{metric.source_name ?? metric.source_type ?? "source unavailable"}</span>
                            {metric.url ? (
                              <a href={metric.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 font-medium text-action-strong hover:underline">
                                Open source <ExternalLink className="h-3 w-3" aria-hidden="true" />
                              </a>
                            ) : null}
                          </div>
                        </div>
                      </article>
                    ))}
                  </div>
                </div>
              ) : null}

              {profile.market_setup_signals?.length ? (
                <div className="border-t border-line px-6 py-6">
                  <div className="mb-4 flex items-start gap-3">
                    <Activity className="mt-0.5 h-5 w-5 text-caution" aria-hidden="true" />
                    <div>
                      <h2 className="text-sm font-bold text-muted">Setup and expectations</h2>
                      <p className="mt-1 text-sm text-muted">
                        What investors appeared to expect, what occurred, and the evidence still needed to score the signal.
                      </p>
                    </div>
                  </div>
                  <div className="divide-y divide-line">
                    {profile.market_setup_signals.map((signal) => (
                      <article key={signal.id} className="py-4 first:pt-0">
                        <div className="flex flex-wrap items-start justify-between gap-3">
                          <div>
                            <h3 className="font-semibold text-slate-950 dark:text-white">{signal.signal_name}</h3>
                            <p className="mt-1 text-xs text-muted">
                              {[signal.ticker, signal.signal_family.replaceAll("_", " "), compactDate(signal.as_of ?? signal.public_time)].filter(Boolean).join(" · ")}
                            </p>
                          </div>
                          <span className="rounded bg-amber-50 px-2 py-1 text-xs font-medium text-amber-800 dark:bg-amber-950/40 dark:text-amber-300">
                            {(signal.outcome_status ?? "unscored").replaceAll("_", " ")}
                          </span>
                        </div>
                        <div className="mt-3 grid gap-3 text-sm leading-relaxed md:grid-cols-2">
                          <p className="text-foreground">{signal.setup_context ?? "Setup context was not recorded."}</p>
                          <p className="text-muted">
                            {signal.actual_context ?? signal.price_reaction ?? signal.investment_relevance ?? "The later result has not been scored yet."}
                          </p>
                        </div>
                        {signal.outcome_status === "unscored" && signal.outcome_assessment_attempt ? (
                          <div className="mt-3 border-l-2 border-amber-300 pl-3 text-xs text-muted dark:border-amber-700">
                            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-medium text-foreground">
                              <span className="inline-flex items-center gap-1">
                                <Clock3 className="h-3.5 w-3.5" aria-hidden="true" />
                                Outcome review deferred
                              </span>
                              <span>
                                Attempt {signal.outcome_assessment_attempt.attempt_count ?? 1}
                                {signal.outcome_assessment_attempt.next_retry_at
                                  ? ` · eligible again ${compactDate(signal.outcome_assessment_attempt.next_retry_at)}`
                                  : ""}
                              </span>
                              {signal.outcome_assessment_attempt.research_followup?.started ? (
                                <span className="inline-flex items-center gap-1 text-action-strong">
                                  <SearchCheck className="h-3.5 w-3.5" aria-hidden="true" />
                                  Follow-up research started
                                </span>
                              ) : null}
                            </div>
                            <p className="mt-1">
                              {signal.outcome_assessment_attempt.rationale
                                ?? signal.outcome_assessment_attempt.limitations
                                ?? "Later evidence did not clear the confidence threshold."}
                            </p>
                          </div>
                        ) : null}
                        {signal.next_test ? <p className="mt-2 text-sm text-muted">Next check: {signal.next_test}</p> : null}
                        <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted">
                          <span>{signal.source_name ?? signal.source_type ?? "source unavailable"}</span>
                          {signal.url ? (
                            <a href={signal.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 font-medium text-caution hover:underline">
                              Open source <ExternalLink className="h-3 w-3" aria-hidden="true" />
                            </a>
                          ) : null}
                        </div>
                      </article>
                    ))}
                  </div>
                </div>
              ) : null}
            </section>
          ) : null}

          {profile.priced_in?.length ? (
            <section className="border border-line rounded-lg p-6 bg-white dark:bg-[#111]" aria-labelledby="priced-in-heading">
              <h2 id="priced-in-heading" className="text-sm font-bold text-muted">Priced in?</h2>
              <p className="mt-1 text-sm text-muted">
                Prophet&apos;s judgement of whether each development was already in the price, and how it turned out over the next 20 closes.
              </p>
              <ul className="mt-4 divide-y divide-line">
                {profile.priced_in.map((judgement) => (
                  <li key={`${judgement.ticker}-${judgement.assessed_at}`} className="py-3 first:pt-0">
                    <p className="text-xs text-muted">
                      {compactDate(judgement.assessed_at)} · <span className="font-medium text-foreground">{judgementLabel(judgement.assessment)}</span>
                    </p>
                    {judgement.statement ? <p className="mt-1 font-medium text-foreground">{judgement.statement}</p> : null}
                    <p className="mt-1 text-sm text-muted">{pricedInFigures(judgement)}</p>
                    <p className="mt-1 text-sm leading-relaxed text-muted">{judgement.reasoning}</p>
                    <p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted">
                      <span>{judgementOutcomeText(judgement)}</span>
                      {judgement.evidence_id ? (
                        <Link href={`/sources/evidence/${judgement.evidence_id}`} prefetch={false} className="font-medium text-action hover:underline">Source</Link>
                      ) : null}
                    </p>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}

          {profile.historical_analogy_lenses.length ? (
            <section className="bg-white dark:bg-[#111] border border-line rounded-lg p-6">
              <div className="flex items-start justify-between gap-4 mb-5">
                <div>
                  <h2 className="text-sm font-bold text-muted">Historical rhyme</h2>
                  <p className="mt-1 text-sm text-muted">
                    Causal analogies to test against current evidence, not predictions.
                  </p>
                </div>
              </div>
              <div className="space-y-4">
                {profile.historical_analogy_lenses.map((lens) => (
                  <article key={`${lens.name}-${lens.period ?? "period"}`} className="rounded-lg border border-line p-4">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-base font-bold text-foreground">{lens.name}</h3>
                      {lens.period ? (
                        <span className="rounded-none bg-panel-muted px-2 py-0.5 text-xs font-semibold text-muted">
                          {lens.period}
                        </span>
                      ) : null}
                    </div>
                    {lens.what_rhymes ? (
                      <p className="mt-3 text-sm leading-relaxed text-foreground">{lens.what_rhymes}</p>
                    ) : null}
                    <div className="mt-4 grid gap-3 md:grid-cols-2">
                      {lens.dominant_channel_test ? (
                        <div className="rounded-lg border border-line bg-slate-50 p-3 dark:bg-slate-950/40">
                          <p className="text-xs font-bold text-muted">Channel to test</p>
                          <p className="mt-1 text-sm text-foreground">{lens.dominant_channel_test}</p>
                        </div>
                      ) : null}
                      {lens.where_analogy_breaks ? (
                        <div className="rounded-lg border border-line bg-slate-50 p-3 dark:bg-slate-950/40">
                          <p className="text-xs font-bold text-muted">Break condition</p>
                          <p className="mt-1 text-sm text-foreground">{lens.where_analogy_breaks}</p>
                        </div>
                      ) : null}
                      {lens.portfolio_transmission ? (
                        <div className="rounded-lg border border-line bg-slate-50 p-3 dark:bg-slate-950/40">
                          <p className="text-xs font-bold text-muted">Portfolio route</p>
                          <p className="mt-1 text-sm text-foreground">{lens.portfolio_transmission}</p>
                        </div>
                      ) : null}
                      {lens.best_next_check ? (
                        <div className="rounded-lg border border-line bg-slate-50 p-3 dark:bg-slate-950/40">
                          <p className="text-xs font-bold text-muted">Best next check</p>
                          <p className="mt-1 text-sm text-foreground">{lens.best_next_check}</p>
                        </div>
                      ) : null}
                    </div>
                    {lens.investor_questions.length ? (
                      <ul className="mt-4 space-y-2">
                        {lens.investor_questions.slice(0, 3).map((question) => (
                          <li key={question} className="text-sm text-foreground">
                            <span className="mr-2 text-muted">•</span>
                            {question}
                          </li>
                        ))}
                      </ul>
                    ) : null}
                  </article>
                ))}
              </div>
            </section>
          ) : null}

          <section className="bg-red-50/50 dark:bg-red-950/10 border border-red-100 dark:border-red-900/30 rounded-lg p-6">
            <h2 className="text-sm font-bold text-red-800 dark:text-red-400 mb-4">What would falsify this</h2>
            <ul className="space-y-3">
              {profile.what_would_falsify.length ? profile.what_would_falsify.map((item, i) => (
                <li key={i} className="flex items-start gap-3">
                  <span className="flex-shrink-0 w-5 h-5 rounded-full bg-red-100 dark:bg-red-900/50 flex items-center justify-center mt-0.5">
                    <span className="w-1.5 h-1.5 rounded-full bg-red-600 dark:bg-red-400"></span>
                  </span>
                  <span className="text-foreground">{item}</span>
                </li>
              )) : <li className="text-sm text-muted">No falsifiers recorded yet.</li>}
            </ul>
          </section>

          <section className="border border-line rounded-lg p-6 bg-white dark:bg-[#111]">
            <h2 className="text-sm font-bold text-muted mb-4">Recent evidence</h2>
            <div className="space-y-3">
              {profile.recent_evidence.map((item) => (
                <div key={item.id} className="rounded-lg border border-line p-4">
                  <div className="flex items-center justify-between gap-4">
                    <span className="text-xs text-muted">{labelText(item.node_type)}</span>
                    <span className="text-xs font-mono text-muted">{item.tier ?? "unknown"}</span>
                  </div>
                  <p className="mt-2 text-sm text-foreground">{item.text}</p>
                  {item.source_evidence_id ? <Link href={`/sources/evidence/${item.source_evidence_id}`} className="mt-3 inline-block text-xs text-action hover:underline">Inspect original receipt and source dates</Link> : <p className="mt-3 text-xs text-muted">No original receipt is linked to this node.</p>}
                </div>
              ))}
            </div>
          </section>
        </div>

        <div className="space-y-6">
          <section className="bg-white dark:bg-[#111] border border-line rounded-lg p-6">
            <h3 className="text-xs font-bold text-muted mb-5 border-b border-slate-100 dark:border-slate-800 pb-2">Coverage audit</h3>
            <div className="space-y-4">
              <div>
                <span className="text-xs text-muted block mb-1">Missing Evidence Classes</span>
                <div className="flex flex-wrap gap-2">
                  {profile.missing_evidence.map((item) => (
                    <span key={item.id} className="inline-flex items-center px-2 py-1 rounded bg-amber-100 dark:bg-amber-900/30 text-caution text-xs font-medium border border-amber-200 dark:border-amber-800/50">
                      {item.class_name}
                    </span>
                  ))}
                </div>
              </div>
              <div className="pt-2 border-t border-slate-100 dark:border-slate-800">
                <span className="text-xs text-muted block mb-1">Unresolved Questions</span>
                <div className="space-y-3">
                  {profile.unresolved_questions.map((item) => (
                    <div key={item.id}>
                      <p className="text-sm text-slate-800 dark:text-slate-300">{item.question_text}</p>
                      <div className="mt-1 text-xs text-action font-mono">
                        Status: {item.status.replaceAll("_", " ")} · Urgency: {item.urgency}
                      </div>
                      <div className="mt-1 text-xs text-muted">
                        {item.last_material_outcome.replaceAll("_", " ")} · Next: {item.next_action?.replaceAll("_", " ") ?? "No scheduled work"}
                        {item.next_review_at ? ` · ${new Date(item.next_review_at).toLocaleString()}` : ""}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </section>

          <section className="bg-white dark:bg-[#111] border border-line rounded-lg p-6">
            <h3 className="text-xs font-bold text-muted mb-4 border-b border-slate-100 dark:border-slate-800 pb-2">Narrative split</h3>
            <div className="space-y-4 text-sm">
              <div>
                <p className="text-xs text-muted mb-1">Bull case</p>
                <p>{profile.bull_case ?? "Not set yet."}</p>
              </div>
              <div>
                <p className="text-xs text-muted mb-1">Bear case</p>
                <p>{profile.bear_case ?? "Not set yet."}</p>
              </div>
            </div>
            <Link href={researchHref(profile, `Challenge the bull and bear cases for ${profile.subject_name}. Which original evidence would change the current view?`)} className="mt-6 block w-full py-2 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 text-center text-foreground rounded-lg text-sm font-medium transition-colors border border-slate-200 dark:border-slate-700">
              Investigate the opposing case
            </Link>
          </section>
        </div>
      </main>
    </div>
  );
}
