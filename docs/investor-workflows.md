# Investor workflows

Today opens the briefing, Feed shows arrivals, and Activity records work and
failures. Portfolio owns holdings, ledger history, exposure and decisions. Chat
handles investigations. Research holds Sources, Knowledge and Ideas. Review is
where a concern can be inspected or challenged. Simulate shows paper runs and
their outcomes. Settings owns setup, connections and system status.

Today considers recent market developments across issuers. Holdings inform
ranking alongside broader economic significance and decision timing. One
development can link to related reporting without counting each article as a
separate event. A conditional implication links to the retained source passage
behind it. A second model pass checks the grouping, economic reasoning and next
question against the retained evidence before a ranking is published. A next
check can be useful when an economic effect remains unclear.

Each story offers an action. **Investigate** opens Chat with the story's source.
**Track** starts a watch on the story's company for the answer to its next check;
each new source about that company is checked against it, and the watch appears
under Chat's **Watches**. **Not relevant** removes the story and it is not offered
again. Prophet counts the stories shown and the share that led to an action.
Asked in Chat what needs attention, Prophet answers from the same ranked
stories. Asked what is coming up, it lists the portfolio's dated events and the
investor's own watches; a paper run's watches stay with that run in Simulate.

Workspace navigation and task surfaces use the available window width with a
shared gutter. Reading areas, forms and dialogs can still constrain their own
line length. On wide screens, drag the Knowledge inspector or Chat sidebar
divider, or focus it and use the arrow keys. Double-click the divider or press
Enter to restore its default width. Each pane can collapse and keeps its layout
in that browser. On compact screens, the Knowledge inspector stacks below the
map and Chat uses a compact workspace drawer.

The Chat sidebar separates **Chats**, **Autonomous**, and **Watches**. Chats are user
conversations and their drafts. Autonomous contains saved background findings
with their trigger and evidence, and opens independently of the current draft.
The latest finding for each subject is visible first; earlier reviews remain searchable.
Discussing a finding prepares a new chat without sending it. Watches are
conditions still being monitored. Activity remains the dated receipt for work,
deferrals, and errors.

| Task | Starting surface | Context and next action |
| --- | --- | --- |
| Establish portfolio truth | Settings, Positions, History | Configure a scoped connector, inspect imported receipts and identity reviews, then reconcile holdings and cash against broker records. Setup readiness does not certify external reconciliation. |
| Review the day | Today, Feed | Inspect changes, relevance and review items. Follow the subject or source record. Source event and publication times stay distinct from ingestion time. |
| Investigate a question | Chat | Carry the subject, saved concern or evidence into a question. Inspect the answer's sources and remaining gaps before accepting a conclusion. |
| Assess a source | Sources, evidence receipt | Inspect origin, source text, processing stage and provenance. Retry a failed stage or review trust. Quarantine retains a receipt while excluding it from investment knowledge. |
| Understand mechanisms | Knowledge, subject profile | Follow focused neighborhoods, source-backed relationships, contradictions and history. System bookkeeping is progressively disclosed. |
| Check conclusions | Review, Decisions | Inspect evidence and verification outcomes before recording a decision. Retained analyses, critiques, accepted views and investment decisions have distinct meanings. |
| Monitor a hypothesis | Chat → Watches, Activity | Inspect the monitoring condition, evaluation state, source times and deferrals. |
| Learn from a paper outcome | Simulate → Finished runs | Open the run and compare dated observations with its frozen baseline. Inspect the decisions, fills and retained lessons. A retry starts a new run. |
| Recover unavailable work | Activity, Settings → Status | Find the affected job and whether it is waiting, failed or needs configuration. Open related receipts and provider details from there. |

The Portfolio watchlist includes open holdings and explicitly tracked names,
one row per security. Its order is a workspace preference and does not change
ledger positions, watch conditions, or research priority.

