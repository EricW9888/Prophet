# Current Limitations

Prophet is a personal research system under active development. This document
records durable boundaries a reader should understand before running or relying
on it. Concrete improvement work belongs in GitHub Issues rather than in this
file.

## Local-Only Security Model

Prophet is designed for one user on a trusted machine. The backend enforces a
loopback and allowed-origin boundary, but the application does not implement a
complete multi-user authentication or authorization system. It should not be
published to the internet or used as a shared service without a separate threat
model and security design.

Runtime settings, credentials, portfolio data, mailbox data, evidence, media,
and backups are local sensitive state. Repository checks reduce the chance of
committing them; they do not replace careful secret handling or credential
rotation after exposure.

The frontend can be installed as a PWA from a secure origin, but this does not
change Prophet's security model or make the application safe to expose publicly.
Its service worker caches only a static offline notice and app icons; it does not
cache portfolio, evidence, chat, source, or API responses. Private access from
another device is supported only through the loopback-preserving, identity-gated
Tailscale Serve boundary documented in [Private access](private-access.md). This
remains owner-only access rather than a multi-user authorization system.

Opt-in Web Push notifications contain generic advisory text rather than
portfolio details. Delivery depends on the browser and operating-system push
service, network availability, the Prophet host remaining online, and the
background dispatcher running. A notification is a prompt to inspect current
state, not proof that a condition was interpreted correctly or delivered at an
exact time.

Browser alerts while Prophet is open do not require a Web Push sender contact.
They reuse the generic watch-event outbox and a local device opt-in. The browser
must keep the page running; suspended or closed mobile pages cannot rely on
this polling path. Background Web Push remains a separate subscription and
host setup. Neither mode guarantees delivery. Every alert stays in Prophet's
alert list (Activity menu and Activity page) whether or not it was delivered.

## Knowledge Map

The map visualizes stored relationships, not importance or proven causality.
Connected groups follow actual edges; proximity, edge length and group size are
layout properties. Separate issuer records can remain separate until identity
is verified. Overview labels are intentionally bounded; the navigator and
inspector retain full names. Manual anchors take precedence over automatic
packing, so conflicting pins can require manual adjustment or a layout reset.
Large, densely connected groups still require zooming or a focused view.
A "named together" link means repeated co-mention in stored evidence, not a
business relationship. Separate groups mean Prophet holds no evidence connecting
them; the map does not invent links to join them. Industry is recorded only for
SEC filers matched by ticker or by an exact registered name.
Portfolio attachment checks inspect direct and one-hop paths. An unresolved
result describes that bounded check; longer paths or unresolved identities may
still connect the subject to holdings.
Dashed, source-attributed relationships are projections of inspectable claims.
Document name anchors and a matching quotation do not establish that a model correctly
interpreted the predicate, negation, dates or entity identity. Model confidence
is not verification, a relationship does not prove a market transmission
mechanism, and assisted recovery is not autonomous detection before an event.
Unverified relationship claims remain available as investigation leads and
do not count as corroboration. Feed uses actual held weights for measured
portfolio exposure; a related issuer can still surface through a research lead.
A completed extraction pass is not a claim of exhaustive relationship coverage;
generation budgets and model interpretation can still omit material connections.
New extraction records retain contiguous source-window coverage and resume unseen
text, while legacy completed records can have unknown coverage. Submitting every
stored text window does not establish exhaustive recall or reconciliation across
distant sections, and does not cover material absent from the stored representation.
Legacy URL/research records may contain only a previously stored prefix; reading
that prefix completely does not recover missing page text. Acquiring a new source
version is separate work, and completed legacy records are not silently replayed.
Long sources require more model calls; this change does not establish a latency
improvement. Explicit relationship/relevance repair advances one window per call
and reports remaining coverage; it does not silently start an unlimited replay.
Source quotations are locators, not truth or entailment checks. New audit
anchors distinguish missing, ambiguous, changed-source and changed-assertion
states; older records may have no anchor. Surrounding quotation context is
bounded and can omit distant qualifications. Retaining a quotation does not
guarantee that the model chose the right passage, interpreted it correctly or
reconciled a correction with every earlier assertion. Existing source and
promotion checks remain necessary.

## Data and Connector Coverage

