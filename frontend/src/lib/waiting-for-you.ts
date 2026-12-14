import type { ReviewQueueItem, ShadowExperiment } from "./api";

/**
 * The review items that are the owner's to decide, most important first.
 * Prophet's own work stays in Review, not in Today's short list:
 * - a checkpoint of a paper run Prophet started itself (an operating loop or
 *   autonomous discovery), which also stays in Simulate;
 * - a source claim, which Prophet's scheduled assessment settles and retries.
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
  return items
    .filter((item) => item.item_type !== "source_claim_record")
    .filter((item) => !(item.experiment_id && startedByProphet.has(item.experiment_id)))
    .slice(0, limit);
}