Portfolio performance replays active ledger transactions at exchange-calendar
closes and applies the current downloaded price vintage. Its range controls
cover up to one year, with separate holdings value and gain/loss views. Gain
uses the existing Modified Dietz cash-flow treatment from the first complete
value in the range. Trades and cash flows, received research evidence, and
triggered watches share a searchable timeline and event-type filters. Selecting
an entry selects its chart marker and exposes the original record. Each marker
carries its kind's letter as well as its colour. Research evidence, the most
numerous kind, starts unticked on the performance chart; its count stays beside
its filter. Markers that would overlap at the chart's width become one marker
with a count, coloured by its most decision-relevant kind (trades, then alerts,
then research); choosing it lists those events. The event date records
activity and does not establish the cause of a market move.

Each calculation keeps its response, prices, ledger inputs, calendar version
and source hash in an immutable attribution receipt. The UI displays a saved
calculation while refreshing prices. Unsupported instruments, missing quotes,
ledger mismatches and unverified historical share basis produce gaps. Cash is
excluded from this curve. Independent broker statements supply account equity.
Info buttons expose short explanations on hover, keyboard focus and touch.

Recorded holdings value history shows one point per observed price session, using
the newest complete capture for that close. A known session with only partial
captures appears as a gap. A capture with no common price date has no place on
the close timeline. Each point links to its retained receipt and shows when the
holdings were captured. Values exclude cash and use the positions known at
capture time, so changes can reflect trades as well as price changes.
Risk's what-if still requires full coverage in the latest capture.
Simulate shows retained paper equity at checkpoints. Fill and decision markers
use their own dates without assigning them an unobserved equity value.
Hover over a chart to inspect the nearest dated observation. Click or tap to
keep its details and receipt in view. Keyboard users can tab to the chart and
use the arrow keys to change the selection.

Simulate separates the run's recorded starting account, decision horizon and
guidance mode from the hypothesis that prompted the test. Expand the setup
record for starting balances and the original policy and trigger, or expand
the evidence to inspect assumptions, risk controls, and point-in-time sources.
Manual paper accounts keep the opening cash mark when available and append
observed account valuations with matching, dated USD quotes. Repeated inputs
do not add another point. An incomplete valuation leaves the last mark in
place. A ledger rebuild marks earlier valuations as superseded; manual marks
are never used to calibrate an autonomous experiment.

**Broker account equity** in Portfolio accepts a dated USD statement for the
full account represented by the ledger. Preview and save its reported equity,
cash and holdings. The chart plots equity where holdings and cash reconcile
through that time. Missing cash, unsupported transactions and mismatches show
gaps. Statement receipts preserve the original comparison. The current chart
rechecks against settled ledger activity, so corrections can change the
displayed coverage. Ledger markers open the recorded transaction or cash
receipt. Holdings value and cash-flow-adjusted performance remain separate
views.

Every surface must distinguish its initial load from an observed empty result.
A failed refresh retains the last loaded state with a visible stale/degraded
message and a retry action. Secondary failures disclose which information is
unavailable while preserving usable primary data. An action failure stays near
the action and does not erase unrelated loaded evidence. Unknown, skipped and
quarantined stages do not receive a completed-work success indicator.

Sources and Discovery load the active view's reads independently. Settings,
History, Risk, and Simulate retain primary content while secondary reads finish
or report a failure. Knowledge builds each scoped view in one backend read,
then calculates node positions off the browser's main thread. Selecting a node
loads its inspector separately. Resizing the inspector changes the visible
canvas without rebuilding the graph or resetting its camera.

Knowledge starts with a searchable library of the broader **Research map**;
selecting a record opens its focused neighborhood. Search covers stored
knowledge beyond the loaded map and returns up to twelve ranked matches. The
full canvas is optional. The optional **Holdings lens** changes the starting
subjects, not the discovery universe. Both maps
show bounded stored neighborhoods rather than every known record. Filters
preserve record identity: matching labels do not establish duplicate companies,
claims or metric periods. Unconnected records remain in Browse and search;
selecting one opens its neighborhood. The canvas can include them explicitly.
The metric inspector separates source value, unit, currency, period and as-of
date, with original record fields and citations available for inspection.