Numerical evidence checks compare literal quantities and model-selected metadata
with supplied deterministic measurements. They do not prove that every sentence
uses a value with the correct natural-language meaning, or recognize every
spelled-out amount, date format, language or hypothetical trade level. Exact
matches do not establish a common account identity or validate source-reported
issuer figures. Unsupported, partial, stale or missing account measurements are
not zero. A source-corroborated company figure still depends on the separate
source and scope checks; numerical receipts are not a universal fact checker.

Displayed position marks require retained quote provenance; a legacy cached
price or last trade does not establish a current quote. Existing rows are not
backfilled with invented receipt dates. Long common shares, ADRs and ETFs with a
matching USD quote and recorded share basis can be marked; other instruments,
currencies, unavailable timestamps and stale quotes remain explicit gaps.
Freshness uses the existing portfolio policy. Source and observation times are
available in the holding's quote hint; even a usable retained quote is not a
promise of a live or executable price. A partial priced subtotal excludes the
unpriced holdings and is not full account equity. P&L uses recorded cost basis,
not an independent broker tax-lot reconciliation. Quote receipts retain the
latest observation; they are not a complete historical tick archive.

Chat can read PDFs, common raster images, DOCX, XLSX and UTF-8 text formats.
File/page citations and matching amounts do not establish a common account or
snapshot identity. File interpretations are provisional, not portfolio
reconciliation; per-record arithmetic and aggregate account state are different
claims.
Background chat questions can wait through temporary model failures and resume
after a single-backend restart. This is not a distributed job queue or a
provider-capacity guarantee. Completed text-analysis stages reuse their original evidence snapshot,
whose assembly time remains in the receipt; resuming an old question is not a
new current-events check. In-progress work can repeat if interrupted before its
checkpoint. Once state promotion or action execution may have started, the turn
is not automatically replayed. Permanent provider errors still require
correction and an explicit retry. A long outage can leave a question waiting
until capacity returns or the user cancels it. This recovery does not increase
provider capacity or establish research accuracy or unattended throughput.
Work indicators report backend state and stage summaries, not proof that useful
research was produced. They are polled snapshots rather than a token stream or
completion-time prediction. Waiting work may remain paused indefinitely during
a provider outage; connection loss makes its current progress unknown.
Question-part and assertion bindings check identity and admitted evidence, not
universal semantic entailment or exhaustive understanding of the request.
Reported evidence and conditional explanations remain distinct from verified
investment conclusions. A research plan can misinterpret context, and a model
can attach the wrong meaning to a real source. These require held-out outcome
evaluation; a structurally valid answer is not automatically correct.
This does not imply support for arbitrary binary formats, executable files,
encrypted documents or all embedded Office objects. Visual reading requires a
supported, configured hosted image-reader model and shares provider availability
and request limits. Scanned text, small print and charts can be misread; page
observations and answers remain provisional. Formulas are shown without being
executed. Large or partially extracted representations disclose their limits.
Original uploads stay private on the Prophet host; a database-only backup does
not contain the separate file-storage bytes.

Gmail or IMAP ingestion depends on the configured mailbox scope and the formats
of broker messages received. Optional Plaid support depends on institution and
product coverage. Neither path guarantees that every transaction, correction,
or corporate action will be available or normalized correctly; reconciliation
against broker records remains important.

Research discovery depends on external services, websites, and rate limits.
Prophet supports an explicitly configured SearXNG endpoint and Tavily fallback;
it does not operate a search index or start SearXNG itself. Metasearch results
can be incomplete or noisy, while direct source pages can block automated
retrieval. Search is source discovery, not a complete market-data or retrieval
solution. Market prices and public web results may be delayed, revised,
unavailable, or unsuitable for point-in-time backtesting.

Publisher-feed intake adds a cheap current-world input, not an exhaustive news
wire. Feeds can omit events, update old entries, lag publication, or block page
fetching. Publisher dates are metadata estimates; discovery time records when
this instance observed a version. Intake continues during model outages, but
source extraction, relevance assessment, causal analysis and any alert can still
be delayed. A retained headline or fetched page does not establish correctness,
independent corroboration, portfolio impact, or advance usefulness. Pending and
failed leads remain visible; complete attention coverage and investment value
still require end-to-end validation.

