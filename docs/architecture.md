# Prophet Architecture

This document describes the repository as it exists today. It is intentionally
smaller than the historical design plan that preceded the implementation.
Source code, migrations, and tests remain authoritative when this document and
the implementation disagree.

## Scope

Prophet is a local-first, single-user investment intelligence system. It
combines a deterministic portfolio ledger with dated evidence, persistent
research state,
model-assisted analysis, guarded belief updates, monitoring, and simulated
decisions. It does not connect to a live execution venue or place real orders.

Two application processes and one database make up the normal runtime:

```mermaid
flowchart LR
    UI["Next.js frontend<br/>127.0.0.1:3000"]
    API["FastAPI backend<br/>127.0.0.1:8000"]
    DB[("PostgreSQL 16")]
    FS["Ignored local settings<br/>and secret sidecar"]

    UI -->|"/api_proxy/*"| API
    API --> DB
    API --> FS
```

The frontend rewrite is configured in `frontend/next.config.ts`. FastAPI mounts
all application routers under `/api` in
`backend/investos/api/routes/__init__.py`. The backend rejects non-loopback API
clients by default and restricts browser state changes to configured frontend
origins. This is a local safety boundary, not multi-user authentication.

The launcher passes the backend source fingerprint at startup and embeds the
frontend source fingerprint in the production build. Each service reports its
fingerprint and non-secret launch identity; a standalone or older process can
report an unknown build. A launcher publishes a private rendezvous only after
both of its children report the same launch identity. Stop and restart verify
that identity and authenticate a loopback request to the supervisor, which
owns the child handles and performs shutdown. Browser routes cannot request
launcher shutdown.

## End-to-End Data Flow

```mermaid
flowchart LR
    B["Broker activity<br/>Gmail / CSV / manual / optional Plaid"] --> P["Portfolio ledger<br/>holdings / cash / transactions"]
    R["Research<br/>web / filings / YouTube / market data"] --> E["Evidence store<br/>source / date / provenance"]
    P --> X["Prophet research context"]
    E --> X
    X --> L["LLM research and challenge"]
    L --> D["Guarded state updates<br/>accepted views / questions / risks / catalysts"]
    D --> U["Portfolio / Research / Knowledge / Review"]
    D --> M["Watches / reminders / shadow experiments"]
    M --> E
```

The two left-hand lanes have different truth rules. Portfolio quantities and
cash are reconstructed by deterministic services. Research enters as evidence
with provenance and is not accepted merely because a model produced it.

## Inputs

### Portfolio activity

`api/routes/portfolio.py` exposes manual transactions, CSV/text imports,
position reconciliation, corrections, and research-object creation.
`services/portfolio.py` and `services/transaction_provenance.py` own ledger
replay and source receipts. `services/mailbox.py` parses scoped Gmail or IMAP
broker messages, including supported corrections and corporate actions. The
optional Plaid path is isolated behind `services/brokerage.py` and integration
routes.

The model may help classify an ambiguous document, but it cannot directly set
positions, cash, fills, or prices. Those values are accepted only through the
portfolio and reconciliation services.

Cash entries are ordered by their effective execution time. Late arrivals update
subsequent cash balances under the same database lock used by cash replay.
The overview's legacy `buying_power` field represents reconstructed cash (or the
configured fallback), not broker-confirmed purchasing capacity. Its `total_value`
is an estimate of marked holdings plus that cash. Independently observed broker
statements retain their own reconciliation receipts; missing activity, unsettled
funds, margin and unmatched quantities must not be patched with a balancing entry.

### Research and market evidence

Structured extraction retains all generated events, facts, claims, supported
subjects, metrics and setup signals through the existing relevance and
source-grounding boundaries. URL intake and research intake retain the full
fetched text within the existing fetch byte/time limits, without a separate
20,000-character prefix cut. Historical investment-object reindexing retains
the complete returned metric/signal lists as well. Live extraction reads the
retained UTF-8 representation in contiguous windows, with preceding overlap.
`EVIDENCE_EXTRACTION_WINDOW_CHARS` and `EVIDENCE_EXTRACTION_OVERLAP_CHARS`
bound each call, not the total source length. The existing extraction queue
resumes unseen text; successful windows do not consume the failure-retry budget.
Objects and the completed-window checkpoint commit together. Source/intent
hashes prevent continuation against changed text, and exact repeated generated
objects are suppressed without merging conflicting statements.
When a window's structured output overruns the model's output limit, that
document's window halves for its next attempt, down to `MIN_WINDOW_CHARS`, and
keeps the narrower size in its source-text progress. Narrowing does not use a
failure attempt.
Documents are read side by side: the extraction job keeps as many going as
the connections that can take reading work allow at once (`room_for` in
`core/llm.py`, their adaptive limits added), starting the next as each
finishes, so a waiting request lets those limits rise. Each document is claimed
before it is read. A new company or theme is created under a lock on its name,
held until that document's next save, so two documents cannot both add it.
Before any model call, the calling task's database sessions end their
transactions if those have only read (`release_idle_sessions` in `db.py`), so
work waiting on a model does not hold the pool's connections. A transaction
that wrote, holds a row or advisory lock, or is inside a savepoint stays open,
and only the task that opened a session ends its transaction. From a financial table the prompt asks for headline results
and figures that change a view, not a row-by-row transcription.

Historical investment-object and relationship reindexing use the same windows
and retain their existing call budgets and write boundaries. A retained text
fallback is identified separately from the original stored representation;
model-written summaries are not substituted for source text. Relevance review
also continues in windows and does not quarantine a source from a partial view.
An explicit relevance or relationship repair call advances one window; its
receipt reports remaining work. Live extraction postpones watcher evaluation
and subject analysis until every stored text window has been submitted.
An incomplete source can appear on a matching watch as an unfinished check.
The receipt records that extraction was incomplete when Prophet found it.

Receipts and retrieval context distinguish unknown, partial and all-text-submitted
coverage. Offsets count Unicode codepoints and identify the inspected source
hash. This is input coverage, not proof of complete fact recall, semantic
entailment, image coverage or reconciliation across distant sections. Original
source bytes remain available for inspection. Legacy completed sources retain
unknown coverage; this does not silently replay completed backfill jobs.

