# QVM-R research: stage 1 plan (data audit and reconstruction feasibility)

Branch `research/qvmr-stage1-20261216` in worktree `C:\dev\research\qvmr`, from `origin/main` `b757956e`.
Source request: the owner's QVM-R research spec of 2026-12-16 (sections 4, 5 and 19; section 5.8 gates).
This file is the working plan. Each step updates the status table and the log at the end.

## 0. Status

| Step | What | State | Output (under `research/qvmr/out/`) |
|---|---|---|---|
| S0 | Setup: worktree, Rust crate, reader parity | done | `s0_parity.csv` (12 members, 0 mismatches) |
| S1 | Read inputs and app code in one pass | done | notes in §10; `s2_layout.csv` |
| S2 | Archive inventory (index only) | done | `inventory_by_year.csv` |
| S3 | Listings and delistings | done | `listings_by_year.csv` |
| S4 | Security identity and ticker reuse | done (price breaks in S6) | `identity_conflicts.csv`, `identity_summary.csv` (price breaks in `price_breaks.csv`) |
| S5 | S&P 500 membership coverage | done | `membership_coverage_by_year.csv`, `membership_unmatched.csv`, `terminal_exits.csv` |
| S6 | Price quality and corporate actions | done | `price_quality_by_year.csv`, `price_breaks.csv` |
| S7 | Point-in-time fundamentals | done | `fundamentals_pit_by_year.csv` |
| S8 | FX and benchmark inventory | done | `benchmarks_fx_inventory.csv` |
| S9 | yfinance and EODHD splice check | done (1,775-symbol subset) | `yf_eodhd_overlap.csv` |
| S10 | App code audit (PRT-64, DEC-16, BKT-01, DAT-39 to 42) | done | `app_audit.md` (4 pass, gaps F-1 to F-3) |
| S11 | Grades, go/no-go, report | done | `report_tables.md`, `DATA_INTEGRITY_REPORT.md` |

## 1. Scope

- In: measure what the EODHD archive and the local yfinance copy can support, per period, market and field, and
  grade each period A–D by the fixed rules in §6. Check the app's delisting, forward-return, price-matrix and
  membership code against the spec's rules.
- Out: strategy experiments, factor work, backtests, app code changes, downloads, licensed data. Findings in app
  code are reported, not fixed (a fix needs its own owner go).
- Reading chosen for "full plan": a complete plan for stage 1, and an outline of the later stages (§8). Each later
  stage gets its own plan after the owner's OK.

## 2. Owner decisions in force (2026-12-16)

- Rust for the whole data audit (zip reads, parquet reads, counts, scans, grading, CSV and table output).
- Python only as a thin pytest driver that runs the app's own Python calculations (S10). Expected values in those
  tests are computed by hand from the spec formulas.
- The `zip` crate download was approved. It is not needed: the archive has about 4 million entries and zip crates
  load the whole central directory. S0 ports the existing hand parser (`strat-ae/.../eodhd_stream.py`, which keeps
  only the wanted members). So stage 1 downloads nothing.
- No subagents. Gate after each stage. No push, PR or merge without the owner's go.

## 3. Facts at the start (checked 2026-12-16)

- `origin/main` is `b757956e`. `APP_INDEX.md` is pinned to `76025c79`; the diff is 4 files (PR #1283,
  `data/validation.py` memory and its tests), outside the code that S10 audits.
- Archive `G:\Mijn Drive\Einar\HUGIN_Stock_Data_Complete_2026-12-06.zip` (57.8 GB, members stored without
  compression) and `HUGIN index.parquet` (6,550,338 rows: 3,957,882 file, 322,037 identity, 46,142 analyst-estimate,
  396 coverage records).
- EODHD daily prices: 115,775 symbols, partition years 1962–2026, 335.9 M rows, 19.5 GB. Gap fill to 2026-11-17:
  67,762 symbols. Fundamentals: 102,593 symbols, 4.4 GB. Financial statements: 77,006 symbols. Dividends and
  splits: 115,778 symbols.
