"use client";

import type { ReactNode } from "react";
import Link from "next/link";
import { modelWorkHref } from "@/lib/workflows";
import { useCallback, useEffect, useState } from "react";

import ConnectionCard, { useOpenCards } from "@/components/ConnectionCard";
import ModelCatalogPicker from "@/components/ModelCatalogPicker";
import { describeModelChecks, describeModelHealth, describeModelWork } from "@/components/ProviderStatusLine";
import SwitchTrack from "@/components/SwitchTrack";
import { moved } from "@/components/SearchConnections";
import { apiFetch, type ConnectionHealth, type ProviderHealth } from "@/lib/api";
import { API_PROXY_TIMEOUT_MS } from "@/lib/request-timeouts";
import { useWorkspaceReads } from "@/lib/workspace-reads";

export type ModelConnectionKind = "nvidia_nim" | "gemini" | "openai_compatible" | "codex_cli" | "claude_code" | "ollama" | "ollama_cloud" | "zai";

export type ModelConnection = {
  name: string;
  provider?: ModelConnectionKind;
  base_url: string;
  model: string;
  roles: string[];
  enabled: boolean;
  rate_per_minute: number;
  max_concurrency: number;
  private_context?: boolean;
  /** The model this connection reads images with; blank: it does not read them. */
  vision_model?: string;
  /** For a llama.cpp server on this computer: the model file Prophet serves, its options, and the program. */
  server_model?: string;
  server_options?: string;
  server_program?: string;
  /** Where Prophet finds llama-server when server_program is blank. */
  found_server_program?: string;
  /** Any other server on this computer: the command Prophet runs while the connection is on. */
  server_command?: string;
  server_status?: string | null;
  api_key_set?: boolean;
  model_catalog_available?: boolean;
  api_key?: string;
};

export const CONNECTION_KINDS: Array<{ kind: ModelConnectionKind; label: string; hint: string }> = [
  { kind: "nvidia_nim", label: "NVIDIA NIM", hint: "NVIDIA's hosted models. Needs an API key from build.nvidia.com." },
  { kind: "gemini", label: "Google Gemini", hint: "Gemini models with a key from Google AI Studio. On Google's free tier, Google may use and review what Prophet sends; a paid key is not used that way." },
  { kind: "openai_compatible", label: "Any OpenAI-compatible API", hint: "Any service whose API follows OpenAI's (base URL usually ends in /v1), including a model server on this computer such as llama.cpp, LM Studio or vLLM. A server on this computer needs no key and follows Allow local models." },
  { kind: "codex_cli", label: "Codex (command line)", hint: "Uses the Codex command line installed and signed in on this computer. No key here." },
  { kind: "claude_code", label: "Claude Code (command line)", hint: "Uses the Claude Code command line signed in on this computer, and your Claude plan's usage. No key here." },
  { kind: "ollama", label: "Ollama (Local)", hint: "Use a locally installed model tag. For hosted models, add their direct API connection." },
  { kind: "ollama_cloud", label: "Ollama Cloud", hint: "Runs on Ollama's servers using your account's usage credits." },
  { kind: "zai", label: "Z.ai (GLM)", hint: "GLM models with an API key from z.ai. A GLM Coding Plan key is a separate product and does not work here." },
];

const NVIDIA_URL = "https://integrate.api.nvidia.com/v1";
const GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/";
const COMMAND_LINE_KINDS: ModelConnectionKind[] = ["codex_cli", "claude_code"];
const HTTP_KINDS: ModelConnectionKind[] = ["nvidia_nim", "gemini", "openai_compatible", "ollama_cloud", "zai"];
// Services with one documented address: Prophet fills it in.
const FIXED_ADDRESS_KINDS: ModelConnectionKind[] = ["ollama_cloud", "zai"];
const WORK: Array<[string, string]> = [
  ["chat", "Quick replies"],
  ["bulk", "Reading documents"],
  ["planning", "Everything else"],
];
const inputClass = "w-full border border-line bg-panel px-3 py-2 text-sm text-foreground";

