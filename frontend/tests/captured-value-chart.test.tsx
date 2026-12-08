import "./helpers/dom.mjs";
import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import BrokerEquityPanel from "../src/components/BrokerEquityPanel";
import CapturedHoldingsPanel from "../src/components/CapturedHoldingsPanel";
import CapturedValueChart from "../src/components/CapturedValueChart";
import { checkpointActionSummary } from "../src/components/ShadowEquityTimeline";
import type { CapturedHoldingsValue } from "../src/lib/api";

let root: Root;
let container: HTMLDivElement;
const originalFetch = globalThis.fetch;
const originalBounds = window.HTMLElement.prototype.getBoundingClientRect;
// jsdom has no layout, so the chart container is given the size a browser
// would report. Recharts has read it through getBoundingClientRect() and,
// from 3.11.3, through the layout size (clientWidth/Height, offsetWidth/Height).
const CHART = { width: 1168, height: 256 };
const LAYOUT_SIZE = ["clientWidth", "clientHeight", "offsetWidth", "offsetHeight"] as const;
const originalLayout = LAYOUT_SIZE.map((name) => [name, Object.getOwnPropertyDescriptor(window.HTMLElement.prototype, name)] as const);
const isChartContainer = (element: Element) => element.classList.contains("recharts-responsive-container");
const originalResizeObserver = globalThis.ResizeObserver;
const capture = (day: number, value: number | null): CapturedHoldingsValue => ({
  assessment_id: `receipt-${day}`,
  captured_at: `2025-05-${day}T21:00:00Z`,
  price_session: `2025-05-${day}`,
  covered_positions: value == null ? 2 : 3,
  total_positions: 3,
  value_usd: value,
});

beforeEach(() => {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
  window.HTMLElement.prototype.getBoundingClientRect = function () {
    return isChartContainer(this) ? new window.DOMRect(0, 0, CHART.width, CHART.height) : originalBounds.call(this);
  };
  for (const [name, original] of originalLayout) {
    const size = name.endsWith("Width") ? CHART.width : CHART.height;
    Object.defineProperty(window.HTMLElement.prototype, name, {
      configurable: true,
      get(this: HTMLElement) {
        return isChartContainer(this) ? size : (original?.get?.call(this) ?? 0);
      },
    });
  }
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  globalThis.fetch = originalFetch;
  globalThis.ResizeObserver = originalResizeObserver;
  window.HTMLElement.prototype.getBoundingClientRect = originalBounds;
  for (const [name, original] of originalLayout) {
    if (original) Object.defineProperty(window.HTMLElement.prototype, name, original);
    else delete (window.HTMLElement.prototype as unknown as Record<string, unknown>)[name];
  }
});

function feed(rows: CapturedHoldingsValue[]) {
  globalThis.fetch = async () => new Response(JSON.stringify(rows), {
    status: 200, headers: { "Content-Type": "application/json" },
  });
}

async function click(button: HTMLButtonElement) {
  await act(async () => button.click());
}

test("a checkpoint with many holds retains a short readout and the individual decisions", () => {
  const decisions = Array.from({ length: 18 }, (_, index) => ({ action: "hold", ticker: `SYN${index + 1}` }));
  const actions = checkpointActionSummary(decisions);
  assert.equal(actions.summary, "18 holds");
  assert.match(actions.detail, /^Hold SYN1, .*Hold SYN18$/);
});

test("a partial portfolio capture breaks the line rather than plotting a false loss", async () => {
  feed([capture(20, 3000), capture(21, null), capture(22, 3200)]);
  await act(async () => root.render(<CapturedHoldingsPanel />));
  const path = container.querySelector(".recharts-line-curve")?.getAttribute("d") ?? "";
  assert.equal(path.match(/M/g)?.length, 2);
  assert.doesNotMatch(path, /L/);
  assert.equal(container.querySelectorAll("circle.recharts-line-dot").length, 2);
  assert.equal(container.querySelector("a")?.getAttribute("href"), "/api_proxy/risk/portfolio/packets/receipt-22");
});

