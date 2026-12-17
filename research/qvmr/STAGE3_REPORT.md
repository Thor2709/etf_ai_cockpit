# QVM-R Stage 3 Report: ETF Development Backtests & Inference (`<= 2019-12-31`)

- **Date:** 2026-12-17
- **Branch:** `research/qvmr-stage3-20261217` (from `research/qvmr-stage2-20261217` `637189ab`; Stage 1 pushed at `ff1953e9`; base `origin/main` `b757956e`)
- **Execution authority:** `execution_allowed=false` (research only; no promotion or live orders)
- **Evidence tier:** **Tier 2** (reconstructed PIT closes, spliced `VWRL.AS` -> `VWCE` benchmark, EUR base currency, exploratory only)
- **Outer-window lock:** Development windows only (`max exit_date = 2019-12-02 <= 2019-12-31`). `load_data(dev_end)` discards all rows after `2019-12-31`; zero `2020–2026` prices are retained or used.
- **Network / Drive reads:** `0 GB` (local read-only `C:\dev\research\root-ae` only).
- **Pre-registration lock:** `PREREGISTRATION.md` and `out/trial_registry.csv` (`56` rows: `4` baselines + `52` active) are byte-identical to `637189ab`. Three post-first-run bug/implementation disclosures are recorded in `out/stage2_registry_changes.csv` (`C001–C003`).

## 1. Executive Verdict

**Status: `EXPLORATORY_NO_EDGE`.**

Across all `34` eligible active EUR trials (`missing_windows <= 5%`, `n >= 24`, `0.00%` missing after `C001` calendar alignment), **zero** trials pass the frozen dual-benchmark multiple-testing gate (`Romano–Wolf p <= 0.10` against both `VUSA` and spliced `VWCE`):

- In `all_common_2015_2019` (`49` months, `n_trials = 34`): `p_spa = 1.00000` (`p_rw_best = 0.98600`, `M01`) vs `VUSA`; `p_spa = 0.41600` (`p_rw_best = 0.50950`, `C04`) vs `VWCE`.
- In `core_2014_2019` (`65` months, `n_trials = 34`): `p_spa = 1.00000` (`p_rw_best = 0.99900`, `M01`) vs `VUSA`; `p_spa = 0.08200` (`p_rw_best = 0.09900`, `C04`) vs `VWCE`.
- Only **1** active trial has positive net log excess return vs `VUSA` (`M01`: `+0.07%/yr`, `p_cbb_vusa = 0.4880`), and only **1** has positive Sharpe difference vs `VUSA` (`M03`: `+0.008`, `p_sr_vusa = 0.4865`).
- The single-benchmark `C04` result against `VWCE` (`p_rw_vwce = 0.09900` in `core_2014_2019`) reflects passive US equity concentration: `C04` is `70% VUSA + 30% D05`, and `B01` (`100% VUSA`) itself beat `VWCE` by `+3.41%/yr` (`p_cbb_vwce = 0.0260`, `lcb95 = +0.69%/yr`, `sr_diff = +0.179`, `p_sr_vwce = 0.0315`). Against `VUSA`, `C04` lagged by `-0.40%/yr` (`p_cbb_vusa = 0.7015`, `p_rw_vusa = 1.0000`).
- Under the frozen fallback rule (`PREREGISTRATION.md` §6), **`M01`** (`U1_EUR` top-1 6m cross-sectional momentum) is recorded as the single top development trial for Stage 4 transparency, explicitly labelled **`EXPLORATORY_NO_EDGE`**.

## 2. Sanity, Parity, and Audit Checks

- **Engine & tests:** Offline Rust crate `hugin_audit` (zero new dependencies in `Cargo.toml`) compiled with `0` warnings and passed `23 / 23` unit tests (`cargo test --release --offline`, `0.00 s`), including the hand-computed 3-asset drift/turnover/cost fixture, FX 5-business-day cap, ECB ACT/360 cash return, lookback staleness, calendar intersection, and CBB short-series/overflow guards.
- **Buy-and-hold parity (`< 1e-12` gate):** `B01` (`VUSA`, `90` mo) error = `3.55e-15`; `B02` (`VWCE_SPLICED`, `77` mo) error = `4.44e-16`. Both pass.
- **Monthly output bounds (`out/stage3_dev_monthly.csv`):** `3,680` rows, `56` distinct trials, `decision_date` `2010-08-31` to `2019-10-31`, `min(entry_date) = 2010-09-01`, `max(exit_date) = 2019-12-02` (`<= 2019-12-31`).
- **FX conversions (`USD/EUR`, `<= 2019-12-31`):** `exact = 12,895`, `carry_1_5_bdays = 25`, `dropped_gap_gt_5 = 0`.
- **PIT cost fallbacks:** `826` `(asset, month)` lookups across `28` trials fell back to the earliest stored `pit_execution_costs_v1.parquet` row (mainly `VWCE_SPLICED` before `2019-07-29`: `B02 = 75`, `C03 = 75`, `C05 = 75`, `V07 = 72`, `V08 = 72`, and early `VUSA`: `B01 = 13`). The counter logs every held-asset lookup, including months with zero trade (`dw = 0`).
- **Runtime & disk:** Final rerun finished in `25.6 s` (`C:` free `85.70 -> 85.57 GB`, `-0.13 GB` attributable to concurrent unrelated processes; initial run was `24.6 s`, `86.03 -> 86.02 GB`). Zero reads from Google Drive.
- **Inference overflow check:** Zero values matching `|x| >= 1000` in `out/stage3_dev_inference.csv`. Degenerate single-spike baseline excess series (`B01` vs `VUSA`, `B02` vs `VWCE`) emit blank `lcb95` (non-finite `q95`), and trials with `n < 24` (`M09`, `M10`, `V05`, `V06`, `C01`, `C02`) emit blank CBB12 columns.

### Post-first-run changes (`out/stage2_registry_changes.csv`) & raw-run audit

