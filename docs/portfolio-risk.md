# Portfolio daily-risk advisories

The Risk workspace separates the benchmark's existing 30-day trend label from
risk in the invested holdings. A flat broad index can coexist with large,
correlated position moves. Historical stress describes that exposure; it does
not predict the direction or timing of the next session.

An elevated stress statistic can persist across many sessions, including rising
ones. A budget breach therefore calls for exposure review; it does not establish
that a drop is imminent or that conditions just worsened. The watch is one-shot.
Rearming under unchanged above-budget conditions can trigger at the next check.
Paper-policy validation must measure warning frequency, missed losses, lost
upside, response latency and re-entry across independent market episodes rather
than selecting a threshold from one attractive retrospective event.

## Read the assessment

**Check portfolio risk** captures completed daily observations. Background risk
refreshes use the same service when automation and market data are enabled. This
deterministic path needs no LLM, but the host, database and market-data provider
must work. The page shows the last successful check, pauses, stale checks,
missing holdings, matching-history count and captured data cutoff. Failed API
requests retain the previous assessment with an error.

Current ledger quantities and completed unadjusted closes determine position
values. Up to 60 matching provider-adjusted daily returns are applied
simultaneously to those values, preserving observed co-movement. Historical daily
tail stress is the mean loss in the worst 5% of that small sample. The worst
session and its position contributions are shown separately. Neither statistic
is a calibrated VaR, loss bound, probability, causal factor model or forecast.

At least 40 matching returns and complete coverage are required for a budget
verdict. Missing observations never become zero returns. Alignment uses both
endpoints so a two-observation gap cannot be compared with a one-observation
move. Different latest dates, unsupported currencies/payoffs, duplicate dates,
missing adjusted history and stale closes are coverage gaps. Covered-position
count is not value-weighted coverage. Cash is excluded. When enough matching
history exists for a covered subset, its stress and contributors remain visible,
explicitly scoped to that subset; the full-book loss-budget verdict stays
unavailable. Partial stress is not a lower bound on whole-portfolio loss.

The initial calculation supports USD quotes and positive common-stock, ADR or
plain-ETF holdings with multiplier one. It does not infer fund holdings, convert
currencies, reclassify securities, repair quantities or post contingent deals to
the ledger. Review identities and pending receipts independently. Adjusted price
history handles provider-reported splits/dividends; it does not prove the ledger
has been reconciled.

## The range over a month or three

The daily stress above answers "how bad is a bad day". The range panel answers
"how much could the holdings move over the next month, or three months"
(`services/portfolio_range.py`, `GET /risk/portfolio/range`).

It replays up to five years of the holdings' own completed daily history.

- **One replay** draws 21 or 63 past trading days at random. Each draw takes
  every holding's move on the same day, so co-movement is kept. The moves are
  applied to today's values as constant weights, with cash excluded.
- **Repeats and seed.** There are 10,000 replays per period. The seed comes
  from the inputs, so the same holdings and history always give the same
  figures.
- **What is shown:**
  - the bad case, the 5th percentile;
  - the middle, the median;
  - the good case, the 95th percentile;
  - with a loss budget set, the share of replays whose loss reached it at any
    point.
- **History is fetched once a day.**
- **A holding with under a year of history is left out and named.** Keeping it
  would cut every holding's replay down to its few days.
- **Too few shared days.** The panel needs 250 trading days that every
  covered holding shares, and shows no range without them.

The method was chosen by calibration, not preference.

- **The test.** For each non-overlapping month from five years after each
  series begins (1974 for the oldest, 2004 for the newest) to 2026, each method
  was given the five years before that month, and the result was checked
  against what then happened. The share of real one- and three-month returns
  that fell below each method's 5th percentile should be 5%.
- **The data.** Three ETFs (SPY, QQQ, XLE) and five large stocks (AAPL, XOM,
  JPM, INTC, GE): 270 to 621 months each, from Yahoo Finance adjusted closes.

