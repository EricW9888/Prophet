// Self-narration guard (ScreenGuardian COPY_METHOD; owner, 2026-12-02: "why is
// stuff like that in here remember screnguardian self narration"). Copy says
// what is true for the reader; it does not defend the product ("does not
// establish…"), describe its machinery (".env", "by policy"), or hedge about
// itself ("Prophet will usually…"). A match here is a sentence to rewrite.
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