- **`C001` (calendar bug fix):** The first run intersected only `VUSA` and `VWCE_SPLICED` (both Euronext Amsterdam pre-`2019-07-29`), omitting XETRA-closed holidays (`2012-12-31`, `2013-12-31`, `2014-12-31`, `2018-12-31`, `2016-10-03`). That dropped `30+` trials from aligned cohorts (leaving only `6 / 52` active trials: `T01`, `T02`, `T05`, `T06`, `V08`, `V10`) and pushed `D04`/`D05`/`M04`/`M05`/`C04` to `5.13%` missing. Intersecting `XEON.DE` (the XETRA cash leg shared by all 56 trials) implements the stated `XETRA/Euronext alignment` in `PREREGISTRATION.md` §4 with zero forward-fill and zero look-ahead.
- **`C002` (numerical bug fix):** `cbb_mean` and `cbb_sharpe_diff` now require `n >= 2 * block` (`>= 24` months for CBB12), and `cbb_mean` maps zero-variance bootstrap resamples to signed `±inf` (returning blank `lcb95` when `q95` is non-finite). This eliminated the `-1.379e+143` overflow on `B01`/`B02`/`M09` and bogus `n < 24` p-values (e.g., `M09` `p_sr_vwce = 0.0005` on `n = 5`).
- **`C003` (implementation disclosure):** `cbb_sharpe_diff` uses centered paired CBB12 (unstudentised, `B = 1,999`) rather than studentised Ledoit–Wolf CBB12 because `n = 49..65` provides only `4–5` full 12-month blocks, where studentised HAC Sharpe-diff SE is noisy.
- **Raw first-run footnote (pre-`C001`/`C002`):** `all_common_2015_2019` (`n_trials = 6`) gave `p_spa = 1.00000` (`p_rw_best = 0.99850`, `T02`) vs `VUSA` and `p_spa = 0.36950` (`p_rw_best = 0.69150`, `V10`) vs `VWCE`; `core_2014_2019` (`n_trials = 6`) gave `p_spa = 1.00000` vs `VUSA` and `p_spa = 0.46850` vs `VWCE`; `0 / 52` active trials had positive `mean_log_ex_vusa_ann` (`C04` best at `-0.58%/yr`) and `0 / 52` had positive `sr_diff_vusa` (`C04` best at `-0.022`).

## 3. Baselines and Benchmark Alignment

Benchmarks use gross buy-and-hold monthly returns (`B01.r_gross`, `B02.r_gross`) when forming excess returns, so `B01` and `B02` themselves show `-0.04%/yr` and `-0.03%/yr` net-minus-gross from the one-time initial entry cost.

| ID | Description | Months | Miss % | First Entry | Last Exit | CAGR Gross | CAGR PIT | Vol | Sharpe | Max DD | Calmar | TO/yr |
|---|---|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---:|
| `B01` | `VUSA` B&H (S&P 500 EUR) | 90 | 0.00% | 2012-06-01 | 2019-12-02 | 13.01% | 12.96% | 12.25% | 1.074 | -12.59% | 1.029 | 0.00 |
| `B02` | `VWCE_SPLICED` B&H (All-World EUR) | 77 | 0.00% | 2013-07-01 | 2019-12-02 | 11.41% | 11.38% | 11.89% | 0.988 | -13.75% | 0.827 | 0.00 |
| `B03` | `U1_EUR` 5-ETF EW (monthly) | 90 | 0.00% | 2012-06-01 | 2019-12-02 | 12.38% | 12.24% | 11.69% | 1.066 | -12.99% | 0.942 | 0.10 |
| `B04` | `U2_MULTI` 7-ETF EW (monthly) | 60 | 33.33% | 2012-06-01 | 2019-12-02 | 8.46% | 7.35% | 10.73% | 0.734 | -10.56% | 0.696 | 1.50 |

**Start-date alignment note:** Do not compare raw CAGRs across different start dates. Aligned gross `VUSA` (`B01`) CAGR through `2019-12-02` is `13.01%` (`2012-06-01`, `n = 90`), `14.00%` (`2012-12-03`, `n = 84`), `14.18%` (`2013-01-02`, `n = 83`), `14.75%` (`2013-04-02`, `n = 80`), `15.15%` (`2013-06-03`, `n = 78`), `15.28%` (`2013-07-01`, `n = 77`), `15.85%` (`2013-10-01`, `n = 74`), `15.06%` (`2013-12-02`, `n = 72`), `15.54%` (`2014-04-01`, `n = 68`), and `14.99%` (`2014-07-01`, `n = 65`). All `mean_log_ex_*`, `p_cbb_*`, and `sr_diff_*` metrics compare strictly on identical common months.

## 4. Missingness by Universe (Strict No-Forward-Fill Rule Kept Untouched)

- **`U0_BENCH` (EUR: `T01–T08`, `T11–T12`, `V07–V10`, `B01`, `B02`) and `U1_EUR` (`B03`, `D01–D08`, `M01–M06`, `V01–V02`, `C03–C05`, `C07`):** `34 / 34` active trials and `3 / 3` baselines have **`0` missing windows (`0.00%`)**.
- **`U2_MULTI` (`B04`, `D09–D12`, `M07–M08`, `V03–V04`, `C06`, `C08`):** `7.69%–33.33%` missing (`51–74` months). Every dropped window stems from SIX Swiss Exchange closures on `ITPS.SW`/`CSEMAS.SW` (chiefly `Jan 2` Berchtoldstag, `Aug 1` Swiss National Day, and `2015-07-01`/`2016-07-01`). All `10` active trials fail the `<= 5%` eligibility cap; the `XETRA/Euronext` calendar was not widened to include SIX.
- **`IWDA.L` trend (`T09`, `T10`):** `66.67%–67.89%` missing (`37` and `35` months). `IWDA.L` has `84.96%` weekday coverage (`1 / 0.85 = 1.18 > 1.15`), so it frequently fails the frozen `1.15 * L` staleness cap and UK bank holidays.
- **`U3_FACTOR` (`M09`, `M10`, `V05`, `V06`, `C01`, `C02`):** Only `1–15` valid months (`12.50%–75.00%` missing; `M10` shows `0.00%` only because its sole valid month was `2019-11-01 -> 2019-12-02` after years of `1.15 * L` staleness rejections on `85%`-coverage LSE `*.L` ETFs). The `1.15 * L` rule was left unchanged per `PREREGISTRATION.md` §4.

## 5. Multiple-Testing Cohorts (`out/stage3_dev_cohorts.csv`)

Both cohorts contain the exact same `34` active trials with complete coverage over the window (`12`-month CBB, `B = 1,999`, CSCV `S = 8` blocks, `1`-month purge):

| Cohort | Benchmark | Start Exit | End Exit | Months | `n_trials` | `p_spa` | `p_rw_best` | `best_trial` | `PBO (S=8, p=1)` |
|---|---|---|---:|---:|---:|---:|---:|---|---:|
| `all_common_2015_2019` | `VUSA` | 2015-12-01 | 2019-12-02 | 49 | 34 | 1.00000 | 0.98600 | `M01` | 0.3429 |
| `all_common_2015_2019` | `VWCE` | 2015-12-01 | 2019-12-02 | 49 | 34 | 0.41600 | 0.50950 | `C04` | 0.4000 |
| `core_2014_2019` | `VUSA` | 2014-08-01 | 2019-12-02 | 65 | 34 | 1.00000 | 0.99900 | `M01` | 0.3286 |
| `core_2014_2019` | `VWCE` | 2014-08-01 | 2019-12-02 | 65 | 34 | 0.08200 | 0.09900 | `C04` | 0.2286 |

