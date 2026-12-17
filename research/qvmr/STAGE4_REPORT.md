# QVM-R Stage 4 Report: Retrospective Outer Evaluation (`2020-01-01`–`2026-11-23`)

- **Date:** 2026-12-17
- **Branch:** `research/qvmr-stage4-20261217` (from `research/qvmr-stage3-20261217` `adb3e598`; Stage 2 at `637189ab`, Stage 1 pushed at `ff1953e9`; base `origin/main` `b757956e`)
- **Execution authority:** `execution_allowed=false` (research only; no promotion, champion, or live orders)
- **Evidence tier & contamination:** **Tier 2**, strictly **retrospective / already seen** (`PREREGISTRATION.md` §1). Earlier work (`R214`, `S-01`, `strategy-ae`) already inspected `2010–2026`. Only prospective paper trading is confirmatory.
- **Network / Drive reads:** `0 GB` (local read-only `C:\dev\research\root-ae` only).
- **Immutability:** `PREREGISTRATION.md`, `out/trial_registry.csv`, and all four `out/stage3_dev_*.csv` files are byte-identical to `adb3e598`. Stage 4 disclosures (`C004–C005`) are appended to `out/stage2_registry_changes.csv`.

## 1. Executive Verdict

**Status: `EXPLORATORY_NO_EDGE`.**

Passive benchmark investing beat every pre-registered active ETF strategy on net total return in `2020-01-02`–`2026-11-02` (`82` monthly windows, spanning the COVID crash, 2022 inflation/rate-hike bear market, and 2023–2026 rally), and no strategy delivered a statistically significant Sharpe improvement against both `VUSA` and `VWCE`:

- **Primary frozen candidate (`M01`, `K = 1`):** `6.93%` PIT CAGR (`9.59%` gross), Sharpe `0.406`, max DD `-25.33%` — trailing `VUSA` (`14.67%` PIT, Sharpe `0.897`, max DD `-21.88%`) by **`-7.03%/yr`** and `VWCE` (`12.11%` PIT, Sharpe `0.814`, max DD `-22.59%`) by **`-4.76%/yr`** (`p_joint_ex = 0.8480`, `p_joint_sr = 0.9785`, `P95` loss `20.13%`, `UCB99 = 33.35%`).
- **Secondary pre-registered-slot references (`M03`, `V09`, `C04`):** Holm–Bonferroni adjusted `p = 1.0000` across all `4` spotlight trials for both `p_joint_ex` and `p_joint_sr`.
  - `V09` (`VUSA` 10% vol-target) preserved its drawdown-reduction role (`-14.69%` max DD vs `-21.88%` `VUSA` and `-22.59%` `VWCE`), at `-4.21%/yr` vs `VUSA` (`p_joint_sr = 0.5625`).
  - `C04` (`70% VUSA + 30% D05`) was the **only** active trial (`1 / 52`) to beat `VWCE` (`+0.68%/yr`, `p = 0.3155`), solely from its `70% VUSA` core (`VUSA` itself beat `VWCE` by `+2.23%/yr`); it trailed `VUSA` by `-1.60%/yr`.
- **Full registry (`52` active trials, descriptive):** **`0 / 52`** beat `VUSA` on net log excess return. Aligned `25`-trial cohort (`82` mo): `p_spa = 1.0000` vs `VUSA` (`PBO = 0.7571`), `p_spa = 0.8370` vs `VWCE` (`PBO = 0.6286`).
- **Stage 4b (`+SIX` calendar sensitivity for `U2_MULTI`):** Adding `ITPS.SW`/`CSEMAS.SW` to the calendar eliminated Swiss holiday drops (`B04` missingness fell `33.33% -> 0.00%` in dev and `20.99% -> 2.44%` in outer), yet **`0 / 10`** active `U2_MULTI` trials beat `VUSA` or `VWCE` in either dev (`2012–2019`) or outer (`2020–2026`).

## 2. Sanity, Parity, and Audit Checks

