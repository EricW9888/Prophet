"use client";

import type { ReactNode } from "react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import ConnectionCard from "@/components/ConnectionCard";
import ModelCatalogPicker from "@/components/ModelCatalogPicker";
import { describeModelHealth } from "@/components/ProviderStatusLine";
import SwitchTrack from "@/components/SwitchTrack";
import { moved } from "@/components/SearchConnections";
import { apiFetch, type ConnectionHealth, type ProviderHealth } from "@/lib/api";
import { API_PROXY_TIMEOUT_MS } from "@/lib/request-timeouts";
import { useWorkspaceReads } from "@/lib/workspace-reads";

export type ModelConnectionKind = "nvidia_nim" | "gemini" | "openai_compatible" | "codex_cli" | "claude_code" | "ollama" | "ollama_cloud";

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
  api_key_set?: boolean;
  model_catalog_available?: boolean;
  api_key?: string;
};

export const CONNECTION_KINDS: Array<{ kind: ModelConnectionKind; label: string; hint: string }> = [
  { kind: "nvidia_nim", label: "NVIDIA NIM", hint: "NVIDIA's hosted models. Needs an API key from build.nvidia.com." },
  { kind: "gemini", label: "Google Gemini", hint: "Gemini models with a key from Google AI Studio. On Google's free tier, Google may use and review what Prophet sends; a paid key is not used that way." },
  { kind: "openai_compatible", label: "Any OpenAI-compatible API", hint: "Any service whose API follows OpenAI's (base URL usually ends in /v1)." },
  { kind: "codex_cli", label: "Codex (command line)", hint: "Uses the Codex command line installed and signed in on this computer. No key here." },
  { kind: "claude_code", label: "Claude Code (command line)", hint: "Uses the Claude Code command line signed in on this computer, and your Claude plan's usage. No key here." },
  { kind: "ollama", label: "Ollama (Local)", hint: "Use a locally installed model tag. For hosted models, add their direct API connection." },
  { kind: "ollama_cloud", label: "Ollama Cloud", hint: "Runs on Ollama's servers using your account's usage credits." },
];

const NVIDIA_URL = "https://integrate.api.nvidia.com/v1";
const GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/";
const COMMAND_LINE_KINDS: ModelConnectionKind[] = ["codex_cli", "claude_code"];
const HTTP_KINDS: ModelConnectionKind[] = ["nvidia_nim", "gemini", "openai_compatible", "ollama_cloud"];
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

/**
 * Move a connection one place while the main provider holds a place in the same list.
 * Crossing the main provider's row moves the main provider instead of swapping two connections.
 */
export function movedAroundMain(value: ModelConnection[], mainPosition: number, index: number, step: -1 | 1): { connections: ModelConnection[]; mainPosition: number } {
  if (step === -1 && index === mainPosition) return { connections: value, mainPosition: mainPosition + 1 };
  if (step === 1 && index === mainPosition - 1) return { connections: value, mainPosition: mainPosition - 1 };
  return { connections: moved(value, index, step), mainPosition };
}

/** Whether a connection has what its kind needs, in the words shown beside it. */
export function connectionStatus(connection: ModelConnection, localAllowed: boolean): { ready: boolean; label: string } {
  const kind = connection.provider ?? "openai_compatible";
  if (!connection.enabled) return { ready: false, label: "Off" };
  if (COMMAND_LINE_KINDS.includes(kind)) return { ready: true, label: "Ready" };
  if (kind === "ollama") {
    if (!localAllowed) return { ready: false, label: "Local models off" };
    if (/:(?:[^:]+-)?cloud$/i.test(connection.model.trim())) return { ready: false, label: "Cloud tag needs a hosted connection" };
    return connection.model.trim() ? { ready: true, label: "Ready" } : { ready: false, label: "Needs a model" };
  }
  if (kind !== "ollama_cloud" && !connection.base_url.trim()) return { ready: false, label: "Needs a base URL" };
  if (!connection.model.trim()) return { ready: false, label: "Needs a model" };
  if (!connection.api_key_set && !connection.api_key?.trim()) return { ready: false, label: "Needs an API key" };
  return { ready: true, label: "Ready" };
}