## 6. Top Development Trials & Cost-Regime Sensitivity

Eligible pool: `34` active trials (`missing_pct <= 5%`, `n >= 24`). Top trials by objective:

| Role | ID | Rule / Universe | `n` | CAGR PIT | Sharpe | Max DD | `ex_VUSA` | `p_joint_ex` | `srd_VUSA` | `p_joint_sr` | `p_rw_VUSA` | `p_rw_VWCE` |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Best `p_joint_ex` | **`M01`** | `U1_EUR` CS-mom top-1 6m | 84 | 14.08% | 0.993 | -18.44% | +0.07% | 0.4880 | -0.127 | 0.6765 | 0.9860 | 0.9690 |
| #2 `p_joint_ex` | `M05` | `U1_EUR` CS-mom top-2 12m | 78 | 14.97% | 1.141 | -14.27% | -0.16% | 0.5015 | -0.025 | 0.5750 | 0.9975 | 0.8315 |
| Best `p_joint_sr` | `M03` | `U1_EUR` CS-mom top-3 6m | 84 | 13.53% | 1.127 | -14.05% | -0.41% | 0.5345 | +0.008 | 0.4865 | 0.9990 | 0.9755 |
| #3 `p_joint_ex` (tie) | `D08` | `U1_EUR` dual-mom top-2 12-1m | 77 | 14.75% | 1.128 | -14.27% | -0.46% | 0.5345 | -0.042 | 0.5985 | 0.9990 | 0.9440 |
| Best vs `VWCE` alone | `C04` | `70% VUSA + 30% D05` | 78 | 14.69% | 1.162 | -13.10% | -0.40% | 0.7015 | -0.005 | 0.5410 | 1.0000 | 0.5095 |
| Only DD-capped (`>= -10.31%`) | `V09` | `VUSA` 10% vol-target | 77 | 9.71% | 1.039 | -10.20% | -4.95% | 0.9990 | -0.130 | 0.9090 | 1.0000 | 1.0000 |

- **Drawdown cap threshold:** `0.75 * max_DD(B02) = 0.75 * (-13.751%) = -10.313%`. Only `V09` (`-10.204%`) passed among eligible trials, at a `-4.95%/yr` drag vs `VUSA`.
- **Ticket-size cost drag:** `pit_execution_costs_v1` prices `€1,000` tickets (including `€1`/side commission plus modelled spread/uncertainty), implying `~71 bps/yr` per unit turnover for `M01` (`15.82%` gross vs `14.08%` PIT, `-174 bps/yr` at `TO = 2.46/yr`). Under flat `10 bps` round-trip (larger tickets), `M01` is `15.53%` (vs `VUSA` `14.00%`), `M05` is `15.66%` (vs `VUSA` `15.15%`), and `D08` is `15.72%` (vs `VUSA` `15.28%`). At `2×` PIT stress, `M01` drops to `12.35%`.
- **ECB-cash sensitivity:** Replacing `XEON.DE` with uninvested ECB EONIA+€STR (ACT/360, zero cash-leg cost) raises CAGR by `0.00%` for always-invested trials (`M01–M06`, `V01–V02`, `C07`), `+0.05%` to `+0.22%` for low-cash strategies (`C04`, `D08`), and `+0.32%` to `+0.80%` for high-cash trend rules (`T01–T08`).
- **Trend family (`T01–T12`):** Every trend rule lagged `VUSA` (`-3.02%/yr` to `-10.57%/yr`) and had deeper or similar drawdowns (`-13.13%` to `-20.85%`) during the largely rising `2012–2019` bull market with sharp whipsaws (2015–2016, Q4 2018).

## 7. Frozen Stage 3 Selection for Stage 4

Per `PREREGISTRATION.md` §6, frozen before viewing any `2020–2026` return:

- **Qualifying candidates (`p_rw <= 0.10` jointly, `missing_pct <= 5%`):** **None (`0`).**
- **Single transparency candidate (fallback clause):** **`M01`** (`U1_EUR` cross-sectional momentum, top-1, `L = 126d`, `skip = 0`, monthly, `1`-session delay) — #1 on primary estimand `p_joint_ex` (`0.4880`) and lowest `p_rw_vusa` (`0.9860` / `0.9990`). **Label: `EXPLORATORY_NO_EDGE`.**
- **Non-selected secondary references (not promoted; optional for Stage 4 transparency only):** `M03` (best `p_joint_sr` `0.4865`), `V09` (only drawdown-capped eligible trial), `C04` (best single-benchmark `VWCE` `p_rw_vwce = 0.0990` in `core_2014_2019`), alongside passive baselines `B01–B04`.

*(Note: `2020–2026` has **not** been touched in Stage 3.)*

## 8. Full 56-Trial Performance & Cost Table (`out/stage3_dev_results.csv`)