- **Tests & build:** `cargo test --release --offline` passed `25 / 25` (`0.00 s`, `0` warnings, zero new crates), including `calendar_six_mode_excludes_swiss_holiday` and `outer_windows_exclude_dec_2019_bridge` (both verified failing before implementation).
- **Buy-and-hold parity (`< 1e-12` gate):**
  - Stage 4a (`stage4_outer`, `82` mo, `2020-01-02 -> 2026-11-02`): `B01 = 8.88e-16`, `B02 = 8.88e-16`.
  - Stage 4b (`stage4b_six_dev`, `122` cal windows, `2009-10-01 -> 2019-12-02`): `B01 = 1.33e-15`, `B02 = 0.0`.
  - Stage 4b (`stage4b_six_outer`, `82` mo, `2020-01-03 -> 2026-11-02`): `B01 = 2.66e-15`, `B02 = 2.66e-15`.
- **Bounds (`out/stage4_outer_monthly.csv`):** `4,239` rows, `56` distinct trials, `decision_date` `2019-12-30` to `2026-09-30`, `entry_date` `2020-01-02` to `2026-10-01`, `exit_date` `2020-02-03` to `2026-11-02` (`<= 2026-11-23`). Per `C005`, the single bridge month `2019-12-02 -> 2020-01-02` is excluded from both Stage 3 and Stage 4 so zero 2019 holding returns enter Stage 4.
- **FX & costs:** `USD/EUR` (`<= 2026-11-23`): `exact = 26,664`, `carry_1_5_bdays = 25` (zero additional carries in `2020–2026`), `dropped_gap_gt_5 = 0`. PIT `cost_fallbacks = 0` across all `56` Stage 4a trials.
- **Runtime & disk:** Stage 4a `13.4 s`, Stage 4b `13.2 s`; `C:` free `84.06 -> 84.03 GB` (`-0.03 GB`, `0 GB` Google Drive reads).
- **Overflow check:** Zero values matching `|x| >= 1000` across `stage4_outer_inference.csv`, `stage4b_six_outer_inference.csv`, and `stage4b_six_dev_inference.csv`.

## 3. Stage 4a: Baselines, Primary Frozen `M01`, and Secondary References

All rows use the Stage 3 `XETRA/Euronext` calendar (`VUSA ∩ VWCE ∩ XEON.DE`, `out/stage4_outer_results.csv`, `out/stage4_outer_inference.csv`). `Holm` adjusts across the `4` spotlight trials (`M01`, `M03`, `V09`, `C04`).

| Tier | ID | Rule / Universe | `n` | Miss % | Gross | PIT | 2× PIT | 10 bps | Vol | Sharpe | Max DD | Calmar | TO/yr |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseline | `B01` | `VUSA` B&H | 82 | 0.00% | 14.72% | 14.67% | 14.62% | 14.72% | 15.02% | 0.897 | -21.88% | 0.671 | 0.00 |
| Baseline | `B02` | `VWCE` B&H | 82 | 0.00% | 12.14% | 12.11% | 12.08% | 12.14% | 13.50% | 0.814 | -22.59% | 0.536 | 0.00 |
| Baseline | `B03` | `U1_EUR` 5-ETF EW | 78 | 4.88% | 12.02% | 11.79% | 11.57% | 11.98% | 14.00% | 0.774 | -23.00% | 0.513 | 0.27 |
| Baseline | `B04` | `U2_MULTI` 7-ETF EW | 64 | 20.99% | 9.73% | 9.11% | 8.49% | 9.63% | 12.52% | 0.668 | -18.52% | 0.492 | 0.88 |
| **Primary (`K=1`)** | **`M01`** | `U1_EUR` CS-mom top-1 6m | 82 | 0.00% | 9.59% | **6.93%** | 4.32% | 9.14% | 16.15% | 0.406 | -25.33% | 0.274 | 4.15 |
| Secondary (Obj 2) | `M03` | `U1_EUR` CS-mom top-3 6m | 80 | 2.44% | 10.29% | 8.60% | 6.94% | 10.00% | 14.52% | 0.546 | -23.25% | 0.370 | 2.57 |
| Secondary (DD cap) | `V09` | `VUSA` 10% vol-target | 82 | 0.00% | 10.72% | 10.00% | 9.29% | 10.59% | 10.14% | 0.857 | **-14.69%** | 0.681 | 1.04 |
| Secondary (`VWCE` ref) | `C04` | `70% VUSA + 30% D05` | 82 | 0.00% | 13.47% | 12.91% | 12.35% | 13.37% | 14.31% | 0.825 | -20.87% | 0.619 | 0.78 |

