// Plain names and descriptions for Prophet's background jobs, shared by
// Settings and the Activity menu. tests/job-copy.test.ts checks that every job
// the backend schedules has an entry.

export const AUTOMATION_JOB_COPY: Record<string, { label: string; description: string }> = {
  briefing_refresh: { label: "What matters now", description: "Ranks the newest stories by what they could change for your holdings and watchlist, for Today's What matters now." },
  implication_refresh: { label: "Priced in?", description: "For each danger and opportunity on Today, names how it could act on your holdings and compares each holding's move since it became public with what it implies." },
  opportunity_discovery: { label: "Idea search", description: "Looks at companies outside your holdings for ideas worth researching, and sends promising ones to Ideas." },
  news_intake: { label: "News feeds", description: "Checks the news feeds you follow for new or updated headlines." },
  news_capture: { label: "News articles", description: "Saves the article behind each new headline so Prophet can read it. It runs without a model; reading and relevance come later." },
  listing_directory: { label: "Listed companies", description: "Refreshes the list of U.S.-listed companies Prophet can look up." },
  provider_health_probe: { label: "Model connection checks", description: "Tests a model connection that was failing and, once it answers, restarts the work that was waiting for it." },
  database_backup: { label: "Database backup", description: "Saves a copy of Prophet's database that can be restored." },
  integrity_audit: { label: "Data check", description: "Looks for duplicate or inconsistent records and broken links between them, and repairs what it safely can." },
  research_loop: { label: "Research questions", description: "Works on the most important open research question." },
  question_resolution: { label: "Answering open questions", description: "Checks whether new evidence answers one of your open questions." },
  relation_review: { label: "Company connections", description: "Reviews suggested links between companies, themes and holdings, and keeps the ones evidence supports." },
  agent_reflection: { label: "Portfolio review", description: "Looks across current evidence for blind spots, contradictions and useful next steps." },
  shadow_refresh: { label: "Paper trading runs", description: "Updates the value of each paper run and makes its scheduled checks. Real positions are never touched." },
  evidence_processing: { label: "Reading new documents", description: "Reads new documents and records their dated facts and claims, each linked to its source." },
  evidence_subject_refresh: { label: "Updating views from news", description: "After news is read, updates what Prophet knows about each company it mentions, including views and paper runs." },
  strategist_cycle: { label: "Strategy review", description: "Reassesses portfolio-level risks, opportunities and research priorities." },
  shadow_discovery: { label: "Paper trading ideas", description: "Looks for ideas backed by evidence that are worth testing with paper money." },
  pattern_discovery: { label: "Pattern search", description: "Looks for patterns across independent sources, your holdings and past episodes, and proposes each as a hypothesis with what would disprove it and how to test it." },
  watcher_loop: { label: "Watches", description: "Checks each open watch (an event, price, filing or change of view) and notes when its condition is met." },
  owner_notifications: { label: "Alerts", description: "Sends the alerts you turned on when a watch changes state." },
  entity_hygiene: { label: "Company cleanup", description: "Merges duplicate companies and turns records that are not companies into topics, keeping their history." },
  theme_hygiene: { label: "Theme cleanup", description: "Merges duplicate or placeholder themes, keeping their evidence and history." },
  ark_trades_refresh: { label: "ARK Invest trades", description: "Compares ARK's published daily holdings for its active ETFs and records what Cathie Wood's funds bought and sold, with shares and approximate value. A new position is sent to Ideas to be researched." },
  insider_filings_refresh: { label: "Insider trades", description: "Reads SEC Form 4 filings for the companies you hold or watch and records each trade by an officer, director or 10% owner: who, bought or sold, shares, price and date." },
  industry_refresh: { label: "Company industries", description: "Records each listed company's industry and sector from its SEC registration, so companies in the same industry can be linked. Fills only empty fields; rechecks every 90 days." },
  review_queue_refresh: { label: "Review queue", description: "Rebuilds Review from stored evidence, claims, holdings and simulations every 15 minutes. It needs no AI model, so Review stays current while the provider is busy." },
  market_insider_buying_refresh: { label: "Insider buying, market-wide", description: "Reads every insider filing the SEC published each day and keeps open-market purchases above a set size ($100,000 by default). Each company is sent to Ideas to be researched first; several insiders buying ranks it higher." },
  company_filings_refresh: { label: "Company filings", description: "Reads each held, watched and researched company's own SEC filing list every 30 minutes and queues new reports, earnings releases and current reports for reading, so none scroll past between checks of the market-wide feed." },
  sec_financials_refresh: { label: "Company financial statements", description: "Reads each company's reported revenue, profit, cash flow, cash and debt from its SEC filings, so Chat and research work from the company's own numbers. Holdings first; re-read weekly." },
  business_map_refresh: { label: "Company revenue maps", description: "Reads each company's latest annual report and records where its revenue comes from: segments, products, regions and major customers. Holdings first; each company is re-checked monthly." },
  media_cleanup: { label: "Temporary video files", description: "Deletes expired temporary video and audio files. What Prophet read from them, and where it came from, is kept." },
  youtube_channel_review: { label: "YouTube channels", description: "Checks the channels you follow for new videos and reads a few through their captions." },
  source_claim_assessment: { label: "Source track record", description: "Checks sources' claims that have come due against later evidence. Unclear cases are retried later, and one follow-up search can be started." },
  market_setup_assessment: { label: "Market signal outcomes", description: "Checks expected market moves that have come due against what happened. Unclear cases are retried later." },
  fundamental_freshness: { label: "Financial figures up to date", description: "Marks each company's financial figures current or out of date from their dates and reporting schedule." },
  investment_object_backfill: { label: "Rereading older documents", description: "Gradually rereads older documents for dated financial figures and market signals." },
  market_data_refresh: { label: "Prices", description: "Refreshes the prices used by positions, risk and watches." },
  risk_refresh: { label: "Risk", description: "Recalculates concentration, correlation, benchmark comparison and scenarios." },
  gmail_sync: { label: "Broker emails", description: "Reads only the Gmail label you chose and imports the broker confirmations Prophet supports." },
  brokerage_reconcile: { label: "Brokerage comparison", description: "Compares your linked brokerage holdings with Prophet and sends real differences to Review." },
};

export function jobLabel(name: string): string {
  return AUTOMATION_JOB_COPY[name]?.label ?? name.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

export function jobDescription(name: string): string {
  return AUTOMATION_JOB_COPY[name]?.description ?? "A scheduled Prophet job.";
}

/** The name of a logged action: a job's plain name, or the event it records. */
export function actionLabel(actionType: string, source?: string): string {
  if (source === "watcher" && actionType === "trigger") return "Watch alert";
  return jobLabel(actionType);
}
