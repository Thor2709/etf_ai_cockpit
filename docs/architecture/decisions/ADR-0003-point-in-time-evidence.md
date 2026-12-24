# Point-in-time evidence and explicit source conflicts

**Status:** accepted

**Date:** 2026-07-27

## Context

Research and replay are invalid if later revisions, publication knowledge or
conflicting sources leak into an earlier decision.

## Decision

Identity is stable across listings and revisions. Evidence retains valid,
publication/acceptance, retrieval and knowledge chronology, provenance and
revision identity. Conflicts and missing chronology remain explicit and fail
closed; they are never silently merged or zero-filled. Statement reconciliation
only combines facts with matching fiscal period, unit, currency, consolidation
scope and dimensions.

ISSUE-0182 builds the research panel from explicit local observations or the
captured membership ledger at each decision time. Feature groups retain their
availability times. Adjusted EUR forward labels use the Xetra session calendar
for VWCE and use only outcome evidence known by the next session open. A
missing benchmark bar leaves the excess label unavailable. Validation keeps each
decision date together and excludes training
labels unavailable at the first validation decision. Rank replay uses the
latest stamped revision of the entry session at the decision cutoff. It
ignores unstamped outcomes and honors any explicit outcome cutoff. At the same
session and stamp, equivalent evidence collapses and conflicting evidence
leaves the return unavailable.

Date-only SEC stock-store filings become visible at the end of their filing
day in America/New_York. Explicit publication timestamps keep their precision.

For SEC companyfacts flows, agreeing duplicates for the same concept, period
and earliest eligible filing date count once. Disagreement at that date
withholds the flow and any cumulative difference that uses it. A later filing
does not repair the original observation. Monetary units are selected per
concept and reporting interval from the earliest eligible filing. Competing
currencies at that cutoff withhold the fact. A change in currency between
intervals remains visible on the individual facts, and cumulative differences
require matching currencies.

### Per-bar price stamps (amendment 2026-11-20)

Every daily price bar carries `ingested_at`, `known_at`, `available_at` and
`actions_evidenced` (contract C1 of the
[forward paper path](../forward-paper-path.md), [ADR-0009](ADR-0009-forward-paper-path.md)).
One function, `stamp_price_availability` in `data/import_pipeline.py`, sets
them for both writers (`commit_price_import`, `universe_fetch.promote_staging`)
and for `rollback_latest_price_import`. A new or revised bar gets the
retrieval time, never an earlier time; a new bar is available at
min(session 23:59:59 UTC, retrieval time). An unchanged bar keeps its stamps; a
uniform `adjusted_close` re-base is not a revision. A legacy bar with
`ingested_at` and no `known_at` gets `known_at := ingested_at`; a bar without
stamps stays unstamped and is unavailable to every stamped reader.

Stock valuation also applies its next-midnight UTC day boundary. When price
stamp columns are present, valuation requires each recorded cutoff to be reached.
A missing stamp in a provided column leaves that row unavailable. Older inputs
without stamp columns retain the existing date-only valuation rule. Shadow
valuation uses later split ratios only to undo the provider's back-adjustment
of an eligible close. Later closes stay outside the decision input.

### Reconstructed replay availability (amendment 2026-11-22, owner decision OD-1 = b)

A refetch that sees a small revision restamps the bar at the fetch time, so the
stored stamps alone shrink the strict past (97 of 142 tradable ETFs on
2024-06-28). Historical replay therefore reads prices through one rule,
`reconstructed_price_availability` in `data/import_pipeline.py`:

- every fetched bar counts as known and available at its session close
  (23:59:59 UTC), with its values as fetched (adjusted); an earlier stored
  stamp (a live fetch before the close) stays;
- a genuine bar with an empty stamp, or a stamp without a timezone, also counts
  at its session close (fork A, 2026-11-22: 21,157 of 4,615,340 genuine bars);
- 23:59:59 UTC is the project's session-close convention: the same as the
  ingest stamp (`stamp_price_availability`) and the replay decision time
  (`score_backfill`, `rank_validation`), so a bar is never visible before the
  decision time of its own session;
- every row it returns carries `pit_basis = "reconstructed"`, and results built
  from it keep that label;
- it applies at read time only. Stored `known_at` and `available_at` stamps are
  never rewritten; live readers keep them.