export function newConnection(existing: ModelConnection[]): ModelConnection {
  let n = existing.length + 1;
  while (existing.some((c) => c.name === `connection-${n}`)) n += 1;
  return { name: `connection-${n}`, provider: "openai_compatible", base_url: "", model: "", roles: ["chat", "bulk", "planning"], enabled: true, rate_per_minute: 30, max_concurrency: 2, private_context: false };
}

const CLOUD_TAG = /:(?:[^:]+-)?cloud$/i;

/** An Ollama cloud tag's model ID on Ollama Cloud's API: the tag without its
 * cloud suffix ("gpt-oss:120b-cloud" -> "gpt-oss:120b", "name:cloud" -> "name"). */
export function cloudModelId(tag: string): string {
  return tag.trim().replace(/-cloud$/i, "").replace(/:cloud$/i, "");
}

/** An address on this computer: a model server there is a local model,
 * whatever program runs it. The backend decides the same way. */
/** What Prophet is doing with a connection's local server, in plain words. */
export function serverStatusWords(status?: string | null): string | null {
  if (status === "running") return "Prophet is running this server.";
  if (status === "restarting") return "The server stopped; Prophet is starting it again.";
  if (status === "gave_up") return "The server kept stopping, so Prophet stopped starting it. Its log is in .prophet-local/runtime. Save a change to try again.";
  if (status === "external") return "Another program already serves this address, so Prophet leaves it running and does not stop it.";
  return null;
}

export function isLoopbackUrl(url: string): boolean {
  let host: string;
  try {
    host = new URL(url.trim()).hostname.toLowerCase().replace(/^\[|\]$/g, "");
  } catch {
    return false;
  }
  return host === "localhost" || host === "::1" || /^127(?:\.\d{1,3}){3}$/.test(host);
}

/** Whether a connection has what its kind needs, in the words shown beside it. */
/** What "Requests at once" means for this connection, and where it stands now. */
export function requestsAtOnceHint(connection: ModelConnection, record: ConnectionHealth | null): string {
  const local = (connection.provider ?? "openai_compatible") === "ollama" || isLoopbackUrl(connection.base_url);
  const now = record?.requests_at_once;
  const current = now != null && now !== connection.max_concurrency ? ` Now ${now}.` : "";
  if (local)
    return "A server on this computer takes up to this many requests at once, as many as it was started with. Prophet sends fewer while long requests together would not fit its context." + current;
  return "Prophet starts at this many requests at once and raises it while answers keep coming and work is waiting, until the provider asks for fewer." + current;
}

export function connectionStatus(connection: ModelConnection, localAllowed: boolean): { ready: boolean; label: string } {
  const kind = connection.provider ?? "openai_compatible";
  if (!connection.enabled) return { ready: false, label: "Off" };
  if (COMMAND_LINE_KINDS.includes(kind)) return { ready: true, label: "Ready" };
  if (kind === "ollama") {
    if (!localAllowed) return { ready: false, label: "Local models off" };
    return connection.model.trim() ? { ready: true, label: "Ready" } : { ready: false, label: "Needs a model" };
  }
  if (!FIXED_ADDRESS_KINDS.includes(kind) && !connection.base_url.trim()) return { ready: false, label: "Needs a base URL" };
  const local = kind === "openai_compatible" && isLoopbackUrl(connection.base_url);
  if (local && !localAllowed) return { ready: false, label: "Local models off" };
  if (!connection.model.trim()) return { ready: false, label: "Needs a model" };
  if (!local && !connection.api_key_set && !connection.api_key?.trim()) return { ready: false, label: "Needs an API key" };
  return { ready: true, label: "Ready" };
}