| ID | Family | Universe | `n` | Miss % | Gross | PIT | 2× PIT | 10 bps | 20 bps | 40 bps | ECB Cash | Vol | Sharpe | Sortino | Max DD | Calmar | TO/yr | Cost FB |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| B01 | baseline | U0_BENCH | 90 | 0.00% | 13.01% | 12.96% | 12.91% | 13.00% | 12.99% | 12.98% | 12.96% | 12.25% | 1.074 | 1.838 | -12.59% | 1.029 | 0.00 | 13 |
| B02 | baseline | U0_BENCH | 77 | 0.00% | 11.41% | 11.38% | 11.34% | 11.40% | 11.39% | 11.38% | 11.38% | 11.89% | 0.988 | 1.551 | -13.75% | 0.827 | 0.00 | 75 |
| B03 | baseline | U1_EUR | 90 | 0.00% | 12.38% | 12.24% | 12.11% | 12.36% | 12.34% | 12.31% | 12.24% | 11.69% | 1.066 | 1.676 | -12.99% | 0.942 | 0.10 | 26 |
| B04 | baseline | U2_MULTI | 60 | 33.33% | 8.46% | 7.35% | 6.25% | 8.29% | 8.12% | 7.78% | 7.35% | 10.73% | 0.734 | 1.056 | -10.56% | 0.696 | 1.50 | 18 |
| T01 | trend | U0_BENCH | 68 | 0.00% | 5.08% | 3.95% | 2.84% | 4.85% | 4.62% | 4.15% | 4.64% | 10.99% | 0.432 | 0.606 | -20.04% | 0.197 | 2.15 | 59 |
| T02 | trend | U0_BENCH | 65 | 0.00% | 6.04% | 5.04% | 4.05% | 5.83% | 5.63% | 5.22% | 5.65% | 11.27% | 0.519 | 0.737 | -17.26% | 0.292 | 1.88 | 58 |
| T03 | trend | U0_BENCH | 72 | 0.00% | 6.57% | 5.67% | 4.77% | 6.39% | 6.20% | 5.83% | 6.22% | 10.25% | 0.614 | 0.913 | -20.14% | 0.281 | 1.69 | 62 |
| T04 | trend | U0_BENCH | 65 | 0.00% | 6.48% | 5.87% | 5.25% | 6.35% | 6.23% | 5.97% | 6.23% | 12.07% | 0.557 | 0.832 | -13.75% | 0.427 | 1.13 | 57 |
| T05 | trend | U0_BENCH | 80 | 0.00% | 8.22% | 6.72% | 5.24% | 7.97% | 7.72% | 7.21% | 7.52% | 11.75% | 0.631 | 0.971 | -19.11% | 0.352 | 2.28 | 0 |
| T06 | trend | U0_BENCH | 78 | 0.00% | 8.96% | 7.61% | 6.27% | 8.73% | 8.50% | 8.05% | 8.32% | 11.89% | 0.696 | 1.074 | -18.10% | 0.420 | 2.03 | 0 |
| T07 | trend | U0_BENCH | 84 | 0.00% | 8.18% | 6.95% | 5.72% | 7.97% | 7.77% | 7.35% | 7.61% | 11.54% | 0.658 | 1.025 | -18.68% | 0.372 | 1.88 | 5 |
| T08 | trend | U0_BENCH | 78 | 0.00% | 12.40% | 11.72% | 11.05% | 12.28% | 12.17% | 11.95% | 12.04% | 12.72% | 0.956 | 1.579 | -13.13% | 0.893 | 0.94 | 1 |
| T09 | trend | U0_BENCH | 37 | 66.67% | 3.49% | 2.00% | 0.52% | 3.24% | 2.99% | 2.49% | 2.61% | 11.19% | 0.259 | 0.377 | -13.69% | 0.146 | 2.33 | 2 |
| T10 | trend | U0_BENCH | 35 | 67.89% | 6.57% | 5.48% | 4.40% | 6.39% | 6.21% | 5.84% | 5.92% | 11.56% | 0.549 | 0.816 | -13.65% | 0.402 | 1.59 | 0 |
| T11 | trend | U0_BENCH | 65 | 0.00% | 6.77% | 5.96% | 5.15% | 6.61% | 6.44% | 6.10% | 6.45% | 10.69% | 0.623 | 0.922 | -20.85% | 0.286 | 1.50 | 56 |
| T12 | trend | U0_BENCH | 78 | 0.00% | 9.66% | 8.61% | 7.56% | 9.49% | 9.31% | 8.96% | 9.13% | 11.99% | 0.769 | 1.196 | -18.10% | 0.476 | 1.56 | 1 |
| D01 | dual_momentum | U1_EUR | 84 | 0.00% | 12.72% | 10.73% | 8.76% | 12.39% | 12.06% | 11.40% | 11.11% | 13.35% | 0.848 | 1.335 | -23.44% | 0.458 | 2.89 | 0 |
| D02 | dual_momentum | U1_EUR | 84 | 0.00% | 10.51% | 8.24% | 6.01% | 10.14% | 9.76% | 9.02% | 8.62% | 11.84% | 0.747 | 1.104 | -22.01% | 0.375 | 3.35 | 4 |
| D03 | dual_momentum | U1_EUR | 84 | 0.00% | 10.54% | 8.82% | 7.12% | 10.26% | 9.97% | 9.40% | 9.20% | 10.93% | 0.849 | 1.303 | -22.64% | 0.390 | 2.55 | 6 |
| D04 | dual_momentum | U1_EUR | 78 | 0.00% | 14.88% | 12.96% | 11.07% | 14.55% | 14.22% | 13.57% | 13.07% | 14.95% | 0.908 | 1.482 | -15.93% | 0.814 | 2.81 | 0 |
| D05 | dual_momentum | U1_EUR | 78 | 0.00% | 14.67% | 13.65% | 12.62% | 14.50% | 14.33% | 13.98% | 13.81% | 13.01% | 1.070 | 1.722 | -14.27% | 0.956 | 1.45 | 0 |
| D06 | dual_momentum | U1_EUR | 78 | 0.00% | 11.34% | 10.33% | 9.34% | 11.17% | 11.00% | 10.66% | 10.55% | 11.71% | 0.920 | 1.480 | -13.59% | 0.760 | 1.46 | 0 |
| D07 | dual_momentum | U1_EUR | 83 | 0.00% | 10.38% | 8.17% | 6.00% | 10.02% | 9.65% | 8.93% | 8.56% | 12.36% | 0.715 | 1.074 | -21.81% | 0.375 | 3.26 | 4 |
| D08 | dual_momentum | U1_EUR | 77 | 0.00% | 15.92% | 14.75% | 13.59% | 15.72% | 15.52% | 15.13% | 14.97% | 13.24% | 1.128 | 1.871 | -14.27% | 1.033 | 1.64 | 0 |
| D09 | dual_momentum | U2_MULTI | 74 | 11.90% | 8.96% | 6.35% | 3.79% | 8.53% | 8.10% | 7.26% | 6.72% | 11.38% | 0.615 | 0.915 | -23.62% | 0.269 | 3.89 | 4 |
| D10 | dual_momentum | U2_MULTI | 67 | 18.29% | 4.98% | 2.51% | 0.09% | 4.56% | 4.16% | 3.34% | 2.90% | 10.09% | 0.315 | 0.428 | -21.02% | 0.119 | 3.88 | 3 |
| D11 | dual_momentum | U2_MULTI | 72 | 7.69% | 10.35% | 8.51% | 6.69% | 10.05% | 9.74% | 9.13% | 8.62% | 13.16% | 0.704 | 1.082 | -14.27% | 0.596 | 2.75 | 0 |
| D12 | dual_momentum | U2_MULTI | 63 | 19.23% | 10.01% | 8.17% | 6.37% | 9.70% | 9.40% | 8.79% | 8.30% | 10.89% | 0.796 | 1.224 | -11.31% | 0.723 | 2.72 | 0 |
| M01 | cs_momentum | U1_EUR | 84 | 0.00% | 15.82% | 14.08% | 12.35% | 15.53% | 15.24% | 14.67% | 14.08% | 14.59% | 0.993 | 1.658 | -18.44% | 0.763 | 2.46 | 0 |
| M02 | cs_momentum | U1_EUR | 84 | 0.00% | 14.08% | 12.03% | 10.02% | 13.75% | 13.41% | 12.74% | 12.03% | 12.82% | 0.970 | 1.541 | -14.27% | 0.843 | 2.92 | 4 |
| M03 | cs_momentum | U1_EUR | 84 | 0.00% | 14.85% | 13.53% | 12.22% | 14.63% | 14.42% | 13.99% | 13.53% | 12.14% | 1.127 | 1.853 | -14.05% | 0.963 | 1.84 | 6 |
| M04 | cs_momentum | U1_EUR | 78 | 0.00% | 14.82% | 12.89% | 10.98% | 14.49% | 14.17% | 13.52% | 12.89% | 15.14% | 0.894 | 1.448 | -16.68% | 0.773 | 2.81 | 0 |
| M05 | cs_momentum | U1_EUR | 78 | 0.00% | 15.80% | 14.97% | 14.15% | 15.66% | 15.53% | 15.25% | 14.97% | 13.25% | 1.141 | 1.866 | -14.27% | 1.049 | 1.14 | 0 |
| M06 | cs_momentum | U1_EUR | 78 | 0.00% | 12.75% | 11.90% | 11.06% | 12.61% | 12.46% | 12.18% | 11.90% | 12.45% | 0.987 | 1.613 | -13.59% | 0.875 | 1.21 | 0 |
| M07 | cs_momentum | U2_MULTI | 69 | 10.39% | 10.76% | 9.01% | 7.28% | 10.46% | 10.17% | 9.59% | 9.01% | 13.62% | 0.719 | 1.110 | -15.24% | 0.591 | 2.61 | 0 |
| M08 | cs_momentum | U2_MULTI | 61 | 20.78% | 10.24% | 8.71% | 7.19% | 9.99% | 9.73% | 9.22% | 8.71% | 12.01% | 0.775 | 1.178 | -12.74% | 0.684 | 2.27 | 0 |
| M09 | cs_momentum | U3_FACTOR | 5 | 16.67% | 30.47% | 24.48% | 18.74% | 29.53% | 28.60% | 26.76% | 24.48% | 9.64% | 2.374 | 6.641 | -2.26% | 10.855 | 7.51 | 0 |
| M10 | cs_momentum | U3_FACTOR | 1 | 0.00% | 33.13% | 28.36% | 23.74% | 32.34% | 31.55% | 29.97% | 28.36% | - | - | - | 0.00% | - | 0.00 | 0 |
| V01 | vol_rp | U1_EUR | 77 | 0.00% | 12.79% | 12.48% | 12.17% | 12.74% | 12.69% | 12.59% | 12.48% | 12.05% | 1.059 | 1.696 | -12.89% | 0.968 | 0.39 | 0 |
| V02 | vol_rp | U1_EUR | 77 | 0.00% | 12.81% | 12.60% | 12.39% | 12.77% | 12.74% | 12.67% | 12.60% | 12.03% | 1.069 | 1.709 | -12.79% | 0.985 | 0.23 | 0 |
| V03 | vol_rp | U2_MULTI | 51 | 32.00% | 9.26% | 8.10% | 6.95% | 9.06% | 8.87% | 8.49% | 8.10% | 10.14% | 0.844 | 1.230 | -10.32% | 0.785 | 1.68 | 0 |
| V04 | vol_rp | U2_MULTI | 51 | 32.00% | 9.43% | 8.38% | 7.34% | 9.26% | 9.08% | 8.74% | 8.38% | 10.18% | 0.867 | 1.279 | -10.47% | 0.801 | 1.50 | 0 |
| V05 | vol_rp | U3_FACTOR | 7 | 12.50% | 11.19% | 9.52% | 7.87% | 10.98% | 10.77% | 10.35% | 9.52% | 12.04% | 0.844 | 1.406 | -4.75% | 2.003 | 1.20 | 0 |
| V06 | vol_rp | U3_FACTOR | 5 | 16.67% | 26.48% | 24.08% | 21.71% | 26.16% | 25.84% | 25.20% | 24.08% | 9.97% | 2.266 | 5.116 | -2.88% | 8.360 | 1.69 | 0 |
| V07 | vol_rp | U0_BENCH | 74 | 0.00% | 7.65% | 7.16% | 6.68% | 7.55% | 7.45% | 7.25% | 7.47% | 8.90% | 0.850 | 1.287 | -10.61% | 0.675 | 0.86 | 72 |
| V08 | vol_rp | U0_BENCH | 74 | 0.00% | 9.18% | 8.89% | 8.59% | 9.12% | 9.06% | 8.93% | 9.06% | 10.61% | 0.880 | 1.304 | -14.62% | 0.608 | 0.50 | 72 |
| V09 | vol_rp | U0_BENCH | 77 | 0.00% | 10.39% | 9.71% | 9.04% | 10.27% | 10.16% | 9.93% | 10.05% | 9.61% | 1.039 | 1.732 | -10.20% | 0.951 | 0.97 | 0 |
| V10 | vol_rp | U0_BENCH | 77 | 0.00% | 12.39% | 11.97% | 11.54% | 12.32% | 12.25% | 12.11% | 12.17% | 11.47% | 1.066 | 1.713 | -12.20% | 0.981 | 0.57 | 0 |
| C01 | core_satellite | U3_FACTOR | 15 | 75.00% | 19.27% | 17.20% | 15.15% | 18.98% | 18.69% | 18.11% | 17.20% | 16.18% | 1.087 | 1.620 | -10.89% | 1.579 | 2.19 | 2 |
| C02 | core_satellite | U3_FACTOR | 15 | 75.00% | 18.05% | 16.48% | 14.91% | 17.77% | 17.48% | 16.91% | 16.48% | 14.92% | 1.124 | 1.689 | -9.72% | 1.694 | 2.17 | 16 |
| C03 | core_satellite | U1_EUR | 77 | 0.00% | 12.63% | 12.29% | 11.95% | 12.57% | 12.51% | 12.39% | 12.34% | 11.96% | 1.052 | 1.654 | -13.08% | 0.940 | 0.46 | 75 |
| C04 | core_satellite | U1_EUR | 78 | 0.00% | 15.05% | 14.69% | 14.34% | 14.99% | 14.93% | 14.81% | 14.74% | 12.75% | 1.162 | 1.937 | -13.10% | 1.122 | 0.45 | 1 |
| C05 | core_satellite | U1_EUR | 77 | 0.00% | 13.44% | 12.90% | 12.36% | 13.35% | 13.25% | 13.07% | 12.98% | 12.13% | 1.084 | 1.712 | -12.95% | 0.996 | 0.76 | 75 |
| C06 | core_satellite | U2_MULTI | 51 | 32.00% | 10.68% | 9.84% | 9.01% | 10.50% | 10.33% | 9.99% | 9.84% | 11.32% | 0.909 | 1.366 | -11.34% | 0.868 | 1.47 | 49 |
| C07 | core_satellite | U1_EUR | 77 | 0.00% | 11.98% | 11.21% | 10.43% | 11.85% | 11.71% | 11.44% | 11.21% | 11.92% | 0.973 | 1.562 | -15.11% | 0.742 | 1.15 | 0 |
| C08 | core_satellite | U2_MULTI | 54 | 28.00% | 9.05% | 7.85% | 6.66% | 8.84% | 8.64% | 8.23% | 7.85% | 8.73% | 0.937 | 1.465 | -8.70% | 0.902 | 1.80 | 0 |

