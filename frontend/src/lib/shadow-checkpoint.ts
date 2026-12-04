import type { ShadowExperiment } from "@/lib/api";
import { formatUserLabel } from "@/lib/formatting";

type Run = Pick<ShadowExperiment, "execution_mode" | "lifecycle_state" | "run_status" | "run_details" | "start_point">;

export function isFinishedPaperRun(run: Pick<Run, "run_status">) {
  return ["completed", "failed", "skipped", "superseded"].includes(run.run_status);
}

export function shadowCheckpointActivity(checkpoint: Run["run_details"]["latest_checkpoint"]) {
  if (!checkpoint) return "";
  return [
    checkpoint.hold_decisions != null ? `${checkpoint.hold_decisions} hold ${checkpoint.hold_decisions === 1 ? "decision" : "decisions"}` : null,
    checkpoint.no_orders_submitted ? "No paper orders submitted" : null,
    checkpoint.paper_fills != null ? `${checkpoint.paper_fills} paper ${checkpoint.paper_fills === 1 ? "fill" : "fills"}` : null,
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
