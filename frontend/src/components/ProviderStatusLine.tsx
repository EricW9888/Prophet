"use client";

import { useEffect, useState } from "react";

import { apiFetch, type DashboardSummary, type ProviderHealth } from "@/lib/api";
import ProviderWorkSummary from "@/components/ProviderWorkSummary";

const PROVIDER_NAMES: Record<string, string> = {
  nvidia_nim: "NVIDIA NIM",
  codex_cli: "Codex",
  ollama: "Ollama",
  openai_compatible: "the model service",
};

/** The failure codes provider_health.py records, in words. */
export function failureWords(code?: string | null): string {
  if (!code) return "it is not responding";
  if (code === "provider_timeout") return "requests time out";
  if (code === "network_error") return "it cannot be reached";
  if (code === "invalid_response") return "its answers are malformed";
  if (code === "provider_cooldown") return "it asked Prophet to wait";
  const status = /^http_(\d{3})$/.exec(code)?.[1];
  if (status === "429") return "it is rate-limiting requests";
  if (status === "401" || status === "403") return "the API key was rejected";
  if (status && status.startsWith("5")) return `it returns server errors (${status})`;
  return "it is not responding";
}

function clock(value?: string | null) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

/** Why model work is waiting, in one line, with the detail one step away. */
export function providerStatusSentence(health: ProviderHealth): { paused: boolean; text: string } {
  const name = PROVIDER_NAMES[health.provider ?? ""] ?? health.provider ?? "The model provider";
  if (health.state === "healthy" || health.state === "recovering") {
    return { paused: false, text: `${name} is responding.` };
  }
  if (health.state === "unobserved") return { paused: false, text: `${name} has not been checked yet.` };
  const why = failureWords(health.failure_code);
  const since = clock(health.last_success_at);
  const next = clock(health.next_probe_at);
  return {
    paused: true,
    text: `Analysis is paused: ${name} is unavailable (${why})${since ? ` since ${since}` : ""}. Waiting work resumes by itself${next ? `; next check ${next}` : ""}.`,
  };
}

export default function ProviderStatusLine({ compact = false }: { compact?: boolean }) {
  const [health, setHealth] = useState<ProviderHealth | null>(null);
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  useEffect(() => {
    let active = true;
    const load = () => {
      void apiFetch<ProviderHealth>("/automation/provider-health").then((next) => { if (active) setHealth(next); }, () => undefined);
      if (!compact) {
        void apiFetch<DashboardSummary>("/dashboard/summary").then((next) => { if (active) setSummary(next); }, () => undefined);
      }
    };
    load();
    const timer = window.setInterval(() => { if (!document.hidden) load(); }, 30000);
    return () => { active = false; window.clearInterval(timer); };
  }, [compact]);
  if (!health) return null;
  const status = providerStatusSentence(health);
  return (
    <section aria-label="Model provider" className={`border ${compact ? "px-3 py-2" : "mb-6 p-4"} ${status.paused ? "border-caution" : "border-line"}`}>
      <p className={`text-sm font-medium ${status.paused ? "text-caution" : "text-foreground"}`} role="status">{status.text}</p>
      {summary ? <div className="mt-3"><ProviderWorkSummary usage={summary.llm_usage} operations={summary.recent_research_actions} /></div> : null}
    </section>
  );
}
