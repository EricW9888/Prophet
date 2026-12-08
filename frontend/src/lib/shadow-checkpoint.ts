import type { ShadowExperiment } from "@/lib/api";
import { formatUserLabel } from "@/lib/formatting";

type Run = Pick<ShadowExperiment, "execution_mode" | "lifecycle_state" | "run_status" | "run_details" | "start_point">;

export function isFinishedPaperRun(run: Pick<Run, "run_status">) {
  return ["completed", "failed", "skipped", "superseded"].includes(run.run_status);
}

type Checkpoint = Run["run_details"]["latest_checkpoint"];
type Deferral = Run["run_details"]["checkpoint_deferral"];

// Why a check ran without a model plan, by the backend's plan_issue code.
const NO_PLAN_REASON: Record<string, string> = {
  timeout: "The model ran out of time",
  provider_wait: "No model was available",
  request_budget: "The model needed more time than a check allows",
};

/** True when a check is waiting for a model, or an older check ran without one. */
export function shadowCheckpointFellBack(checkpoint: Checkpoint, deferral?: Deferral) {
  return Boolean(deferral) || checkpoint?.plan_source === "fallback";
}

function shortTime(value: string) {
  const time = new Date(value);
  return Number.isFinite(time.getTime()) ? time.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "";
}

function positions(count: number) {
  return `${count} ${count === 1 ? "position" : "positions"}`;
}

/** What happened at a paper run's latest check, in one line. */
export function shadowCheckpointActivity(checkpoint: Checkpoint, deferral?: Deferral) {
  if (deferral) {
    // A check without a model plan decides nothing; it waits and asks again.
    const reason = NO_PLAN_REASON[deferral.reason] ?? "No model plan was available";
    const since = shortTime(deferral.since);
    const tries = deferral.attempts === 1 ? "1 try" : `${deferral.attempts} tries`;
    return `Checkpoint waiting for a model${since ? ` since ${since}` : ""} (${tries}). ${reason} at the last try; nothing was traded.`;
  }
  if (!checkpoint) return "";
  if (shadowCheckpointFellBack(checkpoint)) {
    // Older checks ran without a model and recorded holds as if decided.
    const reason = NO_PLAN_REASON[checkpoint.plan_issue ?? ""] ?? "No model plan was available";
    return `${reason} at this check, so no decision was made and nothing was traded.`;
  }
  return [
    checkpoint.hold_decisions != null ? `Kept ${positions(checkpoint.hold_decisions)}` : null,
    checkpoint.no_orders_submitted ? "no paper orders" : null,
    checkpoint.paper_fills ? `${checkpoint.paper_fills} paper ${checkpoint.paper_fills === 1 ? "trade" : "trades"}` : null,
  ].filter(Boolean).join(" · ");
}

export function shadowCheckpointStatus(run: Run) {
  const state = run.lifecycle_state || run.run_status;
  if (state === "failed") return "Run failed";
  if (run.execution_mode === "manual") return "Manual paper account";
  if (state === "overdue") return "Final valuation is due";
  if (state === "due") return "Checkpoint is due";
  if (state === "queued" || state === "pending") return "Checkpoint queued";
  if (state === "running") return "Checkpoint running";
  if (state !== "waiting") return formatUserLabel(state);

  const next = run.run_details.progress?.next_checkpoint_at;
  const time = new Date(next || run.start_point);
  if (!Number.isFinite(time.getTime())) return "Waiting for the next checkpoint";
  const date = time.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  return `${next ? "Next scheduled check" : "Starts"} ${date}`;
}
