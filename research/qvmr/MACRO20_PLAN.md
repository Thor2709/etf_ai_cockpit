# QVM-R Extension: 20-Year Multi-Asset & Factor Proxy Study (`macro20`, `2006–2026`)

- **Frozen date:** 2026-12-17 (written **before** computing any strategy return, Sharpe ratio, CAGR, or drawdown)
- **Branch:** `research/qvmr-macro20-20261217` (from `research/qvmr-stage4-20261217` `c56a8746`; base `origin/main` `b757956e`)
- **Execution authority:** `execution_allowed=false` (research only; no promotion, no live orders)
- **Evidence tier & contamination:** **Tier 2 — US-listed proxy ETFs, already seen (`2004–2026`), exploratory only.** Not UCITS (US ETFs cannot be bought directly by EU retail investors without MiFID/PRIIPs-compliant UCITS equivalents); used strictly to test multi-asset diversification (gold, Treasuries, commodities) and clean equity factors across the 2008 GFC, 2011 Euro crisis, 2020 COVID crash, and 2022 inflation/rate-hike cycle.
- **Google Drive reads:** `0 GB`. One tiny Yahoo Finance daily `auto_adjust=True` download of `14` ETFs into ignored `out/cache/macro20_prices.csv` (reusing local `root-ae` `fx.parquet` `USD/EUR` from `2003-12-01` and `ecb_overnight_rates.parquet` through `2026-11-23`).
- **Immutability:** `PREREGISTRATION.md`, `out/trial_registry.csv`, and all Stage 1–4 outputs remain untouched.

## 1. Universe (`14` US-listed USD proxy ETFs, converted to EUR)

- **Benchmarks:** `SPY` (S&P 500), `VT` (FTSE Global All-Cap, from `2008-06`).
- **Multi-asset (`8`):** `SPY`, `EFA` (Dev ex-US), `EEM` (EM), `TLT` (US 20+y Treasury), `IEF` (US 7–10y Treasury), `TIP` (US TIPS), `GLD` (Physical Gold), `DBC` (Broad Commodities, from `2006-02`).
- **Equity factors (`5`):** `RSP` (S&P 500 EW), `VBR` (US Small-Cap Value), `MTUM` (US Momentum, `2013`), `QUAL` (US Quality, `2013`), `VLUE` (US Value, `2013`).
- **Cash / risk-free leg:** ECB overnight rate (EONIA + €STR, ACT/360, `ecb_cash.py` formula, `0` cost on cash leg).
- **FX:** `USD/EUR` from local `fx.parquet`, exact date or backward-carried `<= 5` Mon–Fri business days; gaps `> 5` bdays drop the price point (no forward-fill).
- **Calendar & delay:** Monthly, last `SPY` session of each calendar month where `USD/EUR` is valid; signal at close `t`, execute at close `t + 1`. No forward-fill on prices; `1.15 * L` weekday staleness cap on lookbacks (`etf_backtest::lookback_ret` / `sma_above` / `realized_vol`).
- **Cutoff & regimes:** `exit_date <= 2026-11-23` (last ECB rate date). Full span plus two descriptive sub-periods (`2006–2015` [GFC] and `2016–2026` [post-GFC/COVID/2022]), all already seen.
- **Costs:** Primary flat `10 bps` round-trip (`0.5 * sum |w_new - w_drift| * 10 / 10_000`), plus gross (`0`), `20`, `40`, and `60 bps` stress. Taxes excluded; TER embedded in adjusted closes. Note: US ETF dividend withholding vs Irish-domiciled UCITS (15% treaty) and EUR-hedging costs on bonds are not modelled.

## 2. Frozen Trial Registry (`20` rows: `3` baselines + `17` active)

| ID | Family | Rule / Weights | Earliest Regime |
|---|---|---|---|
| `MB01` | baseline | `SPY` buy-and-hold (EUR) | 2006 |
| `MB02` | baseline | `VT` buy-and-hold (EUR) | 2008 |
| `MB03` | baseline | `60% SPY + 40% IEF` (monthly rebal) | 2006 |
| `MS01` | static_ma | All-Weather: `30% SPY, 40% TLT, 15% IEF, 7.5% GLD, 7.5% DBC` | 2006 |
| `MS02` | static_ma | Permanent Portfolio: `25% SPY, 25% TLT, 25% GLD, 25% ECB cash` | 2006 |
| `MS03` | static_ma | Golden Butterfly: `20% SPY, 20% VBR, 20% TLT, 20% IEF, 20% GLD` | 2006 |
| `MS04` | static_ma | Global 60/40: `36% SPY, 18% EFA, 6% EEM, 40% IEF` | 2006 |
| `MS05` | static_ma | Global 80/20 Gold: `48% SPY, 24% EFA, 8% EEM, 20% GLD` | 2006 |
| `MS06` | static_ma | 80/20 `SPY + TLT` | 2006 |
| `MT01` | tactical_ma | GTAA-5 (`SPY, EFA, IEF, DBC, GLD`): EW `20%` each if `P > SMA210`, else cash | 2007 |
| `MT02` | tactical_ma | GTAA-6 (`SPY, EFA, EEM, TLT, GLD, DBC`): EW if `P > SMA210`, else cash | 2007 |
| `MT03` | tactical_ma | Dual-Mom GEM+: top-1 of `SPY, EFA, EEM` (`252d`); if `<= cash_252d`, hold `IEF` | 2007 |
| `MT04` | tactical_ma | Multi-Asset Dual-Mom Top-2 (`SPY, EFA, EEM, TLT, GLD, DBC`, `252d`, `> cash_252d`) | 2007 |
| `MT05` | tactical_ma | Multi-Asset Inv-Vol `126d` (`SPY, EFA, EEM, TLT, IEF, TIP, GLD, DBC`) | 2006 |
| `MT06` | tactical_ma | Unlevered Risk-Parity `10%` vol-target (scales `MT05` by `min(1, 0.10 / σ_63d_port)`) | 2007 |
| `MF01` | factor_bh | `RSP` buy-and-hold (S&P 500 EW) | 2006 |
| `MF02` | factor_bh | `VBR` buy-and-hold (US Small-Cap Value) | 2006 |
| `MF03` | factor_bh | `70% SPY + 30% VBR` (monthly rebal) | 2006 |
| `MF04` | factor_bh | Factor EW-3 (`MTUM, QUAL, VLUE`, monthly rebal) | 2013 |
| `MF05` | factor_bh | `50% SPY + 50% Factor EW-3` (monthly rebal) | 2013 |

## 3. Inference & Two Objectives

Reuses `hugin_audit::etf_infer` (CBB12 `B = 1,999`, paired CBB12 Sharpe diff, Romano–Wolf / SPA on aligned cohorts, DSR, CSCV PBO `S = 8` purge `1`, 6m CBB P95/UCB99 vs `max(R_SPY, R_VT)`). Also reports `max_DD`, Calmar, and full-period vs `2006–2015` / `2016–2026` splits so both **total return** and **risk-adjusted / drawdown control** are visible clearly.
