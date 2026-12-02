"use client";

import type { ReactNode } from "react";

import ConnectionCard from "@/components/ConnectionCard";
import SwitchTrack from "@/components/SwitchTrack";
import { moved } from "@/components/SearchConnections";

export type ModelConnectionKind = "nvidia_nim" | "gemini" | "openai_compatible" | "codex_cli" | "claude_code" | "ollama";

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
  api_key?: string;
};

export const CONNECTION_KINDS: Array<{ kind: ModelConnectionKind; label: string; hint: string }> = [
  { kind: "nvidia_nim", label: "NVIDIA NIM", hint: "NVIDIA's hosted models. Needs an API key from build.nvidia.com." },
  { kind: "gemini", label: "Google Gemini", hint: "Gemini models with a key from Google AI Studio. On Google's free tier, Google may use and review what Prophet sends; a paid key is not used that way." },
  { kind: "openai_compatible", label: "Any OpenAI-compatible API", hint: "Any service whose API follows OpenAI's (base URL usually ends in /v1)." },
  { kind: "codex_cli", label: "Codex (command line)", hint: "Uses the Codex command line installed and signed in on this computer. No key here." },
  { kind: "claude_code", label: "Claude Code (command line)", hint: "Uses the Claude Code command line signed in on this computer, and your Claude plan's usage. No key here." },
  { kind: "ollama", label: "Ollama (models on this computer)", hint: "Runs models on this computer through an Ollama server, using its processor and graphics card." },
];

const NVIDIA_URL = "https://integrate.api.nvidia.com/v1";
const GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/";
const COMMAND_LINE_KINDS: ModelConnectionKind[] = ["codex_cli", "claude_code"];
const HTTP_KINDS: ModelConnectionKind[] = ["nvidia_nim", "gemini", "openai_compatible"];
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
    return connection.model.trim() ? { ready: true, label: "Ready" } : { ready: false, label: "Needs a model" };
  }
  if (!connection.base_url.trim()) return { ready: false, label: "Needs a base URL" };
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
  mainStatus,
  mainFields,
  mainAdvanced,
  localAllowed,
  onLocalAllowedChange,
  mainIsLocal = false,
}: {
  value: ModelConnection[];
  onChange: (next: ModelConnection[]) => void;
  mainPosition?: number;
  onMainPositionChange?: (position: number) => void;
  mainTitle: string;
  mainStatus: { ready: boolean; label: string };
  mainFields: ReactNode;
  mainAdvanced?: ReactNode;
  localAllowed: boolean;
  onLocalAllowedChange?: (allowed: boolean) => void;
  mainIsLocal?: boolean;
}) {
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
      base_url: kind === "nvidia_nim" ? NVIDIA_URL : kind === "gemini" ? GEMINI_URL : kind === "ollama" ? "http://127.0.0.1:11434" : COMMAND_LINE_KINDS.includes(kind) ? "" : value[index].base_url,
    });

  const mainCard = (
    <ConnectionCard
      key="main"
      position={position + 1}
      title={mainTitle}
      status={mainStatus.label}
      ready={mainStatus.ready}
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
    const hint = CONNECTION_KINDS.find((item) => item.kind === kind)?.hint;
    const listIndex = index < position ? index : index + 1;
    cards.push(
      <ConnectionCard
        key={`connection-${index}`}
        position={listIndex + 1}
        title={`${connection.name} · ${kindLabel(kind)}`}
        status={status.label}
        ready={status.ready}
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
        {hint ? <p className="text-xs text-muted">{hint}</p> : null}
        {kind === "ollama" ? localSwitch : null}
        {HTTP_KINDS.includes(kind) ? (
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="text-xs text-muted sm:col-span-2">API key<input type="password" autoComplete="off" className={inputClass} value={connection.api_key ?? ""} placeholder={connection.api_key_set ? "Saved. Leave blank to keep it" : "Paste the service's API key"} onChange={(e) => update(index, { api_key: e.target.value })} /></label>
            <label className="text-xs text-muted">Model<input className={inputClass} value={connection.model} placeholder={kind === "gemini" ? "gemini-2.5-flash" : "provider/model-name"} onChange={(e) => update(index, { model: e.target.value })} /></label>
            <label className="text-xs text-muted">Image model<input className={inputClass} value={connection.vision_model ?? ""} placeholder="Blank: does not read images" onChange={(e) => update(index, { vision_model: e.target.value })} /></label>
            <label className="text-xs text-muted sm:col-span-2">Base URL<input className={inputClass} value={connection.base_url} placeholder={kind === "nvidia_nim" ? NVIDIA_URL : kind === "gemini" ? GEMINI_URL : "https://api.example.com/v1"} onChange={(e) => update(index, { base_url: e.target.value })} /></label>
          </div>
        ) : null}
        {kind === "ollama" ? (
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="text-xs text-muted">Model<input className={inputClass} value={connection.model} placeholder="llama3.1:8b" onChange={(e) => update(index, { model: e.target.value })} /></label>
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
        Work goes to the first connection that takes it and moves down the list when one is rate-limited, cooling down or off. Add the same service more than once to use several keys.
      </p>
      <ol className="space-y-3">{cards}</ol>
      <button type="button" className="workspace-control" onClick={() => onChange([...value, newConnection(value)])}>Add connection</button>
    </section>
  );
}
