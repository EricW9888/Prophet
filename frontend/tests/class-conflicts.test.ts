import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";

// `line-clamp-N` works by setting `display: -webkit-box`. An unprefixed display
// utility on the same element replaces it, and the text is never clamped.
const CLAMP = /(^|\s)line-clamp-\d+(\s|$)/;
const DISPLAY = /(^|\s)(block|inline-block|inline|flex|inline-flex|grid|inline-grid|table|contents)(\s|$)/;

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : /\.tsx?$/.test(name) ? [path] : [];
  });
}

/** Class lists that always apply together, from string and template literals. */
function conflicts(source: string): string[] {
  const found: string[] = [];
  for (const [, text] of source.matchAll(/"([^"\n]*)"/g)) {
    if (CLAMP.test(text) && DISPLAY.test(text)) found.push(text);
  }
  for (const [, template] of source.matchAll(/`([^`]*)`/g)) {
    const fixed = template.replace(/\$\{[^}]*\}/g, " ");
    const optional = [...template.matchAll(/\$\{([^}]*)\}/g)].flatMap(([, expression]) => [...expression.matchAll(/"([^"]*)"/g)].map(([, text]) => text));
    // Fixed classes always apply; each optional class may apply with them.
    if ((CLAMP.test(fixed) && (DISPLAY.test(fixed) || optional.some((text) => DISPLAY.test(text))))
      || (DISPLAY.test(fixed) && optional.some((text) => CLAMP.test(text)))) found.push(template);
  }
  return found;
}

test("no element combines a line clamp with a display class that cancels it", () => {
  const offenders = files(join(process.cwd(), "src")).flatMap((path) => conflicts(readFileSync(path, "utf8")).map((text) => `${path}: ${text}`));
  assert.deepEqual(offenders, []);
});

test("the check catches the forms it is meant to", () => {
  assert.equal(conflicts('className="mt-1 block line-clamp-2"').length, 1);
  assert.equal(conflicts('className={`mt-1 block ${compact ? "line-clamp-2" : ""}`}').length, 1);
  assert.equal(conflicts('className={`mt-1 ${compact ? "line-clamp-2" : "block"}`}').length, 0);
  assert.equal(conflicts('className="mt-1 line-clamp-2 sm:block"').length, 0);
});
