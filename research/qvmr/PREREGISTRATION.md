# QVM-R Stage 2: ETF-First Pre-Registration

- **Frozen date:** 2026-12-17 (written **before** computing any strategy return, Sharpe ratio, CAGR, or drawdown)
- **Branch:** `research/qvmr-stage2-20261217` (from `research/qvmr-stage1-20261216` `ff1953e9`; base `origin/main` `b757956e`)
- **Execution authority:** `execution_allowed=false` (research only; no promotion, champion, or live orders)
- **Trial registry:** `research/qvmr/out/trial_registry.csv` (`56` rows: `52` active trials + `4` passive/reference baselines; strictly `<= 60`)
- **Network / Drive reads:** `0 GB` (all inputs reside in read-only local `C:\dev\research\root-ae` and Stage 1 outputs)
- **Immutability:** Any change made after computing the first Stage 3 strategy return must be logged in an append-only `research/qvmr/out/stage2_registry_changes.csv`; do not edit this document or `trial_registry.csv` silently afterwards.

---

## 1. Evidence Tier and Contamination Disclosure

- **Tier 1 (original point-in-time vintages): empty.** `prices_daily.parquet` stores `known_at` at fetch time (reconstructed PIT under OD-1 b: unrevised daily closes available at session close), and `vwce_proxy_vwrl_as.parquet` is a reconstructed proxy splice.
- **Tier 2 (all results in Stage 3/4):** reconstructed PIT, EUR base currency, exploratory only. No Stage 3/4 result alone justifies live execution or promotion.
- **Contamination disclosure:** Earlier repository work (`R214`, `S-01`, shadow challengers, and `research/strategy-ae-20261211`, which evaluated `VUSA.AS` and spliced `VWCE` across `2012–2026`) already inspected `2010–2026`. **No window in `2010–2026` is an untouched holdout.**
  - `strategy-ae` tested only S&P 500 single-stock strategies (none beat both `VUSA.AS` and `VWCE` significantly). Still, because the macro/benchmark path of `2010–2026` is already known to the owner, the `2020–2026` outer window is strictly labelled **retrospective / already seen**.
  - The only truly unseen confirmatory test is **prospective paper trading** after Stage 3 freeze.
- **Note on QVM-R spec §7:** The verbatim QVM-R spec pasted in the earlier session is not stored in this workspace. This pre-registration implements the recorded constraints (`PLAN.md` §8: `<= 60` trials, frozen registry, EUR benchmarks, `execution_allowed=false`, no look-ahead, no zero-fill).
- **Note on ETF survivorship:** `root-ae` contains surviving UCITS ETFs present in `universe_store.json` (`61`) and EODHD's symbol master (`111` additional). Liquidated/delisted historical UCITS ETFs are absent; therefore, ETF selection is conditioned on surviving listings (mitigated by restricting primary universes to broad, flagship asset-class indices rather than narrow thematic ETFs).

---

## 2. Inputs and Verified Reference Checks (`out/etf_reference_checks.csv`)

Audited by `hugin_audit etf-audit` (`0.00 GB` Drive delta, zero returns computed):