test("hover scrubs closing dates through missing values and clicks keep the selected receipt", async () => {
  feed([{ ...capture(20, 3000), captured_at: "2025-06-15T22:00:00Z" }, capture(21, null), capture(22, 3200)]);
  await act(async () => root.render(<CapturedHoldingsPanel />));
  const plot = container.querySelector<SVGRectElement>("[data-chart-plot]")!;
  const width = Number(plot.getAttribute("width"));
  plot.getBoundingClientRect = () => new window.DOMRect(100, 0, width * 2, 256);
  plot.getBBox = () => new window.DOMRect(0, 0, width, 128);
  const hover = (clientX: number) => act(async () => {
    plot.dispatchEvent(new window.PointerEvent("pointermove", { bubbles: true, pointerType: "mouse", clientX }));
  });
  const headline = () => container.querySelector('div[aria-hidden="true"] > strong')?.parentElement?.textContent ?? "";
  const readout = () => container.querySelector('[aria-live="polite"]')!.textContent!;

  await hover(100 + width);
  assert.match(headline(), /Value unavailable.*May 21/);
  assert.match(readout(), /\$3,200.00/);
  await hover(140);
  assert.match(headline(), /\$3,000.00.*May 20/);
  await act(async () => plot.dispatchEvent(new MouseEvent("click", { bubbles: true, clientX: 140 })));
  await act(async () => plot.dispatchEvent(new window.PointerEvent("pointerout", { bubbles: true, pointerType: "mouse" })));
  assert.match(readout(), /May 20.*\$3,000.00.*Captured Jun 15/);
  assert.equal(container.querySelector("a")?.getAttribute("href"), "/api_proxy/risk/portfolio/packets/receipt-20");
});

test("the what-if applies a user selected shock and refuses an incomplete current basis", async () => {
  feed([capture(20, 3000)]);
  await act(async () => root.render(<CapturedHoldingsPanel view="scenario" />));
  const button = (name: string) => [...container.querySelectorAll("button")].find((item) => item.textContent === name)!;
  await click(button("+20%"));
  assert.match(container.textContent!, /Under this shock\$3,600.00/);
  assert.match(container.textContent!, /Change in holdings value: \+\$600.00/);
  feed([capture(20, 3000), capture(21, null)]);
  await click(button("Reload captures"));
  assert.match(container.textContent!, /latest capture covered 2 of 3 holdings/);
  assert.equal(container.querySelector('input[type="range"]'), null);
});

test("selecting a fill exposes its record without attaching equity to the fill time", async () => {
  await act(async () => root.render(<CapturedValueChart label="Paper equity" points={[
    { id: "start", at: "2025-05-20T18:00:00Z", value: 3000 },
    { id: "end", at: "2025-05-21T18:00:00Z", value: 3250 },
  ]} events={[
    { id: "fill", at: "2025-05-20T19:00:00Z", label: "Buy SYN-A", detail: "Test trade rationale", kind: "fill" },
  ]} />));
  assert.match(container.querySelector('[aria-live="polite"]')!.textContent!, /\$3,250.00/);
  await click(container.querySelector("button")!);
  const readout = container.querySelector('[aria-live="polite"]')!.textContent!;
  assert.match(readout, /Buy SYN-A.*Test trade rationale/);
  assert.doesNotMatch(readout, /\$/);
});

