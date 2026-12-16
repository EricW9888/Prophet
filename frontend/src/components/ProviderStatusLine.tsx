"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";
import Link from "next/link";

import type { ConnectionHealth, ProviderHealth } from "@/lib/api";
import ProviderWorkSummary from "@/components/ProviderWorkSummary";
import { WorkspaceRead } from "@/components/WorkspaceState";
import { useWorkspaceReads } from "@/lib/workspace-reads";
import { jobLabel } from "@/lib/job-copy";
import { modelName } from "@/lib/produced-by";

const PROVIDER_NAMES: Record<string, string> = {
  nvidia_nim: "NVIDIA NIM",
  codex_cli: "Codex",
  claude_code: "Claude Code",
  ollama: "Ollama",
  openai_compatible: "the model service",
};

export function modelConfigurationLabel(code?: string | null): string {
  switch (code) {
    case "local_models_disabled": return "Local models off";
    case "model_missing": return "Needs a model";
    case "url_missing": return "Needs a base URL";
    case "credential_missing": return "Needs an API key";
    default: return "Needs configuration";
  }
}

/** The failure codes provider_health.py records, in words. */
export function failureWords(code?: string | null): string {
  if (!code) return "it is not responding";
  if (code === "provider_timeout") return "requests time out";
  if (code === "network_error") return "it cannot be reached";
  if (code === "invalid_response") return "its answers are malformed";
  if (code === "provider_cooldown") return "it asked Prophet to wait";
  if (code === "provider_refused") return "the service needs something from you";
  const status = /^http_(\d{3})$/.exec(code)?.[1];
  if (status === "429") return "it is rate-limiting requests";
  if (status === "401") return "the service could not authenticate this connection";
  if (status === "402") return "the account has no credit left";
  if (status === "403") return "the service denied access (403)";
  if (status === "404") return "the service could not find the model or endpoint";
  if (status && status.startsWith("5")) return `it returns server errors (${status})`;
  return "it is not responding";
}

function clock(value?: string | null) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

type StatusTone = "positive" | "negative" | "caution" | "muted";

/** The work a model call served, in the words Settings uses for jobs. */
export function workLabel(job?: string | null, role?: string | null): string {
  if (job === "chat") return "a Chat question";
  if (job) return jobLabel(job);
  return role === "health_check" ? "a connection check" : "background work";
}

/** What a connection is working on now, or what it last answered. */
export function describeModelWork(health: Pick<ConnectionHealth, "working_on" | "last_work">): string | undefined {
  const running = health.working_on ?? [];
  if (running.length) {
    const first = workLabel(running[0].job, running[0].role);
    return running.length > 1 ? `Working on ${first} and ${running.length - 1} more` : `Working on ${first}`;
  }
  const last = health.last_work;
  if (!last) return undefined;
  const at = clock(last.at);
  // Calls recorded before jobs were named say only when.
  return [last.job ? `Last answered ${workLabel(last.job)}` : "Last answered", at].filter(Boolean).join(" ");
}
/** How much of a connection's work passed Prophet's own checks this week. */
export function describeModelChecks(health: Pick<ConnectionHealth, "relationship_checks" | "quote_checks">): string | undefined {
  const percent = (part: number, whole: number) => Math.round((part / whole) * 100);
  const parts: string[] = [];
  const quotes = health.quote_checks;
  const quoted = quotes ? quotes.found + quotes.missing : 0;
  if (quotes && quoted) {
    parts.push(`This week ${percent(quotes.found, quoted)}% of its ${quoted.toLocaleString()} quotes were found word for word in the source`);
  }
  const relations = health.relationship_checks;
  const proposed = relations ? relations.kept + relations.rejected : 0;
  if (relations && proposed) {
    parts.push(`${percent(relations.kept, proposed)}% of its ${proposed.toLocaleString()} proposed relationships passed Prophet's checks`);
  }
  return parts.length ? parts.join("; ") : undefined;
}
type ModelHealth = Pick<ConnectionHealth, "state" | "configuration_issue" | "failure_code" | "next_probe_at" | "trial_due" | "lease_until" | "last_probe_kind" | "last_success_at" | "last_probe_success_at" | "rarely_answers" | "recent_attempt_count" | "recent_answered_count"> & { failure_detail?: { kind?: string; message?: string } | null };