| Dataset | Verified fact |
|---|---|
| `prices_daily.parquet` | `4,122` distinct IDs (`61` `universe_store` ETFs + `111` `eodhd_master` unlisted ETFs = `172` audited ETFs; `2,708` stocks; `28` equity certificates; `1` certificate; `1,213` remaining unlisted, mostly `.T` `369`, no-suffix `417`, `.HK` `149`, `.NS` `68`, `.MI` `51` [`MI` absent from EODHD master]). `0` undated ETF rows. |
| `VWRL.AS` → `VWCE` splice | Splice date `2019-07-29` (`benchmark_reference.py::vwce_benchmark_series`). `VWRL.AS`: `1,569` rows (`2013-06-05`–`2019-07-29`, `0` dups, `0` non-positive, `max_gap=5`, anchor `69.501320`). `VWCE` own: `1,873` rows (`2019-07-29`–`2026-12-08`, `0` before splice, anchor `71.849998`). Chaining factor `71.849998 / 69.501320 = 1.03379329`. Spliced `VWCE`: `3,441` rows, `max_gap=6`. |
| `VUSA` (S&P 500 EUR) | `3,719` rows (`2012-05-22`–`2026-12-08`, `max_gap=5`, `0` `|r| > 20%`). Overlap with spliced `VWCE`: `3,439 / 3,441` sessions. |
| ECB overnight rates | `7,142` rows (`5,311` EONIA `1999-01-04`–`2019-09-30` + `1,831` €STR `2019-10-01`–`2026-11-23`), `0` dups, `0` non-finite, `0` bad split rows, `0` gaps `> 5` calendar days (`max_gap=5`), range `-0.5930%` to `5.7500%`. **`11` spliced `VWCE` sessions fall after `2026-11-23`.** |
| `fx.parquet` | `25` `*/EUR` pairs (yfinance). `USD/EUR`: `5,973` rows (`2003-12-01`–`2026-12-08`, `0` dups, `0` non-positive, `max_gap=18`). `GBP/EUR`: `6,026` rows (`2003-09-17`–`2026-12-08`, `max_gap=26`). |
| `pit_execution_costs_v1.parquet` | `775,467` month-end rows (`order_value_eur = 1000`, `execution-cost-v1`, includes fixed €1 commission/side = `20 bps` round-trip plus modelled spread/slippage/uncertainty). |

### Quarantined / excluded ETFs (`out/etf_universe_inventory.csv`)
Selected **before** viewing any return statistic, strictly on data-quality and metadata checks:
- **Corrupted adjusted closes (`|r| > 20%` without split):** `SC0J.DE` (`63` events, `max_gap=24`), `H4ZT` (`37` events, `1,296` zero-vol days), `XMLA.L` (`10` events, `53.56%` coverage, `max_gap=63`).
- **Identity / currency collision:** `ROGS` (`provider_symbol=ROGS.OL`, `NOK` — Norwegian bank Rogaland Sparebank, mislabeled as US ETF), `SPCX` (`enabled=false`, `EUR`/`USD` collision, `124` rows, ADV `€12.8B`).
- **Stale tickers (ended `2026-10-23`):** `CTEC.AS` (`max_gap=36`), `JEDI.DE`, `SEC0.DE`, `VFEM.AS`, `VUSA.AS`.
- **Duplicate listings:** `VUSA.AS` (duplicate of `VUSA`), `VFEM.AS` (duplicate of `VFEM`), `EUNK` (duplicate of `IMAE.AS`, which has verified ISIN `IE00B4K48X80` and `38` vs `574` zero-vol days).
- **Mislabeled `universe_store.json` names (reported, not fixed):** `EUDF` (WisdomTree Europe Defence, labeled iShares Quality Dividend), `EXUS` (Xtrackers World ex-USA, labeled iShares), `XDWU` (`IE00BM67HQ30` Utilities, labeled broad MSCI World), `VUSA`/`VFEM` (store says `VUSA.L`/`VFEM.L` GBP, actual price series are `VUSA.AS`/`VFEM.AS` EUR).
- **Thin LSE global sector ETFs (`SPDR` / `Xtrackers` `*.L`):** `71%–83%` weekday coverage and `40%–86%` zero-volume days; excluded from the Stage 2 trial budget.
- **Short history (`< 504` rows) or extreme gaps (`max_gap > 30`):** excluded from primary universes (e.g., `ALLW.DE`, `ADTC.DE`, `EUDF`, `VGGF.DE`, `DBMFE.PA`, `FINW.L` `max_gap=64`, `XFNT.L` `max_gap=117`, `CSPXJ.SW` `max_gap=46`, `FPXU.PA` `max_gap=51`).
- **Missing defensive asset classes:** no physical gold ETC (e.g., `SGLD`/`IGLN`) and no long-duration EUR sovereign bond ETF (e.g., `EUNA`/`AGGH`) exist pre-2017 among the `172` audited ETFs. Defensive allocation relies on `XEON.DE` (EUR overnight cash, from `2008-01-02`) and `ITPS.SW` (US TIPS, from `2009-01-06`).

