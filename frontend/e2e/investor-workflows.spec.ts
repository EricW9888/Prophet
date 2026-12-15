import { devices, expect, test, type Page, type Request, type ViewportSize } from "@playwright/test";
import type { PortfolioHistory } from "../src/lib/api";

type FixtureResponse = (url: URL) => object | undefined;

async function useFixtureApi(page: Page, resolve: FixtureResponse, write?: (request: Request, url: URL) => object | undefined) {
  const mutations: string[] = [];
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== "http://127.0.0.1:3210") return route.abort();
    if (!url.pathname.startsWith("/api_proxy/")) return route.continue();
    if (request.method() !== "GET") {
      mutations.push(url.pathname);
      const response = write?.(request, url);
      return response ? route.fulfill({ json: response }) : route.fulfill({ status: 405 });
    }
    const response = resolve(url);
    return response === undefined ? route.fulfill({ status: 404 }) : route.fulfill({ json: response });
  });
  return mutations;
}

const start = "2026-01-08T21:00:00Z";
const end = "2026-01-09T21:00:00Z";
const longTitle = "An unusually long research headline for a tracked security with a detailed account of the underlying operating changes ".repeat(4).trim();
const nearbyTitle = "Follow-up alert";

test("Knowledge distinguishes the visible records from the stored inventory", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const root = { key: "entity:sample", id: "sample", node_type: "entity", label: "Example issuer", layer: "knowledge", is_root: true };
  const extra = { key: "fact:sample-fact", id: "sample-fact", node_type: "fact", label: "Example fact", layer: "knowledge", is_root: false };
  await useFixtureApi(page, url => {
    if (url.pathname === "/api_proxy/graph/holding-subjects") return [
      { position_id: "holding-position", entity_id: "holding-entity", ticker: "TEST", name: "A holding", has_profile: true },
    ];
    if (url.pathname === "/api_proxy/graph/stats") return {
      active_knowledge_nodes: 12345, raw_evidence: 30, source_items: 20,
      fundamental_metrics: 6, market_setup_signals: 4, total_edges: 200,
    };
    if (url.pathname === "/api_proxy/graph/workspace") return {
      root_key: root.key, depth: 2,
      nodes: url.searchParams.get("scope") === "expanded" ? [root, extra] : [root],
      edges: [],
    };
    if (url.pathname === "/api_proxy/graph/subjects") return {
      total: 2,
      kinds: [{ kind: "company", count: 1 }, { kind: "person", count: 1 }],
      items: [
        { node_type: "entity", node_id: "sample", label: "Example issuer", kind: "company", connections: 1234, last_connected_at: end },
        { node_type: "entity", node_id: "person", label: "Example person", kind: "person", connections: 0, last_connected_at: null },
      ],
    };
  });
  await page.goto("/graph");
  await expect(page.getByRole("button", { name: "List", exact: true })).toHaveAttribute("aria-pressed", "true");
  // The map's scope does not change the list, so it is offered only with the map.
  await expect(page.getByLabel("Overview scope")).toHaveCount(0);
  // The list covers every stored subject, with connections counted in full.
  await expect(page.getByText(/^2 subjects\./)).toBeVisible();
  await expect(page.getByRole("button", { name: /Example issuer.*Company · 1,234 connections/ })).toBeVisible();
  await expect(page.getByLabel("Kind")).toContainText("All subjects · 2");
  const inventory = page.getByText("12,345 active facts, claims, and events across Prophet");
  await expect(inventory).toBeVisible();
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.getByRole("button", { name: "Map", exact: true }).click();
  await expect(page.getByLabel("Overview scope")).toHaveValue("all");
  await expect(page.getByText("2 records on map")).toBeVisible();
  await page.getByLabel("Overview scope").selectOption("portfolio");
  await expect(page.getByText("1 record on map")).toBeVisible();
  await expect(inventory).toBeVisible();
});

test.describe("Using Feed on a phone", () => {
  const pixel = devices["Pixel 7"];
  test.use({ viewport: pixel.viewport, deviceScaleFactor: pixel.deviceScaleFactor, isMobile: true, hasTouch: true });

  test("opens broadly, narrows by holdings, and follows a record into Knowledge", async ({ page }) => {
    const recordId = "33333333-3333-4333-8333-333333333333";
    const heldId = "44444444-4444-4444-8444-444444444444";
    const report = {
      id: recordId, item_type: "event", text: "Synthetic market-wide release", temporal_status: "current",
      display_time_label: "published", display_time: end, created_at: end, signal_score: 0.7,
    };
    const holding = { ...report, id: heldId, text: "Synthetic holding disclosure" };
    const root = { key: `event:${recordId}`, id: recordId, node_type: "event", label: "Synthetic market-wide release", layer: "knowledge" };
    const mutations = await useFixtureApi(page, url => {
      if (url.pathname === "/api_proxy/timeline") {
        if (url.searchParams.get("view") === "history") return [];
        return url.searchParams.get("scope") === "holdings" ? [holding] : [report, holding];
      }
      if (url.pathname === "/api_proxy/timeline/knowledge-changes") return { changes: [] };
      if (url.pathname === `/api_proxy/graph/neighborhood/event/${recordId}`) {
        return { root_key: root.key, depth: 0, nodes: [root], edges: [] };
      }
      if (url.pathname === `/api_proxy/graph/nodes/event/${recordId}`) {
        return { ...root, body: "The exact event receipt", properties: {}, citations: [], connections: [] };
      }
    });
    await page.goto("/timeline");
    const filters = page.getByRole("region", { name: "Feed filters" });
    const scope = filters.getByLabel("Scope");
    await expect(scope).toHaveValue("all");
    await expect(filters.getByLabel("View")).toHaveValue("attention");
    await expect(page.getByText(report.text)).toBeVisible();

    await scope.selectOption("holdings");
    await expect(page.getByText(report.text)).toHaveCount(0);
    await expect(page.getByText(holding.text)).toBeVisible();
    await page.reload();
    await expect(scope).toHaveValue("holdings");
    await filters.getByLabel("View").selectOption("history");
    await expect(page.getByText("No records for your current holdings in this view.")).toBeVisible();
    await page.goBack();
    await expect(page.getByText(holding.text)).toBeVisible();

    await scope.selectOption("all");
    await filters.getByLabel("View").selectOption("all");
    await expect(page).toHaveURL(/\/timeline\?view=all$/);
    await page.getByRole("article").filter({ hasText: report.text }).getByRole("link", { name: "Open in Knowledge" }).click();
    await expect(page.getByRole("heading", { name: root.label })).toBeInViewport();
    await expect(page.getByText("The exact event receipt")).toBeVisible();
    await expect(page.getByRole("button", { name: "Record" })).toHaveAttribute("aria-pressed", "true");
    await page.goBack();
    await expect(scope).toHaveValue("all");
    await expect(page.getByText(report.text)).toBeVisible();
    expect(mutations).toEqual([]);
  });
});

test("a failed Feed refresh keeps the open records in place", async ({ page }) => {
  await page.clock.install();
  let feedAvailable = true;
  const text = "Synthetic policy change found in the feed";
  await useFixtureApi(page, url => {
    if (url.pathname === "/api_proxy/timeline" && feedAvailable) return [{
      id: "feed-record", item_type: "event", text, temporal_status: "current",
      display_time_label: "published", display_time: end, created_at: end, signal_score: 0.7,
    }];
    if (url.pathname === "/api_proxy/timeline/knowledge-changes") return { changes: [] };
  });
  await page.goto("/timeline");
  const record = page.getByRole("article").filter({ hasText: text });
  await expect(record).toBeVisible();
  const before = await record.boundingBox();
  feedAvailable = false;
  await page.clock.fastForward(15_001);
  await expect(page.getByText("Feed refresh failed. Showing the last loaded data.")).toBeVisible();
  expect((await record.boundingBox())?.y).toBe(before?.y);
  feedAvailable = true;
  await page.getByRole("button", { name: "Retry Feed", exact: true }).click();
  await expect(page.getByText("Feed refresh failed. Showing the last loaded data.")).toHaveCount(0);
});