Replay readers: ETF admission (`ListingHistory.with_observed_trading`), historical
score backfill and its stock valuation inputs, rank validation, the backtest and the paper-bot replay book
(`PriceBook.from_root(reconstructed=True)`; the run result carries `pit_basis`). Other sources under the same decision: Yahoo FX
counts at its close (`stamp_fx_availability`); ECB euro reference rates
(`data/ecb_fx.py`, source `ecb`, basis `ecb_publication`) count at their publish
time, 16:00 Frankfurt time (CET or CEST) on the rate day, or at the fetch time
if that is earlier; S&P 500 membership changes at their effective date
(`replay_membership.reconstructed_licensed_rows`: an incomplete licensed interval at
`valid_from`, its end at `valid_to`, both 00:00 UTC, `pit_basis` "reconstructed"; readers
`ListingHistory.from_root(reconstructed=True)` and `membership_frame(reconstructed=True)`);
SEC data at its filed date. Historical score backfill and replay readiness use
the same reconstructed membership. Forward scoring and its readiness check
use the stored listing knowledge times. The FX store keeps one rate per quote day and currency
against EUR (`prefer_ecb_rates`, applied by every FX writer): the ECB rate where
the ECB publishes one, else the Yahoo rate (for example CLP, COP, and TWD after
2020). A reader takes a row only from its own `available_at`, so before the
Yahoo close only the ECB rate of that day is visible. The separate stock FX
snapshot store appends corrections with their own knowledge times. An as-of
lookup uses the eligible vintage and withholds ties with conflicting rates. The macro path
`ecb_provider` keeps its `inferred` rows; it does not feed the FX store.
Reconstructed rows count as historical evidence for proof and tuning. Their
values can include later revisions: a later dividend or split rescales earlier
adjusted values (returns are unchanged), and a vendor correction shows at its
original session. The label keeps this visible, and promotion of a change still
needs forward confirmation.

Knowledge cut-off by run type (owner decision 2026-12-11, T-B06 option 1): the
decision-window clip (`clip_to_decision_window`) and the backtest price cut
(`_prices_as_of`) select by session date under the rule above; they do not read
`known_at`, because a stored stamp is the last refetch time (no stored price
stamp is earlier than 2026-11-03). In a live run the clip selects by session
date, capped by the decision time (the bar of the run day counts at its
session end); a forward run raises on a consumed bar known after its run stamp and
does not admit an unstamped bar (ADR-0009, C4). Backtest results state `price_vintage_basis =
"latest_vintage_session_date_cutoff"`.

SEC fact selection derives fourth-quarter values by subtraction only for
concepts explicitly marked as additive flows. The fourth quarter of a
weighted average is unavailable from annual and year-to-date subtraction.

### Rank validation return currency

Stored rank validation compares adjusted-close returns in EUR. It converts the
selected entry and terminal bars with the canonical FX rate for each bar's
session. Entry FX must be known by the decision and terminal FX by the terminal
session close. Missing currencies or rates make the return unavailable.
An explicit delisting return of minus one remains a total loss. Other
delisting outcomes require provider evidence that identifies the payout and
whether the return covers the holding period or only the terminal event.
A final quoted close alone does not establish a liquidation payoff.
This rule covers close-to-close
research outcomes and their benchmark comparator. An executable comparison
requires a recorded next-session opening price known by the fill time and
matching entry and exit sessions and costs for both legs.

Rank attribution estimates factors from the eligible universe. Portfolio
specific risk and exposures use only the selected holdings; a missing risk
estimate for a held instrument blocks decomposition.

Rank validation drops stale fundamental scores at each decision cutoff.
Shadow scores use each metric's reporting date, so a fresh filing cannot
extend an older metric's eligibility.

## Consequences

As-of queries and replay require versioned evidence. ISSUE-0153 must resolve
the outstanding chronology/hash contract before dependent work treats it as
complete.

## Alternatives

Latest-value overwrites and provider-priority without conflict evidence were
rejected because they create look-ahead and irreproducible results.

## Evidence and links

[Bitemporal model](../bitemporal-vintage-model.md),
`src/etf_cockpit/data/bitemporal.py`, `tests/test_no_lookahead.py`.