---

## 3. Fixed Universes (All Selected Strictly by Breadth, Span, and Quality)

| ID | Risky assets (`instrument_id`) | Cash / safe asset | Common start | FX needed | Coverage range | Role |
|---|---|---|---|---|---|---|
| `U0_BENCH` | `VWCE` (spliced from `2013-06-05`), `VUSA` (`2012-05-22`), `IWDA.L` (`2009-09-25`) | `XEON.DE` | varies | `IWDA.L`: `USD/EUR` | `85.0%–98.0%` | Single-index trend & vol-managed |
| `U1_EUR` | `VUSA`, `SXRV_NASDAQ100`, `IMAE.AS`, `SXRJ_EMU_SMALL`, `VFEM` (`5` EUR ETFs) | `XEON.DE` | `2012-05-22` | **None (100% EUR)** | `95.4%–98.0%` | Primary regional equity universe |
| `U2_MULTI` | `U1_EUR` + `ITPS.SW` (US TIPS), `CSEMAS.SW` (EM Asia) (`7` ETFs) | `XEON.DE` | `2012-05-22` | `USD/EUR` for 2 ETFs | `95.3%–98.0%` | Multi-asset / TIPS + Asia universe |
| `U3_FACTOR` | `IWMO.L` (Mom), `IWQU.L` (Qual), `IWVL.L` (Val), `XDEW.L` (SP500 EW), `IWDA.L` (World), `EIMI.L` (EM IMI) (`6` ETFs) | `XEON.DE` | `2014-10-06` | `USD/EUR` | `85.0%–96.8%` | Secondary factor universe (shorter span, LSE `.L`) |

Note: `XEON.DE` (`LU0290358497`, EUR, `2008-01-02`–`2026-12-08`, `97.41%`, `max_gap=6`, latest ADV `€31.6M`) is used as the tradable cash leg so cash switches pay explicit turnover cost. A side-by-side sensitivity replaces `XEON.DE` with uninvested ECB EONIA+€STR cash returns (ACT/360, `ecb_cash.py` formula, `0` transaction cost).

---

## 4. Windows, Calendar, Execution, FX, and Cost Rules

- **Evaluation cutoff:** **`2026-11-23`** (last ECB overnight rate date; `11` later `VWCE` sessions are excluded so cash comparisons are exact).
- **Split (fixed):**
  - **Development:** first valid post-warm-up month-end through **`2019-12-31`**.
  - **Retrospective outer window (already seen / contaminated):** **`2020-01-01`** through **`2026-11-23`**.
