/** A split's quantity is its ratio (8 for an 8-for-1 split, 0.1 for a
 * 1-for-10), not a number of shares. */
export function splitRatioText(ratio: number): string {
  if (!Number.isFinite(ratio) || ratio <= 0) return "Split";
  const whole = (value: number) => new Intl.NumberFormat("en-US", { maximumFractionDigits: 4 }).format(value);
  return ratio >= 1 ? `${whole(ratio)}-for-1` : `1-for-${whole(1 / ratio)}`;
}