test("publisher search finds earlier observations and opens the saved evidence in Chat", async ({ page }) => {
  const evidenceId = "22222222-2222-4222-8222-222222222222";
  const feed = {
    id: "synthetic-publisher", url: "https://example.test/feed", name: "Synthetic publisher",
    enabled: true, status: "ok", entry_count: 25, new_count: 0, last_checked_at: end, last_success_at: end,
  };
  const record = { id: evidenceId, title: "Earlier jobs release" };
  const mutations = await useFixtureApi(page, url => {
    if (url.pathname === `/api_proxy/sources/evidence/${evidenceId}`) return record;
    if (url.pathname === "/api_proxy/agent/conversations") return { conversations: [] };
    if (url.pathname === "/api_proxy/agent/turn-jobs") return { jobs: [] };
    if (url.pathname !== "/api_proxy/news-intake") return;
    const query = url.searchParams.get("query") ?? "";
    const current = url.searchParams.get("current_only") === "true";
    const items = query === "jobs" && !current ? [{
      id: "retained", title: "Earlier jobs release", url: "https://example.test/jobs",
      feed_url: feed.url, published_date: start, observed_at: end, fetched_at: end,
      evidence_id: evidenceId, outcome: "ingested_evidence",
      extraction_status: "pending", extracted_at: null,
      text_submitted_chars: 600, text_total_chars: 2400,
    }] : [];
    return {
      enabled: true, feeds: [feed], total: 25, pending_count: 0, oldest_pending_at: null,
      current_only: current, offset: 0, query, match_count: query ? items.length : null,
      poll_seconds: 300, fetch_batch_size: 10, lookback_hours: 72, items,
    };
  });
  await page.goto("/sources");
  await page.getByRole("button", { name: "News feeds", exact: true }).click();
  const search = page.getByRole("searchbox", { name: "Search publisher observations" });
  await search.fill("jobs");
  await search.press("Enter");
  await expect(page.getByText("1 match for “jobs”")).toBeVisible();
  const observation = page.getByRole("article").filter({ hasText: "Earlier jobs release" });
  await expect(observation.getByText(/Discovered.*Feed date/)).toBeVisible();
  await expect(observation.getByText(/Synthetic publisher.*More source text queued/)).toBeVisible();
  await expect(observation.getByText(/600 of 2,400 characters submitted/)).toBeVisible();
  await expect(observation.getByRole("link", { name: "Evidence receipt" })).toHaveAttribute("href", `/sources/evidence/${evidenceId}`);
  await search.fill("unrelated");
  await search.press("Enter");
  await expect(page.getByText("No publisher observations match your search.")).toBeVisible();
  await page.getByRole("button", { name: "Show current leads" }).click();
  await expect(page.getByText(/No current publisher leads/)).toBeVisible();
  await expect(search).toHaveValue("");
  await search.fill("jobs");
  await search.press("Enter");
  await observation.getByRole("link", { name: "Research draft" }).click();
  const pinned = page.getByLabel("Referenced evidence", { exact: true });
  await expect(pinned.getByRole("link")).toHaveText(record.title);
  await expect(pinned.getByRole("link")).toHaveAttribute("href", `/sources/evidence/${evidenceId}`);
  expect(mutations).toEqual([]);
});

test("Today keeps a story until relevance feedback is saved", async ({ page }) => {
  let permitSave = false;
  const title = "Synthetic development under review";
  await useFixtureApi(page, url => {
    if (url.pathname === "/api_proxy/briefing") return {
      stories: [{ key: "test-story", subjects: [], statements: [title] }],
    };
  }, (request, url) => {
    if (url.pathname !== "/api_proxy/briefing/feedback" || !permitSave) return;
    expect(request.postDataJSON()).toEqual({ key: "test-story", action: "dismissed" });
    return { ok: true };
  });
  await page.goto("/today");
  const story = page.getByRole("listitem").filter({ hasText: title });
  await story.getByRole("button", { name: "Not relevant" }).click();
  await expect(story.getByText("Could not save feedback. Try again.")).toBeVisible();
  permitSave = true;
  await story.getByRole("button", { name: "Not relevant" }).click();
  await expect(story).toHaveCount(0);
});

test("a failed Today refresh keeps the briefing and nearby content in place", async ({ page }) => {
  let feedAvailable = true;
  let rankingFailed = false;
  await page.clock.install();
  await useFixtureApi(page, (url) => {
    if (url.pathname === "/api_proxy/briefing" && feedAvailable) return {
      basis: "model", generated_at: end, refresh_state: rankingFailed ? "failed" : null, stories: [{
        key: "retained-story", title: "Dated licensing decision", subjects: [],
        statements: ["A synthetic licensing decision is available in the saved briefing."],
      }],
    };
    if (url.pathname === "/api_proxy/dashboard/summary") return { total_value: 100 };
    if (url.pathname === "/api_proxy/portfolio/overview") return { holdings: [] };
    if (url.pathname === "/api_proxy/review/queue/page") return { items: [], total: 0 };
    if (url.pathname === "/api_proxy/shadow/experiments") return [];
  });
  await page.goto("/today");
  const saved = page.getByText("A synthetic licensing decision is available in the saved briefing.");
  await expect(saved).toBeVisible();
  const before = await saved.boundingBox();
  feedAvailable = false;
  await page.clock.fastForward(60_001);
  await expect(page.getByText("Feed refresh failed. Showing the last loaded data.")).toBeVisible();
  expect(await saved.boundingBox()).toEqual(before);
  feedAvailable = true;
  rankingFailed = true;
  await page.getByRole("button", { name: "Retry Feed", exact: true }).click();
  await expect(page.getByText("Feed refresh failed. Showing the last loaded data.")).toHaveCount(0);
  await expect(page.getByText("Latest briefing refresh failed.")).toBeVisible();
  await expect(saved).toBeVisible();
});

test("tracking a story starts a watch and points to it", async ({ page }) => {
  const question = "Has the issuer confirmed when the license takes effect?";
  const tracked: unknown[] = [];
  const mutations = await useFixtureApi(page, (url) => {
    if (url.pathname === "/api_proxy/briefing") return {
      basis: "model", generated_at: end, stories: [{
        key: "evidence:track", title: "Licensing decision", subjects: ["Synthetic issuer"],
        subject_id: "33333333-3333-4333-8333-333333333333", subject_type: "entity",
        statements: ["A synthetic licensing decision was reported."], next_check: question,
      }],
    };
    if (url.pathname === "/api_proxy/dashboard/summary") return { total_value: 100 };
    if (url.pathname === "/api_proxy/portfolio/overview") return { holdings: [] };
    if (url.pathname === "/api_proxy/review/queue/page") return { items: [], total: 0 };
    if (url.pathname === "/api_proxy/shadow/experiments") return [];
  }, (request, url) => {
    if (url.pathname !== "/api_proxy/briefing/track") return;
    tracked.push(request.postDataJSON());
    return { watch_id: "watch-1", shown: 1, investigated: 0, tracked: 1, dismissed: 0, acted_share: 1 };
  });
  await page.goto("/today");
  const briefing = page.getByRole("region", { name: "What matters now" });
  await briefing.getByRole("button", { name: "Track" }).click();
  await expect(briefing.getByRole("link", { name: "Tracking · see watch" })).toHaveAttribute("href", "/chat?view=Watches");
  expect(tracked).toEqual([{ key: "evidence:track" }]);
  expect(mutations).toEqual(["/api_proxy/briefing/track"]);
});

test("an opened watch explains its recorded reason, follow-up and source", async ({ page }) => {
  const id = "11111111-1111-4111-8111-111111111111";
  const evidenceId = "22222222-2222-4222-8222-222222222222";
  await useFixtureApi(page, (url) => url.pathname === `/api_proxy/watcher/${id}` ? {
    id, ticker: "SYNTH", status: "triggered", condition_type: "news_sentiment",
    objective: "Check for a regulator decision.", trigger_detail: "The regulator issued the decision.",
    adjustment_plan: "Read the decision before revising the thesis.", triggered_at: end,
    trigger_evidence_id: evidenceId,
  } : undefined);
  await page.goto(`/watch/${id}`);
  await expect(page.getByRole("heading", { name: "SYNTH watch" })).toBeVisible();
  await expect(page.getByText("The regulator issued the decision.")).toBeVisible();
  await page.getByText("Saved response plan", { exact: true }).click();
  await expect(page.getByText("Read the decision before revising the thesis.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Open supporting evidence" })).toHaveAttribute("href", `/sources/evidence/${evidenceId}`);
});

