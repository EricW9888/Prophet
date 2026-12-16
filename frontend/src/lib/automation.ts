import type { AutomationStatus } from "@/lib/api";

type AutomationJob = AutomationStatus["jobs"][number];

export function automationJobPresentation(job: AutomationJob): { tone: "ok" | "warn" | "error" | "idle"; meaning: string } {
  const states = {
    disabled: { tone: "idle", meaning: "Off in Settings." },
    error: { tone: "error", meaning: "The last run failed." },
    warning: { tone: "warn", meaning: "The last run left some work unfinished." },
    waiting_for_config: { tone: "warn", meaning: "Needs a setting before it can run." },
    deferred: { tone: "warn", meaning: "Paused until the service it needs is back." },
    rejected: { tone: "warn", meaning: "Its result did not pass review, so nothing was added." },
    idle: { tone: "idle", meaning: "Nothing to do until the next check." },
    running: { tone: "idle", meaning: "Running now. Its latest report is below." },
    cancelled: { tone: "idle", meaning: "Stopped before it finished; nothing was added." },
    skipped: { tone: "idle", meaning: "Nothing needed doing this time." },
    no_new_evidence: { tone: "idle", meaning: "Checked; nothing new found." },
    no_new_knowledge: { tone: "idle", meaning: "Checked; nothing new added to Knowledge." },
    ok: { tone: "ok", meaning: "The last run finished." },
    unknown: { tone: "idle", meaning: "Not known whether the last run finished." },
  } as const;
  return states[automationJobOutcome(job)];
}

export function automationOverallHealth(enabled: boolean, jobs: AutomationJob[]) {
  if (!enabled) return "Disabled";
  const active = jobs.filter(job => job.enabled);
  if (active.some(job => ["error", "warning", "partial", "busy", "waiting_for_config", "deferred", "rejected"].includes(job.last_status))) return "Needs review";
  if (active.some(job => automationJobOutcome(job) === "unknown")) return "Unknown";
  if (!active.length || active.some(job => !job.last_run_at)) return "Starting";
  return "Operational";
}

export function automationJobOutcome(job: AutomationJob) {
  if (!job.enabled || job.last_status === "disabled") return "disabled";
  // A run in progress is described as one, not by its previous step's status.
  if (job.is_running) return "running";
  switch (job.last_status) {
    case "error":
    case "warning":
    case "waiting_for_config":
    case "idle":
    case "running":
    case "cancelled":
    case "ok":
    case "deferred":
    case "skipped":
    case "rejected":
    case "no_new_evidence":
    case "no_new_knowledge":
      return job.last_status;
    case "partial":
    case "busy":
      return "warning";
    default:
      return "unknown";
  }
}

export type AutomationHealth = {
  label: string;
  detail: string;
  tone: "ok" | "warn" | "idle";
};

export function automationJobHealth(
  jobs: AutomationJob[] | undefined,
  jobName: string,
  label: string,
): AutomationHealth {
  const job = jobs?.find((item) => item.name === jobName);
  if (!job) {
    return { label, detail: "status unavailable", tone: "idle" };
  }
  const outcome = automationJobOutcome(job);
  if (outcome === "disabled") {
    return { label, detail: "disabled", tone: "idle" };
  }
  if (outcome === "error") {
    return { label, detail: job.detail || "last run failed", tone: "warn" };
  }
  if (outcome === "warning" || outcome === "waiting_for_config" || outcome === "deferred" || outcome === "rejected") {
    return { label, detail: job.detail || "needs attention", tone: "warn" };
  }
  if (outcome === "running") {
    return { label, detail: "running", tone: "idle" };
  }
  if (outcome === "unknown") {
    return { label, detail: "status unavailable", tone: "idle" };
  }
  if (outcome === "ok" && job.last_run_at) {
    return { label, detail: `last ran ${formatRelativeJobTime(job.last_run_at)}`, tone: "ok" };
  }
  return { label, detail: job.last_status === "idle" ? "waiting for first run" : job.last_status, tone: "idle" };
}

function formatRelativeJobTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "at an unknown time";
  const diffMs = Date.now() - date.getTime();
  const diffMinutes = Math.max(0, Math.round(diffMs / 60000));
  if (diffMinutes < 1) return "just now";
  if (diffMinutes < 60) return `${diffMinutes}m ago`;
  const diffHours = Math.round(diffMinutes / 60);
  if (diffHours < 48) return `${diffHours}h ago`;
  return date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

/** One line that says whether the background work needs the reader. */
export function jobsSummary(total: number, attention: number, running: number): string {
  const parts = [
    attention
      ? `${attention} of ${total} background ${total === 1 ? "job needs" : "jobs need"} attention.`
      : `All ${total} background ${total === 1 ? "job is" : "jobs are"} working normally.`,
  ];
  if (running) parts.push(`${running} running now.`);
  return parts.join(" ");
}
