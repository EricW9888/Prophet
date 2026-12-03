import type { Briefing } from "./api";

/**
 * " by <model>" for the line under What matters now, marking a fallback
 * (2026-12-03: rankings alternated between the main model and a small local
 * fallback every 15 minutes, with nothing saying which wrote what).
 */
export function rankedBy(briefing: Pick<Briefing, "model" | "connection" | "provider">): string {
  const model = (briefing.model ?? "").split("/").pop()?.trim();
  if (!model) return "";
  if (!briefing.connection) return ` by ${model}`;
  return ` by ${model} (${briefing.provider === "ollama" ? "local fallback" : "fallback"})`;
}