- **Calendar & rebalance:** Monthly, on the **last common trading session** of each calendar month where `VUSA` and spliced `VWCE` (when active) both have rows (XETRA/Euronext alignment; avoids the 1 May / US holiday drop found in `strategy-ae`).
- **Execution delay:** `1` common session — signals use closes up to and including decision date `t`; trades execute at the close of `t + 1`.
- **Missing data (no forward-fill):**
  - Signal price on `t` or `t - L`: use exact `t` (and `t - L` session index in that asset's own series; require the lookback date `t - L` to lie within `1.15 * L` trading-calendar days so long gaps are never disguised as recent prices). If unavailable, the asset is ineligible at `t`.
  - Execution price on `t + 1`: never forward-fill. If a held or selected asset lacks a valid `adjusted_close > 0` on `t + 1`, its weight change/window is marked unavailable and logged (and reported as % missing windows).
  - FX conversion (`USD/EUR`): use exact date `d` `rate` from `fx.parquet`; never forward-fill across a gap `> 5` business days (note `USD/EUR` has `max_gap=18` — affected windows are flagged and fail closed).
- **Leverage & shorting:** Long-only, fully unlevered (`w_i >= 0`, `sum w_i = 1`).
- **Tie-breaker:** Ascending `instrument_id`.
- **Transaction costs (turnover-aware, on traded one-way weight `0.5 * sum |w_new - w_post_drift|`):**
  - **Primary (qualifying):** `pit_execution_costs_v1.parquet` latest `round_trip_cost_bps` with `known_at <= t`, charging half of each instrument's round-trip bps per traded side: `cost_t = sum_i |w_{i,new} - w_{i,drift}| * (rt_bps_i / 20_000)` (a 100% sell of A into a 100% buy of B pays `0.5 * rt_A + 0.5 * rt_B`).
  - **Stress:** `2.0 ×` primary `rt_bps` (`backtest_default.yaml`).
  - **Ticket-size sensitivity (reported, not qualifying):** flat `10`, `20`, and `40 bps` round-trip (because `pit_execution_costs_v1` prices `€1,000` tickets where €1/side commission = `20 bps` alone; larger orders have lower fixed-commission drag).
  - **Taxes:** `tax_enabled = false` (`etf_tax_assumptions_v1.yaml`); `adjusted_close` includes net ETF-level withholding as reflected in fund prices; investor residence tax is not modelled.
  - **TER:** Already embedded inside ETF `adjusted_close` prices (do not subtract a second time).

---

## 5. Strategy Families (`out/trial_registry.csv` — 56 Rows Total)

All lookbacks are in trading sessions (`63` ≈ 3m, `126` ≈ 6m, `210` ≈ 10m, `252` ≈ 12m, `21` ≈ 1m skip). `B01–B04` are passive/reference baselines; the remaining **`52`** are active strategy trials (`<= 60` cap).

- **B — Baselines (`4` rows: `B01–B04`):** `VUSA` B&H, spliced `VWCE` B&H, `U1_EUR` equal-weight (monthly), `U2_MULTI` equal-weight (monthly).
- **T — Time-Series Trend / Absolute Momentum (`12` trials: `T01–T12`):** single asset (`VWCE` spliced, `VUSA`, or `IWDA.L`) held `100%` when signal `> 0`, else `100%` `XEON.DE`. Signals: `SMA210` (`adj > mean_210`), `SMA252`, `TSMOM126` (`r_126 > r_cash_126`), `TSMOM252`, and `TSMOM_blend` (equal-weight mean of `r_63 - r_cash_63`, `r_126 - r_cash_126`, `r_252 - r_cash_252`).
- **D — Dual Momentum (`12` trials: `D01–D12`):** select top `K` risky ETFs by return `r(L, skip)`, equal weight `1/K`; any selected slot whose `r(L, skip) <= r_cash(L, skip)` shifts to `XEON.DE`. Covers `U1_EUR` (`K ∈ {1,2,3} × L ∈ {126,252}` + `K=2` skip-`21d` variants) and `U2_MULTI` (`K ∈ {2,3} × L ∈ {126,252}`).
- **M — Cross-Sectional Momentum (`10` trials: `M01–M10`):** always invested (`100%` risky), top `K` equal-weight by `r(L, skip)`. Covers `U1_EUR` (`K ∈ {1,2,3} × L ∈ {126,252}`), `U2_MULTI` (`K ∈ {2,3}`, `L=252, skip=21`), and `U3_FACTOR` (`K=2`, `L ∈ {126, 252-skip21}`).
- **V — Inverse-Volatility & Volatility-Managed (`10` trials: `V01–V10`):**
  - `V01–V06`: inverse annualized realized volatility `w_i ∝ 1 / σ_i(L)` (`L ∈ {63, 126}`), long-only, `sum w = 1`, on `U1_EUR`, `U2_MULTI`, `U3_FACTOR`.
  - `V07–V10`: unlevered vol-managed benchmark `w = min(1.0, σ_target / σ_63d)`, remainder in `XEON.DE`, `σ_target ∈ {0.10, 0.14}` on spliced `VWCE` and `VUSA`.
- **C — Core-Satellite & Defensive Factor (`8` trials: `C01–C08`):** `U3_FACTOR` 4-factor EW (`IWMO/IWQU/IWVL/XDEW`), `50% VWCE + 50%` 4-factor EW, `70/30` and `50/50` core + `D05` (`U1_EUR` dual-mom top-2 `252d`), `70% VUSA + 30% D05`, `60% VWCE + 40% V03` (`U2_MULTI` inv-vol `63d`), and low-vol selection (bottom-`K` `126d` realized vol EW: `U1_EUR` `K=2`, `U2_MULTI` `K=3`).

*(Rejected strategy types per `strategy_templates_v1.yaml`: martingale, grid, RL agents — none included.)*

---

## 6. Metrics, Selection, and Multiple-Testing Inference (Stage 3/4)

- **Primary estimand (dual benchmark, matching `strategy-ae`):** annualised mean monthly log excess return in EUR, net portfolio minus benchmark (`VUSA` and spliced `VWCE`), over the exact same common months.
- **Secondary / risk metrics:** net CAGR, annualised volatility, Sharpe ratio (excess over ECB overnight cash), Sortino ratio, max drawdown, Calmar ratio, annualised one-way turnover, rolling 12-month P95 relative loss vs `max(R_VUSA, R_VWCE)` (and calibrated 95% UCB via 6-month CBB, `strategy-ae` §5), missing-window count, and cost-regime table (primary, `2×` stress, flat `10/20/40 bps`).
- **Two evaluation objectives (stated upfront — ETF trend/vol strategies often win on Sharpe/drawdown rather than raw CAGR):**
  1. **Total-return excess:** intersection-union test `p_joint = max(p_VUSA, p_VWCE)` on mean monthly log excess return (studentised 12-month circular block bootstrap, `B = 1,999`, one-sided).
  2. **Risk-adjusted Sharpe improvement:** Ledoit–Wolf / bootstrap difference `SR_p - SR_bench` (studentised 12-month CBB, `B = 1,999`) against both `VUSA` and spliced `VWCE`.
- **Multiple-testing control (across all `52` active trials on development `<= 2019-12-31`):**
  - White's Reality Check / Romano–Wolf step-down `p`-values and Hansen's SPA `p`-value (12-month CBB, `B = 1,999`).
  - Diagnostics: Deflated Sharpe Ratio (DSR, Bailey & López de Prado) and Probability of Backtest Overfitting (PBO, CSCV with `S = 8` or `10` blocks, purge `1` month).
- **Development selection rule (frozen before touching `2020–2026`):**
  - Select at most **3** candidates (at most 1 per objective/family: best excess-return `p_joint`, best Sharpe `p_joint`, and best drawdown-capped candidate with `max_DD >= 0.75 * max_DD(VWCE)`) subject to `missing_windows <= 5%` and `Romano–Wolf p <= 0.10` (if none passes `0.10`, still report the single top development trial on `2020–2026` labelled `EXPLORATORY_NO_EDGE`, for transparency).
- **Status labels (never promotion):** `DATA_INVALID`, `INSUFFICIENT_EVIDENCE`, `EXPLORATORY_NO_EDGE`, `EXPLORATORY_SUPPORTED` (Tier 2 only).
- **Stage 3 sanity gate (before trusting any number):** Verify the Rust backtest engine reproduces hand-computed returns, weights, drift, and turnover costs on a synthetic 3-asset fixture, and reproduces `B01`/`B02` buy-and-hold total returns directly from `prices_daily.parquet` to `1e-12`.