An evidence-change wake-up and a populated planning preview do not establish
that the planner recognized the most important development, investigated every
implication, or delivered a timely alert. Preview limits and source/extraction
failures remain coverage limits. Owner notifications currently follow durable
watch/reminder state transitions; new-story materiality and unsolicited owner
attention still require separate end-to-end qualification.

Opportunity discovery currently inspects an operator-approved security universe
in bounded batches. Its run history records inspected subjects, skips, failures,
provider attempts, and estimated metered credits; it does not establish that the
whole investable market was searched. Candidates remain provisional until a
person reviews them or explicitly starts a paper-only shadow experiment.
The universe can be built additively from manual entries, holdings/watchlists,
active equity securities with entity research profiles, and each stored
benchmark's latest constituent snapshot. Import previews expose eligible,
already-present, missing, and skipped counts. Imports do not remove, re-enable,
or reprioritize existing members, and they are not a claim of complete exchange
or global-market coverage.
An optional broad U.S. scope adds Nasdaq-listed and other U.S. exchange directory
metadata. These are listing records, not a complete issuer ontology or evidence
of investment merit. Conservative instrument-label classification leaves unknown
types outside automatic company research; depositary shares retain their distinct
instrument type. A listing's disappearance changes directory presence, not broker
truth or an existing research decision. Directory rows and prepared subjects have
separate counts; only bounded batches reach investigation. Failed or stale source
checks, preparation errors, exclusions and unexplored listings remain visible.
Directory publication clocks are retained as publisher metadata; observation time
does not establish historical availability. Current directory data cannot supply
a missing point-in-time universe for a historical benchmark.
Each new discovery observation fixes its expected relative direction, horizon,
evidence packet, and evaluation policy before the outcome is known. Later
evaluation uses stored adjusted daily closes, the configured broad-market
benchmark, and cash as controls. This measures one return outcome; it does not
prove that the causal thesis was correct, that the trade was executable, or that
the historical price provider will never revise its data.

Discovered PDF links contribute readable text with page markers. Visual-only
pages require separate visual reading. Discovered YouTube videos contribute
public captions when available. Automatic URL intake captures this text without
running the optional audio or frame passes.
The dedicated YouTube investigation uses available captions first and may request a deeper pass
when the representation leaves a material question unresolved. An operator may
explicitly enable a free local audio adapter backed by the `yt-dlp` that
comes with Prophet and separately installed `ffmpeg` and OpenAI Whisper CLI. Tool availability, model download,
source access, duration, size, timeout, language, and speech quality can all
prevent or degrade extraction. A separately enabled Tesseract adapter can read
text from bounded frame samples, but it does not interpret chart geometry,
expressions, product demonstrations, motion, or every intervening frame. A
requested visual pass that cannot run is reported as unavailable rather than
silently treated as covered.

Periodic channel review is bounded, uses the included `yt-dlp`, and applies only to
operator-trusted YouTube sources. Upload metadata is provisional discovery, not
evidence. Automatic transcript ingestion is separately bounded, can fail or be
disabled, and never implies that every upload was discovered, watched, or fully
understood.

## Analytical Reliability

Presentation language support covers navigation, language controls, evidence
translation views and selected newly generated summaries. Other UI and
deterministic fallback text remains English. Machine-translated derivatives
retain source-version provenance and protected-span checks, but those checks do
not certify semantic fidelity. Original evidence and accepted conclusions remain
unchanged. See [Presentation language](presentation-language.md).

The model can misclassify a subject, omit a material driver, misuse context, or
produce an incorrect synthesis. Deterministic promotion and corroboration rules
reduce unsupported state changes but cannot guarantee that an accepted view is
complete or economically correct.

An analysis the model runs in Chat's sandbox is only as correct as the code
it wrote and the snapshot it read. The snapshot can be up to six hours old,
covers prices only for held and watched tickers, and inherits any wrong
company attribution in stored knowledge. The answer reports what the code
printed; it does not verify the method. Analysis needs Docker, and container
isolation narrows but does not remove the risk of running generated code.

Historical analogies, pattern hypotheses, source scores, sentiment, ownership
signals, and inferred relationships are investigation aids. They are not
predictions or independent proof. Material decisions require inspection of the
underlying dated sources and contrary evidence.

