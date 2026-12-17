# QVM-R Stage 1: Data Integrity and Reconstruction Feasibility Report

- **Date:** 2026-12-17
- **Branch / worktree:** `research/qvmr-stage1-20261216` in `C:\dev\research\qvmr` (base `origin/main` `b757956eb1dd88290000da158f239716f4ebfd28`)
- **Execution authority:** `execution_allowed=false` (research-only audit; no production code changed, no archive unpacked, no external purchases or downloads)
- **Plan:** `research/qvmr/PLAN.md` (grading rules in §6 were fixed before measurement and left unchanged)

---

## 1. Executive Verdict

Using the pre-registered grading rules (`PLAN.md` §6), the local EODHD/HUGIN archive paired with the reconstructed `fja05680` S&P 500 membership file supports the following grades:

| Universe | 1990–1999 | 2000–2009 | 2010–2015 | 2016–2019 | 2020–2026 |
|---|:---:|:---:|:---:|:---:|:---:|
| US S&P 500 (price / fundamental) | D / D | D / D | D / D | C / C | C / C |
| US broad (no membership source) | D | D | D | D | D |
| Europe broad (no membership source) | D | D | D | D | D |

Key takeaways:
1. **No grade A or B period exists.** EODHD stores no archived vintages (caps all periods below A). Even `2020–2026` fails B on M2 (not measurable), M5 (`59.4% < 95%`), M6 (`1 > 0`), and `|M7|` (`7.3 pp > 5 pp`).
2. **Pre-2016 S&P 500 fails C on membership coverage (survivorship gap).** M1 is `49.6%` (1996–1999), `69.9%` (2000–2009), and `84.6%` (2010–2015), with severe removed-minus-open missingness (`M7 = -73.8`, `-51.6`, and `-33.9 pp`).
3. **2020–2026 contamination disclosure:** Earlier repository research (`research/strategy-ae-20261211`, 2026-12-11/12) already evaluated and re-tested on `2020–2026`. That window is **not untouched** and must carry a contaminated/in-sample-seen label in any later stage. The only unseen evaluation left is forward paper trading.
4. **Broad US and European universes are graded D** for membership-gated stock strategies because no external constituent history is available locally (capped at C at best per `PLAN.md` §6).
5. **US post-2024 yfinance splice is clean** on the audited 1,775-symbol subset (`128 / 445,838` US return days > 0.1%, `0.0287%`; `522 / 625` compared symbols have zero disagreements). European splice coverage in that subset is `n = 1` (`ABF.LSE`, `5 / 726` days > 0.1%).
6. **Three app-code gaps (`F-1`–`F-3`)** block unmodified stock backtesting/evaluation and are reported, not fixed (Section 10).

---

## 2. Scope, Inputs, and Fixed Grading Rules

Read-only inputs:
- **HUGIN/EODHD archive:** `G:\Mijn Drive\Einar\HUGIN_Stock_Data_Complete_2026-12-06.zip` (57.8 GB, ZIP64, uncompressed stored members, `3,957,882` entries) and `G:\Mijn Drive\Einar\HUGIN index.parquet` (`6,550,338` rows).
- **S&P 500 membership:** `C:\dev\queues\DATA\work2\data\raw\univ1_sp500\sources\fja_history.csv` (`fja05680`, MIT, `2,720` dated snapshots, `1996-01-02` to `2026-08-18`) and `wikipedia_changes.html` (`388` parsed removals). Because `fja05680` is reconstructed rather than an archived vintage, it caps S&P 500 at grade B. `1990–1995` has no membership source.
- **yfinance copy:** `C:\dev\research\root-ae\data\validated\prices\prices_daily.parquet` (`555 MB`, through `2026-12-08`, `4,102` Yahoo symbols with 2024+ rows).
- **Local reference files (`root-ae`):** `ecb_overnight_rates.json` (EONIA + €STR) and `vwce_proxy_vwrl_as.json`.
- **SEC EDGAR (`work2`, not yet cross-checked in S7):** `C:\dev\queues\DATA\work2\data\raw\sec_edgar` (`665` `companyfacts` CIKs, `2,165` `submissions`).

Grading thresholds (`PLAN.md` §6, unchanged):
- **B:** `M1 >= 98%`, `M2 >= 99%`, `M3 >= 99%`, `M4 >= 90%` (original filing dates, fundamental grade only), `M5 >= 95%`, `M6 = 0`, `|M7| <= 5 pp`.
- **C:** `M1 >= 90%`, `M3 >= 97%`, `M4 >= 70%` (filing date or 90-day lag, fundamental grade only), `M6` conflicts quarantined.
- **D:** anything else, or no membership source. Unmeasurable metrics (`n/m`) count as not met.

