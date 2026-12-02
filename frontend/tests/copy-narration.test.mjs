// User-facing copy should explain the current state and the available actions.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const SRC = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "src");
const NARRATION = /\b(?:does not establish|do not establish|does not prove|is never shown|disabled by policy|will usually|tracked separately|separate outcomes)\b|\bLLM_[A-Z_]{3,}\b(?=[^"`]*["`])/g;

function files(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return files(full);
    return entry.name.endsWith(".tsx") ? [full] : [];
  });
}

test("no self-narrating or self-defending copy", () => {
  const found = files(SRC).flatMap((file) =>
    (fs.readFileSync(file, "utf8").match(NARRATION) ?? []).map((m) => `${path.relative(SRC, file)}: "${m}"`),
  );
  assert.deepEqual(found, [], `Rewrite these for the reader:\n${found.join("\n")}`);
});