test("an expired watch on a phone shows its origin, actual checks and follow-up", async ({ page }) => {
  const id = "11111111-1111-4111-8111-111111111111";
  const sessionId = "22222222-2222-4222-8222-222222222222";
  const evidenceId = "33333333-3333-4333-8333-333333333333";
  const olderId = "44444444-4444-4444-8444-444444444444";
  await page.setViewportSize({ width: 390, height: 844 });
  await useFixtureApi(page, (url) => {
    if (url.pathname === "/api_proxy/watcher/active") return [{
      id: olderId, ticker: "ACTIVE", status: "pending", condition_type: "reminder", objective: "Check the upcoming report.",
    }];
    if (url.pathname === "/api_proxy/watcher/finished") return {
      watches: [{ id, ticker: "SYNTH", status: "expired", objective: "Watch for an audited margin disclosure.", triggered_at: end }],
      next_offset: null,
    };
    if (url.pathname !== `/api_proxy/watcher/${id}`) return;
    const offset = Number(url.searchParams.get("offset") ?? "0");
    return {
      id, ticker: "SYNTH", status: "expired", condition_type: "earnings_release", source: "chat",
      objective: "Watch for an audited margin disclosure.",
      origin_session_id: sessionId, origin_question: "What establishes the company's baseline?",
      origin_evidence_count: 0,
      created_at: start, deadline: end, triggered_at: "2026-10-21T16:05:00Z",
      trigger_detail: `Deadline reached: ${end}`,
      latest_evidence_id: evidenceId, evidence_check_count: 2, evidence_check_offset: offset,
      evidence_check_has_more: offset === 0,
      evidence_checks: [{
        evidence_id: offset === 0 ? evidenceId : olderId,
        title: offset === 0 ? "Preliminary release" : "Issuer presentation",
        source_name: "Synthetic issuer", status: "no_match", evaluated_at: start,
        detail: "The document contains no audited margin figures.",
      }],
    };
  });
  await page.goto("/chat");
  await page.getByRole("button", { name: "Browse research" }).click();
  await page.getByRole("button", { name: "Watches", exact: true }).click();
  await expect(page.getByRole("link", { name: "ACTIVE watch" })).toHaveAttribute("href", `/watch/${olderId}`);
  await page.getByText("Finished watches", { exact: true }).click();
  await page.getByRole("link", { name: "SYNTH watch", exact: true }).click();
  await expect(page).toHaveURL(`/watch/${id}`);
  await expect(page.getByText("This watch stopped at its deadline.")).toBeVisible();
  await expect(page.getByText("Expiry recorded", { exact: true })).toBeVisible();
  await expect(page.getByText("The original analysis has no linked records in its saved evidence packet.")).toBeVisible();
  await expect(page.getByText("Deadline reached:", { exact: false })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Open originating Chat" })).toHaveAttribute("href", `/chat?session_id=${sessionId}`);
  await page.getByText("Originating analysis", { exact: true }).click();
  await expect(page.getByText("What establishes the company's baseline?")).toBeVisible();
  await expect(page.getByRole("link", { name: "Preliminary release" })).toHaveAttribute("href", `/sources/evidence/${evidenceId}`);
  await expect(page.getByText("Condition unconfirmed · Synthetic issuer", { exact: false })).toBeVisible();
  await expect(page.getByText("The document contains no audited margin figures.")).toBeVisible();
  await page.getByRole("button", { name: "Earlier checks" }).click();
  await expect(page.getByRole("link", { name: "Issuer presentation" })).toHaveAttribute("href", `/sources/evidence/${olderId}`);
  const chatHref = await page.getByRole("link", { name: "Investigate in Chat" }).getAttribute("href");
  const chat = new URL(chatHref!, "http://localhost");
  expect(chat.searchParams.get("evidence_id")).toBe(evidenceId);
  expect(chat.searchParams.get("q")).toContain("Watch for an audited margin disclosure.");
  expect(await page.locator("main").evaluate((main) => main.scrollWidth)).toBeLessThanOrEqual(390);
});

test("Ideas separates current buying power from the model's saved input", async ({ page }) => {
  await useFixtureApi(page, (url) => {
    if (url.pathname === "/api_proxy/dashboard/summary") return { buying_power: 85.75 };
    if (url.pathname === "/api_proxy/opportunities/candidates") return [{
      id: "idea", ticker: "SYNTH", status: "new", title: "Synthetic earnings idea",
      captured_at: start, expires_at: end, priority_score: 0.5,
      why_now: "A measurement changed.", investable_thesis: "Test whether the change persists.",
      portfolio_transmission: "Legacy model wording about account capacity.",
      expected_edge: "A timely new measurement.", falsification_tests: ["The measurement reverses."],
      assumptions: [], uncertainties: [], evidence_snapshot: [], evidence_refs: [], observations: [],
      buying_power_at_capture: 0,
    }];
    if (["/api_proxy/opportunities/universe", "/api_proxy/opportunities/runs"].includes(url.pathname)) return [];
  });
  await page.goto("/opportunities");
  await expect(page.getByRole("heading", { name: "Synthetic earnings idea" })).toBeVisible();
  await expect(page.getByText("$85.75", { exact: true })).toBeVisible();
  await expect(page.getByText("$0.00", { exact: true })).toBeVisible();
  await expect(page.getByText("Historical input · balance source unrecorded")).toBeVisible();
  await expect(page.getByText("Legacy model wording about account capacity.")).toHaveCount(0);
  await page.getByText("Model notes from capture").click();
  await expect(page.getByText("Legacy model wording about account capacity.")).toBeVisible();
});

const history: PortfolioHistory = {
  receipt_id: "calculation",
  computed_at: end,
  cache_hit: true,
  window_days: 30,
  points: [start, end].map((at, index) => ({ at, value: 1000 + index * 25, gain: index * 25,
    return_pct: index * 2.5, covered_positions: 1, total_positions: 1, unavailable_tickers: [], reasons: [] })),
  events: [
    { id: "research", at: "2026-01-09T08:00:00Z", kind: "research", label: longTitle, detail: "Research fixture", href: "/sources/evidence/research" },
    { id: "alert", at: "2026-01-09T11:00:00Z", kind: "alert", label: nearbyTitle, detail: null, href: "/monitor#alert" },
  ],
  events_truncated: false,
  reasons: [],
};

test("the portfolio chart opens a readable receipt for the selected close", async ({ page }) => {
  const receiptId = "12345678-1234-4234-8234-123456789011";
  const sample = { ...history, receipt_id: receiptId };
  const mutations = await useFixtureApi(page, url => {
    if (url.pathname === "/api_proxy/risk/portfolio/history") return sample;
    if (url.pathname === `/api_proxy/risk/portfolio/history/${receiptId}`) return { response: sample };
    if (url.pathname === "/api_proxy/portfolio/overview") return { holdings: [], watchlist: [], considering: [], build_series: [] };
    if (url.pathname === "/api_proxy/dashboard/summary") return { recent_transactions: [], holdings_count: 0, portfolio_data_review_total: 0 };
  });
  await page.goto("/");
  const chart = page.getByRole("region", { name: "Portfolio performance" });
  await chart.getByRole("slider").press("Home");
  await chart.getByRole("link", { name: "Open calculation receipt" }).click();
  await expect(page.getByRole("heading", { name: "Portfolio calculation receipt" })).toBeVisible();
  expect(new URL(page.url()).searchParams.get("at")).toBe(start);
  await expect(page.getByText("$1,000.00", { exact: true })).toBeVisible();
  await expect(page.getByText("1 of 1 holdings", { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "View saved calculation inputs (JSON)" }))
    .toHaveAttribute("href", `/api_proxy/risk/portfolio/history/${receiptId}`);
  expect(mutations).toEqual([]);
});

test("Risk and History link to the saved inputs as a readable receipt", async ({ page }) => {
  const receiptId = "12345678-1234-4234-8234-123456789012";
  const riskInputPath = `/api_proxy/risk/portfolio/packets/${receiptId}`;
  const mutations = await useFixtureApi(page, url => {
    if (url.pathname === "/api_proxy/risk/portfolio") return {
      assessment: { id: receiptId, result: { status: "insufficient_data", issues: [], excluded: [], limitations: [] } },
      checked_at: end, last_refresh_at: end, automation_enabled: true, market_data_enabled: true, delivery: [],
    };
    if (url.pathname === "/api_proxy/risk/portfolio/value-history") return [{
      assessment_id: receiptId, captured_at: end, price_session: "2026-01-09",
      value_usd: null, covered_positions: 1, total_positions: 2,
    }];
    if (url.pathname === riskInputPath && url.searchParams.get("include_result") === "true") return { packet: {
      cutoff: end,
      portfolio_captured_at: start,
      positions: [
        { security_id: "priced", ticker: "SYNTH", direction: "long", quantity: 4 },
        { security_id: "unpriced", ticker: "MISSING", quantity: 1 },
      ],
      snapshots: { SYNTH: { as_of: end, available_at: end, currency: "EUR", current_price: 12.25, daily_observations: [{ close: 12 }, { close: 12.25001 }] } },
    }, result: {
      covered_positions: 1, total_positions: 2, covered_value: 49, latest_session_date: "2026-01-09",
      excluded: [{ security_id: "unpriced", reason: "no completed available bars" }],
    } };
  });
  await page.goto("/risk");
  const risk = page.getByRole("region", { name: "Could a bad day exceed your loss budget?" });
  await risk.getByText("How this is worked out", { exact: true }).click();
  await risk.getByRole("link", { name: "Open risk capture receipt" }).click();
  await expect(page.getByRole("heading", { name: "Risk capture receipt" })).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: "SYNTH" })).toContainText("12.25001 EUR");
  await expect(page.getByRole("listitem").filter({ hasText: "MISSING" })).toContainText("Latest saved closeUnavailable");
  await expect(page.getByText("Excluded from the check · no completed available bars")).toBeVisible();
  await expect(page.getByText("1 of 2", { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "View saved risk inputs (JSON)" })).toHaveAttribute("href", riskInputPath);
  await expect(page.getByRole("link", { name: "Return to risk" })).toHaveAttribute("href", "/risk");

  await page.goto("/history");
  await page.getByRole("main").getByText("Broker statements and recorded valuation history", { exact: true }).click();
  await page.getByRole("link", { name: "Open capture receipt" }).click();
  await expect(page.getByRole("heading", { name: "Risk capture receipt" })).toBeVisible();
  await expect(page.getByRole("link", { name: "View saved risk inputs (JSON)" })).toHaveAttribute("href", riskInputPath);
  await expect(page.getByRole("link", { name: "Return to history" })).toHaveAttribute("href", "/history");
  expect(mutations).toEqual([]);
});

