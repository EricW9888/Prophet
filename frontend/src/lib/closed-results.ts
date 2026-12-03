/**
 * What the closed positions add up to, counting only those with a known
 * result. A position without recorded trades has no realized figure; it is
 * counted apart, never as a zero (2026-12-03: 28 of 46 were, and the success
 * rate read 4.3% instead of 11%).
 */
export function closedResults(positions: Array<{ realized_pnl?: number | null }>) {
  const known = positions.filter((position) => position.realized_pnl != null);
  const gains = known.filter((position) => (position.realized_pnl as number) > 0).length;
  return {
    known: known.length,
    unknown: positions.length - known.length,
    gains,
    total: known.reduce((sum, position) => sum + (position.realized_pnl as number), 0),
    gainRate: known.length ? (gains / known.length) * 100 : null,
  };
}
