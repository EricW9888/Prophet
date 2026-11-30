import assert from "node:assert/strict";
import test from "node:test";

import { movedAroundMain, newConnection, type ModelConnection } from "../src/components/ModelConnections";

const list: ModelConnection[] = [newConnection([]), { ...newConnection([]), name: "connection-2" }];

test("moving across the main provider moves the main provider instead", () => {
  // Main provider first; moving the first connection up puts it above the main provider.
  assert.deepEqual(movedAroundMain(list, 0, 0, -1), { connections: list, mainPosition: 1 });
  // Main provider between the two; moving the first connection down puts it below.
  assert.deepEqual(movedAroundMain(list, 1, 0, 1), { connections: list, mainPosition: 0 });
});

test("moving between two connections swaps them and leaves the main provider", () => {
  const next = movedAroundMain(list, 0, 0, 1);
  assert.equal(next.mainPosition, 0);
  assert.deepEqual(next.connections.map((c) => c.name), ["connection-2", "connection-1"]);
});
