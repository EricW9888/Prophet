import type { ReviewQueueItem, ShadowExperiment } from "./api";

/**
 * The review items that are the owner's to decide, most important first.
 * A checkpoint of a paper run Prophet started itself (an operating loop or
 * autonomous discovery) is Prophet's work: it stays in Review and Simulate,
 * not in Today's short list (2026-12-06: two of Today's three slots asked the
 * owner to supervise Prophet's own paper trades).
 */
export function ownerDecisions(
  items: ReviewQueueItem[],
  experiments: ShadowExperiment[] | null,
  limit: number,
): ReviewQueueItem[] {
  const startedByProphet = new Set(
    (experiments ?? [])
      .filter((experiment) => experiment.initiated_by && experiment.initiated_by !== "user")
      .map((experiment) => experiment.id),
  );
  return items.filter((item) => !(item.experiment_id && startedByProphet.has(item.experiment_id))).slice(0, limit);
}