test("paper trial explains an unscorable session and opens the saved decision", async ({ page }) => {
  const observationId = "12345678-1234-4234-8234-123456789013";
  const trialPath = "/api_proxy/risk/portfolio/advisory-trial";
  const receiptPath = `${trialPath}/receipts/${observationId}`;
  const observation = {
    id: observationId,
    detected_at: end,
    evidence: null,
    decision: {
      session: "2026-01-08", status: "unavailable",
      reason: "Some holdings and the benchmark use different close dates for their latest return.",
      coverage: { covered_positions: 1, total_positions: 1 },
      return_window: { required_sessions: ["2026-01-07", "2026-01-08"], mismatches: [{ ticker: "TEST", observed_sessions: ["2026-01-06", "2026-01-08"] }] },
    },
    outcome: { status: "unavailable", reason: "Decision coverage was incomplete." },
  };
  const protocol = { duration_days: 30, benchmark_ticker: "SYNTH", weak_return_pct: -1 };
  const mutations = await useFixtureApi(page, url => {
    if (url.pathname === trialPath) return {
      protocol, trial: { phase: "settling", declaration: { collect_until: start, score_until: end, policy: protocol },
        observations: [observation], scored_sessions: 0, adverse_sessions: 0 },
    };
    if (url.pathname === receiptPath) return {
      receipt: { ...observation, market_packet: {
        cutoff: end, positions: [{ security_id: "observed", ticker: "TEST", quantity: 1 }], snapshots: {},
      } }, outcome: observation.outcome,
    };
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/shadow#early-warning-trial");
  const trial = page.getByRole("region", { name: "Early warning paper trial", exact: true });
  await expect(trial.getByText("1 captured · 0 scored · 1 unscorable")).toBeVisible();
  await trial.getByText("Why sessions could not be scored", { exact: true }).click();
  await expect(trial.getByText("1 · Decision coverage was incomplete.")).toBeVisible();
  await trial.getByRole("link", { name: "Open observation receipt", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Paper trial observation" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Decision unavailable" })).toBeVisible();
  await expect(page.getByText("TEST · 2026-01-06 and 2026-01-08", { exact: true })).toBeVisible();
  await expect(page.getByText("Unscorable · Decision coverage was incomplete.", { exact: true })).toBeVisible();
  await page.getByText("Inspect frozen holdings and prices", { exact: true }).click();
  await expect(page.getByRole("heading", { name: "TEST", exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "View saved observation (JSON)", exact: true })).toHaveAttribute("href", receiptPath);
  await page.getByRole("link", { name: "Return to paper trial", exact: true }).click();
  await expect(trial.getByRole("heading", { name: "Early warning paper trial" })).toBeVisible();
  expect(mutations).toEqual([]);
});

for (const viewport of [{ width: 390, height: 820 }, { width: 1280, height: 860 }] satisfies ViewportSize[]) {
  test(`timeline preview keeps its target stable at ${viewport.width}px`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await useFixtureApi(page, url => {
      if (url.pathname === "/api_proxy/risk/portfolio/history") return history;
      if (url.pathname === "/api_proxy/portfolio/overview") return { holdings: [], watchlist: [], considering: [], build_series: [] };
      if (url.pathname === "/api_proxy/dashboard/summary") return { recent_transactions: [], holdings_count: 0, portfolio_data_review_total: 0 };
    });
    await page.goto("/");
    const chart = page.getByRole("region", { name: "Portfolio performance" });
    // Research starts off this chart; its count stays beside its filter.
    await chart.getByRole("checkbox", { name: /Research/ }).check();
    const marker = chart.locator('[data-chart-event="research"]');
    const plot = chart.locator("[data-chart-plot]");
    await marker.scrollIntoViewIfNeeded();
    const before = (await marker.boundingBox())!;
    const plotBefore = await plot.boundingBox();
    const point = { x: before.x + before.width / 2, y: before.y + before.height / 2 };
    const hitTest = () => page.evaluate(({ x, y }) => document.elementFromPoint(x, y)?.hasAttribute("data-chart-plot"), point);
    expect(await hitTest()).toBe(true);
    await page.mouse.move(point.x, point.y);
    await expect(chart.locator('div[aria-hidden="true"]').getByText(longTitle, { exact: true })).toBeVisible();
    const after = (await marker.boundingBox())!;
    expect(after.x + after.width / 2).toBeCloseTo(point.x, 1);
    expect(after.y + after.height / 2).toBeCloseTo(point.y, 1);
    expect(await plot.boundingBox()).toEqual(plotBefore);
    expect(await hitTest()).toBe(true);
    await page.mouse.click(point.x, point.y);
    await expect(chart.getByRole("link", { name: "Open evidence" })).toHaveAttribute("href", history.events[0].href);
    await chart.getByRole("button", { name: "Next event" }).click();
    await expect(chart.getByRole("link", { name: "Open alert record" })).toHaveAttribute("href", history.events[1].href);
    await chart.getByRole("button", { name: "Previous event" }).click();
    await expect(chart.getByRole("link", { name: "Open evidence" })).toHaveAttribute("href", history.events[0].href);
    await chart.getByRole("searchbox", { name: "Filter timeline events" }).fill(nearbyTitle);
    await expect(chart.locator('[data-chart-event="research"]')).toHaveCount(0);
    await expect(chart.locator('[data-chart-event="alert"]')).toBeVisible();
  });
}

const incoming = "11111111-1111-4111-8111-111111111111";
const saved = "22222222-2222-4222-8222-222222222222";
const receipt = { evidence_id: incoming, title: "Incoming brokerage receipt", public_time: start, reason: "ambiguous_legacy_identity", candidate_count: 1, can_reconcile: true };
const domainCounts = { investment: 0, portfolio_data: 3 };

function reviewFixture(url: URL) {
  switch (url.pathname) {
    case "/api_proxy/dashboard/summary":
      return { portfolio_data_review_total: 3, portfolio_data_review_type_counts: { mailbox_identity: 2, position: 1 } };
    case "/api_proxy/briefing": return { stories: [] };
    case "/api_proxy/shadow/experiments": return [];
    case "/api_proxy/profiles": return [];
    case "/api_proxy/review/queue/page":
      if (url.searchParams.get("domain") === "investment") return { items: [], total: 0, counts: domainCounts };
      if (url.searchParams.get("exclude_item_type") === "mailbox_identity") return { total: 1, counts: domainCounts, type_counts: { position: 1 }, items: [{
        id: saved, item_id: saved, item_type: "position", item_label: "Synthetic holding", review_domain: "portfolio_data",
        trigger_reason: "A dated broker snapshot has a different share count.", next_action: "Compare a current statement with the ledger.",
        priority_score: 45, signal_tags: [], created_at: start,
      }] };
      break;
    case "/api_proxy/integrations/gmail/identity-reviews/page": return { items: [receipt], total: 2, limit: 25, offset: 0, query: "" };
    case "/api_proxy/integrations/gmail/identity-reviews/identical": return { count: 1 };
    case `/api_proxy/integrations/gmail/identity-reviews/${incoming}`:
      return { ...receipt, unavailable_candidate_count: 0, candidates: [{ ...receipt, evidence_id: saved, title: "Preserved brokerage receipt" }] };
  }
}