New extracted facts, claims and events carry a supporting quotation in their
existing creation-audit record. A unique text match binds the original
spelling to Unicode codepoint offsets and a source hash. The match ignores
whitespace and the spelling of quotation marks and dashes, which models
retype; a quotation that elides text with an ellipsis binds each part
separately, and each part must occur once. The shown passage is the source's
own text, its parts joined by an ellipsis. Research answers bind the same way.
The assertion hash prevents an edited statement from inheriting an old anchor.
Each binding records the matcher version that made it. When the matcher
improves, the hourly data check searches again for quotations an older version
left unbound, in the same text (confirmed by its hash) and the same window the
model was shown, and keeps the earlier binding beside the new one.
Ambiguous, missing or stale matches remain explicit gaps. Graph details and
retrieval use the same projection, including source context before and after
the quote. Prompt compaction keeps the quotation intact. Context is an excerpt,
not a whole-source coverage claim. The original-text reader can validate a
historical anchor against retained bytes when SourceItem contains a legacy
prefix. This reuses the [W3C quote/position selector pattern](https://www.w3.org/TR/annotation-model/#selectors),
without treating a lexical match as semantic entailment or independent
corroboration. Original and derived statements remain separately inspectable;
this does not automatically rewrite accepted views or supersede earlier facts.
The graph inspector labels unverified facts/claims explicitly; their stored
tier classification and promotion eligibility remain available in record details.

Explicit extraction dates must appear in the submitted source text, including
dates used by the investment-object backfill. Forecast periods inferred from a
paraphrase must agree with the period in its source quotation. Newly extracted
events, facts and claims become actionable no earlier than the latest of their
publication, ingestion and recording times. This keeps when something happened
separate from when Prophet could act on its extracted record.

`api/routes/ingestion.py` accepts notes, files, and URLs. Research discovery and
extraction run through `services/research.py`, `workers/research.py`, and
`workers/extraction.py`. The Sources routes and services manage provenance,
feedback, ownership disclosures, market-setup signals, fundamental metrics,
and YouTube transcript workflows. Market prices and benchmark context are
handled separately by the market-data and risk services.

`services/portfolio_risk.py` captures availability-aware daily portfolio stress
packets in the existing scenario store and evaluates explicit owner loss-budget
watches. The existing push outbox handles opt-in advisory delivery. This
deterministic path is separate from the benchmark regime and does not require
the LLM. See [Portfolio daily-risk advisories](portfolio-risk.md) for its
calculation, timing and validation boundaries.
`services/portfolio_range.py` replays whole trading days from up to five years of
the holdings' own history to show the range over the next month and three
months; the same document gives its method and calibration.

The notification outbox records every watch transition, linked to its watch,
whether or not Web Push is enabled or any device is subscribed; push is only a
delivery channel. `GET /notifications/inbox` reads retained alerts newest first
with the watch's objective, trigger detail and plan, which never leave the
host, and `POST /notifications/inbox/read` marks them read. A transition is
an alert only when it needs the reader: a watch's condition was met, a
reminder fell due, or the loss budget was exceeded. A watch that reached its
deadline without its condition, and any transition of a paper run's own watch,
is kept as a record (`watcher_record`). A record is created already read, is
never pushed or shown as a pop-up, and is marked as a record in the inbox. A
paper run's watch goes back to its run: when it triggers or reaches its
deadline, it queues a wake event for that run (subject type `watch`), which
the run's next checkpoint reads with its other events. The
Activity menu shows the newest alerts with an unread count, and the Activity
page lists alerts and records together. Push payloads stay generic. Opted-in open pages read ordered, bounded event pages through
`GET /notifications/events`; the first read establishes a baseline rather than
replaying history. Device-specific test events are excluded. This read path
shares event tags with Web Push, creates no delivery/subscription records and
respects the host notification switch. Browser permission, local opt-in and
closed-app push readiness remain separate states.

External web discovery runs through a provider registry. A configured SearXNG
endpoint is the free-first path; configured Tavily is a metered fallback when
the earlier provider fails or returns no usable candidates. A successful first
provider stops the chain. Search snippets remain provisional: research ingestion
fetches the underlying page through `core/url_security.py` when possible and
records discovery provider, source URL, content origin, and fallback attempts.
Each candidate is also retained as a dated `ResearchDiscoveryObservation` with
its query, rank, snippet or provider-content kind, fetch outcome, and eventual
evidence link. These observations support provenance and later pattern review;
they are not `RawEvidence` and cannot satisfy corroboration or accepted-state
promotion.
Publisher RSS/Atom intake uses `feedparser` over bytes fetched through the same
bounded public-URL guard. Durable `PublisherFeed` subscriptions retain their
pause choice, coverage checkpoint and fetch lease. Default subscriptions include
publisher news, SEC filings and releases, Federal Reserve releases and videos,
and Bureau of Labor Statistics employment and inflation releases.
Separate SEC current-report feeds cover domestic 8-K and foreign issuer 6-K
filings across all issuers when busier filing types roll off the general feed.
GlobeNewswire's management-changes feed adds issuer announcements independently
of editorial news coverage. PR Newswire's business technology and public
interest feeds add direct announcements about businesses, economic data and
policy. These topic feeds preserve more relevant coverage than a single
all-releases feed whose entries compete with unrelated releases.
`NEWS_FEED_URLS` configures which defaults are added; existing subscriptions
retain their settings. Intake runs independently
of the model circuit: new and changed headlines are batch-retained as provisional
discovery, and bounded source-page fetches enter the normal extraction queue.
The host and backend must be running for continuous intake. After an interruption,
catch-up covers entries the feeds still expose and records when Prophet first saw them.
Feed entries with the same publisher origin, canonical URL, publication time,
and exact stored text share a document receipt. An identical entry version
across subscriptions can share a source fetch. Each entry keeps its own
discovery and fetch history. Revised content and independent origins retain
their own evidence.
A research search captures the first result it can fetch from its top five.
A site's front page is tried after the search's deeper results, because a
front page seldom holds the release, filing or figure a question asks about.
A result counts as already captured only when the same page was captured for
the same research. A capture judged irrelevant does not stop the question from
being researched again.
A capture is named by its page's own title, read from the page or else the
search result, with character references decoded as a browser shows them. The
research that found it is recorded beside it, so lists and timelines show what
the document is rather than the question that led to it.
URL submissions, external research results, and publisher feeds share the
source reader. It reads PDF text with page boundaries and captures public
caption tracks for YouTube video links. The receipt identifies the original
document or video and its representation. Unreadable PDFs and unavailable
captions remain discovery leads, with a capture outcome that describes the gap.
Feed checks and source capture run independently. Capture takes bounded batches
from the durable queue between feed checks, including during model outages.
Ready discoveries that match an already retained version link to its receipt
before the worker claims download slots. Download priority favors first
captures, rotating across publisher hosts before taking
multiple priority entries from one host. EDGAR current reports rank before
routine filings within that host's priority slots. The backlog slot takes the
oldest due lead from the publisher that has waited longest for that slot.
Subscriptions on the same host share a turn, and the claim time survives a
restart. Revisions and older leads keep a route through the queue. Retry
backoff, fenced leases and raw-receipt recovery preserve interrupted work.
Failed or unverifiably dated items remain inspectable rather than becoming
accepted claims. A publisher's authentication challenge leaves the feed entry
visible and stops retries for that version. A changed live-page headline receives
a new discovery timestamp. Its original publisher date never implies earlier
system availability.
When independently published entries all share a refresh stamp later than the
feed's own update time, intake records it as feed metadata. Consistent bulk
updates and changes to an article's title, summary or publication time still
create new observations.
An Atom entry with an update time can qualify for a fetch even without a
publication time. Its update and observation clocks remain distinct. EDGAR
filing indexes identify the primary filing in their document table. The URL
intake path fetches that document and retains both the index and document URLs.
If an EDGAR index returns 404, the reader can use the SEC complete-submission
file. It checks the accession and retains the primary text with its filename
and complete-submission URL as provenance.
The primary filing uses the configured upload byte budget so large prospectuses
can reach the ordinary extraction workflow. Fetched text uses the document
storage budget. Handwritten notes retain their own character limit. A source
that exceeds the storage budget leaves its discovery receipt and other queued
sources can still be captured.
An earnings release is usually an exhibit, not the primary document. Up to
`EDGAR_MAX_EXHIBITS` EX-99 exhibits are appended to the primary text as labelled
sections, with their URLs kept in the capture metadata.

Broad EDGAR feeds miss most filings by any one company, so
`services/company_filings.py` also reads each held, watched or researched
company's own SEC submissions list every 30 minutes. Material forms go through
the shared intake path. On a company's first read it backfills the latest
periodic report and earnings release from the last 200 days, with SEC's
acceptance time as publication time, and queues only filings still inside the
capture window. These followed-company filings lead ordinary extraction turns.
So does a document that open work is waiting on: a research result whose
question is still active, or a follow-up whose source-claim check is still
pending or whose market setup is still unscored (`awaited_by_open_work` in
`services/evidence_processing.py`). Left unread, such a result holds its
question until the question stops waiting and spends another research attempt.
Extraction wakes again after durable progress when another attempt is ready.
The worker alternates oldest eligible work with a publisher first pass.
On publisher turns a time-qualified official release can lead newer reporting.
Direct U.S. government releases qualify when the feed, entry URL and captured
canonical URL are on the same registered HTTPS `.gov` domain. Extraction uses
the same receipt to identify the original publisher, including for evidence
cataloged as news. The publisher relationship leaves operator source trust intact.
Other publisher releases and EDGAR current reports favor those discovered and
captured within two feed polls. A release with a publication
date inside the news lookback can take a priority turn during a followed-company
filing backlog. When the captured page has no publication date, a recent linked
observation that passed the feed's publication or update-time check qualifies
for that first read. The feed timestamp remains separate from the page's
publication time. Both stay eligible for priority
within the news lookback through capture delays or model outages. Other newly
discovered and captured publisher documents can take spare priority turns.
A successful source window counts as a first read even when its retry
counter is reset. A provider deferral before the first submitted window
preserves first-read priority.
Oldest-first turns continue to advance the full queue and eligible retries.
In those turns a routine EDGAR filing counts as
`EXTRACTION_ROUTINE_FILING_DELAY_HOURS` (default 72) newer than it is. Routine
forms are fund administration, structured-note terms, asset-backed servicing
data, and exempt-offering notices. Substantive work captured within that window
goes first; older routine filings then compete on age, so none is excluded.
An unfinished source with a pending check for an open, timed watch keeps
its capture time in the ordinary queue's age ordering as it advances. The
watch deadline ends this priority. Continuations and due retries keep
their eligibility rules. Provider cooldown preserves the document's
retry budget. The usual provider request
limits still apply.
The automatic publisher worker commits its extracted records and monitor checks
before subject analysis. The same processing receipt keeps that follow-up
eligible across restarts, with separate claims, status, and retries. The
subject analysis worker runs the ordinary coverage, accepted view and
paper-experiment workflow while extraction can advance another source.
Both stages share provider admission. Direct ingestion still returns its
subject analysis synchronously when requested.
When unseen extractions fill the strategic planner's preview, it keeps a turn
for the oldest unseen extraction and gives a turn to a recently published
source with high or critical assertions. The rest are selected by extraction
recency. Within each document the preview ranks active assertions using their
recorded importance and reports how many were available. The ranking is a
cue for investigation and leaves source verification to the normal workflow.
Recently checked publisher summaries with a publication or feed update time in
the current window enter the normal broad portfolio question's fresh context.
Market-wide chat questions use the same dated publisher and market sources
even when their working context is a theme. They skip holding-specific search
batches and leave portfolio evidence available for secondary analysis.
The bounded shortlist rotates publisher hosts before filling extra slots from
busy feeds, using the same host grouping as background source capture. The
latest eligible observation per URL takes one slot before the read limit.
Both clocks and the discovery time stay distinct in the candidate manifest.
When publisher leads are available and a search lane is blocked, chat reports
partial coverage while retaining the leads and the failed search receipt.
Sources exposes feed controls, retained observations, fetch state and links
that open research on an item. The capture backlog counts enabled feeds within the intake
window, including in-flight fetches and retries. Older and paused observations
remain in the retained history.
Prompt compaction retains a bounded candidate manifest and search-coverage
receipts independently of excerpt capacity. Excerpts share capacity across
search lanes; omitted content and candidates are explicit. Publication,
observation, receipt and packet-assembly metadata survive repeated compaction
for analysis and critique. Undated monitors remain distinct from dated events.
URL documents use Python's HTML parser to omit executable script and style
content; document parsing runs off the API event loop. Navigation and publisher
boilerplate can still remain, so a fetched page is not a verified article claim.
Neither search provider is Prophet's retrieval system or a market-news
completeness guarantee. Whole-portfolio current-news checks
request the providers' news category and publication filters, then independently
reject missing, future, or out-of-window publication metadata. The default
window is 24 hours. Rejected observations retain their disposition and the
search window; dated snippets remain provisional, not corroborated facts.
Market searches can surface material unheld companies without requiring a held
ticker in the headline. Holding-specific searches cover the requested book in
priority order, batched by `CHAT_RESEARCH_HOLDINGS_PER_QUERY` (default 3) with
`CHAT_RESEARCH_MAX_HOLDING_QUERIES` as an optional owner-configured request bound
(default 0, no query-count cap). The existing provider credit budget still
applies. Every holding receives a search receipt:
candidate found, no matching candidate, provider/budget refusal, or not searched
because of the request limit. These receipts survive prompt compaction and are
visible in chat separately from stored evidence links. Candidate matches and
search misses do not establish verified facts or exhaustive coverage.
The turn's semantic classifier also selects its primary subject. Its selection
takes precedence over lexical ticker matches when resolving context, so naming
one held company as an example does not narrow a whole-portfolio question.
An explicitly pinned subject remains authoritative; model-unavailable fallback
resolution cannot provide the same semantic guarantee.
The classified company or thematic question also survives a missing stored
subject and a research-planner timeout. Its query and question-specific coverage
travel through the existing research plan, evidence packet and receipt; the
portfolio can remain a storage/context anchor without becoming the research
objective. Query-matched evidence and focused source checks remain available
without creating an issuer, theme or accepted thesis merely to anchor a question.
Unmatched questions preview subject-state changes rather than promoting them
against that portfolio anchor. Known entities can resolve without a security
record. Receipts and saved-chat labels retain the question scope, and genuine
same-session follow-ups reuse it unless a new scope or manual pin is supplied.
Query expansion and portfolio-anchored topic retrieval rank existing keyword
candidates with PostgreSQL's built-in cover-density text-search rank before
recency, so newer generic word matches cannot win solely on ingestion time.
Ties use recency and stable identity. This is lexical relevance, not source
verification, semantic entailment or an exhaustive coverage claim. See
[PostgreSQL text-search ranking](https://www.postgresql.org/docs/16/textsearch-controls.html#TEXTSEARCH-RANKING).
Draft typing does not call the model. Submitted questions classify intent,
freshness and primary scope in one call with the configured model timeout.
Evidence-acquisition planning uses the same configured model deadline through
the shared call boundary. Durable read-only turns defer on provider timeouts
and resume planning; they do not save a literal-query fallback as a completed
semantic plan. Non-durable callers retain the explicit scoped fallback.
If interpretation is unavailable, ordinary investment analysis stops visibly
instead of silently guessing a narrower subject or using stale evidence.
Deterministic conversational and explicit operating fallbacks remain available.
In ingestion, a known candidate is reused without terminating the scan of the
remaining bounded candidates. Historical and static-fact research keeps its
ordinary unrestricted search path.

YouTube ingestion is
caption-first. A structured assessment of the available representation records
resolved points, material gaps, and requested follow-up capabilities. It may run
one bounded audio pass through the included `yt-dlp` and explicitly enabled
`ffmpeg` and OpenAI Whisper CLI tools, or route one specific verification question through the
existing research service. Every pass retains its representation, trigger,
assessment, parent evidence, and source provenance; raw media remains temporary.

An independently enabled frame adapter can sample bounded frames and pass
Tesseract OCR text back through the same assessment and evidence path. It does
not provide general scene, expression, demonstration, or chart-geometry
understanding.

Automation can review explicitly operator-trusted YouTube channel sources. It
stores upload metadata as `ResearchDiscoveryObservation` before attempting a
bounded number of real transcript ingestions. Failed fetches remain provisional
and retryable; metadata alone never becomes evidence. An unavailable frame/OCR
request remains an explicit coverage gap. The current media boundary is
documented in `limitations.md`.

## Durable State

PostgreSQL is the source of durable application state. SQLAlchemy models live in
`backend/investos/models/`, and Alembic migrations live in
`backend/alembic/versions/`.

The main state groups are:

- **Portfolio truth:** `Transaction`, `Lot`, `Position`, and cash-ledger records.
  Position caches are not quote evidence. The nullable `quote_receipt_json`
  retains the latest source quote with symbol, currency, price, observation and
  source times, instrument and recorded share basis. `core/valuation.py` checks
  that receipt against the current position without fetching prices. The same
  mark feeds API position responses, overview/dashboard totals and research
  context. Exact recorded decimals are retained during validation before float
  presentation. Missing, stale, future, mismatched or unsupported marks produce
  null values with reasons. Quote coverage exposes a priced subtotal separately;
  a partial book has no full total, full-book weight or open-cost return. Missing
  cash-ledger evidence also leaves estimated total ledger value unavailable.
  Shared financial formatters distinguish unavailable values from measured zero.
- **Evidence and provenance:** `Source`, `RawEvidence`, `SourceItem`, source
  profiles, quality segments, source-performance history, and provisional
  `ResearchDiscoveryObservation` records.
- **Presentation derivatives:** `EvidenceTranslation` retains target language,
  actual source-text hash and recipe/provider provenance. Translation views do
  not enter extraction, corroboration or accepted-state promotion. See
  [Presentation language](presentation-language.md).
- **Structured knowledge:** `Fact`, `Claim`, `Event`, `FundamentalMetric`,
  `MarketSetupSignal`, `Entity`, `Theme`, aliases, and graph `Edge` records.
- **Research state:** `Profile`, `CoverageMap`, unresolved questions,
  `EvidencePacket`, `ReasoningRun`, `CritiqueRun`, and review-queue items.
- **Accepted belief:** `ConclusionState` plus an append-only sequence of
  `ConclusionRevision` records.
- **Monitoring and learning:** `ActiveWatcher`, decisions, verification runs,
  lessons, and source outcomes.
- **Opportunity discovery:** operator-selected universe members plus additive,
  provenance-preserving imports from tracked positions, researched entities, and
  latest stored benchmark snapshots; resumable coverage/cost runs; reviewable
  source-linked candidates whose assumptions remain separate from evidence; and
  immutable discovery observations evaluated later against dated benchmark and
  cash controls. Provider interruption retains the bounded run's unfinished
  subjects and original capture rather than marking them inspected or replacing
  its plan. Recovery resumes that run, respects newly paused subjects, and
  evaluates all successful inspections including those completed before the
  interruption. Query drafting receives that run's UTC clock to anchor recency.
  Deferred work is exposed as deferred in automation telemetry.
  The packet a discovery review reads takes prices, metrics and market setups
  as available at the run's capture time. Rebuilt for a past date
  (`build_discovery_context(..., as_it_stood=True)`), every input is read as
  it stood then: holdings and cash are replayed from the ledger, valued at the
  last frozen price capture by that date (unknown without one); an accepted
  view changed since keeps only the stance and confidence its revisions
  record; and inputs without history (peer exposures, experiment families,
  learned lessons) are withheld and named in the packet. A metric, setup or
  view evidence item enters only if Prophet had stored it by the date and it
  does not state a later publication or actionable time; a record extracted
  after the date is left out however early its source was published. Metrics
  and setups are ranked among what was known then, so a past date gets the
  best of its own records. Judgements made later are removed: a
  setup's assessed outcome, and freshness as judged now, which is restated as
  of the date. Live discovery keeps reading the current view and holdings.
  `scripts/replay_discovery.py` uses that packet to ask what discovery would
  have proposed on past dates. `run` writes one receipt per date (the packet
  the model read, its SHA-256, the record each of its short labels stands
  for, the answer, the connection and model that gave it, and the prediction against the configured benchmark); rebuilding a date
  gives the same hash. `score` settles each prediction with the rule ideas use
  and reports, by horizon, the hit rate and the excess return in the
  predicted direction with its spread, split by whether the date falls before
  the answering model's stated training cutoff, and whether names were
  hidden. With `--hide-names` the model reads the packet with company,
  product, brand, fund and person names replaced by placeholders ("Company
  3", ticker "CO3"), so it cannot draw on what it knows happened to a named
  company, or let the name colour the evidence (Glasserman & Lin, 2023). The
  replacement draws on the names and aliases in Prophet's records, plus a
  packet company's leading word ("Micron") unless the packet uses that word
  as an ordinary one; a name the records do not hold stays visible, and
  prices are kept. The benchmark keeps its name; the receipt keeps the key.
  It reads a restored copy of the database in a read-only transaction,
  refuses the running instance's database, and keeps provider cooldowns out
  of the instance's routing.
  A run whose owner lease is still occupied reports `busy` and its lease-expiry
  time. The coordinator wakes that exact run at expiry, independently of the
  cadence for new scans. Resumption uses the same fenced claim and cannot create
  a new run if its target already finished. Pausing discovery also prevents the
  pending lease wake from performing research.
- **Listing frontier:** optional exchange-directory intake stores listing rows
  separately from entities and securities. Complete, hashed directory snapshots
  update presence without changing holdings, quantities or operator exclusions.
  Explicit common/ordinary-share and depositary-share labels can enter a bounded
  preparation buffer; unresolved types, ETFs and test issues remain inspectable.
  Materialization reuses the canonical security catalog and existing discovery
  runner, retains the selected row's source basis, and preserves existing pause
  and priority choices. Directory refresh needs no inference provider. A newly
  available frontier wakes waiting discovery; completed scans retain the configured
  cadence. Model recovery wakes deferred discovery, not a duplicate completed run.
- **Simulation:** shadow experiments, account events, orders, fills, evidence
  wake-ups, results, and experiment-family learning state. A holding whose
  accepted view changes wakes every active experiment it concerns: those
  testing that holding, and those whose family covers the whole portfolio and
  whose trades Prophet decides (a manual account waits for its owner's
  orders). A woken run checks at once. A run decides until its end date; its
  step count spaces the scheduled checks and does not cap how many it makes.
  Unless an experiment on that holding itself was woken, the change also goes
  to the next shadow discovery review, which reads the
  portfolio, evidence and past runs together and decides whether any
  experiment is worth starting. A change does not create a fixed per-holding
  experiment. Pending changes are held in memory until that review runs. A
  restart drops them, and the six-hourly review still covers the largest
  positions.

Source trust keeps operator intent separate from learned assessment. An explicit
operator trust choice remains authoritative until the operator changes it.
Source outcome reviews update factual reliability from assessed claims, rated
by the expected share of the next claims that hold up (Laplace's rule:
correct plus one over claims plus two), so a short record stays near the
middle. Each rating records its basis, checked claims or a model's reading of
the source's documents, and a reading never overwrites a rating from checked
claims. Sources and model context show the basis with the rating.
Correctness alone leaves probabilistic calibration, correction behavior, and
noise unknown. Targeted source evaluation works from completed excerpts.
An unavailable evaluation leaves existing profiles and trust untouched.
Legacy grades with a recorded unavailable assessment are retained for audit
and omitted from source views and retrieval.
Ordinary publisher processing relies on outcome review for source quality
instead of grading each captured article. A disagreement with an operator
choice creates a dated review recommendation.

Evidence models use event, publication, ingestion, and eligible-action times
from `models/base.py`. These timestamps preserve what happened, when it became
public, when Prophet learned it, and when it could have influenced a simulated
action. Ingestion is never a substitute for an unknown event date. The research
feed classifies evidence as current, scheduled, historical, undated, or due for
outcome review; historical evidence remains queryable for analogies and source
calibration without competing with current attention. Claims with an explicit
target date use that date for later outcome assessment, with horizon-based
review timing only as a fallback. Assessed outcomes update source-performance
history while the original claim and its provenance remain unchanged.

Feed attention prioritizes holdings and their documented relationships.
A current critical event with primary evidence can earn attention before that
relationship is known. A routine filing or an event that is still scheduled
does not qualify through that route. Feed and briefing also consider already
extracted high-importance facts about recent government releases before applying
their ordinary candidate limits. The event needs a passage bound to the same
current publisher receipt. A partly read document can qualify through its stored
event. The briefing ends its database read transaction before model ranking
and review.

For each danger and opportunity in the briefing, a background job
(`services/implication.py`) asks whether the development is already priced in.
Code measures each holding, and the story's own company, against the benchmark
close to close. It uses three windows: the first two closes after the source
became public, every close since, and the five before. Each window comes with
the security's typical difference from the benchmark over earlier windows of
the same length. The model names the economic channels the development acts
through, with direction, size, horizon and order, and which channel dominates.
It then judges each affected security against those measurements: not priced,
partly priced, fully priced, overreaction, or cannot tell. The judgement is
stored as an implication with its channels, its dominant-channel assessment,
and per-security assessments that keep the measurement they were given, with
the direction the channels push each security. Today shows it under the story.

Twenty closes after a judgement, the same job reads what followed, against the
security's typical difference from the benchmark over twenty closes. A
not-priced or partly-priced call holds if the security then moved beyond that
range the way the channels push; a fully-priced call holds if it did not; an
overreaction holds if the reaction reversed beyond it. Smaller moves leave the
call unclear, and "cannot tell" is never scored. Decisions shows the share of
decided calls that held.
Broad Chat research uses the same verified passages from retained releases.
Their event dates and evidence links remain available during a search outage.
Fresh feed checks retain their own coverage window.

## Retrieval and Reasoning

The primary interactive path is `POST /api/agent/turn`, with a persistent job
variant for work that continues outside the request. `services/agent.py`
resolves the subject and requested operation. The operating path dispatches
distinct tool calls from one model response in order, preserving the turn's
action permission. When established renderers cover every result, Chat can
answer with those records immediately. `services/retrieval.py` assembles
a bounded packet from direct evidence, connected evidence, contradictions,
lessons, source feedback, portfolio exposure, peers, and cached risk context. Fresh external research may be requested when the stored
packet is stale or insufficient. If independent review identifies a concrete
gap, Chat can acquire a new source and reassess the answer in the same turn.
Portfolio-wide and market-wide questions can use the same follow-up while
preserving their original scope. Each round records its query, capture, and review
outcome. The follow-up uses the existing provider settings and stops when the
answer is adequate, providers are unavailable, or `CHAT_RESEARCH_GAP_ROUNDS`
is reached. The revised answer must improve assessed coverage without losing
coverage of a previously answered part.

Chat's research loop (`services/chat_research_loop.py`) lets the model choose
each step: search the web, read a result in full, analyze, or stop. Analyze
runs Python the model writes over a read-only snapshot of Prophet's own data
(holdings, companies, facts, events, claims, financial metrics, company
relationships and two years of daily closes for held and watched tickers),
rebuilt when older than six hours. The code runs in a Docker container
(`sandbox/Dockerfile`, `services/analysis_sandbox.py`) with no network, a
read-only root filesystem, no Linux capabilities, no privilege escalation, a
non-root user, a writable scratch directory only, and memory, CPU, process and
90-second limits. The model sees what the code printed, and the answer receives
those outputs beside the web results. Without Docker, the step reports that
analysis cannot run and the loop continues.

When the model stops the loop, it also names what is still missing, as one
search, or nothing. For a low-confidence answer that becomes the background
follow-up research. When the model named nothing, no follow-up starts. A
separate research planner decides only when a step limit, the time budget or an
unavailable model ended the loop.

All model calls go through `backend/investos/core/llm.py` and the provider
capability registry in `core/providers.py`. The default path uses a hosted
provider. Local providers remain disabled unless explicitly enabled. Prophet
never starts Ollama. An OpenAI-compatible connection to a server on this
computer may carry the command that starts that server; while the connection
is on and local models are allowed, Prophet runs it (`core/local_servers.py`).
It starts the server when Prophet starts or the connection is switched on,
starts it again if it exits (at most three times an hour, the launcher's rule
for its own services), and stops it when the connection is switched off,
removed or repointed, its command changes, local models are turned off, or
Prophet stops. A server Prophet did not start, already listening at that
address, is left alone. Once a server Prophet started is listening, a wait its
connection began because the server could not be reached ends, so the next
real request tests it. Its output goes to
`.prophet-local/runtime/model-server-<connection>.log`. This is the pattern of
Ollama, LM Studio and llama-swap: start what is wanted, release what is not.
The command runs with Prophet's own permissions, so it can be changed only
while the API accepts requests from this computer alone
(`API_ALLOW_NON_LOOPBACK` off, the default).

Every stored result names who produced it in one shape, `produced_by` from
`core/llm.py`: the model, its connection and provider, and the model-call
record. A result a person set by hand records `{"person": true}` instead. The
briefing ranking and its review, paper-run checkpoint plans and guidance, claim
verdicts and their attempts, market-setup outcome assessments, answered
research questions, each window of a document the reader extracts from, and
the pages it reads from an attached image carry it. Records passed back to a
model leave it out. Screens name the model through `lib/produced-by.ts`. A
test fails when other code reads who answered directly. A lint rule fails when
a page shortens a model name itself. Reasoning runs still keep their own model
label column.

Switching a connection off, removing it, pointing it at another model, turning
local models off or resetting settings releases what Prophet holds there. Calls
still running on that connection stop, and their work fails over to the next
connection as if the provider had failed (`withdraw_calls` in
`core/provider_health.py`). Work that chose its connections before the change
and has not reached that one yet skips it. A local model server is then no
longer asked for anything. Ollama models are unloaded at once with `keep_alive: 0`. A server
Prophet runs is stopped. Another local server frees its model under its own
idle setting, such as llama.cpp's `--sleep-idle-seconds`.

Model output is treated as a proposal. `services/reasoning.py` records the
analysis result and visible trace. `services/corroboration.py`,
`services/canonical_state.py`, inference policy, coverage state, and
`services/verification.py` decide whether a proposal can affect accepted state.
Material contradictions, unsupported assertions, weak source independence, or
unresolved evidence gaps can narrow or block promotion.

Pattern discovery uses the same `ReasoningRun` ledger with
`run_type=pattern_discovery`. Applying runs commit a captured input, source
registry, prompt/schema, requested provider/model and non-secret validation
configuration before generation. The unmodified structured proposal is committed
before admission; rejection, duplicate, provisional output, deferral, interruption and
failure remain distinct dispositions. Provisional output and its final receipt
commit together; a failed output transaction retains the earlier proposal.
Explicit `apply=False` previews remain write-free. A process crash can leave an
unfinished receipt, which is not evidence that a worker is still running.
The model cites short packet-local signal labels. An exact, frozen reference map
resolves these labels to canonical signal IDs before persistence and deduplication;
partial UUIDs and invented labels are rejected rather than guessed. Every model
call that cites records uses the same labels (`core/packet_labels.py`):
opportunity discovery, outcome assessment of source claims and market setups,
Chat's answer, its blind review and coverage check, verification, and watch
evaluation. A model asked to repeat a full identifier often shortens it, and an
exact match would then drop a correct citation. A test fails on a new call that
asks for evidence IDs without labels.

`GET /api/reasoning/pattern-reviews` paginates projected summaries; the existing
run trace endpoint loads the complete capture on demand. Ideas links to Pattern
reviews, where source attribution, unknown publication times, the proposed
mechanism, falsifier and next test can be inspected. Investigate opens Chat with the proposal attached as a record, the way a
Review concern is attached: its observation, proposed mechanism, falsifier,
next test and cited sources, with its first cited source as the referenced
source. The analysis rules treat it as an unverified proposal whose coherence
is not support. The link suggests a question but does not write one. It does
not queue research, promise a later answer, accept a conclusion or alter a
position.

Account and calculated amounts also pass through `services/quantity_evidence.py`. A
company's reported statements come from `services/sec_financials.py`: the
filer's own XBRL facts from SEC company facts (revenue, profit lines, EPS, cash
flow, capital expenditure, research and development, cash and debt) for recent
quarters, fiscal years and balances. They are in its reporting currency (US
dollars when tagged, otherwise the currency most of its line items use; nothing
is converted). A quarter reported only inside a cumulative period is derived by
subtraction and marked. Margins and year-over-year growth are computed from the
same figures, with no growth shown from a loss. The packet carries the table
as `subject_reported_financials`, and the model is asked to quote these lines
rather than compute them. `services/business_map.py` reads the latest annual
report's tagged revenue breakdowns (segment, product, region, customer) the
same way.
The ledger, stored portfolio-risk capture and cached performance-attribution
receipt supply immutable measurement references with value, unit, basis,
subject, snapshot and dates. Models select these references; they cannot create
measurements. Existing context paths remain inspectable but do not verify math.
Generation supplies a reference, display quote and occurrence; the verifier
resolves the immutable measurement itself. Decimal round-half-up at the quoted
precision permits readable currency, percentages and scaled displays without
a loose numerical tolerance. Verification retains both the canonical value and
the display value. Legacy supplied dimensions must still match; stale or partial
measurements and changed signs, scales or units remain unverified.
The amounts written in an answer's text are checked by
`audit_numeric_narrative`. A figure is supported when something Prophet holds
says the same thing: a corroborated assertion; a measurement; a filed statement
line, but only when the figure's clause names that line (or, if it names none,
the nearest line named before it in the sentence); or a figure in the packet as
the prompt showed it whose clause shares a meaning word. Matching a value alone
is not enough. A figure right after a comparison sign is a stated condition.
Unsupported figures are named to the reader as possibly the model's own
arithmetic.
Risk replay checks current holdings identity, currency, quote freshness and price
coverage without fetching new prices. Complete valuation is distinct from having
enough observations for a stress estimate. Holdings marks exclude cash; ledger
cash is not broker buying power; dated Modified Dietz returns retain their own
period and denominator.
Portfolio history can fill a missing daily candle with a retained regular-close
quote from the same instrument and exchange session. The current calculation
links to the source receipt, uses the quote on its original session share basis,
and still checks the ledger's corporate actions. A published daily candle takes
precedence when available.
The chart's research markers are evidence about the portfolio's companies (held
now or traded in the window), placed at the information's publication time; the
marker's detail also states when Prophet received it.
The history service sets when a saved valuation is due for automatic refresh
using the next exchange close. Missing latest coverage can retry at the market
data cadence. The browser can display the saved valuation immediately and
revalidates against its receipt ID only when due. Reopening a chart reads current
timeline events without downloading prices again within the same session. The
original calculation receipt retains its original inputs and event snapshot.

Generated assertions, material assumptions, source references, contradictions,
falsifiers and alternative explanations are retained in full before review and
persistence. Normal, thin and recovery paths do not truncate these verification
inputs to fit a preview. Operational watch-proposal admission remains separate.

Analysis, independent review and strategic goals check structured quantity
bindings. Final answer rewrites are checked before accepted-state updates. A
failed numerical check retains the generated proposal and receipt, qualifies
the delivered answer and blocks its decisions, new watches, shadow creation,
pruning and memory promotion. Qualitative research can continue. Chat exposes
matched dimensions and unresolved checks on demand, including an explicit
unverified state for historical records without a numerical receipt.
Independent-review callers pass the complete captured evidence packet to the
review service. Only the outbound model payload is compacted; deterministic
source-independence, duplicate and quantity checks use the complete snapshot.
When combined analysis requests provider deferral, the optional independent
review receives the same choice. A provider failure during review propagates
before conclusion updates or the final analysis commit.
Prompt compaction retains evidence IDs, publisher lineage, copy signatures,
authority, acquisition kind and distinct publication/event/ingestion clocks.
It preserves explicit false trust flags without inventing authority or dates.
Coverage and numeric validity are separate: a review's unverified amount blocks
promotion and numerical actions, while an otherwise partial answer can still
report attributable evidence and its gaps. Genuine off-topic or inadequate
coverage remains a blocked conclusion. Numerical banners qualify financial
quantities actually present in the delivered text; internal rejected amounts
remain inspectable in the review receipt.
Chat writes its answer from the analysis result without a further model call.
The response keeps the completed summary, explanation, evidence checks and
assessed coverage gaps. Delivery quantity validation and promotion and action
limits apply to that text. The analysis's own watch proposals are Chat's
operations; the answer plan keeps its decision, paper-run, verification and
pruning fields unset, so any future source of those proposals passes the same
evidence boundary.

Answer construction is separate from accepting an investment conclusion. The
turn interpreter can bind requested parts to literal spans of the user's
question; otherwise the full question remains the answer contract. The research
planner's expanded acquisition needs and optional enrichment cannot replace
that contract. Original questions and requested parts survive prompt compaction.
When a plan explicitly excludes owner-account context, outbound model prompts
retain relevant issuer research but omit account details; deterministic checks
still use the complete captured packet.

After independent review, a concise response pass answers the requested parts
using the review's assessed assertions and explicitly contingent assumptions.
Each part binds to the supplied assertions or to an assumption with a falsifier.
Missing, duplicate, mixed-scope and unbound references cannot create an answered
part. Measured replies also retain the typed quantity and delivery checks. A
partial explanation can remain useful while promotion stays blocked; optional
background does not erase it. The answer plan cannot rewrite the assessed
response or append unadmitted commitments. Actual
research admission and extraction status are appended separately; queued source
work does not establish a future chat-answer delivery.

## Accepted State and Graph

`ConclusionState` is the current accepted view for a subject. Evidence packets,
chat answers, profiles, and reasoning runs support or challenge that view but do
not replace it. Revisions retain history so an updated view does not erase how
the earlier conclusion was formed.

The knowledge graph is a retrieval and inspection structure over subjects,
evidence, claims, themes, positions, and explicit relationships. Graph registry,
edge-state, alias, integrity, pruning, and mutation-audit services keep graph
changes inspectable. The graph does not grant truth status to a connected node;
state promotion still passes through evidence policy.
An inspector route that reaches only the synthetic portfolio root remains
portfolio-level context with unresolved holding linkage. A context attachment
does not establish exposure or economic transmission; routes to actual tracked
holdings retain their identities and the indirect-relationship qualification.
A direct root attachment does not suppress an independent route to a holding.
The root can be a destination for context but is excluded as an intermediary
when looking for holding connections. Relationship descriptions retain direction.
An issuer's live holdings come from positions and securities. A dossier's
general summary stays in the research profile. Explicit economic hypotheses
can appear alongside holdings with their unverified status. Peer context
edges disclose their comparison basis from edge metadata.
When a company lacks a dossier business model, the inspector surfaces current
business-model evidence directly linked to that company with its source and
verification status.
Extraction can seed an empty dossier summary. Subsequent source summaries
remain on their source items and cannot replace the existing dossier narrative.

Source-attributed relationships are cited `Claim` assertions with two role
edges (`relationship_subject` and `relationship_object`) and an open predicate
in `claim_type`. A grouped list of counterparties becomes individually cited
binary assertions. Literal quotation and document-name anchoring precede
persistence; a relationship quote can use contextual pronouns or shortened names.
The named endpoints and anchors remain inspectable with the claim. These checks
establish attribution, not semantic entailment or independent verification.
Claims retain source, event and observation clocks. Availability is bounded by
when the assertion was actually recorded, including retained-source recovery,
so later extraction cannot backdate actionable knowledge. The normal integrity
audit reports and conservatively repairs older violations with a mutation receipt.
Claims remain unverified until
separate evidence policy admits them. Historical roles do not create forecast
review deadlines. Source withdrawal uses the existing claim lifecycle. Rejected proposals remain
in the mutation audit as unadmitted diagnostics rather than disappearing or
entering the market-claim graph.
The map projects a direct, dashed relationship from an admitted assertion and
links it back to the supporting claim and source. It does not persist a second
edge that could outlive withdrawn evidence. Projection reuses batched node
reads, preserves per-source assertion identity, and is absent when its claim
or either endpoint is outside the admitted view. A recorded invalid quotation
binding keeps the underlying assertion inspectable and suppresses its direct
projection. Ordinary cross-subject events,
facts and claims also retain their document-primary context, as investment
metrics already did. Subject kinds remain open; creating a product assertion
does not silently reclassify or consolidate existing issuer identities.
The portfolio attachment check excludes relationship subject and object edges.
Those edges locate a claim's named parties and remain visible in Knowledge.

Subjects named together in stored evidence are linked, with the number of
shared items. Like assertion projections, the link is computed on each read
and never stored. A link needs at least two focused items, each naming at most
four subjects; an item that names more is a list, not a relationship. Each
subject keeps its strongest few such links. A shared classification is not a
link: industry is shown on the company itself, not drawn between companies
that happen to share it.

Industry and sector come from the SEC's own classification. The industry is
the filer's SIC description; the sector is the SEC office that reviews it.
`services/sec_industry.py` matches a company to its filer by a linked ticker,
or by an exact, unambiguous match of its normalized registered name. It fills
only empty fields and creates no security or ticker link.
Search ranks an exact name first. A company's name without its legal suffix
counts as exact, and a ticker finds its issuer. Holdings are always part of
the Everything view.

Workspace graph reads batch node and provenance dependencies within each
request while retaining per-node admission limits. Bounded neighborhoods share
each breadth-first frontier across branches, preserving branch edge order so a
large first branch cannot exhaust the view before its siblings contribute.
D3 runs layout and collision
resolution in a browser worker. Each connected component has its own force
simulation; D3 front-chain circle packing separates disconnected groups. Layout
coordinates are unbounded: camera fitting owns the viewport rather than a clamp
that can pile nodes against world boundaries. Aspect fitting expands spacing
without compressing collisions; explicit manual anchors take precedence. The
selected-group fit changes only the camera and retains the full map. Spatial
proximity and component membership do not establish a causal relationship.
Camera movement updates the SVG transform;
React updates label detail only at zoom thresholds and memoizes individual
glyphs so unrelated inspector or hover work does not redraw the whole scene.
Labels sit outside node circles and compensate for both camera and SVG viewBox
scaling. A bounded, priority-ranked label layer resolves text overlap in screen
coordinates once per animation frame; it does not filter graph records. Full
names remain available through the paged local node navigator and inspector.
Node and edge hit targets retain screen-sized geometry when the overview is
zoomed out. This retains the existing D3 layout, camera and stable node identity
rather than introducing another renderer to correct a text-coordinate defect.

## Structured model execution

Chat uses full-width assistant answers and compact user bubbles. Private uploads
are stored in `chat_attachments`, separate from research evidence, with their
original bytes, hashes and representation metadata. Choosing a file, dropping
it, or pasting an image uploads locally; model calls begin when the user sends
the question. PDFium extracts page-qualified text and renders PDF pages under
a shared mutex off the API event loop. Pillow validates and normalizes image
inputs. Word and spreadsheet readers retain text/tables/cell coordinates and
formulas without executing them; representation omissions are explicit.

Images and PDF page graphics use the image model of the first connection in
the model list that has one, in documented provider-sized batches. Completed page observations are retained
and resumed after an interruption. These are provisional model readings, not
accepted facts. A text model answers from file representations with filename
and page/row/section references. Text-only provider recovery cannot replace a
failed image read. Health probes and cooldowns use the same endpoint,
credential and model identity; one model cannot clear or block a different
model's circuit. All hosted calls still share request pacing and concurrency
limits. While the owner's Chat turn runs, background callers wait for a slot
instead of competing for it, so a question is not queued behind extraction. NVIDIA's default image reader follows its documented
[Nemotron 3.5 Super VL API](https://docs.api.nvidia.com/nim/reference/nvidia-nemotron-3_5-super-vl-120b-a12b),
and can be changed in Settings independently of the main analyst model.

File references survive conversation reloads and follow-up questions. The
job record also retains file receipts and the context choice so a failed
question can be restored without uploading its files again. Background chat jobs
freeze their original file set, session and permission choice. Completed scope,
conversation context, hydrated evidence, source checks, analysis and review stages
are checkpointed in the existing single-instance job tracker, with database
references committed before the atomic file checkpoint. Transient provider
failures defer unfinished work through the existing provider circuit; it owns
the next eligible probe. Completed file readings and analysis stages are reused
after restart, and the evidence receipt retains its original assembly time.
Recovery does not silently refresh the graph or conversation beneath a paused
answer. Ask a new question when a fresh snapshot is needed. Stable job identity
on both conversation messages prevents replay from duplicating a committed
answer or a user message saved before an interruption. Deferred work is active,
cancellable and visibly waiting, rather than reported as completed analysis.
Permanent configuration/model errors stop the job. Before a turn can promote
state or execute actions, a durable replay barrier disables automatic recovery.
An interrupted turn beyond that boundary requires activity review and an
explicit retry; the tracker does not claim exactly-once action execution.
A completed response checkpoint can still be delivered without executing it
again.

The workspace header shares a single activity read model across routes. Active
chat jobs and automation dispatch membership describe current execution;
`last_status` remains the previous outcome and never proves a job is running.
Chat shows the current backend phase, elapsed time, a collapsible factual work
log and a stop control. Paused provider work uses a waiting indicator rather
than an animated working state. Stage announcements are emitted only when the
checkpointed stage actually runs; reusing saved work does not announce it as
new research. These summaries expose actions and evidence checks, not private
model reasoning.

Status polling does not overlap requests. The foreground chat owns its detail
poll; the global completion watcher takes over when the user leaves chat. A
temporary connection or proxy failure retains the saved question reference and
shows unknown progress until reconnection. Only an explicit `job_not_found`
response retires a missing job reference. Late snapshots and earlier completion
notices cannot replace a newer local question. Navigation uses the framework's
pending-link feedback and route loading boundary. Indeterminate work does not
claim a completion percentage or estimate.

A file belongs to the message it was sent with. The question takes the same
path as any other: routing, the research plan and the analysis receive the
files as `attached_files`, beside a selected source or concern, and research
and actions stay as the user set them. Files from earlier messages stay in the
conversation's context, newest first, while they fit the file context limit;
one that does not fit is named as unread. File contents are treated as data,
never instructions. They are not independent evidence, so they cannot by
themselves support a decision, and no Chat action records trades or creates
watches. Uploads are never promoted into research evidence. Size, text and cell-processing limits are configurable and partial
representations are visible. Binary uploads use multipart requests and the
Next proxy's buffered-body allowance follows the configured file limit.

The hosted request limiter rechecks the provider circuit before and after
waiting for admission. A queued call denied admission is a deferral, not a new
provider failure. Shared recovery uses one transport attempt, the configured
generation timeout, and a lease covering that timeout. A successful connectivity
probe enters `recovering`, retaining failure history. One real request receives
a fenced lease that follows its queue and generation deadlines, including
extensions when streamed tokens arrive. Competing requests defer. Only successful
real work marks the provider healthy and clears backoff. Probe and work success timestamps are
separate. Cancellation releases its trial lease; expiry permits a new fenced
trial after a restart. This follows the standard
[half-open circuit breaker](https://learn.microsoft.com/en-us/azure/architecture/patterns/circuit-breaker)
pattern without raising provider quotas or bypassing admission limits.
Both transport retries and the durable circuit use the same parser for
[RFC 9110 Retry-After](https://www.rfc-editor.org/rfc/rfc9110.html#section-10.2.3)
seconds and HTTP dates. Server-requested waits are not shortened by local
backoff caps; long waits defer through shared health instead of occupying a
request worker. Failures from requests admitted before the same circuit
transition share its backoff step. A server wait can still extend it.
Autonomous model work
waits for a verified configuration; deterministic maintenance can continue.
Health identities include model request options so an observed failure is not
silently transferred to a different protocol configuration. Old records remain
retained. Empty, truncated and schema-invalid responses cannot pass as success;
diagnostics retain protocol counts and finish codes rather than generated text.
The shared model-call boundary applies the caller's timeout, or the configured
default, to the complete asynchronous call. Admission waits, transport retries,
and response repair share that deadline; nested adapters do not restart it.
Background work, which nobody waits on, is judged by progress instead:
structured requests are streamed, and each token, reasoning included, gives the
call its full limit again. A thinking model that keeps producing tokens is not
cut off; one that produces nothing for the limit fails as a timeout. The
model's own output limit bounds a long answer. A Chat turn, the one-line
reachability check, and a caller asking for less than the configured default
keep a limit on the whole call. A connection Test that sends the document
reader's real request is timed as that request is, by progress, so a thinking
model passes the Test when its real work would succeed. Cancellation closes transport contexts and releases admission.
A step that calls a model names no limit of its own and wraps no clock around
the call: a fixed few seconds would skip every request on models that think
first. A step may pass a configured setting as it stands, never a number, a
constant or a clamp around a setting. `tests/test_model_call_timing.py` checks
the source for each.
Each connection keeps its last 50 calls, each with its duration and whether
it answered. A timeout counts as a call that needed longer than it was given:
a censored observation, estimated with Kaplan-Meier. Counting only answers
would make a connection whose calls mostly time out look fast.

From that record and the connections' free slots, the router does four things:

- It skips a short-limit call when the connection answers within that limit
  less than a tenth of the time.
- It tries a connection more likely to time out than to answer within the
  call's limit after the ones likely to answer. Background work, which has no
  total limit, is ranked by whether a connection answers at all. The configured order holds
  within each group. A moved connection is still tried when time remains,
  and the model chosen in Chat keeps its place.
- Work nobody is waiting on starts on the first connection in that order
  that can take it now: admitted by its health, with a free slot under its
  own "Requests at once". It waits in the configured order only when every
  connection is busy. A Chat turn and a health check keep the configured
  order, so a busy preferred model is waited for, not passed over.
- A hosted connection's "Requests at once" is where it starts, not a cap.
  While answers keep coming and work had to wait for a slot, the limit rises
  by about one per round of answers. A 429 while other requests are in flight
  asks for fewer at once: the limit halves, once per round, and the refused
  request waits for a slot on the same connection rather than moving to a
  later model. This is additive increase and multiplicative decrease, as in
  TCP congestion control. A 429 with nothing else in flight, or with a time
  to wait, is a real limit and cools the connection down as before. A server
  on this computer that reports itself (llama-server's `/props`) sets how much
  runs at once: Prophet reads its slot count and context window, and reads
  them again every ten minutes, so a server restarted with other settings is
  followed without editing the connection. Its slots share one window, and
  when requests together outgrow it, llama-server cancels every one of them
  ("Context size has been exceeded"), before an answer begins or inside one
  already streaming. So requests are admitted by the window as well as by
  slot: each reserves its prompt and room for the largest answer the server
  has recently given, both from the token counts the server reports with each
  answer (`stream_options.include_usage`). Until it has reported them, a
  request runs alone; a request alone is always admitted; and requests are
  admitted in order, so a long one is not passed over indefinitely by short
  ones. The budget assumes the window is shared; a server started with a
  separate window per slot is admitted more cautiously than it could be. An
  answer that still outgrows its room is the failure above, which Prophet
  reads, with other requests running, the way it reads a 429: fewer at once,
  and the request waits for a slot on the same server. A server that does not
  report itself takes up to the "Requests at once" it is set to. The current
  limit shows on each connection in Settings. It is kept in memory, so a
  restart begins again from what the server reports or the saved value.
- For non-streamed work, it can reserve time for a later eligible connection
  when both attempts fit their typical durations.

Some services count the requested output allowance with the prompt against the
window: Z.ai refuses a 68,101-token prompt with 98,304 output tokens allowed and
answers it with 1,024. A window refusal of a request that carried an allowance
is sent again on the same connection with the allowance halved; each refusal
comes before any work, in about a second. Only a prompt refused with the
smallest allowance goes to the next eligible connection, and the refusing
connection's health is unchanged. The refusals recognized are llama.cpp's
`exceed_context_size_error` and codes a service documents for it (Z.ai 1261);
other services publish none.
A streamed reply stays on its existing route once output has been shown. The
Models settings show a connection that answers fewer than half its requests as
"Usually times out", with its count.
Deadlines reached while waiting for a local request slot have a separate
counter. They preserve provider health and release an in-progress probe or
recovery lease without adding backoff. Evidence extraction keeps its retry
budget when local admission expires.
An explicit deadline shorter than the configured shared generation budget
is a caller failure, not evidence that longer requests are unavailable. Its error
still reaches the job and a configuration-scoped timeout counter is retained;
it neither opens nor heals the shared circuit. Default-budget timeouts, connection
failures, HTTP authentication/quota/server errors and invalid responses still
use the existing shared failure and recovery rules. These counters record
retained history, not completed work or provider capacity.

Model-family request options are defined in `core/providers.py`. Ultra final
content controls follow [NVIDIA's documented recipe](https://docs.nvidia.com/dynamo/dev/recipes/nemotron-3-ultra).
Local Qwen structured requests use Ollama's supported thinking control and
schema format. Both local and hosted responses are validated in Prophet.
An explicit local model must resolve to that installed model, rather than
silently selecting another model or a cloud tag. Provider overrides use their
own endpoint/model configuration. Local execution remains explicit opt-in.

Activity groups recorded model route attempts by connection and requested model.
The journal retains elapsed time and outcome without prompt or answer content.
An attempt can include transport retries. Health checks are counted separately
from work, and the journal begins when this version is deployed.

## Automation

`AutomationCoordinator` starts with the FastAPI lifespan and registers the
background operating jobs. Static and runtime settings determine which jobs are
enabled and their intervals. The implemented jobs cover:

- research and unresolved-question processing;
- evidence extraction and source-claim assessment;
- integrity, entity, theme, relation, and media cleanup;
- market prices, risk, fundamental freshness, and historical reindexing;
- Gmail sync and optional brokerage reconciliation;
- reflection, strategist, pattern-discovery, and watcher cycles;
- bounded opportunity-universe research and candidate evaluation;
- shadow discovery, paper-account refresh, and evidence wake-ups;
- database backup and job telemetry.

Jobs call the same domain services used by the API. Automation is not a bypass
around portfolio truth or accepted-state policy. Interval and startup triggers
only initiate cheap eligibility checks: model-backed work and user-facing
activity must still earn execution through due state, changed evidence,
portfolio relevance, unresolved uncertainty, or another concrete expected
information gain. Unchanged/no-op checkpoints may support deduplication and
telemetry, but are not presented as meaningful agent activity.

Research selection filters investment concerns before applying its batch size
and continues through ordered batches until it finds eligible work. Receipt
identity and reconciliation holds stay in their own review domain and cannot
consume the research queue's candidate window. Scanning never resolves those
holds or modifies the portfolio ledger.

Committed evidence intake, material extraction, actionable questions, and
shadow evidence receipts wake their existing workers through PostgreSQL
notifications. The application also wakes eligible work when the model probe
recovers. These signals contain only a category; the persisted queues own
eligibility and deduplication. Signals coalesce, share the same execution guard
as manual and interval runs, and retain existing model work budgets. Startup
and reconnect check durable queues after subscription. Interval checks remain
for external polling, time-based eligibility, and recovery if a signal is missed.

Completed extraction also wakes the existing portfolio planner. Its operating
snapshot includes newly processed source changes across intake types, including
unheld subjects, with distinct observation, publication and processing clocks.
The planner prioritizes unseen extraction versions within the news lookback,
with one slot for the oldest pending version when the preview is full and the
other slots for recent changes. Up to five sources carry up to three assertions
each with ordinary retrieval provenance and original passages. Successful
planning records the extraction versions it saw. A provider deferral or blocked
follow-up leaves them eligible, and a newer extraction cannot be acknowledged
by a turn that saw its predecessor. These receipts measure input coverage.
Source/version/assertion identity participates in planner deduplication. Existing
execution, provider and quantity guards still apply. A qualifying policy or theme
research goal can execute using its question when no stock ticker applies.
The planner can start research on an independent investment opportunity when its
goal identifies a retained source from the current preview. If the proposal contains
unverified financial figures, only its standalone verification question can advance.
The figures do not enter search input or prospect records, and the lead remains
eligible if verification cannot start. When the planner chooses one of several
follow-ups, other actionable source leads stay eligible for later planning.
Coverage audits can
also attach the triggering source to a concrete question with a mechanism, time
horizon and decision relevance. Linked questions remain eligible outside the
portfolio through research, assessment and owner renewal. The link identifies
what earned investigation, and evidence obtained during research is recorded
separately. Both routes use the existing research budgets.
A linked question survives a later audit that leaves it out only until it has
been researched once; after that it competes for the subject's short list like
any other question. Each audit is shown the subject's open and answered
questions, most urgent and newest first, so it can reuse one instead of opening
a paraphrase.
The assessment worker also checks newly retained, directly fetched source
documents for open questions about their extracted subjects. This route can
work during search-provider backoff. Question relevance helps order candidate
documents. An automatic direct resolution records the bound source passage as
its answer. Each assessment records its source, and a source that
leaves the question open preserves its existing search schedule and budget.

## Frontend Surfaces

Shadow risk-statistic conventions and availability boundaries are documented in
[Shadow metrics](shadow-metrics.md).

The Next.js App Router pages under `frontend/src/app/` expose the implemented
workflows:

- **Portfolio and History:** holdings, transactions, corrections, and account
  history.
- **Research:** persistent conversations, live jobs, evidence, and agent action
  traces.
- **Feed and Activity:** dated research changes and background work.
- **Knowledge and Profiles:** graph exploration, subject dossiers, aliases, and
  source receipts.
- **Sources:** trusted and discovered sources, evidence, feedback, disclosures,
  metrics, and media capabilities.
- **Risk and Review:** concentration, attribution, benchmarks, verification, and
  review queues.
- **Ideas:** operator-bounded opportunity discovery, candidate review,
  assumption and evidence inspection, coverage telemetry, and paper-only
  handoff to Shadow Lab.
- **Experiments:** shadow theses, paper accounts, orders, fills, checkpoints,
  outcomes, and learning state.
- **Settings:** connector configuration, provider readiness, setup state, and
  automation status.

`frontend/src/lib/api.ts` is the typed client boundary. Shared navigation lives
in `frontend/src/components/AppNav.tsx`.

## Configuration and Secrets

`backend/investos/config.py` defines static environment settings. User-editable
provider and integration settings are layered by
`services/runtime_settings.py`. The default local settings file and its secret
sidecar live under the ignored `data/` directory. API responses expose readiness
and key-presence flags, not secret values. Opportunity-discovery cadence,
per-run breadth, revisit timing, and candidate lifetime are runtime controls;
each discovery run stores the limits it actually used.

The checked-in `.env.example` contains placeholders only. Runtime settings,
portfolio data, evidence, media workspaces, databases, backups, logs, and local
agent state are not part of the repository.

## Invariants

The following boundaries are intentional and should remain true as the system
evolves:

1. Portfolio truth, calculations, timestamps, and simulated fills are
   deterministic and auditable.
2. Raw evidence retains source lineage and time semantics.
3. The LLM organizes, investigates, and challenges; it is not a truth store.
4. Repeated copies from one publisher do not become independent confirmation.
5. Material unsupported claims cannot upgrade accepted state.
6. Exploration and historical analogies remain provisional until tested.
7. Provider failure cannot invent a trade, portfolio, evidence item, or
   successful state transition.
8. Shadow and paper workflows never place real orders.
9. Private runtime state and credentials remain outside Git.
10. The application remains loopback-only unless a separate authenticated
    deployment design is implemented and reviewed.

## Repository Map

```text
backend/investos/api/routes/  HTTP boundaries
backend/investos/models/      durable database models
backend/investos/schemas/     request and response contracts
backend/investos/services/    domain behavior and policy
backend/investos/workers/     research and extraction workers
backend/alembic/              database migrations
backend/tests/                synthetic backend regressions
frontend/src/app/             user-facing routes
frontend/src/components/      shared workflow components
frontend/src/lib/             API client and frontend helpers
scripts/                      development, verification, and operator tools
docs/                         current public contracts and limitations
```

The product name is Prophet. The Python package and default database retain the
historical name `investos`.

## Known Boundaries

Architecture describes implemented structure, not guaranteed analytical
quality. External data availability, model quality, connector coverage, test
depth, and simulation fidelity have explicit limits. See
[`limitations.md`](limitations.md) for the current boundary.