| Method | Below the 5th percentile, 1 month | Below the 5th percentile, 3 months |
| --- | --- | --- |
| Single days from five years (used) | 3.2-5.4% | 2.3-6.8% |
| Single days from 60 days (SPY and the five stocks) | 6.9-10.4% | 9.0-17.1% |
| Blocks of days (Politis-White length, or 21 days) | 3.7-7.6% | 2.7-8.7% |

Blocks of days did no better. The 1st percentile of the method used (the same six) was breached 0.8-1.9% of the time over
one month and 1.1-3.9% over three, against 1%. History understates the
rarest outcomes, so no rarer case than 1 in 20 is shown. A replay can only
contain moves the holdings have made. It is not a forecast, a loss bound, or
a calibrated probability for this particular portfolio, whose holdings were
not all among those tested.

## Choose a watch deliberately

For a verified symbol change of the same instrument, **Correct a listed symbol**
retains the old/new names, effective date, owner reason, reference URL and actual
recording time in the existing append-only knowledge audit. The catalog update
uses an expected-current-symbol guard, serializes competing updates and rejects
conflicting current or historical identities. Existing position/security IDs,
quantities, lots, transactions, cash and original receipts remain intact.
Backfilled broker imports resolve historical names through this audit rather
than creating a second security. Reused or ambiguous symbols require identity
review. These are owner-confirmed metadata corrections, not independently
verified corporate actions or reconstructed historical provider vintages.

`POST /api/portfolio/securities/{id}/symbol` requires an explicit same-instrument
confirmation; `GET /api/portfolio/securities/{id}/symbol-history` exposes its
receipt. Future effective dates cannot change today's catalog. A split, merger,
ADR conversion or other quantity change needs the portfolio reconciliation path.

### Loss budget

Set a positive USD loss budget and maximum completed-close age. The default age
is 96 elapsed hours including weekends, not an exchange-calendar guarantee.
There is no default monetary budget. The generic model watch tool cannot create
or replace an owner risk budget.

A watch triggers once when historical tail stress is at least that budget. Its
decision links the exact assessment/hash and records evaluation and trigger
times. Holding, checking catalysts, reducing overlapping exposure and testing a
smaller shadow position remain owner choices. Proportional reduction-to-budget
arithmetic assumes uniform scaling with cash held; it omits execution, taxes and
changed future shocks, so it is not a trade instruction or guaranteed protection.

The Risk page answers its question first: what a bad day (the historical tail
stress) would cost, and whether that exceeds the budget. The answer comes from
the state's `budget_check`, which compares the latest assessment with the
current budget whenever the state is read. A new budget is therefore answered
at once, while the watch itself still changes only at the next check. Each
assessment records `tail_days`, the number of worst days averaged, so the page
can say "the worst 3 of the last 60 trading days". The holdings are listed by
their loss on the worst day, largest first.

Insufficient data leaves the watch armed with an unavailable decision. A breach
disarms it until explicitly rearmed after review. Identical saves and repeated
checks do not create repeated alerts. Disarm cancels a pending watch. This
controls noise but does not alert again on a worsening already-triggered
condition without rearming.

Delivery reuses the opt-in push outbox. The external message is generic, opens
Risk and contains no holdings or budget. Detection, queuing and delivery are
separate. No subscription or disabled push means no delivery record. A `sent`
timestamp records push-service acceptance, not proof the owner saw the message.
Browser background push and owner response add possible latency.

## Inspect the receipt

`GET /api/risk/portfolio/packets/{assessment_id}` returns the frozen packet and
SHA-256 of canonical JSON. It retains version, cutoff, security IDs/current
identity metadata, quantities, provider/basis, retrieval times and daily
completion/availability clocks. Existing `ScenarioAnalysis` records own captured
inputs/results, `ActiveWatcher` owns advisory state and push tables own delivery.
No parallel portfolio ledger is maintained.

Equivalent daily inputs reuse the original packet and detection time. A mutable
`last_checked_at` heartbeat outside the hashed packet records successful polling.
Changed economic inputs, freshness status or freshness policy create a new
assessment. Exact capture retries have a deterministic record identity.