Audit-tool bug fixes applied before this report (without altering any §6 threshold):
- `grade.rs` (`63cdab36`): fixed **M6** to sum `sp500`-only rows of `price_quality_by_year.csv` (`4/8/9/4/1`) instead of counting all 71 rows of `price_breaks.csv` across all three groups (`9/14/19/19/9`); fixed **M5** denominator to `terminal || !matched` instead of `terminal + unmatched`, removing double-counting of `31` overlapping rows (`0.0/1.4/28.2/30.9/57.6%` → `0.0/1.4/31.0/32.8/59.4%`). No period grade changed.
- `splice.rs` (this commit): fixed `nth(5)` old-layout symbol extraction (which yielded `"v2"` instead of `<SYM>` for paths without `symbol=`, such as `AAPL.US` and `XOM.US`), and added opt-in `--audit-subset` reusing `membership::audit_symbols()` (`1,775` symbols).

---

## 3. Archive Parity and Inventory (S0–S2)

- **Reader parity (`out/s0_parity.csv`):** `12 / 12` sampled members across 6 datasets matched index `row_count` (`0` mismatches).
- **ZIP central directory (`out/cache/zip_dir.tsv.zst`):** `3,957,882` entries (matches index).
- **Security master (`out/cache/master.log`, `out/inventory_by_year.csv`):** `183,537` per-symbol manifests kept (`29` older revisions skipped, `0` manifests where file rows differed from manifest rows). Totals: `335,911,881` daily rows, `1,292,829` `gap_daily` rows, `115,775` symbols, `137` symbol-list files (`321,999` rows), `102,592` attribute files read (`0` unreadable).
- **Sparse datasets (`out/s2_layout.csv`):** `market_cap` covers only `4` symbols and `sec_filings` only `14`.
- **Dual path layout:** daily prices sit under `normalised/daily/v2/symbol=<SYM>/year=<Y>/` (`1,572,618` files, `12.96 GB`) plus an older `normalised/daily/v2/<SYM>/year=<Y>/` (`1,231` files, `0.01 GB`, e.g., `AAPL.US`, `XOM.US`).
- **Schema notes:** `close` is unadjusted; `adjusted_close` is back-adjusted and rounded to 4 decimals; `historically_available_at_utc` is null in all inspected samples. Delisted snapshot fields contain provider zeros (e.g., `ENRNQ.US` `SharesOutstanding = 0`, `RevenueTTM = 0`); zeros in snapshot fields are treated as missing, never zero.

---

## 4. Generated Grading and Audit Tables (`out/report_tables.md`)

All tables below are reproduced verbatim from `out/report_tables.md`.

### Grade summary

| Period | Price grade (S&P 500) | Fundamental grade (S&P 500) |
|---|---|---|
| 1990-1999 | D | D |
| 2000-2009 | D | D |
| 2010-2015 | D | D |
| 2016-2019 | C | C |
| 2020-2026 | C | C |

### Grades by period: US S&P 500 universe (`fja05680` membership)

| Period | Member-days | M1 matched % | M2 cap % | M3 priced % | M4 filing % | M4 filing or 90-day lag % | M5 classified exits % | M6 breaks | M7 removed − open pp | Price grade | Fundamental grade |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1990-1999 | 23475 | 49.6 | n/m | 99.2 | 43.6 | 43.6 | 0.0 | 4 | -73.8 | D | D |
| 2000-2009 | 59483 | 69.9 | n/m | 99.5 | 58.4 | 64.6 | 1.4 | 8 | -51.6 | D | D |
| 2010-2015 | 35855 | 84.6 | n/m | 100.0 | 79.2 | 81.9 | 31.0 | 9 | -33.9 | D | D |
| 2016-2019 | 24261 | 92.0 | n/m | 100.0 | 89.6 | 89.8 | 32.8 | 4 | -23.2 | C | C |
| 2020-2026 | 39794 | 98.2 | n/m | 100.0 | 96.3 | 96.3 | 59.4 | 1 | -7.3 | C | C |

`n/m` = not measurable (counts as not met). `M6` counts price-series breaks (`gap >= 60` days with `|log jump| > ln 2`) in the S&P-linked series; they are listed in `price_breaks.csv` and quarantined, not merged. `1990–1995` has no membership source, so the `1990–1999` row covers `1996–1999` only and is graded on that.

