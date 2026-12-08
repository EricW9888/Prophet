// Visible text uses the words investors use, one word per concept.
// GOV.UK: use "the language that users will be familiar with". Microsoft
// style: "use one term consistently to represent one concept".
// The words are in vocabulary.json, shared with the backend's check.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const SRC = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "src");

const TERMS = JSON.parse(fs.readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)), "vocabulary.json"), "utf8")).terms;
export const VOCABULARY = TERMS.map(({ pattern, use }) => [new RegExp(pattern), use]);

// Text a person reads: JSX text, and string literals written as prose
// (they contain a space). Paths, keys and identifiers have no spaces.
// Text may also follow an expression such as {" "} on the same line.
const JSX_TEXT = /[>}]([^<>{}]*[A-Za-z][^<>{}]*)</g;
const PROSE_STRING = /"([^"\n]* [^"\n]*)"|'([^'\n]* [^'\n]*)'|`([^`\n]* [^`\n]*)`/g;

function files(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return files(full);
    return entry.name.endsWith(".tsx") ? [full] : [];
  });
}

function visibleText(source) {
  // Class lists are styling, not text. Remove them but keep the rest of the
  // line: JSX text often sits on the same line as its element's classes.
  const lines = source
    .split("\n")
    .filter((line) => !/^\s*(?:import|\/\/|\*|\/\*)/.test(line))
    .map((line) => line.replace(/className=(?:"[^"]*"|\{`[^`]*`\}|\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\})/g, ""));
  const text = lines.join("\n");
  const found = [];
  for (const match of text.matchAll(JSX_TEXT)) found.push(match[1]);
  for (const match of text.matchAll(PROSE_STRING)) found.push(match[1] ?? match[2] ?? match[3]);
  // Code inside a template string is not text.
  return found.map((value) => value.replace(/\$\{[^}]*\}/g, ""));
}

test("visible text uses investor words, not Prophet's internal ones", () => {
  const found = [];
  for (const file of files(SRC)) {
    for (const text of visibleText(fs.readFileSync(file, "utf8"))) {
      for (const [word, use] of VOCABULARY) {
        const hit = text.match(word);
        if (hit) found.push(`${path.relative(SRC, file)}: "${hit[0]}" → ${use}`);
      }
    }
  }
  assert.deepEqual(found, [], `Use the reader's word:\n${found.join("\n")}`);
});