## 9. Full 56-Trial Inference Table (`out/stage3_dev_inference.csv`)

`p_rw_*` are from `all_common_2015_2019` (`n_trials = 34`, `49` months). `P95 UCB99` is the nominal 99% 6-month CBB quantile calibrated for 95% coverage (`strategy-ae` `bootcal`). Full `lcb95_*_ann` and `es95_rel_loss` columns live in `out/stage3_dev_inference.csv`.

| ID | `n_S` | `ex_S` | `p_S` | `ex_W` | `p_W` | `p_j_ex` | `srd_S` | `p_srS` | `srd_W` | `p_srW` | `p_j_sr` | `rw_S` | `rw_W` | `DSR_a` | `DSR_S` | `DSR_W` | `P95` | `UCB99` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| B01 | 90 | -0.04% | 0.9380 | 3.41% | 0.0260 | 0.9380 | -0.004 | 0.7895 | 0.179 | 0.0315 | 0.7895 | - | - | 0.920 | 0.000 | 0.213 | 1.59% | 5.53% |
| B02 | 77 | -3.44% | 0.9770 | -0.03% | 0.9375 | 0.9770 | -0.182 | 0.9615 | -0.002 | 0.8460 | 0.9615 | - | - | 0.856 | 0.000 | 0.000 | 8.80% | 18.17% |
| B03 | 90 | -0.68% | 0.5750 | 1.20% | 0.1435 | 0.5750 | -0.011 | 0.5085 | 0.085 | 0.1945 | 0.5085 | - | - | 0.907 | 0.001 | 0.018 | 9.88% | 22.41% |
| B04 | 60 | -5.98% | 0.9740 | -2.51% | 0.9670 | 0.9740 | -0.391 | 0.9645 | -0.136 | 0.9280 | 0.9645 | - | - | 0.671 | 0.000 | 0.000 | 12.76% | 24.27% |
| T01 | 68 | -10.57% | 0.9880 | -6.85% | 0.9815 | 0.9880 | -0.720 | 0.9995 | -0.523 | 0.9920 | 0.9995 | 1.0000 | 1.0000 | 0.431 | 0.000 | 0.000 | 21.17% | 35.80% |
| T02 | 65 | -9.05% | 0.9800 | -5.16% | 0.9670 | 0.9800 | -0.582 | 0.9985 | -0.373 | 0.9865 | 0.9985 | 1.0000 | 1.0000 | 0.507 | 0.000 | 0.000 | 20.24% | 31.15% |
| T03 | 72 | -8.52% | 0.9980 | -4.81% | 0.9630 | 0.9980 | -0.524 | 0.9905 | -0.318 | 0.9455 | 0.9905 | 1.0000 | 1.0000 | 0.591 | 0.000 | 0.000 | 19.25% | 34.30% |
| T04 | 65 | -8.27% | 0.9820 | -4.39% | 0.9725 | 0.9820 | -0.545 | 0.9990 | -0.335 | 0.9800 | 0.9990 | 1.0000 | 1.0000 | 0.540 | 0.000 | 0.000 | 17.18% | 26.95% |
| T05 | 80 | -7.25% | 0.9920 | -4.00% | 0.8845 | 0.9920 | -0.519 | 0.9965 | -0.342 | 0.9505 | 0.9965 | 1.0000 | 1.0000 | 0.615 | 0.000 | 0.000 | 18.69% | 27.73% |
| T06 | 78 | -6.77% | 0.9965 | -3.33% | 0.8570 | 0.9965 | -0.471 | 0.9960 | -0.285 | 0.9425 | 0.9960 | 1.0000 | 1.0000 | 0.669 | 0.000 | 0.000 | 17.66% | 28.37% |
| T07 | 84 | -6.38% | 0.9875 | -3.41% | 0.8660 | 0.9875 | -0.462 | 0.9875 | -0.295 | 0.9035 | 0.9875 | 1.0000 | 1.0000 | 0.643 | 0.000 | 0.000 | 18.60% | 33.89% |
| T08 | 78 | -3.02% | 0.9735 | 0.40% | 0.4355 | 0.9735 | -0.211 | 0.9755 | -0.029 | 0.5555 | 0.9755 | 1.0000 | 1.0000 | 0.851 | 0.000 | 0.001 | 9.81% | 19.50% |
| T09 | 34 | -10.06% | 0.8395 | -7.77% | 0.9225 | 0.9225 | -0.779 | 1.0000 | -0.681 | 0.9990 | 1.0000 | - | - | 0.334 | 0.000 | 0.000 | 21.90% | 36.05% |
| T10 | 33 | -7.29% | 0.7885 | -4.94% | 0.8570 | 0.8570 | -0.528 | 0.9850 | -0.419 | 0.9955 | 0.9955 | - | - | 0.524 | 0.000 | 0.000 | 19.04% | 28.47% |
| T11 | 65 | -8.18% | 0.9865 | -4.29% | 0.9755 | 0.9865 | -0.479 | 0.9690 | -0.270 | 0.8875 | 0.9690 | 1.0000 | 1.0000 | 0.594 | 0.000 | 0.000 | 20.31% | 31.98% |
| T12 | 78 | -5.85% | 0.9845 | -2.46% | 0.8200 | 0.9845 | -0.398 | 0.9890 | -0.218 | 0.8585 | 0.9890 | 1.0000 | 1.0000 | 0.727 | 0.000 | 0.000 | 17.66% | 27.71% |
| D01 | 84 | -2.91% | 0.6930 | -1.64% | 0.6490 | 0.6930 | -0.272 | 0.7830 | -0.229 | 0.7635 | 0.7830 | 0.9965 | 0.9915 | 0.795 | 0.000 | 0.000 | 23.24% | 40.02% |
| D02 | 84 | -5.18% | 0.8735 | -2.99% | 0.7845 | 0.8735 | -0.373 | 0.9160 | -0.265 | 0.8400 | 0.9160 | 1.0000 | 1.0000 | 0.714 | 0.000 | 0.000 | 21.72% | 34.17% |
| D03 | 84 | -4.65% | 0.8435 | -2.76% | 0.7730 | 0.8435 | -0.271 | 0.7920 | -0.192 | 0.7405 | 0.7920 | 1.0000 | 1.0000 | 0.789 | 0.000 | 0.000 | 21.97% | 33.37% |
| D04 | 78 | -1.92% | 0.7345 | 1.99% | 0.2795 | 0.7345 | -0.259 | 0.8725 | -0.041 | 0.5595 | 0.8725 | 1.0000 | 1.0000 | 0.829 | 0.001 | 0.005 | 14.15% | 27.29% |
| D05 | 78 | -1.32% | 0.6960 | 2.68% | 0.1495 | 0.6960 | -0.097 | 0.7305 | 0.137 | 0.2410 | 0.7305 | 1.0000 | 0.9915 | 0.896 | 0.001 | 0.022 | 11.69% | 18.06% |
| D06 | 78 | -4.27% | 0.9010 | -0.47% | 0.5445 | 0.9010 | -0.247 | 0.9305 | -0.027 | 0.5370 | 0.9305 | 1.0000 | 1.0000 | 0.832 | 0.000 | 0.000 | 13.44% | 24.13% |
| D07 | 83 | -5.40% | 0.8990 | -2.24% | 0.7220 | 0.8990 | -0.412 | 0.9545 | -0.230 | 0.8015 | 0.9545 | 1.0000 | 1.0000 | 0.689 | 0.000 | 0.000 | 20.47% | 33.42% |
| D08 | 77 | -0.46% | 0.5345 | 2.95% | 0.1015 | 0.5345 | -0.042 | 0.5985 | 0.138 | 0.1810 | 0.5985 | 0.9990 | 0.9440 | 0.916 | 0.003 | 0.042 | 8.99% | 16.98% |
| D09 | 74 | -8.91% | 0.9040 | -6.69% | 0.8930 | 0.9040 | -0.697 | 0.9930 | -0.571 | 0.9830 | 0.9930 | - | - | 0.596 | 0.000 | 0.000 | 25.47% | 38.97% |
| D10 | 67 | -10.76% | 0.9460 | -7.43% | 0.9170 | 0.9460 | -0.817 | 0.9975 | -0.597 | 0.9860 | 0.9975 | - | - | 0.330 | 0.000 | 0.000 | 28.06% | 39.76% |
| D11 | 72 | -5.04% | 0.8780 | -0.64% | 0.5765 | 0.8780 | -0.374 | 0.9825 | -0.110 | 0.7340 | 0.9825 | - | - | 0.671 | 0.000 | 0.000 | 14.70% | 27.89% |
| D12 | 63 | -6.69% | 0.8680 | -1.87% | 0.6565 | 0.8680 | -0.434 | 0.9805 | -0.121 | 0.6840 | 0.9805 | - | - | 0.724 | 0.000 | 0.000 | 15.46% | 25.85% |
| M01 | 84 | 0.07% | 0.4880 | 1.61% | 0.3545 | 0.4880 | -0.127 | 0.6765 | -0.065 | 0.5845 | 0.6765 | 0.9860 | 0.9690 | 0.885 | 0.004 | 0.003 | 21.29% | 39.78% |
| M02 | 84 | -1.74% | 0.7020 | 0.77% | 0.3770 | 0.7020 | -0.150 | 0.7720 | -0.026 | 0.5490 | 0.7720 | 1.0000 | 1.0000 | 0.864 | 0.000 | 0.002 | 12.85% | 22.05% |
| M03 | 84 | -0.41% | 0.5345 | 1.87% | 0.1180 | 0.5345 | 0.008 | 0.4865 | 0.111 | 0.2005 | 0.4865 | 0.9990 | 0.9755 | 0.926 | 0.002 | 0.020 | 9.69% | 17.43% |
| M04 | 78 | -1.99% | 0.7270 | 1.93% | 0.2645 | 0.7270 | -0.273 | 0.9030 | -0.056 | 0.5930 | 0.9030 | 1.0000 | 1.0000 | 0.820 | 0.001 | 0.004 | 14.34% | 26.94% |
| M05 | 78 | -0.16% | 0.5015 | 3.85% | 0.0390 | 0.5015 | -0.025 | 0.5750 | 0.209 | 0.1085 | 0.5750 | 0.9975 | 0.8315 | 0.921 | 0.004 | 0.087 | 8.05% | 16.52% |
| M06 | 78 | -2.86% | 0.8500 | 0.96% | 0.2695 | 0.8500 | -0.180 | 0.8650 | 0.039 | 0.3380 | 0.8650 | 1.0000 | 1.0000 | 0.867 | 0.000 | 0.004 | 13.01% | 23.83% |
| M07 | 69 | -4.78% | 0.8345 | -1.04% | 0.6280 | 0.8345 | -0.374 | 0.9875 | -0.163 | 0.7935 | 0.9875 | - | - | 0.680 | 0.000 | 0.000 | 13.95% | 25.90% |
| M08 | 61 | -5.67% | 0.7825 | -1.56% | 0.6150 | 0.7825 | -0.402 | 0.9820 | -0.149 | 0.8045 | 0.9820 | - | - | 0.704 | 0.000 | 0.000 | 13.85% | 24.82% |
| M09 | 5 | -8.78% | - | -0.92% | - | - | - | - | - | - | - | - | - | 0.816 | 0.001 | 0.178 | - | - |
| M10 | 1 | -6.36% | - | 6.28% | - | - | - | - | - | - | - | - | - | - | - | - | - | - |
| V01 | 77 | -2.46% | 0.8250 | 0.96% | 0.2355 | 0.8250 | -0.110 | 0.7250 | 0.070 | 0.2490 | 0.7250 | 0.9990 | 0.9840 | 0.890 | 0.000 | 0.008 | 10.95% | 22.30% |
| V02 | 77 | -2.35% | 0.8175 | 1.06% | 0.2160 | 0.8175 | -0.100 | 0.7010 | 0.080 | 0.2265 | 0.7010 | 0.9980 | 0.9745 | 0.893 | 0.000 | 0.011 | 11.08% | 22.88% |
| V03 | 51 | -7.48% | 0.9935 | -3.20% | 0.9790 | 0.9935 | -0.378 | 0.9960 | -0.137 | 0.9340 | 0.9960 | - | - | 0.722 | 0.000 | 0.000 | 13.82% | 24.42% |
| V04 | 51 | -7.22% | 0.9930 | -2.93% | 0.9660 | 0.9930 | -0.355 | 0.9905 | -0.114 | 0.9170 | 0.9905 | - | - | 0.736 | 0.000 | 0.000 | 13.64% | 24.28% |
| V05 | 7 | -7.31% | - | -1.49% | - | - | - | - | - | - | - | - | - | 0.587 | 0.032 | 0.075 | - | - |
| V06 | 5 | -9.11% | - | -1.25% | - | - | - | - | - | - | - | - | - | 0.777 | 0.059 | 0.139 | - | - |
| V07 | 74 | -7.79% | 0.9925 | -3.83% | 0.9905 | 0.9925 | -0.349 | 0.9930 | -0.125 | 0.8630 | 0.9930 | 1.0000 | 1.0000 | 0.774 | 0.000 | 0.000 | 18.01% | 28.36% |
| V08 | 74 | -6.20% | 0.9735 | -2.23% | 0.9895 | 0.9895 | -0.319 | 0.9970 | -0.095 | 0.9305 | 0.9970 | 1.0000 | 1.0000 | 0.786 | 0.000 | 0.000 | 13.57% | 23.04% |
| V09 | 77 | -4.95% | 0.9990 | -1.54% | 0.8130 | 0.9990 | -0.130 | 0.9090 | 0.049 | 0.2735 | 0.9090 | 1.0000 | 1.0000 | 0.889 | 0.000 | 0.000 | 12.06% | 22.28% |
| V10 | 77 | -2.92% | 0.9930 | 0.50% | 0.3370 | 0.9930 | -0.103 | 0.9315 | 0.076 | 0.2220 | 0.9315 | 1.0000 | 0.9250 | 0.890 | 0.000 | 0.002 | 8.60% | 15.30% |
| C01 | 15 | -3.40% | - | 0.32% | - | - | - | - | - | - | - | - | - | 0.697 | 0.021 | 0.097 | - | - |
| C02 | 15 | -4.02% | - | -0.29% | - | - | - | - | - | - | - | - | - | 0.708 | 0.003 | 0.052 | - | - |
| C03 | 77 | -2.62% | 0.9050 | 0.79% | 0.1435 | 0.9050 | -0.117 | 0.8475 | 0.062 | 0.1810 | 0.8475 | 1.0000 | 0.9910 | 0.883 | 0.000 | 0.022 | 7.68% | 15.10% |
| C04 | 78 | -0.40% | 0.7015 | 3.22% | 0.0325 | 0.7015 | -0.005 | 0.5410 | 0.193 | 0.0375 | 0.5410 | 1.0000 | 0.5095 | 0.927 | 0.001 | 0.242 | 3.58% | 5.70% |
| C05 | 77 | -2.09% | 0.8415 | 1.33% | 0.1495 | 0.8415 | -0.085 | 0.7325 | 0.094 | 0.1735 | 0.7325 | 1.0000 | 0.9915 | 0.895 | 0.000 | 0.022 | 7.87% | 14.90% |
| C06 | 51 | -5.88% | 0.9980 | -1.60% | 0.9825 | 0.9980 | -0.313 | 0.9990 | -0.071 | 0.9740 | 0.9990 | - | - | 0.761 | 0.000 | 0.000 | 11.47% | 19.65% |
| C07 | 77 | -3.60% | 0.8665 | -0.18% | 0.5410 | 0.8665 | -0.196 | 0.7955 | -0.017 | 0.5085 | 0.7955 | 0.9990 | 0.9990 | 0.855 | 0.000 | 0.000 | 16.94% | 30.32% |
| C08 | 54 | -7.42% | 0.9805 | -2.95% | 0.8700 | 0.9805 | -0.279 | 0.9220 | -0.015 | 0.5730 | 0.9220 | - | - | 0.790 | 0.000 | 0.000 | 16.04% | 26.31% |