A priced-in assessment compares a measured move with what the model judges
the development implies. Prices move for many reasons. A move over the same
days is not shown to be caused by the development, and the typical-move
comparison only says whether a move stands out from ordinary variation. A
development received rather than published at a known time is measured from
when Prophet received it, so part of the reaction can be missed. A priced-in
call scored as held or not held reflects the price over the following twenty
closes, which other news also moves; it is a track record to read over many
calls, not proof about any one development.

Pattern-discovery receipts retain proposals, including rejected and duplicate
ones, only from deployment of that feature onward. Previously discarded model
output cannot be recovered. A model's confidence score is uncalibrated; passing
the configured threshold does not verify causality, profitability or predictive
skill. Captured source signals record what Prophet observed at capture, not
proof that it had those observations before a historical market move. Unknown
publication times stay unknown. Requested model identity is recorded; provider
defaults and mutable model aliases do not establish immutable model weights.
Retaining a proposal makes later evaluation possible; held-out decision and
outcome calibration remain necessary before claiming investment effectiveness.

Opportunity discovery covers only the operator-defined investable universe and
the subjects reached within each bounded run. A candidate rank is a provisional
comparison among inspected subjects, not proof that Prophet surveyed the whole
market or found the best available investment. Provider limits, stale sources,
failed fetches, model omissions, and the configured revisit interval can all
leave relevant opportunities unseen. The Ideas workspace exposes those coverage
limits and keeps assumptions separate from source-backed evidence.

Search-result snippets are retained as provisional discovery history, not as
evidence. They can be incomplete, stale, or misleading and cannot corroborate a
claim until Prophet fetches attributable source content. Likewise, a source
marked trusted by the operator is still fallible: Prophet may recommend a trust
review when later outcomes degrade, but it does not silently replace that
explicit choice.

Prophet does not expose a provider's hidden chain-of-thought. It stores concise
reasoning summaries, assumptions, evidence references, challenges, and action
traces that can be inspected without presenting private model reasoning as an
audit log.

## Portfolio and Simulation Boundary

Prophet is not a broker and never places real orders. Shadow experiments and
paper accounts are local simulations. Their fill, timing, liquidity, fee,
corporate-action, and market-impact models are intentionally simpler than a real
venue. A profitable simulated result is not evidence that the same trade was
executable or would have produced the same return.
The paper broker fills market day orders for long positions only: a sale is
capped at the shares the paper account holds, and a purchase at its cash and
per-order limits. Fills use the reference price plus a fixed slippage (5 basis
points by default) and a fixed fee per order. Shorting, margin, options, limit
and stop orders, partial fills and order-book depth are not modelled.
Simulate puts completed, failed, skipped, and superseded runs in Finished runs
automatically. Earlier archived runs appear there too, with their receipts and
direct links. Paper accounts and runs still in progress appear in Active runs.

Portfolio attribution is only as reliable as the transaction ledger, cash
flows, corporate actions, price history, and selected measurement window.
Portfolio history restores split-adjusted closes to the share basis of each
session using reported split events. Live valuation and risk checks flag a
reported split when held shares lack a matching ledger action. The provider's
event coverage and the portfolio's recorded acquisition history still determine
what can be verified. Market-data reports do not create ledger transactions.
A broker email without a split's effective time creates a reconciliation item.

Daily portfolio risk advisories replay a small sample of simultaneous historical
returns under current holdings. They do not predict crashes, bound future loss,
model intraday news or establish a calibrated alert policy. Missing/stale or
unsupported exposure prevents a budget verdict. Current adjusted provider
history is not a historical original vintage. Alerts require an explicit owner
budget and a running host; push is opt-in and service acceptance does not prove
the owner saw it. See [Portfolio daily-risk advisories](portfolio-risk.md).

## Verification Depth

The backend has a substantial synthetic regression suite and a branch-coverage
floor, but external connector behavior still requires credentialed integration
checks. The frontend has targeted DOM component regressions for receipt identity,
presentation-language races and translation deadlines, plus utility tests,
linting and production builds. It still requires real-browser verification and
does not have a comprehensive interaction or visual-regression suite.

Several central backend services and frontend pages remain large. Their tests
protect behavior, but concentrated modules increase review cost and make
incremental decomposition worthwhile.

## Project Support

The public repository is the canonical development repository, but Prophet is
not a supported distribution or hosted product. The current `main` branch is the
only maintained code line. See `SECURITY.md` for reporting and deployment
boundaries and `CONTRIBUTING.md` for the source-availability and contribution
policy.
