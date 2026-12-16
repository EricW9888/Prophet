import "./helpers/dom.mjs";
import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import PortfolioRiskPanel from "../src/components/PortfolioRiskPanel";
import type { PortfolioRiskState } from "../src/lib/api";

let root: Root;
let container: HTMLDivElement;
let handle: (url: string, options?: RequestInit) => unknown | Promise<unknown>;
const originalFetch = globalThis.fetch;

function state(): PortfolioRiskState {
  return { checked_at: "2025-05-21T22:00:00Z", last_refresh_at: "2025-05-21T21:59:00Z", refresh_interval_seconds: 300, automation_enabled: true, market_data_enabled: true,
    assessment: { id: "synthetic-assessment", detected_at: "2025-05-21T21:59:00Z", packet_hash: "synthetic-hash", result: {
      status: "ready", cutoff: "2025-05-21T21:59:00Z", currency: "USD", covered_positions: 3, total_positions: 3, covered_value: 3000,
      matched_returns: 60, historical_stress_loss: 150, worst_observed_loss: 200, worst_session: ["2025-05-01", "2025-05-02"], median_pair_correlation: 0.9,
      excluded: [], issues: [], limitations: ["Synthetic scenario, not a forecast"],
      positions: [{ ticker: "SYN-A", security_id: "synthetic-security", weight_pct: 50, signal_ref: "market:SYN-A", return_1d_pct: 5, volume_ratio: 3, worst_session_impact: -100 }],
    } }, watch: null, delivery: [] };
}

beforeEach(() => {
  container = document.createElement("div"); document.body.append(container); root = createRoot(container);
  handle = () => state();
  globalThis.fetch = async (input, options) => new Response(JSON.stringify(await handle(String(input), options)), { status: 200, headers: { "Content-Type": "application/json" } });
});

afterEach(async () => { await act(async () => { root.unmount(); }); container.remove(); globalThis.fetch = originalFetch; });

