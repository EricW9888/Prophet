import "./helpers/dom.mjs";
import assert from "node:assert/strict";
import test from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import AlertList from "../src/components/AlertList";
import type { InboxAlert } from "../src/lib/api";

const alert = (overrides: Partial<InboxAlert>): InboxAlert => ({
  id: "synthetic", created_at: "2026-12-08T05:29:00Z", read: false, status: "triggered", headline: "Reassess below $3", ticker: "SYNTH",
  what_happened: "Closed at $2.91, below $3.", plan: "Read the latest filing.", happened_at: null, url: "/watch/synthetic", ...overrides,
});

test("the full list keeps records, labelled, beside alerts", () => {
  const html = renderToStaticMarkup(<AlertList items={[
    alert({ id: "a" }),
    alert({ id: "b", headline: "Shadow: hold steady", read: true, needs_reader: false, paper_run: true }),
    alert({ id: "c", headline: "Reassess above $9", status: "expired", read: true, needs_reader: false }),
  ]} />);
  assert.match(html, /Reassess below \$3/);
  assert.match(html, /Paper run · Record · Condition met/);
  assert.match(html, /Record · Reached its deadline/);
});

test("the compact menu shows only what needs you", () => {
  const records = [alert({ id: "b", headline: "Shadow: hold steady", read: true, needs_reader: false, paper_run: true })];
  assert.match(renderToStaticMarkup(<AlertList compact items={records} />), /Nothing needs you/);
  const html = renderToStaticMarkup(<AlertList compact items={[alert({ id: "a" }), ...records]} />);
  assert.match(html, /Reassess below \$3/);
  assert.doesNotMatch(html, /Shadow: hold steady/);
});