## 10. Key Caveats & Stage 3 Gate

- **Contamination:** `2010–2026` was already inspected in prior repository work (`R214`, `S-01`, `strategy-ae`). Even `2020–2026` in Stage 4 is strictly **retrospective / already seen**. Only prospective paper trading is confirmatory.
- **Short bull-market sample:** Development holds only `65–90` EUR months (`2012–2019`), with no full recession or prolonged rate-hike cycle. Defensive trend and vol-target rules are structurally disadvantaged in this window.
- **Unassessed universes (`U2_MULTI`, `U3_FACTOR`, `T09/T10`):** Missingness prevented evaluating multi-asset TIPS/EM-Asia and LSE factor ETFs under the strict single XETRA/Euronext calendar and `1.15 * L` staleness rule. Each missed month also resets `prev_for_turn = {}`, adding a conservative one-way re-entry cost on the next valid month (`0` impact on the `34` zero-missing EUR trials).
- **DSR interpretation:** `DSR_vusa` and `DSR_vwce` are near `0` across all active trials because `N = 52` trial selection bias exceeds tiny excess Sharpe ratios over `49–90` months (`M01` `DSR_vusa = 0.004`; `C04` `DSR_vwce = 0.242`).
- **Stage 3 gate decisions (owner OK needed before Stage 4):**
  1. Run Stage 4 on `2020-01-01` through `2026-11-23` (retrospective/already-seen, `0 GB` Drive reads) for frozen `M01` (`EXPLORATORY_NO_EDGE`) plus baselines `B01–B04` — optionally also reporting non-selected transparency rows `M03`, `V09`, and `C04` (or all 56 rows labelled exploratory-only for full disclosure).
  2. Whether to keep the single XETRA/Euronext calendar or open a separate logged Stage 4b with a SIX-aware calendar for `U2_MULTI` (and whether to keep `1.15 * L` unchanged for `U3_FACTOR`).
  3. Whether to push `research/qvmr-stage2-20261217` (`637189ab`) and `research/qvmr-stage3-20261217` to `origin` as backup (no PR/merge).
