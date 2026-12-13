export const advisoryTrialPath = "/risk/portfolio/advisory-trial";
export const advisoryTrialHref = "/shadow#early-warning-trial";

export type AdvisoryObservation = {
  id: string;
  detected_at: string;
  decision: {
    session: string;
    status: "ready" | "unavailable";
    reason: string;
    candidate_alert: boolean;
    benchmark_alert: boolean;
    coverage: { covered_positions: number; total_positions: number; matching_returns?: number; issues?: string[] };
    weak_weight_pct: number | null;
    return_window?: {
      required_sessions: string[];
      mismatches: { ticker: string; observed_sessions: string[] }[];
    };
  };
  evidence: { id: string; title: string | null } | null;
  outcome: {
    status: "scored" | "unavailable";
    reason?: string;
    captured_at?: string;
    hold_return_pct?: number;
    paper_open_at?: string;
    paper_reentry_at?: string;
  } | null;
};

export function observationLabel(observation: AdvisoryObservation["decision"]) {
  if (observation.status === "unavailable") return "Decision unavailable";
  if (observation.candidate_alert) return "Paper warning recorded";
  if (observation.benchmark_alert) return "Benchmark warning";
  return "No paper warning";
}

export function observationOutcome(outcome: AdvisoryObservation["outcome"], active: boolean) {
  if (outcome?.status === "scored") return `Holding returned ${outcome.hold_return_pct}% through the next close.`;
  if (outcome?.reason) return `Unscorable · ${outcome.reason}`;
  return active ? "Waiting for the next session outcome." : "No outcome was recorded.";
}