export function describeModelHealth(health: ModelHealth): { label: string; tone: StatusTone; detail?: string } {
  const answered = clock(health.last_success_at);
  const passed = clock(health.last_probe_success_at);
  const retry = clock(health.next_probe_at);
  switch (health.state) {
    case "healthy":
      // Reachable is not the same as useful: a connection whose requests
      // mostly time out is tried after the ones that answer.
      if (health.rarely_answers) {
        return { label: "Usually times out", tone: "caution", detail: `Answered ${health.recent_answered_count ?? 0} of its last ${health.recent_attempt_count ?? 0} requests. Prophet tries it after the connections that answer.` };
      }
      return { label: "Available", tone: "positive", detail: answered ? `Last answered ${answered}` : undefined };
    case "recovering":
      // Its wait is over: the next real request is the test, not a separate
      // check (#631). Nothing has answered yet, so this is not "Ready".
      if (health.trial_due) {
        return { label: "Trying again", tone: "caution", detail: `Last failed because ${failureWords(health.failure_code)}. The next request tests it.` };
      }
      // A real request is that test, now.
      if (health.lease_until && Date.parse(health.lease_until) > Date.now()) {
        return { label: "Trying again", tone: "caution", detail: `A request is testing it now. It last failed because ${failureWords(health.failure_code)}.` };
      }
      // A test that read a real document makes a connection usable. A one-line
      // check shows only that the key and address work: after such a check the
      // next real request failed 189 times in 453 (7 days to 2026-12-08). A
      // backup gets work only when the connections above it cannot answer, so
      // "no work since" is normal.
      if (health.last_probe_kind !== "real_work") {
        return { label: "Reachable", tone: "caution", detail: answered ? `The key and address work. Last answered ${answered}.` : "The key and address work. It has not yet done real work." };
      }
      return { label: "Ready", tone: "positive", detail: `Test read a real document${passed ? ` at ${passed}` : ""}. No work since.` };
    case "open": {
      const said = health.failure_detail?.kind === "provider_message" ? health.failure_detail.message : null;
      // A refused key or blocked network is not retried on a timer; it waits
      // for a settings change or Test.
      const next = retry ? `Tries again ${retry}` : "Fix it in Settings, then press Test";
      return { label: `Unavailable (${failureWords(health.failure_code)})`, tone: "negative", detail: [said ? `The service says: "${said}"` : null, next].filter(Boolean).join(" · ") };
    }
    case "probing":
      return { label: "Checking connection…", tone: "muted" };
    case "waiting_for_config":
      return { label: modelConfigurationLabel(health.configuration_issue), tone: "caution" };
    case "storage_unavailable":
      return { label: "Health record unavailable", tone: "caution" };
    default:
      return { label: "Not checked yet", tone: "muted" };
  }
}

/** Why model work is waiting, in one line, with the detail one step away. */
export function providerStatusSentence(health: ProviderHealth): { paused: boolean; text: string } {
  const connections = health.connections ?? [];
  if (connections.length > 1) {
    // Several models share the work: name how many can take it and which one
    // answered last, not one connection's state (2026-12-13: "why just one
    // model, how to see the others").
    const taking = connections.filter(connection => connection.available ?? connection.state === "healthy").length;
    const latest = connections
      .filter(connection => connection.last_success_at)
      .sort((a, b) => Date.parse(b.last_success_at ?? "") - Date.parse(a.last_success_at ?? ""))[0];
    const when = latest?.last_success_at
      ? new Date(latest.last_success_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
      : null;
    return {
      paused: taking === 0,
      text: [
        `Models · ${taking} of ${connections.length} taking work`,
        when && latest ? `Last answer ${when} from ${modelName(latest.model) || latest.name}` : null,
      ].filter(Boolean).join(" · "),
    };
  }
  const name = PROVIDER_NAMES[health.provider ?? ""] ?? health.provider ?? "The model provider";
  const status = describeModelHealth(health);
  const alternateWorking = health.connections?.some(connection => connection.available ?? connection.state === "healthy");
  return {
    paused: status.tone === "negative" && !alternateWorking,
    text: [
      `Model routing · ${name} · ${status.label}`,
      status.detail,
      status.tone === "negative" && alternateWorking ? "Other connections can serve eligible work." : null,
    ].filter(Boolean).join(" · "),
  };
}

export default function ProviderStatusLine({ compact = false, children }: { compact?: boolean; children?: ReactNode }) {
  const [health, setHealth] = useState<ProviderHealth | null>(null);
  const { read, status } = useWorkspaceReads<"provider">();
  const refresh = useCallback((replace = true) => read<ProviderHealth>(
    "provider", "/automation/provider-health", setHealth, replace,
  ), [read]);
  useEffect(() => {
    void refresh(false);
    const timer = window.setInterval(() => { if (!document.hidden) void refresh(false); }, 30000);
    return () => window.clearInterval(timer);
  }, [refresh]);
  const display = health ? providerStatusSentence(health) : null;
  return (
    <section aria-label="Model provider" className={`border ${compact ? "px-3 py-2" : "mb-6 p-4"} ${display?.paused ? "border-caution" : "border-line"}`}>
      <WorkspaceRead name="model health" state={status.provider} retry={() => void refresh()} placeholder={<p role="status" className="text-sm text-muted">Checking model health…</p>}>
        {display ? (
          <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
            <p className={`text-sm font-medium ${display.paused ? "text-caution" : "text-foreground"}`} role="status">{display.text}</p>
            <div className="flex flex-wrap gap-x-3 gap-y-1 text-sm text-action">
              <Link href="/settings?tab=models" className="hover:underline">Model connections{health?.connections?.length ? ` (${health.connections.length})` : ""}</Link>
              {children}
            </div>
          </div>
        ) : null}
      </WorkspaceRead>
      {!compact && health ? <ProviderWorkSummary health={health} /> : null}
    </section>
  );
}
