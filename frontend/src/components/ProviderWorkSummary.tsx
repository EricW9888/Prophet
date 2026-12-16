"use client";

import type { ProviderHealth } from "@/lib/api";
import { formatWhen } from "@/lib/dates";

/** "Recent responses took about 48s (fastest tenth 31s), over the last 50 successful requests." */
export function responseTimes(seconds: number[]): string {
  const sorted = [...seconds].sort((a, b) => a - b);
  const at = (q: number) => sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * q))];
  const n = sorted.length;
  return `Recent responses took about ${Math.round(at(0.5))}s (fastest tenth ${Math.round(at(0.1))}s), over the last ${n} successful request${n === 1 ? "" : "s"}.`;
}

export default function ProviderWorkSummary({ health }: { health: ProviderHealth }) {
  const hasDiagnostics = health.admission_timeout_count || health.caller_timeout_count || health.short_limit_skip_count || health.recent_latency_seconds?.length;
  if (!hasDiagnostics) return null;

  return (
    <details className="mt-3 border-t border-line pt-3 text-sm">
      <summary className="cursor-pointer font-medium">Connection diagnostics</summary>
      {health.recent_latency_seconds?.length ? <p className="mt-2 text-muted">{responseTimes(health.recent_latency_seconds)}</p> : null}
      {health.admission_timeout_count ? (
        <p className="mt-2 text-muted">
          {health.admission_timeout_count} requests timed out while waiting for a local model slot.
          {health.last_admission_timeout_at ? ` Latest at ${formatWhen(health.last_admission_timeout_at)}.` : ""}
        </p>
      ) : null}
      {health.caller_timeout_count ? (
        <p className="mt-2 text-muted">
          {health.caller_timeout_count} requests reached their own time limit across retained history.
          {health.last_caller_timeout_at ? ` Latest at ${formatWhen(health.last_caller_timeout_at)}.` : ""}
          {health.last_caller_timeout_seconds != null ? ` The latest request had a ${health.last_caller_timeout_seconds}s request limit.` : ""}
        </p>
      ) : null}
      {health.short_limit_skip_count ? (
        <p className="mt-2 text-muted">{health.short_limit_skip_count} requests used a fallback because the provider had recently taken longer than their time limit.</p>
      ) : null}
    </details>
  );
}