Knowledge lists all open holdings, including those without a saved research
profile. A broad portfolio update checks recent stored evidence by holding and
makes bounded external checks of the market, relevant industries and material
holdings. The answer's coverage receipt distinguishes the holdings roster,
explicit links in the selected evidence, and provisional external candidates.
The question planner declares whether coverage should span the current portfolio
or stay specific to the question. That scope controls both stored retrieval and
external checks. Detailed wording does not narrow a whole-book review through
a fixed vocabulary test. If planning is unavailable, an explicit portfolio
update retains bounded market, industry and material-holding checks; historical
comparisons and opportunity discovery retain their separate routes.
An issuer label with a ticker resolves to a catalog entity only when the name
and symbol agree. The audited entity cleanup uses the same check for old labels.
When identities are consolidated, equivalent links keep their canonical
relationship and audit the retired link; links that would point back to the same
subject are recorded in the audit instead of creating new graph connections.
The live work log records observable stages. Native PDF, image, DOCX, XLSX and
UTF-8 attachments retain private original bytes and file/page receipts. Each
file shows on the message it was sent with and stays available to later
questions in that chat. A file question uses the portfolio, stored evidence and
research like any other question. Legacy inline text remains a one-turn input.
File readings are provisional; they cannot reconcile portfolio state or
establish account identity merely from matching amounts. Eligible file questions wait through temporary provider outages and
resume after a single-backend restart without repeating committed messages.

Activity keeps successful routine price, risk and backup refreshes behind
**Include routine refreshes**, so those receipts cannot push research,
deferrals or failures out of the default catch-up feed.

Review shows a claim's target date separately from when its review became
eligible. Late discovery can inform outcome learning using dated evidence
without backdating Prophet's knowledge. A pasted broker statement can be
previewed before adding discrepancies to Review. Paper simulation measures each
account against its own starting value and excludes a run that began after the
planned close from lesson calibration.

Diagnostics, provider details and provenance belong behind disclosure controls
when they are not needed for the immediate decision. Source links retain evidence
identity; subject and time context must remain explicit when crossing surfaces.
Translations are labeled, versioned presentation derivatives with an unchanged
original, as defined in [Presentation language](presentation-language.md).

The daily Portfolio surface puts its attention queue and holdings before
research activity and system details. Operational receipts, research-question
history and paper-run counts remain available in disclosure panels. An empty
queue means no reviews are currently queued; it does not establish complete
coverage or an absence of portfolio risk.

Review producers record a purpose separately from the subject and queue owner:
`investment` for evidence, questions, views and paper outcomes; `portfolio_data`
for receipt identity, posting holds and broker reconciliation. A position may
have both kinds of concern. Portfolio shows investment attention and a visible
counted link to portfolio data reviews; those holds remain unresolved until their
own review completes. This separation never lowers priority, links a receipt,
posts a transaction or certifies balances.

Review offers All, Investment and Portfolio data views. The API filters by
`domain` before deterministic pagination and returns counts for both domains;
omitting the filter still returns all active reviews. Exact concern lookup is
independent of the filter, and changing views preserves a prepared challenge.
Dashboard `review_queue` and `review_queue_total` describe investment work;
`portfolio_data_review_total` and `portfolio_data_review_type_counts` describe
the data reviews. Today and Portfolio link brokerage email identity checks
directly to receipt comparisons. In Review those checks have their own paging
and confirmation flow, so they cannot crowd out holding and cash discrepancies.
The queue page supports `exclude_item_type` before pagination and keeps the
unfiltered domain counts available for navigation.