- Local S&P 500 membership (`C:\dev\research\root-ae\data\derived\universe_membership\index_coverage.parquet`):
  871 intervals, 852 tickers, `valid_from` 2010-01-04 to 2026-10-06. **No local membership before 2010.**
- Earlier research (`research/strategy-ae-20261211`, 2026-12-11/12) used 2020–2026 as its holdout and re-tested
  on it. **2020–2026 is not untouched.** Any later "locked" evaluation carries that label. The only unseen test left
  is forward paper trading.
- Resources: 31 GB RAM (6 GB free at the start), C: 11 GB free. Drive for desktop caches streamed bytes on C:.

## 4. Inputs (read-only) and outputs

| Input | Use |
|---|---|
| Drive zip + index | prices, dividends, splits, fundamentals, statements, symbol lists, identity records |
| `C:\dev\research\root-ae` (frozen work2 copy, prices to 2026-12-11) | yfinance prices, membership store, SEC data if present |
| Worktree source at `b757956e` | S10 code audit |
| `APP_INDEX.md` (main checkout, untracked) | card lookup for S10 |

Outputs: `research/qvmr/hugin_audit/` (Rust crate), `research/qvmr/app_audit/` (pytest driver),
`research/qvmr/out/` (CSVs and generated markdown tables), `research/qvmr/DATA_INTEGRITY_REPORT.md`.
Every number in the report comes from a generated table; nothing is typed in by hand.

## 5. Constraints

- Never write to the Drive zip, never unpack it, never write to `C:\dev\queues\DATA\work2` or the main checkout.
- Disk guard: below 6 GB free on C:, close the archive and wait for 8 GB (Drive cache release), else stop.
- One heavy job at a time; check for a running nightly or weekly python job first; no heavy job 22:25–23:15 or
  during the Saturday weekly job; free commit memory ≥ 4 GB. Stream members one at a time and aggregate in place.
- Member reads are limited to the S&P-linked symbols plus a fixed random sample (seed 20261216). Whole-archive
  coverage comes from index metadata (row counts, first and last dates per symbol-year file).
- `execution_allowed=false`; no financial value is imputed or zero-filled; missing stays missing and is counted.
- Two failed fixes on one item: stop that item, record the cause, continue the queue.

## 6. Grading rules (fixed before any measurement)

Metrics per period (1990–99, 2000–09, 2010–15, 2016–19, 2020–26) and universe (US S&P 500, US broad, Europe broad):

| ID | Metric |
|---|---|
| M1 | Membership count coverage: member-days with an identity-checked EODHD price series ÷ expected member-days |
| M2 | Membership cap coverage: as M1, weighted by contemporaneous cap (price × dated shares outstanding); "not measurable" if caps are missing |
| M3 | Price coverage: matched member-days with a price row on that exchange session ÷ matched member-days |
| M4 | Fundamental coverage: member-quarters with a statement that has a filing date ≤ decision date and the key fields (revenue, net income, total assets, equity) ÷ member-quarters |
| M5 | Terminal resolution: exits (removals and series ends before the archive end) with a classified outcome ÷ exits |
| M6 | Identity: unresolved conflicts (one symbol with two companies, one company split across symbols) among members |
| M7 | Missingness: M1 for removed members minus M1 for open members (pp) |

