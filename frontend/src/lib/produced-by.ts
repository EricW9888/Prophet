/**
 * Who produced a result, in the one shape every result Prophet stores uses
 * (the backend's `produced_by`): the model with its connection, provider and
 * model-call record, or a person who set it by hand.
 */
export type ProducedBy =
  | { model?: string | null; connection?: string | null; provider?: string | null; model_call_id?: string | null }
  | { person: true };

/** A model's short name: the part after any vendor prefix. */
export function modelName(model?: string | null): string {
  const name = (model ?? "").trim();
  return name.slice(name.lastIndexOf("/") + 1);
}

/** The name every screen shows for who produced a result: the model, "you", or "" when unrecorded. */
export function producedByName(by?: ProducedBy | null): string {
  if (!by) return "";
  if ("person" in by) return "you";
  return modelName(by.model);
}
