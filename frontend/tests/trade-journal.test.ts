import assert from "node:assert/strict";
import test from "node:test";

import type { JournalTrade } from "../src/lib/api";
import { edgeText, sinceText, tally } from "../src/lib/trade-journal";

function trade(overrides: Partial<JournalTrade>): JournalTrade {
  return {
    transaction_id: "t",
    executed_at: "2026-03-02T15:00:00Z",
    action: "buy",
    ticker: "SYN",
    quantity: 1,
    price: 10,
    why: null,
    stock_return: 0.32,
    index_return: 0.17,
    edge: 0.15,
    measured_from: "2026-03-01",
    measured_to: "2026-03-04",
    unavailable: null,
    ...overrides,
  };
}

test("a decision's gap with the index reads in points, ahead or behind", () => {
  assert.equal(edgeText(0.15), "15.0 pts ahead");
  assert.equal(edgeText(-0.1442), "14.4 pts behind");
  assert.equal(edgeText(0.0001), "even with the index");
  assert.equal(edgeText(null), "");
});

test("a sale is described from the sale, a buy from the buy", () => {
  assert.equal(sinceText(trade({}), "SPY"), "Since the buy: SYN +32.0%, SPY +17.0%.");
  assert.equal(
    sinceText(trade({ action: "sell", stock_return: 0.269, index_return: 0.125, edge: -0.144 }), "SPY"),
    "Since the sale: SYN +26.9%, SPY +12.5%.",
  );
  assert.equal(sinceText(trade({ stock_return: -0.5, index_return: -0.02, edge: -0.48 }), "SPY"), "Since the buy: SYN −50.0%, SPY −2.0%.");
});

test("an unmeasured trade says why", () => {
  assert.match(sinceText(trade({ edge: null, unavailable: "market_data_off" }), "SPY"), /market data is off/);
  assert.match(sinceText(trade({ edge: null, unavailable: "no_close_since_trade" }), "SPY"), /no market close since/);
  assert.match(sinceText(trade({ edge: null, unavailable: "no_price_history" }), "SPY"), /no price history/);
});

test("the tally counts only measured trades", () => {
  const trades = [trade({ edge: 0.1 }), trade({ edge: -0.1 }), trade({ action: "sell", edge: 0.2 }), trade({ edge: null })];
  assert.deepEqual(tally(trades), { measured: 3, ahead: 2 });
  assert.deepEqual(tally(trades, "buy"), { measured: 2, ahead: 1 });
  assert.deepEqual(tally(trades, "sell"), { measured: 1, ahead: 1 });
});
