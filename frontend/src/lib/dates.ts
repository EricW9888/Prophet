/**
 * How Prophet writes a moment and a day: "Dec 14, 2026, 3:00 PM" and
 * "Dec 14, 2026", in the reader's locale and time zone. A bare
 * toLocaleString() gives "12/14/2026, 3:00:12 PM" instead, so dates are
 * written through these.
 */
const WHEN = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const DAY = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });

type Moment = string | number | Date | null | undefined;

function parsed(value: Moment): Date | null {
  if (value === null || value === undefined || value === "") return null;
  const date = value instanceof Date ? value : new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

export function formatWhen(value: Moment, fallback = ""): string {
  const date = parsed(value);
  return date ? WHEN.format(date) : fallback;
}

export function formatDay(value: Moment, fallback = ""): string {
  const date = parsed(value);
  return date ? DAY.format(date) : fallback;
}