### Price quality by group and period

| Group | Period | Symbol-years | Rows / expected % | Expected basis | Non-positive | `\|r\| > 50 %` no split | Breaks | Dividends checked | Dividend agrees % | Unrecorded adjustments per 10k rows | Splits price-consistent % |
|---|---|---|---|---|---|---|---|---|---|---|---|
| sp500 | 1990-1999 | 4915 | 131.9 | SPY sessions | 0 | 289 | 4 | 12598 | 97.4 | 24.8 | 93.9 |
| sp500 | 2000-2009 | 7194 | 98.2 | SPY sessions | 0 | 1047 | 8 | 17173 | 94.0 | 15.5 | 90.6 |
| sp500 | 2010-2015 | 4743 | 98.5 | SPY sessions | 0 | 1435 | 9 | 12326 | 97.6 | 1.0 | 96.4 |
| sp500 | 2016-2019 | 3215 | 99.3 | SPY sessions | 0 | 1044 | 4 | 8751 | 99.2 | 0.9 | 95.5 |
| sp500 | 2020-2026 | 5339 | 99.8 | SPY sessions | 0 | 421 | 1 | 14062 | 99.4 | 6.8 | 92.6 |
| us_sample | 1990-1999 | 396 | 111.1 | SPY sessions | 0 | 89 | 0 | 382 | 99.7 | 171.8 | 72.0 |
| us_sample | 2000-2009 | 950 | 92.8 | SPY sessions | 0 | 681 | 3 | 879 | 79.1 | 98.3 | 64.2 |
| us_sample | 2010-2015 | 585 | 93.2 | SPY sessions | 0 | 358 | 1 | 828 | 95.9 | 69.6 | 75.0 |
| us_sample | 2016-2019 | 440 | 95.1 | SPY sessions | 0 | 295 | 6 | 627 | 97.0 | 34.5 | 61.5 |
| us_sample | 2020-2026 | 784 | 98.0 | SPY sessions | 0 | 647 | 2 | 720 | 99.6 | 49.6 | 80.0 |
| eu_sample | 1990-1999 | 171 | 68.1 | weekdays | 0 | 14 | 5 | 82 | 29.3 | 1998.8 | 100.0 |
| eu_sample | 2000-2009 | 735 | 79.7 | weekdays | 0 | 161 | 3 | 340 | 38.2 | 3760.9 | 100.0 |
| eu_sample | 2010-2015 | 913 | 78.2 | weekdays | 0 | 751 | 9 | 685 | 24.4 | 3476.2 | 81.2 |
| eu_sample | 2016-2019 | 785 | 82.2 | weekdays | 0 | 467 | 9 | 733 | 30.2 | 3028.3 | 73.9 |
| eu_sample | 2020-2026 | 1564 | 90.7 | weekdays | 0 | 1720 | 6 | 1739 | 30.7 | 3192.3 | 68.6 |

### Point-in-time fundamentals (S&P-linked symbols, quarterly statements)

| Period (period end) | Quarterly periods | With filing date % | Filing before period end | With key fields % | Lag p10 / p50 / p90 days (last year of period) |
|---|---|---|---|---|---|
| 1990-1999 | 16924 | 99.4 | 29 | 91.2 | 0 / 44 / 84 |
| 2000-2009 | 26917 | 84.5 | 19 | 94.9 | 9 / 37 / 57 |
| 2010-2015 | 18052 | 93.9 | 28 | 96.7 | 21 / 36 / 56 |
| 2016-2019 | 12129 | 98.3 | 22 | 98.1 | 21 / 35 / 56 |
| 2020-2026 | 19274 | 99.5 | 7 | 98.7 | 22 / 31 / 38 |

### Terminal exits (S&P removals)

| Period | Removals | Unmatched (no EODHD series over the interval) | Series ends within 10 days (terminal) | Terminal by reason: acquisition / bankruptcy / spin-off / migration / other / none |
|---|---|---|---|---|
| 1990-1999 | 120 | 108 | 5 | 0 / 0 / 0 / 0 / 0 / 5 |
| 2000-2009 | 276 | 188 | 32 | 3 / 0 / 0 / 0 / 0 / 29 |
| 2010-2015 | 113 | 54 | 24 | 20 / 0 / 1 / 0 / 1 / 2 |
| 2016-2019 | 108 | 44 | 24 | 21 / 0 / 0 / 0 / 0 / 3 |
| 2020-2026 | 142 | 18 | 48 | 35 / 0 / 0 / 0 / 3 / 10 |

