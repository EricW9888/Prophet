"use client";

import { useCallback, useEffect, useState } from "react";
import DeferredDisclosure from "@/components/DeferredDisclosure";
import { failureWords } from "@/components/ProviderStatusLine";
import { WorkspaceRead } from "@/components/WorkspaceState";
import type { ModelAttemptSummary } from "@/lib/api";
import { jobLabel } from "@/lib/job-copy";
import { formatModelUsedLabel } from "@/lib/formatting";
import { useWorkspaceReads } from "@/lib/workspace-reads";

const failureLabels: Record<string, string> = {
  LLMProviderCooldownError: "Waited for the service to be available",
  LocalAdmissionTimeout: "Timed out waiting for a local slot",
  BudgetBelowObservedLatency: "Remaining time fell below observed latency",
  ReadTimeout: "Provider timed out",
  TimeoutError: "Request timed out",
  StructuredGenerationError: "Unusable structured answer",
};

function outcomeLabel(outcome: string, check: boolean) {
  if (outcome === "ok") return check ? "Test passed" : "Answered";
  if (outcome.startsWith("http_")) return failureWords(outcome);
  return failureLabels[outcome] ?? "Request failed";
}

function modelLabel(record: { connection: string | null; provider: string; model: string | null }) {
  return [record.connection || "Earlier main model", formatModelUsedLabel(record.provider), record.model || "Model not reported"].join(" · ");
}

function timestamp(value: string) {
  return new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export default function ModelAttemptHistory() {
  const { read, status } = useWorkspaceReads<"models">();
  const [history, setHistory] = useState<ModelAttemptSummary | null>(null);
  const refresh = useCallback((replace = true) => read<ModelAttemptSummary>(
    "models", "/automation/model-calls", setHistory, replace,
  ), [read]);
  useEffect(() => {
    void refresh(false);
    const interval = window.setInterval(() => {
      if (!document.hidden) void refresh(false);
    }, 60000);
    return () => window.clearInterval(interval);
  }, [refresh]);

  return (
    <section id="model-work" aria-labelledby="model-work-heading" className="space-y-3 border border-line p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <h2 id="model-work-heading" className="text-sm font-semibold">Model work</h2>
        {history ? <span className="text-xs text-muted">Last {history.hours} hours</span> : null}
      </div>
      <p className="text-xs text-muted">Answers count responses from the model. The Work log shows the results of Prophet’s work.</p>
      <WorkspaceRead name="model work" state={status.models} retry={() => void refresh()}
        placeholder={<p role="status" className="text-sm text-muted">Loading model work…</p>}>
        {history?.models.length ? (
          <ul className="divide-y divide-line border-y border-line">
            {history.models.map((model) => {
              const deferrals = model.defer_reasons ?? {};
              const failures = Object.entries(model.failures).filter(([reason]) => !(reason in deferrals));
              const failedCount = failures.reduce((total, [, count]) => total + count, 0);
              return (
                <li key={JSON.stringify([model.connection, model.provider, model.model])} className="space-y-1 py-2">
                  <p className="break-words text-sm font-medium">{modelLabel(model)}</p>
                  <p className="text-xs text-muted">
                    {[
                      model.calls ? `${model.answered} work ${model.answered === 1 ? "answer" : "answers"}` : "No work recorded",
                      failedCount ? `${failedCount} failed` : null,
                      model.deferred ? `${model.deferred} deferred` : null,
                      model.health_checks && model.health_passed != null ? `${model.health_passed} of ${model.health_checks} tests passed` : null,
                      model.median_answer_ms != null ? `Median ${(model.median_answer_ms / 1000).toFixed(1)}s to answer` : null,
                    ].filter(Boolean).join(" · ")}
                  </p>
                  {model.last_work_answer_at ? <p className="text-xs text-muted">Last work answer <time dateTime={model.last_work_answer_at}>{timestamp(model.last_work_answer_at)}</time></p> : null}
                  {failures.length ? <p className="text-xs text-caution">{failures.map(([reason, count]) => `${outcomeLabel(reason, false)} (${count})`).join(" · ")}</p> : null}
                  {Object.keys(deferrals).length ? <p className="text-xs text-muted">{Object.entries(deferrals).map(([reason, count]) => `${outcomeLabel(reason, false)} (${count})`).join(" · ")}</p> : null}
                </li>
              );
            })}
          </ul>
        ) : <p className="text-sm text-muted">No model work recorded in this window.</p>}
        {history?.recent.length ? (
          <DeferredDisclosure title="Latest attempts" className="mt-3">
            <ul className="divide-y divide-line">
              {history.recent.map((attempt, index) => (
                <li key={`${attempt.started_at}:${index}`} className="py-2 text-sm">
                  <p>{outcomeLabel(attempt.outcome, attempt.role === "health_check")}{attempt.job && attempt.role !== "health_check" ? ` · ${jobLabel(attempt.job)}` : ""}</p>
                  <p className="break-words text-xs text-muted">{modelLabel(attempt)}</p>
                  <p className="break-words text-xs text-muted">
                    <time dateTime={attempt.started_at}>{timestamp(attempt.started_at)}</time> · {(attempt.duration_ms / 1000).toFixed(1)}s
                  </p>
                </li>
              ))}
            </ul>
          </DeferredDisclosure>
        ) : null}
      </WorkspaceRead>
    </section>
  );
}
