/** A source's reliability rating with what it rests on, in the card's words. */
export type ReliabilityProfile = {
  factual_reliability?: string | null;
  reliability_basis?: string | null;
  outcome_claims?: number | null;
  outcome_accuracy?: number | null;
} | null | undefined;

function level(profile: ReliabilityProfile): string | null {
  return profile?.factual_reliability ? profile.factual_reliability.replaceAll("_", " ") : null;
}

/** Short form for a row or a pill: "high, from 18 checked claims". */
export function reliabilityLabel(profile: ReliabilityProfile): string {
  const rating = level(profile);
  if (!rating) return "not rated yet";
  const claims = profile?.outcome_claims;
  if (profile?.reliability_basis === "outcomes" && claims) {
    return `${rating}, from ${claims} checked ${claims === 1 ? "claim" : "claims"}`;
  }
  if (profile?.reliability_basis === "document_review") return `${rating}, from reading its documents`;
  return rating;
}

/** Full form for details: what the rating means and how far it goes. */
export function reliabilityDetail(profile: ReliabilityProfile): string {
  const rating = level(profile);
  if (!rating) return "Not rated yet.";
  const claims = profile?.outcome_claims;
  if (profile?.reliability_basis === "outcomes" && claims && profile.outcome_accuracy != null) {
    const held = Math.round(profile.outcome_accuracy * 100);
    return `${rating[0].toUpperCase()}${rating.slice(1)}: ${held}% of ${claims} claims checked against what happened held up (a partly right claim counts half). With few claims the rating stays closer to the middle.`;
  }
  if (profile?.reliability_basis === "document_review") {
    return `${rating[0].toUpperCase()}${rating.slice(1)}: a model's reading of its documents. None of its claims has been checked against what happened yet, so this is a judgement, not a record.`;
  }
  return `${rating[0].toUpperCase()}${rating.slice(1)}.`;
}
