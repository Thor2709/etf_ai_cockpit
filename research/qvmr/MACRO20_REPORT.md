# QVM-R Extension Report: 20-Year Multi-Asset & Factor Proxy Study (`macro20`, `2006–2026`)

- **Date:** 2026-12-17
- **Branch:** `research/qvmr-macro20-20261217` (from `research/qvmr-stage4-20261217` `c56a8746`; base `origin/main` `b757956e`)
- **Execution authority:** `execution_allowed=false` (research only; no promotion or live orders)
- **Evidence tier:** **Tier 2 — US-listed proxy ETFs, already seen (`2004–2026`), exploratory only.** Not UCITS; EUR-converted via local `root-ae` `fx.parquet` (`USD/EUR`, `71,332` exact, `269` carried `1–5` bdays, `66` dropped `> 5` bdays). EUR-hedging cost on US Treasuries and US-vs-Irish dividend withholding differences are not modelled.
- **Download size:** `1.77 MB` (`1,770.3 KB`, `71,667` rows across `14` ETFs, `2004-01-02`–`2026-11-23`, ignored `out/cache/macro20_prices.csv`). **`0 GB` Google Drive reads.**
- **Parity (`< 1e-12`):** `MB01` (`SPY`) `1.42e-14`, `MB02` (`VT`) `8.88e-16`, `MF01` (`RSP`) `6.22e-15`, `MF02` (`VBR`) `0.00`. **`0` missing windows across all `20` strategies.** Runtime: `0.8 s`.

## 1. Executive Summary

Across `20.7` years (`248` months, `2006-03-01`–`2026-11-02`, spanning 2008 GFC, 2011 Euro crisis, 2020 COVID, and 2022 inflation/rate-hike), the two objectives split cleanly:

1. **Raw total return vs `SPY` (S&P 500 EUR): `EXPLORATORY_NO_EDGE`.** **`0 / 17`** active strategies beat `SPY` (`11.26%` CAGR net of `10 bps`; `p_spa = 1.0000` in both aligned cohorts). Single-benchmark wins vs `VT` (`MF05` `p_rw = 0.0040`, `MF03` `p_rw = 0.0210`) reflect US equity concentration: `SPY` itself beat `VT` by **`+3.09%/yr`** (`p = 0.0050`, `220` mo).
2. **Risk-adjusted / drawdown control (where gold, Treasuries, and commodities actually matter):** Unlike the equity-only QVM-R universe, adding **gold (`GLD`) + Treasuries (`TLT`/`IEF`) + commodities (`DBC`)** cut max drawdown from **`-49.07%`** (`SPY`) to **`-10.2%` to `-12.7%`** across all `20.7` years:
   - **`MT02` (`GTAA-6 SMA210`):** Sharpe **`1.020`** vs `SPY` `0.708` (`+0.287`, `p = 0.1005` vs `SPY`, `p = 0.0655` vs `VT`), max DD **`-12.67%`**, vol `6.30%`, Calmar `0.586`, CAGR `7.42%` (`10 bps`). Worked in both halves (`8.32%` in `2007–2015`, `6.69%` in `2016–2026`).
   - **`MT01` (`GTAA-5 SMA210`):** Sharpe **`1.014`** (`+0.281`, `p = 0.1060` vs `SPY`, `p = 0.0605` vs `VT`), max DD **`-10.83%`**, Calmar `0.678` (**3.0×** `SPY`), CAGR `7.34%`.
   - **`MS03` (Golden Butterfly, static, `TO = 0.17/yr`):** highest Calmar of all 20 (**`0.730`**), Sharpe `0.794`, max DD **`-11.36%`**, CAGR **`8.29%`** (`8.18%` even at `60 bps`), beating `SPY` during `2006–2015` (`9.24%` vs `8.62%` with `-11.36%` vs `-49.07%` DD).
   - **`MS05` (Global 80/20 Gold, static, `TO = 0.12/yr`):** `9.73%` CAGR, beat `VT` by `+0.71%/yr` with significantly higher Sharpe than `VT` (`+0.204`, `p = 0.0020`).
   - **Caveat:** `MT01`/`MT02` Sharpe gains vs `SPY` are borderline (`p ≈ 0.10`, not multiple-testing-adjusted, already-seen window), and unlevered they trail `SPY` by `~3.9%/yr` because of lower volatility (`6.3%` vs `15.3%`). Momentum-concentration (`MT03` GEM+, `MT04` DM Top-2) had worse Sharpe (`0.616` / `0.688`) and higher turnover (`2.1–2.2/yr`) than diversified `GTAA` or static `Golden Butterfly`.