test("Today opens the email comparison and the holding check in Review", async ({ page }) => {
  const mutations = await useFixtureApi(page, reviewFixture);
  await page.goto("/today");
  await expect(page.getByRole("link", { name: "1 holding to check" })).toBeVisible();
  await page.getByRole("link", { name: "2 brokerage emails to compare" }).click();
  await expect(page.getByRole("heading", { name: "Brokerage emails to compare" })).toBeVisible();
  await expect(page.getByText("A dated broker snapshot has a different share count.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Review and link 1 exact copy" })).toBeVisible();
  await page.getByRole("button", { name: "Compare receipts" }).click();
  await expect(page.getByRole("link", { name: "Preserved brokerage receipt" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Confirm same receipt" })).toBeEnabled();
  await page.getByRole("link", { name: "Compare a broker statement" }).click();
  await expect(page.getByRole("textbox", { name: "Statement rows" })).toBeVisible();
  expect(mutations).toEqual([]);
});

test("Today hands off a saved source through the first question and follow-up", async ({ page }) => {
  const evidenceId = "11111111-1111-4111-8111-111111111111";
  const relatedId = "11111111-1111-4111-8111-111111111112";
  const scheduleId = "11111111-1111-4111-8111-111111111113";
  const sessionId = "22222222-2222-4222-8222-222222222222";
  const record = { id: evidenceId, title: "Synthetic licensing change from the regulator" };
  const selectedStatement = "The regulator revised the license timetable.";
  const relevance = "The revised license timetable determines when suppliers can begin shipping under the new rule.";
  const implication = "If the license takes effect later, the supplier may have to delay shipments.";
  const nextCheck = "When does the regulator expect the new license to take effect?";
  const posts: Array<{ message: string; evidence_id?: string; session_id?: string }> = [];
  const jobPath = "/api_proxy/agent/turn-jobs";
  const historyPath = "/api_proxy/agent/history";
  const job = (index: number) => ({
    job_id: `job-${index}`, created_at: start, updated_at: end, events: [],
    request_message: posts[index]?.message,
    request_evidence_id: posts[index]?.evidence_id,
    request_attachments: [],
    session_id: sessionId, resumable: true,
  });
  const reply = (index: number) => ({
    session_id: sessionId, subject_id: sessionId, subject_type: "entity",
    assistant_message: `Synthetic answer ${index + 1}`, responded_at: end,
    actions: [], evidence_reference: posts[index]?.evidence_id ? record : null,
    research_receipt: index === 1 ? {
      holdings_with_linked_evidence: [], candidate_sources: [],
      checks: [{ lane: "Follow-up research", query: "Synthetic schedule", status: "answer_improved", result_count: 1, evidence_id: evidenceId }],
    } : null,
  });
  const mutations = await useFixtureApi(page, (url) => {
    if (url.pathname === "/api_proxy/briefing") return {
      basis: "model", generated_at: end,
      stories: [{
        key: "test", title: "Licensing report", evidence_id: evidenceId, subjects: [],
        statements: ["An unrelated announcement leads the report.", selectedStatement],
        lead_statement: selectedStatement,
        lead_claim_kind: "reported_fact",
        decision_relevance: relevance,
        relevance_basis: { evidence_id: relatedId, statement: selectedStatement, source_name: "Second regulator" },
        why_it_matters: implication,
        impact_basis: {
          evidence_id: evidenceId, statement: selectedStatement, source_name: "Regulator",
          source_passage: "Shipments under the revised license may begin once the license takes effect.",
        },
        related_reporting: [{
          evidence_id: relatedId, title: "Coverage of the same licensing decision",
          statement: "The report repeats the revised schedule.",
        }],
        next_check: nextCheck,
        upcoming: {
          statement: "The issuer reports on January 12, 2026.",
          evidence_id: scheduleId, source_name: "Issuer calendar",
        },
      }],
    };
    if (url.pathname === `/api_proxy/sources/evidence/${evidenceId}`) return record;
    if (url.pathname === "/api_proxy/agent/conversations") return { conversations: [] };
    if (url.pathname === jobPath) return { jobs: [] };
    if (url.pathname.startsWith(`${jobPath}/job-`)) {
      const index = Number(url.pathname.split("job-")[1]);
      return { ...job(index), status: "completed", result: reply(index) };
    }
    if (url.pathname === historyPath) return {
      session_id: sessionId, subject_id: sessionId, subject_type: "entity",
      entries: posts.flatMap((post, index) => [
        { role: "user", content: post.message, created_at: start },
        { ...reply(index), role: "assistant", content: reply(index).assistant_message, created_at: end },
      ]),
    };
  }, (request, url) => {
    if (url.pathname !== jobPath) return;
    posts.push(request.postDataJSON());
    return { ...job(posts.length - 1), status: "running" };
  });
  await page.goto("/today");
  const briefing = page.getByRole("region", { name: "What matters now" });
  await expect(briefing.getByText(selectedStatement)).toBeVisible();
  await expect(briefing.getByText(relevance, { exact: false })).toBeVisible();
  await expect(briefing.getByRole("link", { name: "Evidence for relevance" })).toHaveAttribute("href", `/sources/evidence/${relatedId}`);
  await expect(briefing.getByText(implication, { exact: false })).toBeVisible();
  await expect(briefing.getByText(nextCheck)).toBeVisible();
  await expect(briefing.getByText("The issuer reports on January 12, 2026.")).toBeVisible();
  await expect(briefing.getByRole("link", { name: "Schedule source · Issuer calendar" })).toHaveAttribute("href", `/sources/evidence/${scheduleId}`);
  await expect(briefing.getByText("An unrelated announcement leads the report.")).toHaveCount(0);
  const related = briefing.getByRole("link", { name: "Coverage of the same licensing decision" });
  await expect(related).toBeHidden();
  await briefing.getByText("Evidence and related reporting", { exact: true }).click();
  await expect(related).toHaveAttribute("href", `/sources/evidence/${relatedId}`);
  await expect(briefing.getByText("Shipments under the revised license may begin once the license takes effect.")).toBeVisible();
  await briefing.getByRole("link", { name: "Investigate in Chat" }).click();
  const composer = page.getByPlaceholder("Tell Prophet what you think, what changed, or what to analyze next...");
  // The source is attached and the story's next check is offered, not typed.
  await expect(composer).toHaveValue("");
  const suggested = page.getByLabel("Suggested question", { exact: true });
  await expect(suggested).toContainText(nextCheck);
  await suggested.getByRole("button", { name: new RegExp(`Suggested: ${nextCheck.slice(0, 20)}`) }).click();
  await expect(composer).toHaveValue(nextCheck);
  await expect(suggested).toHaveCount(0);
  const draftPrompt = nextCheck;
  const pinned = page.getByLabel("Referenced evidence", { exact: true });
  await expect(pinned.getByRole("link")).toHaveAttribute("href", `/sources/evidence/${evidenceId}`);
  expect(mutations).toEqual([]);
  const send = page.getByRole("button", { name: "Send message" });
  await send.click();
  await expect(page.getByText("Synthetic answer 1", { exact: true })).toBeVisible();
  await page.goto(`/chat?session_id=${sessionId}`);
  await expect(pinned.getByRole("link")).toHaveText(record.title);
  await composer.fill("Who is affected?");
  await send.click();
  await expect(page.getByText("Synthetic answer 2", { exact: true })).toBeVisible();
  await page.getByText("Evidence coverage", { exact: true }).click();
  await expect(page.getByText("Answer improved", { exact: false })).toBeVisible();
  await expect(page.getByRole("link", { name: "Capture receipt" })).toHaveAttribute("href", `/sources/evidence/${evidenceId}`);
  expect(posts.map(post => [post.message, post.evidence_id])).toEqual([
    [draftPrompt, evidenceId],
    ["Who is affected?", evidenceId],
  ]);
  expect(posts[1].session_id).toBe(sessionId);
  await page.goto("/chat?evidence_id=33333333-3333-4333-8333-333333333333&q=Why");
  await expect(pinned).toContainText("This evidence record is no longer available.");
  await expect(send).toBeDisabled();
  await pinned.getByRole("button", { name: "Remove", exact: true }).click();
  await expect(send).toBeDisabled();
  await page.getByLabel("Suggested question", { exact: true }).getByRole("button", { name: /Suggested: Why/ }).click();
  await expect(composer).toHaveValue("Why");
  await expect(send).toBeEnabled();
});

test("a claim Prophet is checking stays off Today and opens with its full text and source receipt in Review", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const itemId = "33333333-3333-4333-8333-333333333333";
  const evidenceId = "44444444-4444-4444-8444-444444444444";
  const statement = "The supplier expects shipments to resume in April if the licensing authority approves its application.";
  const sourceText = "Shipments could resume in April, contingent on approval.";
  const summary = "The supplier will resume shipments in April.";
  const indexUrl = "https://www.sec.gov/Archives/edgar/data/123/000000012326000456/0000000123-26-000456-index.htm";
  const filingUrl = "https://www.sec.gov/Archives/edgar/data/123/000000012326000456/current.htm";
  const item = {
    id: itemId, item_id: itemId, item_type: "source_claim_record", review_domain: "investment",
    item_label: "Synthetic publisher: The supplier expects shipments…",
    evidence_id: evidenceId, source_claim: { statement, source_name: "Synthetic publisher", claim_time: start },
    why_now_summary: "The deadline has passed.", next_action: "Check what happened.", signal_tags: [], priority_score: 89,
  };
  const mutations = await useFixtureApi(page, url => {
    // Prophet's scheduled assessment settles source claims: not the owner's decision.
    if (url.pathname === "/api_proxy/review/queue/page") return url.searchParams.get("acted_on_by") === "owner"
      ? { items: [], total: 0, counts: { investment: 0, portfolio_data: 0 }, prophets_work: 1 }
      : { items: [{ ...item, acted_on_by: "prophet" }], total: 1, counts: { investment: 1, portfolio_data: 0 } };
    if (url.pathname === `/api_proxy/review/queue/${itemId}`) return item;
    if (url.pathname === `/api_proxy/sources/evidence/${evidenceId}`) return {
      id: evidenceId, title: "Synthetic source", source_name: "Synthetic publisher",
      metadata: {}, source_item_excerpt: sourceText, source_item_summary: summary,
      url: indexUrl, primary_filing_url: filingUrl,
    };
  });
  await page.goto("/today");
  await expect(page.getByRole("heading", { name: "Waiting for you" })).toBeVisible();
  await expect(page.getByText("No investment decisions pending")).toBeVisible();
  await expect(page.getByRole("link", { name: "Review claim" })).toHaveCount(0);
  await page.goto(`/verification?item_id=${itemId}`);
  const concern = page.getByRole("region", { name: "Linked concern" });
  await expect(concern.getByRole("region", { name: "Claim to assess" })).toContainText(statement);
  await expect(concern.getByRole("link", { name: "Open source receipt" })).toHaveAttribute("href", `/sources/evidence/${evidenceId}`);
  await expect(concern.getByRole("group", { name: "Record how this claim turned out" })).toBeVisible();
  await concern.getByRole("link", { name: "Open source receipt" }).click();
  await expect(page.getByRole("heading", { name: "Source excerpt" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Read primary filing" })).toHaveAttribute("href", filingUrl);
  await expect(page.getByRole("link", { name: "Filing index" })).toHaveAttribute("href", indexUrl);
  await expect(page.getByText(sourceText, { exact: true })).toBeVisible();
  await expect(page.getByText(summary, { exact: true })).not.toBeVisible();
  await page.getByText("Prophet’s stored summary", { exact: true }).click();
  await expect(page.getByText(summary, { exact: true })).toBeVisible();
  expect(mutations).toEqual([]);
});

for (const width of [390, 1280]) test(`a Review concern stays attached when Chat opens, sends, and reopens at ${width}px`, async ({ page }) => {
  await page.setViewportSize({ width, height: 900 });
  const itemId = "44444444-4444-4444-8444-444444444444";
  const sessionId = "55555555-5555-4555-8555-555555555555";
  const reference = { id: itemId, title: "Synthetic supplier renewal", summary: "Renewal terms differ across two saved reports.", next_action: "Read the dated agreement." };
  const item = {
    id: itemId, item_id: sessionId, subject_id: sessionId, subject_type: "entity",
    item_type: "entity", review_domain: "investment", item_label: reference.title,
    why_now_summary: reference.summary, next_action: reference.next_action, signal_tags: [], priority_score: 91,
  };
  const posts: Array<{ message: string; review_item_id?: string; session_id?: string }> = [];
  const jobPath = "/api_proxy/agent/turn-jobs";
  let queued = true;
  const answer = {
    session_id: sessionId, subject_id: sessionId, subject_type: "entity",
    assistant_message: "The two reports give different renewal dates.", responded_at: end,
    actions: [], review_reference: reference,
  };
  const job = {
    job_id: "review-job", request_review_reference: reference,
    created_at: start, updated_at: end, events: [], request_attachments: [],
    session_id: sessionId, resumable: true,
  };
  const mutations = await useFixtureApi(page, (url) => {
    if (url.pathname === "/api_proxy/review/queue/page") return { items: [], total: 0, counts: { investment: 1, portfolio_data: 0 } };
    if (url.pathname === `/api_proxy/review/queue/${itemId}` && queued) return item;
    if (url.pathname === "/api_proxy/agent/references" && url.searchParams.get("review_item_id") === itemId && queued) return reference;
    if (["/api_proxy/profiles", "/api_proxy/integrations/gmail/identity-reviews/identical"].includes(url.pathname)) return [];
    if (url.pathname === "/api_proxy/agent/conversations") return { conversations: [] };
    if (url.pathname === jobPath) return { jobs: [] };
    if (url.pathname === `${jobPath}/${job.job_id}`) return { ...job, request_message: posts.at(-1)?.message, status: "completed", result: answer };
    if (url.pathname === "/api_proxy/agent/history") return {
      session_id: sessionId, subject_id: sessionId, subject_type: "entity",
      entries: posts.flatMap(post => [
        { role: "user", content: post.message, created_at: start },
        { ...answer, role: "assistant", content: answer.assistant_message, created_at: end },
      ]),
    };
  }, (request, url) => {
    if (url.pathname !== jobPath) return;
    posts.push(request.postDataJSON());
    return { ...job, request_message: posts.at(-1)?.message, status: "running" };
  });

  const reviewPath = `/verification?item_id=${itemId}`;
  await page.goto(reviewPath);
  const concern = page.getByRole("region", { name: "Linked concern" });
  await expect(concern).toContainText(reference.next_action);
  await concern.getByRole("link", { name: "Investigate this concern" }).click();
  await expect(page).toHaveURL(`/chat?review_item_id=${itemId}`);
  const composer = page.getByPlaceholder("Tell Prophet what you think, what changed, or what to analyze next...");
  await expect(composer).toHaveValue("");
  await expect(page.getByLabel("Suggested question", { exact: true })).toHaveCount(0);
  const pinned = page.getByLabel("Referenced review concern", { exact: true });
  await expect(pinned.getByRole("link")).toHaveAttribute("href", reviewPath);
  await pinned.getByText("Why it was raised").click();
  await expect(pinned.getByText(reference.summary)).toBeVisible();
  expect(mutations).toEqual([]);

  await composer.fill("What would settle this?");
  await page.getByRole("button", { name: "Send message" }).click();
  await expect(page.getByText(answer.assistant_message)).toBeVisible();
  expect(posts[0]).toMatchObject({ message: "What would settle this?", review_item_id: itemId });
  queued = false;
  await page.goto(`/chat?session_id=${sessionId}`);
  await expect(pinned.getByRole("link")).toHaveText(`Review concern · ${reference.title}`);

  await page.goto(`/chat?review_item_id=${itemId}`);
  await expect(pinned.getByRole("alert")).toBeVisible();
  const send = page.getByRole("button", { name: "Send message" });
  await expect(send).toBeDisabled();
  await pinned.getByRole("button", { name: "Remove concern" }).click();
  await expect(composer).toHaveValue("");
  await expect(pinned).toHaveCount(0);
});

test("archive and restore a saved chat without closing it or losing its history", async ({ page }) => {
  const sessionId = "22222222-2222-4222-8222-222222222222";
  const conversation = { session_id: sessionId, title: "Saved investigation", updated_at: end, archived: false };
  const path = `/api_proxy/agent/conversations/${sessionId}`;
  const mutations = await useFixtureApi(page, url => {
    if (url.pathname === "/api_proxy/agent/conversations") return { conversations: [conversation] };
    if (url.pathname === "/api_proxy/agent/turn-jobs") return { jobs: [] };
    if (url.pathname === "/api_proxy/agent/history") return {
      session_id: sessionId, subject_type: "portfolio",
      entries: [
        { role: "user", content: "What changed?", created_at: start },
        { role: "assistant", content: "Saved research answer.", created_at: end },
      ],
    };
  }, (request, url) => {
    if (url.pathname !== path || request.method() !== "PATCH") return;
    conversation.archived = request.postDataJSON().archived;
    return conversation;
  });
  await page.goto(`/chat?session_id=${sessionId}`);
  const answer = page.getByText("Saved research answer.", { exact: true });
  await expect(answer).toBeVisible();
  await page.getByRole("button", { name: "Hide sidebar" }).click();
  await page.getByRole("button", { name: "Archive chat", exact: true }).click();
  await expect(page.getByRole("button", { name: "Restore chat", exact: true })).toBeEnabled();
  await expect(answer).toBeVisible();
  await page.reload();
  await expect(page.getByRole("button", { name: "Restore chat", exact: true })).toBeEnabled();
  await page.getByRole("button", { name: "Show sidebar" }).click();
  await page.getByText("Archived (1)", { exact: true }).click();
  const actions = page.getByRole("button", { name: "Actions for Saved investigation" });
  await actions.focus();
  await page.keyboard.press("Enter");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: "Rename", exact: true })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(actions).toBeFocused();
  await actions.click();
  await page.getByRole("button", { name: "Restore", exact: true }).click();
  await expect(page.getByRole("button", { name: "Archive chat", exact: true })).toBeEnabled();
  await expect(page.getByText("Archived (1)", { exact: true })).toHaveCount(0);
  await expect(answer).toBeVisible();
  expect(mutations).toEqual([path, path]);
});

test("Simulate opens active and finished work without mutating saved runs", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 820 });
  await page.clock.install();
  const id = "11111111-1111-4111-8111-111111111111";
  const listPath = "/api_proxy/shadow/experiments";
  const path = `${listPath}/${id}`;
  const finished = {
    id, name: "Synthetic finished paper run", policy_description: "Compare paper choices",
    start_point: start, end_point: end, created_at: start, completed_at: end,
    execution_mode: "autonomous", initiated_by: "automation", run_status: "completed", lifecycle_state: "completed",
    archived_at: end,
    snapshot_summary: { holding_count: 2 }, run_details: {},
    result: { shadow_return: 0.025, actual_return: 0.012, alpha: 0.013 },
    report: { policy_assessment: "The paper policy captured the move with lower exposure." },
    actions: [], orders: [], fills: [], account_events: [], paper_positions: [],
  };
  const active = {
    ...finished, id: "22222222-2222-4222-8222-222222222222", initiated_by: "user", archived_at: null,
    name: "Synthetic active paper run", run_status: "running", lifecycle_state: "waiting", result: null,
    run_details: { latest_checkpoint: { step_index: 1, plan_source: "fallback", plan_issue: "timeout", hold_decisions: 1, no_orders_submitted: true, paper_fills: 0 }, run_log: [{step_index: 1, ticker: "SYNTH", action: "hold", order_status: "not_submitted", rationale: "Missing validated quote."}] },
  };
  const failed = {...finished, id: "33333333-3333-4333-8333-333333333333", name: "Synthetic failed paper run", run_status: "failed", lifecycle_state: "failed", initiated_by: "user", archived_at: null, result: null};
  let runFinished = false;
  const mutations = await useFixtureApi(page, url => {
    if (url.pathname === path) return finished;
    const current = runFinished ? { ...active, run_status: "completed", lifecycle_state: "completed" } : active;
    if (url.pathname === `${listPath}/${active.id}`) return current;
    if (url.pathname === listPath) return [finished, { ...current, run_details: { latest_checkpoint: current.run_details.latest_checkpoint } }, failed];
  });
  await page.goto("/shadow");
  await expect(page.getByRole("link", { name: active.name })).toBeVisible();
  await expect(page.getByRole("link", { name: finished.name })).toHaveCount(0);
  await page.getByRole("link", { name: active.name }).click();
  await expect(page.getByText("Missing validated quote.", { exact: true }).filter({ visible: true })).toBeVisible();
  await expect(page.getByText(/The model ran out of time at this check, so no decision was made and nothing was traded/).filter({ visible: true }).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Refresh status" })).toHaveCount(0);
  await page.getByRole("link", { name: /Finished runs/ }).click();
  await expect(page.getByRole("link", { name: finished.name })).toBeVisible();
  await expect(page.getByRole("link", { name: failed.name })).toBeVisible();
  await page.getByRole("searchbox", { name: "Find a finished run" }).fill("finished paper");
  await expect(page.getByRole("link", { name: failed.name })).toHaveCount(0);
  await page.getByRole("link", { name: finished.name }).click();
  await expect(page.getByRole("heading", { name: finished.name })).toBeFocused();
  await expect(page.getByText("The paper policy captured the move with lower exposure.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Run this test again" })).toBeVisible();
  await page.getByText("Paper equity and timeline", { exact: true }).click();
  await expect(page.getByRole("heading", { name: "Paper equity" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.goBack();
  await expect(page.getByRole("searchbox", { name: "Find a finished run" })).toHaveValue("finished paper");
  await page.goto("/today");
  await expect(page.getByRole("link", { name: active.name })).toBeVisible();
  await expect(page.getByRole("link", { name: failed.name })).toHaveCount(0);
  await page.goto(`/shadow#experiment-${id}`);
  await expect(page.getByRole("heading", { name: finished.name })).toBeVisible();
  await page.getByRole("link", { name: /Active runs/ }).click();
  await expect(page.getByRole("link", { name: active.name })).toBeVisible();
  runFinished = true;
  await page.clock.fastForward(15001);
  await expect(page.getByRole("link", { name: active.name })).toHaveCount(0);
  await page.getByRole("link", { name: /Finished runs/ }).click();
  await page.getByRole("searchbox", { name: "Find a finished run" }).clear();
  await expect(page.getByRole("link", { name: active.name })).toBeVisible();
  expect(mutations).toEqual([]);
});

test("New simulation explains both modes and opens a new manual order ticket", async ({ page }) => {
  const id = "11111111-1111-4111-8111-111111111111";
  const path = "/api_proxy/shadow/experiments";
  let account: object | undefined;
  const mutations = await useFixtureApi(page, url => {
    if (url.pathname === path) return account ? [account] : [];
    if (url.pathname === `${path}/${id}`) return account;
    if (url.pathname === "/api_proxy/shadow/families") return [];
  }, (request, url) => {
    if (url.pathname !== path || request.method() !== "POST") return;
    expect(request.postDataJSON()).toMatchObject({ name: "Synthetic practice account", account_basis: "cash_only", auto_run: false, starting_cash: 450 });
    account = {
      id, name: "Synthetic practice account", execution_mode: "manual", initiated_by: "user", run_status: "manual", lifecycle_state: "manual",
      start_point: start, end_point: end, created_at: start, snapshot_summary: {}, run_details: {},
      actions: [], orders: [], fills: [], account_events: [], paper_positions: [],
    };
    return account;
  });
  await page.goto("/shadow");
  await page.getByRole("link", { name: "New simulation" }).click();
  await expect(page.getByRole("radio", { name: /Prophet tests a policy/ })).toBeChecked();
  await expect(page.getByRole("textbox", { name: "What should Prophet do during this test?" })).toBeVisible();
  await page.getByRole("radio", { name: /I place paper orders/ }).check();
  await page.getByRole("textbox", { name: "Account name" }).fill("Synthetic practice account");
  await page.getByRole("combobox", { name: "Starting portfolio" }).selectOption("cash_only");
  await page.getByRole("spinbutton", { name: "Starting paper cash" }).fill("450");
  await page.getByRole("button", { name: "Open paper account" }).click();
  await expect(page.getByRole("heading", { name: "Synthetic practice account" })).toBeFocused();
  await expect(page.getByRole("button", { name: "Submit paper order" })).toBeVisible();
  expect(mutations).toEqual([path]);
});

test("Automation status owns the manual job control and displays its result", async ({ page }) => {
  const job = { name: "shadow_refresh", enabled: true, last_status: "idle", interval_seconds: 300 };
  const path = "/api_proxy/automation/run/shadow_refresh";
  const reads: string[] = [];
  const mutations = await useFixtureApi(page, url => {
    reads.push(url.pathname);
    if (url.pathname === "/api_proxy/automation/status") return { automation_enabled: true, jobs: [job] };
    if (url.pathname === "/api_proxy/integrations/settings") return { llm: {}, gmail: {}, plaid: {}, research: {} };
    if (url.pathname === "/api_proxy/setup/status") return { steps: [], completion_ratio: 1 };
  }, (request, url) => request.method() === "POST" && url.pathname === path
    ? { automation_enabled: true, jobs: [{ ...job, last_status: "completed", detail: "Fixture checkpoint recorded." }] } : undefined);
  await page.goto("/settings?tab=status");
  await expect(page.getByRole("heading", { name: "Background jobs", exact: true })).toBeVisible();
  await expect(page.getByText("All 1 background job is working normally.")).toBeVisible();
  await page.getByText("All background jobs (1)").click();
  await page.getByRole("button", { name: "Run Paper trading runs now" }).click();
  await expect(page.getByText("Fixture checkpoint recorded.")).toBeVisible();
  expect(mutations).toEqual([path]);
  expect(reads).not.toContain("/api_proxy/risk/summary");
  expect(reads).not.toContain("/api_proxy/portfolio/overview");
});

test("Sources can open and clear a flag past the first screenful", async ({ page }) => {
  const evidence = Array.from({ length: 9 }, (_, index) => ({
    evidence_id: `11111111-1111-4111-8111-11111111111${index}`,
    title: `Flagged source ${index + 1}`, source_name: "Example publisher",
    source_type: "web", source_item_type: "news", rating: "not_useful", created_at: start,
  }));
  const evidenceId = evidence[8].evidence_id;
  const path = `/api_proxy/sources/feedback/${evidenceId}`;
  const mutations = await useFixtureApi(page, url => {
    if (url.pathname === "/api_proxy/sources/feedback") return evidence;
    if (["/api_proxy/sources/recent-evidence", "/api_proxy/sources/notes"].includes(url.pathname)) return [];
  }, (request, url) => {
    if (request.method() !== "DELETE" || url.pathname !== path) return;
    evidence.pop();
    return {};
  });
  await page.goto("/sources");
  await page.getByRole("button", { name: "Feedback", exact: true }).click();
  await page.getByRole("button", { name: "Show 1 more", exact: true }).click();
  const record = page.getByRole("link", { name: "Flagged source 9" });
  await expect(record).toHaveAttribute("href", `/sources/evidence/${evidenceId}`);
  await page.getByRole("button", { name: "Clear flag for Flagged source 9" }).click();
  await expect(record).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Flagged source 8" })).toBeVisible();
  expect(mutations).toEqual([path]);
});

test("Review offers a challenge only when it has a usable target", async ({ page }) => {
  let accepted = false;
  const mutations = await useFixtureApi(page, url => {
    if (url.pathname === "/api_proxy/profiles" && accepted && url.searchParams.get("accepted_only") === "true") {
      return [{ id: saved, subject_id: incoming, subject_type: "entity", subject_name: "Example company", current_stance: "neutral" }];
    }
    return reviewFixture(url);
  });
  await page.goto("/verification");
  // Investment is empty, but portfolio records still wait: say so, never "nothing".
  await expect(page.getByText("No investment decisions pending")).toBeVisible();
  await expect(page.getByRole("link", { name: "Open Portfolio data" })).toHaveAttribute("href", "/verification?domain=portfolio_data");
  await expect(page.getByRole("button", { name: "Challenge a view" })).toHaveCount(0);
  accepted = true;
  await page.reload();
  await page.getByRole("button", { name: "Challenge a view" }).click();
  await expect(page.getByLabel("Subject", { exact: true })).toBeFocused();
  await expect(page.getByRole("button", { name: "Run verification" })).toBeDisabled();
  await page.getByLabel("Subject", { exact: true }).selectOption(saved);
  await expect(page.getByRole("button", { name: "Run verification" })).toBeEnabled();
  expect(mutations).toEqual([]);
});

test("Activity shows research results and their receipts without promoting raw prompts", async ({ page }) => {
  const receiptId = "12345678-1234-4234-8234-123456789022";
  const secondReceiptId = "12345678-1234-4234-8234-123456789023";
  const prompt = "Synthetic internal prompt with task instructions for the research agent.";
  const title = "Synthetic supplier disclosure";
  const requests: string[] = [];
  const event = {
    timestamp: end, source: "research", action_type: "external_research", status: "ok",
    summary: prompt, subject_name: null,
    metadata: { query: prompt, title: prompt, page_title: title, evidence_id: receiptId, outcome: "knowledge_promoted", trigger: "chat_auto_research_gap" },
  };
  const mutations = await useFixtureApi(page, url => {
    requests.push(url.pathname);
    if (url.pathname === "/api_proxy/automation/provider-health") return { state: "healthy", caller_timeout_count: 2 };
    if (url.pathname === "/api_proxy/automation/model-calls") return { hours: 24, models: [], recent: [] };
    if (url.pathname === "/api_proxy/dashboard/summary") return { recent_research_actions: [{ summary: prompt }] };
    if (url.pathname === "/api_proxy/activity/agent") return [
      { ...event, id: "fake-log-entry-1" },
      { ...event, id: "fake-log-entry-2", metadata: { ...event.metadata, evidence_id: secondReceiptId } },
    ];
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/activity?view=model-work");
  await expect(page.getByText("Connection diagnostics", { exact: true })).toBeVisible();
  expect(requests).not.toContain("/api_proxy/dashboard/summary");
  await page.getByRole("link", { name: "Work log", exact: true }).click();
  const work = page.getByRole("region", { name: "Work log" });
  await expect(work.getByText("Knowledge added", { exact: true })).toHaveCount(2);
  await expect(work.getByText(title, { exact: true })).toHaveCount(2);
  expect(await work.getByRole("link", { name: "Open evidence", exact: true }).evaluateAll(
    (links) => links.map((link) => link.getAttribute("href")),
  )).toEqual([`/sources/evidence/${receiptId}`, `/sources/evidence/${secondReceiptId}`]);
  await expect(work.getByText(prompt, { exact: true }).filter({ visible: true })).toHaveCount(0);
  await work.getByText(title, { exact: true }).first().click();
  await expect(work.getByText(/ran because a Chat question needed more evidence/).filter({ visible: true }).first()).toBeVisible();
  await expect(work.getByText("Prophet added information from the saved source to Knowledge.", { exact: true }).filter({ visible: true }).first()).toBeVisible();
  await work.getByText("Technical details", { exact: true }).filter({ visible: true }).first().click();
  await expect(work.getByText(prompt, { exact: true }).filter({ visible: true })).toHaveCount(1);
  expect(mutations).toEqual([]);
});

test("Activity keeps separate published briefings even when their counts agree", async ({ page }) => {
  const firstId = "12345678-1234-4234-8234-123456789014";
  const secondId = "12345678-1234-4234-8234-123456789015";
  const run = { timestamp: end, source: "automation", action_type: "briefing_refresh",
    status: "ok", summary: "Ranked one story for What matters now." };
  const mutations = await useFixtureApi(page, url => {
    if (url.pathname === "/api_proxy/activity/agent") {
      return [[firstId, "Synthetic policy release"], [secondId, "Synthetic supplier release"]].map(([id, title]) => ({
        ...run, id,
        metadata: { briefing_publication: { generated_at: end, stories: [{ evidence_id: id, title, statement: `${title} changed the outlook.` }] } },
      }));
    }
  });
  await page.goto("/activity");
  const work = page.getByRole("region", { name: "Work log" });
  const briefings = work.getByText("What matters now", { exact: true });
  await expect(briefings).toHaveCount(2);
  await briefings.nth(0).click();
  await briefings.nth(1).click();
  await expect(work.getByRole("link", { name: "Synthetic policy release" })).toHaveAttribute("href", `/sources/evidence/${firstId}`);
  await expect(work.getByRole("link", { name: "Synthetic supplier release" })).toHaveAttribute("href", `/sources/evidence/${secondId}`);
  expect(mutations).toEqual([]);
});

test("Today opens model work with answers, deferrals, failures and tests counted separately", async ({ page }) => {
  const mutations = await useFixtureApi(page, url => {
    if (url.pathname === "/api_proxy/agent/turn-jobs") return { jobs: [] };
    if (url.pathname === "/api_proxy/automation/status") return { automation_enabled: true, jobs: [] };
    if (url.pathname === "/api_proxy/automation/provider-health") return {
      provider: "nvidia_nim", state: "healthy", last_success_at: end,
      connections: [
        { name: "hosted", model: "synthetic-hosted", state: "healthy" },
        { name: "local", model: "synthetic-local", state: "recovering" },
      ],
    };
    if (url.pathname === "/api_proxy/automation/model-calls") return {
      hours: 24,
      recent: [],
      models: [{
        connection: "example", provider: "gemini", model: "test-model",
        calls: 12, answered: 3, deferred: 8, health_checks: 2, health_passed: 1,
        failures: { LLMProviderCooldownError: 8, http_503: 1 },
        defer_reasons: { LLMProviderCooldownError: 8 },
        last_work_answer_at: end,
      }],
    };
    if (url.pathname === "/api_proxy/activity/agent") return [];
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/today");
  const routing = page.getByRole("region", { name: "Model provider", exact: true });
  await expect(routing).toContainText("Models · 1 of 2 taking work");
  await expect(routing.getByRole("link", { name: "Model connections (2)" })).toHaveAttribute("href", "/settings?tab=models");
  const activityMenu = page.getByLabel("Workspace activity: Standing by", { exact: true });
  await expect(activityMenu).toHaveCount(1);
  await activityMenu.click();
  await expect(page.getByRole("link", { name: "Open activity", exact: true })).toBeVisible();
  await activityMenu.click();
  await routing.getByRole("link", { name: "Model work" }).click();
  await expect(page).toHaveURL(/\/activity\?view=model-work$/);
  const sections = page.getByRole("navigation", { name: "Activity sections" });
  await expect(sections.getByRole("link", { name: "Model work" })).toHaveAttribute("aria-current", "page");
  await expect(page.getByRole("heading", { name: "Model work" })).toBeInViewport();
  await expect(page.getByRole("region", { name: "Model provider", exact: true })
    .getByRole("link", { name: "Model work", exact: true })).toHaveCount(0);
  await expect(activityMenu).toHaveCount(1);
  await activityMenu.click();
  await expect(page.getByRole("region", { name: "Workspace activity", exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Open activity", exact: true })).toHaveCount(0);
  const work = page.getByRole("region", { name: "Model work" });
  await expect(work).toContainText("3 work answers · 1 failed · 8 deferred · 1 of 2 tests passed");
  await expect(work).toContainText("Waited for the service to be available (8)");
  await activityMenu.click();
  await sections.getByRole("link", { name: "Alerts", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Alerts", exact: true })).toBeInViewport();
  await expect(work).toHaveCount(0);
  await page.goBack();
  await expect(page.getByRole("heading", { name: "Model work" })).toBeInViewport();
  await page.goto("/activity#model-work");
  await expect(page.getByRole("heading", { name: "Model work" })).toBeInViewport();
  expect(mutations).toEqual([]);
});

test("Models and Web search have direct settings pages and keep an unsaved edit", async ({ page }) => {
  const reads: string[] = [];
  const mutations = await useFixtureApi(page, url => {
    reads.push(url.pathname);
    if (url.pathname === "/api_proxy/integrations/settings") return {
      presentation_language: "en",
      research: { connections: [{ name: "search", type: "searxng", base_url: "http://127.0.0.1:9", enabled: true }], status_message: "Search connection configured" },
      llm: { ready: true,
        connections: [{ name: "backup", provider: "openai_compatible", base_url: "https://api.groq.com/openai/v1", model: "fixture/backup", roles: ["chat"], enabled: true, api_key_set: true, model_catalog_available: true }],
      },
    };
    if (url.pathname === "/api_proxy/automation/provider-health") return {
      state: "healthy",
      connections: [{ name: "backup", model: "fixture/backup", kind: "openai_compatible", state: "open", failure_code: "http_403" }],
    };
    if (url.pathname === "/api_proxy/integrations/settings/model-catalog" && url.searchParams.get("connection") === "backup") return ["fixture/selected-api-id"];
  });
  const sections = page.getByRole("navigation", { name: "Settings sections" });
  await page.goto("/settings?tab=models");
  await expect(sections.getByRole("link", { name: "Models" })).toHaveAttribute("aria-current", "page");
  await expect(page.getByText("Groq · fixture/backup", { exact: true })).toBeVisible();
  await expect(page.getByText("Unavailable (the service denied access (403))", { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Web search" })).toHaveCount(0);
  // A failing connection stays one line; its fields open with Edit.
  await expect(page.getByRole("button", { name: "Browse provider models" })).toHaveCount(0);
  await page.getByRole("button", { name: "Edit Groq · fixture/backup" }).click();
  await page.getByRole("button", { name: "Browse provider models" }).click();
  await page.getByLabel("Available API model IDs", { exact: true }).selectOption("fixture/selected-api-id");
  await sections.getByRole("link", { name: "Web search" }).click();
  await expect(page.getByRole("heading", { name: "Web search" })).toBeVisible();
  await expect(page.getByText("Configured", { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Models" })).toHaveCount(0);
  await sections.getByRole("link", { name: "Models" }).click();
  await page.getByRole("button", { name: "Edit Groq · fixture/selected-api-id" }).click();
  await expect(page.getByLabel("API model ID", { exact: true })).toHaveValue("fixture/selected-api-id");
  expect(reads).not.toContain("/api_proxy/risk/summary");
  expect(mutations).toEqual([]);
});

test("Decisions measures each trade against the index and keeps the owner's reason with it", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const trades = [
    { transaction_id: "sale-1", executed_at: "2026-03-03T15:00:00Z", action: "sell", ticker: "SYNA", quantity: 2, price: 52, why: null,
      stock_return: 0.269, index_return: 0.125, edge: -0.144, measured_from: "2026-03-02", measured_to: "2026-03-04", unavailable: null },
    { transaction_id: "buy-1", executed_at: "2026-03-02T15:00:00Z", action: "buy", ticker: "SYNA", quantity: 1, price: 51, why: "Capacity was sold out.",
      stock_return: 0.32, index_return: 0.17, edge: 0.15, measured_from: "2026-03-01", measured_to: "2026-03-04", unavailable: null },
  ];
  const saved: unknown[] = [];
  const mutations = await useFixtureApi(page, url => {
    if (url.pathname === "/api_proxy/decisions/trades") return { benchmark: "SYNIDX", generated_at: end, trades, compared: 2, ahead: 1 };
    if (url.pathname === "/api_proxy/decisions/outcomes") return {
      market_setups: { counts: {}, scored: 0, awaiting: 0, held_rate: null, recent: [] },
      source_claims: { counts: {}, scored: 0, awaiting: 0, overdue: 0, correct_rate: null, recent: [] },
      priced_in: { counts: { validated: 3, invalidated: 1, indeterminate: 2, unscored: 4 }, scored: 6, awaiting: 4, held_rate: 0.75, not_calls: 9 },
      shadow_experiments: {},
    };
  }, (request, url) => {
    if (request.method() === "PUT" && url.pathname === "/api_proxy/decisions/trades/sale-1/why") {
      saved.push(request.postDataJSON());
      return { transaction_id: "sale-1", why: "Trimmed before earnings." };
    }
  });
  await page.goto("/decisions");
  await expect(page.getByRole("heading", { name: "Your trades against SYNIDX" })).toBeVisible();
  await expect(page.getByText("1 of 2 trades are ahead of simply holding SYNIDX since. Buys: 1 of 1. Sales: 0 of 1.")).toBeVisible();
  await expect(page.getByText("14.4 pts behind")).toBeVisible();
  await expect(page.getByText("Since the sale: SYNA +26.9%, SYNIDX +12.5%.")).toBeVisible();
  await expect(page.getByText("Capacity was sold out.")).toBeVisible();
  await page.getByRole("button", { name: "Add why: Sell SYNA" }).click();
  await page.getByLabel("Why: Sell SYNA").fill("Trimmed before earnings.");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Trimmed before earnings.")).toBeVisible();
  expect(saved).toEqual([{ why: "Trimmed before earnings." }]);
  await expect(page.getByText("Priced-in calls that held")).toBeVisible();
  await expect(page.getByText("75% · 3 of 4 decided")).toBeVisible();
  await expect(page.getByText(/9 "can't tell" judgements are not calls/)).toBeVisible();
  expect(mutations).toEqual(["/api_proxy/decisions/trades/sale-1/why"]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test("an address with no page keeps the menu and leads to every page", async ({ page }) => {
  await useFixtureApi(page, () => undefined);
  const response = await page.goto("/no-such-page");
  expect(response?.status()).toBe(404);
  await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
  const pages = page.getByRole("navigation", { name: "Prophet's pages" });
  await expect(pages.getByRole("link", { name: "Today" })).toHaveAttribute("href", "/today");
  await expect(pages.getByRole("link", { name: "Review" })).toHaveAttribute("href", "/verification");
  await expect(pages.getByRole("link", { name: "Settings" })).toHaveAttribute("href", "/settings");
});