/** A generic API connection is named by its service's host ("api.example.com" -> "example.com"). */
function serviceHost(baseUrl: string) {
  try {
    return new URL(baseUrl.trim()).hostname.replace(/^api\./, "") || SHORT_KIND.openai_compatible;
  } catch {
    return SHORT_KIND.openai_compatible;
  }
}

// Card titles lead with the model, so the kind is named briefly.
const SHORT_KIND: Record<ModelConnectionKind, string> = {
  nvidia_nim: "NVIDIA",
  gemini: "Gemini",
  openai_compatible: "API",
  codex_cli: "Codex",
  claude_code: "Claude Code",
  ollama: "Ollama",
  ollama_cloud: "Ollama Cloud",
  zai: "Z.ai",
};

/** Model connections, tried top to bottom (#299). Order alone decides which is tried first. */
export default function ModelConnections({
  value,
  onChange,
  localAllowed,
  onLocalAllowedChange,
  settingsSaved,
}: {
  value: ModelConnection[];
  onChange: (next: ModelConnection[]) => void;
  localAllowed: boolean;
  onLocalAllowedChange?: (allowed: boolean) => void;
  settingsSaved: boolean;
}) {
  const [snapshot, setSnapshot] = useState<{ health: ProviderHealth; checkedAt: number } | null>(null);
  const health = snapshot?.health;
  const [testing, setTesting] = useState<string | null>(null);
  const [testError, setTestError] = useState<string | null>(null);
  const { read, status: healthRead } = useWorkspaceReads<"health">();
  const refreshHealth = useCallback((replace = true) => read<ProviderHealth>(
    "health", "/automation/provider-health", (data) => setSnapshot({ health: data, checkedAt: Date.now() }), replace,
  ), [read]);
  useEffect(() => {
    if (!settingsSaved) return;
    void refreshHealth();
    const timer = window.setInterval(() => {
      if (!document.hidden) void refreshHealth(false);
    }, 30000);
    return () => window.clearInterval(timer);
  }, [refreshHealth, settingsSaved]);

  async function testConnection(name: string) {
    setTesting(name);
    setTestError(null);
    try {
      await apiFetch(`/automation/provider-health/connections/${encodeURIComponent(name)}/probe`, { method: "POST" }, API_PROXY_TIMEOUT_MS);
    } catch {
      setTestError(name);
    } finally {
      await refreshHealth();
      setTesting(null);
    }
  }

  function statusProps(config: { ready: boolean; label: string }, record: ConnectionHealth | null, name: string) {
    const key = name;
    const status = !config.ready
      ? { label: config.label, tone: config.label === "Off" ? "muted" as const : "caution" as const }
      : !settingsSaved
        ? { label: "Save settings to check", tone: "muted" as const }
        : healthRead.health?.error
          ? { label: "Could not load connection health", tone: "caution" as const }
          : record
            ? describeModelHealth(record)
            : { label: healthRead.health?.ready ? "Connection health unavailable" : "Loading health…", tone: "muted" as const };
    const retryAt = record?.next_probe_at ? Date.parse(record.next_probe_at) : null;
    const canTest = config.ready && settingsSaved && !healthRead.health?.error && record && (
      record.state === "unobserved" || (record.state === "open" && (retryAt == null || retryAt <= (snapshot?.checkedAt ?? 0)))
    );
    return {
      status: testing === key ? "Testing connection…" : status.label,
      ready: config.ready,
      statusTone: status.tone,
      statusDetail: testError === key && settingsSaved
        ? "The test request could not complete. Check again shortly."
        : [
            (status.tone === "positive" && record ? describeModelWork(record) : undefined) ?? ("detail" in status ? status.detail : undefined),
            record ? describeModelChecks(record) : undefined,
          ].filter(Boolean).join(". ") || undefined,
      statusAction: canTest || testing === key ? (
        <button type="button" className="workspace-control" disabled={testing !== null} aria-label={`Test ${name}`} onClick={() => void testConnection(name)}>
          {testing === key ? "Testing…" : "Test"}
        </button>
      ) : undefined,
    };
  }

  const openCards = useOpenCards();
  const localSwitch = onLocalAllowedChange ? (
    <button
      type="button"
      role="switch"
      aria-checked={localAllowed}
      onClick={() => onLocalAllowedChange(!localAllowed)}
      className="inline-flex items-center gap-2 text-sm text-foreground"
    >
      <SwitchTrack on={localAllowed} />
      Allow local models
    </button>
  ) : null;
  const update = (index: number, patch: Partial<ModelConnection>) => onChange(value.map((c, i) => (i === index ? { ...c, ...patch } : c)));
  const move = (index: number, step: -1 | 1) => {
    openCards.move(index, step);
    onChange(moved(value, index, step));
  };
  const remove = (index: number) => {
    openCards.remove(index);
    onChange(value.filter((_, i) => i !== index));
  };
  const setKind = (index: number, kind: ModelConnectionKind) =>
    update(index, {
      provider: kind,
      base_url: kind === "nvidia_nim" ? NVIDIA_URL : kind === "gemini" ? GEMINI_URL : kind === "ollama" ? "http://127.0.0.1:11434" : "",
      api_key: "",
      api_key_set: false,
      model_catalog_available: false,
      private_context: false,
    });

  const cards: ReactNode[] = [];
  value.forEach((connection, index) => {
    const kind = connection.provider ?? "openai_compatible";
    const status = connectionStatus(connection, localAllowed);
    const record = health?.connections?.find((item) => item.name === connection.name && item.model === connection.model && (!item.kind || item.kind === kind)) ?? null;
    const hint = CONNECTION_KINDS.find((item) => item.kind === kind)?.hint;
    const groq = kind === "openai_compatible" && /^https:\/\/api\.groq\.com(?:\/|$)/i.test(connection.base_url.trim());
    const title = [groq ? "Groq" : kind === "openai_compatible" ? serviceHost(connection.base_url) : SHORT_KIND[kind], connection.model || connection.name].join(" · ");
    const cardStatus = statusProps(status, record, connection.name);
    cards.push(
      <ConnectionCard
        key={`connection-${index}`}
        position={index + 1}
        title={title}
        {...cardStatus}
        open={openCards.isOpen(index, connection.enabled && cardStatus.statusTone === "caution")}
        onOpenChange={(open) => openCards.setOpen(index, open)}
        enabled={connection.enabled}
        onEnabledChange={(enabled) => update(index, { enabled })}
        onMoveUp={index > 0 ? () => move(index, -1) : undefined}
        onMoveDown={index < value.length - 1 ? () => move(index, 1) : undefined}
        onRemove={() => remove(index)}
        advanced={
          <>
            <label className="block text-xs text-muted">Name<input className={inputClass} value={connection.name} onChange={(e) => update(index, { name: e.target.value })} /></label>
            <fieldset className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
              <legend className="mb-1 text-xs text-muted">Takes</legend>
              {WORK.map(([work, label]) => (
                <label key={work} className="inline-flex items-center gap-1.5">
                  <input type="checkbox" checked={connection.roles.includes(work)} onChange={(e) => update(index, { roles: e.target.checked ? [...connection.roles, work] : connection.roles.filter((r) => r !== work) })} />
                  {label}
                </label>
              ))}
            </fieldset>
            <label className="flex items-start gap-1.5 text-sm">
              <input type="checkbox" className="mt-1" checked={Boolean(connection.private_context)} onChange={(e) => update(index, { private_context: e.target.checked })} />
              <span>May receive private context <span className="text-xs text-muted">(your portfolio, mail, chats and what you research). Off: it only reads public documents such as filings and news.</span></span>
            </label>
            {!COMMAND_LINE_KINDS.includes(kind) ? (
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="text-xs text-muted">Requests per minute<input type="number" min={1} className={inputClass} value={connection.rate_per_minute} onChange={(e) => update(index, { rate_per_minute: Math.max(1, Number(e.target.value) || 1) })} /></label>
                <label className="text-xs text-muted">Requests at once<input type="number" min={1} className={inputClass} value={connection.max_concurrency} onChange={(e) => update(index, { max_concurrency: Math.max(1, Number(e.target.value) || 1) })} /></label>
                <p className="text-xs text-muted sm:col-span-2">{requestsAtOnceHint(connection, record)}</p>
              </div>
            ) : null}
          </>
        }
      >
        <label className="block text-xs text-muted">
          Kind
          <select className={inputClass} value={kind} onChange={(e) => setKind(index, e.target.value as ModelConnectionKind)}>
            {CONNECTION_KINDS.map((item) => (
              <option key={item.kind} value={item.kind}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
        {hint ? <p className="text-xs text-muted">{groq ? "This connection uses Groq's hosted API." : hint}{groq && <> <a className="text-action underline" href="https://console.groq.com/docs/model-permissions" target="_blank" rel="noreferrer">Check model access</a>.</>}</p> : null}
        {kind === "ollama" ? localSwitch : null}
        {kind === "ollama" && CLOUD_TAG.test(connection.model.trim()) ? (
          <div className="space-y-2 border border-line p-3 text-sm">
            <p>{connection.model.trim()} runs on Ollama&apos;s servers, reached through this computer&apos;s Ollama, which must be signed in to ollama.com. To call it without a local Ollama, use the Ollama Cloud kind with a key from <a className="text-action underline" href="https://ollama.com/settings/keys" target="_blank" rel="noreferrer">ollama.com/settings/keys</a>.</p>
            <button
              type="button"
              className="workspace-control"
              onClick={() => update(index, { provider: "ollama_cloud", base_url: "", model: cloudModelId(connection.model), api_key: "", api_key_set: false, model_catalog_available: false, private_context: false })}
            >
              Switch to Ollama Cloud
            </button>
          </div>
        ) : null}
        {HTTP_KINDS.includes(kind) ? (
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="text-xs text-muted sm:col-span-2">API key<input type="password" autoComplete="off" className={inputClass} value={connection.api_key ?? ""} placeholder={connection.api_key_set ? "Saved. Leave blank to keep it" : "Paste the service's API key"} onChange={(e) => update(index, { api_key: e.target.value })} /></label>
            <div className="min-w-0 space-y-1">
              <label className="block text-xs text-muted">API model ID<input className={inputClass} value={connection.model} placeholder={kind === "gemini" ? "Enter a Gemini model ID" : kind === "zai" ? "For example glm-4.7" : "provider/model-name"} onChange={(e) => update(index, { model: e.target.value })} /></label>
              {kind === "nvidia_nim" && <p className="text-xs text-muted">Copy the API model ID from the <a className="text-action underline" href="https://build.nvidia.com/models" target="_blank" rel="noreferrer">NVIDIA model catalog</a>.{(/\s/.test(connection.model.trim()) || record?.failure_code === "http_404") && " Check the exact ID and hosted API availability."}</p>}
              {kind === "zai" && <p className="text-xs text-muted">Model IDs and prices are on <a className="text-action underline" href="https://docs.z.ai/guides/overview/pricing" target="_blank" rel="noreferrer">Z.ai&apos;s pricing page</a>; it lists GLM-4.5-Flash and GLM-4.7-Flash as free.</p>}
              {kind === "ollama_cloud" && <p className="text-xs text-muted">Copy the model ID from the API example in the <a className="text-action underline" href="https://ollama.com/search?c=cloud" target="_blank" rel="noreferrer">Ollama Cloud model catalog</a>.</p>}
              {connection.model_catalog_available && <ModelCatalogPicker key={`${connection.name}:${connection.base_url}:${settingsSaved}`} connection={connection.name} disabled={!settingsSaved} onSelect={model => update(index, { model })} />}
            </div>
            <label className="text-xs text-muted">Image model ID<input className={inputClass} value={connection.vision_model ?? ""} placeholder="Blank: does not read images" onChange={(e) => update(index, { vision_model: e.target.value })} /></label>
            {!FIXED_ADDRESS_KINDS.includes(kind) && (
              <label className="text-xs text-muted sm:col-span-2">Base URL<input className={inputClass} value={connection.base_url} placeholder={kind === "nvidia_nim" ? NVIDIA_URL : kind === "gemini" ? GEMINI_URL : "https://api.example.com/v1"} onChange={(e) => update(index, { base_url: e.target.value, api_key_set: false, model_catalog_available: false })} /></label>
            )}
            {kind === "openai_compatible" && isLoopbackUrl(connection.base_url) && (
<div className="space-y-2 sm:col-span-2">
                <label className="block text-xs text-muted">Model file (optional)<input className={inputClass} value={connection.server_model ?? ""} placeholder="A .gguf file on this computer" onChange={(e) => update(index, { server_model: e.target.value })} /></label>
                <p className="text-xs text-muted">With a model file, Prophet runs llama.cpp&apos;s server for this connection: on while the connection is on and local models are allowed, released when either is turned off, when it sits idle, or when Prophet stops. Its address, model name and API key come from this connection. Blank: start the server yourself.{serverStatusWords(connection.server_status) ? ` ${serverStatusWords(connection.server_status)}` : ""}</p>
                {(connection.server_model ?? "").trim() !== "" && (
                  <div className="grid gap-3 sm:grid-cols-2">
                    <label className="text-xs text-muted">Server options<input className={inputClass} value={connection.server_options ?? ""} placeholder="For example: -c 65536" onChange={(e) => update(index, { server_options: e.target.value })} /></label>
                    <label className="text-xs text-muted">llama-server program<input className={inputClass} value={connection.server_program ?? ""} placeholder={connection.found_server_program || "Not found: enter where llama-server is"} onChange={(e) => update(index, { server_program: e.target.value })} /></label>
                  </div>
                )}
                {((connection.server_model ?? "").trim() === "" || (connection.server_command ?? "").trim() !== "") && (
                  <details className="text-xs text-muted" open={(connection.server_command ?? "").trim() !== ""}>
                    <summary className="cursor-pointer">Another kind of server</summary>
                    <label className="mt-2 block">Start command<input className={inputClass} value={connection.server_command ?? ""} placeholder="The full command that starts it" onChange={(e) => update(index, { server_command: e.target.value })} /></label>
                  </details>
                )}
              </div>
            )}
          </div>
        ) : null}
        {kind === "ollama" ? (
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="text-xs text-muted">Model tag<input className={inputClass} value={connection.model} placeholder="model:tag" onChange={(e) => update(index, { model: e.target.value })} /></label>
            <label className="text-xs text-muted">Address<input className={inputClass} value={connection.base_url} placeholder="http://127.0.0.1:11434" onChange={(e) => update(index, { base_url: e.target.value })} /></label>
          </div>
        ) : null}
        {COMMAND_LINE_KINDS.includes(kind) ? (
          <label className="block text-xs text-muted">Model (optional)<input className={inputClass} value={connection.model} placeholder={kind === "claude_code" ? "Claude Code's default" : "Codex's default"} onChange={(e) => update(index, { model: e.target.value })} /></label>
        ) : null}
      </ConnectionCard>,
    );
  });

  return (
    <section aria-label="Model connections" className="space-y-3">
      <p className="text-xs leading-5 text-muted">
        Prophet tries eligible connections in this order. Open <Link href={modelWorkHref} className="text-action underline">Model work</Link> to see which models actually answered and which requests failed.
      </p>
      {cards.length ? <ol className="space-y-3">{cards}</ol> : <p className="text-sm text-muted">No model yet. Add one to let Prophet read, research and answer.</p>}
      <button type="button" className="workspace-control" onClick={() => onChange([...value, newConnection(value)])}>Add connection</button>
    </section>
  );
}
