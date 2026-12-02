"use client";

import { useCallback, useEffect, useState } from "react";
import DeferredDisclosure from "@/components/DeferredDisclosure";
import { failureWords } from "@/components/ProviderStatusLine";
import { WorkspaceRead } from "@/components/WorkspaceState";
import type { ModelAttemptSummary } from "@/lib/api";
import { formatModelUsedLabel } from "@/lib/formatting";
import { useWorkspaceReads } from "@/lib/workspace-reads";

const failureLabels: Record<string, string> = {
  LLMProviderCooldownError: "Deferred by provider availability",
  LocalAdmissionTimeout: "Timed out waiting for a local slot",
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
  return [record.connection || "Main connection", formatModelUsedLabel(record.provider), record.model || "Model not reported"].join(" · ");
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
    <section aria-labelledby="model-work" className="space-y-3 border border-line p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <h2 id="model-work" className="text-sm font-semibold">Model work</h2>
        {history ? <span className="text-xs text-muted">Last {history.hours} hours</span> : null}
      </div>
      <WorkspaceRead name="model work" state={status.models} retry={() => void refresh()}
        placeholder={<p role="status" className="text-sm text-muted">Loading model work…</p>}>
        {history?.models.length ? (
          <ul className="divide-y divide-line border-y border-line">
            {history.models.map((model) => {
              const failures = Object.entries(model.failures).map(([reason, count]) => `${outcomeLabel(reason, false)} (${count})`);
              return (
                <li key={JSON.stringify([model.connection, model.provider, model.model])} className="space-y-1 py-2">
                  <p className="break-words text-sm font-medium">{modelLabel(model)}</p>
                  <p className="text-xs text-muted">
                    {[
                      model.calls ? `${model.answered} of ${model.calls} work attempts answered` : "No work attempts recorded",
                      model.health_checks ? `${model.health_checks} health ${model.health_checks === 1 ? "test" : "tests"}` : null,
                      model.median_answer_ms != null ? `Median ${(model.median_answer_ms / 1000).toFixed(1)}s to answer` : null,
                    ].filter(Boolean).join(" · ")}
                  </p>
                  {failures.length ? <p className="text-xs text-caution">{failures.join(" · ")}</p> : null}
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
                  <p>{outcomeLabel(attempt.outcome, attempt.role === "health_check")} · {modelLabel(attempt)}</p>
                  <p className="break-words text-xs text-muted">
                    <time dateTime={attempt.started_at}>{timestamp(attempt.started_at)}</time> · {(attempt.duration_ms / 1000).toFixed(1)}s
                    {attempt.caller ? ` · ${attempt.caller}` : ""}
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
