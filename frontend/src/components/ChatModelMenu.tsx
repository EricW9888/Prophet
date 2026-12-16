"use client";

import { useEffect, useState } from "react";

import { failureWords, modelConfigurationLabel } from "@/components/ProviderStatusLine";
import { apiFetch } from "@/lib/api";
import { modelName } from "@/lib/produced-by";

export type ModelChoice = {
  key: string;
  label: string;
  kind: string;
  model?: string | null;
  state: string;
  failure_code?: string | null;
  configuration_issue?: string | null;
  next_probe_at?: string | null;
  private_context: boolean;
  available: boolean;
};

export type ModelChoices = { automatic_now: string | null; choices: ModelChoice[] };

/** "nvidia/nemotron-3-ultra" -> "nemotron-3-ultra"; a connection keeps its name. */
export function shortModel(label: string): string {
  return label.split(" · ").map((part) => modelName(part) || part).join(" · ");
}

function clock(value?: string | null) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

/** "Automatic · <model>", or that no model can answer now. */
export function automaticLabel(now: string | null): string {
  return now ? `Automatic · ${shortModel(now)}` : "Automatic · no model available now";
}

/** Why a model cannot take this chat now, in a few words; empty when it can. */
export function unavailableReason(choice: ModelChoice): string {
  if (!choice.private_context) return "public documents only";
  if (choice.available) return "";
  if (choice.state === "waiting_for_config") return modelConfigurationLabel(choice.configuration_issue);
  if (choice.state === "recovering" || choice.state === "probing") return "checking availability";
  if (choice.state === "storage_unavailable") return "health record unavailable";
  const retry = clock(choice.next_probe_at);
  return `${failureWords(choice.failure_code)}${retry ? `, retries ${retry}` : ""}`;
}

/**
 * Which model answers in Chat, beside the send controls, as Claude and
 * ChatGPT place it (benchmark 2026-12-03, RESEARCH). Automatic follows the
 * Settings order and names the model it would use now; a chosen model goes
 * first and the Settings order backs it up.
 */
export default function ChatModelMenu({ value, onChange, disabled }: { value: string | null; onChange: (next: string | null) => void; disabled?: boolean }) {
  const [choices, setChoices] = useState<ModelChoices | null>(null);
  useEffect(() => {
    let active = true;
    const load = () => apiFetch<ModelChoices>("/agent/model-choices").then((next) => { if (active) setChoices(next); }, () => undefined);
    void load();
    const timer = window.setInterval(load, 30000);
    return () => { active = false; window.clearInterval(timer); };
  }, []);
  if (!choices) return null;
  const known = value && choices.choices.some((choice) => choice.key === value) ? value : "";
  return (
    <label className="inline-flex min-w-0 items-center gap-1 rounded px-2 py-1.5 text-xs font-medium text-muted hover:text-foreground">
      <span className="sr-only">Model</span>
      <select
        value={known}
        disabled={disabled}
        onChange={(event) => onChange(event.target.value || null)}
        className="w-full min-w-0 max-w-[16rem] truncate border-0 bg-transparent text-xs font-medium text-muted outline-none hover:text-foreground focus-visible:ring-1 focus-visible:ring-action disabled:opacity-60"
        title="Which model answers. Automatic follows your order in Settings."
      >
        <option value="">{automaticLabel(choices.automatic_now)}</option>
        {choices.choices.map((choice) => {
          const reason = unavailableReason(choice);
          return (
            <option key={choice.key} value={choice.key} disabled={!choice.private_context || choice.state === "waiting_for_config"}>
              {shortModel(choice.label)}{reason ? ` · ${reason}` : ""}
            </option>
          );
        })}
      </select>
    </label>
  );
}