A classified exit names the event type only. No local source gives the cash or share consideration, so no terminal return is verified (finding `F-1` applies to the app as well).

### Listings and delistings (stocks, from the security master)

| Venue | Period | Priced symbol-years | Series ended | Ended and flagged delisted % | DelistedDate in period |
|---|---|---|---|---|---|
| US-major | 1990-1999 | 27274 | 771 | 100.0 | 747 |
| US-major | 2000-2009 | 62419 | 3322 | 100.0 | 3202 |
| US-major | 2010-2015 | 37895 | 1464 | 100.0 | 1408 |
| US-major | 2016-2019 | 27368 | 1926 | 100.0 | 1858 |
| US-major | 2020-2026 | 51697 | 5563 | 99.8 | 5371 |
| US-otc | 1990-1999 | 5652 | 0 | n/m | 0 |
| US-otc | 2000-2009 | 34248 | 0 | n/m | 0 |
| US-otc | 2010-2015 | 38265 | 1 | 100.0 | 1 |
| US-otc | 2016-2019 | 31850 | 0 | n/m | 0 |
| US-otc | 2020-2026 | 71432 | 488 | 2.5 | 26 |
| Europe (18 venues) | 1990-1999 | 17135 | 1 | 100.0 | 0 |
| Europe (18 venues) | 2000-2009 | 75131 | 6 | 100.0 | 0 |
| Europe (18 venues) | 2010-2015 | 93574 | 542 | 100.0 | 0 |
| Europe (18 venues) | 2016-2019 | 80884 | 2997 | 99.9 | 0 |
| Europe (18 venues) | 2020-2026 | 157848 | 8695 | 99.1 | 0 |

---

## 5. S&P 500 Membership, Unmatched Intervals, and Exits (S5)

- **Lenient coverage and shares coverage (`out/membership_coverage_by_year.csv`):**
  - `1990–1999`: `M1_lenient = 56.7%`, `cap_known / covered = 78.8%`
  - `2000–2009`: `M1_lenient = 76.4%`, `cap_known / covered = 76.5%`
  - `2010–2015`: `M1_lenient = 87.1%`, `cap_known / covered = 90.0%`
  - `2016–2019`: `M1_lenient = 93.7%`, `cap_known / covered = 95.4%`
  - `2020–2026`: `M1_lenient = 99.0%`, `cap_known / covered = 97.3%`
  - `M2` remains `n/m` because missing members lack contemporaneous cap weights.
- **Unmatched intervals (`out/membership_unmatched.csv`):** `416` of `1,262` intervals (`236` `partial_span`, `180` `no_series`).
  - **Only 4 open intervals are unmatched:** `WBD` (`no_series`, `list_delisted=1`, 0 rows), `FOXA` (starts `2019-03-12`), `FOX` (starts `2019-03-13`), and `IR` (starts `2017-05-12`).
  - **1997-12-31 start cutoff:** Many older delisted US series begin exactly on `1997-12-31` (e.g., `ENRNQ.US`, `BCR.US`, `AET.US`, `RTN.US`), failing full-span matches for intervals starting `1996-01-02`.
  - **Ticker reuse and missing bankruptcies:** `MON.US` (`2021-03-16`–`2022-12-30`, later SPAC) is correctly rejected for Monsanto (removed `2018-06-07`). `LEHMQ.US` has `no_series`.
  - **Recent `2020–2026` renames / `no_series`:** `FB`, `WLTW`, `VIAC`, `UTX`, `RE`, `SEE`, `WRK`, `INFO`, `TIF`, `VAR`, `WCG`, `XEC`. Holiday gaps caused `JNPR` (`2025-07-02` vs `2025-07-09`) and `RHT` (`2019-07-08` vs `2019-07-15`) to miss `SLACK = 5` days.