## 2. Full 20-Strategy Results (`out/macro20_results.csv`, EUR, primary = `10 bps` RT)

| ID | Strategy | `n` | CAGR 10 | 60 bps | Vol | Sharpe | Max DD | Calmar | TO/yr | `ex_SPY` | `p_j_ex` | `srd_SPY` | `p_srS` | `srd_VT` | `p_srV` | `06–15` (DD) | `16–26` (DD) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `MB01` | SPY B&H | 248 | 11.26% | 11.24% | 15.29% | 0.708 | -49.07% | 0.229 | 0.00 | 0.00% | 0.924 | 0.000 | 0.830 | +0.181 | 0.006 | 8.62% (-49.1%) | 13.66% (-23.2%) |
| `MB02` | VT B&H | 220 | 10.79% | 10.77% | 15.01% | 0.715 | -36.20% | 0.298 | 0.00 | -3.09% | 0.997 | -0.181 | 0.996 | 0.000 | 0.859 | 10.62% (-36.2%) | 10.90% (-25.0%) |
| `MB03` | 60/40 SPY+IEF | 248 | 8.58% | 8.50% | 10.04% | 0.766 | -23.50% | 0.365 | 0.12 | -2.44% | 0.861 | +0.058 | 0.277 | +0.287 | 0.045 | 8.60% (-23.5%) | 8.56% (-11.6%) |
| `MS01` | All-Weather | 248 | 6.87% | 6.77% | 9.67% | 0.629 | -14.02% | 0.490 | 0.16 | -4.03% | 0.864 | -0.080 | 0.592 | +0.068 | 0.418 | 8.32% (-11.7%) | 5.59% (-14.0%) |
| `MS02` | Permanent Port. | 248 | 6.96% | 6.88% | 7.40% | 0.809 | -10.81% | 0.644 | 0.13 | -3.94% | 0.852 | +0.100 | 0.336 | +0.240 | 0.193 | 7.40% (-10.8%) | 6.57% (-7.9%) |
| `MS03` | Golden Butterfly | 248 | 8.29% | 8.18% | 9.28% | 0.794 | -11.36% | **0.730** | 0.17 | -2.71% | 0.794 | +0.085 | 0.319 | +0.278 | 0.116 | 9.24% (-11.4%) | 7.44% (-9.8%) |
| `MS04` | Global 60/40 | 248 | 7.36% | 7.27% | 9.22% | 0.703 | -24.67% | 0.298 | 0.13 | -3.57% | 0.933 | -0.006 | 0.474 | +0.210 | 0.074 | 7.58% (-24.7%) | 7.15% (-11.3%) |
| `MS05` | Global 80/20 Gold | 248 | 9.73% | 9.65% | 11.82% | 0.758 | -37.38% | 0.260 | 0.12 | -1.38% | 0.852 | +0.050 | 0.254 | +0.204 | 0.002 | 7.55% (-37.4%) | 11.71% (-18.6%) |
| `MS06` | 80/20 SPY+TLT | 248 | 10.07% | 10.01% | 12.41% | 0.753 | -36.67% | 0.275 | 0.10 | -1.07% | 0.811 | +0.044 | 0.249 | +0.254 | 0.026 | 9.20% (-36.7%) | 10.86% (-15.9%) |
| `MT01` | GTAA-5 SMA210 | 238 | 7.34% | 6.90% | 6.27% | 1.014 | -10.83% | 0.678 | 0.83 | -3.99% | 0.856 | +0.281 | 0.106 | +0.330 | 0.061 | 8.05% (-8.0%) | 6.77% (-7.5%) |
| `MT02` | GTAA-6 SMA210 | 238 | 7.42% | 6.96% | 6.30% | **1.020** | -12.67% | 0.586 | 0.86 | -3.92% | 0.854 | +0.287 | 0.101 | +0.344 | 0.066 | 8.32% (-10.6%) | 6.69% (-6.3%) |
| `MT03` | Dual-Mom GEM+ | 248 | 9.48% | 8.25% | 14.93% | 0.616 | -27.90% | 0.340 | 2.23 | -1.61% | 0.667 | -0.093 | 0.637 | +0.043 | 0.384 | 11.01% (-27.9%) | 8.13% (-23.2%) |
| `MT04` | MA Dual-Mom Top-2 | 236 | 9.68% | 8.50% | 13.45% | 0.688 | -18.30% | 0.529 | 2.14 | -1.97% | 0.703 | -0.054 | 0.579 | -0.037 | 0.532 | 10.39% (-18.3%) | 9.11% (-12.7%) |
| `MT05` | MA Inv-Vol 126d | 242 | 6.28% | 6.13% | 7.51% | 0.719 | -11.40% | 0.551 | 0.26 | -5.09% | 0.916 | -0.022 | 0.523 | +0.091 | 0.347 | 7.14% (-11.4%) | 5.57% (-9.3%) |
| `MT06` | Inv-Vol 10% VTgt | 242 | 5.98% | 5.76% | 6.38% | 0.789 | **-10.22%** | 0.586 | 0.40 | -5.37% | 0.919 | +0.049 | 0.409 | +0.153 | 0.267 | 6.76% (-10.2%) | 5.34% (-7.7%) |
| `MF01` | RSP S&P 500 EW | 248 | 10.23% | 10.22% | 17.12% | 0.596 | -55.23% | 0.185 | 0.00 | -0.93% | 0.761 | -0.112 | 0.944 | +0.057 | 0.245 | 9.28% (-55.2%) | 11.09% (-29.3%) |
| `MF02` | VBR US SCV | 248 | 9.20% | 9.19% | 20.45% | 0.486 | -56.05% | 0.164 | 0.00 | -1.87% | 0.842 | -0.222 | 0.983 | -0.070 | 0.727 | 8.54% (-56.1%) | 9.79% (-37.9%) |
| `MF03` | 70/30 SPY+VBR | 248 | 10.75% | 10.70% | 16.39% | 0.644 | -51.13% | 0.210 | 0.05 | -0.46% | 0.791 | -0.064 | 0.971 | +0.111 | 0.054 | 8.68% (-51.1%) | 12.62% (-27.4%) |
| `MF04` | Factor EW-3 | 159 | 15.15% | 15.08% | 15.79% | 0.939 | -24.99% | 0.606 | 0.08 | -0.10% | 0.509 | -0.044 | 0.734 | +0.098 | 0.054 | 24.40% (-10.4%) | 13.26% (-25.0%) |
| `MF05` | 50/50 SPY+Fac3 | 159 | 15.23% | 15.18% | 15.29% | 0.968 | -24.08% | 0.632 | 0.05 | -0.03% | 0.472 | -0.014 | 0.648 | +0.128 | 0.018 | 23.72% (-10.5%) | 13.49% (-24.1%) |

