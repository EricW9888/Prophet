import assert from "node:assert/strict";
import test from "node:test";

import { moved, newSearchConnection, type SearchConnection } from "../src/components/SearchConnections";

const tavily = (name: string): SearchConnection => ({ name, type: "tavily", base_url: "", enabled: true });

test("moving changes priority by one place and stops at the ends", () => {
  const list = ["a", "b", "c"];
  assert.deepEqual(moved(list, 2, -1), ["a", "c", "b"]);
  assert.deepEqual(moved(list, 0, 1), ["b", "a", "c"]);
  assert.equal(moved(list, 0, -1), list);
  assert.equal(moved(list, 2, 1), list);
});

test("the same provider can be added again under a new name", () => {
  const first = newSearchConnection([], "tavily");
  const second = newSearchConnection([first], "tavily");
  assert.equal(first.name, "tavily-1");
  assert.equal(second.name, "tavily-2");
  // A name already taken is skipped.
  assert.equal(newSearchConnection([tavily("tavily-2")], "tavily").name, "tavily-3");
  assert.equal(newSearchConnection([first], "searxng").type, "searxng");
});