function kindLabel(kind: ModelConnectionKind | undefined) {
  return CONNECTION_KINDS.find((item) => item.kind === (kind ?? "openai_compatible"))?.label ?? "Connection";
}

/** Model connections, tried top to bottom, the main provider one of them (#299). */
export default function ModelConnections({
  value,
  onChange,
  mainPosition = 0,
  onMainPositionChange,
  mainTitle,
  mainModel,
  mainStatus,
  mainFields,
  mainAdvanced,
  localAllowed,
  onLocalAllowedChange,
  mainIsLocal = false,
  settingsSaved,
}: {
  value: ModelConnection[];
  onChange: (next: ModelConnection[]) => void;
  mainPosition?: number;
  onMainPositionChange?: (position: number) => void;
  mainTitle: string;
  mainModel?: string;
  mainStatus: { ready: boolean; label: string };
  mainFields: ReactNode;
  mainAdvanced?: ReactNode;
  localAllowed: boolean;
  onLocalAllowedChange?: (allowed: boolean) => void;
  mainIsLocal?: boolean;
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

  async function testConnection(name: string | null) {
    const key = name === null ? "main" : `extra:${name}`;
    setTesting(key);
    setTestError(null);
    try {
      const path = name === null
        ? "/automation/provider-health/probe?only_main=true"
        : `/automation/provider-health/connections/${encodeURIComponent(name)}/probe`;
      await apiFetch(path, { method: "POST" }, API_PROXY_TIMEOUT_MS);
    } catch {
      setTestError(key);
    } finally {
      await refreshHealth();
      setTesting(null);
    }
  }

  function statusProps(config: { ready: boolean; label: string }, record: ProviderHealth | ConnectionHealth | null, name: string | null) {
    const key = name === null ? "main" : `extra:${name}`;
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
      statusDetail: testError === key && settingsSaved ? "The test request could not complete. Check again shortly." : "detail" in status ? status.detail : undefined,
      statusAction: canTest || testing === key ? (
        <button type="button" className="workspace-control" disabled={testing !== null} aria-label={`Test ${name ?? "main model"}`} onClick={() => void testConnection(name)}>
          {testing === key ? "Testing…" : "Test"}
        </button>
      ) : undefined,
    };
  }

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
  const position = Math.min(Math.max(0, mainPosition), value.length);
  const total = value.length + 1;
  const move = (index: number, step: -1 | 1) => {
    const next = movedAroundMain(value, position, index, step);
    if (next.mainPosition !== position) onMainPositionChange?.(next.mainPosition);
    else onChange(next.connections);
  };
  const remove = (index: number) => {
    if (index < position) onMainPositionChange?.(position - 1);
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

  const mainCard = (
    <ConnectionCard
      key="main"
      position={position + 1}
      title={[mainTitle, mainModel].filter(Boolean).join(" · ")}
      {...statusProps(mainStatus, health ?? null, null)}
      onMoveUp={onMainPositionChange && position > 0 ? () => onMainPositionChange(position - 1) : undefined}
      onMoveDown={onMainPositionChange && position < value.length ? () => onMainPositionChange(position + 1) : undefined}
      advanced={mainAdvanced}
    >
      <p className="text-xs text-muted">The main connection takes every kind of work, including private context, and sets the models for quick replies and for reading documents.</p>
      {mainFields}
      {mainIsLocal ? localSwitch : null}
    </ConnectionCard>
  );

  const cards: ReactNode[] = [];
  value.forEach((connection, index) => {
    if (index === position) cards.push(mainCard);
    const kind = connection.provider ?? "openai_compatible";
    const status = connectionStatus(connection, localAllowed);
    const record = health?.connections?.find((item) => item.name === connection.name && item.model === connection.model && (!item.kind || item.kind === kind)) ?? null;
    const hint = CONNECTION_KINDS.find((item) => item.kind === kind)?.hint;
    const groq = kind === "openai_compatible" && /^https:\/\/api\.groq\.com(?:\/|$)/i.test(connection.base_url.trim());
    const title = [groq ? "Groq" : kindLabel(kind), connection.model || connection.name].join(" · ");
    const listIndex = index < position ? index : index + 1;
    cards.push(
      <ConnectionCard
        key={`connection-${index}`}
        position={listIndex + 1}
        title={title}
        {...statusProps(status, record, connection.name)}
        enabled={connection.enabled}
        onEnabledChange={(enabled) => update(index, { enabled })}
        onMoveUp={listIndex > 0 ? () => move(index, -1) : undefined}
        onMoveDown={listIndex < total - 1 ? () => move(index, 1) : undefined}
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
                <p className="text-xs text-muted sm:col-span-2">These limits control requests Prophet sends from this connection. The provider applies its own quotas.</p>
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
        {HTTP_KINDS.includes(kind) ? (
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="text-xs text-muted sm:col-span-2">API key<input type="password" autoComplete="off" className={inputClass} value={connection.api_key ?? ""} placeholder={connection.api_key_set ? "Saved. Leave blank to keep it" : "Paste the service's API key"} onChange={(e) => update(index, { api_key: e.target.value })} /></label>
            <div className="min-w-0 space-y-1">
              <label className="block text-xs text-muted">API model ID<input className={inputClass} value={connection.model} placeholder={kind === "gemini" ? "Enter a Gemini model ID" : "provider/model-name"} onChange={(e) => update(index, { model: e.target.value })} /></label>
              {kind === "nvidia_nim" && <p className="text-xs text-muted">Copy the API model ID from the <a className="text-action underline" href="https://build.nvidia.com/models" target="_blank" rel="noreferrer">NVIDIA model catalog</a>.{(/\s/.test(connection.model.trim()) || record?.failure_code === "http_404") && " Check the exact ID and hosted API availability."}</p>}
              {kind === "ollama_cloud" && <p className="text-xs text-muted">Copy the model ID from the API example in the <a className="text-action underline" href="https://ollama.com/search?c=cloud" target="_blank" rel="noreferrer">Ollama Cloud model catalog</a>.</p>}
              {connection.model_catalog_available && <ModelCatalogPicker key={`${connection.name}:${connection.base_url}:${settingsSaved}`} connection={connection.name} disabled={!settingsSaved} onSelect={model => update(index, { model })} />}
            </div>
            <label className="text-xs text-muted">Image model ID<input className={inputClass} value={connection.vision_model ?? ""} placeholder="Blank: does not read images" onChange={(e) => update(index, { vision_model: e.target.value })} /></label>
            {kind !== "ollama_cloud" && (
              <label className="text-xs text-muted sm:col-span-2">Base URL<input className={inputClass} value={connection.base_url} placeholder={kind === "nvidia_nim" ? NVIDIA_URL : kind === "gemini" ? GEMINI_URL : "https://api.example.com/v1"} onChange={(e) => update(index, { base_url: e.target.value, api_key_set: false, model_catalog_available: false })} /></label>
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
  if (position >= value.length) cards.push(mainCard);

  return (
    <section aria-label="Model connections" className="space-y-3">
      <p className="text-xs leading-5 text-muted">
        Prophet tries eligible connections in this order. Open <Link href="/activity#model-work" className="text-action underline">Model work</Link> to see which models actually answered and which requests failed.
      </p>
      <ol className="space-y-3">{cards}</ol>
      <button type="button" className="workspace-control" onClick={() => onChange([...value, newConnection(value)])}>Add connection</button>
    </section>
  );
}
