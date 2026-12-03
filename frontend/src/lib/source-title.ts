/** What common SEC forms are, in words (sec.gov form descriptions). */
const SEC_FORMS: Record<string, string> = {
  "8-K": "current report",
  "10-Q": "quarterly report",
  "10-K": "annual report",
  "6-K": "report from a foreign issuer",
  "20-F": "annual report from a foreign issuer",
  "40-F": "annual report from a Canadian issuer",
  "4": "insider trade",
  "3": "insider's first holdings",
  "5": "insider's annual holdings",
  "13D": "major shareholder stake",
  "SC 13D": "major shareholder stake",
  "13G": "passive shareholder stake",
  "SC 13G": "passive shareholder stake",
  "S-1": "registration for new shares",
  "S-3": "registration for new shares",
  "424B5": "share offering prospectus",
  "DEF 14A": "proxy statement",
  "144": "planned insider sale",
};

/** "SK HYNIX INC." -> "SK Hynix Inc."; short all-capital words such as "SK" stay. */
function companyCase(name: string): string {
  if (name !== name.toUpperCase()) return name;
  return name
    .split(/(\s+|\/)/)
    .map((word) => (/^[A-Z]{1,2}$/.test(word) || !/[A-Z]/.test(word) ? word : word.charAt(0) + word.slice(1).toLowerCase()))
    .join("");
}

/**
 * A source title a person can read. SEC's feed titles look like
 * "6-K - SK HYNIX INC. (0002120882) (Filer)"; they become
 * "SK Hynix Inc. · 6-K, report from a foreign issuer". Other titles pass through.
 */
export function readableSourceTitle(title: string | null | undefined): string | null {
  if (!title) return title ?? null;
  const filing = /^([A-Z0-9][A-Z0-9 /-]*?)\s+-\s+(.+?)\s+\(\d{10}\)\s+\((?:Filer|Subject|Reporting|Issuer)\)\s*$/.exec(title.trim());
  if (!filing) return title;
  const [, form, name] = filing;
  const words = SEC_FORMS[form.trim().toUpperCase()];
  return `${companyCase(name.trim())} · ${form.trim()}${words ? `, ${words}` : " filing"}`;
}
