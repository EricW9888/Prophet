"use client";

import { useEffect, useState } from "react";

import { describeModelHealth } from "@/components/ProviderStatusLine";
import { apiFetch, type ConnectionHealth } from "@/lib/api";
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
  /** Its health as Settings shows it. */
  health?: Partial<ConnectionHealth> | null;
  private_context: boolean;
  available: boolean;
  /** Its place in the Settings list. */
  position?: number;
};

export type ModelChoices = { automatic_now: string | null; choices: ModelChoice[] };

/** "nvidia/nemotron-3-ultra" -> "nemotron-3-ultra"; a connection keeps its name. */
export function shortModel(label: string): string {
  return label.split(" · ").map((part) => modelName(part) || part).join(" · ");
}

/** Each choice's name; where two would read the same, their place in Settings tells them apart. */
export function choiceNames(choices: ModelChoice[]): Map<string, string> {
  const counts = new Map<string, number>();
  for (const choice of choices) counts.set(shortModel(choice.label), (counts.get(shortModel(choice.label)) ?? 0) + 1);
  return new Map(choices.map((choice) => {
    const name = shortModel(choice.label);
    return [choice.key, (counts.get(name) ?? 0) > 1 && choice.position ? `${name} · #${choice.position} in Settings` : name];
  }));
}

/** "Automatic · <model>", or that no model can answer now. */
export function automaticLabel(now: string | null): string {
  return now ? `Automatic · ${shortModel(now)}` : "Automatic · no model available now";
}

/** Why a model cannot take this chat now, in Settings' words: a short label
 *  and its detail. Empty when it can. */
export function unavailableReason(choice: ModelChoice): { label: string; detail: string } {
  if (!choice.private_context) return { label: "public documents only", detail: "" };
  if (choice.available) return { label: "", detail: "" };
  const health = describeModelHealth({ ...choice, ...choice.health, state: choice.health?.state ?? choice.state } as Parameters<typeof describeModelHealth>[0]);
  return { label: health.label.charAt(0).toLowerCase() + health.label.slice(1), detail: health.detail ?? "" };
}

/** Beside a chosen model that cannot answer now: why, and which model answers instead. */
export function meanwhileLine(chosen: ModelChoice | undefined, automaticNow: string | null): string {
  if (!chosen || chosen.available) return "";
  const { detail } = unavailableReason(chosen);
  const instead = automaticNow ? `${shortModel(automaticNow)} answers meanwhile.` : "No model can answer now.";
  return [detail, instead].filter(Boolean).join(" ");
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
  const meanwhile = meanwhileLine(choices.choices.find((choice) => choice.key === known), choices.automatic_now);
  const names = choiceNames(choices.choices);
  return (
    <>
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
            <option key={choice.key} value={choice.key} disabled={!choice.private_context || choice.state === "waiting_for_config"} title={reason.detail || undefined}>
              {names.get(choice.key)}{reason.label ? ` · ${reason.label}` : ""}
            </option>
          );
        })}
      </select>
    </label>
    {meanwhile ? <span className="min-w-0 truncate text-xs text-muted" role="status" title={meanwhile}>{meanwhile}</span> : null}
    </>
  );
}