- **Spot checks:** `AAPL.US` (`1980-12-12`–`2026-10-16`, `11,554` rows, old layout), `SPY.US` (`1993-01-29`–`2026-10-16`, `8,487` rows), `BRK-B.US` (`1996-05-09`–`2026-10-16`, `7,659` rows), and acquisitions `CELG`, `TWTR`, `ATVI`, `PXD`, `DFS` all matched with `terminal=true, reason_class=acquisition`. `ENRNQ.US` (`1997-12-31`–`2004-11-17`, `1,731` rows) reflects OTC continuation rather than NYSE delisting and is `reason_class=none` because Wikipedia's table uses `ENE`.
- **Terminal exits (`out/terminal_exits.csv`, `759` rows):** `133` terminal, `412` unmatched, `31` overlapping (`terminal=true && matched=false`, union `514`; `2` overlapping in `2020–2026`: `RTN`, `JNPR`). In 2023, `SIVB` and `FRC` classify as `other` (FDIC receivership text is not matched by `"bankrupt" | "chapter 11"`). `10` terminal exits in `2020–2026` are `none` (mostly ticker renames absent from Wikipedia's removals table, plus `EQR` on `2026-08-18`).

---

## 6. Price Quality, Listings, and Identity (S3, S4, S6)

- **Member read integrity (`out/cache/members.log`):** `40,089 / 40,089` members read for `1,775` symbols in `2,733.9 s`, `0` unreadable (`out/unreadable_members.csv` was not created).
- **Pre-1993 calendar artifact:** `sp500` `1990–1999` shows `Rows / expected % = 131.9%` (`us_sample` `111.1%`) because `SPY.US` begins `1993-01-29`, so `1990–1992` rows have `0` expected sessions. Restricted to `1993–1999`, `sp500` is `100.1%` (January 1993 rows precede `SPY.US`) and `us_sample` is `96.3%`.
- **European adjustment anomaly (`eu_sample`):** `3,192.3` unrecorded adjustments per 10k rows and `30.7%` dividend agreement in `2020–2026` (similar elevated rates across all periods). Root cause is not yet investigated (Stage 2 diagnostic; do not use European EODHD `adjusted_close` without resolving).
- **Price breaks (`out/price_breaks.csv`):** `71` rows across all three groups (`sp500` `27` [`26` in `1990–2026`, `1` in `1983`], `us_sample` `12`, `eu_sample` `32`; note the CSV has no `group` column). All `5` `sp500` breaks in `2016–2026` (`FPC.US` 2016, `PPW.US` 2017, `JH.US` 2018, `MER.US` 2018, `LDG.US` 2021) are multi-year post-delisting/reuse gaps.
- **Broad listings (`out/listings_summary.csv`):**
  - `US-major` stocks: `22,679` symbols, `19,078` priced, `3,595` on the delisted list with no prices, `886` priced stocks with warrant/unit/right/preferred/note names.
  - `US-otc` stocks: `28,167` symbols, `11,618` priced, `16,538` delisted-list symbols with no prices.
  - `Europe (18 venues)`: `17` of `18` venues present (`MI` Milan is absent). `F` has `20,444` symbols / `16,147` priced (`4,295` delisted without prices); `LSE` `6,660` / `6,650` (`10`); `XETRA` `1,614` / `1,610` (`4`); `PA` `1,551` / `1,550` (`0`); `ST` `1,615` / `1,615` (`0`). `DelistedDate` is `0` across all European rows; `IsDelisted` / `list_delisted` is `99.1%–100.0%` populated on ended series.
- **Identity conflicts (`out/identity_conflicts.csv`, `3,239` rows; `out/identity_summary.csv`):** shared CIK same-start `878` `US-major`, `22` `US-otc`; overlap `598` `US-major`, `248` `US-otc`; sequence (split ticker change) `138` CIK, `60` ISIN (`US-major`); `isin_mismatch` `2` (`OL`). Nothing is merged automatically.

---

## 7. Point-in-Time Fundamentals (S7)

- **Synthetic pre-2007 filing dates (`out/fundamentals_pit_by_year.csv`):** `lag_p10 / p50 / p90 = 0 / 0 / 0` for `1985–1992` and `lag_p10 = 0` for `1993–2006` (EODHD defaults `filing_date = period_end`). Consequently, `M4` before `2007` overstates true point-in-time availability. From `2010–2025`, `lag_p50` is realistic (`34–36` days; `p90` `51–58` days). `2026` `p90 = 38` is right-censored by the October archive cutoff.
- **Negative lags (`filing_before_period_end`):** `29` (`1990–1999`), `19` (`2000–2009`), `28` (`2010–2015`), `22` (`2016–2019`), `7` (`2020–2026`).
- **1999 `M4` vs `M4_lag90` quirk:** `fund_by_filing_date = 2,820` vs `fund_by_filing_or_lag90 = 2,819` (`1` row difference where `latest()` selects a newer undated incomplete period once `period_end + 90 <= d`, overriding an older complete period).
- **Known S7 gap:** Cross-checking EODHD filing dates against SEC EDGAR `companyfacts` / `submissions` (`work2/data/raw/sec_edgar`, US from 2009) was not implemented in `membership.rs` and is deferred to Stage 2.

---

## 8. Benchmarks, FX, and Cash Rates (S8)

- **Archive ETF proxies (`out/benchmarks_fx_inventory.csv`):** Only `3` of `24` candidate proxies carry price rows (all with dividends): `SPY.US` (`1993-01-29`–`2026-10-16`, `8,487` rows), `VTI.US` (`2001-05-31`–`2026-10-16`, `6,383` rows), and `VEA.US` (`2007-07-26`–`2026-10-16`, `4,838` rows). The other `21` (including `IVV`, `VOO`, `VT`, `ACWI`, `URTH`, `EFA`, `VGK`, `IWDA`, `SWDA`, `EUNL`, `VWRL`, `VWCE`, `CSPX`, `SXR8`, `IUSA`, `VUSA`, `MDY`) have `0` price rows. No `INDX` index series are present.
- **Archive FX and rates:** `EURUSD.FOREX`, `EURDKK`, `EURNOK`, `EURSEK` from `1975`; `EURGBP` from `1986`; `GBPUSD` from `2002`; USD majors from `1971`; `AUDUSD` from `1979`; ECB EUR reference rates from `1999-01-04` (`7,116` rows). `EURIBOR` 1W–12M from `2000`, `EONIA` `2000–2021`, `EFFR` from `2018`, `LIBORUSD` to `2023/2024`. No €STR or T-bill series inside the archive.
- **Local `root-ae` coverage (already on disk):** `ecb_overnight_rates.json` provides EONIA + €STR from `1999-01-04` to `2026-11-23` (`7,142` rows, split `2019-10-01`). `vwce_proxy_vwrl_as.json` provides `VWRL.AS` (EUR) from `2013-06-05` to `2019-07-29` (`1,569` rows, spliced to `VWCE` `2019-07-29`).

---

## 9. yfinance and EODHD Splice Check (S9, Audited 1,775-Symbol Subset)

Because the owner is on metered internet data, S9 ran with `--audit-subset` (the exact `1,775` symbols already cached by `members`: S&P 500 + 300 US-major + 300 Europe + `SPY.US`), comparing `2024–2026` daily adjusted-close returns at a `0.1%` tolerance (`out/yf_eodhd_overlap.csv`, `out/cache/splice.log`):

- **Run summary:** `2,496 / 2,496` archive members read in `27.9 s`, `0` unreadable. C: free went `87.90 → 87.95 GB` (`+0.05 GB`, virtually zero extra download).
- **Coverage:** `4,102` Yahoo symbols in `root-ae` (2024+ rows) → **`626` mapped** into the `1,775`-symbol subset, **`0` mapped without EODHD data**, **`625` compared** (`common_return_days > 0`). The `1` uncompared row is `KVUE` (`KVUE.US`, only `1` yfinance row on `2026-10-30`). `SPY` is absent from `root-ae`.
- **Agreement (`|Δr| > 0.1%`):** **`133` of `446,564` return days (`0.0298%`)**.
  - **US (`624` symbols):** `128 / 445,838` (`0.0287%`).
  - **Europe (`1` symbol, `ABF.L` / `ABF.LSE`):** `5 / 726` (`0.6887%`).
  - **Disagreement distribution across the `625` compared symbols:** `0` bad days: `522` (`83.5%`); `1` bad day: `81`; `2` bad days: `16`; `3` bad days: `5`; `5` bad days: `1`.
- **End dates:** `eodhd_last` (including `gap_daily`) is `2026-11-13` for `625 / 626` (`KVUE` `2026-10-30`). `yf_last` is `2026-12-08` for `623 / 626` (`TECH` `2026-12-02`, `AES` `2026-12-01`, `KVUE` `2026-10-30`).
- **Spot checks (including old-layout fix verification):** `AAPL`, `XOM`, `MSFT`, `NVDA`, `AMZN`, `GOOGL`, `JPM`, `BRK-B` all have `720 / 720` common return days with `0` disagreements.
- **Highest-disagreement symbols (top 15):**

| Yahoo | EODHD | Common days | Disagree > 0.1% | `eodhd_last` | `yf_last` |
|---|---|---:|---:|---|---|
| `ABF.L` | `ABF.LSE` | 726 | 5 | 2026-11-13 | 2026-12-08 |
| `ETN` | `ETN.US` | 720 | 3 | 2026-11-13 | 2026-12-08 |
| `TJX` | `TJX.US` | 720 | 3 | 2026-11-13 | 2026-12-08 |
| `AON` | `AON.US` | 720 | 3 | 2026-11-13 | 2026-12-08 |
| `COP` | `COP.US` | 720 | 3 | 2026-11-13 | 2026-12-08 |
| `CRH` | `CRH.US` | 720 | 3 | 2026-11-13 | 2026-12-08 |
| `ACN` | `ACN.US` | 720 | 2 | 2026-11-13 | 2026-12-08 |
| `LH` | `LH.US` | 720 | 2 | 2026-11-13 | 2026-12-08 |
| `TECH` | `TECH.US` | 720 | 2 | 2026-11-13 | 2026-12-02 |
| `STLD` | `STLD.US` | 720 | 2 | 2026-11-13 | 2026-12-08 |
| `SW` | `SW.US` | 592 | 2 | 2026-11-13 | 2026-12-08 |
| `EG` | `EG.US` | 720 | 2 | 2026-11-13 | 2026-12-08 |
| `CB` | `CB.US` | 720 | 2 | 2026-11-13 | 2026-12-08 |
| `FRO` | `FRO.US` | 720 | 2 | 2026-11-13 | 2026-12-08 |
| `PAYC` | `PAYC.US` | 720 | 2 | 2026-11-13 | 2026-12-08 |

- **Caveats & remaining scope:**
  - `for_each_member` reads in archive offset order (`gap_daily` ~21.1 GB before `daily` ~23.7 GB), so `daily` overwrites `gap_daily` on any overlapping seam date; ex-dividend dates between `2026-10-16` and `2026-11-13` can shift the `adjusted_close` basis on 1 seam day (consistent with `81` single-day disagreements; exact seam dates were not isolated).
  - The remaining `3,476` Yahoo symbols in `root-ae` outside the `1,775`-symbol subset (including extra ETFs and European equities) are not yet spliced and can be checked later by running `hugin_audit splice` without `--audit-subset` on unmetered internet.
  - Note: `splice.rs` `bench()` (line 30) retains the unused `nth(5)` fallback pattern (not touched; `SPY`/`VTI`/`VEA` use `symbol=`).

---

## 10. App Code Audit (S10, `out/app_audit.md`)

Verified at `b757956e` via `research/qvmr/app_audit/test_spec_rules.py` (`4 passed, 1 strict xfail`). All gaps are **reported, not fixed**:

- **Pass:** DEC-16 verified zero recovery is `-100%`; no terminal value invented from last close; DAT-39 `ListingHistory.snapshot` is half-open (`valid_from <= t < valid_to`) and gates by `known_at <= cutoff`.
- **`F-1` (strict xfail):** DEC-16 `_terminal_return` (`src/etf_cockpit/analysis/decision/rank_validation.py` L1748–1756) rejects any reported delisting return other than `-1` (`delisting_return_holding_period_basis_unverified`), causing the whole decision date to fail non-randomly whenever a verified acquisition occurs.
- **`F-2` (code reading):** PRT-64 `_liquidate_delistings` (`src/etf_cockpit/portfolio/paper_bots_execution.py` L908–962) liquidates a delisted replay position using the last close as the sizing price.
- **`F-3` (code reading):** BKT-01 `run_backtest` (`src/etf_cockpit/backtest/engine.py` L1735–1738) uses `complete_mask = selected_raw.notna().all(axis=1)` (complete-case matrix, unsuitable for changing stock universes).
- **`N-1` (note only):** DEC-16 holiday rule (`rank_validation.py` L1721–1724) values an exit using the last own close up to 4 days earlier (research label valuation, not a tradable fill).

---

## 11. Stage 2 Go/No-Go, Repair/Download List, and Open Decisions

### Go/no-go matrix

| Scope | Grade | Stage 2 status | Condition / constraint |
|---|---|---|---|
| S&P 500 stocks, `2016–2019` | C / C | **Conditional GO** | Short 4-year development window; `M7 = -23.2 pp`; must address `F-1`–`F-3` and quarantine `5` breaks (`2016–2026`); no verified terminal payouts locally. |
| S&P 500 stocks, `2020–2026` | C / C | **Conditional (contaminated)** | Already seen/re-tested in `strategy-ae`; label explicitly as retrospective/seen; do not treat as untouched holdout. |
| S&P 500 stocks, `1996–2015` | D / D | **NO-GO** | Fails M1 (`49.6%–84.6%`), extreme survivorship bias (`M7 = -73.8` to `-33.9 pp`), synthetic filing dates pre-2007. Needs external membership/price repair. |
| S&P 500 stocks, `1990–1995` | D / D | **NO-GO** | No local membership source. |
| US broad stocks | D | **NO-GO** | No external membership source; `3,595` `US-major` and `16,538` `US-otc` delisted stocks lack prices; `886` derivative-named stocks; duplicate CIKs. |
| Europe broad stocks | D | **NO-GO** | No external membership source; `MI` absent; `eu_sample` has `3,192.3` unrecorded adjustments / 10k rows; `DelistedDate = 0`. |
| ETF strategies (`SPY`/`VTI`/`VEA` + `root-ae`) | n/a | **GO (with `root-ae`)** | `SPY`/`VTI`/`VEA` have full EODHD prices + dividends; EUR UCITS ETFs (`VWCE`/`VWRL`/`IWDA`) and EONIA+€STR live in `root-ae`. |

### Repair / download list

| Item | Size / cost | Location / status |
|---|---|---|
| Full S9 `splice` (`4,102` Yahoo symbols) | `~5.8 GB` if Drive cache warm; up to `~13.3 GB` if evicted | Defer to unmetered internet (`hugin_audit splice`). |
| S7 SEC EDGAR filing-date check (US 2009+) | `0 GB` (local) | Use `work2/data/raw/sec_edgar` (`665` `companyfacts`, `2,165` `submissions`). |
| `eu_sample` unrecorded-adjustment diagnostic | `0 GB` while cache warm | Inspect raw `close`/`adjusted_close` ratio & currency (e.g., GBX/GBP, rounding). |
| Recent S&P 500 rename/spin-off mapping | `0 GB` (local) | Resolve `WBD`, `FOXA`, `FOX`, `IR`, `FB`, `WLTW`, `VIAC`, `UTX`, `RE`, `SEE`, `WRK`, `INFO`, `TIF`, `VAR`, `WCG`, `XEC`, and `JNPR`/`RHT` holiday-gap slack. |
| EUR cash rate & benchmark splice | `0 GB` (local) | Use `root-ae` `ecb_overnight_rates.json` (EONIA+€STR) and `vwce_proxy_vwrl_as.json` (`VWRL.AS`→`VWCE`). |
| Verified terminal / acquisition payouts | External / likely licensed | Not present in local archive; required to resolve M5 and unlock `F-1` crediting. |
| Pre-1996 / full survivorship-free US/EU constituent history + `MI` | External / likely licensed | Not present locally; required to lift pre-2016 or broad universes above D. |

### Open owner decisions (Stage 1 gate)

1. **Stage 2 go/no-go:** Proceed with ETF strategies and/or S&P 500 `2016–2019` (+ labeled contaminated `2020–2026`), invest in repairs first, or stop?
2. **App findings `F-1`–`F-3`:** Open separate bounded PRs/issues for financial-behavior fixes (requires owner go + repository review gates)?
3. **Deferred checks:** Run the zero-download SEC filing-date check and `eu_sample` diagnostic in Stage 2, and queue full S9 `splice` for unmetered internet?
4. **Branch:** Push `research/qvmr-stage1-20261216` or keep local?

---

## 12. Evidence Index

- Plan & report: `research/qvmr/PLAN.md`, `research/qvmr/DATA_INTEGRITY_REPORT.md`
- Audit tool & tests: `research/qvmr/hugin_audit/`, `research/qvmr/app_audit/test_spec_rules.py`
- Generated outputs (`research/qvmr/out/`): `app_audit.md`, `benchmarks_fx_inventory.csv`, `fundamentals_pit_by_year.csv`, `identity_conflicts.csv`, `identity_summary.csv`, `inventory_by_year.csv`, `listings_by_year.csv`, `listings_summary.csv`, `membership_coverage_by_year.csv`, `membership_unmatched.csv`, `price_breaks.csv`, `price_quality_by_year.csv`, `report_tables.md`, `s0_parity.csv`, `s2_layout.csv`, `terminal_exits.csv`, `yf_eodhd_overlap.csv`
- Git-ignored caches & run logs (`research/qvmr/out/cache/`): `zip_dir.tsv.zst`, `master.tsv`, `year_rows.tsv.zst`, `master.log`, `members.log`, `splice.log`, `run_s5_s11.log`