*(Note: `MT01`/`MT02` full-period max DD exceeds both sub-period DDs because the worst drawdown spanned the `2015–2016` split boundary. `MF04`/`MF05` `06–15` covers `2013-08`–`2015-12` only.)*

## 3. Aligned Multiple-Testing Cohorts (`out/macro20_cohorts.csv`, excess return at `10 bps`)

| Cohort | Benchmark | Start Exit | End Exit | `n` | `n_trials` | `p_spa` | `p_rw_best` | `best_trial` | `PBO (S=8, p=1)` |
|---|---|---|---:|---:|---:|---:|---:|---|---:|
| `common_2014_2026` | `SPY` | 2014-01-02 | 2026-11-02 | 155 | 17 | 1.00000 | 0.98550 | `MF05` | 0.4857 |
| `common_2014_2026` | `VT` | 2014-01-02 | 2026-11-02 | 155 | 17 | 0.00300 | 0.00400 | `MF05` | 0.0571 |
| `long_2008_2026` | `SPY` | 2008-08-01 | 2026-11-02 | 220 | 15 | 1.00000 | 0.99650 | `MF03` | 0.5143 |
| `long_2008_2026` | `VT` | 2008-08-01 | 2026-11-02 | 220 | 15 | 0.02100 | 0.02100 | `MF03` | 0.0000 |

## 4. Practical Takeaway for UCITS Portfolios

- **To maximize raw unlevered return:** nothing beat passive `SPY` (`11.26%`), and US multi-factor (`MF04`/`MF05`) matched `SPY` within `0.10%/yr` with negligible turnover.
- **To cut equity crash risk (`-49%` -> `-11%`):** adding **gold + Treasuries** works dramatically better than rotating between correlated equity ETFs. `MS03` (Golden Butterfly, `8.29%`, `TO = 0.17/yr`) and `MT01`/`MT02` (`GTAA-5/6`, `7.3%–7.4%`, Sharpe `1.01–1.02`) survive even `60 bps` round-trip costs cleanly.
- **Note on EUR-unhedged bonds:** `TLT`/`IEF` benefited from EUR weakening (`USD/EUR` rose over 2006–2026); EUR-hedged UCITS bonds (like `VGGF.DE`) would differ by the USD–EUR rate hedge differential.
