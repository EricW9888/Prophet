import type { ShadowExperiment } from "@/lib/api";
import { formatUserLabel } from "@/lib/formatting";

type Run = Pick<ShadowExperiment, "execution_mode" | "lifecycle_state" | "run_status" | "run_details" | "start_point">;

export function isFinishedPaperRun(run: Pick<Run, "run_status">) {
  return ["completed", "failed", "skipped", "superseded"].includes(run.run_status);
}

type Checkpoint = Run["run_details"]["latest_checkpoint"];

// Why a check ran without a model plan, by the backend's plan_issue code.
const NO_PLAN_REASON: Record<string, string> = {
  timeout: "The model ran out of time",
  provider_wait: "No model was available",
  request_budget: "The model needed more time than a check allows",
};

/** True when no model answered at this check, so every position was kept as it was. */
export function shadowCheckpointFellBack(checkpoint: Checkpoint) {
  return checkpoint?.plan_source === "fallback";
}

function positions(count: number) {
  return `${count} ${count === 1 ? "position" : "positions"}`;
}

/** What happened at a paper run's latest check, in one line. */
export function shadowCheckpointActivity(checkpoint: Checkpoint) {
  if (!checkpoint) return "";
  if (shadowCheckpointFellBack(checkpoint)) {
    const reason = NO_PLAN_REASON[checkpoint.plan_issue ?? ""] ?? "No model plan was available";
    const kept = checkpoint.hold_decisions != null ? `, so all ${positions(checkpoint.hold_decisions)} were kept` : ", so nothing was changed";
    return `${reason} at the last check${kept}.`;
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