Dual-benchmark inference (CBB12, `B = 1,999`; `UCB99` is the nominal 99% 6-month CBB quantile calibrated for 95% coverage):

| ID | `ex_VUSA` | `p_S` | `ex_VWCE` | `p_W` | `p_j_ex` | Holm `ex` | `srd_S` | `srd_W` | `p_j_sr` | Holm `sr` | `P95` | `UCB99` | Verdict |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `B01` | -0.04% | 0.9410 | +2.23% | 0.0645 | 0.9410 | - | -0.003 | +0.081 | 0.8940 | - | 3.49% | 8.17% | benchmark |
| `B02` | -2.30% | 0.9360 | -0.03% | 0.9350 | 0.9360 | - | -0.086 | -0.002 | 0.9115 | - | 9.09% | 14.13% | benchmark |
| **`M01`** | **-7.03%** | 0.8480 | **-4.76%** | 0.7940 | **0.8480** | 1.0000 | -0.494 | -0.410 | **0.9785** | 1.0000 | 20.13% | 33.35% | `EXPLORATORY_NO_EDGE` |
| `M03` | -6.08% | 0.9535 | -3.56% | 0.9130 | 0.9535 | 1.0000 | -0.388 | -0.290 | 0.9820 | 1.0000 | 16.52% | 26.15% | non-selected ref |
| `V09` | -4.21% | 0.9835 | -1.93% | 0.8040 | 0.9835 | 1.0000 | -0.043 | +0.041 | 0.5625 | 1.0000 | 13.58% | 31.42% | non-selected ref |
| `C04` | -1.60% | 0.9855 | +0.68% | 0.3155 | 0.9855 | 1.0000 | -0.075 | +0.008 | 0.9340 | 1.0000 | 5.88% | 9.08% | non-selected ref |

*Note on cost sensitivity:* Even at flat `0 bps` (gross), `M01` (`9.59%`), `M03` (`10.29%`), `V09` (`10.72%`), and `C04` (`13.47%`) all lagged `VUSA` gross (`14.72%`). Under `€1,000` PIT costs, `M01`'s high turnover (`4.15/yr`) added `-266 bps/yr` drag (`9.59% -> 6.93%`). `C04`'s `30% D05` sleeve earned `8.74%` PIT (`-5.35%/yr` vs `VUSA`), explaining why `C04` lagged `VUSA` by `-1.60%/yr`.

## 4. Stage 4a Full-Registry Descriptive Audit (Not Eligible for Selection)

Full 56-row metrics live in `out/stage4_outer_results.csv` and `out/stage4_outer_inference.csv`. Family summary across all `52` active trials (`median (min..max)`; count in parentheses = trials with `missing_pct <= 5%`):

| Family | Trials (`<=5%` miss) | CAGR PIT | Sharpe PIT | Median Max DD | Median `ex_VUSA` | Median `ex_VWCE` |
|---|---:|---:|---:|---:|---:|---:|
| `trend` | 12 (10) | 8.65% (3.49%..11.59%) | 0.634 (0.210..0.931) | -22.46% | -5.63% | -3.25% |
| `dual_momentum` | 12 (9) | 6.90% (5.25%..10.35%) | 0.470 (0.337..0.639) | -21.84% | -7.04% | -4.72% |
| `cs_momentum` | 10 (6) | 8.13% (6.36%..10.66%) | 0.515 (0.406..0.628) | -22.37% | -6.28% | -3.24% |
| `vol_rp` | 10 (5) | 9.35% (6.42%..12.11%) | 0.755 (0.411..0.875) | -18.75% | -4.14% | -1.58% |
| `core_satellite` | 8 (4) | 10.20% (7.63%..12.91%) | 0.709 (0.574..0.825) | -21.02% | -3.18% | -0.60% |