let refreshes = 0;
async function render() { refreshes = 0; await act(async () => { root.render(<PortfolioRiskPanel refreshRequest={refreshes} />); }); }
/** The page's Refresh figures button. */
async function refresh() { refreshes += 1; await act(async () => { root.render(<PortfolioRiskPanel refreshRequest={refreshes} />); }); }
async function click(label: string) {
  const button = [...container.querySelectorAll("button")].find(item => item.textContent === label);
  assert.ok(button); await act(async () => { button.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
}

test("risk review shows matching price and volume plus a frozen input receipt", async () => {
  await render();
  assert.match(container.textContent!, /\$150.00/);
  assert.match(container.textContent!, /5.00%/);
  assert.match(container.textContent!, /3.00×/);
  assert.match(container.textContent!, /cash not included/);
  assert.equal(container.querySelector("a")!.getAttribute("href"), "/history/receipt/risk/synthetic-assessment");
  const arm = [...container.querySelectorAll("button")].find(item => item.textContent === "Set budget and turn on alert")!;
  assert.equal(arm.disabled, true);
});

test("missing exposure cannot render a zero-dollar risk or healthy monitoring", async () => {
  const data = state(); data.last_refresh_at = "2025-05-20T00:00:00Z";
  data.assessment!.result.status = "insufficient_data";
  data.assessment!.result.historical_stress_loss = null;
  data.assessment!.result.worst_observed_loss = null;
  data.assessment!.result.excluded = [{ ticker: "SYN-B", reason: "missing quote currency" }];
  handle = () => data;
  await render();
  assert.match(container.textContent!, /No recent successful check/);
  assert.match(container.textContent!, /Can.t tell yet\.1 of 3 holdings can.t be priced over enough days/);
  assert.match(container.textContent!, /SYN-B: missing quote currency/);
  assert.doesNotMatch(container.textContent!, /\$0\.00/);
});

test("a triggered watch displays delivery separately and requires explicit rearm", async () => {
  const data = state();
  data.watch = { id: "synthetic-watch", status: "triggered", enabled: false, policy: { loss_budget: 100, currency: "USD", max_age_hours: 96 }, last_checked_at: data.checked_at, triggered_at: data.checked_at, detail: "Synthetic budget breach", assessment: { assessment_id: "older-packet", decision: { state: "breached" } } };
  handle = () => data;
  await render();
  assert.match(container.textContent!, /Went off · \$100\.00 budget · rearm after review/);
  assert.match(container.textContent!, /No push delivery recorded/);
  assert.equal([...container.querySelectorAll("button")].filter(item => item.textContent === "Rearm alert").length, 1);
  assert.ok([...container.querySelectorAll("a")].some(item => item.href.endsWith("/older-packet")));
});

test("an unresolved security offers an audited symbol correction rather than a new trade", async () => {
  const data = state();
  data.assessment!.result.excluded = [{ ticker: "SYN-OLD", security_id: "synthetic-security", reason: "missing quote coverage" }];
  data.assessment!.result.status = "insufficient_data";
  handle = () => data;
  await render();
  assert.ok(container.querySelector('[aria-label="Holding to correct"]'));
  assert.ok(container.querySelector('[aria-label="Symbol change source"]'));
  assert.match(container.textContent!, /original receipt, position, quantity and cost basis remain/);
  assert.match(container.textContent!, /Save verified symbol correction/);
});

test("a refresh error preserves the previous assessment and shows the failure", async () => {
  await render();
  globalThis.fetch = async () => new Response("Synthetic provider failure", { status: 503 });
  await refresh();
  assert.match(container.querySelector('[role="alert"]')!.textContent!, /Synthetic provider failure/);
  assert.match(container.textContent!, /\$150.00/);
});

test("a late poll cannot replace a newly refreshed risk assessment", async () => {
  let release!: (value: unknown) => void;
  handle = () => new Promise(resolve => { release = resolve; });
  await render();
  handle = () => { const data = state(); data.assessment!.result.historical_stress_loss = 250; return data; };
  await refresh();
  await act(async () => { release(state()); });
  assert.match(container.textContent!, /\$250.00/);
  assert.doesNotMatch(container.textContent!, /\$150.00/);
});

test("without a budget the answer gives the bad-day cost and asks for a budget", async () => {
  const data = state(); data.assessment!.result.tail_days = 3;
  handle = () => data;
  await render();
  assert.match(container.textContent!, /A bad day would cost about \$150\.00\. You haven.t set a loss budget\./);
  assert.match(container.textContent!, /the average of your worst 3 of the last 60 trading days/);
});

test("with a budget the answer is yes or no from the backend's check", async () => {
  const data = state();
  data.watch = { id: "synthetic-watch", status: "pending", enabled: true, policy: { loss_budget: 100, currency: "USD", max_age_hours: 96 }, last_checked_at: null, triggered_at: null, detail: null, assessment: null };
  data.budget_check = { state: "breached", detail: "Synthetic", loss_budget: 100, uniform_reduction_to_budget_pct: 33.33 };
  handle = () => data;
  await render();
  assert.match(container.textContent!, /Yes\. A bad day would cost about \$150\.00, more than your \$100\.00 budget\./);
  assert.match(container.textContent!, /Cutting every holding by 33% would bring it within budget; that is arithmetic, not advice/);

  data.budget_check = { state: "within_sample_budget", detail: "Synthetic", loss_budget: 200 };
  await refresh();
  assert.match(container.textContent!, /No\. A bad day would cost about \$150\.00, within your \$200\.00 budget\./);
});

test("the holdings that drive a bad day are listed largest loss first", async () => {
  const data = state();
  data.assessment!.result.positions = [
    { ticker: "SYN-SMALL", security_id: "a", weight_pct: 20, signal_ref: null, return_1d_pct: 1, volume_ratio: 1, worst_session_impact: -10 },
    { ticker: "SYN-LARGE", security_id: "b", weight_pct: 80, signal_ref: null, return_1d_pct: 1, volume_ratio: 1, worst_session_impact: -190 },
  ];
  handle = () => data;
  await render();
  const rows = [...container.querySelectorAll("tbody tr")].map(row => row.querySelector("td")!.textContent);
  assert.deepEqual(rows, ["SYN-LARGE", "SYN-SMALL"]);
});

test("each holding's move names the session it happened in", async () => {
  const data = state();
  data.assessment!.result.latest_session_date = "2025-05-21";
  handle = () => data;
  await render();
  const headers = [...container.querySelectorAll("thead th")].map(cell => cell.textContent);
  assert.ok(headers.includes(`Move on ${new Date("2025-05-21T00:00:00Z").toLocaleDateString(undefined, { timeZone: "UTC", month: "short", day: "numeric", year: "numeric" })}`), headers.join(" | "));
});