Daily provider labels may identify session open. The adapter uses the provider's
regular-session end when its date matches the bar. Completed session schedules
are retained with provider identity and observation time, including schedules
recoverable from earlier frozen packets. A later metadata rollover can reuse
that completion clock while keeping newly fetched prices and acquisition times
distinct. A response that omits the latest observed session reports a coverage
gap. Older dates without verified schedules conservatively complete at the next
exchange-local midnight. Unknown
timezone falls back to UTC. This can delay availability and does not reconstruct
historical exchange schedules. Acquisition must also precede the packet cutoff.

Today's Yahoo history is a current revision, not proof of what was retrievable
before a past event. An explicit historical cutoff returns
`historical_capture_required` without fetching today's history; replay a frozen
packet instead. Explicit-cutoff shadow/opportunity contexts reuse the latest
actual earlier portfolio capture, with its hash and data age, when the requested
symbol was captured; absent symbols remain a coverage gap. Live shadow discovery
fixes its cutoff after tape acquisition, includes the matching one-session return
with volume, and omits raw bar arrays from model context.

## Early warning paper trial

Start a trial on Risk to freeze the current benchmark ticker and a 30-day
research protocol. Each observation uses the first capture of a completed
benchmark session that opened after declaration. The ordinary risk refresh
collects these receipts and has seven additional days to score pending
outcomes. Stop ends collection and retains existing receipts.

The candidate tests whether one source published within 72 hours contains
attributable high-importance adverse claims linked to at least two distinct
issuers whose holdings fell at least 1% in the same session. The weak holdings
must represent at least 25% of the invested book. These are fixed research
choices. The candidate uses stored claim direction and graph links, so sparse
or inaccurate extraction can limit its coverage. Claim language, source
content hash, publication and ingestion times, captured version, and original
evidence links are retained with decision-time shares, instrument identity,
price basis, and aligned tape. Repeated source content can trigger once per
trial. Missing data and a source scan that exceeds its bound are visible.

Holding, the existing 30-day benchmark rule, and the candidate share the same
next-session comparison. A warning can model a 25% reduction only if the
next regular open followed detection by at least 15 minutes. Re-entry uses
that session's close and costs are 10 basis points each way. Decision and
outcome receipts have separate hashes. Prices and identity must align across
the two captures. A revised reference close, a changed provider adjustment,
or missing synchronized opening marks makes that case unavailable. When the
provider advances its session metadata, an already observed opening remains
usable for the same instrument and matching daily bar. Open-to-
close fills are paper reference marks with no bid/ask, liquidity, or tax
model. Paper alerts record detection and a simulated response window.

Report coverage gaps, alerts, responses, misses, unnecessary alerts, lost
upside, turnover, and mean advantage over holding. The adverse case label
uses a 2% close-to-close decline. Cases use their own frozen shares and
values, so the mean advantage compares independent paper responses. It is
not compounded strategy performance. Later benchmark history may identify a
missed session, but cannot create a prior decision receipt.

## Validation boundary

Synthetic regressions exercise shared exposure with a resilient benchmark,
rising/quiet samples, future-data exclusion, stale/missing data, split adjustment,
actual watch/outbox persistence, retry deduplication and explicit rearming. The
deterministic benchmark compares hold, the unchanged monthly benchmark rule and
one declared fractional response. It includes delivery/response latency, opening
gaps, sale/re-entry costs, lost upside, unnecessary alerts and host downtime.
Separate outcome quotes cannot alter decision inputs or backdate fills.

The control maps the unchanged monthly benchmark label to the same declared
hypothetical response. It does not establish that the previous production path
delivered an alert or executed that response.

These are regression and causal-accounting controls, not unseen live outcomes,
a measured false-positive rate or an optimal policy. Synthetic aggregate-book
quotes omit executable bid/ask prices, liquidity, impact and taxes. The same
policy can protect during a decline and lose upside during a rebound.

Intraday catalyst-to-exposure reasoning, effective-dated symbol/corporate-action
revisions, original historical provider vintages, calibrated holdouts and
prospective response evaluation remain in
[Issue #149](https://github.com/EricW9888/Prophet/issues/149). These controls do not
establish that a historical loss was prevented.
