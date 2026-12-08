import type { ReasoningTrace } from "./api";

export const record = (value: unknown): Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
export const text = (value: unknown): string => typeof value === "string" ? value : "";
export const shortText = (value: unknown, limit: number) => {
  const valueText = text(value);
  return valueText.length > limit ? `${valueText.slice(0, limit - 1)}…` : valueText;
};

/** Opens Chat with the proposal attached; it never promotes the proposal. */
export function patternInvestigationHref(trace: ReasoningTrace): string {
  return `/chat?${new URLSearchParams({ pattern_run_id: trace.id, q: "What evidence supports or contradicts this proposal?" })}`;
}