- **Outperformance counts:** `0 / 52` positive `ex_VUSA`; `1 / 52` positive `ex_VWCE` (`C04`, `+0.68%/yr`, `p = 0.3155`).
- **Sharpe improvement vs `VUSA` (`2 / 52`, both non-significant & purely descriptive):** `T02` (`VWCE` SMA252: Sharpe `0.931`, `srd_S = +0.031`, `srd_W = +0.114`, `p_joint_sr = 0.3670`, max DD `-12.42%`, CAGR `10.36%`) and `T06` (`VUSA` SMA252: Sharpe `0.907`, `srd_S = +0.007`, `srd_W = +0.091`, `p_joint_sr = 0.4025`, max DD `-16.61%`, CAGR `11.59%`). Both were weak in Stage 3 dev (`T02` `5.04%` CAGR / Sharpe `0.519`; `T06` `7.61%` / `0.696`), showing regime dependence (SMA252 cushioned 2022 after whipsawing in 2012–2019), not a statistically significant Sharpe edge.
- **Drawdown-capped trials (`max_DD >= 0.75 * -22.586% = -16.94%`, `missing_pct <= 5%`, descriptive):** `T02` (`-12.42%`, CAGR `10.36%`, Calmar `0.835`), `T01` (`-12.46%`, `9.23%`, `0.741`), `V09` (`-14.69%`, `10.00%`, `0.681`), `V07` (`-15.75%`, `8.70%`, `0.552`), and `T06` (`-16.61%`, `11.59%`, `0.698`). All five traded `-2.77%/yr` to `-5.39%/yr` of return vs `VUSA` for shallower drawdowns.
- **Minor Stage 4a `U1_EUR` missingness (`9` trials):** `B03`/`V02` missed `4` windows (`4.88%`) on `2023-08-01` and `2025-12-01`; `M03` missed `2` (`2.44%`, `2025-12-01`); `C07` missed `2` (`2.44%`, `2023-08-01`); `V01` missed `5` (`6.10%`, adding `2026-01-30`). This reduced the zero-missing outer cohort from `34` (Stage 3) to `25`.
- **`U3_FACTOR` (unchanged `1.15 * L`):** `49–57` valid months (`30.49%–40.24%` missing); all lagged `VUSA` (`-2.74%/yr` to `-6.47%/yr`). `T09`/`T10` (`IWDA.L`): `69` months (`15.85%` missing), both lagging `VUSA` (`-5.29%/yr`, `-11.18%/yr`).

## 5. Multiple-Testing Cohorts (Stage 4a & Stage 4b)

| Run / Cohort | Benchmark | Start Exit | End Exit | `n` | `n_trials` | `p_spa` | `p_rw_best` | `best_trial` | `PBO (S=8, p=1)` |
|---|---|---|---:|---:|---:|---:|---:|---|---:|
| 4a `outer_all_2020_2026` | `VUSA` | 2020-02-03 | 2026-11-02 | 82 | 25 | 1.00000 | 1.00000 | `T01`* | 0.7571 |
| 4a `outer_all_2020_2026` | `VWCE` | 2020-02-03 | 2026-11-02 | 82 | 25 | 0.83700 | 0.90250 | `C04` | 0.6286 |
| 4b `outer_all_2020_2026` (+SIX) | `VUSA` | 2020-02-03 | 2026-11-02 | 82 | 30 | 1.00000 | 1.00000 | `T01`* | 0.6857 |
| 4b `outer_all_2020_2026` (+SIX) | `VWCE` | 2020-02-03 | 2026-11-02 | 82 | 30 | 0.92650 | 0.96400 | `C04` | 0.6429 |
| 4b `all_common_2015_2019` (+SIX) | `VUSA` | 2015-12-01 | 2019-12-02 | 49 | 44 | 1.00000 | 0.99100 | `M01` | 0.3571 |
| 4b `all_common_2015_2019` (+SIX) | `VWCE` | 2015-12-01 | 2019-12-02 | 49 | 44 | 0.47450 | 0.58100 | `C04` | 0.3429 |
| 4b `core_2014_2019` (+SIX) | `VUSA` | 2014-08-04 | 2019-12-02 | 65 | 42 | 1.00000 | 0.99950 | `M01` | 0.3857 |
| 4b `core_2014_2019` (+SIX) | `VWCE` | 2014-08-04 | 2019-12-02 | 65 | 42 | 0.10200 | 0.12700 | `C04` | 0.2000 |

*\*Exact tie: all `25` (4a) / `30` (4b) trials had `p_rw = 1.00000` vs `VUSA`; `min_by` returns the first element (`T01`).*

## 6. Stage 4b: SIX-Aware Calendar Sensitivity (`U2_MULTI`, `EXPLORATORY_SENSITIVITY`)

