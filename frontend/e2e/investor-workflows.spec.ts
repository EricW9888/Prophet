import { expect, test, type Page, type Request, type ViewportSize } from "@playwright/test";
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

test("a failed Today refresh keeps the briefing and nearby content in place", async ({ page }) => {
  let feedAvailable = true;
  await page.clock.install();
  await useFixtureApi(page, (url) => {
    if (url.pathname === "/api_proxy/briefing" && feedAvailable) return {
      basis: "recall", stories: [{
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
  await page.getByRole("button", { name: "Retry Feed", exact: true }).click();
  await expect(page.getByText("Feed refresh failed. Showing the last loaded data.")).toHaveCount(0);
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
  await expect(page.getByText("Read the decision before revising the thesis.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Open supporting evidence" })).toHaveAttribute("href", `/sources/evidence/${evidenceId}`);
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
    { id: "alert", at: "2026-01-09T08:45:00Z", kind: "alert", label: nearbyTitle, detail: null, href: "/monitor#alert" },
  ],
  events_truncated: false,
  reasons: [],
};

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
  const sessionId = "22222222-2222-4222-8222-222222222222";
  const record = { id: evidenceId, title: "Synthetic licensing change from the regulator" };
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
  });
  const mutations = await useFixtureApi(page, (url) => {
    if (url.pathname === "/api_proxy/briefing") return {
      basis: "recall", stories: [{ key: "test", title: "Licensing report", evidence_id: evidenceId, subjects: [], statements: ["Source text stays in the receipt."] }],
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
  await page.getByRole("link", { name: "Ask in Chat" }).click();
  const composer = page.getByPlaceholder("Tell Prophet what you think, what changed, or what to analyze next...");
  await expect(composer).toHaveValue("What changed, why does it matter, and what should I check next?");
  const pinned = page.getByLabel("Referenced evidence", { exact: true });
  await expect(pinned.getByRole("link")).toHaveAttribute("href", `/sources/evidence/${evidenceId}`);
  expect(mutations).toEqual([]);
  const send = page.getByRole("button", { name: "Send message" });
  await send.click();
  await expect(page.getByText("Synthetic answer 1", { exact: true })).toBeVisible();
  await page.goto(`/chat?session_id=${sessionId}`);
  await expect(pinned.getByRole("link")).toHaveText(`Evidence · ${record.title}`);
  await composer.fill("Who is affected?");
  await send.click();
  await expect(page.getByText("Synthetic answer 2", { exact: true })).toBeVisible();
  expect(posts.map(post => [post.message, post.evidence_id])).toEqual([
    ["What changed, why does it matter, and what should I check next?", evidenceId],
    ["Who is affected?", evidenceId],
  ]);
  expect(posts[1].session_id).toBe(sessionId);
  await page.goto("/chat?evidence_id=33333333-3333-4333-8333-333333333333&q=Why");
  await expect(pinned).toContainText("This evidence record is no longer available.");
  await expect(send).toBeDisabled();
  await pinned.getByRole("button", { name: "Remove evidence" }).click();
  await expect(send).toBeEnabled();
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
  await expect(page.getByText("No review items pending")).toBeVisible();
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

test("Models and Web search have direct settings pages and keep an unsaved edit", async ({ page }) => {
  const reads: string[] = [];
  const mutations = await useFixtureApi(page, url => {
    reads.push(url.pathname);
    if (url.pathname === "/api_proxy/integrations/settings") return {
      presentation_language: "en",
      research: { connections: [{ name: "search", type: "searxng", base_url: "http://127.0.0.1:9", enabled: true }], status_message: "Search connection configured" },
      llm: { provider: "nvidia_nim", hosted_model: "fixture/primary", ready: true,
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
  await page.getByRole("button", { name: "Browse provider models" }).click();
  await page.getByLabel("Available API model IDs", { exact: true }).selectOption("fixture/selected-api-id");
  await sections.getByRole("link", { name: "Web search" }).click();
  await expect(page.getByRole("heading", { name: "Web search" })).toBeVisible();
  await expect(page.getByText("Configured", { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Models" })).toHaveCount(0);
  await sections.getByRole("link", { name: "Models" }).click();
  await expect(page.getByLabel("API model ID", { exact: true })).toHaveValue("fixture/selected-api-id");
  expect(reads).not.toContain("/api_proxy/risk/summary");
  expect(mutations).toEqual([]);
});
