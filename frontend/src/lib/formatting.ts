/**
 * Safe formatting utilities for Prophet to prevent UI crashes on null/undefined data.
 */

export function safeFormatCurrency(value: number | null | undefined, maximumFractionDigits = 0): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits,
  }).format(value);
}

export function safeFormatSignedCurrency(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  const absVal = Math.abs(value);
  const formatted = new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 2,
  }).format(absVal);
  return `${value >= 0 ? "+" : "-"}${formatted}`;
}

export function safeFormatPct(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  const sign = value >= 0 ? "+" : "";
  return `${sign}${value.toFixed(2)}%`;
}

export function safeFormatQuantity(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return new Intl.NumberFormat("en-US", {maximumSignificantDigits: 21}).format(value);
}

/**
 * Converts technical IDs (snake_case or camelCase) into human-readable Title Case labels.
 */
export function formatUserLabel(label: string | null | undefined): string {
  if (!label) return "Pending";
  // Handle snake_case
  let result = label.replace(/_/g, " ");
  // Handle camelCase
  result = result.replace(/([a-z])([A-Z])/g, "$1 $2");
  // Title Case
  return result.replace(/\b\w/g, (c) => c.toUpperCase());
}

/**
 * Machine text made readable for people: `key=value` pairs become "key: value",
 * identifiers lose their underscores, and ";" separators become " · ".
 * URLs, dates and numbers are left alone.
 *
 * "triggers=contradiction_pressure; stance=no_view" -> "triggers: contradiction pressure · stance: no view"
 */
export function readableMachineText(text: string | null | undefined): string {
  if (!text) return "";
  return text
    .split(/(\bhttps?:\/\/\S+)/)
    .map((part, index) => index % 2 === 1 ? part : part
      .replace(/\b([a-z][a-z0-9]*(?:_[a-z0-9]+)*)=([^\s;,]+)/g, (_, key: string, value: string) =>
        `${key.replace(/_/g, " ")}: ${/^[a-z][a-z0-9_]*$/.test(value) ? value.replace(/_/g, " ") : value}`)
      .replace(/\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b/g, (word) => word.replace(/_/g, " "))
      .replace(/\s*;\s*/g, " · "))
    .join("");
}

const RECORD_ID = String.raw`[a-z][a-z_]*:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}`;
const CITED_RECORDS = new RegExp(String.raw`\s*\((?:\s*(?:evidence(?:_refs?)?|refs?|sources?)\s*:\s*)?(?:${RECORD_ID}\s*[,;]?\s*)+\)`, "gi");
const BARE_RECORD = new RegExp(String.raw`[ \t]*\b${RECORD_ID}\b`, "gi");

/**
 * Model prose with its inline record identifiers removed, such as
 * "(evidence: setup:2cd5…)". The identifiers mean nothing to a reader; the
 * cited records are kept, and shown, as the record's own evidence list.
 */
export function withoutRecordIds(text: string | null | undefined): string {
  if (!text) return "";
  if (!new RegExp(RECORD_ID, "i").test(text)) return text;
  return text
    .replace(CITED_RECORDS, "")
    .replace(BARE_RECORD, "")
    .replace(/\s+([,.;:])/g, "$1")
    .replace(/([,;])(?=[,.;])/g, "")
    .replace(/[ \t]{2,}/g, " ")
    .trim();
}

/** A label in sentence case: machine text in words, first letter capital, nothing lowercased. Non-text passes through. */
export function labelText<T>(value: T): T | string {
  if (typeof value !== "string") return value;
  const text = readableMachineText(value);
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function formatRegimeLabel(regime: string | null | undefined): string {
  if (!regime) return "Neutral Status";
  return formatUserLabel(regime);
}

const EXECUTION_FAILURE_LABELS: Array<[suffix: string, label: string]> = [
  ["service_unavailable", "service unavailable"],
  ["connection_error", "connection error"],
  ["invalid_response", "invalid structured response"],
  ["network_error", "network error"],
  ["rate_limited", "rate limited"],
  ["service_error", "service error"],
  ["unconfigured", "credentials missing"],
  ["unauthorized", "unauthorized"],
  ["unavailable", "unavailable"],
  ["timeout", "timeout"],
  ["failed", "request failed"],
];

function formatProviderId(provider: string): string {
  return provider
    .split("_")
    .filter(Boolean)
    .map(token => token.length <= 4 ? token.toUpperCase() : `${token[0].toUpperCase()}${token.slice(1)}`)
    .join(" ");
}

function formatFallbackExecution(reason: string): string {
  const normalized = reason.toLowerCase().replaceAll("-", "_");
  for (const [suffix, label] of EXECUTION_FAILURE_LABELS) {
    const marker = `_${suffix}`;
    if (!normalized.endsWith(marker)) continue;
    const provider = normalized.slice(0, -marker.length);
    return `Fallback: ${formatProviderId(provider)} ${label}`;
  }
  return `Fallback: ${formatUserLabel(reason)}`;
}

export function formatModelUsedLabel(value?: string | null): string {
  const raw = (value ?? "").trim();
  const normalized = raw.toLowerCase().replaceAll("-", "_");
  if (!raw) return "Model not recorded";
  if (normalized === "cache_hit:previous_analysis" || normalized.startsWith("cached:")) {
    return "Cached previous analysis";
  }
  if (normalized.startsWith("fallback:")) {
    return formatFallbackExecution(raw.slice("fallback:".length));
  }
  if (raw.includes("->")) {
    const [primary, recovery] = raw.split("->", 2);
    return `Recovered with ${formatProviderId(recovery)} (${formatProviderId(primary)} unavailable)`;
  }
  return formatProviderId(raw);
}

/** End a sentence once: a name such as "Acme, Inc." already carries the full stop. */
export function sentence(text: string): string {
  const trimmed = text.trimEnd();
  return /[.!?]$/.test(trimmed) ? trimmed : `${trimmed}.`;
}