Intersecting `ITPS.SW` and `CSEMAS.SW` (`C004`) cleanly removed Swiss holiday drops (`Aug 1`, `Jan 2`): `B04` dev missingness dropped from `33.33%` (`TO = 1.50/yr`, CAGR `7.35%`) to `0.00%` (`TO = 0.11/yr`, CAGR `10.31%`), and outer dropped from `20.99%` to `2.44%` (matching `B03`'s `2025-12-01` pair). Notice also that on `4b core_2014_2019` (`n_trials = 42`), `C04` vs `VWCE` rose to `p_rw = 0.12700` (`> 0.10`).

### 6a. `U2_MULTI` + baselines on dev (`<= 2019-12-31`, `out/stage4b_six_dev_*.csv`)

| ID | `n` | Miss % | CAGR PIT | Sharpe | Max DD | TO/yr | `ex_VUSA` | `ex_VWCE` | `p_j_ex` | `p_j_sr` | `rw_S` | `rw_W` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `B01` | 90 | 0.00% | 12.96% | 1.052 | -14.32% | 0.00 | -0.04% | 3.41% | 0.9380 | 0.7905 | - | - |
| `B02` | 77 | 0.00% | 11.38% | 0.961 | -13.75% | 0.00 | -3.44% | -0.03% | 0.9780 | 0.9630 | - | - |
| `B03` | 90 | 0.00% | 12.25% | 1.037 | -13.50% | 0.10 | -0.67% | 1.20% | 0.5790 | 0.5140 | - | - |
| `B04` | 90 | 0.00% | 10.31% | 0.998 | -12.69% | 0.11 | -2.41% | -0.23% | 0.8200 | 0.6065 | - | - |
| `D09` | 84 | 0.00% | 6.14% | 0.610 | -27.22% | 3.79 | -7.14% | -5.10% | 0.9035 | 0.9255 | 1.0000 | 1.0000 |
| `D10` | 84 | 0.00% | 5.77% | 0.610 | -23.58% | 3.56 | -7.49% | -5.17% | 0.9220 | 0.9520 | 1.0000 | 1.0000 |
| `D11` | 78 | 0.00% | 9.26% | 0.768 | -15.94% | 2.77 | -5.26% | -1.31% | 0.9105 | 0.9770 | 1.0000 | 1.0000 |
| `D12` | 78 | 0.00% | 9.50% | 0.910 | -14.38% | 2.19 | -5.03% | -1.24% | 0.8930 | 0.8590 | 1.0000 | 1.0000 |
| `M07` | 76 | 1.30% | 9.18% | 0.739 | -15.94% | 2.77 | -4.54% | -1.18% | 0.8660 | 0.9700 | 1.0000 | 1.0000 |
| `M08` | 76 | 1.30% | 10.21% | 0.917 | -15.57% | 1.82 | -3.61% | -0.24% | 0.8505 | 0.7915 | 1.0000 | 1.0000 |
| `V03` | 77 | 0.00% | 10.50% | 1.084 | -12.11% | 0.45 | -4.23% | -0.82% | 0.9655 | 0.6370 | 1.0000 | 1.0000 |
| `V04` | 77 | 0.00% | 10.63% | 1.084 | -12.15% | 0.26 | -4.11% | -0.70% | 0.9705 | 0.6290 | 1.0000 | 1.0000 |
| `C06` | 77 | 0.00% | 11.04% | 1.012 | -13.10% | 0.19 | -3.75% | -0.33% | 0.9735 | 0.8460 | 1.0000 | 1.0000 |
| `C08` | 77 | 0.00% | 9.46% | 1.091 | -9.82% | 0.98 | -5.18% | -1.77% | 0.9910 | 0.6410 | 1.0000 | 1.0000 |

### 6b. `U2_MULTI` + baselines on outer (`2020-01-03`–`2026-11-02`, `out/stage4b_six_outer_*.csv`)

| ID | `n` | Miss % | CAGR PIT | Sharpe | Max DD | TO/yr | `ex_VUSA` | `ex_VWCE` | `p_j_ex` | `p_j_sr` | `rw_S` | `rw_W` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `B01` | 82 | 0.00% | 14.66% | 0.879 | -21.88% | 0.00 | -0.04% | 2.21% | 0.9410 | 0.8900 | - | - |
| `B02` | 82 | 0.00% | 12.12% | 0.801 | -22.54% | 0.00 | -2.28% | -0.03% | 0.9350 | 0.9075 | - | - |
| `B03` | 80 | 2.44% | 11.60% | 0.758 | -22.84% | 0.19 | -3.16% | -0.65% | 0.8760 | 0.8255 | - | - |
| `B04` | 80 | 2.44% | 10.01% | 0.747 | -19.05% | 0.20 | -4.60% | -2.08% | 0.9515 | 0.8345 | - | - |
| `D09` | 82 | 0.00% | 6.01% | 0.379 | -24.92% | 3.31 | -7.88% | -5.63% | 0.9965 | 0.9995 | 1.0000 | 1.0000 |
| `D10` | 81 | 1.22% | 6.02% | 0.451 | -19.51% | 3.33 | -8.20% | -5.92% | 0.9995 | 0.9965 | - | - |
| `D11` | 82 | 0.00% | 9.87% | 0.643 | -18.75% | 2.64 | -4.31% | -2.06% | 0.9000 | 0.8530 | 1.0000 | 1.0000 |
| `D12` | 82 | 0.00% | 7.61% | 0.551 | -18.36% | 2.48 | -6.39% | -4.14% | 0.9860 | 0.9740 | 1.0000 | 1.0000 |
| `M07` | 81 | 1.22% | 7.60% | 0.464 | -20.00% | 2.91 | -6.72% | -4.44% | 0.9875 | 0.9825 | - | - |
| `M08` | 81 | 1.22% | 7.66% | 0.490 | -20.31% | 2.30 | -6.67% | -4.38% | 0.9895 | 0.9935 | - | - |
| `V03` | 79 | 3.66% | 9.04% | 0.755 | -15.90% | 0.61 | -5.77% | -2.97% | 0.9615 | 0.8660 | - | - |
| `V04` | 80 | 2.44% | 9.12% | 0.767 | -16.12% | 0.31 | -5.41% | -2.89% | 0.9610 | 0.8340 | - | - |
| `C06` | 79 | 3.66% | 10.97% | 0.789 | -19.91% | 0.35 | -4.02% | -1.21% | 0.9620 | 0.9180 | - | - |
| `C08` | 82 | 0.00% | 8.93% | 0.726 | -18.40% | 0.95 | -5.17% | -2.92% | 0.9655 | 0.8365 | 1.0000 | 1.0000 |

Adding US TIPS (`ITPS.SW`) and EM Asia (`CSEMAS.SW`) reduced drawdowns in `V03`/`V04` (`-15.90%`/`-16.12%` in `2020–2026`, `-12.11%`/`-12.15%` in `2013–2019`) and `C08` (`-9.82%` in `2013–2019`), but `0 / 10` active `U2_MULTI` trials beat `VUSA` or `VWCE` on excess return in either period (or on `sr_diff_vusa` in dev).

## 7. Overall Programme Conclusion & Next Options

Across **both** `strategy-ae` (9,833 single-stock S&P 500 trials) and **QVM-R ETF-first** (52 pre-registered UCITS ETF trials across 5 families, `2012–2019` dev + `2020–2026` outer + SIX multi-asset sensitivity), **no tested active strategy beats passive `VUSA` (S&P 500 EUR) or spliced `VWCE` (All-World EUR) with statistical support.** `execution_allowed` stays `false`; nothing is promoted.

**Decision points (waiting for owner OK):**
1. **Back up local branches:** push `research/qvmr-stage2-20261217` (`637189ab`), `research/qvmr-stage3-20261217` (`adb3e598`), and `research/qvmr-stage4-20261217` to `origin` (no PR/merge).
2. **Stop QVM-R ETF-first research here** (recommended if the objective is beating `VUSA` and `VWCE` on total return), OR
3. **Reframe around drawdown-capped / passive-plus-risk-control** (e.g., `V09`/`V10` vol-targeting or `T02`/`T06` SMA252 vs a drawdown-reduction objective rather than raw CAGR beating `VUSA`), tested **prospectively** in paper trading (no further backtest tuning on `2010–2026`), OR
4. **Deferred unmetered-internet work:** full `4,102`-symbol S9 `splice` and/or broader non-equity assets (physical gold ETC, EUR sovereign bonds — absent pre-2017 in `root-ae`).