Grades (a period's grade is the lowest grade of the fields its strategy type needs):

- **A:** B conditions plus archived vintages with independent availability. EODHD keeps no vintages, so A is
  expected only where a source with vintages exists (none in stage 1).
- **B:** M1 ≥ 98 %, M2 ≥ 99 %, M3 ≥ 99 %, M4 ≥ 90 % with original filing dates, M5 ≥ 95 %, M6 = 0 unresolved,
  |M7| ≤ 5 pp.
- **C:** M1 ≥ 90 %, M3 ≥ 97 %, M4 ≥ 70 % (filing date or a stated conservative lag), M6 conflicts quarantined.
- **D:** anything else, or a universe with no membership source.

Two grades per period: **price-only** (M1, M2, M3, M5, M6, M7; enough for momentum and ETF strategies) and
**fundamental** (adds M4). A broad universe without an external expected count is graded C at best and says so.
A good strategy result never changes a grade.

## 7. Steps

**S0 Setup.** Worktree done. Rust crate `research/qvmr/hugin_audit` (binary, `parquet` + `rayon` from the cargo
cache, build offline). Ports: ZIP64 central-directory scan that keeps only wanted members, member byte-range read,
disk guard (`GetDiskFreeSpaceExW`). Check: offsets and row counts of 20 members equal the Python reader's and the
index `row_count`.

**S1 Read in one pass.** APP_INDEX cards and source for PRT-64, DEC-16, BKT-01, DAT-39 to 42; the strat-ae
`survivorship.py`, `price_universe.py`, report §6; one member of each dataset (schema and sample rows); the
membership store schema; the root-ae price store layout and SEC data (if any). Notes go to §10.

**S2 Inventory (index only).** Per dataset × exchange × partition year: symbols, files, rows. Per symbol: first
and last date, exchange, type (from the symbol lists). Check: totals equal the dataset records in the index.

**S3 Listings and delistings.** Active versus delisted symbol lists per exchange; series end year distribution;
delisted symbols without prices; symbols whose series ends before the archive end but are not in a delisted list.

**S4 Identity.** Identity records with more than one ISIN, CIK or name per symbol, and ISINs on more than one
symbol. Price-series breaks in the member reads: a gap of ≥ 60 calendar days followed by a log price jump > ln 2
(rule fixed here). Output a quarantine list; nothing is merged.

**S5 Membership (S&P 500, 1996–2026 from the local fja05680 file; amended after S1).** Build intervals from the
dated snapshots. Match each to an EODHD series by ticker, span (±5 days, the rule of `survivorship.py`) and, where
present, CUSIP, CIK or ISIN from the attributes. M1, M2, M3, M7 per year. 1990–1995: "no membership source" (D for
the S&P universe). fja is reconstructed (not an archived vintage), so it caps the S&P universe at grade B.

**S6 Price quality and corporate actions.** Member reads for the S&P-linked set (all years) and the sample:
completeness against the exchange session calendar (sessions of the exchange's main index series), non-positive
prices, daily |return| > 50 % without a split, dividend and split records per year, and the dividend implied by
the adjusted-close ratio versus the recorded dividend (agreement within 1 % of the dividend).

**S7 Point-in-time fundamentals.** Statement periods with a filing date, by year; filing lag (filing − period
end); key-field non-null rates; evidence of restatements (more than one acquisition of the same period). SEC data
in root-ae, if present, as the filed-date authority for US from 2009: agreement on a sample.

**S8 FX and benchmarks.** FX series (EURUSD and the main European pairs) with first dates; index and ETF series
for the S&P 500, MSCI World, FTSE All-World (price or total return, first date, dividends present). Inventory
only; gaps go on the stage-2 download list.

**S9 yfinance splice.** root-ae prices versus EODHD on overlapping instruments and dates: share of days with
|adjusted return difference| > 0.1 %, by instrument, and the last EODHD date per instrument.

**S10 App code audit.** For each spec rule, one pytest with hand-computed expected values: combined return
`(1 + r)(1 + d) − 1` applied once; terminal return not double-counted with adjusted data; no forward-filled fill;
no complete-case drop of symbols; `valid_from ≤ t < valid_to`; `known_at` gating. Record pass or fail with code
lines. Findings are reported, not fixed.

**S11 Grades and report.** Apply §6. `DATA_INTEGRITY_REPORT.md`: tables per year, grades per period, go/no-go list
for stage 2, download list with sizes, open owner decisions. Update this plan. Commit on the branch (no push).

## 8. Later stages (outline; each needs the owner's OK and its own plan)

- Stage 2: data repair within approvals (pre-2010 membership, terminal returns, survivorship ablation A–F of spec
  §5.9); pre-registration of the strategy family (spec §7, ≤ 60 trials) and the trial registry.
- Stage 3: development backtests before 2020 (walk-forward, purge and embargo, DSR, PBO, SPA, costs), freeze.
- Stage 4: retrospective 2020–2026 evaluation (labelled as already seen), robustness, champion–challenger,
  reports, charts, APP_INDEX update.

## 9. Budget

About 6 h of wall time (first estimate 5 h): S0 0.75, S1 0.5, S2 0.5, S3 0.3, S4 0.6, S5 0.75, S6 0.75, S7 0.75,
S8 0.25, S9 0.4, S10 1.0, S11 0.6.

## 10. Log and notes

- 2026-12-16: plan written; worktree created at `b757956e`.
- S0: crate builds offline (`parquet` 60.2 without arrow; zstd, snap, zlib). Directory cache: 3,957,882 entries
  (equals the index), 96 MB, 176 s. Parity: 12 members in 6 datasets, row counts equal the index. C: fell from
  11 to 9.4 GB during the directory scan (Drive cache).
- S1 archive layout (`s2_layout.csv`): daily prices are `normalised/daily/v2/symbol=<SYM>/year=<Y>/` (1,572,618
  files, 13.0 GB) plus an older layout `daily/v2/<SYM>/year=<Y>/` for a few symbols (AAPL, XOM: 1,231 files).
  Dividends parquet for 61,285 symbols, splits 43,933, fundamentals attributes 102,530, statements 76,953; one
  JSON manifest per symbol and dataset; `quarantine/daily` 9,297 files. `market_cap` exists for 4 symbols only.
- S1 schemas: prices have `open, high, low, close, adjusted_close` (DECIMAL(38,12)), `isin` (null for Enron),
  `volume_semantics = VENDOR_SPLIT_ADJUSTED`; `close` is the unadjusted close (AAPL 1995: 38.37, adjusted 0.28).
  Statements: long format (statement, frequency, period_end, field, value_text, `filing_date_supplied`).
  Attributes `General/*`: Type, Exchange, ISIN, CUSIP, CIK, IsDelisted, DelistedDate, Sector, GicSector.
  `historically_available_at_utc` is null in every sample. Delisted names carry provider zeros in snapshot fields
  (Enron `SharesOutstanding = 0`, `RevenueTTM = 0`): zero there means missing, never a value.
- S1 identity: Enron's whole history (from 2001 at $79.88) sits under its later OTC ticker `ENRNQ.US`
  (DelistedDate 2004-11-17, the OTC end, not the NYSE delisting of 2001-12). Ticker matching alone misses such
  names; CUSIP and CIK are present.
- S1 symbol lists: `symbols/US` has two snapshots (50,972 and 60,433 rows); the second holds delisted names
  (Admiralty Bancorp). To confirm in S3.
- S1 local sources found (read-only, no download needed): `C:\dev\queues\DATA\work2\data\raw\univ1_sp500\sources\
  fja_history.csv` (fja05680, MIT, 2,720 dated S&P 500 snapshots 1996-01-02 to 2026-08-18, mostly later tickers
  such as AAMRQ), SEC `companyfacts` (665 CIKs) and `submissions` (2,165). So S5 covers 1996–2026; 1990–1995 has
  no membership source. root-ae has `prices_daily.parquet` (555 MB, to 2026-12-09), `stock_fundamentals.parquet`,
  `fx.parquet`, ECB rates, execution costs and the VWCE proxy (VWRL.AS).
- S1 app code (to test in S10):
  - DEC-16 `_terminal_return` (`rank_validation.py` L1748-1768): a delisting inside the window is accepted only
    with a reported return of exactly −1; any other reported return or none gives an unavailable outcome, and the
    whole decision date then fails. No fabricated value, but cash and stock acquisitions are never credited.
  - PRT-64 `_liquidate_delistings` (`paper_bots_execution.py` L908-962): replay track sells the whole position at
    the last close as the sizing price. The spec says the last close is not an executable liquidation price.
  - BKT-01 (`engine.py` L1735-1738): `complete_mask = notna().all(axis=1)` keeps only sessions where every
    selected instrument has a price: a complete-case matrix (the spec forbids it for changing universes).
  - DAT-39 `ListingHistory.snapshot` (`replay_membership.py` L216-255): half-open `valid_from <= day < valid_to`,
    `known_at <= cutoff`; a later closure blocks an older open interval. Matches the spec rule.
- S2: price-file records in the index carry only the year; spans and row counts come from the per-symbol manifests
  (183,537 kept, 29 older revisions skipped, 0 row mismatches, 335,911,881 daily rows, 115,775 symbols).
- Reader: Drive failed one read ("Incorrect function") after 35,000 members and the run was lost. The reader now
  retries 4 times with a fresh handle, lists unreadable members in `out/unreadable_members.csv`, and reads on 4
  handles at once (102,592 attributes files in 460 s, 0 unreadable).
- S3/S4 (`listings_summary.csv`, `identity_summary.csv`): US listed stocks: 22,679 symbols, 19,078 with prices; 3,595
  symbols in the delisted list have no prices. 886 priced "stocks" have warrant/unit/preferred/note names. Shared CIK
  with the same start date (one history stored twice, e.g. CENN.US and NAKD.US): 878 groups; ticker changes split
  into two series: 138.
- Paused 2026-12-16 on the owner's request (usage limit). Running in background: members, bench, splice, grade and
  all tests, log `out/cache/run_s5_s11.log`. Next: read that log, then write `DATA_INTEGRITY_REPORT.md` (S11).
- S8: SPY, VTI and VEA are the only ETF proxies with prices; FX from 1971/1975, EURIBOR from 2000, no €STR.
- Run of 2026-12-16: members and splice stopped by the disk guard (C: < 6 GB for 1 h). Handoff:
  `.git/etf-control/HANDOFF-QVMR-20261216.md` in the main checkout.
- 2026-12-17: C: free 97.75 GB; waited for unrelated pytest (PID 56064); `members` (S5–S7) read 40,089/40,089
  members in 2,733.9 s (0 unreadable, C: 97.75 → 88.42 GB, 9.33 GB cache growth). Fixed `grade.rs` M6
  (`sp500`-only via `price_quality_by_year.csv`) and M5 (`terminal || !matched` union across 31 overlapping rows);
  `report_tables.md` regenerated (grades: D/D, D/D, D/D, C/C, C/C). Paused before S9 `splice` pending owner
  metered-data OK. Handoff: `.git/etf-control/HANDOFF-QVMR-20261217.md` in the main checkout.
- 2026-12-17 (resume): owner selected Option 2 (cached 1,775-symbol subset) for S9 on metered data. Extracted
  `membership::audit_symbols()`, added `--audit-subset` (with unknown-flag guard) and fixed old-layout `nth(5)`
  symbol parsing in `splice.rs` (2 new unit tests failed before fix). `splice --audit-subset` read 2,496/2,496
  members (0 unreadable, 27.9 s, C: 87.90 → 87.95 GB): 4,102 Yahoo symbols → 626 mapped, 0 missing EODHD,
  625 compared (624 US, 1 EU `ABF.LSE`), 446,564 return days, 133 > 0.1 % (0.0298 %; 522/625 zero disagreements;
  `AAPL`/`XOM` 720/720 agree). Wrote `DATA_INTEGRITY_REPORT.md` (S11). Stage 1 complete; stopped at Stage 1 gate.