Review lists decisions the person makes. Some queued items are work Prophet
does itself: open research questions and holdings whose view its research is
still forming, source claims its outcome assessment settles, and checkpoints
of paper runs it started. Each item carries `acted_on_by` (`owner` or
`prophet`). `acted_on_by` on the queue page filters before pagination, and the
page reports `prophets_work`, the count of Prophet's items in the view. Review
and Today's Waiting for you ask for the person's decisions. Review links to
Prophet's work as a separate view, which also holds its research question
backlog, and the dashboard's `review_queue_total` counts only the person's
decisions. Unfiltered, the queue lists the person's
decisions first.
Migration `d9f6b3c1a854` backfills recognized receipt types and the existing
position-reconciliation producer format without changing identities, priorities,
statuses or evidence. Unknown legacy concerns remain investment-visible rather
than disappearing through an inferred classification. New producers own the
stored domain; runtime presentation never classifies a review by its prose.

Refreshing the queue replaces only pending computed reviews owned by that
refresher. Connector, reconciliation and unclassified legacy concerns retain
their IDs, and a review already in progress takes precedence over a newly
computed duplicate. Migration `c8e5a2b0f743` adds ownership without deleting
records; it recognizes existing generator type/format pairs and conservatively
retains unknown legacy reviews.

Review records carry resolved subject, profile, original-receipt or paper-run
identities through the API. Queue IDs, position IDs and profile IDs are distinct;
missing records retain their concern without an invented destination. A position
review uses its own profile when available, then its security's entity profile.
Its research and verification actions keep the original position subject even
when the linked reading profile belongs to the underlying company.
Mailbox reconciliation reviews store an explicit original-evidence reference
separately from their deduplication key. Their title and receipt action use that
reference; the review ID, posting hold and ledger remain unchanged. Migration
`e0a7c4d2b965` backfills direct receipt IDs and exact unique legacy producer keys.
Conflicting or missing legacy receipt mappings remain unresolved, with no guessed
account or original.
The Review surface progressively loads concerns in priority order with an
explicit total, including concerns beyond the first API page. A linked concern
is resolved independently of that page. Mailbox identity concerns explain
the posting hold and direct the owner to receipt comparison in Data Connections.
Receipt comparison lists every pending identity through counted, searchable
pages ordered by attention and recency. Original message content loads only
for the selected comparison. Ledger-linked incoming receipts cannot be rebound;
their recorded transactions remain directly accessible. Attention refresh can
reconstruct a missing concern from a pending receipt hold, but an existing
resolved or dismissed concern prevents reconstruction. Ranking and pagination
never resolve identity or post ledger activity.
Holdings and tracked names open a new chat with their position attached. A link
never types a question into the box: a question it suggests appears above the
box as "Suggested: …", and choosing it fills the box.
Profile facts and claims link through their source item to the unchanged receipt;
nodes without that provenance say so explicitly.

Investigate this concern opens Chat with an empty box and the exact Review
record attached. The card reveals why it was raised and the suggested check.
Sending a question captures that context and its original evidence link with the
turn, so a saved conversation can still refer to it after the queue moves on.
Prepare a challenge opens the Review record and selects its subject. The
question box starts empty; the concern is sent with the request as context, and
an empty box re-checks the current view. Verification starts when the user
submits the form. A routine refresh preserves the IDs of
unchanged computed concerns. If a linked concern has left the queue, Review
shows that state and Chat can continue from a concern it already captured.

The interaction choices draw on subject-scoped alert navigation in
[Koyfin](https://www.koyfin.com/help/release-notes/v3-66-desktop-alerts/) and
source traversal alongside research in [Quartr](https://quartr.com/features/ai-chat).
These references inform presentation; Prophet's evidence and state contracts
remain authoritative.

Representative browser verification covers setup and imported receipts; daily
review through Today and Feed to a source; research through evidence and verification;
question retirement/renewal; paper lifecycle history/retry; provider failure and
recovery; and language preference/translation/original traversal. Exercise desktop
and compact widths, inspect overflow and control visibility, and distinguish
observed runtime proof from unit/API/build checks. [Issue #41](https://github.com/EricW9888/Prophet/issues/41)
tracks completion of that product-wide browser acceptance.