test("event filters update markers and timeline together without changing the value curve", async () => {
  await act(async () => root.render(<CapturedValueChart label="Holdings" points={[
    { id: "start", at: "2025-05-20T18:00:00Z", value: 3000 },
    { id: "end", at: "2025-05-21T18:00:00Z", value: 3200 },
  ]} events={[
    { id: "trade", at: "2025-05-20T19:00:00Z", label: "Buy SYN-A", kind: "ledger" },
    { id: "research", at: "2025-05-20T20:00:00Z", label: "SYN-A evidence", kind: "research" },
  ]} />));
  const path = container.querySelector(".recharts-line-curve")!.getAttribute("d");
  const checkbox = [...container.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')].find((input) => input.parentElement!.textContent!.includes("Research"))!;
  await act(async () => checkbox.click());
  assert.doesNotMatch(container.querySelector("ol")!.textContent!, /SYN-A evidence/);
  assert.match(container.querySelector("ol")!.textContent!, /Buy SYN-A/);
  assert.equal(container.querySelector(".recharts-line-curve")!.getAttribute("d"), path);
  await act(async () => checkbox.click());
  assert.match(container.querySelector("ol")!.textContent!, /SYN-A evidence/);
});

test("long nearby events share a stable hit area and stay reachable after selection", async () => {
  const longTitle = "Long specialist research headline ".repeat(12).trim();
  await act(async () => root.render(<CapturedValueChart label="Holdings" points={[
    { id: "start", at: "2025-05-20T18:00:00Z", value: 3000 },
    { id: "end", at: "2025-05-21T18:00:00Z", value: 3200 },
  ]} events={[
    { id: "first", at: "2025-05-20T19:01:00Z", label: longTitle, kind: "research" },
    { id: "second", at: "2025-05-20T19:04:00Z", label: "Alert on a nearby event", kind: "alert" },
  ]} />));
  const plot = container.querySelector<SVGRectElement>("[data-chart-plot]")!;
  const width = Number(plot.getAttribute("width"));
  const height = Number(plot.getAttribute("height"));
  const first = container.querySelector('[data-chart-event="first"]')!;
  const second = container.querySelector('[data-chart-event="second"]')!;
  const left = Number(plot.getAttribute("x"));
  const top = Number(plot.getAttribute("y"));
  plot.getBoundingClientRect = () => new window.DOMRect(left, top, width, height);
  plot.getBBox = () => new window.DOMRect(left, top, width, height);
  assert.equal(first.getAttribute("pointer-events"), "none");
  assert.equal(second.getAttribute("pointer-events"), "none");
  const horizontal = Number(first.getAttribute("cx"));
  const vertical = Number(first.getAttribute("cy")) - 3;
  const heading = () => container.querySelector('div[aria-hidden="true"] > strong')!;
  await act(async () => plot.dispatchEvent(new window.PointerEvent("pointermove", {
    bubbles: true, pointerType: "mouse", clientX: horizontal, clientY: vertical,
  })));
  assert.equal(heading().textContent, longTitle);
  assert.ok(heading().parentElement!.classList.contains("absolute"));
  assert.equal(Number(first.getAttribute("cx")), horizontal);
  await act(async () => plot.dispatchEvent(new MouseEvent("click", {
    bubbles: true, clientX: horizontal, clientY: vertical,
  })));
  assert.ok(container.querySelector('[aria-live="polite"]')!.textContent!.includes(longTitle));
  await click([...container.querySelectorAll("button")].find((button) => button.textContent === "Next event")!);
  assert.match(container.querySelector('[aria-live="polite"]')!.textContent!, /Alert on a nearby event/);
});

test("scrubbing a busy chart does not reformat the entire activity history", async () => {
  const format = Object.getOwnPropertyDescriptor(Intl.DateTimeFormat.prototype, "format")!;
  let formats = 0;
  Object.defineProperty(Intl.DateTimeFormat.prototype, "format", { ...format, get() {
    const original = format.get!.call(this);
    return (date: number) => { formats++; return original(date); };
  } });
  try {
    await act(async () => root.render(<CapturedValueChart label="Busy portfolio" points={[
      { id: "start", at: "2025-05-20T18:00:00Z", value: 3000 },
      { id: "end", at: "2025-05-21T18:00:00Z", value: 3200 },
    ]} events={Array.from({ length: 300 }, (_, i) => ({ id: `e${i}`,
      at: new Date(Date.UTC(2025, 4, 20, 18) + i * 60_000).toISOString(),
      label: `Synthetic event ${i}`, kind: "research" as const }))} />));
    const plot = container.querySelector<SVGRectElement>("[data-chart-plot]")!;
    const width = Number(plot.getAttribute("width"));
    plot.getBoundingClientRect = () => new window.DOMRect(0, 0, width, 256);
    plot.getBBox = () => new window.DOMRect(0, 0, width, 256);
    formats = 0;
    await act(async () => plot.dispatchEvent(new window.PointerEvent("pointermove", {
      bubbles: true, pointerType: "mouse", clientX: 1,
    })));
    assert.match(container.querySelector('div[aria-hidden="true"] > strong')!.textContent!, /3,000/);
    assert.equal(container.querySelectorAll("ol li").length, 300);
    assert.ok(formats < 20, `One hover formatted ${formats} dates for 300 unchanged events`);
  } finally {
    Object.defineProperty(Intl.DateTimeFormat.prototype, "format", format);
  }
});

test("an event-only timeline keeps its filters reachable when every type is hidden", async () => {
  await act(async () => root.render(<CapturedValueChart label="Activity" points={[]} events={[
    { id: "alert", at: "2025-05-20T19:00:00Z", label: "Synthetic alert", kind: "alert" },
  ]} />));
  await act(async () => container.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click());
  assert.match(container.textContent!, /No events match these filters/);
  assert.equal(container.querySelector('[aria-live="polite"]'), null);
  await act(async () => container.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click());
  assert.match(container.querySelector("ol")!.textContent!, /Synthetic alert/);
});

test("broker equity preserves a gap and requires a fresh preview before saving edited data", async () => {
  const calls: Array<{ path: string; method: string; body?: unknown }> = [];
  globalThis.fetch = async (input, options) => {
    const path = String(input);
    const method = options?.method ?? "GET";
    calls.push({ path, method, body: options?.body ? JSON.parse(String(options.body)) : undefined });
    const data = path.endsWith("/preview")
      ? { preview_token: "preview", reconciliation: { reasons: [], holdings_differences: [], ledger_cash: "700" } }
      : method === "POST"
        ? { id: "stored" }
        : {
          points: [
            { id: "opening", as_of: "2025-05-20T20:00:00Z", value: "1000", reasons: [] },
            { id: "missing", as_of: "2025-05-21T20:00:00Z", value: null, reasons: ["Missing statement cash."] },
          ],
          events: [
            { id: "deposit", at: "2025-05-21T16:00:00Z", action: "deposit", ticker: null, quantity: null, cash: "100", receipt_type: "transaction" },
          ],
          older_events_omitted: false,
        };
    return new Response(JSON.stringify(data), { status: 200, headers: { "Content-Type": "application/json" } });
  };

  const originalFormData = globalThis.FormData;
  globalThis.FormData = window.FormData;
  try {
    await act(async () => root.render(<BrokerEquityPanel />));
    assert.match(container.textContent!, /Value unavailable.*Missing statement cash/);
    const marker = [...container.querySelectorAll("button")].find((button) => button.textContent?.includes("Deposit"))!;
    await click(marker);
    const ledger = [...container.querySelectorAll("a")].find((anchor) => anchor.textContent === "Open ledger receipt");
    assert.equal(ledger?.getAttribute("href"), "/history/receipt/transaction/deposit");

    const form = container.querySelector("form")!;
    form.querySelector<HTMLInputElement>('[name="as_of"]')!.value = "2025-05-22T12:30:00";
    const equity = form.querySelector<HTMLInputElement>('[name="equity"]')!;
    equity.value = "1200";
    form.querySelector<HTMLInputElement>('[name="cash"]')!.value = "700";
    form.querySelector<HTMLTextAreaElement>('[name="holdings"]')!.value = "SYN-A 2";
    const compare = () => act(async () => form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
    const save = () => [...container.querySelectorAll("button")].find((button) => button.textContent === "Save statement receipt");
    await compare();
    assert.ok(save());

    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!.call(equity, "1300");
      equity.dispatchEvent(new Event("input", { bubbles: true }));
    });
    assert.equal(save(), undefined);
    assert.equal(calls.filter((call) => call.method === "POST").length, 1);
    await compare();
    await click(save()!);
    assert.deepEqual(calls.find((call) => call.method === "POST" && call.path.endsWith("/broker-equity"))?.body, {
      statement: {
        as_of: new Date("2025-05-22T12:30:00").toISOString(),
        equity: "1300", cash: "700", holdings_text: "SYN-A 2", cash_only: false,
      },
      preview_token: "preview",
    });
  } finally {
    globalThis.FormData = originalFormData;
  }
});

test("value axis uses round ticks that cover the data", async () => {
  const { niceAxis } = await import("../src/components/CapturedValueChart");
  const axis = niceAxis(4474, 10323);
  assert.deepEqual(axis.ticks, [4000, 6000, 8000, 10000, 12000]);
  assert.ok(axis.domain[0] <= 4474 && axis.domain[1] >= 10323);
  assert.deepEqual(niceAxis(99.2, 100.4).ticks, [99, 99.5, 100, 100.5]);
});

test("money put in steps to the latest amount at or before each chart time", async () => {
  const { stepReference } = await import("../src/components/CapturedValueChart");
  const times = [Date.parse("2026-11-01T00:00:00Z"), Date.parse("2026-11-03T00:00:00Z"), Date.parse("2026-11-05T00:00:00Z")];
  const reference = { label: "Money put in", points: [
    { at: "2026-11-04T00:00:00Z", value: 300 },
    { at: "2026-11-02T00:00:00Z", value: 100 },
  ] };
  assert.deepEqual(stepReference(times, reference), [null, 100, 300]);
  assert.deepEqual(stepReference(times, undefined), [null, null, null]);
});
