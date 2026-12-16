# ETF AI Cockpit — Application Index

One file that maps the whole application for an AI reader: what exists, how data flows, every equation and deterministic step (name, formula or code summary, file and line), every source file, configuration, interface, store and test group. Read it instead of searching the repository.

| Item | Value |
|---|---|
| Source | `etf_ai_cockpit` repository (GitHub), `origin/main` commit `76025c799801a3442f442671da09e3dc271065d1` (2026-12-14, PR #1284); app version 1.1.0b1 |
| Generated | 2026-12-16 from a read-only snapshot of that commit |
| Read in full or in part | `src/etf_cockpit` (614 `.py`, 301,573 lines), `scripts` (108 files), `configs` (64), `rust` (10), `.github` (10), root packaging files |
| Counted or listed only | `tests` (887 `.py`, 243,587 lines), `docs` (file names), `data/`, `models/` |
| Not read | `docs/product-completion`, `docs/codex-config` (excluded by the project rules) |
| Method | Agents read one code slice each and wrote the cards; the coordinator re-checked formulas, constants and counts against the code. Unread parts are marked "not verified" or listed in the Appendix. When docs and code differ, the code is described. |
| Validity | Pinned commit only. Line ranges (`L123-145`) drift with later commits; names stay stable. |

## How to use this file
1. Read "Application summary" and "End-to-end pipeline" (Part A: the two sections right after this header) for the overall picture and the order of stages.
2. To find a calculation, search its ID or name in Part B. A card has: heading = formula name; first line = `file:function Lstart-end`; then the formula or code summary, parameters (with their config source), edge cases and `Feeds`.
3. To find a file, use Part C: one line per source file with size, role, public API and the cards that describe it.
4. Part D holds configuration files (key parameters), interfaces (UI routes, 83 MCP tools, ChatGPT bridge, scripts), stores and schemas, stack and packaging, tests and CI.
5. The Appendix lists code-versus-doc discrepancies and the parts of the code this index covers only by a module line.

## Conventions
- Paths are relative to `src/etf_cockpit/` unless they start with `scripts/`, `configs/`, `rust/`, `tests/`, `.github/` or `docs/`. `[ID]` is a cross-reference to a card. `L12-34` is a line range at the pinned commit.
- Feature returns are natural-log returns; cards state where simple returns are used. Annualisation uses 252 sessions a year unless a card says otherwise. Base currency is EUR. `bp` or `bps` = 1/10,000.
- "unavailable", "quarantined" and "blocked" are states with a stated reason. The app never fills a missing input with zero or a default number.
- Module line format: `- <path> [<line count>] role; API: <main names>; EQ: <card IDs>`. `EQ: -` means no deterministic calculation.

## ID legend (460 cards: 439 headed cards and 12 Rust kernel items in Part B, 9 interface cards in Part D)
| Prefix | Cards | Topic |
|---|---|---|
| FEA | 01-18; 19-39 | price features and the feature table; ETF evidence, regime, crowding, macro, overlap, panels, Forecast Lab |
| RST | 01-12 | Rust kernels (rolling windows, cost lookup, digests) |
| SIG | 01-40 | score scale, components, canonical score v3, labels, ranking, risk gates, actions, friction, strategies |
| DAT | 01-14; 20-57; 60-74 | price and FX validation and adjustment; calendars, storage, point-in-time, identity, quality, backup, alerts; curves, macro, sources, news, reference imports |
| CORE | 01-04 | config assembly, universe boundary, authority invariants, atomic publication |
| PAR | 01-04 | document parsers (KID, SFDR, ETF reports, SEC and ESEF facts) |
| STK | 01-03, 05-14, 16-39 | stock fundamentals, valuation models, cost of capital, SEC data, S&P 500 and STOXX 600 history |
| FND | 01-05 | fund holdings and disclosures |
| MOD | 01-23 | baseline and optional forecast models, calibration, promotion, drift |
| ANA | 01-26; 40-72 | stock analysis, peers, sector adapters, screener; bonds, funds, ETF look-through, tax, macro scenarios, candles |
| ANA-SB | 01-13 | Sparebank equity-certificate suite |
| DEC | 01-23 | decision architecture v1 (peer z-scores, gates, opportunity rank, rank validation, cutover) |
| PRT | 01-34; 40-64 | optimiser, expected returns, risk, costs, rebalancing; ledger, performance, paper trading, paper bots, proposals |
| BKT / TRD / VAL / GOV / OPS | 16 / 9 / 11 / 9 / 3 | backtest; pre-trade controls and order lifecycle; validation protocol and tuning; governance and release; recovery and plugins |
| APP | 01-18 | application services and workflows |
| IFC | 01-09 | UI workspaces, MCP tools, ChatGPT bridge, scripts, entry points |
Unused numbers (no card): STK-04 (merged into STK-03), STK-15, ANA-27..39, ANA-73..79, PRT-35..39.

## Glossary
- **Point in time (PIT)**: a value may be used only if it was available at the decision time. A new price bar gets `available_at = min(session 23:59:59 UTC, retrieved_at)`; a restated bar gets a later `available_at` [DAT-25]. Selection rule: `available_at <= t`, highest known revision, then validity `valid_from <= t < valid_to` [DAT-29].
- **known_at / available_at / effective_at**: when the app learned a value, when it could first be used, and when the fact takes effect (the valid-time interval it describes). **as_of**: the date a view is computed for. **decision_time**: the cut-off instant of a run; for a dated run it is the as-of date 23:59:59 UTC [APP-03, APP-08].
- **Fail closed**: a missing or invalid input yields `unavailable` or `blocked` with a reason, never a default.
- **Source authority rank**: official 100, issuer 85, vendor 55, community 25, manual 20, model 0. Only official and issuer may back a canonical value [DAT-67].
- **raw and score_10**: a component raw value lies in [-1, 1]; `score_10 = round((raw + 1) x 5, 1)` [SIG-01]. Label bands: >= 8.0 strong evidence, >= 6.5 positive evidence, >= 5.0 watchlist, >= 4.0 hold context, else weak evidence.
- **E, Q, R**: evidence score, evidence quality and risk/friction score; together they give the final label [SIG-23]. **Domains** of canonical v3: attractiveness, expected return, risk and implementation [SIG-08].
- **Research state, advisory action**: labels such as `add_candidate`, `hold_review`, `no_trade`, `manual_review`. They are research states, never orders [CORE-03, SIG-31].
- **Shadow**: runs beside the live result and changes nothing [APP-03, DEC-22]. **Champion, challenger, cutover**: rank-validation terms for the live ranker, a candidate ranker and the switch decision [DEC-18..20].
- **Paper**: simulated accounts, orders and fills only. `execution_allowed=false` always. **Bots**: rule-based paper accounts with cadence and caps [PRT-51..57]. **Session**: a trading day of the benchmark calendar (VWCE) [APP-07].
- **Quarantine**: invalid rows are kept out of the store and recorded with a reason [DAT-02].
- **EC**: Sparebank equity certificate [ANA-SB-01..13].
- **Hard rules**: `execution_allowed=false`; models forecast and deterministic rules decide; risk and data-quality gates override forecasts; adjusted corporate-action-aware total returns; point-in-time, no look-ahead; optional models disabled-safe with deterministic baselines; append-only stores with SHA-256.

## Further reading (in the repository)
`README.md`, `AGENTS.md`, `docs/README.md`, `docs/reference/methodology-index.md`, `docs/reference/data-dictionary.md`, `docs/architecture/SDD.md`, `docs/architecture/TRACEABILITY.md`, `docs/architecture/canonical-score-engine-v3.md`, `docs/architecture/decision-architecture-v1.md`, `docs/user/WORKSPACES.md`, `docs/development/DEVELOPER_GUIDE.md`, `docs/development/CONTROL_PLANE.md`, `docs/operations/OPERATOR_RUNBOOK.md`.


## Application summary

**What it is**: ETF AI Cockpit v1.1.0b1 is a private, local-first Windows investment-research and decision-support app for one owner. It ingests market, fund, stock and macro data, validates it point-in-time, computes features, forecasts, scores and decision evidence, proposes portfolio actions and runs paper trading and backtests. It never trades: every result object carries `execution_allowed=false`.

**Stack**: Python >= 3.11; Flet UI served on `127.0.0.1:8550` (web view, also packaged as a PyInstaller exe); pandas, numpy, pyarrow, duckdb, pydantic, SQLite, scipy, scikit-learn; Rust kernels (PyO3 crate `etf_kernels`) for hot numeric paths; optional TimesFM 2.5/3, Toto 2.0, Chronos-2 (shadow), LightGBM, skfolio, arch; MCP server and ChatGPT audit bridge for AI access.

**Hard rules** (hold in every module; `AGENTS.md`):
1. `execution_allowed=false` always. No live orders, no broker or provider writes, no silent uploads.
2. Models forecast; deterministic rules decide; risk gates and data-quality gates override forecasts, models and UI actions.
3. Returns are adjusted, corporate-action-aware total returns [DAT-05]; raw close is kept beside them.
4. Point-in-time: each observation has `known_at` / `available_at`; reads select "as of" a decision time; no look-ahead, no survivorship leakage [DAT-09, DAT-10].
5. No zero-fill: missing or conflicting data becomes `unavailable`, `quarantined` or `blocked` with a reason code.
6. Optional model packages and weights are disabled-safe; deterministic baselines always run [MOD-01, MOD-12].
7. Stores are append-only with SHA-256 checksums and version strings; one canonical code path per financial calculation (UI never recalculates).

**Layer map** (`src/etf_cockpit/`, 614 `.py` files, 301,573 lines):
| package | files | lines | role | IDs |
|---|---|---|---|---|
| data | 116 | 74,608 | providers, validation, PIT stores, identity, FX, stock/fund/SEC data | DAT, STK, FND |
| application | 116 | 49,334 | services that orchestrate data, scores, portfolio, jobs | APP |
| app | 113 | 44,715 | Flet UI: pages, components, selectors, assets | IFC |
| analysis | 49 | 32,369 | stock, fund, fixed-income, ETF analytics; decision architecture v1; Sparebank suite | ANA, ANA-SB, DEC |
| portfolio | 46 | 31,439 | optimiser, risk, costs, ledger, valuation, paper bots, proposals | PRT |
| core | 34 | 11,567 | settings models, paths, types, atomic I/O, navigation | CORE |
| signals | 12 | 9,690 | score engine v3, gates, actions, signal pipeline | SIG |
| features | 20 | 9,035 | price features, ETF economics, regime, panel, forecast lab | FEA |
| models | 20 | 7,087 | baseline and optional forecast models, calibration, promotion | MOD |
| mcp | 24 | 5,176 | MCP server and tools | IFC |
| trading | 9 | 5,020 | pre-trade controls, order lifecycle, cash reservation, TCA, canary, read-only broker reconciliation (paper only) | TRD |
| backtest | 5 | 4,735 | backtest engine, event-level replay, metrics, benchmarks | BKT |
| governance | 10 | 4,635 | authority matrix, product scope, static no-execution checks, release certification, supply-chain intake | GOV |
| parsers | 9 | 3,728 | deterministic extraction: ESEF/iXBRL, ETF reports, index methodology, PRIIPs KID, SEC facts and submissions, SFDR | PAR |
| validation | 6 | 2,676 | walk-forward, purge/embargo, trial evidence, mean inference, bounded tuning | VAL |
| audit | 3 | 1,770 | local LLM audit commentary, immutable thesis diary | GOV |
| chatgpt_bridge | 7 | 1,745 | manual ChatGPT audit export pack and audit import | IFC |
| operations | 4 | 899 | operational event store, write transactions, crash recovery | OPS |
| plugins | 5 | 746 | allow-listed local plugin contracts, registry, Sparebank adapter | OPS |
| security | 3 | 584 | credential vault, security policy, bounded input and URL checks | GOV |
| resources | 1 (+JSON) | 1 | packaged benchmark-reference registry | - |
| root | 2 | 14 | `__init__.py`, `main.py` | IFC |
Outside `src`: `configs/` (64 files), `scripts/` (101 `.py`, 108 files), `rust/etf_kernels/` (10 files), `tests/` (887 `.py`, 243,587 lines), `docs/`, `.github/workflows/`.

**One-pass dataflow** (details in the Pipeline section):
```
providers / imports / manual notes
  -> validate + stamp known_at   [DAT-01..04, DAT-08]           (block / warning / quarantine, never fill)
  -> total-return adjustment, FX  [DAT-05..12]                  adjusted_close, EUR basis
  -> features per instrument      [FEA-01..18, RST-01..12]      returns, momentum, vol, drawdown, liquidity, trend
  -> forecasts                    [MOD-01 baseline; optional TimesFM/Toto if promoted MOD-12]
       -> calibration [MOD-06..09], distributions [MOD-02..05, MOD-11]
  -> score engine v3              [SIG-01..27]                  separated domains, evidence quality, risk/friction
  -> decision architecture v1     [DEC]                         peer-relative domains, gates, opportunity ranks
  -> signal pipeline + gates      [SIG-28..37]                  action, edge-to-cost, friction gate
  -> portfolio                    [PRT]                         expected returns, optimiser, risk, costs, rebalance proposals
  -> paper trading, bots, backtest, validation  [PRT, BKT, VAL, GOV]   evidence for promotion; still non-executing
  -> UI (9 workspaces), MCP tools, ChatGPT bridge  [IFC]
```

**Defaults that shape results** (`core/config.py` and YAML; see CORE and config sections for the full list):
- Portfolio limits: max single ETF 0.35, sector 0.35, region 0.70, theme 0.25; max monthly turnover 0.25; max trade fraction 0.15; min trade EUR 100; max expected 60-day drawdown 0.12; min edge-to-cost ratio 2.5; cash minimum 0.02.
- Signal limits: min confidence to buy 0.60, to trim 0.55; default action `no_trade`; two-week confirmation required; no-trade band [-0.30, 0.50]; add 0.50, strong add 0.75, trim -0.30, sell -0.75.
- Cost model `execution-cost-v1`: commission 1.0 EUR, spread 8.0 bps, slippage 5.0 bps, FX conversion 0.0, min edge multiplier 2.5, impact coefficient 25.0 bps, max participation 0.10, uncertainty multiplier 1.25, open-gap warning 0.02.
- Targets: base currency EUR, cash target 0.05, soft band 0.03, hard band 0.06.
- Data tiers (price and FX age in weekdays): <= 3 ok, <= 10 warning, > 10 block [DAT-04]; minimum history 252 sessions [DAT-01].
- Forecast models (`configs/model_settings.yaml`): horizons 5, 20, 60, 120, 180 trading days; baseline enabled; TimesFM 2.5 (`google/timesfm-2.5-200m-transformers`) and Toto 2.0 1B (`Datadog/Toto-2.0-1B`) `enabled: true, mode: live`, local files only, remote download off; Chronos-2 `enabled: false` (shadow-only); LightGBM `enabled: false`; `ensemble.allow_dynamic_weights: false`. An optional model counts in scores only after >= 100 matured forecasts over >= 5 origins beat the baseline on the 60-day evidence horizon [MOD-12].

**UI**: 9 workspaces (Home, Research, Compare, Map, Universe, Portfolio, Lab, Changes, Help) and 43 feature entries (`feature_id`) in `configs/feature_registry.yaml`; `UISettings` defaults: dark theme, window 1400x900 (minimum 1100x720), default page `/`, default instrument VWCE.


## End-to-end pipeline

Read this section first to find where a calculation sits. Bracketed IDs point to the equation cards in Part B; `module:function` names are the stable code keys. Every stage keeps `execution_allowed=false`, writes under the writer guard [APP-10], and turns missing data into `unavailable` / `quarantined` / `blocked` with a reason, never a zero.

### Triggers
- Scheduled jobs: `scripts/scheduled_refresh.ps1 -Job Daily|Weekly|Fill`. Daily = `application/daily_paper.py:run_daily_paper`; Fill = `application/morning_fill.py:run_morning_fill`; Weekly = `scripts/refresh_stock_fundamentals.py` then `scripts/refresh_macro.py` [APP-09].
- UI buttons, MCP tools and the headless session: `HeadlessSession.refresh` (prices, then snapshot, then publish) and `.rescore` (candidate analysis, then snapshot, then publish) under one cross-process lock `data/.headless-writer.lock`, no waiting (busy = `HeadlessWriterBusyError`) [APP-10].
- Interfaces (workspaces, MCP tools, ChatGPT bridge, scripts): Part D, section "Interfaces" [IFC-01..09].

### Stage map
| # | Stage | Entry point | Reads | Writes / output | Cards |
|---|---|---|---|---|---|
| 1 | Price and FX refresh, validate, quarantine, commit | `application/data_service.py:DataService.refresh_yfinance_data`; full universe: `application/universe_fetch.py:fetch_full_universe` | provider chain (yfinance, `yahoo_rate` 8 requests/s), universe | validated price and FX stores; blocked batch to `data/staging/prices_<date>.parquet` | APP-05, APP-14, DAT-01, DAT-02, DAT-08, DAT-27 |
| 2 | Local file import, rollback | `DataService.import_local_file`, `rollback_latest_price_import` | user files | validated stores (only with `commit=True`) | APP-06 |
| 3 | Features | `application/feature_service.py:FeatureService.compute_features` | validated prices, FX known by decision time | feature table with cache binding | APP-02, FEA-01..18, RST-01..12 |
| 4 | Forecasts | `application/forecast_service.py:ForecastService.run_forecasts` | prices, model weights | `forecast_results_*.csv` + bound `.meta.json` | APP-12, MOD-01..23 |
| 5 | Signals and snapshot | `application/snapshot_builder.py:_build_snapshot` > `application/signal_service.py:generate_signals` > `signals/signal_pipeline.py:generate_signals` | prices, holdings, features, forecasts, data report | `SignalResult` rows, `signal_log.jsonl` | APP-01, APP-03, SIG-34 |
| 6 | Decision shadow | `signal_service._run_decision_shadow_guard` > `analysis/decision/shadow_run.py:run_decision_shadow` | scores, ETF evidence, peer observations | `LOG_DIR/decision_opportunity_<run_id>.json`; failures to `decision_opportunity_shadow_failures.jsonl` | APP-03, APP-04, DEC-22 |
| 7 | Score history (backfill and nightly forward) | `application/score_backfill.py:backfill_score_history` > `score_as_of` | prices as of each session, membership, FX | score-history runs (`forward_nightly` rows never rewritten) | APP-07, APP-08, SIG-01..27 |
| 8 | Scoreboard publication | `application/scoreboard_publication.py:publish_scoreboard` | snapshot, calibration table | `data/derived/scoreboard.parquet` + binding record | APP-11, MOD-07 |
| 9 | Backtest | `application/backtest_service.py:BacktestService.run_backtest` > `backtest/engine.py:run_backtest` | prices as of date, signal logic | `backtest_results.csv`, `equity_curves.csv`, `trade_log.csv` + metadata | APP-13, BKT-01..16 |
| 10 | Portfolio sandbox, proposals | `application/portfolio_sandbox.py:analyse_portfolio_candidate`; `application/paper_manual_order.py:preview_manual_paper_order` | holdings, targets, snapshot | candidate analysis, draft proposal (`proposal_allowed=false`) | APP-15, APP-16, PRT-01..34, PRT-58, PRT-62 |
| 11 | Paper trading and bots (nightly) | `run_daily_paper` > `run_paper_bots` > `run_paper_bot_execution` | latest score session, readiness gate, price book | append-only paper ledger, bot decisions, fills | APP-09, PRT-47..57, PRT-63, PRT-64 |
| 12 | Rank validation | `application/rank_validation_service.py:build_rank_validation_report` | score history, forward returns, costs | rank-validation report, promotion record | APP-17, DEC-16..19, DEC-23 |
| 13 | Review export and audit import | `ChatGPTBridge.export_review_pack`, `import_audit_json` | snapshot, scores | review pack archive; imported audit (advisory only) | APP-10, IFC-06, IFC-07 |

### Calculation chain of one instrument (price to action to paper fill)
1. **Data gate**: `validate_prices` returns issues with a severity. Block: `stale_data` (> 10 weekdays; score sessions use 5), `insufficient_history` (< 252 rows), `invalid_ohlc`, `missing_adjusted_close`, `mixed_currency`, `negative_volume`. Warning: `stale_data_warning` (> 3 weekdays), `missing_trading_days`, `return_outlier`, `zero_volume` [DAT-01, DAT-04, APP-08].
2. **Returns basis**: total-return adjustment and EUR translation from point-in-time FX [DAT-05..12, FEA-17]; ETF economics and structure evidence [FEA-19..39].
3. **Features**: log returns, momentum, volatility, drawdown, trend, liquidity, robust z-scores [FEA-01..18].
4. **Forecast**: deterministic baseline `momentum_shrunk_v1` [MOD-01]; optional TimesFM and Toto count only after promotion against the baseline [MOD-12, MOD-20, MOD-21]; quantile completion, coverage widening, net-of-cost distribution, ensemble mixture [MOD-02..05, MOD-11]; conformal calibration and scoring rules [MOD-06..09].
5. **Score components**: cross-sectional component scores (data quality, freshness, liquidity cost, ETF product quality and exposure, stock fundamentals, forecast score) [SIG-04, SIG-13..20, MOD-10].
6. **Canonical score v3** with separated domains (attractiveness, expected return, risk and implementation) and evidence confidence [SIG-08, SIG-09, SIG-12]. The evidence score, evidence quality and risk/friction score give the label [SIG-03, SIG-21..23, SIG-01].
7. **Decision architecture v1** (runs as shadow beside the live score): peer-relative domain scores, critical-evidence gates, opportunity rank, absolute-merit state [DEC-01..15, DEC-22, APP-04].
8. **Action**: expected edge and edge-to-cost [SIG-32, SIG-33]; preliminary action from score, confidence, weights and drift [SIG-29, SIG-30]; risk gates [SIG-28]; gate result and wording [SIG-31]; friction gate [SIG-35..37]; sizing with `max_trade_fraction_of_portfolio 0.15` [SIG-34, PRT-15].
9. **Portfolio**: expected returns and Black-Litterman prior [PRT-08], covariance [PRT-09, PRT-10], optimiser methods [PRT-01..07], costs [PRT-12..14], factor and stress risk [PRT-18..22], after-trade constraints [PRT-23], rebalance report [PRT-17].
10. **Proposal and authority**: proposal decision policy [PRT-58], authority gate ladder and capability resolution [GOV-01, GOV-03], pre-trade controls for paper orders [TRD-01].
11. **Paper execution** (simulation only): fill at the open of the first benchmark-calendar session after the decision, price = open x (1 +/- adverse_bps/1e4), flat commission, append-only ledger [PRT-47, PRT-48, PRT-55]; bot weights and cadence [PRT-51..53]; readiness launch gate [PRT-56].
12. **Evidence back to the models**: paper outcomes and net returns [PRT-63], drift and net-of-cost monitoring [MOD-16, MOD-17], calibration tables [MOD-07], performance reports [PRT-57], rank validation and promotion [DEC-16..19].

### Override order (what wins)
1. `execution_allowed=false` is constant; no stage can place an order.
2. Data-quality `block` issues stop scores and signals for the affected instrument [DAT-01, SIG-23, SIG-28].
3. A risk or uncertainty block turns an action into `manual_review` or `no_trade` [SIG-28, SIG-31, MOD-14].
4. Authority gate ladder, policy-set invariants and the static execution-boundary scan cap what a result may claim [GOV-01, GOV-02, GOV-06].
5. Optional models count only after promotion [MOD-12]; risk and data-quality gates override forecasts, models and UI actions (AGENTS.md rule).
6. Paper bots and replays start only when every decision date passes the data-readiness gate [PRT-56]. Historical replay output is labelled "conditional historical simulation", never forward evidence [PRT-52].


# Part B — Equations and deterministic steps

Every calculation or rule that changes a number, label, gate or action, in pipeline order: features, signals and scores, data, models, analysis, decision, portfolio, engine, application.


## Features: core price features (returns, momentum, volatility, drawdown, liquidity, trend) (FEA)

Source package `src/etf_cockpit/features/`; table builder `feature_pipeline.py:compute_features`. All prices are **adjusted close on EUR basis** (FEA-17); every window is inside one instrument (rows sorted by `(etf_id, date)`, `offsets` = group bounds). Missing/invalid input gives NaN (never 0, never neutral). Constant `TRADING_DAYS_PER_YEAR = 252` (`core/constants.py`). Heavy rolling work runs in the Rust kernels (section 5.R).

### FEA-01 Price cleaning
`features/returns.py:_positive_finite_prices` L9-21. bool -> NaN; non-numeric -> NaN; non-finite or P <= 0 -> NaN.

### FEA-02 Safe log ratio
`returns.py:_safe_log_ratio` L24-33 and scalar `log_price_ratio` L36-40. ln(cur/prev); if ratio is non-finite or <= 0 (float overflow) use ln(cur) - ln(prev). NaN if either price NaN.

### FEA-03 Daily log return
`returns.py:daily_log_returns` L43-45. r_t = ln(P_t / P_{t-1}).

### FEA-04 Horizon log return
`returns.py:horizon_log_returns` L48-53. R_{t,h} = ln(P_t / P_{t-h}); h must be a positive int (bool rejected) else ValueError. Horizons used: 5, 20, 60, 120, 180 (and 252 for FEA-06).

### FEA-05 Excess return
`returns.py:excess_return` L56-65. e_t = r_asset,t - r_bench,t on the inner-joined index where both are finite; NaN elsewhere; duplicate index labels -> ValueError.

### FEA-06 Momentum with skip
`features/momentum.py:momentum` L9-19. M(h, s)_t = ln(P_{t-s} / P_{t-h}) = `horizon_log_returns(P, h-s).shift(s)`; requires 0 <= s < h (never reads a future price). Live columns `momentum_20d/60d/120d/180d` are plain horizon log returns; `momentum_252d_skip_20d` = M(252, 20) is a challenger only (no live score weight, B-04/#811).

### FEA-07 Weighted momentum (fixed blend)
`momentum.py:weighted_momentum` L22-34.
```
WM = 0.15*m20 + 0.35*m60 + 0.35*m120 + 0.15*m180
WM_volscaled = WM / vol_60d_ann   (vol finite and > 0, else NaN)   # column weighted_momentum_vol_scaled, research only
```

### FEA-08 Realised volatility (annualised)
`features/volatility.py:realised_volatility` L10-16 (kernel `rolling_std`, RST-03). sigma_ann,t = std_{ddof=1}(r_{t-w+1..t}) * sqrt(252), min_periods = w. Windows 20/60/120 -> `vol_20d_ann`, `vol_60d_ann`, `vol_120d_ann`.

### FEA-09 EWMA volatility
`volatility.py:ewma_volatility` L19-29 (kernel `ewm_mean`, RST-04). Variance recursion on squared log returns (mean not subtracted): v_t = lambda*v_{t-1} + (1-lambda)*r_t^2, pandas `ewm(alpha=1-lambda, adjust=False, ignore_na=True)`, lambda = 0.97 (alpha 0.03); sigma_ann = sqrt(252 * v_t), masked NaN where r_t NaN. Column `ewma_vol_ann`. alpha outside (0,1] -> ValueError.

### FEA-10 Drawdown
`features/drawdown.py:drawdown` L8-14. DD_t = P_t / max_{s<=t} P_s - 1 (running peak over whole history of the instrument; P <= 0 -> NaN). Column `drawdown_current` (<= 0). After the first missing FX session the peak is unknown, so `attach_eur_basis` blanks it from that date on (FEA-17).

### FEA-11 Rolling max drawdown
`drawdown.py:rolling_max_drawdown` L17-27 (kernel `rolling_max_drawdown`, RST-01). For each full window of w prices: min_i ( P_i / max_{j<=i in window} P_j - 1 ). Peak is inside the window only. NaN if window not full or any NaN in it. Columns `drawdown_60d_max`, `drawdown_120d_max`.

### FEA-12 Traded turnover
`features/liquidity.py:traded_turnover` L8-24. Turnover = P_close(unadjusted traded close, EUR-converted) * Volume. Invalid (non-finite, P <= 0, V < 0, product overflow, bool) -> NaN; V = 0 with valid P is a real 0 (no-trade day).

### FEA-13 Liquidity score
`liquidity.py:liquidity_score` L27-49 (kernel `rolling_median`, RST-05).
```
z = ln(1+turnover_t) - ln(1+median_60(turnover; min_periods=20))
liquidity_score = clip(z, -3, 3) / 3          # in [-1, 1]
```
No traded price supplied -> all NaN (share volume alone is never used).

### FEA-14 Simple moving average and trend
`features/trend.py:simple_moving_average` L8-13 (kernel `rolling_mean`, RST-02), windows 50/100/200 (`sma_50/100/200`). In `compute_features` L280-282: `trend_100 = 1[P > SMA100]`, `trend_200 = 1[P > SMA200]` (NaN when SMA NaN), `trend_slope = SMA100/SMA200 - 1`.

### FEA-15 Robust z-score (the cross-sectional normaliser)
`feature_pipeline.py:robust_zscore` L39-56; per group `robust_zscore_by_group` L59-70 (group e.g. asset class; a row depends only on its own group).
```
z = clip( (x - median(x)) / (1.4826 * MAD(x)), -3, 3 )
if MAD == 0 or not finite: denominator = 1.2533 * mean|x - median|   (sqrt(pi/2) scale)
if still 0 / not finite (constant series): all NaN (unavailable, not neutral)
```
Non-finite inputs are treated as unavailable and never distort the scale.

### FEA-16 Relative strength
`feature_pipeline.py:_relative_strength` L316-334, `_benchmark_as_of` L337-347. RS_h = R_own,h - ln(B_end / B_start): the benchmark is read **as-of** (forward-fill, tolerance `BENCHMARK_AS_OF_MAX_GAP_DAYS = 5` calendar days, never a later close) at the same start/end dates as the instrument's own h-session window. h in {60, 120} -> `relative_strength_60d/120d`. Benchmark vs itself -> NaN; no benchmark -> NaN (never the own return relabelled). Fallback anchor when no canonical benchmark is bound: `RELATIVE_STRENGTH_FALLBACK_ANCHOR = "VWCE"` (accumulating FTSE All-World).

### FEA-17 EUR basis (currency translation)
`feature_pipeline.py:eur_basis_prices` L141-222, `fx_basis_binding` L115-138, `attach_eur_basis` L225-237; FX source `data/fx_data.py` (`eur_rate_book`, `EurRateSeries`, `major_currency`).
```
adjusted_close_EUR = adjusted_close_local * FX_{ccy->EUR}(same session)   # also `close` for turnover
```
A session without a usable, point-in-time (`known_by`), non-stale, unambiguous rate keeps a NaN EUR price; rate is never defaulted to 1 and the local price is never substituted. Conflicting quote currencies (rows vs configured) or unknown currency -> instrument marked `fx_unavailable`. `fx_snapshot_checksum` = `not_required` if all EUR, else hash of the known FX rows over the price window (feeds feature run hash and cache key). Local series kept in `adjusted_close_local`/`close_local`; `last_price` is display-only (listing currency).

### FEA-18 Feature table (output contract)
`feature_pipeline.py:compute_features` L240-308, `latest_features` L350-357. `FEATURE_ALGORITHM_VERSION = "features-4"` (cache key; bump on any formula change). Duplicates `(etf_id,date)` keep last. Output columns: `return_1d_log, return_5d_log, return_20d_log, return_60d_log, momentum_20d/60d/120d/180d, momentum_252d_skip_20d, sma_50/100/200, trend_100, trend_200, trend_slope, vol_20d_ann, vol_60d_ann, vol_120d_ann, ewma_vol_ann, drawdown_current, drawdown_60d_max, drawdown_120d_max, liquidity_score, last_price, weighted_momentum_vol_scaled, relative_strength_60d, relative_strength_120d`. Every shifted value is masked unless `position >= horizon` inside its own instrument. `latest_features(as_of)` = last row per `etf_id` with date <= as_of. Feature definitions/versions: `configs/feature_registry.yaml`.

## Compiled kernels (RST) (Rust, crate `rust/etf_kernels`, PyO3 abi3; Python import `etf_kernels`)
One production path per calculation; the numpy/pandas form lives only in tests as bit-exact oracle (pandas 2.3 semantics). Per-instrument kernels take a frame sorted by `(id, date)` plus group `offsets` (group g = rows `[offsets[g], offsets[g+1])`, validated to rise from 0 to n). Registration: `rust/etf_kernels/src/lib.rs` L317-332. `core/code_digest.py:code_digest` hashes the compiled kernels + static import closure of a module (cache keys).

- **RST-01 `rolling_max_drawdown(prices, offsets, window)`** lib.rs L26-49: worst `v/running_window_peak - 1`; NaN until full or if any NaN in window.
- **RST-02 `rolling_mean`** L52-101: pandas `roll_mean` with Kahan add/remove; NaN until `nobs >= w`; all-equal window returns that value; sign guard keeps result inside the sign of inputs.
- **RST-03 `rolling_std`** L104-150: pandas `roll_var` (Welford + Kahan), ddof=1, `sqrt`; NaN until `nobs >= w` and `nobs > 1`; all-equal window = 0; negative variance clamped to 0. inf inputs treated as NaN.
- **RST-04 `ewm_mean(values, offsets, alpha)`** L154-181: pandas `ewm(adjust=False, ignore_na=True)` mean: on each observation `old_wt *= (1-alpha)`; `weighted = (old_wt*weighted + alpha*x)/(old_wt+alpha)`; `old_wt = 1`. alpha must satisfy 0 < alpha <= 1.
- **RST-05 `rolling_median(values, offsets, window, min_periods)`** L184-197: median of non-NaN values; NaN if fewer than `min_periods`.
- **RST-06 `nancorr(matrix, min_periods, threads)`** L267-315: pairwise-complete Pearson (Welford, pandas `nancorr` op order), parallel via rayon; `r = cov/sqrt(ssx*ssy)` clamped to [-1,1]; < `min_periods` pairs or zero divisor -> NaN; symmetric output.
- **RST-07 `momentum_risk_at_cutoffs`** `src/momentum.rs`: point-in-time row choice per cut-off for rank validation. Rows known at a cut-off are a prefix when days strictly rise and knowledge stamps never fall. Status codes OK=0, ABSENT=1 (no known row), NOT_PREFIX=2 (revision/later-stamped row; caller uses slow path), INVALID=3 (close not > 0), SHORT=4 (< `needed` rows), STALE=5 (last day > `max_stale_days` before cut-off). Output `entry_row`, `status`.
- **RST-08 `as_traded_month_end_series`** `src/as_traded.rs`: restores split-adjusted closes to traded units: `as_traded_close(r) = close_r * prod(split_e for later non-zero splits e in (r, end))`, checks in order: unevidenced row (no corporate-action evidence at/after), close not finite or <= 0, any invalid split (non-finite or negative), restored value not finite or <= 0. Status OK=0, UNEVIDENCED=1, BAD_CLOSE=2, SPLIT_INVALID=3, RESTORED_BAD=4, ABSENT=5. Also builds the month-end series (last non-NaN bar of each month before the decision month, kept if status OK).
- **RST-09 `pit_cost_lookup(known, cost, offsets, q_group, q_cut)`** `src/pit.rs`: round-trip cost known by the cut-off; exactly one row at the latest stamp gives its cost, else NaN (also for no known row or invalid cost).
- **RST-10 `latest_known_per_cutoff`** `src/pit.rs`: per (group, cut-off) the block of rows with greatest `(eff, known)` where `eff <= cut_day` and `known <= cut_stamp`; returns first/last sorted row (-1 none).
- **RST-11 `trailing_price_ratios(key, day, id, known, close, keep, cut_day, cut_stamp, end, window)`** `src/returns.rs`: PIT closes per calendar key (latest `known` wins; two different closes at the same stamp -> NaN; NaN close = withdrawal), ratio a/b of consecutive keys, non-finite or <= 0 -> NaN, all-NaN rows dropped, last `window` rows. Feeds factor-risk return matrix (`portfolio/factor_risk.py`); the log stays in numpy.
- **RST-12 `csv_rows(cols, sep)`** `src/digest.rs`: CSV body bytes identical to pandas `astype(str)` for `provenance.sha256_dataframe` (float = Python `repr`, shortest round-trip digits, fixed notation for exponents -4..16). Speeds content hashing only.


## Features and ETF evidence: economics, structure, cash comparison, regime, crowding, macro, overlap, panel, forecast lab (FEA)

Code in `src/etf_cockpit/features/`, `data/etf_economics.py`, `data/etf_structure.py`. Core price features are FEA-01..18. Every report is local, point-in-time (`known_at <= decision time`), `execution_allowed=false`, and reports `unavailable`/`partial` with named missing evidence; nothing is zero-filled.

### FEA-19 ETF tracking difference and tracking error
`data/etf_economics.py:calculate_etf_economics` L1460-1707 (`etf-economics-analysis-v2`); `EtfEconomicsStore` L316.
```
TD = (I_f,end/I_f,0 - 1) - (I_b,end/I_b,0 - 1) ; TE = std_ddof1(pct_change(I_f) - pct_change(I_b)) * sqrt(252) ; 10 dp
I = fund / benchmark total-return index, inner-joined on date, last N+1 rows, N = horizon_days = 252
```
Records: per (scope, share class) max (as_of, known_at) <= cutoff; the file loads only if its sha256 equals the `.import.json` manifest or a trusted sha. Edge: dates must equal expected sessions (`session_calendar`; None = weekdays, so a holiday fails) else `business_daily_coverage`. Any missing item (fund_economics, benchmark_identity, currency_match, total_return_convention, fund/benchmark_total_return, share_class_identity_mismatch, share_class_closed, fund_economics_provenance, aum_stale, closure_policy, closure_proxy) leaves TD/TE None; benchmark/currency overrides must equal canonical. status available | partial (fund present) | unavailable. TER/OCF are disclosure-reported (`percent`/100), never computed; AUM stale if `as_of - fund.as_of > aum_max_age_days`.
Feeds: `analysis/decision/etf.py`, `application/etf_economics_view.py`.

### FEA-20 Total-return evidence gate
`data/etf_economics.py:TotalReturnEvidence` L546, `_TrustedTotalReturnBinding.verify` L490, `_series_frame` L1194-1279.
Built only by `from_adjustment_result` from a canonical `data/market_adjustments` AdjustmentResult (available, corporate actions selected and observed, coverage from the append-only store, `known_at >= as_of`); `from_local_frame` always raises, so `load_total_return_evidence` returns None. Conventions: reinvest_on_ex_date, cash_on_payable_date, price_plus_reinvested_income, split_adjusted; fund and benchmark must match. Frame sha256 re-checked at consumption. Series: `total_return_index` finite > 0; unique increasing weekday dates; row `known_at >= date`; per date latest `known_at <= cutoff`; conflicting same-stamp rows or a corporate action known after the cutoff = error -> unavailable.

### FEA-21 Closure risk proxy
`data/etf_economics.py:_closure_proxy` L1307-1369, `ClosureProxyPolicy` L359.
```
aum = clip(1 - AUM/aum_threshold, 0, 1) ; flows = clip(-flows/flow_threshold, 0, 1) (flow period must equal policy)
age = clip(1 - age_years/young_age_years, 0, 1), age_years = days(as_of - inception)/365.25 ; score = mean(available factors), 8 dp
```
No code defaults: thresholds, `flow_period_days`, `aum_max_age_days` (default = flow_period_days), `base_currency`, sha256 source, `effective_from/until`, `known_at` come from a local policy file (JSON or 1-row CSV, trusted sha). `available` only with 3/3 factors (uncertainty low; 2/3 medium; else high). Stale AUM, policy not effective/known at as_of, currency or unit mismatch, inception missing or after as_of -> `unavailable`. Labelled proxy, not a probability.

### FEA-22 ETF liquidity, capacity and execution cost
`features/etf_economics.py:calculate_etf_liquidity` L447-633 (`etf-economics-v1`); cost via `portfolio/costs:estimate_execution_cost`.
```
turnover = close*volume*fx_rate_to_eur (PIT FX snapshot; 1.0 if EUR; unavailable otherwise, never defaulted)
turnover_20d = median(last 20), turnover_60d = median(last 60) ; capacity_turnover = turnover_20d if > 0
spread_proxy_bps = median((high-low)/close, last 60)*1e4 ; gap_risk_p95_bps = q95(|open_t/close_{t-1}-1|)*1e4
exchange_capacity_eur = capacity_turnover * participation * horizon_days ; participation = clamp(costs.cost_model.max_participation_rate, 0, 1) = 0.10
```
capacity_status: no order -> not_requested/unavailable; no capacity -> blocked_missing_liquidity; order > capacity -> blocked_liquidity_policy; else within_configured_participation. Cost = `estimate_execution_cost(adv=capacity_turnover, volatility = std(last 60 returns), quoted spread else high-low proxy, gap)` at stress 1 and `max(1, stress_multiplier)`. Prices need `date <= as_of`, `known_at <= as_of`; missing volume stays NaN. `available` if >= 20 rows and < 4 missing items, else `partial`.
Feeds: `application/signal_service.py`, `instrument_detail_view.py`.

### FEA-23 Premium/discount and quoted spread
`features/etf_economics.py:_quote_context` L271-391.
`mid = (bid_eur + ask_eur)/2` (ask >= bid); `quoted_spread_bps = (ask-bid)/mid*1e4`; `premium_discount_bps = (mid/nav_eur - 1)*1e4`. Quote = latest row with timestamp and `known_at <= reference` (date-only as_of = 23:59:59). Age > 24 h = stale: bid, ask, NAV, spread and premium dropped. NAV valid only if identity matches and nav time <= quote time <= reference, quote - nav <= 24 h. Untyped bid/ask/NAV count only for EUR quotes (else `quote_currency_not_eur`). Off-hours sessions flagged.

### FEA-24 Structural counterparty and collateral stress
`data/etf_structure.py:calculate_structural_stress` L232-337 (`etf-structure-stress.v1`).
```
unsecured = max(0, E - E*C*(1-h)) ; concentration = E*C*L*h     # Decimal; fraction of NAV
E exposure (fraction_of_nav), C collateral_fraction, h scenario_haircut_fraction, L concentration_limit_fraction; each in [0,1]
```
Edge: each input must be a typed `NumericEvidence` (exact field and unit, usable status, checksum/source bound to registry and reports) and all four from one reviewed revision; no percent or bare-number coercion. Else `unavailable` with `numeric_evidence_not_one_reviewed_revision` | `numeric_evidence_missing_invalid_or_unbound` | `numeric_evidence_not_supplied`.

### FEA-25 ETF structure projection, applicability and evidence-confidence cap
`data/etf_structure.py:project_etf_structure` L343-517, `_applicable_fields` L1295, `_risk_flags` L1262, `structure_confidence_caps` L539-642.
```
fields (9): replication_method, derivatives, counterparties, collateral_terms, lending_policy, lending_revenue_split, domicile, legal_form, concentration_limits
field = resolved (one distinct value among usable candidates; latest by document_date, known_at, source_id, page) | conflict (>1 values) | unknown | unusable
confidence: high 1.0, medium 0.75, partial 0.5, low 0.25, unknown 0.0 or a number in [0,1]
cap = mean over applicable fields of (confidence if resolved else 0.0)
```
Candidates: latest registry document per family, `known_at <= decision`, page > 0. Applicable = base 6 (all but counterparties, collateral_terms, lending_revenue_split) + counterparties, collateral_terms if synthetic/swap/derivative is disclosed + collateral_terms, lending_revenue_split if lending is enabled (clause-level negatives such as "no lending" cancel). Status: conflict in applicable fields -> conflict; unknown/unusable -> partial; else available; seven `*_or_conflicted` flags name gaps. Caps: enabled `stock`/`equity_certificate` -> 1.0; invalid input, no evidence or exception -> 0.0. `alpha_eligible=false`, `score_impact=evidence_confidence_only`.
Feeds: `application/structural_evidence.py`, `signal_service.py`, `backtest/engine.py` (confidence caps).

### FEA-26 Currency- and vintage-matched cash comparison
`features/cash_comparison.py:build_cash_comparison` L272-513, `year_fraction` L74, `total_return_from_rate` L173.
```
R_inst = I_end/I_start - 1 (both exact endpoint dates required) ; T = days/360 | days/365 | sum over years days/(365|366) (ACT/360, ACT/365F, ACT/ACT-ISDA)
R_cash = (1+r)^T - 1 (annual) | exp(r*T) - 1 (continuous) | r*T (simple) ; excess_over_cash = R_inst - R_cash
```
Cash evidence must be: available, same currency, `risk_free`, `decimal`, `spot`, authority `official_regulator`/`official_public_file`, `fresh`, `tenor_years` = T (1e-12), reinvestment `reinvested_income`, no extrapolation, vintage = available_at, effective/published/available <= cutoff (UTC midnight of start_date), decision >= end_date + 1 day, 64-hex checksum, fallback only with `fallback_from != curve_id`. Else `unavailable` + reason. Descriptive; no score or gate change.
Feeds: [FEA-29] attribution; `data/macro_warehouse.py`.

### FEA-27 Correlation clusters and crowding
`features/crowding.py:correlation_matrix` L72, `build_correlation_clusters` L116-247, `_cluster_risk_contributions` L340.
```
r = per-series simple returns on own closes (no forward fill), last window=120 rows up to as_of
rho_ij = pairwise Pearson (kernel nancorr [RST-06]), min_periods m = max(20, min(60, window-1))
cluster = connected component of pairs with rho >= 0.80 ; avg_peer_correlation_i = mean rho_ij over peers with >= m joint obs
```
Warnings: `high_correlation_cluster_warning` (>1 member); `theme_concentration_warning` when one theme covers >= 2 members and >= 50% of the cluster; `correlation_coverage_unavailable`; `risk_covariance_unavailable` (status partial). Ranked weights: only finite w >= 0 (never equal-filled), normalised to 1. `top_ranked_concentration` = max cluster weight sum; theme concentration = max theme weight (warning >= 0.5). Cluster risk share = sum_{i in c} w_i (Sigma w)_i / sum over clusters, Sigma = covariance on complete rows (>= m). `historical=True` needs explicit `as_of`.
Feeds: `application/score_backfill.py`, `data/trust_artifacts.py`.

### FEA-28 Market regime score (0-10)
`features/regime.py:build_market_regime` L32-145.
```
score = 5.0 + (1.8 if bench > SMA200 else -1.8) + 4*(breadth - 0.5) + (0.8 if bench_60d > 0 else -0.6) + (0.7 if bench_120d > 0 else -0.5)
        - 0.8 if median_vol_60d_ann > 0.30 - 0.8 if median_current_drawdown < -0.15 ; clamp [0,10]
label: >= 7.0 Supportive ; >= 5.0 Caution ; else Defensive review
breadth = 0.75*configured_pct_above_SMA200 + 0.25*candidate_pct_above_SMA200 (renormalised over the available ones)
```
SMA200 = `rolling(200, min_periods=160)` of closes forward-filled <= 5 sessions (levels only); returns come from unfilled closes (`per_series_returns`); median_vol = median over instruments of std(last 60 returns)*sqrt(252). Unavailable when < 220 dates, no canonical benchmark, benchmark close > 5 days older than the panel (`MAX_BENCHMARK_STALENESS_DAYS`), 60/120d return or SMA200 missing, or no breadth.
Feeds: `application/score_backfill.py`, `scoreboard_publication.py`, [FEA-30].

### FEA-29 Portfolio fit and benchmark attribution
`features/regime.py:build_portfolio_fit_lookup` L148, `_portfolio_fit_score` L675, `build_benchmark_attribution_lookup` L215; `features/benchmark_attribution.py:build_benchmark_attribution` L101-248.
```
fit = clamp(8 - 6*max(corr - 0.65, 0) - min(2*(beta - 1.25), 1.5) [only if beta > 1.25], 0, 10)   # last 252 returns, >= 40 joint obs
R = prod(1+r) - 1 ; beta = cov(r_i, r_b)/var(r_b) ; alpha_proxy = R_i - beta*R_b
alpha_t = a / sqrt(s2*(1/n + mean_b^2/Sxx)) ; a = mean(r_i) - beta*mean(r_b) ; s2 = SSR/(n-2) ; n >= 3
```
Window 120: needs >= max(60, window/2) joint returns and source coverage >= `MIN_SOURCE_RETURN_COVERAGE = 0.8`; a return <= -1 or conflicting duplicate dates -> unavailable. Sector/theme legs use the mean of canonical peers (>= 50% present). Descriptive, no causality; cash legs from [FEA-26].

### FEA-30 Macro context and indicators
`features/macro.py:build_macro_context` L52-197, `macro_indicator` L612, `_sahm_rule` L557.
Context only (`score_eligible=false`, no network; non-adjusted rows -> unavailable): proxies equity/bond_cash/gold_defensive by keyword match with `period_return_20d = median(P_t/P_{t-20} - 1)`, breadth (share above SMA200, 200 dates), median 20-day volatility, regime [FEA-28] mapped risk-on >= 8, neutral >= 6, defensive >= 4, else stressed; `fresh` if <= 7 days old. Indicators use only `availability_confidence == exact` vintages:
```
slope_10y_2y = DGS10 - DGS2 ; slope_10y_3m = DGS10 - DGS3MO (same period and unit) ; levels BAA10Y, BAMLH0A0HYM2, NFCI, VIXCLS, SHILLER_CAPE
sahm_rule = avg3(UNRATE)_t - min of 12 preceding avg3 (15 consecutive months, percent)
equity_risk_premium = 100/CAPE - DFII10 ; market_cap_to_gdp = BOGZ1LM893064105Q/(GDP same quarter*1000)*100
```
Feeds: `application/macro_context.py`.

### FEA-31 Filtered stress probability (shadow)
`features/regime.py:filtered_stress_probability` L827-858.
`MarkovRegression(k_regimes=2, switching_variance=True)` on returns <= cutoff; stress state = larger variance parameter; value = last filtered (never smoothed) probability. `MIN_REGIME_OBSERVATIONS = 60`; no statsmodels, short history or failed fit -> unavailable + reason. Feeds [FEA-30] (benchmark `stress_probability`, stale if > 5 later sessions).

### FEA-32 Direct holdings overlap and look-through
`features/overlap.py:calculate_direct_overlap` L129-192, `_pair_overlap` L489, `_normalise_snapshot` L284, `_lookthrough_exposures` L569 (`direct_exact_identity_weighted_min_v1`).
```
overlap(A,B) = sum over shared identities min(w_A,i, w_B,i) ; concentration[dim,bucket] = sum_inst weight_inst * holding weights in bucket (fresh snapshots)
```
Snapshot per fund: latest `as_of <= today` with `as_of <= known_at <= cutoff`; same-date sources ranked official/issuer 2 > vendor/public_page 1 > manual/unknown 0 (ties = conflict). Identity = valid `isin:` | `cash:CCY` | namespaced id/ticker (names never match); else unresolved. `full` only if completeness `full`, resolved >= 0.99, source and authority present; stale if > 90 days; weights > 1.01, duplicate-identity sum > 1 or checksum mismatch -> missing. Pair `full` (both full and fresh) | `dated_lower_bound` (unresolved weight not renormalised) | `missing`. Look-through (`max_depth=8`): nested funds expand by `nested_instrument_id`; cycle, depth limit, stale or unprovenanced snapshot, derivative without underlying -> `Unknown/Unmapped`; mapped + unknown = input weight (1e-9) else ValueError.
Feeds: `application/overlap.py`.

### FEA-33 Point-in-time cross-sectional panel and labels
`features/panel.py:build_pit_panel` L131-349, `_membership_rows` L71 (`pit-cross-sectional.v1`, labels `total-excess-return.v1`).
```
rows = decision_time x instrument active in a COMPLETE `observed`-grade membership snapshot of that day (known_at <= decision)
fwd_total_h = adj. close return, entry = latest close known at decision, exit = XETR session first_after_decision + h - 1, h in (63, 126)
fwd_excess_h = fwd_total_h - VWCE return over the same window ; label_available_at_h = open of the session after exit ; label_available_at = max_h (None if any None)
quality_x_value = pct_rank(quality)*pct_rank(value) per decision_time ; value_x_momentum likewise
```
Features via [FEA-34]. Prices must be adjusted, EUR, with `known_at`; benchmark id VWCE; exit beyond the last benchmark bar -> `forward_price_window_not_matured`; delisting uses terminal return and sets `delisted`; return logic = `analysis/decision/rank_validation:_forward_return`. No complete membership at any date -> `PanelContractError`. Research only; outcome columns never enter inference.

### FEA-34 Feature store: point-in-time matrix, targets, leakage and drift
`features/feature_store.py:LocalFeatureStore.materialise` L154, `build_targets` L246, `leakage_check` L351, `labels_available_by` L526, `drift` L387.
Value = last row with `feature_time.normalize() <= d.normalize() - availability_delay_days`, `feature_time <= d`, `available_at <= d` (default = feature time); two values at one stamp = conflict; missing policy `null` (flag `missing_<id>`) | `zero` | `reject`. Source columns named target/label/future/outcome/fwd/forward_* are rejected. Target `v = P_end/P_origin - 1`, end = origin session + `horizon_days` (union calendar), origin price known at decision; kinds forward_return, excess_return (minus benchmark), drawdown/tail (`min(P_future)/P_0 - 1`), max_drawdown, event (`v >= threshold`); `embargo_until = end + embargo_days`. `labels_available_by` = `available_at <= start` (`<` if exclusive). `leakage_check`: rows with decision < validation_start and embargo_until >= start are overlaps (unknown embargo unsafe). Drift: `scale = max(|std_ref|, |mean_ref|, 1e-9)`; drifted if |d mean|/scale > 0.25, |d std|/scale > 0.25, |d missing rate| > 0.25 (`_DRIFT_THRESHOLD`) or non-finite.

### FEA-35 Date-grouped folds and panel evidence inventory
`features/panel.py:date_grouped_folds` L367-402, `panel_evidence_inventory` L405-479.
Splits unique decision dates with `validation/protocol:build_walk_forward_splits(strict_label_purge=True)`; validation rows = all rows of validation dates; train rows = train-date rows with `label_available_at <= min validation decision time`; row positions index `canonical_panel_rows` (sorted decision_time, instrument_id). Inventory per horizon: matured = label and excess non-null and `label_available_at <= as_of`; non-overlapping periods = greedy count of (decision_date, label_end) windows with begin > previous end; delisted share. Descriptive, not promotion.

### FEA-36 Forecast Lab splits, grading and net value
`features/forecast_lab.py:build_walk_forward_splits` L560, `_mark_walk_forward_provenance` L612, `_matured_rows` L668, `_actual_return` L937, `_net_value` L885, `forecast_round_trip_cost_bps` L156.
```
splits: sorted unique forecast dates <= as_of; for i = 3..n-1: train_end = d_{i-1}, test = d_i (minimum_train_dates=3, test_dates=1), status evaluation_only
actual = ln(P[origin+h sessions]/P[origin]) on the instrument's adjusted sessions <= as_of ; abs_error = |expected - actual| ; direction_hit = sign match ; interval_hit = q10 <= actual <= q90
gross = sign(expected)*expm1(actual) ; cost = 2*estimated_cost_bps/1e4 (0 if expected = 0) ; net = gross - cost ; MASE = mean(abs_error/scale(instrument, horizon, prices <= origin))
```
Rows inside exactly one test window get `fold_id`, `evidence_basis=retrospective_date_grouped`; `out_of_fold` is always False (no model is fitted; not out-of-fold evidence); the first 3 dates are reserved and `oos_*` fields use fold rows only. A missing cost makes net unavailable (`cost_unavailable`), never free; mean > 0 -> `positive_net_edge`. Ungradable: missing_price_series (kept in the denominator), origin/target session missing or stale; only `status=ok` rows; unadjusted prices rejected.

### FEA-37 Forecast Lab diagnostics and optional-model status
`features/forecast_lab.py:_conformal_diagnostics` L895, `_comparable_drift` L1020, `_optional_model_status` L486.
Conformal: per (model_version, instrument, horizon), radius = `models/calibration:conformal_quantile_adjustment` of absolute errors of EARLIER matured rows (target < forecast time), min samples 3, `target_coverage=0.90`; hit = `|actual-expected| <= radius`; Wilson CI [MOD-06]; else `conformal_pending`. Drift: [MOD-16] score per (instrument, horizon), >= 4 values, `monitor` if >= 1.0; model score = max. Optional models (timesfm, timesfm3, toto, chronos2): `artefact_available` = an `ok` row dated <= as_of exists; `runtime_installed` caller-supplied. All `promotion_state=shadow_only`.
Feeds: `application/forecast_service.py`.

### FEA-38 Synthetic fixtures (never evidence)
`features/synthetic_scenarios.py:SyntheticScenarioGenerator.generate` L106, `validate` L158 (`synthetic-fixtures.v1`).
Seed 42, 252 weekdays, 3 assets, vol 0.20. `r = 0.45*common + idio*regime_scale + jump` (regime stays p 0.96, 3 regimes, scale `linspace(0.65, 1.8)`; jump p 0.015 ~ N(0, 0.75*vol)); price = `100*exp(cumsum(r + index*1e-5))`; missing 0.02 (NaN); restatement, action, conflict 0.01 each. All frames `synthetic=true`, `promotion_eligible=false` (enforced); `validate` checks the content hash.

### FEA-39 Training registry rules
`features/training_centre.py:LocalTrainingRegistry` (`register_artifact` L644, `approve_model` L685, `promote_model` L752, `rollback_champion` L846, `validation_promotion_result` L602).
Append-only records, `execution_allowed=false`. Artefacts: under `models/` or `data/`, not `.pkl .pickle .joblib .dill .pt .pth`, sha256 re-verified at approve/promote. `register_model` needs a `completed` run and verified artefacts of that run. `approve_model` needs an evaluation and an ELIGIBLE validation report (id, hash, same run): trial evidence complete, `promotion_eligible`, latest researcher decision `approved`. `promote_model` (challenger|champion) needs `approved`, a named reviewer and reason; a new champion demotes the old one; rollback restores the prior champion. Retired models fail closed. Drift alerts [MOD-16] only set a warning and a pending review.


## Score engine, signals and actions (SIG)

Package `src/etf_cockpit/signals/`. Two score paths share one canonical v3 contract: (A) **signal path** `signal_pipeline.generate_signals` -> `scoring.component_scores` (cross-sectional z-scores) -> `canonical_scoring.canonical_score_from_signal_row` -> action; (B) **simple-score path** `simple_scores.build_simple_instrument_scores` (per-instrument 0-10 component cards, headline composite, labels). Weights come only from `configs/score_engine_v3.yaml` (formula_version `score-engine-v3.4.0`; the file's sha256 with LF endings is the `formula_checksum`). Scores are **evidence rankings, never orders**: `execution_allowed=false` on every result. Missing inputs make a component unavailable (`None`/`N/A`), never 0 and never neutral.

Score scales: raw in [-1, 1] ("raw"), display score in [0, 10] ("score_10"). Component key set (`COMPONENT_LABELS`): data_quality, momentum, trend, risk, relative_strength, liquidity_cost, etf_exposure, etf_product_quality, stock_value, stock_quality, analyst_revision, baseline, timesfm, toto. Component `score_role`: evidence (momentum, trend, relative_strength, stock_value, stock_quality, analyst_revision), evidence_quality (data_quality), risk_friction (risk, liquidity_cost, etf_exposure), product_quality (etf_product_quality), model_confirmation (baseline, timesfm, toto). Source ids (`COMPONENT_SOURCE_IDS`): price components `yfinance:prices`, etf_exposure `yfinance:holdings`, etf_product_quality `issuer_document:etf_product_quality`, models `model:<name>`.

### SIG-01 Score scale and label bands
`simple_scores.py:raw_to_score_10` L697, `_score_10_to_raw` L5415, `_clamp` L5407, `_clamp_score_10` L5411, `decision_from_score` L709; `canonical_scoring._score_10` L1011.
`score_10 = round((clamp(raw,-1,1) + 1) * 5, 1)`; inverse `raw = clamp(score_10/5 - 1, -1, 1)`. Label from score_10: >=8.0 Strong Evidence Candidate; >=6.5 Positive Evidence Candidate; >=5.0 Watchlist; >=4.0 Hold Context; else Weak Evidence Review; None -> Manual Review.
Edge: non-finite or None raw -> None.

### SIG-02 Component eligibility rule (what may enter any score)
`simple_scores.py:_component_is_score_eligible` L744-778; canonical twin `CanonicalComponent.eligible` (`canonical_scoring.py` L112-122).
Eligible only if: raw and score_10 present; source_id non-empty and known (or dataset in {yfinance, sec_edgar, esef, issuer_document, priips_kid, index_methodology, etf_disclosures, fmp, eodhd, alphavantage, stooq, sector}); source_id != `priips_kid:unavailable`; status == ok; source dataset not in {model, community, news, rss, candle}; authority not in {model_advisory, manual_context, community, model}; as_of_date and freshness present; freshness not in {stale, stale_block, unavailable, missing, missing_or_pending, not_checked, unknown}; no conflict_id. Canonical twin additionally lets an `expected_return` component through with authority model/model_advisory (forecast domain only).
Feeds: [SIG-03], [SIG-08].

### SIG-03 Headline evidence composite (final_combined / evidence score)
`simple_scores.py:combine_component_scores` L723-741, `headline_weights` L138 -> `canonical_scoring.headline_evidence_weights` L339; certificate rule `headline_weights_for_components` L372.
`raw = sum_i(clamp(raw_i) * w_i) / sum_i(w_i)` over eligible components with `w_i > 0`; `score_10 = raw_to_score_10(raw)` ([SIG-01]); `(None, None)` if sum w <= 0. Missing components drop out and the rest renormalise.
Params (`asset_policies.<ETF|STOCK>.headline_evidence`): ETF momentum 0.165, trend 0.135, risk 0.4083, liquidity_cost 0.2917, all others 0 (relative_strength, etf_exposure, baseline, timesfm, toto). STOCK momentum 0.1742, trend 0.1258, risk 0.1787069238, liquidity_cost 0.1489408789, stock_value 0.1787069238, stock_quality 0.1936452735, analyst_revision 0, relative_strength 0, models 0. Momentum + trend = 30% ("PSF" cap). Forecast models stay weight 0 (owner rule F5).
Edge: a Certificate with no scorable stock_value/stock_quality gets stock_value, stock_quality, analyst_revision weights forced to 0 (`is_certificate_without_fundamentals` L356). Policy key: Certificate/Equity -> STOCK (`resolve_policy_asset_type`); unknown type raises `CanonicalScoreError` (never falls back to ETF); Sparebank ECs must use the native scorecard (raise).
Feeds: [SIG-23], [SIG-26], [SIG-27], UI scores.

### SIG-04 Component scores, cross-sectional (signal path)
`signals/scoring.py:component_scores` L64-190.
Normaliser: `z = robust_zscore` within the instrument's asset class (etf/stock/certificate/unclassified), `_cross_section_z` L52 ([FEA-15]; a present value among equal peers = 0, a missing value stays NaN). Then:
```
score_momentum          = clip(z(weighted_momentum)/3, -1, 1)                     # FEA-07
score_trend             = clip(0.70*binary + 0.30*z(trend_slope)/3, -1, 1)        # needs trend_slope, trend_100, trend_200
  binary = (0.5*trend_100 + 0.5*trend_200)*2 - 1
score_risk              = clip(-z(vol)/3, -1, 1),  vol = vol_60d_ann else ewma_vol_ann   # volatility only (B-08)
score_relative_strength = clip(z(relative_strength_60d)/3, -1, 1)                 # weight 0 in every table
score_baseline_ml       = forecast baseline score (clean, clip) else 0.55*score_momentum + 0.45*score_trend
```
Fallback baseline is a labelled heuristic (`score_baseline_source = heuristic_momentum_trend`): display/agreement only, no weight, no coverage. `score_toto`, `score_timesfm`, `score_chatgpt_thesis` = forecast/thesis score cleaned to [-1, 1] else NaN. `_clean_score`: non-finite -> None, clip [-1, 1]. Penalties: `cost_penalty = clip(estimated_cost_bps/1000, 0, 0.08)`; `turnover_penalty = 0`; `concentration_penalty = clip(current_weight/max_weight - 0.85, 0, 0.25)`. `score_rebalance` (portfolio drift, [PRT rebalancing]) is NOT in any instrument score.
Edge: unavailable-reason codes `trend_inputs_unavailable`, `risk_inputs_unavailable`, `relative_strength_unavailable`, `<model>_forecast_unavailable`, `model_missing:<model>`.
Feeds: [SIG-05], [SIG-12].

### SIG-05 Action composite `total_score` and coverage (legacy composite)
`scoring.py:component_scores` L121-170; weights `effective_ensemble_weights` (`models/ensemble.py` L22) [SIG-07].
```
total = clip( sum_k(w_k * s_k) / sum_k(w_k) - cost_penalty - turnover_penalty, -1, 1 )   # k over finite, backed families
composite_coverage = sum_{finite}(w_k) / sum_{configured}(w_k)
```
Requires >= 2 available families (D11), else total = NaN. Params (`action_composite.weights`): momentum 0.155, trend 0.115, risk 0.14, relative_strength 0, toto 0.21, timesfm 0.14, baseline_ml 0.07, chatgpt_thesis 0.07 (sum 0.90; normalised to 1 before use). An unbacked model (disabled/no forecast row) keeps its configured weight so it lowers coverage but never leaves price strength to be counted twice. Baseline counts only when forecast-backed.
Feeds: [SIG-06], [SIG-29], `config.models.ensemble["weights"]` (injected by `core/config.load_config`; `model_settings.yaml` must not carry weights).

### SIG-06 Signal confidence
`scoring.py:component_scores` L171-174.
```
agreement = 1 - clip(std(score_momentum, score_trend, score_baseline_ml), 0, 1)
confidence = clip(0.25*1.0 + 0.25*agreement + 0.20*0.70 + 0.15*|total| + 0.15*cost_quality, 0, 0.95)
cost_quality = clip(1 - clip(cost_penalty, 0, 0.20)/0.20, 0, 1)
```
Fixed terms 0.25 (data) and 0.14 (0.20*0.70) are constants. Later multiplied in [SIG-34]: uncertainty-adjusted confidence, poor-calibration haircut (`models.forecast_uncertainty.confidence_haircut`), structure cap.
Feeds: [SIG-29], [SIG-30].

### SIG-07 Effective ensemble weights
`models/ensemble.py:effective_ensemble_weights` L22-37.
`w_k' = w_k / sum_{k not in penalties} w_k`; penalty keys (cost, turnover, concentration penalties) untouched. Model availability flags are accepted but no longer move any weight.
Feeds: [SIG-05], [SIG-12]. Mixture quantiles of the same module: [MOD].

### SIG-08 Canonical v3 score (separated domains)
`canonical_scoring.py:build_canonical_score` L403-614; `CanonicalScore` L146; `_confidence_score` L889; `_score_10` L1011.
For each group g in {attractiveness, expected_return, risk_implementation} with policy weights w (only w > 0 keys count):
```
score_g (0-10)  = score_10( sum_{i eligible} clamp(raw_i)*w_i / sum_{i eligible} w_i )      # None if no eligible weight
coverage_g      = sum_{eligible} w_i / sum_{configured} w_i
coverage        = sum_g active / sum_g configured          (overall)
evidence_confidence_10 = clamp( 10 * mean_i(authority_i*freshness_i*uncertainty_i) * coverage, 0, 10 )   # over eligible weighted components
```
Params: authority map official_regulator 1.0, official_filing 1.0, issuer_document 0.9, vendor_verified 0.8, vendor_unofficial 0.6, model_advisory 0.25, other 0.3; freshness ok 1.0 else 0.5; uncertainty low 1.0, medium 0.8, high 0.5, other 0.4 (`_uncertainty`: evidence_quality >=8 low, >=5 medium, else high; signal-path components carry evidence_quality 5.0 = medium). Group weights ETF: attractiveness momentum 0.1325, trend 0.1135, etf_exposure 0.574 (relative_strength, stock_* 0); expected_return baseline 0.60, timesfm 0.20, toto 0.20; risk_implementation risk 0.45, liquidity_cost 0.25, concentration 0.15. STOCK: attractiveness momentum 0.1579, trend 0.1421, stock_value 0.35, stock_quality 0.35 (etf_exposure 0); expected_return and risk_implementation as ETF. No component with key `concentration` is built in `signals/`, so the 0.15 stays configured-but-uncovered (coverage < 1 by design).
Critical-evidence gate (`analysis.decision.gates.evaluate_score_gate`, [DEC]): a failed gate sets the affected group to `insufficient_evidence` (None, never averaged up); stale/invalid critical evidence, coverage below the policy minimum, or no non-price component sets `unavailable_reason` (`critical_domain_insufficient` / `insufficient_coverage`) and removes all 0-10 values, confidence and contributions. `business_model` can mark a metric not applicable: it leaves the denominator instead of lowering coverage. `quality_status != complete` turns stock_quality partial (no weight, no coverage). Duplicate component keys: an eligible duplicate replaces an ineligible one, else first wins (`duplicate_component:<key>` warning). Structure confidence cap (`apply_structure_confidence_cap` L617): `confidence = round(min(confidence, 10*cap), 1)`, cap in [0,1] else 0.
`decision_distribution` = each 0-10 value / 10 (clamped to [0,1], 6 dp) + coverage: input to [SIG-30].
Feeds: [SIG-09], [SIG-10], [SIG-12], [DEC], UI score cards.

### SIG-09 Rank domain weights
`canonical_scoring.py:rank_domain_weights` L53-71.
Rank weights = group sums of `attractiveness` and `risk_implementation`; forecast domain (`expected_return`) weight = 0.0 unless a promotion record has `promoted is True`, a `test_id` and a finite weight in (0, 1].
Feeds: [DEC] ranking, [MOD promotion].

### SIG-10 Legacy composite on the canonical object
`canonical_scoring.py:_legacy_composite` L919-941, `legacy_composite_10` L175.
`raw = sum(w_k*raw_k)/sum(w_k)` over eligible components with weight > 0 (needs >= 2), minus `max(0, penalty)` per penalty (cost_penalty, turnover_penalty), `round(clamp(raw), 4)`; `legacy_composite_10 = score_10(raw)`. Weights = action composite with `baseline_ml` mapped to `baseline`; baseline weight dropped unless forecast-backed. Used as `total_score` in the signal path.

### SIG-11 Source vintage fingerprint and formula checksum
`canonical_scoring.py:source_vintage_fingerprint` L814, `_read_score_policy` L290.
`sha256(json(sorted{decision_time, [(source_id, source_vintage_hash)...], structure_provenance}))`; `formula_checksum = sha256(score_engine_v3.yaml bytes, CRLF->LF)`. Same inputs -> same hash (replay evidence).

### SIG-12 Signal row -> canonical components
`canonical_scoring.py:canonical_score_from_signal_row` L716-811, `_signal_component` L976, `_liquidity_quality` L986.
Maps row columns to components: momentum, trend, relative_strength, etf_exposure -> attractiveness; risk, liquidity_cost -> risk_implementation; baseline, timesfm, toto, chatgpt_thesis -> expected_return (authority `model_advisory`, source `model:*`, status ok only when forecast-backed / flag true). `liquidity_cost = clamp(1 - cost_penalty/0.08, -1, 1)`. STOCK policy adds stock_value/stock_quality from `score_stock_value/quality` (else explicit unavailable). Freshness = price_freshness of the row; `as_of` = signal date only when freshness is ok. Asset type from row, else universe config; certificate/equity -> STOCK, empty -> ETF. `critical_evidence={"identity": None}`.
Feeds: [SIG-08], [SIG-34].

### SIG-13 Data-quality component
`simple_scores.py:_data_quality_raw_and_reason` L2921-2960.
```
score = 9.0                                     # yfinance = research grade
no valid latest date -> raw -1.0 ; decision date missing -> None ; latest > decision -> None
age = business_days(latest, decision): age>10 -> score=min(score,2.0); age>3 -> score-=1.5
rows<120 or None -> min(score,2.0); rows<252 -> score-=2.0
missing_adjusted>0 or non_adjusted>0 or unknown -> min(score,2.0)
warnings in {missing_price_data, missing_latest_price, insufficient_12m_history, stale_price} -> min(score,3.0)
raw = score_10_to_raw(score)
```
Role evidence_quality (authority `hard`): it scales [SIG-21], it is not in the headline weights.

### SIG-14 Component freshness
`simple_scores.py:_component_freshness_status` L2740, `_attach_component_provenance` L2749.
as_of missing or no decision date -> unknown; as_of > decision -> unavailable; business days(as_of, decision) > 10 -> stale; else ok. A component's own later date (> decision date) is always `unavailable` (no look-ahead). Price components inherit the price date.

### SIG-15 Liquidity-cost component
`simple_scores.py:_liquidity_raw_and_reason` L3389-3440, `_liquidity_policy` L3469.
```
participation = order_size_eur / ADV_eur           # ADV = avg_turnover_20 (universe) or median_turnover_60d_eur (candidate)
score = first ladder step with participation <= max_participation, else floor
spread adj: Corwin-Schultz bps cs = 10000*CS : cs>100 -> -2.0 ; cs>50 -> -1.0
            else range proxy bps r (mean daily high-low/close): r>350 -> -2.0 ; r>200 -> -1.0 ; r<80 -> +0.5
score_10 = clamp(score,0,10) -> raw = score_10_to_raw
```
Params (`liquidity:`): order size EUR 10000; ladder <=0.001 -> 9.5, <=0.005 -> 8.0, <=0.02 -> 6.5, <=0.10 -> 5.0, <=0.40 -> 3.5; floor 2.0; CS min pairs 5; CS penalty severe 100 / moderate 50 / tight 15 bps (the `tight` value is configured, unused in this function).
Edge: ADV missing or <= 0 -> unavailable; FX conversion failure -> unavailable with reason. The range proxy is a volatility proxy, not a quoted spread.

### SIG-16 Corwin-Schultz spread estimator
`simple_scores.py:_corwin_schultz_spread` L3501-3525.
For consecutive days with highs H0,H1 and lows L0,L1:
```
beta = ln(H0/L0)^2 + ln(H1/L1)^2 ; gamma = ln(max(H0,H1)/min(L0,L1))^2 ; d = 3 - 2*sqrt(2)
alpha = (sqrt(2)-1)*sqrt(beta)/d - sqrt(gamma/d) ; S = 2*(e^alpha - 1)/(1 + e^alpha) ; S_pair = max(S, 0)
spread = mean(S_pair)  (proportional)
```
Edge: pair skipped if any price non-finite/<=0 or H<L; fewer than `corwin_schultz_min_pairs`=5 pairs -> None; mean 0 -> None (unidentified, not a zero spread). No overnight adjustment (AUD-020.e).
Feeds: [SIG-15].

### SIG-17 ETF concentration (etf_exposure) component
`simple_scores.py:_etf_exposure_component` L3543-3585.
```
score = clamp_0_10( 10 - min(top10_weight/0.60, 1)*4 - min(largest_weight/0.15, 1)*3 - partial )
partial = 1 if total_weight_sum is None or < 0.50 else 0
```
Holdings vintage valid 120 calendar days; vintage after the decision date or undated -> unavailable (excluded). Missing top-weight/largest -> unavailable. Role risk_friction (concentration risk term, not "exposure attractiveness"). Headline weight 0; enters ETF attractiveness (0.574) and [SIG-22].

### SIG-18 ETF product quality
`simple_scores.py:_etf_product_quality_component` L3149-3255, `_peer_relative_score_10` L3025, `_product_quality_policy` L3003.
Peer score of metric v against OTHER peers (lower is better): `s = 1 + 9*(n_worse + 0.5*n_equal)/n_peers`, rounded 2; fewer than `min_peers` (2) finite peers -> unavailable.
```
cost: TER (decimal, valid 0..0.10) else KID ongoing-cost % rank; REQUIRED (missing -> whole block unavailable)
tracking_difference and premium_discount_bps: scored on |value|; structure bucket -> table
score_10 = round(sum(w_m*s_m)/sum(w_m over scored metrics), 1)
```
Params (`etf_product_quality`): weights cost 0.50, tracking_difference 0.25, premium_discount 0.15, structure 0.10; structure_scores physical_full 9.0, physical_sampled 7.0, synthetic 4.5; min_peers 2; max_evidence_age_days 400; `headline_weight` 0.0 (displayed, no headline weight). Peers = same exposure/benchmark group.
Edge: stale or undated cost evidence -> unavailable (never neutral); not-scored metrics are named in the reason and the weights renormalise over the scored ones. Source authority `issuer_document`.

### SIG-19 Stock fundamental components (routing)
`simple_scores.py:_stock_fundamental_components` L3615-3722; metric math in [ANA-stock] (stock_value, stock_quality, analyst_revision).
Financials routed by industry (`financial_route_reason`): fee-based financials use the generic set; banks/insurers/lenders (or financial without industry) -> value and quality unavailable `sector_route_missing`; analyst revision is sector-neutral. If a cyclical-sector adapter returns all OK rows they replace value/quality (through-cycle margin) and keep generic solvency/owner-claim evidence. Component bands (`band_low/high`) come from the stock evidence and are kept around the rounded point score.
Edge: no stock evidence -> each component unavailable with the stored reason.

### SIG-20 Candidate (non-universe) raw scores
`simple_scores.py:_candidate_momentum_raw` L4881, `_candidate_trend_raw` L4892, `_candidate_risk_raw` L4901, `_candidate_relative_strength_raw` L4910; candidate builder `build_candidate_simple_scores` L2116.
```
momentum_raw = clamp( tanh( (0.40*r3m + 0.35*r6m + 0.25*r12m)/0.20 ) )      # weights renormalised over present inputs
trend_raw    = (0.40*s50 + 0.60*s200)/(sum present weights),  s = +1 if SMA signal true else -1
risk_raw     = clamp( (vol_ref - vol_60d_ann)/vol_ref )                      # vol_ref = peer-median volatility; vol <= 0 or ref missing -> None
rel_raw      = clamp( tanh( (value - peer_median)/0.15 ) )
```
`_weighted_values` L5351 = weighted mean over present values, clamp [-1,1]; None if no weight.

### SIG-21 Evidence quality score
`simple_scores.py:_evidence_quality_score` L3980-4024.
```
Q = 0.50*data_quality_10 + 0.25*completeness*10 + 1.0 - warning_penalty - missing_penalty
completeness = usable_components / expected_components      # roles evidence + risk_friction (certificate without fundamentals excludes value/quality/revision)
warning_penalty = min(2.0, 0.4*n_warnings)
missing_penalty = 1.0 if ETF lacks usable etf_exposure ; +0.8 each if stock-like (not plain certificate) lacks stock_value / stock_quality
evidence_quality = round(clamp_0_10(Q), 1)
```
"Usable" = eligible, score_10 in [0,10], raw in [-1,1], freshness ok/fresh, dated. None if data_quality is missing/unusable or duplicate keys. Optional confirmation is removed without weight redistribution (F5).
Feeds: [SIG-23].

### SIG-22 Risk/friction score
`simple_scores.py:_risk_friction_score` L4027-4044.
`RF = (0.50*risk + 0.30*liquidity + 0.20*etf_exposure)/1.0` when etf_exposure is scored, else `0.60*risk + 0.40*liquidity`; `RF -= 1.0` if warnings contain `deep_current_drawdown` or `high_60d_volatility`; `round(clamp_0_10(RF), 1)`. None if risk or liquidity is not eligible.
Feeds: [SIG-23].

### SIG-23 Final label from the three scores
`simple_scores.py:final_label_from_scores` L4047-4073 (E = evidence score, Q = evidence quality, R = risk/friction).
```
hard warning in {missing_price_data, missing_latest_price, insufficient_12m_history, stale_price} -> blocked_data_quality / manual_review
any of E,Q,R missing or outside [0,10] -> manual_review ; Q < 4.0 -> low_quality_manual_review
E>=8.0 and Q>=7.0 and R>=6.0 -> strong_evidence_candidate (add_candidate)
E>=6.5 and Q>=6.0 and R>=5.0 -> positive_evidence_candidate (add_candidate)
current holding and E>=4.0 -> hold_context (hold) ; E>=5.0 -> watchlist (no_trade) ; E>=4.0 -> mixed_evidence_review (Hold Context) ; else weak_evidence_review (manual_review)
```
Output triple = (label code, internal action, display label). Labels are research states, not orders.

### SIG-24 Backtest trust score (score-card context)
`simple_scores.py:_backtest_quality_score` L4852-4869, `_backtest_label` L4872.
`T = 4.0 (+2.0 if quality=="medium") (+1.0 if wf_periods>=20 elif +0.5 if >=5) (+1.0 if PBO<=0.33; -1.0 if PBO>0.66) (+1.0 stable / -1.0 fragile sensitivity)`, clamp 0-10, 1 dp; label `Medium trust` if T >= 6.0 else `Low trust`. Informational; never raises the headline.

### SIG-25 Evidence maturity and "too good to be true" warnings
`simple_scores.py:_evidence_maturity` L5210-5278.
Sample days n (valid price rows): <120 young_noisy; <252 young; <504 developing; else mature_price_history; unknown if missing. Warnings: score >= 7.5 with n < 252; score >= 7.5 with unknown quality or unknown risk/friction; score >= 8.0 with quality < 7.0 or risk/friction < 6.0; drawdown sanity: 3m return >= 0.20 with drawdown > -0.05; 6m >= 0.35 with > -0.08; 12m >= 0.60 with > -0.10.

### SIG-26 Headline score band (uncertainty)
`simple_scores.py:headline_score_band` L2375-2419, `_with_score_band` L2422.
`low = round(min(sum(w_i*min(low_i,point_i))/sum w, headline), 2)`, `high = round(max(sum(w_i*max(high_i,point_i))/sum w, headline), 2)` over eligible components with a band (others held at their point); stable-label flag via `band_is_label_stable(low, high, boundaries)` with boundaries from `stock_fundamentals_v1.yaml scoring.uncertainty`. Informational: never changes the headline, never feeds a gate. None if a weight is negative, half a band, or no component carries a band.

### SIG-27 Ranking and crowding scope
`simple_scores.py:rank_and_finalize_scores` L1009-1071.
Sort key `(final_score_10 is None, -final_score_10, is_sparebank_EC, display_id)`; rank counts only non-EC rows with a score. Crowding summary uses the top 10 ranked ordinary instruments with equal weight (`build_correlation_clusters`, [FEA crowding]). Identity conflicts and classification dependency are attached to each score first; news inventory read live unless a historical caller passes `{}`.

### SIG-28 Risk gates on a candidate action
`signals/gates.py:evaluate_risk_gates` L22-97. Returns (blocked codes, warning codes).
```
block: data-report issue severity block for the instrument or ALL (portfolio-only issue codes pass as warnings unless severity block)
buy/add: trend_200 missing -> trend_evidence_unavailable ; trend_200 <= 0 -> below_sma_200
buy/add: drawdown_60d_max missing -> expected_drawdown_unavailable ; >0 or < -1 -> expected_drawdown_invalid ; < -max_expected_drawdown_60d -> expected_drawdown_gate
buy/add/trim/sell: edge or cost missing/cost<0 -> edge_inputs_unavailable ; (edge if buy/add else |edge|) < min_edge_to_cost_ratio*cost_bps/10000 -> edge_below_cost_threshold
buy/add: current weight/projected weight/cash missing -> portfolio_inputs_unavailable ; outside [0,1] -> portfolio_inputs_invalid ; projected_weight_allowed() reason ; (cash - max(0, projected - current)) < cash_min_weight -> cash_minimum_breached
model_disagreement invalid -> model_disagreement_invalid ; > 0.80 -> model_disagreement
```
Params (`configs/risk_limits.yaml portfolio_limits`): max_single_etf_weight 0.35, max_sector_weight 0.35, max_region_weight 0.70, max_theme_weight 0.25, max_monthly_turnover 0.25, max_trade_fraction_of_portfolio 0.15, min_trade_value_eur 100, max_expected_drawdown_60d 0.12, min_edge_to_cost_ratio 2.5, cash_min_weight 0.02. Non-material notices that stay visible but do not fail the gate: `return_outlier`, `zero_volume`.

### SIG-29 Preliminary action (score path)
`signals/actions.py:preliminary_action` L49-91. Inputs: total_score T in [-1,1], confidence c in [0,1], current_weight w, drift d, hard_band b, trend_200. Malformed -> `hold`.
```
sell : T <= sell_threshold and c >= 0.65 and w > 0 and trend_200 <= 0        # exit before drift trim (H-11)
trim : d > b and T <= 0.35 and c >= min_conf_trim
buy/add: d < -b and T >= 0.20 and c >= min_conf_buy   (buy if w <= 0 else add)
trim : T <= trim_threshold and c >= min_conf_trim and w > 0
buy/add: T >= add_threshold and c >= min_conf_buy
no_trade if no_trade_lower < T < no_trade_upper and |d| <= b ; hold if inside band but |d| > b ; else hold
```
Params (`risk_limits.yaml signal_limits`): min_confidence_for_buy 0.60, min_confidence_for_trim 0.55, no_trade_lower -0.30, no_trade_upper 0.50, add_threshold 0.50, strong_add_threshold 0.75, trim_threshold -0.30, sell_threshold -0.75, default_action no_trade, require_two_week_confirmation true.
Feeds: [SIG-31], [SIG-34].

### SIG-30 Preliminary action (separated-distribution path; used by the live signal path)
`actions.py:_distribution_action` L94-156. Inputs from `CanonicalScore.decision_distribution` (each in [0,1]): attractiveness A, risk R, evidence E, coverage C, expected_return X (used only if `forecast_weight` > 0; missing disabled forecast never vetoes, D12).
```
coverage < 0.5 or evidence < 0.5 -> hold
return_weak = X < 0.45 ; return_strong = X is None or X >= 0.55 ; return_sell = X is None or X <= 0.40
sell : A <= 0.35 and return_sell and R <= 0.40 and conf >= 0.65 and w > 0 and trend_200 <= 0
trim : d > b and (A < 0.45 or return_weak or R < 0.40) and conf >= min_conf_trim
buy/add: d < -b and A >= 0.55 and return_strong and R >= 0.45 and conf >= min_conf_buy
trim : w > 0 and (A < 0.45 or return_weak or R < 0.40) and conf >= min_conf_trim
buy/add: A >= 0.60 and return_strong and R >= 0.50 and conf >= min_conf_buy
no_trade: no_trade_lower < (2A-1) < no_trade_upper and |d| <= b ; else hold
```
No legacy composite is used on this path.

### SIG-31 Gate result -> action and advisory wording
`actions.py:apply_gate_result` L159, `advisory_action` L169, `apply_gate_intent` L202.
Any blocked code in {portfolio_validation_block, target_total_invalid, empty_prices, missing_columns, missing_adjusted_close, missing_currency, stale_data, invalid_ohlc, model_disagreement} -> `manual_review`; any other block with candidate in {buy, add, trim, sell} -> `no_trade`; else unchanged. Public wording `advisory_action`: buy/add -> `add_candidate`, trim/sell -> `trim_candidate`; others unchanged. Internal intent via `core.research_states`. `no_trade` with no block code gets `inside_deadband` (|drift| <= band) or `no_trade_conservative`.

### SIG-32 Technical expected edge (fallback)
`signal_pipeline.py:_technical_expected_edge` L719-729, `_primary_horizon_distribution_value` L741.
`edge_60d = clip(0.50*momentum_60d + 0.25*momentum_120d + 0.25*relative_strength_60d, -0.30, 0.30)`, labelled `heuristic_extrapolated_momentum`. When a forecast distribution with `horizon_days == 60` exists, `expected_edge_60d = q50_return` (log return, `forecast_q50_return`); rows without it fall back to the heuristic. Heuristic is never shown as a forecast.
Feeds: [SIG-28], [SIG-33].

### SIG-33 Edge-to-cost and cost stress
`signal_pipeline.py:_edge_to_cost` L713, `_cost_stress_metrics` L659-710.
`ratio = expected_edge_bps / cost_bps` (None if cost <= 0 or non-finite); `expected_edge_bps = edge*10000`. Scenarios: cost multiplier 0.75 (low), 1.00 (base), 1.75 (high) applied through `estimate_execution_cost(stress_multiplier=...)` when a trade value exists, else `base_cost_bps * multiplier`. Warning: `edge_survives_high_cost_stress` if high ratio >= min_edge_to_cost_ratio (2.5); `edge_fails_high_cost_stress` if only base passes; `edge_fails_base_cost`; `insufficient_edge_or_cost`.

### SIG-34 Signal pipeline sequence (one instrument)
`signal_pipeline.py:generate_signals` L66-445.
1 drop native Sparebank EC rows; price freshness from the data-quality report. 2 `allocation_frame` (current/target weight, band, drift). 3 [SIG-04]/[SIG-05]/[SIG-06]. 4 expected edge [SIG-32]. 5 canonical score per row [SIG-12], `total_score` = legacy composite else row total; rows sorted by score so cash reservation follows score. 6 forecast distribution: conformal calibration `calibrate_forecast_distribution` ([MOD calibration]); `decompose_forecast_uncertainty` -> `adjusted_confidence`; poor calibration -> `confidence *= forecast_uncertainty.confidence_haircut`; structure cap multiplies confidence (unavailable cap = no cap). 7 research inputs need total_score, trend_200, confidence; portfolio inputs need weight, target, band, drift (absent = hold, `signal_inputs_unavailable` only if research inputs missing). 8 `preliminary_action` [SIG-29]/[SIG-30]; `proposed_new_weight(current, target, action, max_trade_fraction_of_portfolio 0.15, forecast_vol=ewma_vol_ann)` [PRT rebalancing]. 9 `evaluate_risk_gates` [SIG-28]; uncertainty gate reasons; `minimum_trade_size` block if |trade| < 100 EUR. 10 `apply_gate_result` [SIG-31]; cash pool shrinks by approved increases (`cash_available`). 11 cost = `estimate_execution_cost` (trade value) else row cost; ratio [SIG-33]. 12 `SignalResult` (status blocked / warning / ok; `model_versions_used` baseline `momentum_shrunk_v1`), authority attached, JSONL `signal_log.jsonl`.
Evidence check `_has_verified_price_evidence` L624 needs fresh, dated, checksummed price metadata not after the signal date; `_model_validity` L646 needs baseline version + formula checksum; `_valuation_gate` L608: ETF n/a, stock needs fresh eligible stock_value.

### SIG-35 Friction-adjusted return
`signals/friction_edge.py:estimate_friction_adjusted_return` L48-118.
Quantiles q in log returns -> simple `expm1(q)` ([MOD log_to_simple_return]); `cost_fraction = cost_bps/10000`; `net_q = max(-1, q - cost_fraction)` for q10/q50/q90; `return_to_cost_ratio = net_q50 / cost_fraction` (None if cost 0). Fails closed (`unavailable`) when quantiles are unordered/non-finite, horizon not a positive integer, order value <= 0, cost estimate missing/negative/inconsistent (`total_cost_eur` must equal `order_value*cost_bps/10000`) or describes another order size.

### SIG-36 Friction gate (propose-or-hold)
`friction_edge.py:evaluate_friction_gate` L137-197.
```
required = turnover_cost + spread_high + uncertainty_cost          # bps
turnover_cost = max(0, total_cost_bps - spread_bps) ; spread_high = upper end of spread_range when larger
net = expected_benefit_bps - required ; propose = net > 0   (status pass / blocked)
```
Size-neutral cost (order value 0 or mismatched) or any non-finite input -> `unavailable`, no proposal.

### SIG-37 Friction edge proxy (display)
`friction_edge.py:estimate_friction_edge` L200-242.
`gross_bps = max(0, (score_10 - 5)*25)`; `vol_penalty_bps = 20*volatility`; `net_bps = gross - vol_penalty - cost_bps[scenario]`; `ratio = net/cost` (None if cost 0); scenario in {low, base, high}. Research display only; invalid input -> N/A.

### SIG-38 Strategy templates
`signals/strategy_templates.py` (registry `configs/strategy_templates_v1.yaml`, scope `configs/strategy_scope.yaml`).
Nine template ids: etf_dual_momentum, trend_following, defensive_rotation, stock_quality_momentum, stock_value_momentum, low_volatility_watchlist, dividend_quality_watchlist, news_context_watchlist, manual_custom_score_blend; forbidden types martingale, grid, rl, rl_agents, reinforcement_learning (raise). Every template must be `execution_allowed: false`, carry a canonical benchmark, a profile from `strategy_scope.yaml` and a matching sha256 `definition_hash`. Match rules (`_template_matches` L298): etf_dual_momentum = ETF/fund with canonical momentum weight > 0 (needs >= 181 price rows) and trend weight > 0 (>= 200 rows); trend_following = ETF/fund/stock with canonical trend; defensive_rotation = regime text contains defensive/risk_off; stock_quality_momentum = stock with quality-momentum composite > 0 and all momentum readings > 0; stock_value_momentum = stock with positive momentum and value > 0; low_volatility_watchlist = 0 < volatility <= 0.25; dividend_quality_watchlist = dividend > 0 and quality > 0; news_context_watchlist = news present (context only); manual_custom_score_blend = score > 0. Matching requires `known_at` and `available_at` both <= decision time (no look-ahead; later price rows are dropped).
Score-card labels (`strategy_template_labels` L406): dual_momentum_etf = ETF with momentum >= 6.5, trend >= 6.0, relative_strength >= 5.5, risk >= 5.0; quality_momentum_stock = non-ETF quality >= 6.5, momentum >= 6.0, trend >= 5.5; value_momentum_stock = value >= 6.5, quality >= 5.0, momentum >= 5.5; defensive_watch = evidence >= 5.0 and (regime text defensive or risk/friction < 5.0); else no_template.

### SIG-39 Quality-momentum reference strategy
`signals/quality_momentum.py:build_quality_momentum_frame` L45-139, `quality_momentum_weights` L142-162 (version `quality_momentum.v1`).
```
momentum_raw = 0.15*m20 + 0.35*m60 + 0.35*m120 + 0.15*m180   (FEA-06 momentum; all four needed)
quality fields: profitability, growth, shareholder_return (higher better), leverage (lower better)
rank_f = percentile rank within sector (average ties), leverage ranked descending
quality_score = mean(rank_f over 4 fields) ; momentum_score = percentile rank of momentum_raw across all eligible
composite = (quality_score + momentum_score)/2
weights = score_i / sum(score_j) over status=="available" (long-only; all zeros if evidence fails closed)
```
Eligibility: official source authority only ({official, official_filing, official_regulator, sec, sec_edgar, esef, issuer, issuer_document}); filing availability timestamp must be known at the decision time (fields tried in order available_at, availability_date, published_at, publication_date, filing_date); not stale/invalid (`assess_fundamental_row`); sector label present; >= 2 sector peers (else `unavailable_insufficient_sector_peers`); execution-authority metadata rejected. Ranking evidence only; never an order.

### SIG-40 Model-evidence readiness labels
`simple_scores.py:_model_readiness` L4076, `_model_authority_label` L4103.
A model component counts as available only if single, key in {baseline, timesfm, toto}, source id equals the registered one, status ok, freshness ok, dated, no conflict, score_10 in [0,10] and raw in [-1,1]. Status unavailable / partial / available; label `Independent AI confirmation available` (timesfm and toto), `Partial AI forecast evidence`, `Model evidence: baseline only`, `Model evidence unavailable`.


## Data layer: price validation, adjustments, FX, provider discrepancies (DAT)

Package `src/etf_cockpit/data/` (116 files, 74.6k lines). Rules that hold across the layer: prices are adjusted total-return based; every observation carries a knowledge time (`known_at` / `available_at` / `ingested_at`) and is selected as of a decision time; conflicts and gaps give `unavailable` / `quarantined` / `block` plus a reason, never a filled value; stores are append-only with SHA-256 checksums; result objects carry `execution_allowed=false`. Cards DAT-01..14 are below; DAT-20..99, STK and FND cards follow in the next data sections.

### DAT-01 Price frame validation
`data/validation.py:validate_prices` L149-396. Callers: `application/data_service.py:DataService.validate_prices` L740 (used by signal_service, snapshot_builder, mcp views), `signals/simple_scores.py` L846 [SIG-13], `backtest/engine.py` L2368, `data/duckdb_store.py` L372, `application/score_backfill.py` L702, `application/universe_fetch.py` L449.
Input columns `REQUIRED_PRICE_COLUMNS`: date, etf_id, open, high, low, close, adjusted_close, volume, currency. as_of default = latest date; rows after as_of: warning `future_dated_rows`, ignored. Equal duplicate (etf_id, date) rows collapse (warning `duplicate_rows`); different values: block `conflicting_duplicate_rows`.
Per instrument (age = Mon-Fri days in (latest, as_of], `_business_days_between`):
- block `stale_data` if age > 10 (`block_stale_business_days`); warning `stale_data_warning` if age > 3 (`warning_stale_business_days`); `max_stale_business_days` overrides block and caps warning.
- block `insufficient_history` if rows < 252 (`min_history_days`).
- block `invalid_ohlc` [DAT-02], `missing_adjusted_close` (NaN or <= 0), `missing_currency`, `mixed_currency` (minor units GBp, GBX, ILA, ZAc stay distinct from GBP, ILS, ZAR), `negative_volume`, `invalid_price_values` (non-finite in the 6 numeric columns), `invalid_dates`, `missing_etf_id`.
- warning `missing_trading_days` if expected sessions missing > 5 (listing exchange calendar when it resolves, minus exceptional closures of `configs/market_calendar_corrections.yaml`; else Mon-Fri fallback).
- warning `return_outlier`: r = diff ln(adjusted_close); m = rolling median_60(r) (min 30); MAD = rolling median_60(|r - m|) (min 30); sigma = 1.4826*MAD (0 -> NaN); flag if |r - m| > 8*sigma within the last 312 sessions (`PRICE_WARNING_LOOKBACK_SESSIONS` = 252 + 60).
- warning `zero_volume`: volume 0 or missing in the last 312 rows.
Empty frame / missing columns / no rows at as_of: block `empty_prices` / `missing_columns` / `no_prices_at_as_of`. `with_metadata=False` returns issues only; metadata staleness uses [DAT-04].
Feeds: `DataQualityReport` (issues + metadata) -> data-quality component [SIG-13], UI data health, refresh and backtest gates.

### DAT-02 Impossible-OHLC mask and import quarantine
`data/validation.py:invalid_ohlc_mask` L62-72; `data/price_quarantine.py:quarantine_invalid_ohlc` L34-53, `quarantine_invalid_adjusted_close` L13-31.
bad = open<=0 | close<=0 | high<=0 | low<=0 | high<low | high<max(open,close) | low>min(open,close).
Import: bad rows are split off (reason `invalid_ohlc`) into a quarantine frame; the clean frame is re-hashed [DAT-04]. An instrument with ANY adjusted_close NaN, non-finite or <= 0 is rejected whole (reason `invalid_adjusted_close`). Validation re-checks stored data as block `invalid_ohlc` [DAT-01].

### DAT-03 Holdings validation
`data/validation.py:validate_holdings` L399-606, `_fx_lookup` L622-636, `_holding_currency` L609-619.
Columns: as_of_date, etf_id, units, market_price, market_value_eur, current_weight, source. No rows: warning `empty_holdings` (watchlist mode, owner decision 2026-10-11).
Value check: expected = units * market_price * price_scale * fx; price_scale = 0.01 for a minor-unit quote label (GBp, GBX, ILA, ZAc) else 1; fx = 1 in the base currency (EUR) else the dated cross rate [DAT-09] of the newest FX day known by the as-of date. tol = max(1.0, 0.01*|market_value_eur|); |expected - value| > tol = warning (`holding_value_mismatch` / `holding_fx_value_mismatch`), block if > max(5.0, 0.05*|value|). FX age (weekdays): > 10 block `stale_fx_rate`, > 3 warning; no rate = block `missing_fx_rate`.
Weights: current_weight > min(max_single_etf_weight, etf.max_weight) = warning `current_concentration_violation` (context, not a block; limit default 0.35 in `core/config.py:PortfolioLimits`, config `configs/risk_limits.yaml`); sum(w) > 1.005 = block `holdings_weight_above_100`; implied cash = max(0, 1 - sum(w)); warning `cash_minimum_breached` when implied cash + 0.005 < max(targets.cash_min_weight, limits.cash_min_weight) (defaults 0.02); |w_i/sum(w) - value_i/sum(value)| > 0.02 = warning `holding_weight_value_mismatch`.
Other blocks: non-finite numeric columns, duplicate ETF, ETF not in the universe, units/value/weight < 0, price <= 0, missing currency, future snapshot date. Snapshot age in calendar days (kind etf_holdings): <= 60 ok, <= 180 warning `stale_holdings_warning`, > 180 block `stale_holdings` [DAT-04].
Feeds: portfolio valuation and constraint checks [PRT]; UI data health.

### DAT-04 Staleness tiers and content checksum
`data/provenance.py:price_staleness_status` L94-99, `calendar_staleness_status` L102-117, `sha256_dataframe` L21-56, `metadata_from_frame` L120-145.
Price and FX age in weekdays: <= 3 ok, <= 10 warning, > 10 block. Calendar-day tiers: etf_factsheet <= 45 ok / <= 120 warning / else block; etf_holdings <= 60 / <= 180 / else block; manual_news = `dated_only`; other kinds `unknown`.
Checksum = SHA-256 of the frame as CSV (columns sorted, no index, every cell `astype(str)`); empty frame = sha256(b"empty"); rows hashed in chunks of 500,000; cell text formatting by Rust kernel `etf_kernels.csv_rows` [RST-12], byte-identical to pandas. Each stored dataset's `DatasetMetadata` carries checksum, `ingested_at` (UTC now), `as_of_date`, staleness status and age.

### DAT-05 Total-return adjustment (price return, income, total return, adjusted close)
`data/market_adjustments.py:apply_total_return_adjustments` L871-1174; `_applied_date` L732, `_chain_index_by_day` L1216-1229, `CorporateAction` L143-247. Raw closes are never modified (`raw_close` stays).
For candle day t after the first, with the actions applied on t that are known by the row's `known_at` (candle-date start if none):
```
q_t = prod(quantity_factor)  (split ratio, else 1);   c_t = sum(amount * (1 - withholding_rate))  over cash actions
P_ref = previous trading day's raw close in the row's as-known vintage path
price_return_t       = P_t*q_t / P_ref - 1                      (cash excluded)
local_total_return_t = (P_t*q_t + c_t*q_t) / P_ref - 1          (cash is per share held at the ex-date open, after that day's split)
price_return_index   = 100 * prod(P_t*q_t / P_ref)
total_return_index   = 100 * prod((P_t*q_t + c_t*q_t) / P_ref)
adjusted_close       = total_return_index * (first raw close of the row's own snapshot) / 100     # price_adjusted_close likewise from the price index
```
Totals: price_return = idx_price_last/100 - 1; total_return = idx_total_last/100 - 1; income_return = sum over final days (income_t * cumulative q) / first raw close; applied_ratio = product of in-range split ratios. Applied date = ex-date (`event_at = ex_date or effective_at`); cash-only actions under `cash_on_payable_date` use `payable_at`. Conventions: reinvest_on_ex_date (default), cash_on_payable_date, price_plus_reinvested_income, split_adjusted.
Cash classes: income = dividend, cash_dividend, capital_gain, distribution, coupon, interest, accrued_settlement, recovery; principal = principal_redemption, redemption, call, put, amortisation, tender; default = credit_loss; others non-cash. Validation: ratio > 0 and finite, amount >= 0 (> 0 for cash types), withholding in [0, 1], split ratio != 1, cash needs a 3-letter currency (minor-unit codes rejected).
Edge: provider conflict [DAT-06], action on a day with no candle, action currency != price currency (or price currency unknown or mixed), action not visible by the applied day's last vintage, missing prior vintage: status `quarantined` or `unavailable`, the affected basis (price or total) NaN, `raw_close` kept. Same (day, known_at) key with a different close: `quarantined`. Actions on or before the first candle or after the last: ignored with a warning. Exact total loss (last close 0) is allowed. Undated price list: ratio = prod(split ratios); adjusted = P/ratio except the last; price_return = P_last*ratio/P_0 - 1; total_return = (P_last*ratio + net cash)/P_0 - 1; income and total withheld when a split and cash coexist (AUD-012.c).
Feeds: `adjusted_close` is the series for returns, volatility, momentum, features and backtests [FEA-01..], [BKT].

### DAT-06 Provider reconciliation of corporate actions and FX quotes
`data/market_adjustments.py:_resolve_actions` L762-820, `reconcile_provider_observations` L632-656, `_authority_rank` L1327.
One event may come from several providers. Rows with the same provider id (action_id, action_type) that disagree: disputed, quarantined whole. Group key: split = (instrument, ex-date); other = (type, instrument, ex-date, currency). Per provider the sorted claims (cash_amount, quantity_factor, withholding_rate) must match across providers in count and within rel = abs = 1e-8 (`discrepancy_tolerance`); a split compares the ratio only. Agreement: one provider's claims are used, never summed; selected source = best authority rank (official 0, regulated 1, broker 2, provider 3, manual 4, unknown 9), then source_id. Disagreement: quarantine, warning `quarantined_action:<id>`, basis NaN [DAT-05]. FX quotes reconcile on the same pair and valuation time with rate within relative 1e-8.

### DAT-07 Adjustment identity check
`data/market_adjustments.py:reconcile_adjustments` L1256-1301.
expected = (raw_close*q + security_cash_flow*q)/P_ref - 1; residual = |local_total_return - expected| per row; max residual must be <= 1e-10 (`tolerance`) else status `quarantined` (`adjustment_identity_residual`). Undated list form: expected_i = P_i/ratio (last unchanged) vs stored adjusted, tolerance 1e-10. Missing columns or non-finite returns: `unavailable`.

### DAT-08 FX quote validation and availability stamping
`data/fx_data.py:validate_fx_rates` L122-227, `_fx_rate_consistency_errors` L1076-1123, `_usable_rate` L1152, `stamp_fx_availability` L230, `ecb_publish_time` L248, `_effective_availability` L299-342, `prefer_ecb_rates` L255-273.
Columns: date (as_of_date | date | rate_date), rate (rate | fx_rate | exchange_rate | mid), pair or base_currency + quote_currency (3 letters). Usable rate: finite, >= `sys.float_info.min`, 1/rate also finite and >= float min, not a bool. Per quote day, tolerance `FX_RATE_CONSISTENCY_TOLERANCE` = 1e-6: same-currency rate = 1 (abs); reciprocal quotes |r_AB * r_BA - 1| <= 1e-6 (rel); graph walk assigns relative values and any cycle that disagrees by > 1e-6 is an error ("triangular/cycle quotes inconsistent"). Duplicate (date, pair) = error; quote date after the reference date = error `future-dated`. Age and tiers as prices [DAT-04].
Availability: `available_at` = quote date 23:59:59 UTC for an unrevised market close (`market_close_unrevised`); = ingestion time for a day still open at fetch (`live_ingestion`); = 16:00 Europe/Berlin of the quote day for ECB reference rates (`ecb_publication`). Fail-closed checks: available_at parses, basis known, available_at <= ingested_at, not earlier than close or publish time, quote date <= available date, a basis without a time is rejected; legacy rows use ingested_at.
Store rule: one rate per (quote day, currency vs EUR); an ECB row replaces other-source rows of the same key.

### DAT-09 Point-in-time FX snapshot and cross rate
`data/fx_data.py:build_fx_rate_snapshot` L402-503, `fx_cross_rate` L506-573, `major_currency` L576.
Eligible rows: quote day <= min(decision date, knowledge date) and available_at <= knowledge cutoff (date-only cutoff: available strictly before that date). Snapshot day = newest eligible day (with `currency`: newest eligible day that quotes it; all rows of that day kept); validated by [DAT-08]; age = weekdays(day, decision date); `available` only when the tier is ok (<= 3 weekdays). Missing frame, dates, ingested_at or an invalid cutoff: unavailable with a reason.
Cross rate base -> quote: same currency = 1.0 (identity, non-executable); else shortest path by breadth-first search over legs (direct rate or 1/rate), product of leg rates; every equal-length path must agree within 1e-6 (rel) or the result is None. Rates are reference quotes, never executable.
Feeds: [DAT-03] holdings value, [DAT-12] EUR rate book.

### DAT-10 Authority-ranked FX cross with revisions
`data/market_adjustments.py:derive_fx_cross` L1381-1515, `_dated_candidates` L1331, `_select_fx_edge` L1345, `_current_fx_lineage` L1366.
Keep the latest revision per (observation_id, source_id) known at the cutoff. Candidates per pair: status active, valuation_at <= target, available_at (or known_at) <= decision time; the newest valuation instant must be within `max_age_days` = 3 of the target; all quotes of that day stay. Edge rate: best authority rank (official < regulated < broker < provider < manual), then latest instant; quotes of that class must agree within rel 1e-6 (`tolerance`) else `conflicted_fx_sources`. Label: executable if all quotes are executable, reference if any is reference, else indicative.
Graph: each edge both ways (rate, 1/rate); breadth-first paths of up to 4 currencies, all legs on one valuation date; among paths of the latest valuation date pick the shortest, then lowest summed authority rank, then fewest inversions; other comparable paths must match within 1e-6 else `triangular_inconsistency` (quarantined). base == quote = 1.0. Output `FXRateResult` (rate, path, source ids and checksums, label); failures carry discrepancy codes.

### DAT-11 Currency-translated return
`data/market_adjustments.py:selected_currency_return` L1542-1667.
output = (1 + local) * (1 + fx) - 1 with fx = end_rate/start_rate - 1; rates from [DAT-10] at the transaction time (default: earliest derivable FX date) and the valuation time, each with its own decision cutoff; residual = output - (local + fx + local*fx) is reported. Base == output currency: fx = 0, no FX evidence needed. local < -1 or fx <= -1 raise; no store: `FX_SOURCE_UNLINKED`; no quotes `FX_MISSING`; stale `FX_STALE`; conflict `FX_CONFLICTED`; valuation before transaction raises. `execution_allowed=false`.

### DAT-12 EUR rate book (currency -> EUR per session)
`data/fx_data.py:EurRateBook` L594-838 (`series` L703, `_read_rate` L751, `identity` L689).
Rows known by `known_by` (cutoff rule of [DAT-09]). For session s and currency c: latest quote day <= s; if that day is not s and its age (weekdays) leaves the ok tier (> 3) the rate is unavailable with a reason; a day without a quote of c falls back to the previous day; rate = `fx_cross_rate(day snapshot, c, EUR)` (EUR per one major unit); minor-unit labels map to the major (GBp -> GBP). EUR = 1.0; unknown currency = NaN with a reason; 1 is never assumed for a foreign currency; a duplicate or contradictory quote day is unavailable. `identity(start, end)` = SHA-256 of the known rows from start - 10 days (`_FX_LOOKBACK_CALENDAR_DAYS`) to end.
Feeds: `features/feature_pipeline.py:eur_basis_prices`, portfolio currency projection, backtest.

### DAT-13 Cross-provider OHLCV discrepancy report and candle quality cap
`data/ohlcv_discrepancy.py:build_discrepancy_report` L445-699, `compute_candle_quality_cap` L324-362, tolerances L39-51. No caller inside `src` (diagnostic API; grep verified).
Per date and field: diff = |a - b| / max(|a|, |b|, floor); tolerance close 0.005 and adjusted_close 0.005 (floor 1e-9), volume 0.05 (floor 1.0); split factor |a - b| > 0.001; dividend |a - b| > 0.01; currency unit mismatch (GBp != GBP); date in one provider only = `missing_bar`; a field supplied by one provider only = `missing_field` (reported once); symbol mismatch = `provider_symbol`; non-finite values always count. Nothing is filled or overwritten.
cap = 1 if no discrepancy; else penalty = sum of field weights (split_factor, provider_symbol 0.30; close, adjusted_close, currency 0.15; missing_bar 0.10; volume and other 0.05); date_ratio = min(1, distinct discrepancy dates / dates compared); reduction = min(1, max(0.05, penalty * max(0.5, date_ratio))); cap = round(max(0, 1 - reduction), 4); a discrepancy never leaves cap >= 1 (0.95).

### DAT-14 OHLCV provider normalisation
`data/ohlcv_discrepancy.py:normalise_ohlcv` L160-291, `_identity_column` L140.
Maps provider columns to `CANONICAL_OHLCV_COLUMNS` (date, open, high, low, close, adjusted_close, volume, split_factor, dividend, currency, provider_symbol, source, is_adjusted) through `_COLUMN_ALIASES` (Adj Close | adjClose | adj_close -> adjusted_close; Stock Splits | splits | splitFactor -> split_factor; Dividends | divCash -> dividend). Several source columns for one target must be equal or it raises. Missing numerics stay NaN; a missing adjusted close is never replaced by close; yfinance split 0.0 = ratio 1.0. Mixed currency or symbol values in one series, or same-date rows with different content: `OhlcvNormalisationError`; identical duplicates collapse; intraday stamps kept (UTC). `is_adjusted` parsed from flags (unknown = NA) or inferred from an adjusted-close column.


## Data layer: calendars, storage, point-in-time, identity, quality (DAT)

Package `src/etf_cockpit/data/`. DAT-01..13 are in the data-equations part. Stores are local, append-only or generation-based with SHA-256; `execution_allowed=false` in every record.

### DAT-20 Market phase of a listing
`data/market_calendar.py:MarketCalendarService.market_state` L381-523 (`market-calendar.v1`, lib `exchange_calendars`).
```
t = decision_time (UTC); local_date = t in listing.timezone
unavailable if: listing unknown at knowledge_cutoff | local_date outside [valid_from, valid_to) | MIC calendar name != calendar_id | calendar or correction tz != listing.timezone
no session row or closure correction -> closed
phase: opening_auction (open-A_o <= t < open) | closing_auction (close-A_c <= t < close) | open | break | pre_open | post_close
next_decision = t if open or auction; break_end if break; open if pre_open; else next_open (<= 370 steps)
```
Params: auction minutes per listing (default 0, max `MAX_AUCTION_MINUTES=60`). Corrections (`exceptional_closure`, `modified_session`) apply iff `known_at <= knowledge_cutoff` and `valid_from <= session_date`; highest revision wins. Edge: failure gives `certification="unavailable"` plus `reason_code`; never an assumed open session.

### DAT-21 Staleness in expected sessions
`market_calendar.py:MarketCalendarService.assess_staleness` L525-652.
```
closes = session closes in [observed_date, assessed_date] (listing tz) minus closures, modified closes applied
elapsed = #{close : observed_at < close <= assessed_at} ; "fresh" iff elapsed <= maximum_expected_sessions
```
Params: `maximum_expected_sessions >= 0` (caller); lookback <= `MAX_STALENESS_LOOKBACK_YEARS=15`. Edge: naive times, `assessed_at < observed_at`, negative max raise `MarketClockError`; unknown calendar gives `status=unknown`, `elapsed=None`. Feeds `provenance.calendar_staleness_status` [DAT-04].

### DAT-22 Business-day conventions, settlement date, ex-date
`market_calendar.py:adjust_business_day` L679, `settlement_date` L711, `adjust_settlement_business_day` L754, `ex_date` L810.
Conventions: unadjusted, following, modified_following, preceding, modified_preceding; one day per step, <= 370 days else `MarketClockError`. Modified: if the month changes, walk the other way from the original date. `settlement_date` = following-adjust(trade) then +N settlement business days; `ex_date` = following-adjust(entitlement) then -k settlement days. Settlement days use `SettlementCalendarEvidence`, never trading hours.

### DAT-23 Year fraction
`market_calendar.py:MarketCalendarService.year_fraction` L833-869.
```
ACT/360 = days/360 ; ACT/365F = days/365 ; 30E/360 = (360 dY + 30 dM + min(d2,30) - min(d1,30))/360
30/360-US: d1=30 if d1==31 or last day of Feb; d2=30 if (d2==31 and d1==30) or both last Feb day; (360 dY + 30 dM + d2 - d1)/360
ACT/ACT-ISDA = sum over calendar-year pieces of days_in_piece / (366 if leap else 365)
```
`end < start` gives the negative of the swapped result.

### DAT-24 Price month store
`data/duckdb_store.py:price_manifest_payload` L69, `write_price_part` L148, `price_store_index` L431, `load_prices` L484, `_read_price_months` L239. Storage is pyarrow Parquet, not DuckDB.
Dir `data/validated/prices/prices_daily/`: one immutable part `<YYYY-MM>.<generation>.parquet` per month (sorted by id, date; `PRICE_ROW_GROUP_ROWS=10_000`). `manifest.json` is the commit point `{generation, digest, rows, months{m:{file,rows,sha256}}, schema}`; `digest = sha256(join(f"{month} {sha256}\n"))`; `manifest.previous.json` = rollback. One writer (guard file, wait 900 s). Equal-hash parts are not rewritten; a row without a valid date raises before any write.
Read: manifest parts only, pruned by month and row group; synthetic sources dropped unless `data.allow_synthetic_sample_data`; no data gives an empty frame `status=unavailable` (no zero-fill).

### DAT-25 Per-bar availability stamps
`data/import_pipeline.py:stamp_price_availability` L78, `_stamps` L96.
```
key = (instrument, session date)
new bar:     ingested_at = known_at = retrieved_at ; available_at = min(session 23:59:59 UTC, retrieved_at)
revised bar: same, available_at = retrieved_at ; unchanged bar keeps stored stamps
revised <=> open, high, low, close, volume, currency, is_adjusted, dividends, stock_splits or capital_gains differ (rtol 1e-9)
            or the one-session gross adjusted_close return differs (rtol 1e-6)
```
`actions_evidenced` is True only for downloads that requested actions. A restated adjusted history gets a new `available_at`, so earlier replays do not see it.

### DAT-26 Reconstructed point-in-time availability
`import_pipeline.py:reconstructed_price_availability` L149 (`pit_basis="reconstructed"`, OD-1 = b, ADR-0003).
Read time only: `known_at' = available_at' = min(stored stamp, session 23:59:59 UTC)`; empty or naive stamps become the session close. Stored stamps unchanged. Proof for history only; promotion needs forward confirmation [DAT-54].

### DAT-27 Price import commit and rollback
`import_pipeline.py:commit_price_import` L246, `_commit_months` L353, `rollback_latest_price_import` L495.
Under the writer guard: `generation = old+1`; per month (<= 4 parallel) restamp [DAT-25], write a part only if bytes change. `replace_ids=None` = whole store, else delta upsert. Commit point = one atomic group (metadata, previous manifest, manifest); unreferenced parts deleted. Rollback swaps manifest and previous manifest under a new generation; none available raises `FileNotFoundError`.

### DAT-28 Bitemporal append rules
`data/bitemporal.py:BitemporalStore.record_observation` L103-239 (table `bitemporal_observations`).
```
observation_id = sha256(canonical JSON of dataset, entity, stable_id, source, revision, value, valid_from/to, published_at, available_at, observed_at, ingested_at, source_checksum, confidences, status)
reject: no available_at | checksum not 64 hex | revision < 1 | valid_to <= valid_from | published_at or observed_at > available_at | NaN/Inf | naive timestamp | bad confidence or status enum
default: revision must exceed max for (dataset, entity, stable_id, source); available_at must not go backwards
```
SQL triggers abort UPDATE and DELETE; `UNIQUE(dataset, entity, stable_id, source, revision)`. Retraction and supersession append rows (revision+1).

### DAT-29 Bitemporal as-of selection
`bitemporal.py:BitemporalStore.as_of` L267-342, `vintage_manifest` L344.
```
known: available_at <= t AND timezone_confidence != 'unknown'
per (entity, stable_id, source): highest known revision (a known retraction removes it and older ones)
across sources: max (available_at, revision, observation_id); status=active only
valid time AFTER selection: valid_from <= t < valid_to (None = open); no fallback to an older vintage
vintage hash = sha256(json{dataset, t, sorted ids, sorted source_checksums})
```
`effective_validity=False` keeps announced, not yet effective items.

### DAT-30 Transactional store (SQLite): revisions and tombstones
`data/local_storage.py:TransactionalStore.put_in_transaction` L1312, `put_many_cas` L1444, `delete` L1516; `connect_storage` L113; `STORAGE_SCHEMA_VERSION=8`.
`data/storage/cockpit.sqlite3`: WAL, `BEGIN IMMEDIATE`, `busy_timeout 30000`; table `transactional_records(entity_type, entity_id, payload_json, revision, created_at, updated_at, deleted_at)`; canonical JSON, no NaN.
```
put: revision' = current+1 (0 if new); expected_revision != current -> StorageRevisionConflict
immutable put: same content returns stored; different -> conflict; soft-deleted -> StorageTombstoneConflict
put_many_cas: all expected revisions checked before any write ; delete: soft, revision+1 ; later put clears it
```
Migrations 1..8: records, analytical catalogue [DAT-32], bitemporal, durable jobs, double-entry ledger (balanced postings), entity-scoped bitemporal key. Newer schema raises `StorageSchemaError`. Layout [DAT-31]: parquet export `exports/storage/transactional_records.parquet`, analytics `data/analytics/<dataset>/<generation>.parquet`.

### DAT-31 Storage layout
`local_storage.py:StorageLayout` L39. `data/storage/cockpit.sqlite3` (transactional), `data/analytics/` (generations), `data/snapshots`; export atomic, validated, SHA-256 returned.

### DAT-32 Analytical generations: publish, recover, compact
`data/hybrid_platform.py:HybridPlatform.publish_generation` L84-209, `compact_generations` L251, `query_generation` L232, `_recover_pending_generations` L340.
```
frame needs non-empty unique (stable_id, run_id) ; checksum = sha256(parquet bytes) ; same generation, other checksum -> ValueError
2-phase: row 'publishing' -> staging file + publisher lease -> atomic rename -> 'published'
recovery: 'publishing' without live lease is published if file hash == catalogued sha256, else deleted (grace 5 min)
```
`query_generation` re-hashes the file (`StorageIntegrityError`), reads with DuckDB `read_parquet`. `compact_generations(keep_latest=1, confirm=False)` lists; `confirm` verifies hashes then deletes. Backup refuses a failing SQLite integrity check [DAT-47].

### DAT-33 Identity resolution (deterministic, fail-closed)
`data/instrument_identity.py:resolve_identity` L159-393, `_eligible_claims` L579, `_claim_sort_key` L458, `_isin_status` L489.
```
authority rank: official 100, issuer 85, vendor 55, community 25, manual 20, model 0
eligible at t: available_at <= t AND retrieved_at <= t AND valid_from <= effective < valid_to ; missing available_at or valid_from -> error
latest claim per (instrument, object, field, source_id) by (available_at, retrieved_at, revision)
chosen per (object, field) = min (-rank, -revision, source_id, source, value) ; > 1 distinct value -> IdentityConflict (manual review) unless a review names a retained source
isin_status = "verified" iff len 12, first 2 alpha, rest alphanumeric (NO check digit) else "needs_verification"
confidence = "high" iff ticker and isin present and nothing needs review, else "manual_review"
state: quarantined (open conflict) | manual_review | reviewed | resolved
```
Reviews dated after `t` are ignored; input order cannot change the result.

### DAT-34 Metric source-conflict resolution
`data/source_conflicts.py:resolve_conflicts` L157-360, `_quality_eligible` L603, `_within_tolerance` L584, `_apply_reviews` L672.
```
candidates: available_at <= t and as_of <= t ; newest (available_at, revision) per (context, source_id)
context = (instrument, field, period, unit, currency, as_of, valid_from, valid_to) ; > 1 context per field -> block "incompatible_metric_context"
eligible: authority != model ; finite ; freshness not in {stale, block, quarantined, conflicted, unknown} ; strict mode drops {model, community, manual} ; confidence >= minimum (high 1, medium 0.5, low 0.25)
winner = min (-rank, -revision, source_id, source, value) ; within tolerance iff max-min <= max(abs_tol, rel_tol*max|v|)
```
Ladder (first match): missing source_id -> block; missing period/unit/currency/as_of (strict) -> block; no eligible claim -> block; within tolerance -> warn; > 1 eligible values -> quarantine; else warn. Block removes the selection (no zero-fill). Default `MetricPolicy("canonical-metric.v1",1)`: tolerances 0. A review may pick only an eligible claim of a non-blocking conflict. Aggregate = worst of block > quarantine > warn > pass. Feeds [DAT-35].

### DAT-35 Anomaly rules and ledger summary
`data/anomaly_ledger.py:default_quality_rules` L90, `evaluate_record` L130, `_evaluate` L410, `AnomalyLedger.summary` L278.
Rules (severity if failed): `schema.required` block; `numeric.finite` block; `date.continuity` warn; `market.ohlc` quarantine (tol 1e-12); `quantity.nonnegative` block; `context.unit_currency` block; `identity.duplicates_actions` quarantine; `fixed_income.price_invariant` quarantine (|dirty-(clean+accrued)| <= 0.02); `fixed_income.schedule` block; `freshness.asset_liquidity` quarantine (age_days <= 1 liquid, <= 5 illiquid); `holding.balance` block (|total-sum| <= 0.01).
`canonical_eligible` = no quarantine or block finding. Findings and corrections (`reviewed|corrected|rejected`) are bitemporal rows [DAT-28]. `blocked_downstream_count` = unresolved quarantine+block (unresolved = no `corrected` event).

### DAT-36 Identity master: import matching
`data/identity_master.py:IdentityMasterStore._prepare_import` L183-284, `_exact_match_candidates` L633, `_duplicate_conflicts` L686, `resolve` L377 (`identity-master.v1`).
```
no identifiers -> unresolved ; has instrument_id -> resolved
else exact match on unique ids {isin, cusip, sedol, figi, national_security_id, broker_contract_id} against claims known at row.available_at:
  1 instrument -> assigned ; > 1 -> ambiguous, quarantined ; 0 or no available_at -> unresolved
afterwards an identifier held by > 1 instrument -> rows quarantined
```
`resolve` runs [DAT-33] with stored reviews and adds `duplicate_identity` conflicts; no automatic merge.

### DAT-37 Universe membership capture (half-open intervals)
`data/universe_membership.py:_record_capture` L524-680, `_latest_intervals` L702, `_covers` L718 (`data/derived/universe_membership/membership.sqlite`).
```
interval [valid_from, valid_to) covers day <=> valid_from <= day AND (valid_to is None OR day < valid_to)
scopes (configs/universe_membership_v1.yaml): configured, listing:euronext_oslo:all, listing:sp500:all, listing:stoxx600:all
reject: empty payload, duplicate ids, snapshot_date > known_at date ; known_at must advance per scope ; snapshot_date must not go back
open member absent from new snapshot -> new revision valid_to = snapshot_date ; new member -> [snapshot_date, None) ; same checksum -> "duplicate"
```
Revisions append-only; the latest revision known at the cutoff wins. Licensed history (`import_licensed_history`): `valid_to > valid_from`, complete rows not dated after `known_at`. Lineage goes to the catalogue [DAT-51] after the SQLite commit.

### DAT-38 Membership frame as known at a time
`universe_membership.py:membership_frame` L211-317.
Per day: latest self capture known by the cutoff; licensed days only if not self-captured (a complete batch replaces the day). Columns `instrument_id, valid_from, valid_to, known_at, snapshot_date, snapshot_complete` (+ `pit_basis="reconstructed"` for replay readers [DAT-41]).

### DAT-39 Listing history snapshot (replay eligibility)
`data/replay_membership.py:ListingHistory.snapshot` L216-255, `intervals_as_of` L196, `_price_listed` L138 (`replay_listing_membership.v1`).
```
intervals_as_of(t): revisions with known_at <= t, latest per (scope, source, interval)
active(day) = interval covers day AND not past a later closure of the same (scope, instrument)
strict: an id with no listing record is admitted by a genuine bar (non-synthetic, close>0, volume>0) with available_at <= t and busday_count(bar date, day) <= MAX_STALE_BUSINESS_DAYS = 5
mode unverified-delistings adds price-listing evidence; delisting is never inferred
```
Naive time raises; ineligible ids are reported, never silently included. `delistings`: event at `max(valid_to 00:00 UTC, known_at)`. Caveat: the ETF universe comes from current listings (closed ETFs absent).

### DAT-40 Replay preflight
`replay_membership.py:replay_preflight` L337-371.
Returns an error string (else None) if: history empty; `run_completed_at` missing or none known at the cutoff; `membership_policy` differs; key columns missing; knowledge date != `as_of_date`; a scored id has a snapshot `reason`; the benchmark is ineligible on a session or business day. Runs before replay state is written. Caller `portfolio/paper_bots_replay.py` L104 (backfill rows [DAT-42]).

### DAT-41 Reconstructed licensed membership
`replay_membership.py:reconstructed_licensed_rows` L287-307 (OD-1 = b).
Complete snapshots keep stamps. An incomplete licensed interval reads as an open revision known at `min(known_at, valid_from 00:00 UTC)`, then a closing revision at `min(known_at, valid_to 00:00 UTC)`; `pit_basis="reconstructed"`. Strict readers keep stored stamps. Same family as [DAT-26].

### DAT-42 Score history append and backfill store
`data/score_history.py:append_score_run` L189-344, `latest_sparebank_scores` L766; `data/score_history_backfill.py:write_backfill_store` L93, `load_backfill_score_history` L41, `run_content_hash` L70.
```
data/derived/score_history.parquet (+CSV, one atomic group) ; schema "2.0" ; _COLUMNS = 59 fields
0 <= final_combined_score_10 <= 10 else the WHOLE run is rejected (no clamp) ; null score or id rows dropped and counted (complete = rows_dropped == 0)
forced per row: research_promotion_allowed=False, execution_allowed=False
snapshot_hash = sha256(JSON rows sorted by instrument_id) ; same (run_id, hash) no-op ; changed hash replaces the run ; key (run_id, instrument_id)
```
`latest_sparebank_scores`: runs whose `formula_version`/`formula_checksum` equal the current ones, times <= cutoff (a date = end of that day), newest per instrument. Backfill store `data/derived/score_history_backfill.parquet` + eligibility + manifest, separate from live; `provenance` in {`historical_backfill`, `forward_nightly`}; default load = `historical_backfill`.

### DAT-43 Trust artifacts written per score run
`data/trust_artifacts.py:write_trust_artifacts_for_scores` L541-602, `refresh_static_trust_artifacts` L482, `build_score_history_frame` L994.
Run id `score_<UTC %Y%m%dT%H%M%S>_<uuid8>`. Static refresh: provider probes, instrument identity (config claims, then [DAT-33]), score formula registry (`registry_signature` = sha256, immutable after run), version registry, source conflicts (duplicate isin/yahoo_symbol/listing -> quarantine), optional inventories. Then ONE atomic group per directory (parquet + csv): `evidence_ledger` [DAT-44], `score_components`, `score_history`, `score_metric_history`, `feature_drivers`, `correlation_clusters` (window 120, equal weights, top 10), `benchmark_attribution`; then `run_manifest` with 11 dependencies (schema, score-engine-v3, features, gates, universe, targets, risk, costs, model settings, strategy scope, baseline). Dirs `data/clean`, `data/derived`.
History frame: one score per instrument (conflicting duplicates all dropped); rank by (score desc, missing last, id); `execution_allowed=False`. It writes the same `score_history.parquet` as [DAT-42] with another column list: reconciliation not verified.

### DAT-44 Evidence-ledger score eligibility
`data/evidence_ledger.py:ledger_entry_for_component` L89, `_eligibility` L140; `trust_artifacts.py:_component_score_eligible` L845, `_source_authority` L812.
Counts toward a score only if ALL hold (first failure is the reason): finite value; `source_id`; valid `as_of_date`; source available; `as_of <= decision_date`; no `conflict_id`; freshness in {fresh, ok, current, warning}; authority not in {model, community, manual}; quality/confidence None, text in {high, medium, good, ok}, or number >= 0.5. `trust_artifacts` also needs status "ok" and dataset not in {model, community, news, rss, candle}. `executable_authority=False`.
Labels: official_regulator 100, official_filing 95, issuer_document 85, exchange 75, vendor_verified 65, vendor_unofficial 45, manual_context 25, model_advisory 0, unknown 0.

### DAT-45 Freshness labels of a score row
`trust_artifacts.py:_freshness_from_date` L2079, `_price_row_state` L1958, `_score_freshness` L1982.
```
age_days = reference_day - latest_date ; none -> "missing_or_pending" ; unparseable -> "unknown" ; <= 3 "ok" ; <= 10 "warning" ; else "stale_block"
price row: bad date, price missing or <= 0, or age < 0 (look-ahead) -> invalid ; age > 10 -> stale
score: price invalid -> "invalid"; any scored component stale -> "stale"; any partial/warning/unknown/missing -> "partial"
```
`_forecast_status` over {baseline, timesfm, toto}: all scored available, some partial, none unavailable.

### DAT-46 Data-health status rules
`data/health.py:build_data_health` L91-110, `_inspect_file` L170-186, `_inspect_migrations` L270-312, `_inspect_local_storage` L315-368, `_inspect_release_gate` L371-431.
```
file row (first match): absent -> missing ; read error -> corrupt ; required column absent -> schema_mismatch ; no parsable date -> unavailable
  ; latest_date >= as_of - stale_after_days (3) -> healthy else stale
migration: applied == 1..min(version, known), names match, else schema_mismatch ; version > known schema_mismatch ; < known stale
local_storage: SQLite integrity ok -> healthy else corrupt ; release_gate: no failures AND signature "signed" -> healthy else unavailable
```
Datasets: prices (month manifest [DAT-24]), fx, holdings, fundamentals, news, filings, provider probes, score history, forecasts, backtest, macro. Missing is never inferred healthy. `has_failures` = any row not healthy.

### DAT-47 Backup, restore and retention
`data/backup_restore.py:create_backup` L97, `create_incremental_backup` L105-144, `create_encrypted_backup` L147-178, `validate_restore` L181-252, `commit_restore` L276-311, `commit_incremental_restore` L314, `apply_backup_retention` L447-478, `_collect_payloads` L516-570.
Zip with `manifest.json {schema_version, checksums{name: sha256}, excluded}` (+ `incremental, base_manifest_checksum, deleted` for deltas); `manifest_checksum = sha256(manifest bytes)`. Chain: archive k's `base_manifest_checksum` = `manifest_checksum` of k-1; a delta alone is refused; a gap gives `incremental_base_manifest_mismatch`; a tombstone must name an inventoried file. A delta holds only files whose sha256 changed.
Rules: roots `data/ configs/ version/ changelog/` only; `models/`, `exports/` refused; `..`, absolute paths, `:` unsafe; secret names, content and SQLite secrets excluded; `data/private/` only in encrypted backups (Fernet, PBKDF2-SHA256, 390000 iterations, key >= 16 bytes). Restore re-validates, then one atomic group with per-file checksums.
Retention: newest first by (mtime, name); keep `keep=5` (>= 1) of `*.backup` plus every ancestor a kept archive needs.

### DAT-48 Decision journal checksum chain
`data/decision_journal.py:DecisionJournal.create` L396-445, `get` L447-489, `list_entries` L491-528, `supersede` L530-549, `_log_integrity_status` L236-263, `_checksum` L93.
```
checksum = sha256(json(entry minus checksum, sorted keys, compact)) ; schema 1.0 hashes 8 legacy fields only
entries/<id>.json + index.json [{id, created_at, checksum}] + operations.jsonl: ONE atomic group
supersede id = "supersede-" + checksum[:16] ; same replay returns the stored entry
```
Reads fail closed (`JournalIntegrityError`): index missing or malformed, payload missing, checksum mismatch, schema not in {1.0, 2.0}, `decision_state` not in {pending, accepted, rejected, deferred}. `integrity_status`: ok, operations_log_missing (unless pure 1.0 store), operations_log_corrupt, orphan_entries. Export omits `private_notes`.

### DAT-49 Run-to-run change report
`data/run_changes.py:compare_runs` L156-209, `_change_for` L212-360, `select_comparison_runs` L638-651, `run_completion_time` L607-635.
```
score_delta = round(score_now - score_prev, 4) ; rank_delta = rank_now - rank_prev
per dimension: changed | unchanged | unavailable (previous row missing, or either side unrecorded)
dimensions: score, rank, action, warnings, freshness, model_availability, forecasts, news_inventory, backtest_trust, portfolio_risk, lineage ; upstream: source_revisions, classification, policy_versions, portfolio_targets
```
Union of instruments; previous-only = removal. Upstream compares each run's own recorded hashes (no re-derivation). Runs ordered by `run_completed_at` only if one tz-aware instant; latest two by (instant, run_id). Informational only.

### DAT-50 Local alerts
`data/alerts.py:build_alert` L382-421, `evaluate_alerts_as_of` L470-537, `AlertStore.snooze` L662-692, `dismiss` L694-700, `AlertBlockPolicy.blocks` L440.
```
alert_id = sha256(json([alert_type, subject_id, dedupe_key])) ; types: material_score_change, rank_change, news_conflict, stale_data, review_date_arrived (general) | risk_limit_breached, target_drift_exceeded (portfolio) | model_forecast_failure (model)
status at t: available_at > t hidden ; expires_at <= t expired ; dismissed_at <= t dismissed ; snoozed_at <= t < snooze end snoozed ; else active
```
Rules: `occurred_at <= available_at < expires_at`; `execution_allowed` must be false; snooze until in the future and before expiry; writes use revision CAS [DAT-30]. Severity info/warning/critical. No numeric trigger thresholds here (callers set them, not verified). A block policy matches ACTIVE alerts by type, domain or severity; none by default.

### DAT-51 Data catalogue and lineage
`data/catalogue.py:DataCatalogue.register_rows` L235-267, `canonical_inventory` L269-327, `validate` L430-461, `impact_analysis` L463-497, `upstream_snapshot_graph` L510-559.
```
snapshot_id = dataset ":" sha256(rows)[:24] ":" sha256(schema)[:16] ; edge dependency -> snapshot "derived_from" ; impact = all descendants (BFS)
validate fails: snapshot without dataset, schema hash mismatch, missing dependency, cycle, uncatalogued or missing file under data/raw, data/clean, data/derived
upstream status: failed (missing, incompatible, cycle) | degraded (stale) | passed
```
Definitions and snapshots are immutable. Auto-registered files get licence, access class `unknown`, quality `unavailable` (nothing invented). Retention and compaction only list candidates (`deletion_allowed=false`). File `data/catalogue/catalogue.json`. Fed by [DAT-37].

### DAT-52 Universe store: validation, support decision, policy evidence
`data/universe_store.py:validate_universe` L213-276, `support_decision` L1155-1170, `_policy_evidence` L465-530, `_save_universe` L777.
```
support_decision: futures/options -> research_only ; crypto or other type -> unsupported ; ok types {etf, stock, equity, equity_certificate, certificate}
  cadence not in {daily, daily_close, yfinance_now_multi_provider_later, yfinance_only} -> unsupported_frequency ; leveraged or inverse -> supported, score_eligible=false
policy state: integrity error or invalid profile -> manual_review ; no profile -> legacy_unmigrated (schema<3) else unavailable ; version != "investability-v1" stale ; else current
```
Errors: duplicate id/ticker/verified ISIN (cross-tier override only warns), ticker not `^[A-Za-z0-9][A-Za-z0-9._=-]{0,31}$`, verified ISIN not `^[A-Z]{2}[A-Z0-9]{9}[0-9]$` (format only, no check digit), tier not in {primary, secondary, sparebanken}, lifecycle not in {"", delisted, merged}. Save: revision CAS on `configs/universe_store.json` (schema v3), backup, atomic with settings, then membership capture [DAT-37].

### DAT-53 ETF decision cutoff (no look-ahead)
`data/etf_cutoff.py:etf_decision_cutoff` L9-16, `snapshot_etf_cutoff` L19-35.
```
cutoff(timestamp) = UTC timestamp as given ; cutoff(date "YYYY-MM-DD") = date 00:00 UTC + 1 day - 1 ns
snapshot cutoff = first non-null of decision_time, report.decision_time, facts_known_at, benchmark_reference_decision_time, report.as_of_date ; none -> NaT
```
Unparseable gives NaT. Feeds `data/etf_economics.py` L996, `data/fund_holdings.py` L269, `application/etf_economics_view.py` L104.

### DAT-54 Forward evidence diary
`data/forward_evidence_diary.py:ForwardEvidenceDiary.record_observation` L476-513, `update_outcome` L515-559, `list_entries` L561-572.
Immutable observation (tz-aware times, 1..128 unique ids, manifest of 64-hex hashes, `proposal_outcome` in {not_proposed, observation_only, paper_proposed, paper_accepted, paper_rejected, cancelled, expired}, `execution_allowed=False`). Outcomes are versions `<obs>-outcome-<n>`, status in {pending, available, unavailable, stale, conflicted}; version 1 is `pending`. `update_outcome` refuses `pending`, needs `outcome_as_of >= manifest.as_of`, <= 64 finite metrics. Observation, outcome, index and log go out in ONE atomic group; reads verify every checksum. Supplies the forward confirmation reconstructed PIT needs [DAT-26].

### DAT-55 Universe import dry run
`data/universe_import.py:dry_run_universe_import` L561-702, `_identity_from_row` L489-523, `_identity_keys` L478-486.
No network. Sources csv, xlsx (caps: 32 MiB, 100000 rows, 512 columns, 1000000 cells), paste, provider. Per row, first match: delisted, inactive, unresolved_identity, unsupported ([DAT-52]), duplicate; secondary lines kept with a warning.
```
identity ladder: canonical id > verified ISIN > ticker@MIC > provider:symbol > unique ticker via identity index > ticker_ambiguous | ticker_unresolved | missing_identity
duplicate keys: id:<id>, isin:<verified>, provider:<p>:<symbol>, else ticker:<t>
```
ISIN status `verified` only if the format is valid and flagged verified, else `needs_verification`. Manifest and resume state persist locally; nothing enters the universe until saved [DAT-52].

### DAT-56 Source tiers and export permission
`data/source_policy.py:SourcePolicy.cache_status` L45-58; `data/legal_terms.py:LegalTermsRegistry.export_permission` L85-92, `LegalTermsEntry.export_decision` L39-46.
Tiers: mandatory-compatible {local_user_import, official_bulk, official_cached_api}; optional {best_effort_unofficial, optional_commercial}. Cache: outside root `invalid_path`; non-empty `available`; else `missing`.
```
export_decision: audit* -> audit_export ; redistribution|share -> redistribution ; cache -> permitted_cache or "prohibited"
permission: unknown entry "prohibited" ; "user_responsibility" without user_owned "prohibited_without_permission" ; can_export iff {allowed, allowed_with_attribution}
```

### DAT-57 Privacy redaction and deletion
`data/privacy.py:classify_field` L47, `redact_private_fields` L52-66, `delete_private_data` L84-116.
Private field = name in {api_key, access_token, authorization, client_secret, credential(s), password, private_key, private_note(s), recovery_key, secret(s), token} or containing secret, password, token; dropped recursively, credentials scrubbed in text. Private export needs `confirm_private`. Deletion needs the exact text `DELETE PRIVATE DATA`, refuses links or paths outside the root, removes only `data/private/`.


## Data sources, core settings and document parsers (DAT/CORE/PAR)

Packages `src/etf_cockpit/data/` (providers, macro, fixed income, imports), `core/`, `parsers/`. Rule for all provider and import code: a missing answer is `unavailable`/`failed`/error text, never a filled value; records carry `execution_allowed=false`.

### DAT-60 ECB overnight rate availability (EONIA/€STR splice)
`data/ecb_cash.py:parse_ecb_rate_csv` L42-69, `splice_overnight_rates` L72, `fetch_overnight_rates` L79.
EONIA `EON/D.EONIA_TO.RATE` for `rate_date < 2019-10-01` (`ESTR_START`), €STR `EST/B.EU000A2X2A25.WT` from it. Blank value skipped (never filled); duplicate days or wrong series KEY -> `ValueError`; rows after the fetch date dropped.
`available_at`: €STR day t = 08:00 Europe/Berlin of the NEXT row's day; EONIA = day t 19:00 Berlin. If NaT (last €STR row) or later than fetch time: `available_at = fetched_at`, basis `LIVE_INGESTION`. Output `data/reference/ecb_overnight_rates.{parquet,json}` (sha256 manifest, atomic group); blocked by `legal_terms_block("ecb")`.
Feeds: [DAT-61].

### DAT-61 Forward cash return (rank-validation cash comparator)
`data/ecb_cash.py:forward_cash_returns` L113-153.
For decision session i: `start = s[i+delay]`, `end = s[i+delay+holding]`. Rate r_k (percent) applies from its day to the next rate day: `net_return = prod_k (1 + r_k/100 * days_k/360) - 1`, `days_k` = calendar days of rate k inside [start, end] (ACT/360, compounded per rate period).
Params: `MAX_RATE_GAP_DAYS = 5`. Edge: gap > 5 days, series ending before `end`, or no rate on/before `start` -> NO row (never zero). Columns: `decision_date, net_return, forward_window_start/end, currency=EUR, comparator_id=ecb_overnight_cash, return_basis=simple_total_return, source`. Replay uses a row only when its window equals the stock return window.

### DAT-62 Curve interpolation (bounded, no extrapolation)
`data/macro_warehouse.py:interpolate_curve` L587-616.
Tenor not finite or <= 0 -> unavailable; `extrapolation_allowed=True` -> error; tenor outside [t_first, t_last] -> `outside observed coverage`. Exact hit returns y. Policy `none` without hit -> unavailable. Policy `linear`: `w = (t - t_l)/(t_r - t_l)`, `y = y_l + w*(y_r - y_l)`. Other policies rejected. Rates are decimals.

### DAT-63 Point-in-time curve read
`macro_warehouse.py:MacroWarehouse.curve_rate` L1308-1553; `_validate_curve` L491; `_validate` L296.
Every failure returns `status=unavailable` + reason. Gates in order: stored history integrity; rows with `available_at <= cutoff` AND `ingested_at <= cutoff`; `curve_id` identity; availability and timezone confidence `exact`; `published <= available`; latest `observed_at` snapshot only; one metadata signature; `curve_point_count == len(rows)`; unique tenors; `reinvestment == reinvested_income`; `freshness == freshness_status`; official lineage (`source_authority in {official_regulator, official_public_file}`, terms, methodology, 64-hex checksum); then [DAT-62]. Ingest also needs curve type in {spot, par, forward}, interpolation in {linear, none}, compounding in {annual, continuous, simple}, day count in {ACT/360, ACT/365F, ACT/ACT-ISDA}, explicit-offset times with `effective <= available <= ingested`.
Feeds: [DAT-64].

### DAT-64 Risk-free proxy mapping and cash comparison
`macro_warehouse.py:risk_free_rate` L1555-1616, `cash_comparison` L1618-1705, `load_risk_free_proxy_mappings` L437 (`configs/risk_free_proxies.json`, shipped `mappings: []`).
Match: same `currency` and `minimum_horizon_years <= horizon <= maximum_horizon_years`; 0 or >1 matches -> unavailable. Try `curve_id`, then `fallback_curve_ids`; accept the first `available` curve with `freshness == freshness_status == fresh` and equal currency; result carries `fallback`, `fallback_from`. `cash_comparison` tries day counts ACT/365F, ACT/360, ACT/ACT-ISDA: horizon = `year_fraction(start, end, day_count)`, the curve's `day_count` must equal it, cutoff = `period_start_knowledge_cutoff(start)`, then `features.cash_comparison.build_cash_comparison` on adjusted prices. `issuer_credit_curve` is always unavailable.

### DAT-65 Macro unit and frequency transform
`macro_warehouse.py:transform_observations` L812-902, `_latest_vintages` L766.
Units: percent/percentage -> decimal x0.01, bps/basis_points -> decimal x0.0001, decimal -> percent x100; other pairs rejected. Frequency: monthly->quarterly (3), monthly->annual (12), quarterly->annual (4) only. One vintage per period: max `(revision, available_at)` with `available_at` and `ingested_at <= decision_time` (several vintages without a decision time = error). Aggregation declared per series: `flow` = sum, `stock` = last, `mean` = average (default only for rate units, else error); flow/stock need a COMPLETE target period.

### DAT-66 Contractual coupon and redemption schedule
`data/fixed_income_terms.py:generate_contractual_schedules` L454-539, `_add_months` L775, `_normalise_terms` L542.
Fixed rate: `months = 12 // frequency`; dates = maturity stepped back by `months` (day clamped to month end) while `> issue_date`; the walk must hit `issue_date` exactly, else `FixedIncomeTermsError` (stubs unsupported). `coupon = face * rate / frequency`. Payment date = `calendar.coupon_date(contractual, business_day_convention)`; ex date = `ex_date(payment_date, ex_coupon_business_days)`; accrual previous -> contractual date. Redemption = `face_value` at maturity (convention-adjusted). `zero_coupon` = no coupons.
Validation: coupon types {fixed_rate, zero_coupon}; security {government_bond, corporate_bond}; currency `^[A-Z]{3}$`; maturity > issue; face, minimum denomination, increment > 0, minimum a multiple of increment; `0 <= rate <= 1`; fixed needs rate > 0 and frequency in {1,2,4,12}; zero needs rate 0 and frequency 0; `retrieved_at >= known_at`; SHA-256 checksum; confidence in {high, medium, low, manual_review}.

### DAT-67 Source authority rank
`data/contracts.py:SourceAuthority.rank` L19, `preferred_authority` L132.
official 100, issuer 85, vendor 55, community 25, manual 20, model 0; `preferred_authority` = max rank (empty -> model). `PRIMARY_SOURCE_AUTHORITIES = {official, issuer}` may back a canonical value; `{model, community, manual}` are context only.

### DAT-68 ISIN check digit and instrument resolution
`data/instrument_lookup.py:isin_checksum_ok` L61-75, `classify` L78, `resolve` L194-281, `names_agree` L154.
Pattern `^[A-Z]{2}[A-Z0-9]{9}[0-9]$`; letters -> `int(c,36)` (two digits); Luhn from the right (double every second digit, subtract 9 if > 9); valid iff sum % 10 == 0. A 12-char ISIN with a bad digit = `invalid`.
`resolve` (read-only): Yahoo search (EQUITY/ETF only) + OpenFIGI (ISIN) + yfinance profile for the first 6 candidates. `ok` only for ONE listing (ticker: exact symbol; ISIN: OpenFIGI ticker equals a candidate); else `ambiguous` (user `choose`s an offered symbol), `not_found`, `unsupported`, `invalid`, `error`. `isin_status = verified` only if OpenFIGI knows the ISIN, its ticker equals the chosen symbol, exchange present AND `names_agree`: name tokens (lower-case words minus noise like inc, plc, nv, sa, ag, ltd, group) non-empty, FIRST token equal, same `class|series <x>` labels. Currency and country are never guessed (missing profile -> enter by hand).

### DAT-69 Yahoo call pacer and error classes
`data/yfinance_provider.py:YahooPacer` L644-702, `_paced` L708, `classify_provider_error` L48.
Slots spaced `1/rate`, `rate = 8.0` calls/s for all threads (measured ~9.2/s per IP). HTTP 429 or crumb "Too Many Requests" = block: all calls pause `pause_seconds = 70`, `rate = max(1, rate-1)`, `blocks += 1`, request re-sent; `blocks >= max_blocks = 4` -> `YahooRateLimited` (call not sent); reset after `reset_seconds = 600` without a block. Counted faults: HTTP >= 400 except 404, non-JSON chart body, transport error. Classes: 429/"rate limit"/"throttl" -> `throttled`; timeout; 404/"no data found" -> `not_found`; else `error`.

### DAT-70 Yahoo price download rules
`yfinance_provider.py:fetch_prices` L137-252, `_download_one` L422-483.
`yf.download(auto_adjust=False, actions=True)`; needs OHLC and Dividends + Stock Splits (`corporate_action_columns_missing`). `adjusted_close` = Adj Close else Close; volume NaN kept; `actions_evidenced` per row. Last row with NaN close and adjusted close (unfinished session) dropped; any other missing adjusted close rejects the instrument. Symbols ending `.L .IL .TA .JO` with a minor-unit quote currency (GBp/GBX->GBP, ILA->ILS, ZAc->ZAR): OHLC, adjusted close, dividends, capital gains divided by 100 and relabelled; lookup failure rejects the instrument. Symbols unknown to the v7 quote batch (500 per call) get no history call. Any per-symbol error rejects the whole refresh ("Partial refresh rejected"); nothing committed. 4 workers, `max_retries=0`.

### DAT-71 Rate limiting, retry and checkpoint rules
`data/retrieval_batch.py:ProviderRateLimiter` L50-97, `BatchRetriever._fetch` L304-361; `twelvedata_provider.py:RateLimiter` L46-136; `provider_registry.py:_exception_status` L370.
Blocking limiter: wait = max(`last + min_interval - now`, oldest call `+ window - now` when calls in window >= max); registry default 60 calls per 60 s. `BatchRetriever` defaults: `batch_size 25`, `max_retries 2`, backoff `1.0 * 2^(attempt-1)` s, `unavailable_ttl 3600` s, cooldown 60 s. Download exception -> `failed` (redacted fingerprint), retry; `is_available` false -> `unavailable` (cached; refetched after TTL); a cache/checkpoint write failure -> `failed`, not retried; a done entry with a missing or bad content-addressed cache object is refetched; unavailable symbols get `unavailable_retry_passes` extra passes (Yahoo: 2, only after a 429 block or transport fault), stopping when none recovers.
Non-blocking quotas (state `ok | rate_limited | quota_exhausted` + `retry_after`; HTTP 429 = error, no retry): Twelve Data 8/min and 800/day; Tiingo 50/hour and 1000/day; Alpha Vantage 5 calls per UTC day. Registry status: PermissionError/403 `forbidden`; timeout; "rate"/429 `rate_limited`; Value/Type/Key/AttributeError `malformed`; else `error`.

### DAT-72 News point-in-time validation and contradictions
`data/news_context.py:validate_news_item` L90-117, `build_news_contradiction_rows` L216-277, `build_news_macro_contradictions` L314-346 (schema `news_context.v2`).
Valid only if, in order: explicit-timezone decision time; ISO times with timezone; confidence not ambiguous/local/unknown; not current-only or revised; `published` and `ingested <= decision`; URL, provider, instrument and mapping present; provider proved `available_at_decision_time`. Result `valid_context`, `executable_authority=false`.
Headline direction: whole-word up {up, rise(s), gain(s), higher, surge(s), rally/rallies} or down {down, fall(s), loss(es), lower, drop(s), selloff}; both or neither = skipped (no sentiment model). `change = adj_close(first date > published) - adj_close(last date <= published)`; a row is emitted only when the price moved up/down against the headline.
Six context-only rules (cutoff required, else all `unavailable`; known-at-cutoff, exact-timestamp news only; `freshness_days 7`, `source_window_days 3`, `strong_score_threshold 7.0`): `positive_trend_negative_news` (above); `positive_news_weak_fundamentals` (up headline and quality <= 0.4, or <= 5.0 if |q| > 1); `macro_risk_against_exposure` (regime stressed/defensive/risk-off or `score_10 <= 4.0` with equity/risk exposure); `source_disagreement` (opposite headlines from different providers within 3 days); `bullish_sentiment_deteriorating_score` (up headline and `final_combined_score_10` fell between the last two runs); `strong_score_missing_stale_news` (score >= 7.0 and no news within 7 days). Never changes score or action.

### DAT-73 Reference import validation (ETF factsheets, holdings)
`data/reference_data.py:validate_etf_metadata` L93, `validate_etf_holdings` L159-245, `_resolve_etf_ids` L357; `data/provenance.py:calendar_staleness_status` L102.
Needs a dated column (`as_of_date|date|factsheet_date|holdings_date|report_date`, all parseable) and an ETF id from `etf_id|fund_id|parent_etf_id`, else via ISIN map, else ticker map (unmapped = error; outside universe = warning). Factsheet: AUM = `aum` else `total_assets`; negative or non-finite AUM = error; no manufactured size or currency. Holdings: name and weight columns; `weight_percent|weight_pct` / 100; decimal weight > 1, negative or non-numeric = error; per-fund sum > 1.02 = error, < 0.50 = warning (partial). Any error returns an EMPTY frame. Age of latest date: factsheet ok <= 45 d, warning <= 120, else block; holdings ok <= 60, warning <= 180, else block.

### DAT-74 Holdings snapshot store and gap report
`data/holdings_snapshots.py:write_snapshot` L41-80, `load_snapshots` L94, `gap_report` L115-130.
Append-only `data/raw/holdings_snapshots/<instrument>/<as_of>[.<sha256>].json` (exact bytes base64, `content_hash`, `fetched_at`, `known_at`, `origin` collected|historical, `licence_ref`). Rejected: as-of after receipt date; same bytes with other historical provenance; receipt time not advancing; historical `known_at` missing, after receipt or not advancing; overwrite. Identical bytes = `unchanged`. Read at T: available = `known_at` (collected: max with `fetched_at`) `<= T`; newest revision per `(as_of, origin)`; hash re-verified.
`gap_report(start, end, decision_time)`: every day in [start, end] where `MarketCalendarService.is_business_day(listing, day, cutoff)` and no snapshot exists; `end <= decision date`; never synthesises zero holdings.

### CORE-01 Config assembly and limit defaults
`core/config.py:load_config` L461-483, `_inject_action_composite_weights` L435, `_load_universe_config` L567; models L130-296; constants `core/constants.py`.
Sections load from: universe `universe_store.json` (schema 3; else legacy `universe.yaml` import), targets `portfolio_targets.yaml`, risks `risk_limits.yaml`, costs `costs.yaml`, models `model_settings.yaml`, ui `ui_settings.yaml`, `chatgpt_schema.json`, providers `data_providers.yaml` + env `ETF_COCKPIT_<NAME>_{PROVIDER,BASE_URL,API_KEY}`, settlement `settlement_v1.yaml`, data `settings.yaml:data`. Missing file = defaults (settlement: no rule, fail closed); any failure = `ConfigError`. `model_settings.yaml` must not carry `ensemble.weights`; the single weight source is `score_engine_v3.yaml action_composite.weights` (finite, >= 0). API key: vault, then env/`.env`, never YAML.
Defaults: `PortfolioLimits` single ETF 0.35, sector 0.35, region 0.70, theme 0.25, monthly turnover 0.25, trade fraction 0.15, min trade 100 EUR, drawdown 60d 0.12, min edge/cost 2.5, cash 0.02. `SignalLimits` buy confidence 0.60, trim 0.55, `no_trade` band [-0.30, 0.50], add 0.50, strong add 0.75, trim -0.30, sell -0.75, two-week confirmation true. `CostModel` commission 1 EUR, spread 8 bps, slippage 5, FX 0, edge x2.5, impact 25 bps, participation 0.10, uncertainty x1.25, open-gap warning 0.02 (display only). Targets: cash min 0.02, target 0.05, positions + cash <= 1.05; bands soft 0.03, hard 0.06. Models: horizons [5,20,60,120,180]; promotion floors (100 forecasts, 5 origins) can be raised, never lowered. Runtime: `enabled=false`, `mode=disabled`, `local_files_only=true`, `allow_remote_download=false`, context 2048. `DataSettings`: synthetic data false, `thin_tier_refresh` false, `thin_threshold_eur` 100000. `TRADING_DAYS_PER_YEAR = 252`; roles {core, regional, sector, theme, bond, cash_proxy, commodity, hedge, watchlist}.

### CORE-02 Universe boundary and settlement lag
`config.py:_UniverseIndex` L72, `SettlementConfig.settlement_date` L342; `data/universe_store.py:support_decision` L1155.
Ids unique case-insensitively. `enabled_ids` = `enabled` AND score eligible: futures/options research-only; crypto and other types unsupported; non-daily cadence unsupported; leveraged/inverse = `high_risk_manual_review`, not eligible; daily etf/stock/equity/certificate normal. `min_history_days 252`. ISIN kept only if `isin_status == verified`. T+N = trade date + N weekdays (N 0-10 per venue and type, case-insensitive); unknown venue/type -> `None`; holidays not modelled.

### CORE-03 Legacy action to research state, and authority invariants
`core/research_states.py:LEGACY_ACTION_TO_RESEARCH_STATE` L158, `resolve_research_state` L264-331; `core/types.py:SignalResult.__post_init__` L147, `primary_signal` L228, `DataQualityReport` L255.
buy/add/add_candidate -> `research_candidate` (intent increase); hold -> `hold_review` (maintain); trim/trim_candidate -> `hold_review` (decrease); sell -> `avoid` (exit); no_trade -> `needs_evidence`; manual_review and unknown -> `manual_review`. `resolve_research_state`: malformed decision -> `manual_review`; analysis `unavailable` -> `not_scoreable`; non-candidate states pass through; a candidate needs analysis `complete`, `research_promotion_allowed`, all gates passed, a registered headline-weight resolver, every weighted non-model-only component `ok` with finite score, and one usable component whose source is in `ALLOWED_EVIDENCE_SOURCE_IDS` (yfinance prices/holdings/fundamentals/analyst_estimates, sec_edgar companyfacts/esef, manual thesis/news, official filing/fundamentals); else `not_scoreable`.
`SignalResult`: `execution_allowed` forced False; permission flags True only from a typed `AuthorityDecision`; intent `none` when blocked, status blocked/failed, or state not in {research_candidate, hold_review, avoid}. `primary_signal` = highest finite `total_score` on the latest date. `DataQualityReport.status`: any `block` issue -> Blocked (`analysis_allowed=false`), else any `warning` -> Warning, else Clean; `trading_allowed` always False.

### CORE-04 Atomic publication, run identity, errors, resources
`core/atomic_io.py:atomic_write_group` L2012-2262, `_require_group_free_space` L1993; `core/versioning.py:settings_bound_run_id` L283, `price_bound_run_label` L305; `core/errors.py:classify_exception` L158; `core/resource_profiles.py:ResourcePolicy.evaluate` L102.
Atomic group: unique destinations; guards on every parent (5 s deadline); free space per volume >= new bytes + old size + 64 MiB (`GROUP_WRITE_HEADROOM_BYTES`); authority + journal (schema 3); each payload staged and checked by its validate callback; crash recovery from the journal (steps not verified). Stores publish parquet + json mirrors through it.
Run id = base (`^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$`) + `__s<12 hex of settings revision sha256>`, cut to 128; price label adds `_p<12 hex price checksum>` and `_x<12 hex FX checksum>` (only for a real SHA-256 FX binding). `safe_file_stem`: literal if `[A-Za-z0-9_-]`, else cleaned + `-<sha256>~`. Error order: locked file, 429 (retryable), entitlement, auth, parser/schema, identity, missing data, timeout/connection (retryable), permission, FileNotFound, Value/TypeError, unknown.
Resources: profiles minimum 1024 MB RAM/2048 MB disk/1 CPU (job 768/1536 MB), recommended 4096/10240/2 (3072/8192), high 8192/51200/4 (6144/32768), job time 3600 s. Safe memory = min(job limit, available - 256), disk = min(job limit, free - 512); request above it, unmeasurable, non-finite or a missing GPU = `blocked`; >= 80 % of limit = warning. Palette rank (`navigation.py:search_commands`): exact title 0, prefix 1, word prefix 2, title substring 3, route/workspace 4; ties by catalogue order; limit 8.

### PAR-01 Parser contract and fail-closed rules
`parsers/contracts.py:ParseResult` L62, `load_fixture_manifest` L88.
`ParseResult(records, warnings, parser_name, parser_version, source_sha256, success)`; `ParseWarning(code, message, severity, location)`. Shared: SHA-256 of the source; unreadable file, image-only PDF, missing `pdfplumber`, wrong language or identity mismatch = no value + error warning + `success=false`; partial extraction kept with `manual_review=true`; `score_eligible=false` unless every required field was found with no warning. Fixtures: schema 1, unique ids, relative non-symlink path, SHA-256 match, timezone-aware `retrieved_at`, HTTPS official-domain source.

### PAR-02 PRIIPs KID and SFDR extraction
`parsers/priips_kid.py:parse_priips_kid` L52-144 (v2.0); `parsers/sfdr.py:parse_sfdr_text` L57, `_scoped_articles` L139 (v1.0).
KID: ISIN = first `[A-Z]{2}[A-Z0-9]{10}` (must equal expected, else `identity_mismatch`); SRI `<n> out of 7`, non-integer 1..7 = `sri_invalid`, none = `sri_missing`; holding period `(\d+) years`; date dd/mm/yyyy or ISO checked by `date.fromisoformat`; English only; five cost rows (entry, exit, ongoing, transaction, performance) inside "Composition of Costs", each with `%` or `EUR|GBP|USD n`, any missing = `cost_table_malformed`. `high` confidence and `score_eligible` only with all fields and no warning; `success=false` on any critical code.
SFDR: `Article 6|8|9` counts only with SFDR / 2019/2088 within 80 chars (or "fund/product" in the next 80) and not Taxonomy-Regulation-only; one distinct article = `article_N`, none = `unclassified` (never defaulted to Art. 6), several = `ambiguous`; Art. 8/9 without methodology or data-source terms warns; taxonomy % kept only in [0, 100]; `score_eligible` always false.

### PAR-03 ETF report and index methodology
`parsers/etf_report.py:parse_etf_report` L291-380, `_extract_field` L473, `_normalise_numeric_fractions` L555 (v2.2); `parsers/index_methodology.py:parse_index_methodology` L179-256, `assess_methodology_holdings` L66-147 (v2.0).
Report bounds: 50 MiB, 250 pages, 200,000 chars/page, 2,000,000 total, 20 s, 512 MiB (child process). 23 `REPORT_FIELDS`; required fund_name, isin, document_date, legal_structure (+ reporting_period_end for annual/half-year). Per field: no match `unavailable`; one distinct value `extracted`; two or more `conflict` (value None); placeholders ("not disclosed", "n/a", "tbd") `unavailable`; dates must parse and not be future; fractions (exposure, collateral, haircut, concentration limit) must be a bare decimal in [0, 1]. `high` only without error warning or conflict; `score_eligible=false` default.
Methodology: needs known provider, `v<digits>`, "Month YYYY", index series, review frequency, cap rules (each missing = warning); `score_eligible` only if complete. Holdings check: weights to decimals (percent columns or max > 1: /100); a stated `x %` cap exceeded by any weight + 1e-9, or developed/emerging mismatch = `methodology_holdings_conflict` (manual review); no holdings = `unavailable`, never a conflict.

### PAR-04 SEC and ESEF facts
`parsers/sec_submissions.py:parse_submissions` L57; `parsers/sec_facts.py:parse_companyfacts` L212, `select_authoritative_facts` L547, `_available_instant` L615; `parsers/esef_ixbrl.py:_decode_numeric_fact` L335.
CIK must match the canonical identity. Submissions: `available_at = acceptanceDateTime` (timezone-aware; later than the bound acquisition time -> `acceptance_after_acquisition`, `available_at=None`); history files only by SEC-advertised name. Companyfacts: one unit per concept (several = `ambiguous_unit` error); non-finite/bool/non-scalar values rejected; exact duplicates dropped; only 18 listed us-gaap concepts map to canonical metrics (never with dimensions). Authority: per `(entity, concept, unit, period, scope)` the LATEST fact filed `<= as_of` wins (`latest_published_as_of`); a date-only filing date is available from the NEXT day 00:00 UTC, a date-only `as_of` from its own day start; SEC beats vendor rows only on exact key match.
ESEF: `value = Decimal(text) * 10^scale`, negated by `sign="-"`; formats num-dot-decimal, num-comma-decimal, zerodash only from the dated XBRL transformation namespace; anything else returns raw text + reason and stays out of canonical mapping; only `ifrs-full` concepts map; zip 250 MiB total / 100 MiB per member, unsafe names rejected, Arelle check (8 s) decides `success`.


## Stock, SEC, capital and fund data (STK/FND)

Stock research returns evidence dicts (schema `stock_research.v2`), never an action. Each value carries formula, period, source ids, confidence. `execution_allowed=false` everywhere. Missing input = status `missing|unavailable|not_applicable|negative`, never zero. Banks, insurers and financials (`_SPECIAL_SECTORS`) skip industrial formulas (`not_applicable`). `strict_comparability=True` (score consumers) blanks a calculated value whose inputs differ in period, currency or accounting scope.

### STK-01 Profitability ratios and quality components
`data/stock_research.py:profitability_analysis` L91-297 (`_ratio_metric` L1550, `_tax_rate` L2327, `_peer_percentile` L2341, `_quality_components` L2664).
```
latest = last numeric value per canonical_metric by (period_end, filed, fiscal_year, period_key)
gross_margin=gross_profit/revenue  operating_margin=operating_income/revenue  net_margin=net_income/revenue  roa=NI/assets  roe=NI/equity
tax = assumption tax_rate else tax_expense/income_before_tax ; NOPAT = operating_income*(1-tax)
invested_capital = equity + debt + (lease_liabilities or 0) - cash ; roic = NOPAT/invested_capital
cash_conversion = cfo/NI ; accrual_ratio = (NI - cfo)/assets ; margin_stability = population std of gross_margin (>=2 periods)
peer_percentile = 100*(#peer<x + 0.5*#peer==x)/n_peers
```
Quality booleans: NI>0, cfo>0, debt last<first, gross_margin last>first. Edge: missing or zero denominator -> `missing`; value<0 -> `negative`; unknown sector under strict mode blanks gross_margin, roic, cash_conversion, accrual, stability. Feeds: ANA stock scores.

### STK-02 Balance-sheet ratios and Altman-like distress
`stock_research.py:balance_sheet_analysis` L300-393, `_distress_metric` L2689.
```
net_debt = (contractual_debt else debt) - cash ; debt_to_equity = debt/equity ; current_ratio = CA/CL ; quick_ratio = (cash+receivables)/CL
interest_coverage = operating_income/interest_expense (0 -> not_applicable)
altman_like = 1.2*WC/assets + 1.4*retained_earnings/assets + 3.3*EBIT/assets + 0.6*equity/liabilities + revenue/assets
```
Edge: all components needed, else `missing`. Context only, no rating. Absent debt-maturity bucket is never zero.

### STK-03 Stress scenarios (industrial and bank; sensitivities, not probabilities)
`stock_research.py:_stress_scenarios` L2745-2805, `_bank_stress_scenarios` L2811-2862, `_STRESS_DEFAULTS` L2707.
```
m = EBIT/revenue ; revenue_down_20: rev'=0.8*rev, EBIT'=rev'*m
operating_case(f): costs'=costs*s + costs*(1-s)*f ; EBIT'=f*rev - costs' ; f=1.0 base, 1.1 favourable, 0.8 recession ; s=fixed_cost_share
refinancing: interest' = interest + debt_due_1y*refinancing_rate_add ; coverage = EBIT/interest'
dilution: gap = max(0, due_1y - cash - max(fcf,0)) ; dilution = gap/(market_cap+gap)
bank: CET1' = (cet1 - cre_exposure*cre_haircut - gross_loans*impairment_rate - (wholesale+deposits*outflow)*spread_add)/RWA ; breach = CET1' < cet1_requirement
```
Defaults: fixed_cost_share 0.5, refinancing_rate_add 0.02, cre_haircut 0.20, impairment_rate 0.02, funding_spread_add 0.01, deposit_outflow_fraction 0.10. Explicit 0 honoured; invalid or unmapped input -> `unavailable` with reason. `cet1_requirement` has no default.

### STK-05 Reported growth series
`stock_research.py:growth_analysis` L740-806, `_growth_series` L1077-1167.
`growth = current/prior - 1` (annual `year_over_year`, else `period_over_period`). prior <= 0 -> value None, `base_effect`; missing -> `missing`. Series: revenue, operating_profit, free_cash_flow, EPS (reported, else NI/weighted shares), FCF per share (FCF/shares_outstanding). Organic vs acquisition growth only from structured rows.

### STK-06 Valuation multiples (own and peer)
`stock_research.py:valuation_analysis` L396-737, `_peer_relative_valuation_metrics` L3556-3616.
```
EV = market_cap + net_debt + other_adjustments ; ev_to_sales=EV/revenue ; ev_to_ebitda=EV/ebitda ; P/E=market_cap/NI ; P/B=market_cap/equity ; dividend_yield=DPS/price
```
Strict: numerator and denominator > 0; flows need verified full-year (345-385 d, consecutive fiscal years). Peers: same currency, unique scope; median and range, no winsorising. Bank route: EV multiples `not_applicable`; NI = equity*sustainable_roe (or tangible_book*sustainable_rote).

### STK-07 Claim, discount rate and EV-to-equity bridge
`stock_research.py:_claim_context` L2881, `_claim_rate` L2893, `_terminal_growth_invalid` L2909, `_ev_equity_bridge` L2919-2946.
Claim type fcff|fcfe|proxy (absent = proxy, never score-eligible). Discount: fcff -> WACC [STK-18]; fcfe -> cost of equity; proxy -> `discount_rate`. Guard: `terminal_growth < discount`, `<= long_run_nominal_growth_cap` (0.05). `equity = EV - net_debt - leases - minorities - preferreds - pensions + non_operating_assets` (fcff needs all; fcfe none). Each item evidenced or declared nil in `bridge_not_applicable`; a gap -> `incomplete`, no per-share value.

### STK-08 Flat-growth DCF diagnostic and sensitivity grid
`stock_research.py:_intrinsic_value` L2992-3060, `_dcf_per_share` L3619, `_valuation_sensitivity` L3662.
```
path_y = base*(1+g)^y, y=1..N (N=forecast_years 1..100) ; EV = sum path_y/(1+r)^y + path_N*(1+tg)/(r-tg)/(1+r)^N ; per_share = (EV + bridge)/shares
```
base = free_cash_flow or revenue*scenario.margin. base <= 0 -> rejected `negative_or_zero_base_cash_flow_not_extrapolated`. Label `diagnostic_flat_growth`, never score-eligible. Grid `discount_rates` x `terminal_growth_rates` (each >= 2 values); cell unavailable if tg > cap.

### STK-09 Reverse DCF (implied growth)
`stock_research.py:_reverse_dcf` L3063-3102.
Bisection of g in [-0.5, 1.0], 80 iterations, so `equity_value(g) = market_cap` ([STK-08] per share x shares). Needs FCF>0, shares>0, bounds bracket the target, else `unavailable`. Output `implied_growth`; never score-eligible.

### STK-10 Residual-income (clean-surplus) valuation
`stock_research.py:_residual_income` L3105-3202.
```
B_t = B_{t-1} + NI_t - Div_t + Iss_t ; NI_t = NI_{t-1}*(1+g) ; Div_t = payout*NI_t ; RI_t = NI_t - k_e*B_{t-1}
value = B_0 + sum RI_t/(1+k_e)^t + TV/(1+k_e)^N ; TV = [payout*NI_{N+1} - Iss_N*(1+g)]/(k_e-g) - B_N
```
k_e = ledger [STK-17] else `discount_rate`. payout = assumption (0..1), else reported DPS*shares/NI, else 1.0. Needs NI>0, k_e>g, g<=cap. Checks: clean-surplus residual < 1e-9; dividend-discount equals RI (rel 1e-9); payout tolerance 0.02. Score-eligible only with evidenced dividend basis and `net_issuance`.

### STK-11 Driver DCF (growth, margin, NOPAT, reinvestment, FCFF)
`stock_research.py:_driver_dcf` L3205, `_driver_dcf_value` L3239-3311.
```
w=y/N ; g_y = g0+(tg-g0)*w ; ROIC_y = roic0+(roic_T-roic0)*w ; m_y = m0+(m_T-m0)*w ; reinvest_y = g_y/ROIC_y (>=1 -> unavailable)
Rev_y = Rev_{y-1}*(1+g_y) ; NOPAT_y = Rev_y*m_y*(1-tax) ; FCFF_y = NOPAT_y*(1-reinvest_y) ; PV = sum FCFF_y/(1+WACC)^y
TV = NOPAT_N*(1+tg)*(1-tg/ROIC_T)/(WACC-tg)/(1+WACC)^N ; per_share = (EV + bridge)/shares
```
Terminal ROIC defaults to WACC. Needs revenue>0, margin>0, 0<=tax<1, ROIC>0, complete bridge. Score-eligible only via [STK-14].

### STK-12 Monte Carlo over the driver DCF
`stock_research.py:run_monte_carlo` L3350-3407, `_driver_monte_carlo` L3318.
Per draw `x = base + sd*gauss(0,1)` for revenue_growth, operating_margin, wacc, terminal_growth (independent). Seed = first 8 bytes of SHA-256 of `"<instrument_id>|<as_of>"` -> `random.Random` (deterministic). Each draw calls `_driver_dcf_value`; infeasible draws counted in `n_infeasible`, never filled. Output mean, std (n-1), p5/p25/p50/p75/p95 (`pos=q*(n-1)`, linear). `assumptions.dispersion`: draws default 1000, max 20000, sd >= 0. Label `scenario_dependent`, `is_probability=false`, `score_eligible=false`.

### STK-13 Margin of safety, reverse-DCF gap, model disagreement
`stock_research.py:_margin_of_safety` L1976, `_reverse_dcf_gap` L2023, `_model_disagreement` L3878.
`MoS = (model_per_share - price)/price` (price>0, dated sources known <= decision cutoff, else `unavailable`). `gap = reference_growth - implied_growth` (sourced reference). Disagreement lists dcf, residual_income and peer values with pairwise delta; never averaged.

### STK-14 Valuation expiry and score eligibility
`stock_research.py:_valuation_expiry` L3952-4021, `_score_eligibility` L4024-4058.
Expiry per input, no wall clock: statements `period_end + 548 d`, FX `+7 d`, assumptions `as_of + 365 d` or `expires_at`. Status `provisional` if expired, no decision time or no dated input, else `current`. Score-eligible only if: model available, not flat-growth, claim not proxy, residual income evidenced, ledger basis `observed`, strict mode, not provisional; bank route only residual_income.

### STK-16 CAPM cost of equity (Blume-adjusted beta)
`data/capital_efficiency.py:capm_cost_of_equity` L97-101 (`_BLUME_WEIGHT=0.67`).
`beta_adj = 0.67*beta_raw + 0.33 ; k_e = r_f + beta_adj*ERP`. Inputs from the ledger [STK-17]; no market fetch.

### STK-17 Cost-of-capital ledger and k_e/WACC grid
`capital_efficiency.py:build_cost_of_capital_ledger` L163-225, `cost_of_capital_sensitivity_grid` L228-245.
Inputs (`assumptions`): risk_free_rate, equity_risk_premium, beta (+ `*_source`), cost_of_equity, WACC aliases (`wacc|cost_of_capital|discount_rate`; differ at 12 d.p. -> conflict, WACC None), `wacc_inputs` [STK-18]. k_e = built, else explicit, else CAPM [STK-16]. A conflict makes the build `unavailable`. `basis=observed` only if r_f, ERP, beta each name a source; else `scenario` (not score-eligible). Grid cells `(k_e+a, WACC+b)`, a,b in (-0.01, 0, +0.01); non-positive rates dropped.

### STK-18 WACC build
`capital_efficiency.py:compute_wacc` L104-160.
```
w_E = E/(E+D), E = market_cap, D = book debt ; k_d = override else interest_expense/average_debt ; WACC = w_E*k_e + (1-w_E)*k_d*(1-tax) ; D=0: WACC = k_e
```
Edge: financial sector -> `not_meaningful`; debt missing -> `unavailable`; D<0 or capitalised interest -> `not_meaningful`; rate and valuation currency must match; tax needs a source and 0<=tax<1; market_cap>0.

### STK-19 ROIC, incremental ROIC and economic spread
`capital_efficiency.py:capital_efficiency_analysis` L248-371, `_period_records` L416, `_incremental_metrics` L869-971 (schema `capital_efficiency.v2`).
```
IC = equity + debt + leases - cash ; NOPAT = operating_income*(1-tax) ; ROIC = NOPAT/IC ; sales_to_capital = revenue/IC ; spread = ROIC_latest - WACC
incremental_ROIC = (NOPAT_t - NOPAT_{t-1})/(IC_t - IC_{t-1}) ; reinvestment_rate = (IC_t - IC_{t-1})/NOPAT_t
```
Annual periods only. Incremental metrics need >= 3 periods; `|dIC| < 0.01*|IC_prev|` -> `unstable_denominator`. Financial sectors `not_applicable`. Descriptive only.

### STK-20 Intangible capitalisation (adjusted ROIC)
`capital_efficiency.py:_adjusted_history` L1126-1221.
```
capitalised_i = c*spend_i ; amort_i = sum_{k=i-L..i-1} c*spend_k/L ; asset_i = sum_{k=i-L..i} c*spend_k*max(0, 1-(i-k)/L)
ROIC_adj = (EBIT + capitalised - amort)*(1-tax)/(IC + asset)
```
`assumptions.intangible_adjustment`: enabled false, research_years 3, advertising_years 2, rates 1.0 and 0.0. Fewer than L earlier years -> `intangible_history_incomplete`. Missing spend -> `unavailable`.

### STK-21 Cash-flow quality and shareholder yield
`data/capital_allocation.py:capital_allocation_analysis` L75, `_period_analysis` L194-549 (schema `capital_allocation.v1`).
```
FCF = cfo - capex ; cfo_to_net_income = CFO/NI ; fcf_margin = FCF/revenue ; capex_intensity = capex/revenue (denominator > 0)
dividend_yield = dividends/mcap ; buyback_yield = gross_buybacks/mcap ; shareholder_yield = (dividends + buybacks - equity_issuance)/mcap
```
mcap = dated `market_cap` else `share_price*shares` (known <= decision time, statement currency). No decision time -> all `unavailable`. Periods after the cutoff dropped. Financial sectors: FCF and EBITDA ratios `not_applicable`.

### STK-22 Share-count change and reconciliation
`capital_allocation.py:_split_factor` L696, `_reconciliation_checks` L552-633.
```
share_change = shares_t/(shares_{t-1}*split_factor) - 1 ; CFO+CFI+CFF+FX = cash_net_change
equity roll: E_t - E_{t-1} = NI + OCI - dividends - buybacks + issuance + SBC (+ other)
```
Pass if `isclose(residual, 0, rel 1e-8, abs 0.01)`. Split factor needs active `CorporateActionCoverage` with `coverage_through >= period_end` and known_at <= decision; providers disagreeing -> `quarantined`. No coverage -> `missing` (factor never assumed 1).

### STK-23 SEC publication gate
`data/sec_pit_facts.py:fact_known_at` L57-72.
```
accepted (ET) <= 17:30 -> gate = accepted ; > 17:30 ET -> next calendar day 00:00 ET ; gate = max(gate, filed 00:00 ET)
no acceptance -> filed 23:59:59.999999 ET (or raise if require_acceptance) ; output UTC
```
`acceptance_index` joins `filings.recent` and archive pages by accession; length mismatch, date-only acceptance or conflicting duplicate -> `ValueError`. Frames and fiscal labels are never evidence.

### STK-24 SEC companyfacts selection and Q4 derivation
`sec_pit_facts.py:select_facts` L75-222 (`_DURATIONS`: Q1 70-110 d, Q2 150-200, Q3 240-290, FY 330-380).
Per (tag, end, fp, start): keep `known_at <= as_of`; winner = latest (filed, known_at), ties by accession; same-filing conflict -> reject. Rejects: end > filed, no accession, dimensions, wrong unit, non-finite, bad fp, duration out of range. `Q4 = FY - 9M` (only `q4_additive` tags; same fiscal start; remainder 70-110 d; `known_at = max`), else no Q4 row. Unknown tags never guessed.

### STK-25 Earnings information: revenue SUE (`sue_revenue_v2`)
`data/earnings_surprise.py:compute_earnings_events` L213-246, `_sue` L146-168 (`_MIN_DIFFERENCES=6`, `_MAX_DIFFERENCES=8`).
```
d_q = Rev_q - Rev_{q-4} (ends 350-380 d apart) ; SUE = (d_now - mean(d_prev, up to 8)) / stdev(d_prev)
sec_receipt_time = earliest 8-K Item 2.02 acceptance for that quarter, else the 10-Q/10-K acceptance ; available_at = max(gate [STK-23], known_at)
```
Revenue = originally reported discrete quarter (earliest filed); Q4 = FY - 9M. < 6 prior differences or zero std -> `unavailable`; non-US issuer -> `non_us_issuer`. Stored bitemporally (`earnings_information`). No analyst data.

### STK-26 Filing reaction (`filing_reaction_3s`)
`earnings_surprise.py:_reaction` L171-210.
`value = R_stock - R_benchmark` over two NYSE sessions: entry = close before the first session closing after the receipt, target = close of next session; visible at the open after. Needs adjusted EUR closes with known_at <= entry. Benchmark calendar `XNYS` else `benchmark_session_not_synchronous`. Excess return, not causal.

### STK-27 Canonical statement views
`data/statement_normalisation.py:statement_view` L97-134, `reconcile_statement_identities` L158 (tolerance 0.01).
Views: `reported`; `latest_restated` (last per period key by (filed, amended-last, accession, source_id)); `as_known_at` (`known_at <= cutoff`, then latest per period). Identities: `|assets - liabilities - equity| <= 0.01`; `CFO+CFI+CFF(+FX) = cash_net_change` within 0.01. Coverage targets: annual >= 5, quarterly >= 12. No TTM code here (config `quarters_for_ttm=4`, `ttm_span_days=[240,300]` used in `analysis/stock_metrics`, not verified).

### STK-28 Stock-fundamentals merge gate
`data/stock_fundamentals.py:period_merge_gate` L307, `_merged_view` L398-508, `periods_for` L511 (config `stock_fundamentals_v1.yaml`: chain `[sec_edgar, esef, yfinance]`, `snap_days=4`).
One rule: rows merge only if period ends are within `snap_days`, and standard, scope, share class, period_days (4 d) and currency match and are verified; unverified -> refuse. Per `known_at`: first source in the chain wins, later sources fill gaps only for the same period and currency; `conflicted|not_applicable|invalid` is never filled by a lower rank. One version per `known_at`, so replay never sees later knowledge. Append-only parquet tables.

### STK-29 Stock FX lookup and statement refresh
`stock_fundamentals.py:fx_rate` L632-703, `statements_due` L714.
Eligible FX rows: `0 <= age <= max_age_days=7`, rate>0, known_at <= decision; newest wins; equal keys with different rates -> `(None, None)`. Else inverse or EUR cross (same date). Yahoo statements due if the stock is in its rotation week (`STATEMENT_ROTATION_WEEKS=13`), none stored, or `today >= newest period end + 3 months + 7 d`.

### STK-30 Fundamental evidence eligibility and freshness
`data/fundamentals.py:build_fundamental_evidence` L101-239, `assess_fundamental_row` L595-716 (schema `fundamental_evidence.v4`).
Five sections (valuation, profitability, leverage, growth, shareholder_return) must be finite numbers with period_end, source_id, authority. `eligible` only if no missing field, `as_of` not in the future, `today - as_of <= stale_after_days=120`, `available_at <= today`, no manual review, merge_status not manual_review|conflict|unavailable; any value < 0 -> `eligible_negative_evidence`; else `not_score_eligible`. Freshness `fresh|stale|future|unavailable`.

### STK-31 Fundamental source merge
`fundamentals.py:merge_fundamental_sources` L311-490.
Each section becomes a `MetricClaim` with authority; `resolve_conflicts` (`data/source_conflicts.py`) picks per field and keeps all candidates; official SEC outranks vendor. Flat projection only for one instrument and period. Status: `unavailable | conflict | manual_review | merged_with_warnings | merged`.

### STK-32 SEC cover identity and CIK resolution
`data/sec_cover_identity.py:parse_cover` L113, `identity_spans` L149, `select_bindings` L176; `data/sec_cik_history.py:map_cik` L36.
Evidence = DEI `TradingSymbol` and `EntityCentralIndexKey` of 10-K/10-Q/20-F/40-F (from 2019-06-01). A ticker span ends when the ticker set changes. A membership window binds only if exactly one span has `known_at <= valid_from` and covers the window end; no backfill; reasons `ambiguous_cover_identity|recycled_ticker|no_cover_identity_for_window`. `map_cik`: dated candidates; exactly one CIK = `mapped`, else `ambiguous_cik|no_dated_ticker_identity_evidence`. CIK 10 digits, no fuzzy matching.

### STK-33 S&P 500 membership intervals
`data/sp500_history.py:build_intervals` L166-228, `cross_validate` L273.
Half-open `[valid_from, valid_to)` per ticker, `known_at` = announcement. Baseline members known at the baseline date. Add/remove needs a sourced announcement, or (conservative policy) `known_at = effective date 00:00 UTC`. Announcement after effective date -> error. Exit is a separate later revision (no leak into earlier replay). Date-only values known at 23:59:59.999999 UTC. `cross_validate` returns every differing row between fja05680 and Wikipedia; callers block on any diff.

### STK-34 STOXX 600 research history
`data/stoxx600_history.py:load_history` L48-102.
Needs `complete_history=True`. Rolls the snapshot back through changes in `(history_start, as_of]`: undo add closes, undo delete reopens. Half-open; an exit stays invisible until its announcement. `instrument_id` must come from the universe store. Research only.

### STK-35 Point-in-time classification with confidence and fallback
`data/classification.py:resolve_instrument_context` L280-548, `sector_adapter_route` L551 (`DEFAULT_LEAF_CONFIDENCE=0.75`, schema 2).
Usable evidence: `available_at <= decision_time` and `valid_from <= effective_at < valid_to`; latest revision per lineage. Scalar field: top (`SourceAuthority.rank`, confidence), with official 100, issuer 85, vendor 55, community 25, manual 20, model 0; tie with different values -> None, status `manual_review`. Override: highest (revision, available_at), confidence 1.0, invalidates `classification:<id>:*` score keys.
Fallback: asset_class from type (stock -> equity, bond -> fixed_income). Sector confidence < 0.75 -> sector and industry None; industry < 0.75 -> None. Confidence = min(type, asset_class). Status `manual_review|unresolved|available|resolved`. Adapter route `sector:<sector>` only if sector set, confidence >= 0.75 and no conflict, else blocked.

### STK-36 Sparebank intelligence envelope validation
`data/sparebank_intelligence.py:parse_envelope_bytes` L147, `_validate` L239-333, `compute_content_hash` L91 (schema `sparebank-intelligence-result.v1`).
`content_hash = SHA-256(canonical_json(envelope without content_hash))`, canonical = sorted keys, separators `(",",":")`, no NaN. Reject: > 2 MiB, bad UTF-8, duplicate key, depth > 12, items > 20000, string > 4096, forbidden keys (`order`, `target_weight`, `weights`, `quantity`, `execute`, `trade`...) or `execution_allowed` not false, major != 1, order `as_of <= known_at_cutoff <= generated_at <= now + 5 min` broken, status INVALID or inconsistent with `critical_missing`/`coverage`, hash mismatch. Valuations: >= 2 scenarios, probabilities sum to 1 within 1e-6, owner claim required. MERGER: four ratios > 0 (three <= 1). Quantiles monotone.

### STK-37 S&P 500 nightly capture and coverage census
`data/sp500_capture.py:capture_sp500` L125, `select_instrument_bindings` L56, `_census_rows` L99.
One capture per UTC day. Guard: 480 <= rows <= 520, unique tickers, page <= 8 MiB. A member binds to exactly one verified, USD-quoted stock record with `sec_ticker(t) = t.replace(".", "-")`; several matches -> `ambiguous_universe_records`; none -> `no_verified_usd_stock`. Census row per member, valid `[D, D+1)`, append-only.

### STK-38 SEC insider and 13F shadow features
`data/sec_ownership.py:insider_purchase_features` L206, `thirteenf_view` L335, `holder_share_change` L368.
Insider: filings with `known_at <= decision`; window `window_days=90`; transaction code P = purchase, S = sale (derivative, 10b5-1, swap, amendment rows excluded); `net_shares = sum(sign*shares)`; `cluster = distinct buyers >= cluster_min_buyers=3`; missing shares -> `unavailable`. 13F: restatement replaces from its own acceptance; NEW HOLDINGS amendment adds; unknown type never applied. `13f_share_change_qoq = held_now - held_prior` over managers with complete reports for both quarters. Shadow only.

### FND-01 Holdings normalisation and eligibility
`data/fund_holdings.py:normalise_holdings` L127-256, `_authority_for_source` L78.
```
weights decimal 0..1 (percent columns /100) ; total in (0, 1.01] ; full if 0.99 <= total <= 1.01 else partial ; vendor always partial
fresh if (today - as_of) <= stale_after_days=90
confidence = 1.0 (full + official/issuer) | 0.60 (full other) | 0.50 (vendor) | 0.55 (partial) ; stale -> min(.,0.25) ; name-only -> min(.,0.55)
score_eligible = full AND fresh AND authority in {official, issuer} AND every row has an identifier
```
Source: `sec_nport` -> official; issuer files -> issuer; yfinance/vendor -> vendor. Invalid weights -> empty frame, `completeness=invalid`.

### FND-02 Holdings selection as of decision time and splits
`fund_holdings.py:select_holdings_as_of` L259-296, `holdings_splits` L299-329.
Rows need `as_of <= cutoff`, `known_at <= cutoff`, `known_at >= as_of`. Sort by `(authority rank, newest as_of, newest known_at, source_id)`; rank (0 best): official, issuer, issuer_document 0; vendor, public_page 1; yfinance 2; unknown 3. First acquisition with usable splits wins. Splits = country and sector NAV fractions plus `Other/unclassified = max(0, 1 - total)`. Reasons `holdings_no_dated_source|holdings_weights_not_usable`.

### FND-03 SEC N-PORT coverage and fund evidence authority
`data/fund_adapters.py:_holdings_for_filing` L259-394, `resolve_fund_evidence` L605-673.
Per (country, asset class) bucket: `denominator = sum(PERCENTAGE)`, `mapped` = rows with name and (ISIN, ticker or CUSIP); `unknown = denominator - mapped`; residual `100 - total` goes to (UNKNOWN, UNKNOWN) as `unreported_nav_weight`; total > 100 or mapped > 100 -> all unknown. `known_at` = SEC acceptance time. Evidence resolver groups by (instrument, metric, as_of), keeps the highest `SourceAuthority`; selected only if top-rank values agree (Decimal, unit, currency), else `conflict_at_preferred_authority`; never decided by retrieval time or row order.

### FND-04 Fund identity: prospective evidence and readiness
`data/fund_identity.py:select_prospective_fund_evidence` L260-307, `fund_recommendation_readiness` L342-388, `fund_metric_availability` L400-446.
Exclusion order: `not_known_at_decision_time` > `after_effective_time` > `pre_inception` > `incubated_period` > `backfilled_period`; missing cutoff excludes all. Terms `dealing_cutoff` and `ongoing_fee_bps` need `available_at <= decision` and `valid_from <= effective < valid_to`; absent -> `missing_<name>`, differing values -> `conflicted_<name>`. `bid_ask_spread` for an ordinary fund -> `not_applicable_to_ordinary_fund_dealing`.

### FND-05 Parsed fund report import and review
`data/parsed_disclosures.py:import_etf_report` L864-985, `review_etf_report` L992-1070, `build_etf_report_conflicts` L1076, `_freshness` L718; `data/fund_documents.py` (types factsheet, kid, prospectus_report, holdings, methodology).
Import: authority official_regulator|issuer_document|local_user_import; snapshot stored under its SHA-256; parse in a child process with limits; checksum, kind or date mismatch -> error; report, registry and conflicts written as one guarded group. Freshness by document age: <= 10 d `ok`, <= 90 d `warning`, older `stale_block`; eligible needs `ok`. Review `verified` only if extraction `complete`, required fields evidenced with pages, no warning in {field_conflict, page_text_limit, total_text_limit, page_limit_applied, required_field_missing, identity_mismatch}; sets `evidence_eligible`, `score_eligible` stays false. Differing values across kinds -> unresolved conflict, manual review.

### STK-39 Trade-candidate price screen and vendor value/quality scores
`data/trade_candidate_analysis.py:_analyse_one_candidate` L369-479, `_technical_score` L482-528, `_status_from_score` L594, `_value_score_10` L735, `_quality_score_10` L758, `_higher_is_better_score` L786.
```
r = ln(P_t/P_{t-h}) on adjusted close, h = 5, 21, 63, 126, 252 (None if prices <= 0) ; vol_n = std(ln returns, last n=20|60) * sqrt(252) (needs >= 10)
drawdown = adj/cummax(adj) - 1 ; SMA50, SMA200 signal = adj > rolling mean (min_periods = window)
technical_score = [sma50] + 2*[sma200] + [r3m>0] + [r6m>0] + [r12m>0] + [drawdown > -0.10] - [drawdown < -0.25] - [vol60 > 0.40] - [r1m > 0.18]
status: rows < 252, no price -> manual_review ; score >= 5 and above SMA200 and no deep drawdown -> add_candidate ; score >= 3 -> watchlist ; else no_trade
band score = clamp(10*(x - bad)/(good - bad), 0, 10) (higher better; lower better uses (bad - x)/(bad - good)) ; value/quality = mean of available band scores
```
Bands (good, bad): P/E 12, 45; forward P/E 10, 40; P/B 1.5, 10; FCF yield 0.08, -0.02; ROE 0.18, -0.05; operating margin 0.20, 0; profit margin 0.12, -0.05; debt/equity 40, 250. Non-positive P/E or P/B scores 0; missing stays missing (not scored). Price-only, yfinance vendor data, not point-in-time; `analyst_revision_score_10` is None. Advisory text only; no trade authority.


## Models, forecasts and calibration (MOD)

Package `src/etf_cockpit/models/`. Hard rules: forecast values are **adjusted-close LOG returns** (`models/base.py`; display via `exp(y)-1`, [MOD-14]); a model forecasts, deterministic rules decide; optional models (TimesFM 2.5/3.0, Toto 2.0, Chronos-2, LightGBM) are **disabled-safe**: missing weights/runtime = `unavailable`, never a made-up number; an optional model counts in scores only after automatic out-of-sample promotion vs the baseline ([MOD-12]); Chronos-2 never counts. Forecast horizons (`configs/model_settings.yaml forecast_horizons_trading_days`): 5, 20, 60, 120, 180 (canonical distribution set also 504, 1260). Primary model horizon `PRIMARY_MODEL_HORIZON_DAYS = 60`, fallbacks 120, 20, 5, 180 (`forecast_scores.py`).

### MOD-01 Baseline forecast ("momentum_shrunk_v1")
`models/baseline_models.py:baseline_forecast` L47-142 (kernel input: `features.returns.daily_log_returns`).
```
r = daily log returns known at forecast_date (finite only; history older than 7 calendar days or sparse -> no forecast)
mu    = 0.35 * mean(last 180 r)               # conservative shrinkage toward no edge
sigma = std(last 60 r) * sqrt(252)            # annualised
for horizon h:  E = mu*h ; sigma_h = sigma*sqrt(h/252) ; q10 = E - 1.2816*sigma_h ; q50 = E ; q90 = E + 1.2816*sigma_h
excess = (mu_asset - mu_bench)*h with both means over the SAME overlapping dates, each shrunk by 0.35
heuristic_probability_positive = 1/(1+exp(-E/sigma_h))   # logistic score, NOT a calibrated probability
```
Params: `MIN_BASELINE_OBSERVATIONS=20`, `MAX_MISSING_SESSION_SHARE=0.10`, `MAX_OBSERVED_GAP_DAYS=7`, benchmark overlap >= max(20, 0.75*window) else `excess` None with reason `benchmark_overlap_insufficient_for_excess_return`. Target id `adj_close_log_return_<h>d` ([MOD-13]). `coverage_ratio = min(1, n_returns/252)` ([MOD-03]). `observed_history_is_sparse`: gap > 7 days or < 90% of weekdays present.
Feeds: [SIG-04] (baseline family), [MOD-10], [MOD-12].

### MOD-02 Quantile completion (q05..q95 from q10/q50/q90)
`models/distribution_store.py:complete_return_quantiles` L41-74, `normalise_quantiles` L85.
Levels `QUANTILE_LEVELS=(5,10,25,50,75,90,95)`. With lower = q50-q10, upper = q90-q50: `q05 = q50 - lower*z95/z90`, `q95 = q50 + upper*z95/z90`, `q25 = q50 - lower*z75/z90`, `q75 = q50 + upper*z75/z90` (native q25/q75 kept when supplied). z90=1.2815515655, z95=1.6448536270, z75=0.6744897502. Crossing, missing or non-finite input -> `None` (no zero fill); monotonicity enforced by `normalise_quantiles`. Methods: `normal_from_q10_q90.v1` (baseline), `native_deciles_q25_q75_interpolated+normal_tails_q05_q95.v1` (TimesFM).

### MOD-03 History coverage and coverage widening
`distribution_store.py:history_coverage_ratio` L28, `widen_for_coverage` L102.
`coverage = min(1, n_returns/252)` (None if no observation). Widening: `q_i' = q50 + (q_i - q50)/sqrt(coverage)`; unknown or out-of-range coverage -> unavailable.

### MOD-04 Net return distribution and contract record
`distribution_store.py:net_return_distribution` L123, `build_distribution_record` L147.
`net_q = gross_q - (fee + spread + impact + fx)` (decimal return deductions; all four required and >= 0, missing component is NOT zero -> unavailable). Record (`expected-return-distribution.v1`): gross quantiles (coverage-widened), return components `price_return`, `income_return`, `fx_return` (all required), cost deductions, net quantiles, probabilities (`probability_loss = 1 - P(up)`, beat cash, beat benchmark; only when calibration status is `good` at the same horizon), per-model distributions, `execution_allowed=false`.

### MOD-05 Equal-weight mixture quantiles (ensemble distribution)
`models/ensemble.py:mixture_quantiles` L44-96 (`MIXTURE_QUANTILE_METHOD = weighted_mixture_cdf.v1`), `_model_cdf` L104.
Each model's CDF is piecewise linear through its seven quantiles with normal tails beyond q05/q95 (sigma = tail width/z95). Mixture CDF = sum_k w_k * CDF_k (weights normalised, default equal); each mixture quantile is the point where the mixture CDF reaches the level, found by bisection (<= 200 iterations, tolerance 1e-13). It is **not** the median of the models' quantiles. `space="simple"` rejects support below -100%. Invalid/crossing/non-finite quantile sets or bad weights -> `None`. A single model returns its own vector.
Feeds: [MOD-11], [SIG-34] (consensus q10/q50/q90).

### MOD-06 Conformal calibration of a forecast band (split conformal, point-in-time)
`models/calibration.py:calibrate_forecast_distribution` L102-405, `conformal_quantile_adjustment` L35-83, `coverage_confidence_interval` L86, `_widen_distribution_quantiles` L524.
```
nonconformity of one matured outcome: s = max(lower - actual, actual - upper, 0)   (lower/upper = median of the member q10/q90 bands; actual = log return)
adjustment c = s_(k) , k = ceil((n+1) * 0.80)    # k > n -> unavailable (no finite-sample guarantee)
q_level < 50  ->  q - c ; q_level > 50 -> q + c ; q50 unchanged ; then cumulative-max repair (monotone)
coverage CI = Wilson 95% interval of the hit rate (hit = lower <= actual <= upper)
poor_calibration = CI_upper < 0.80 - tol  or  CI_lower > 0.80 + tol ;  calibrated = empirical >= 0.80 - tol ; else inconclusive
```
Params (`core/config.py:ForecastCalibrationSettings`, `config.models.calibration`; not set in `model_settings.yaml`, so defaults apply): nominal coverage 0.80 (constant), `minimum_matured_samples = 30` (>= 4), `coverage_tolerance = 0.05` (0..0.2). Eligible history rows: same instrument and exact horizon, status ok, `model_allowed_in_score`, out-of-fold with `fold_id`, `prediction_id`, `model_id`; row must be known (created_at/known_at) by the decision time AND by the end of its origin session AND by the target session; origin and target session before the decision day (decision-day prices excluded); stale prices skipped; duplicate prediction ids with different values removed; one event per realised outcome (max nonconformity, min hit across runs); all ensemble members must be present. Probability fields stay unavailable unless calibration is `calibrated` and matching probability evidence exists.
Edge: missing provenance, timestamps, prices, config, or decision time -> status `unavailable` with reason, band unchanged.
Feeds: [SIG-34] (poor calibration -> `confidence *= confidence_haircut`).

### MOD-07 Realised-outcome calibration table (MASE, directional, coverage)
`calibration.py:evaluate_forecast_calibration` L609-717, `_actual_horizon_return` L756, `_mase_scale` L793, `_calibration_score_and_label` L823, `calibration_lookup` L730.
```
actual = ln(P_{t0+h}/P_{t0}) in trading sessions after forecast date t0 (target session must exist in local prices; else pending)
MASE = mean|expected - actual| / scale ; scale = mean|ln P_{t}/P_{t-h}| over prices up to the first forecast origin (floor 1e-9)
direction hit = sign(expected)==sign(actual) ; coverage = mean(q10 <= actual <= q90) on interval rows only
grade: n<3 -> limited score 4.0 ; MASE<=1.0 and direction>=0.55 and coverage in [0.70,0.90] -> good 8.0 ; MASE<=1.5 and direction>=0.50 -> mixed 6.0 ; else weak 3.5
instrument label: mean score >=7 calibrated, >=5 partly calibrated, else low trust
```
Output columns `CALIBRATION_COLUMNS`; written to `model_calibration.{parquet,csv}`. Only forecasts whose target exists are scored; no backfill. Feeds [SIG] calibration lookup, [MOD-12].

### MOD-08 Probability admission (Brier, log loss, reliability by chronological fold)
`calibration.py:probability_admission` L971-1047, `user_facing_probability` L1050.
Matured rows (probability, outcome 0/1, forecast_date, target_date >= forecast_date) split into 3 contiguous date folds (needs 3*5 = 15 distinct dates). Per fold: Brier = mean (p-y)^2; log loss with p clipped to [1e-6, 1-1e-6]; reliability gap = weighted mean |mean p - mean y| over 5 bins. Admitted (`calibrated`) only if every fold after the first beats the base rate known before it (Brier strictly lower; fold 0 is warm-up) and every fold's reliability gap <= `MAX_RELIABILITY_GAP = 0.10`. Else `unavailable` with reason. Logistic scores are labelled `heuristic score X% (uncalibrated)` and never shown as probabilities.

### MOD-09 Per-horizon scoring rules (pinball, CRPS, Brier, coverage, sharpness)
`calibration.py:horizon_calibration_scores` L1116-1205, `_pinball` L1088, `_quantile_crps` L1069.
`pinball_tau(y, q) = max(tau*(y-q), (tau-1)*(y-q))` averaged over levels 5..95; `CRPS = 2*mean_{u in grid(2000)} pinball_u(y, Q(u))` with Q linear between available levels and linearly extended to 0 and 1; coverage_80 = share of actual in [q10,q90]; sharpness = mean(q90-q10). Each score is the **date-balanced mean** (mean of per-origin-date means); standard error = std(per-date means)/sqrt(independent dates), independent dates = longest chain of origin dates whose label windows (origin to target) do not overlap (needs `target_date`). `status = ok` only with >= `MIN_EFFECTIVE_DATES = 5` effective dates.

### MOD-10 Forecast score for the action composite
`models/forecast_scores.py:_forecast_score` L1081, `forecast_component_maps` L399, `_scoreable_forecast_rows` L359, `_choose_horizon_row_for` L1031.
`score = tanh( (expected_return * 252/h) / 0.30 )` clipped to [-1, 1] (annualised log return, 30% scale). Per instrument and model the row is chosen at horizon 60, else 120, 20, 5, 180, else the highest horizon, newest forecast_date (ties by run_id). TimesFM 3 shares the single `timesfm` family score (newest of 2.5/3.0; tie goes to 3.0). Rows must be status ok, `model_allowed_in_score` true, non-mock, finite positive integer horizon, dated at or before the decision time (a decision time without usable dates drops all rows). A score is ordinal evidence, not a percentage return. Feeds [SIG-04] (`score_toto`, `score_timesfm`, `score_baseline_ml`).

### MOD-11 Ensemble return distribution per instrument
`forecast_scores.py:forecast_return_distributions` L455-807.
Exact requested horizon only (no substitution): each allowed model contributes its latest row; q10/q90 from the row or `q50 -/+ 1.28*forecast_vol`; native 7-quantile vector if all extra levels present else [MOD-02]. Consensus quantiles = equal-weight mixture [MOD-05]; coverage = min over models; return components = median across models (or caller-supplied); calibrated probabilities = mean of member probabilities only when every member is admitted (`probability_calibration_status=calibrated`, calibration `good` at the same horizon). Status `available` needs valid target identity per model (registered `adj_close_log_return_<h>d`), model identity/horizon match, horizon-matched validation status in {good, mixed, weak, limited}, and a decision time with forecast dates (point-in-time). No decision time = legacy three-quantile view flagged `point_in_time_bound=False`. Invalid member -> whole instrument unavailable with reason.
Feeds: [SIG-34] (calibration, uncertainty), [SIG-32] (60-day q50 edge).

### MOD-12 Automatic promotion of optional models
`models/model_promotion.py:evaluate_model_promotions` L257, `_decide` L294-382, `promotion_floors` L385, `evidence_start` L249, `_paired_scores` L433; floors `core/config.py:PROMOTION_MINIMUM_MATURED_FORECASTS=100`, `PROMOTION_MINIMUM_FORECAST_ORIGINS=5`.
An optional model (`OPTIONAL_MODELS = timesfm, timesfm3, toto, chronos2`; `SHADOW_ONLY_MODELS = chronos2` never counts) is `counting` only if, on the evidence horizon (`promotion.evidence_horizon_days = 60`), using matured out-of-fold pairs against the baseline on the same instruments, dates, version and target:
`n >= max(config minimum_matured_forecasts 100, 100)` and `origins >= max(config minimum_forecast_origins 5, 5)`, AND `MASE_model < MASE_baseline` (strict), AND `direction_model >= direction_baseline`, AND calibration grade of the model != weak. Otherwise `not_proven` with the shortfall reason. Evidence window: origins strictly after `max(first verified local run date, pretraining cutoff)`; the only declared cutoff is `timesfm3 = 2023-11-30` (partial leakage evidence; never reused for TimesFM 2.5 or Toto 2.0). Per-version evidence is kept separate; the latest verified version decides the family. Unverifiable-provenance forecasts are excluded and counted. `independent_origins` (non-overlapping label windows) is published, not gated.
Params (`model_settings.yaml promotion`): enabled true, minimum_matured_forecasts 100, minimum_forecast_origins 5, evidence_horizon_days 60. `ensemble.allow_dynamic_weights: false`.

### MOD-13 Forecast target registry and return-space conversions
`calibration.py:adjusted_log_return_target` L881, `TARGET_REGISTRY` L911, `require_same_target` L917, `target_matches_evaluation` L932, `log_to_simple_return` L943, `simple_to_log_return` L951, `format_log_return_percent` L958.
Target id `adj_close_log_return_<h>d` for h in (5,20,60,120,180,504,1260): log return of adjusted close (dividends reinvested), listing currency, instrument sessions, gross of costs, input cutoff = forecast-date close. `simple = expm1(y)` (None if y > 700 or non-finite); `log = log1p(r)` (None if r <= -1). A forecast may only be evaluated on its own registered target (`TargetMismatchError`).

### MOD-14 Forecast uncertainty decomposition
`models/uncertainty.py:decompose_forecast_uncertainty` L28-144, `uncertainty_gate_reasons` L147.
```
aleatoric  = (q90 - q10) / (2*1.2815515655)                 # normal-equivalent scale, not a true sigma
epistemic  = population std of independent models' q50      # disagreement
data_quality_u = aleatoric * max(1 - coverage_ratio, min(forecast_age_days / maximum_forecast_age_days, 1))
total      = sqrt(aleatoric^2 + epistemic^2 + data_quality_u^2)   # heuristic root-sum-square, a ranking scale
flagged    = epistemic > high_disagreement_threshold
adjusted_confidence = base_confidence*(1 - confidence_haircut) if flagged else base_confidence
```
Independent models: a model is a clone if same model_id or all of q10/q50/q90 within `clone_return_tolerance` of an earlier one; `breadth_discount = effective/raw`; two different forecasts for one model id = conflict -> unavailable. Gate reasons: `forecast_uncertainty_config_missing|invalid`, `forecast_uncertainty_unavailable`, `forecast_model_disagreement`, `forecast_confidence_below_threshold` (effective confidence < `minimum_confidence`), `forecast_stale` (age > `maximum_forecast_age_days`). Params (`core/config.py:ForecastUncertaintySettings`, `config.models.forecast_uncertainty`; defaults, not set in `model_settings.yaml`): `high_disagreement_threshold = 0.05`, `confidence_haircut = 0.50`, `minimum_confidence = 0.35`, `maximum_forecast_age_days = 5`, `clone_return_tolerance = 1e-6`, `scenario_seed = 109`, `scenario_count = 256`.
Feeds: [SIG-34].

### MOD-15 Replayable forecast scenarios
`uncertainty.py:generate_scenarios` L180, `replay_scenarios` L229.
Seeded (`random.Random(seed)`) draws: pick one independent model uniformly, draw u~U(0,1), return `q50 + (u-0.5)/0.4*(q50-q10)` for u<0.5 else `q50 + (u-0.5)/0.4*(q90-q50)` (method `piecewise_linear_q10_q50_q90_v2`; legacy triangular method also replayable). Support = linear extension 1.25x beyond q10/q90; no tail statistic reported (`unavailable_bounded_support`). Same seed + inputs = same scenario list (replay evidence).

### MOD-16 Drift monitoring
`models/monitoring.py:assess_drift` L83-162.
Observations known at `as_of`, sorted; split at `midpoint = max(1, n//2)`; `score = |mean(recent half) - mean(earlier half)| / max(within-half std, 1e-6)` where within = sqrt(sum of squared deviations from each half's mean / n). `score >= alert_threshold` -> `warning` alert (review required, never promotes); needs `minimum_observations` (>= 2) unique timestamps and non-zero scale; else `unavailable`. Params (`core/config.py:ModelMonitoringSettings`): `minimum_observations = 4` (>= 2), `alert_threshold = 1.0`.

### MOD-17 Net-of-cost performance comparison
`monitoring.py:compare_net_performance` L165-211.
`net_t = realized_return_t - round_trip_cost_bps_t/10000`; paired dates must match exactly between model and a deterministic baseline; `excess = mean(net_model) - mean(net_baseline)`. Missing cost is never zero; negative cost, non-finite values, duplicate timestamps -> unavailable.

### MOD-18 Volatility challenger (GJR-GARCH(1,1) vs EWMA)
`models/volatility_models.py` (`volatility_model_report` L75, `gjr_garch_variance_forecast` L40, `ewma_variance_forecast` L33, `qlike` L61).
```
EWMA variance of the h-session log return: h * sigma_ewma_daily^2 / 252          # sigma from FEA-09 (lambda 0.97)
GJR-GARCH(1,1): arch_model(100*r, mean=Zero, vol=GARCH, p=1, o=1, q=1); variance = sum of h-step variance forecasts / 100^2
QLIKE = mean( R/F - ln(R/F) - 1 ), R = realised variance proxy = sum of r^2 over the same h sessions, F = forecast; both floored at 1e-12
```
Rolling origins: first at `min_train=252`, then every `step=21`, data strictly before each origin; both models scored on the same origins. `arch` is optional: missing = `unavailable`; non-convergence = EWMA value with `warning`. Shadow challenger only: no live weight.

### MOD-19 Local model zoo (deterministic research baselines)
`models/model_zoo.py:run_model_zoo` L163, `_estimate` L326, `_linear_slope` L350, `_ar1_drift` L361 (schema `model-zoo.v2`).
Runnable ids and drift per day: naive_drift = last return; historical_median = median of all returns; linear_ridge = `sum(x*y)/(sum(x^2)+1e-3)` on demeaned time vs log price; elastic_net same with penalty 0.05; robust_regression = median return; state_space = EWMA(alpha 0.2) of the last 180 returns; econometric_ar = AR(1) coefficient `phi = sum(r_{t-1} r_t)/(sum(r_{t-1}^2)+1e-6)` projected h steps (`|phi|>=1` -> mean). Output `expected = drift*h`, `forecast_vol = std(last 180, ddof=1)*sqrt(252)*sqrt(h/252)`, `q10/q90 = expected -/+ 1.28*interval`. Optional cards (tree_boosting, timesfm, timesfm3, toto, chronos2) report unavailable unless the local weight inventory says live-ready; all rows `selection_state=not_selected`, `validation_scope=walk_forward_required`, `execution_allowed=false`. Licences in cards: TimesFM 3.0 non-commercial (owner accepted personal use), Chronos-2 Apache-2.0.

### MOD-20 TimesFM adapter conversion
`models/timesfm_adapter.py:timesfm_level_forecast_to_results` L327-422, `_level_to_log_return` L538, `_quantile_vol_proxy` L544, `probability_positive_return` L553.
Model returns price LEVELS: `y = ln(level) - ln(last_value)` (level or last <= 0 -> invalid). q10/q50/q90 from native deciles; q25 = mean of native q20,q30; q75 = mean of native q70,q80; `expected_return = q50` (`point_statistic = median`). `forecast_vol = (q90 - q10)/2/1.2816` (not annualised). `heuristic_probability_positive = 1 - interp(0; quantile values, levels)` (clamped at outer levels, no tail extrapolation; heuristic until admitted [MOD-08]). Horizon beyond model steps -> `skipped`, `model_allowed_in_score=false`. Backends: `transformers` (`google/timesfm-2.5-200m-transformers`, context 2048) or `timesfm` package; `local_files_only=true`, `allow_remote_download=false`; TimesFM 3.0 in `timesfm3_adapter.py` (`models/timesfm/timesfm-3.0-pytorch`).

### MOD-21 Toto adapter conversion
`models/toto_adapter.py:toto_quantiles_to_log_return_results` L399-482, `_forecast_universe_live` L233.
Input quantile tensor `(9 deciles, batch, variates, horizon)` of DAILY log returns (levels 0.1..0.9). Horizon return = sum of daily returns: 20,000 seeded draws (`default_rng(0)`), each day's quantile function linear between deciles with linear tails, summed over days; q10/q25/q50/q75/q90 of the sums (horizon 1 uses the deciles directly). Quantile method `toto_daily_step_simulation_v1`, point statistic `median_of_sum_of_independent_daily_draws`. Non-finite or decreasing deciles raise `ValueError` -> unavailable. Universe runs forecast all instruments jointly with cross-variate attention (series ids zero); missing observations masked, never imputed with zero. Model `Datadog/Toto-2.0-1B` (`model_settings.yaml`: context 2048, decode block 768, local files only).

### MOD-22 Optional LightGBM cross-sectional ranker (research/shadow)
`models/cross_sectional_ranker.py` (`fit` L213, `score` L230, `walk_forward_scores` L246, `_quantile_target` L178, `_train` L188; id `gbdt_rank_63`).
Target: per decision date, quintile 0-4 of `fwd_total_<h>` (`(rank-1)*5 // count`, ties average rank). `LGBMRanker(objective=lambdarank, n_estimators=50, learning_rate=0.05, num_leaves=15, min_child_samples=20, subsample=1.0, colsample_bytree=1.0, random_state=42, deterministic, n_jobs=1)`, one query group per date. Leakage guards: feature ids may not start with `fwd_`/`label_`; a training label must be available (`label_available_at_<h>`) by the fold's validation start; rows with non-finite feature/label are dropped, never imputed; `score` returns NaN where a feature is not finite. Preflight minima: 120 decision dates, 20 instruments per date, 400 train labels and 100 validation labels per fold, 8 non-overlapping periods, membership PIT grade `observed`, else `insufficient_evidence`. Needs `lightgbm` (absent = `unavailable`). Never registers, promotes or trades (`execution_allowed=false`).

### MOD-23 Coverage audit and model availability
`models/coverage_audit.py:build_coverage_audit` L104 (`coverage-audit.v1`; dimensions geography, sector, size, currency, listing; `CoverageThresholds`: `minimum_observation_coverage 0.8`, `minimum_history_observations 2`); `models/registry.py:model_availability` L13, `require_scoreable_model` L112.
Audit counts universe members per bucket with observed prices, forecasts, calibration (point-in-time membership when available, else current configuration, stated). Availability: baseline always true; timesfm/toto/chronos2/timesfm3 true only if local weights are live-ready AND (when registered) the training registry champion/approved artefacts verify by checksum; retired or unverifiable models fail closed with a reason; scoring a registered model requires state in {approved, challenger, champion} and verified artefact hashes.


## Analysis: stock metrics, evidence, peers, sector adapters (ANA)

Package `src/etf_cockpit/analysis/`. Normal (non-bank) stocks only (`configs/stock_fundamentals_v1.yaml scope.excluded_sectors: [Banks, Bank, Savings banks]`; banks and ECs use ANA-SB). Pure, no I/O, no clock. Evidence states of one fact (`stock_metrics.VALUE_STATUSES`): observed, reported_zero, derived, estimated_scenario, partial, unavailable, not_applicable, conflicted, stale, invalid; only observed/reported_zero/derived feed a ratio. A missing fact is `unavailable`, never 0. Metric status: ok | not_meaningful | unavailable (`Metric`). `_ok` turns a non-finite result into not_meaningful.

### ANA-01 Point-in-time period and TTM window selection
`analysis/stock_metrics.py:known_periods` L247-270, `flow_window` L273-306, `window_sum` L309, `statement_usable_at` L242.
```
usable_at = max(known_at, available_at); period used only if usable_at <= decision_time
per (period_end, period_type) keep latest usable_at; tie -> source rank (sec|esef|oam|filing|official first), then source, source_ref
TTM = last 4 quarters ("Q"): gaps 55..130 days, span 240..300 days, one currency; FY = latest "FY" period
window = TTM if ttm.end >= fy.end else FY; every field must be usable in every period, else None (no older fallback)
window_sum(name) = sum over periods; any missing -> None
```
Params: `reporting.quarters_for_ttm: 4`, `reporting.ttm_span_days: [240, 300]`. SHARES periods excluded (see ANA-02). Edge: None -> metric `unavailable` with `_no_window` reason (needs 4 consecutive quarters or one FY).

### ANA-02 Balance, share-count and staleness rules
`stock_metrics.py:balance_near` L320, `opening_balance` L338, `latest_balance` L344, `latest_reported_shares` L353, `share_count_is_stale` L375; `stock_evidence.py:_Builder.shares` L466-502.
Closing balance = period nearest `window_end` (tolerance 45 d; opening = nearest to `window_end - 365 d`, tolerance 40 d); nearest period decides, unusable -> None (no stand-in). Shares: only provenance `sec_dei`/`esef_reported`, published <= decision_time, latest instant; conflicting counts or state != observed -> None. Stale if `(decision - published).days > 400` (`reporting.max_balance_staleness_days`). Filed vs provider count must agree within 25% (`valuation.share_count_tolerance`) after `split_factor` (product of split ratios in (after, through]); unverified split basis, stale count or disagreement -> market cap unavailable (fail closed).
Feeds: [ANA-04].

### ANA-03 Currency handling
`stock_metrics.py:to_currency` L394, `minor_unit` L385; `stock_evidence.py:price_in_reporting` L442.
`value = amount * minor_factor_src / minor_factor_tgt`; same major currency -> no FX; else `* fx_rate` (target units per source major unit at the same date), missing or <= 0 rate -> reason `currency_mismatch` (never mixed). Minor units `reporting.minor_currency_units`: GBp,GBX -> (GBP, 0.01); ILA -> (ILS, 0.01); ZAc -> (ZAR, 0.01). Price is as-traded (restored from adjusted series by `stock_universe.as_traded_close`; never fed to returns). A field tagged `__currency_<f> = currency_mismatch` is `conflicted`. P/E history needs the same major currency (no daily FX series).

### ANA-04 Market cap, enterprise value, P/E, P/B, yields
`stock_metrics.py:market_cap` L527, `multiple` L550, `yield_of` L562, `dividend_yield` L570; `stock_evidence.py:_Builder.market_cap` L504, `valuation_metrics` L949, `_ordinary_income` L288, `_claims_outside_parent_equity` L255.
```
mcap = price_in_reporting x filed_shares        (None unless price>0, shares>0; cross-check price x shares vs provider cap within 25%)
claims_outside = TA - TL - equity_parent  (0 if |.|<=1e-6*TA; must be >= reported minority_interest)
EV = mcap + net_debt + claims_outside + preferred_equity   (all legs on the SAME balance date; preferred tag must exist, report 0 explicitly)
ordinary_income = per period: net_income_common | net_income_parent - preferred_dividends | net_income_parent if preferred==0 and no temporary equity; else unavailable
P/E = mcap / ordinary_income ; EV/EBIT = EV / EBIT ; EV/Sales = EV / revenue ; P/B = mcap / (equity_parent - preferred_equity)
earnings_yield = ordinary_income/mcap ; fcf_yield = FCF/mcap ; ebit_ev_yield = EBIT/EV (EV>0) ; dividend_yield = DPS_12m / price
```
Edge: denominator <= 0 -> `not_meaningful (loss)`, never a negative multiple; numerator <= 0 -> not_meaningful. EV and EV/x also need balance and flow dates within 45 d (`reporting.balance_flow_tolerance_days`). Feeds: [ANA-12], [ANA-14].

### ANA-05 Profitability and growth ratios
`stock_metrics.py:roe` L428, `effective_tax_rate` L438, `nopat` L448, `invested_capital` L454, `roic` L463, `margin` L479, `cagr` L579; `stock_evidence.py:roe_roic` L598, `growth` L789.
```
ROE   = sum(net_income_parent, window) / closing equity_parent        (equity_close <= 0 -> not_meaningful)
tax   = clamp(income_tax / pretax_income, 0, 0.40) ; 0 if pretax <= 0
NOPAT = EBIT_window x (1 - tax)
IC    = equity_parent + ib_debt + lease_liabilities(if reported, else 0) - cash_sti   (cash alone if STI unknown, noted)
ROIC  = NOPAT / IC_close ; IC_open must be finite and > 0 (validated, not in the denominator)
margin(gross|EBIT|net) = item_window / revenue_window  (revenue <= 0 -> not_meaningful)
CAGR  = exp((ln end - ln start)/years) - 1 over consecutive FYs (start,end > 0); years = growth.years = 3 -> needs 4 FYs, 345..385 d apart
```
Edge: non-zero minority interest blocks ROIC (`ownership scope mismatch`) and strips parent income from other metrics (`_without_nci_income`); identity/anomaly blocks per [ANA-07].

### ANA-06 Cash flow, leverage and cash-conversion ratios
`stock_metrics.py:free_cash_flow` L488, `net_debt` L496, `ebitda` L503, `net_debt_to_ebitda` L509, `debt_to_equity` L518, `cash_conversion` L815, `interest_cover` L824, `dilution` L839; `stock_evidence.py:balance_metrics` L830, `fcf_conversion` L1070.
`FCF = CFO - |capex|` (capex = PP&E + intangibles; label `CFO-capex, not FCFE`). `net_debt = ib_debt + lease(if reported) - cash_sti` (latest balance, cash only if STI unknown). `EBITDA = EBIT + |D&A|` (window). `ND/EBITDA = net_debt/EBITDA` (EBITDA <= 0 -> not_meaningful). `D/E = ib_debt / equity_parent` (equity <= 0 not_meaningful). `fcf_conversion = FCF / net_income_parent`. `dilution = shares_close/shares_open - 1`. `interest_cover = EBIT/|interest|`. Net debt must be within 45 d of the flow window and not stale (>400 d).

### ANA-07 Accounting identities and anomaly guards (block, never clamp)
`stock_metrics.py:cash_rollforward_check` L725, `balance_identity_check` L752, `anomaly_guards` L781; `stock_evidence.py:_balance_block` L714, `_tiny_denominator` L773.
```
cash roll-forward: opening cash + CFO + CFI + CFF + FX effect = closing cash   tol = max(1, 0.05*|closing|) (ROLLFORWARD_TOLERANCE=0.05; default 0.01)
balance identity:  TA = TL + equity_parent + NCI (+ temporary_equity)           tol = max(1, 0.01*|TA|)
guards: equity < 0 ; cash > total assets ; |denominator| < 1e-3 x scale (revenue or total assets)
```
A failed check -> matched ratios `unavailable` with reason "accounting identity ... blocked, not clamped". A missing leg = `unavailable` check (does not block).

### ANA-08 Quality and forensic scores
`stock_metrics.py:piotroski_f` L857, `altman_z` L884, `beneish_m` L905, `accruals_ratio` L806, `gross_profitability` L942, `sbc_adjusted_fcf` L953, `buyback_yield` L963, `shareholder_yield` L970, `funds_from_operations` L1022; `stock_evidence.py:quality_metrics` L1101, `sector_metrics` L1175.
```
Piotroski F = count of 9: ROA>0; CFO>0; ROA up; CFO/TA>ROA; ib_debt/TA down; current ratio up; share_issuance<=0; gross margin up; revenue/TA up
Altman Z = 1.2(CA-CL)/TA + 1.4 RE/TA + 3.3 EBIT/TA + 0.6 mcap/TL + revenue/TA
Beneish M = -4.84 + .920 DSRI + .528 GMI + .404 AQI + .892 SGI + .115 DEPI - .172 SGAI + 4.679 TATA - .327 LVGI
accruals = (NI - CFO)/avg TA ; gross_profitability = GP/TA ; SBC-adj FCF = FCF - SBC
buyback_yield = gross_buybacks/mcap ; shareholder_yield = (dividends + buybacks - issuance)/mcap
FFO = NI + D&A - gains on property sales + RE impairments (all four legs reported)
```
Piotroski, Beneish, dilution need two consecutive FYs (345..385 d), one currency; `sector_applicable=False` -> not_meaningful. Sector metrics (ptbv, rote, credit_cost, nii_to_assets, combined_ratio, ebit_ev_yield_5y, fcf_yield_3y, ffo_yield) are display or metric-set inputs.

### ANA-09 Valuation versus own history and versus peers
`stock_evidence.py:history` L1333, `_pe_at` L1380, `peer_context` L1406; `stock_metrics.py:percentile_rank` L594, `median` L605.
`pe_percentile = share of past month-end P/E readings <= today's P/E`; each reading rebuilt from filings known at that date (price x share count at that date / TTM ordinary income, income > 0). Window `valuation.history_years: 5`, needs `history_min_points: 12` readings. `pe_vs_peers = own P/E / median(peer P/E, instrument excluded) - 1`; ok only with `peers.min_for_score: 3` peers. Peer stats also for ev_ebit, ev_sales, pb (premium), roe, ebit_margin, fcf_yield, dividend_yield, revenue_cagr (median only).

### ANA-10 Reverse valuation (implied growth)
`stock_metrics.py:implied_growth_from_pe` L613, `implied_growth_from_dcf` L646, `_dcf_value` L636; `stock_evidence.py:reverse_valuation` L1427.
```
P/E trailing = payout (1+g)/(r-g)  ->  g = (r - payout/PE) / (1 + payout/PE) ; payout = |dividends|/ordinary income (> 0)
DCF: find stage-1 growth g in [-0.5, 1.0] by 80-step bisection s.t. sum_{t=1..N} FCF(1+g)^t/(1+r)^t + FCF(1+g)^N (1+tg)/(r-tg)/(1+r)^N = mcap
```
Params: `valuation.cost_of_equity: null`, `terminal_growth: null` (left empty on purpose), `stage1_years: 5`. With r unset, both are `unavailable` (the app never invents a cost of equity). Needs FCF > 0, tg < r. Display only (not scored).

### ANA-11 Linear sub-score and loss rule
`stock_evidence.py:linear_score` L223, `_sub` L1456, `_metric_sub` L1465.
`score = round(10 x clamp((v - low)/(high - low), 0, 1), 4)`; `low` may exceed `high` (lower is better); `low==high` -> None. Ladder (config `scoring.value|quality.<key>.{low,high,weight}`): earnings_yield, fcf_yield, ebit_ev_yield 0..0.10; pe_history_percentile 1.0..0.0; pe_vs_peers_discount -0.5..0.5; dividend_yield 0..0.06; ffo_yield 0..0.12; roe 0..0.20; roic 0..0.15; ebit_margin 0..0.25; net_debt_to_ebitda 4.0..0; fcf_conversion 0..1.0; revenue_cagr -0.05..0.10; gross_profitability 0..0.50; analyst eps_estimate_change_90d -0.10..0.10, up_share_30d 0..1. A known loss (`not_meaningful` with "loss" in reason) scores `loss_subscore = 0.0`, not missing. Metric with undated, future-dated or `age > 400 d` `as_of` -> score None (`metric_freshness_reason`).

### ANA-12 Cohort percentile sub-score with shrinkage and bands
`stock_evidence.py:_cohort_sub` L1532, `_pick_cohort` L1484, `_band` L1513, `_observations` L1504; `peer_cohorts.py:weighted_empirical_cdf` L688.
```
cohort = first of industry -> sector -> region -> universe with >= scoring.cohort.min_peers (3) peers reporting the metric (self excluded)
shrinkable (roe, roic, ebit_margin, fcf_conversion, revenue_cagr): w = n/(n+k), k = scoring.shrinkage.k = 4, n = FY count carrying all fields (>=1)
   target = w*raw + (1-w)*median(cohort)   (no median -> not scored)
percentile p = mid-rank CDF (below + 0.5*ties)/N (equal weights) ; score = 10*p, or 10*(1-p) if lower_is_better
yield inputs (earnings/fcf/ebit_ev yield, roe, roic, ebit_margin): value <= 0 -> score capped at scoring.cohort.negative_yield_score_cap = 0.0
band p10/p90 = bootstrap_percentile_interval (200 draws, seed = crc32("<id>|<metric>")), informational, never raises score
```
No cohort context at all -> shrinkable inputs unscored; others keep the linear ladder (`cohort_level=absolute_unadjusted`).

### ANA-13 Component assembly (three score components)
`stock_evidence.py:_assemble` L1661, `value_component` L1737, `quality_component` L1765, `analyst_component` L1787, `_freshness` L1720, `_not_scorable_reason` L1622.
```
score_10 = round( sum(w_i x s_i) / sum(w_i) , 2 ) over inputs with a score, if count >= min_inputs (value 2, quality 2, analyst_revision 1)
value inputs:  earnings_yield, fcf_yield, ebit_ev_yield, pe_history_percentile, pe_vs_peers_discount (weight 1 each)
quality inputs: roe, roic, ebit_margin, net_debt_to_ebitda, fcf_conversion, revenue_cagr (weight 1)
   net_debt_to_ebitda: EBITDA<=0 and net_debt<=0 -> 10.0 ("net cash"); EBITDA<=0 and net_debt>0 -> 0.0
analyst: eps_change_90d = eps_now/eps_90d_ago - 1 (eps_90d_ago > 0); up_share_30d = up/(up+down) if up+down >= min_analysts 3; snapshot age <= 120 d, known_at <= decision, no missing/negative field
```
Freshness: `stale` if newest period_end older than 400 d -> all inputs excluded (display only). Not scorable (`scoring.not_scorable.industries`: Biotechnology, Gold, Silver, Copper, Other Precious Metals & Mining, Other Industrial Metals & Mining, Uranium) without positive revenue -> value and quality unavailable (never 0). `scoring.metric_sets` (none shipped) can override input lists. Component band = weighted mean of input bands. Feeds: [SIG] stock scores, `analysis/decision/stock.py`.

### ANA-14 Label boundaries and band stability
`stock_evidence.py:label_boundaries_from` L1825, `band_is_label_stable` L1835.
Boundaries `scoring.uncertainty.label_boundaries = [4.0, 5.0, 6.5, 8.0]` (code default same). A label is entered at `score >= boundary`; `label_stable = (#boundaries <= band_low) == (#boundaries <= band_high)`; invalid band -> False. Bands use quantiles 0.10/0.90 (`scoring.uncertainty`). Text thresholds `text.strong_score 7.0`, `text.weak_score 4.0` (read by `application/stock_views`), `percentile_cheap 0.25`, `percentile_expensive 0.75`, `peer_premium_pct 0.10` (read by `stock_text.describe_stock`; templates, no LLM). Feeds: `final_label_from_scores` [SIG].

### ANA-15 Point-in-time peer cohort construction
`analysis/peer_cohorts.py:construct_cohort` L187-405, `_cohort_levels` L878, `_deduplicate` L1013 (`PEER_RULE_VERSION=peer-rules.v1`, `FUND_PEER` rule `fund-peer-rules.v2`).
```
visible: known_at <= decision_time and effective_at <= effective_at (else future_known / future_effective); per instrument keep max (effective_at, known_at, revision, hash)
excluded: target itself or same entity_id; inactive/not_yet_active; invalid value; weight <= 0; classification cutoff mismatch; superseded revisions
levels (stock, no scope): industry+sector+country+currency+size+business_subtype -> drop the last field each step -> "stock:broad" (all)
scope levels: SECTOR(sector,UNIVERSE) | INDUSTRY(sector+industry,SECTOR,UNIVERSE) | BUSINESS_MODEL | ETF_CATEGORY | ETF_EXPOSURE_PEERS | FUND_PEERS(ordered dimensions)
pick FIRST level with >= minimum_support (default 3) members after de-duplication by economic_strategy_id|entity_id|instrument_id; else the last (widest) level
coverage = candidates / relevant ; parent = next wider level (used as the shrinkage prior); cohort_hash = sha256 of canonical payload
```
Feeds: [ANA-16], decision domains (`analysis/decision`), fund peers.

### ANA-16 Robust peer rank: winsor, weighted mid-rank CDF, effective sample size, shrinkage, bootstrap
`peer_cohorts.py:calculate_peer_metric` L549, `normalize_peer_metric` L408, `weighted_empirical_cdf` L688, `effective_sample_size` L700, `bootstrap_percentile_interval` L709.
```
med = median(v), MAD = median|v - med| ; MAD>0: clip v and target to [med - 3 MAD, med + 3 MAD] (winsor_mad=3.0)
p   = (sum w[v<t] + 0.5 sum w[v==t]) / sum w                      (weighted mid-rank CDF)
ESS = (sum w)^2 / sum w^2                                          (Kish)
p_parent = same CDF on the parent cohort (default 0.5 when empty)
shrunk = (ESS*p + S*p_parent)/(ESS + S), S = shrinkage_strength = 5.0
bootstrap: samples=400, peers resampled with replacement (random.Random(seed) MT19937 stream), stat = (ESS*rank + S*p_parent)/(ESS+S), interval = sorted draws at int(q*(samples-1)), q = 0.025, 0.975
z = NormalDist().inv_cdf(clamp(shrunk, 0.01, 0.99))
```
`normalize_peer_metric` shapes: higher_is_better (as is); lower_is_better (percentile and interval flipped 1-x); target_band (x -> max(low-x, x-high, 0), reversed); threshold_or_plateau (x -> min(x, plateau)); gate and context_only -> `N/A` (`METRIC_SHAPE_NOT_RANKED`). Edge: not applicable -> `METRIC_INAPPLICABLE`; target not finite -> `TARGET_VALUE_INVALID`; no usable peer -> `PEER_VALUES_UNAVAILABLE`; support < minimum_support -> `PEER_SUPPORT_BELOW_MINIMUM` (no ranking on thin support). Stock sub-scores [ANA-12] reuse the CDF and bootstrap (equal weights, parent 0.5, strength 0, q 0.10/0.90, 200 draws).

### ANA-17 Peer projection and adapter registry
`peer_cohorts.py:build_peer_projection` L753, `AdapterRegistry` L139, `peer_result_hash` L874 (`PEER_COHORT_CONTRACT=peer-cohort.v1`).
Selects the sector adapter (`registry.select`, default `stock:broad`), builds the cohort [ANA-15], ranks the metric [ANA-16] (only if the adapter lists it), freezes the universe (`universe_version` hash) and writes `result_hash = sha256(canonical projection)`. Stored params: minimum_support 3, bootstrap_samples 400, winsor_mad 3.0, shrinkage_strength 5.0, seed. Same inputs and seed -> same hash.

### ANA-18 Automatic stock peers and cohort levels (legacy score path)
`analysis/stock_peers.py:auto_peers` L51, `size_band` L34, `cohort_members` L104, `PeerIndex` L118.
`score = 3*[same industry] + 2*[same sector] + 1*[same region] + 1*[same size band]` (`peers.weights`); a peer must share industry or sector and have `score >= peers.min_score (2)`; sort by (-score, id); keep `peers.max_auto (8)`. `size_band = #edges <= market_cap_eur_bn`, edges `peers.size_bands_market_cap_eur_bn: [2, 10, 50]`. User-picked peers (`data/stock_peers`) come first with score 99. Cohort levels for [ANA-12]: industry -> sector -> region -> universe (empty trait never matches; self excluded). Labels: `stock_labels.sector_label` maps Yahoo names to GICS (e.g. Technology -> Information Technology, Healthcare -> Health Care), `country_label` aliases (US -> United States).

### ANA-19 Financial-institution adapter (bank, insurer, diversified)
`analysis/financial_sector_adapters.py:build_financial_institution_projection` L280-513, `_stress` L674 (`financial-institution-adapter.v1`, formulas `financial-formulas.v1`, id `sector:financials`).
Ingests typed evidence rows, computes no ratio itself. Formula set by model: bank 33 metrics (cet1_ratio, total_capital_ratio, capital_headroom, leverage_ratio, nsfr, lcr, NIM, cost_income_ratio, ROE, ROTE, loan_deposit_ratio, npl_ratio, cost_of_risk, coverage_ratio, payout_headroom, P/B, P/TBV ...); insurer 8 (combined/loss/expense ratio, solvency_capital_ratio, reserve_adequacy, premium_growth, investment_yield, reinsurance_exposure); diversified 5. Industrial metrics -> `inapplicable`: free_cash_flow, dcf, altman_z, generic P/E, current/quick ratio, roic, industrial_leverage.
```
regulatory metrics (cet1, capital ratios, LCR, NSFR, leverage, requirement, headroom, stage 2/3, solvency): available only if as_of age <= 400 d and fact_category pillar3 (stage metrics: pillar3 or ifrs); else unavailable
confidence_i = min(1, authority.rank/100) ; regulatory metric from non-OFFICIAL/ISSUER source: min(conf, 0.55)
aggregate_confidence = sum(conf over available) / (#metrics in the model's set); no usable high-authority critical metric (bank: cet1+total capital; insurer: solvency; diversified: capital_ratio) -> min(agg, 0.55 if critical row exists else 0.45)
authority "high" iff agg >= 0.8 and a critical metric is usable; execution_allowed=false always
stress(name in credit_loss, funding, market) = -(|shock_rate| * exposed_amount / capital_base)   (exposed >= 0, capital_base > 0 else unavailable)
```
Equity certificates (`MING`, tag equity_certificate) are delegated to ANA-SB. `bank_metric_acceptance_report` lists available vs unavailable bank metrics.

### ANA-20 Bank metric facts from statement rows
`analysis/bank_metric_facts.py:_financial_metric_facts` L65-422 (feeds ANA-19).
Latest row per canonical metric by (effective, known); opening balances from the same filing's prior-year comparative (one year earlier within 10 d, same currency and scope; absent -> missing, never 0). Derived facts need same period, currency, scope or carry a limitation:
```
loan_deposit_ratio = loans/deposits ; cost_income = |opex| / (NII + fees + other income) ; ROE = NP_attrib / avg(open,close equity) ; ROTE same on tangible equity
NIM = NII / avg(interest-earning assets) (fallback avg total assets, "disclosed proxy") ; cost_of_risk = impairment / avg(gross loans) (net loans proxy flagged)
loan_growth, deposit_growth = close/open - 1 ; coverage_ratio = loss_allowance / stage_3 ; payout_headroom = 1 - dividends/net_profit
fee_income_mix, other_income_mix = component/(NII + fees + other) ; capital_headroom = CET1 ratio - CET1 requirement (both pillar3, same unit)
```
Edge: denominator <= 0 -> `invalid_denominator`; fact category: pillar3 / ifrs / market / issuer_apm / calculated; calculated facts get authority MANUAL.

### ANA-21 Cyclical adapters (energy, materials, industrials)
`analysis/cyclical_sector_adapters.py:build_cyclical_projection` L224, `_cycle_adjusted_valuation` L720, `_checks` L828, `_scenario` L861, `_history` L844 (`cyclical-sector-adapter.v1`, ids `sector:energy|materials|industrials`).
Common metrics: spot_cycle_margin, normalised_margin, capital_intensity, cycle_adjusted_ev_to_earnings, enterprise_value, revenue, trough_interest_coverage; energy/materials add production, unit_cost, reserves, resource_life, realised_price, hedge_ratio, sustaining_capex, decommissioning (materials: inventory); industrials add order_backlog, book_to_bill, backlog_quality, aftermarket_mix, utilisation, working_capital, customer/project_concentration. Prohibited: generic P/E, FCF, industrial_leverage.
```
cycle history adequate iff >= 2 distinct, non-overlapping cycles (known_at <= decision); else normalised_margin and the multiple are unavailable
cycle_adjusted_EV/E = EV / (normalised_revenue x normalised_margin)   (EV, revenue > 0; margin > 0; same unit/standard/period)
checks: cycle_adjusted_ev_to_earnings <= 12.0 ; trough_interest_coverage >= 2.0  (failed = cycle_distress_threshold_breached)
scenario(commodity_price, input_cost, demand_rate) = sign * shock_rate * exposed_amount / portfolio_base ; sign = -1 for input_cost else +1 ; |shock|<=1, exposed >= 0, base > 0
confidence = available/applicable (x0.6 if history inadequate; x0.8 if any scenario unavailable)
```

### ANA-22 Real-asset adapters (REIT, utility, infrastructure)
`analysis/real_asset_sector_adapters.py:build_real_asset_projection` L198, `_derived_reit_results` L383, `_checks` L450, `_stress` L494 (`real-asset-adapter.v1`; ids `sector:real_estate|utilities|industrials`).
```
FFO  = net_income + D&A - property_sale_gains + real_estate_impairment      (all legs, same period, else unavailable)
AFFO = FFO - maintenance_capex + recurring_adjustments (expansion capex excluded)
checks: payout = distributions / (AFFO for REIT, operating_cash_flow else) ; leverage = net_debt / EBITDA ; interest_coverage = EBITDA / interest_expense ; FFO and AFFO reconciliation (math.isclose)
stress(rate, inflation, refinancing, nav_sensitivity) = shock_rate * exposed_amount / base_amount  (base > 0)
```
Reported NAV (REIT) or RAB (utility/infrastructure) stays `unavailable` unless supplied; non-positive base or negative payout numerator -> unavailable.

### ANA-23 Innovation adapters (software, semiconductors, healthcare, biotech)
`analysis/innovation_sector_adapters.py:build_innovation_projection` L261, `_derived_software_metrics` L465, `_derived_sector_metrics` L424, `_checks` L506 (`innovation-sector-adapter.v1`; caps `INNOVATION_CONFIDENCE_CAP=0.95`, `INNOVATION_MANUAL_CONFIDENCE_CAP=0.75`).
```
software dilution_rate = (diluted_shares - basic_shares)/basic_shares ; disclosed value must match within rel 10% / abs 0.005 else unavailable (statement_mismatch); diluted < basic -> invalid_share_order
biotech cash_runway_months = cash_balance / monthly_burn (burn/12 if per year; burn > 0; same period); dilution_rate = potential_dilution_shares / shares_outstanding (rel 10% / abs 0.005 tolerance)
confidence = available/applicable ; x0.8 if any check is partial/unavailable ; x0.9 if an event has no outcome probability (and is not "not_applicable") ; min(conf, 0.95) ; manual evidence min(conf, 0.75) ; valuation_status always "confidence_capped_inapplicable" (generic P/E, leverage, EV/EBITDA, FCF yield are not applied)
```
Events: pipeline_stage, trial_milestone, regulatory_milestone, patent_exclusivity, product_concentration, reimbursement_decision (contextual evidence only).

### ANA-24 As-traded price restoration and market inputs
`analysis/stock_universe.py:with_as_traded_factors` L170, `as_traded_close` L207, `market_inputs` L360, `live_decision_time` L70.
```
as_traded_close(d) = stored_close(d) x prod(stock_split ratios dated strictly after d)      (split on d is already in its traded price)
```
Needs `actions_evidenced` True on row d and every later row, valid split history, positive close; else None with reason (fail closed). `dividends_per_share_12m = sum(dividends in (d-365, d]) x as_traded_close / stored_close`, only if the trailing year is fully observed (gaps <= 10 days), same currency and evidenced; else None with reason. Valuation price must be <= `reporting.max_valuation_price_age_business_days` (5) old. Month-end price series (complete months only) feeds [ANA-09]. Provider market cap is rolled to the price date by `close_now/close_then` and dropped after 400 d (`valuation.provider_cap_max_age_days`). `live_decision_time`: now if price data is within `LIVE_GRACE_DAYS=5`, else 23:59:59 UTC of the data date.

### ANA-25 Universe evidence build and financial routing
`stock_universe.py:build_universe_evidence` L573-695, `with_sector_route` L698, `financial_route_reason` L55, `get_universe_evidence` L777.
Per stock: periods (`store.periods_for`), snapshot, analyst, price frame -> `MarketInputs` -> first-pass `build_stock_evidence`. Excludes lifecycle-ended stocks and `scope.excluded_sectors` (`out_of_scope_sector`). Peer values (9 keys `PEER_METRIC_KEYS`) and cohort values (16 keys `COHORT_METRIC_KEYS`) use only available, fresh metrics. Second pass: `auto_peers` [ANA-18] plus user peers, cohorts per level, `build_stock_evidence(..., peer_values, cohort_values)`. Routing: Financials/insurance sectors (tokens `financ`, `insur`, `assurance`; never `bank`/`savings`) get value and quality `unavailable` (`sector_route_missing`) unless the industry is fee-based (asset management, data and exchanges, insurance brokers); blank industry fails closed. Cached by fundamentals file stamp.

### ANA-26 Screening engine
`analysis/screening.py:run_screen` L166, `ScreenQuery.checksum` L145, `records_checksum` L228.
Filters AND-ed: `eq` (casefolded text), `min` (>=), `max` (<=) on finite numbers; missing or non-numeric never matches; a filter on an absent field returns no rows. Sort stable per key in reverse order; rows without a value go last. Result carries `query_checksum` and `input_checksum` (SHA-256 of canonical JSON), `unavailable_fields` warnings and `execution_allowed=false`. No provider, model or persistence.


## Analysis: funds, fixed income, ETF look-through, tax context, macro scenarios, candles (ANA)

Package `src/etf_cockpit/analysis/`. Pure, deterministic, `execution_allowed=false`. Missing evidence gives `unavailable`/`partial` plus a reason code, never zero. Bond maths: `Decimal`, prices per 100 face, outputs quantised 1e-10.

### ANA-40 Entitlement and accrued interest
`analysis/fixed_income_analytics.py:cashflow_entitled` L438-447, `accrued_interest` L450-490
```
entitled(flow,S) = payment_date > S and (ex_coupon_date is None or S < ex_coupon_date)
owed = sum(amount) of coupons with accrual_end <= S and entitled
open coupon (accrual_start <= S < accrual_end): e=YF(start,S), f=YF(start,end)
  ACT/360, ACT/365F: amt = face*coupon_rate*e ; else amt = flow.amount*e/f
  ex_coupon_date <= S < payment_date: amt -= flow.amount        # negative accrual
accrued per 100 = (owed + amt)/face*100
```
YF = `data/market_calendar.py:MarketCalendarService.year_fraction` (ACT/360, ACT/365F, 30/360-US, 30E/360, ACT/ACT-ISDA). f<=0 raises `FixedIncomeAnalyticsError`.

### ANA-41 Price from yield, yield from price (periodic compounding)
`fixed_income_analytics.py:clean_price_from_yield` L493, `yield_from_clean_price` L504-525, `_present_value_from_yield` L629
```
F=max(coupon_frequency,1); base=1+y/F (base<=0 -> error); t=YF(settlement,payment_date,day_count)
PV(y) = sum_{entitled} amount/base^(F*t) ; clean = PV(y)/face*100 - accrued
yield: bisection on [-0.999999*F, 10] for PV(y)=(clean+accrued)/100*face; stop |PV-target|<=tolerance; <=200 steps; no sign change -> error
```
Params: `tolerance=0.000001`; frequency in {0,1,2,4,12}; only `yield_compounding="periodic"`. Clean and yield both given: implied clean must match within max(tolerance, half the quote unit of clean's decimals) (`_price_consistency_tolerance` L698), else error.

### ANA-42 Duration, convexity, DV01, current yield
`fixed_income_analytics.py:_risk_measures` L602-626, `calculate_fixed_income_analytics` L210-312
```
P=sum PV_i, PV_i=amount_i/base^(F t_i) ; Macaulay=sum(t_i PV_i)/P ; Modified=Macaulay/base
Convexity = sum(t_i (t_i+1/F) PV_i)/P/base^2
DV01 per 100 = (PV(y-0.0001) - PV(y+0.0001))/2/face*100 ; pv01=dv01
dirty = clean+accrued ; current_yield = face*coupon_rate/(clean/100*face) (None if clean=0)
```
Status `available` with a curve, else `partial`. Warnings `negative_yield`, `explicit_stub_cashflow`. No OAS or option model.

### ANA-43 Yield to call, yield to worst
`fixed_income_analytics.py:_yield_to_call` L569-599, L236-238
Per call (settlement < call_date < maturity; sorted, unique): redemption = call.amount + accrued_at_call/100*face; flows = non-redemption flows paid by call_date + one `call_redemption`; maturity := call_date; yield solved from the same clean price ([ANA-41]). `yield_to_worst = min(YTM, all YTC)`; basis `maturity` or `call:<date>`.

### ANA-44 Discount-curve value, scenarios, observed discrepancy
`fixed_income_analytics.py:_curve_value` L647-681, `_interpolate` L684, `_validate_curve` L822-868
```
t=YF(settlement,payment,curve.day_count); r = linear zero rate between nodes (flat beyond ends) + shift_bps/10000
DF = exp(-r t) [continuous] | (1+r)^-t [annual] | 1/(1+r t) [simple]
curve_dirty = sum amount*DF/face*100 ; curve_model_value = curve_dirty - accrued
scenario(shift) = curve_value(shift) - accrued ; change = scenario - curve_model_value ; discrepancy = observed_clean - curve_model_value
```
Params: `scenario_shifts_bps` (-100,-50,50,100). Curve must be kind `zero`, `linear_zero`, decimal rates, day count ACT/365F|ACT/360|ACT/ACT-ISDA, >=2 increasing nodes, same currency, SHA-256 source, as_of <= retrieved_at <= decision_time <= input decision_time. Observed price: `per_100`, same currency, retrieved <= decision.

### ANA-45 Terms certification and differential validation
`fixed_income_analytics.py:valuation_input_from_terms` L315-390, `_validate_certified_schedules` L393, `validate_differential_reference` L528-566
Terms: conflict-free `fixed_rate|zero_coupon` bond known by decision; coupon = face*rate/frequency; one redemption = face; irregular period (|YF-1/F| > 0.02) needs `explicit_stub`. Differential: `local_golden`, `locally_reviewed`, SHA-256 fixture; per field `|actual-expected| <= tolerance` else `quarantined`, else `passed`.

### ANA-46 Fixed-income return decomposition (carry, roll, rate, spread)
`analysis/fixed_income_returns.py:calculate_fixed_income_return_decomposition` L93-259
```
H = settlement + horizon_days (90) ; H >= maturity -> unavailable "horizon_reaches_maturity"
D = dirty price at S ; revalue at H with the SAME ytm (constant yield), calls after H only
coupon_cash = sum amount/face*100 of entitled coupons with (ex_coupon_date or payment_date) <= H
carry = (coupon_cash + accrued_H - accrued_S)/D ; roll = (clean_H - clean_S)/D      # curve roll-down NOT modelled
V = D*face/100 ; typed curve: [ANA-48] on the H valuation: rate = full_reprice_pnl/V, spread = spread_pnl/V
no curve: rate = 0 if rate_shock_bps==0 else None ; spread likewise ; baseline = carry+roll+rate+spread (None if any None)
```
Params (`configs/fixed_income_returns_v1.yaml`, see [ANA-50]): horizon_days 90, rate_shock_bps 0, spread_shock_bps 0.

### ANA-47 Net return and uncalibrated distribution
`fixed_income_returns.py:calculate_fixed_income_return_decomposition` L208-259, `_default_return` L316, `uncalibrated_fixed_income_distribution` L262
```
default = -PD*max(0, D - recovery*100)/D (PD, recovery paired, in [0,1]) ; costs = -cost_bps/10000 (curve: -cost_bps/1e4*V_H/D, V_H = horizon curve_model_value)
local = carry+roll+rate+spread+default+costs ; local < -1 -> None
net_total_return = (1+local)*(1+fx_return) - 1        # FX compounds, never added
```
Status `available` (net) | `partial` (baseline) | `unavailable`; missing part -> `<rate|spread|default_recovery|fx|costs>_unavailable`. Distribution: `research_only` or `unavailable`; q05/q50/q95 and probabilities None.

### ANA-48 Bond scenario P&L (full reprice vs approximation)
`analysis/fixed_income_risk.py:calculate_fixed_income_risk` L125-262, `_reprice` L414, `_key_rate_approximation` L433
```
scale=position_face/100 ; node rate += (parallel_bps + key_shift)/10000 ; V=curve_model_value by [ANA-44]
full = (V_shift - V_base)*scale ; approx = curve_dirty*(-ModDur*dy + Conv*dy^2/2)*scale, dy=parallel_bps/1e4 ; discrepancy = approx - full
key-rate approx = sum of full reprices of the parallel move and of each single node, minus base, *scale
spread = (V(shock+spread_shock_bps) - V(shock))*scale ; credit = -rating_change_loss*scale
default = -PD*max(0, curve_dirty - recovery*100)*scale ; liquidity = -liquidity_cost_bps/1e4*V_base*scale
total_pnl = full+spread+credit+default+liquidity only if none unknown, else None ; coverage = (5 - n_unknown)/5
```
No typed curve -> `FixedIncomeRiskError`; kind `bond_etf` -> `unavailable` (`bond_etf_requires_lookthrough_risk`).

### ANA-49 Risk label, warnings, portfolio aggregation
`fixed_income_risk.py:calculate_fixed_income_risk` L228-262, `_warnings` L458, `aggregate_portfolio_scenarios` L265-308
Unsupplied component (spread, credit, default_recovery = PD*(1-recovery), liquidity) = `unavailable` -> status `partial`; rates = dv01*face/100 per bp. Warnings: `call_risk`, `reinvestment_risk`, `inflation_risk`, `fx_risk`, `quote_age_unknown`, `stale_quote` (> 900 s), `minimum_size_unknown`, `below_minimum_size`. `risk_label="low"` only if modified duration < 2, all components supplied and zero, no flag, no warning; else `review_required`. Portfolio: per scenario sum `known_component_total`; `total_pnl` only if no instrument misses it and nothing is unknown; coverage = (n-missing)/n; mixed currencies raise; issuer concentration = face by issuer.

### ANA-50 Fixed-income screener score and rank
`analysis/fixed_income_screener.py:build_fixed_income_screener` L201-415, `load_fixed_income_screener_config` L157
```
risk_penalty = modified_duration*risk_penalty_bps_per_duration_year/10000 ; score = (net or baseline) - risk_penalty
rankable = score and net not None and liquidity "available" and peer cohort "supported"
rank by (-score, instrument_id) from 1 ; top_n flag = rank <= top_n ; status available|unavailable|rejected ; recommendation research_only
```
Params (`configs/fixed_income_returns_v1.yaml`, exact key set): horizon_days 90, rate_shock_bps 0, spread_shock_bps 0, base_currency EUR, maximum_observation_age_days 30 (loaded, unused here), minimum_peer_support 5, top_n 10, bootstrap_samples 500, ranking_seed 157, risk_penalty_bps_per_duration_year 50, maturity_buckets_years and duration_buckets_years [2,5,10]. Forecast fields None ([ANA-47]).

### ANA-51 Peer ladder, midrank percentile, bootstrap stability
`fixed_income_screener.py:_peer_cohort` L418, `_robust_percentile` L499, `_bootstrap_peer_rank` L509-534, `_bucket` L543
Ladder, first level with >= `minimum_peer_support` scorable peers wins (empty key skips a level): `leaf` = security_type, issuer_sector, country, currency, seniority, rating, coupon_type, maturity_bucket, duration_bucket, liquidity_bucket; `without_liquidity`; `term_parent` = first 7 keys; `currency_type_parent` = security_type, currency, coupon_type. Bucket `le_<b>` (first boundary >= value) else `gt_<last>`.
```
percentile = (#peers<score + 0.5*#peers==score)/n_peers
seed_i = ranking_seed + int(sha256(id)[:8],16) ; 500 resamples of peer scores ; stability = share with 1+#draw>score <= max(1,min(top_n,n-1)) ; CI = 5th, 95th percentile of draw medians
```
No level: `peer_support_below_minimum`, no percentile.

### ANA-52 Fund analysis gating, terms, NAV window, lifecycle
`analysis/fund_analysis.py:analyze_fund` L374-659, `_term_at` L1019, `_lifecycle_risk` L933
Ordinary funds only. Terms resolve at decision time (`available_at <= decision`, latest `valid_from`; conflict -> `conflicted_<name>`): benchmark_id, ongoing_fee_bps, fees_reflected_in_nav, dealing_cutoff (HH:MM UTC), dealing_frequency, share_class_currency, currency_hedge, hedge_currency.
```
NAV rows: available_at <= decision ; last end date = decision date (minus 1 day if time-of-day > dealing_cutoff)
end_nav = latest eligible ; target_start = end - horizon_days ; start_nav = latest NAV with as_of <= target_start
gap (target_start - start.as_of) > maximum_nav_anchor_gap_days -> nav_anchor_gap_exceeded ; horizon < frequency minimum -> unsupported_horizon_for_dealing_frequency
status = unsupported | insufficient_evidence (any blocker, e.g. `missing_distribution_history` for a distributing class) | available
```
Params (`configs/fund_analysis_v1.yaml`, strict keys): horizon_days 1W 7, 1M 30, 3M 90, 6M 180, 1Y 365; frequency_minimum_horizon_days daily 1, weekly 7, biweekly 14, monthly 30, quarterly 90; maximum_nav_anchor_gap_days 7; reconciliation_tolerance 1e-6. Lifecycle: closure = CLOSED|LIQUIDATED event, merger = MERGED, manager/benchmark/fee change = term-change event; none = False only if `lifecycle_history_complete`, else None. Premium/discount, spread, intraday liquidity = NOT_APPLICABLE.

### ANA-53 Fund total return decomposition
`fund_analysis.py:_decomposition` L662-765, `_point_in_time_fx` L977
```
nav_change = NAV_end/NAV_start - 1 ; units = prod over ex-dates in (start,end] of (1 + amount_per_share/NAV_on_ex_date)
gross_local = units*NAV_end/NAV_start - 1 ; distribution_return = gross_local - nav_change
total_return = (1+gross_local)*(1+class_fee_return)*(1+fx_return) - 1 ; fx_return = rate_end/rate_start - 1 (cross nav->selected currency, [DAT-09], ingested_at <= decision)
residual = total - ((1+nav_change+distribution_return)(1+fee)(1+fx) - 1) ; |residual| > tolerance -> insufficient_evidence
```
Blockers: `missing_distribution_reinvestment_nav`, `missing_point_in_time_fx`, `reported_total_return_mismatch` (supplied figure differs by > tolerance). Fields None unless `available`.

### ANA-54 Fee stack and class-fee return
`fund_analysis.py:_fee_stack` L768-831, `_class_fee_return` L834-930
```
total_fee_bps = root ongoing_fee_bps + sum path_weight*link.weight*link.ongoing_fee_bps over underlying links (recursive; fund_of_funds, master_feeder)
links: known by decision, latest snapshot as_of <= end date, weights sum to 1 within 1e-6 (underlying_weight_tolerance)
class_fee_return = - sum over intervals (start, end, term validity changes, link dates) of interval_fee_bps/10000*days/365     # annual_fee_day_count
```
Only when `fees_reflected_in_nav=false` (true = 0). Cycle, duplicate, missing link fee or unexplained holding -> `fee_stack_incomplete` (total None).

### ANA-55 Fund return distribution (empirical quantiles)
`analysis/fund_forecasts.py:forecast_fund_return` L96-239, `_usable_baseline` L392, `_empirical_quantile` L480
Exact requested horizon. Baseline = earlier [ANA-53] results of the same class, horizon, currency with `decision_time < decision`, `end_nav_date <= decision date`, status `available`.
```
n < minimum_baseline_samples (30) -> unavailable "fund_baseline_insufficient_history"
q_L = x_lo + frac*(x_lo+1 - x_lo), sorted, pos=(n-1)*L, L in {0.05, 0.50, 0.95}
```
Other reasons: `fund_horizon_unsupported`, `fund_dealing_frequency_unknown`, `fund_horizon_below_dealing_frequency`.

### ANA-56 Fund split-conformal calibration, projection
`fund_forecasts.py:forecast_fund_return` L154-239, `_eligible_calibration_evidence` L422, `project_fund_recommendation` L242-352; [MOD-06] `models/calibration.py:conformal_quantile_adjustment` L35-83
```
cohort path = peer fallback_path + cohort_key + parent key ; evidence: same horizon+currency, score >= 0, matured_at < decision, known_at <= decision
per key in order: c = k-th smallest score, k=ceil((n+1)*0.90), needs n >= 20 and k <= n ; first key with c wins
q05' = q05 - c ; q50' = q50 ; q95' = q95 + c ; v' = v - c (v<q50) or v + c (v>q50)
loss_probability = share(v'<0) ; beat_benchmark_probability = share(v'>benchmark_return)
```
Params (`fund_analysis_v1.yaml forecast`): minimum_matured_calibration_samples 20, target_coverage 0.90. No c: `research_only`, probabilities None. Projection: any blocker (record blockers, `fund_fee_stack_missing`, `fund_benchmark_missing`, uncalibrated reasons) -> each risk-profile preset (`portfolio/risk_profiles.py`) `blocked`; no after-trade context -> `unavailable`; else `project_risk_profile`.

### ANA-57 Fund peer cohort and share-class collapse
`analysis/fund_peers.py:build_fund_peer_cohort` L122-248, `_fund_dimensions` L575, `_share_class_representatives` L739
Metric = fund `total_return`. Peer applicable if `available`, same horizon, same span, `|peer_end - target_end| <= window_end_tolerance_days` (5). Cohort and percentile: `analysis/peer_cohorts.py:construct_cohort` / `calculate_peer_metric`, min support `peers.minimum_support` 3. Fallback dimensions: vehicle, mandate, benchmark_objective, geography_sector, asset_class, currency_hedge, distribution_policy, duration, rating, fee_tier, dealing_class (duration, rating only for `fixed_income`); each needs confidence >= 0.75. `fee_tier_<i>`: first band with total_fee_bps <= (25, 50, 100, 200), else 5. One class per strategy (earliest launch, then share_class_id). Abstain: `insufficient_peer_support`, `target_not_known_at_decision`.

### ANA-58 Benchmark metrics (excess, tracking difference, tracking error)
`fund_peers.py:calculate_fund_benchmark_metrics` L251-369, `_tracking_metrics` L372-521
```
bench_window = I_end/I_start - 1 (benchmark total-return index at the fund NAV dates) ; excess_total_return = fund total_return - bench_window
periods = records tiling [start,end] with no gap ; n < tracking_minimum_periods (12) -> "too_few_periods"
annualise (1+x)^(365.2425/days) - 1 only if days >= 365 (else cumulative) ; tracking_difference = fund_ann - bench_ann
tracking_error = stdev(r_fund_i - r_bench_i) * sqrt(n/(days/365.2425))
```
`active` mandate -> `NOT_APPLICABLE`; unclassified -> unavailable. Series must match benchmark id, be known, share currency, positive index.

### ANA-59 Fund screener funnel
`analysis/fund_screener.py:build_fund_screener` L178-414, `parse_fund_screener_config` L128
Sealed [ANA-53]/[ANA-55]/[ANA-56]/[ANA-57] inputs; one horizon+currency; decision time = cutoff (else `FundScreenerError`). One class per strategy when `allow_multiple_classes=false`. A fund is scored only if none of these applies: `fund_analysis_blocked`, `fund_return_unavailable`, `fund_distribution_unavailable`, `fund_distribution_status_unsupported`, `fund_recommendation_projection_unavailable`, `fund_total_fee_unavailable`, `fund_peer_percentile_unavailable`, `fund_distribution_values_unavailable`, `fund_peer_rank_stability_unavailable`. `exclusion_funnel` = count per reason; snapshot `unavailable` if no row is `ranked`.

### ANA-60 Fund screener score and views
`fund_screener.py:_assign_scores` L521-603, `_build_views` L666, `_make_view` L688; `_robust_percentile` [ANA-51]
Per tier (`calibrated`, then `research_only`); percentiles are midrank within the tier.
```
s_return=pct(total_return) ; s_fee=1-pct(total_fee_bps) ; s_peer=peer_percentile
s_dist = mean of pct(q05), pct(q50), 1-pct(loss_probability), pct(beat_benchmark_probability)   # last two only in calibrated tier
score = sum(w_i s_i)/sum(w_i) over components with w_i>0 and a value
```
Params (`fund_analysis_v1.yaml screener`): top_n 10, allow_multiple_classes false, bootstrap_samples 500, ranking_seed 157, score_weights total_return 1, distribution 1, total_fee_bps 1, peer_percentile 1. Missing return, fee or peer percentile -> `fund_score_component_unavailable`. Views `total`, `sector`, `country`, `country_sector`: sort (calibrated first, -score, ids), first `top_n`.

### ANA-61 Look-through holdings selection and status
`analysis/look_through.py:calculate_look_through` L71-506, `_select_holdings` L559-667
Rows scoped to `instrument_id` and share class. Usable row: `as_of <= analysis_date`, `as_of <= known_at.date()`, `known_at (or available_at) <= decision_time`. Group (source_id, as_of); pick min (authority rank, -as_of, -known_at, source_id); tie on the first three -> unavailable; groups never mix. `normalise_holdings(stale_after_days=max_holdings_age_days 90)`.
Status: `invalid` (completeness invalid) | `stale` | `partial` (completeness != full, unresolved > 1e-9, P/E or ROIC covered < mapped, total < 100%) | `available`; `require_canonical_identity` with no `identity_map` or mapped 0 -> `unavailable`; total > 100% -> `overreported`.

### ANA-62 Weight buckets and reconciliation
`look_through.py:calculate_look_through` L213-418
```
reported = fsum(normalised weights) (never rescaled) ; cash, derivative, fund = fsum by exposure type ([FEA] overlap mapper)
mapped = security weight with a typed identity (strict mode: identity_map entry) ; unresolved = untyped rows + fund + unmapped + unknown type
delta = mapped+cash+derivative+unresolved - reported ; |delta| > 1e-9 -> residual added to unresolved
total_weight_status = over_100 (>1+1e-9) | under_100 (<1-1e-9) | within_tolerance
```
Funds are not expanded; derivative underlyings are not inferred.

### ANA-63 Issuer aggregation and concentration
`look_through.py:_concentration` L887-926, `_canonical_key` L1102
Listings merge into one issuer key: `identity_map` value, else issuer/company (casefold), else typed identity. w_i = issuer weight, M = mapped weight, R = reported total.
```
top_5_share = sum top-5 w_i ; top_10_share likewise ; *_covered = top/M
HHI = sum(w_i^2)/M^2 ; effective_number_of_holdings = 1/HHI ; coverage_fraction = M/max(1,R)
```
HHI, effective N and `*_covered` only if coverage_fraction >= `minimum_aggregate_coverage` (0.80), else `partial`; M<=0 -> unavailable.

### ANA-64 Exposure dimensions
`look_through.py:_exposures` L1005, `_exposure_coverage` L1031, `_normalized_exposures` L1084
Dimensions: issuer, sector, country, currency, listing, industry, domicile, economic_currency, factor, cap_bucket; values only from fields reported on the rows (an issuer needs all listings to agree). coverage = covered/M. `normalized[bucket] = weight/covered` only if covered/M and covered/max(1,R) are both >= 0.80, else empty.

### ANA-65 Constituent fundamentals roll-up
`look_through.py:_aggregate_fundamentals` L670-884, `_latest_metric_row` L1164
Facts count if `known_at <= decision`, `as_of <= analysis date`, `source_id` present; latest vintage wins; same-vintage conflict excluded; match by typed identity, else issuer key.
```
pe_ratio = covered_weight / sum(w_i/PE_i)       # weighted harmonic; PE=0 excluded; negative PE gives negative yield; yield sum <= 0 -> unavailable
roic, ebit_margin, revenue_growth, net_debt_to_ebitda, dividend_yield = sum(w_i x_i)/sum(w_i) over covered constituents
coverage = covered/M and covered/max(1,R) ; value withheld if either < 0.80
```
Missing values are never zero. Provider headline metrics stay separate.

### ANA-66 Net-return scenario with source withholding
`analysis/etf_tax_context.py:calculate_net_return_scenario` L194-305
```
tax_drag = source_eligible_dividend_return_rate * source_withholding_rate ; net_return = gross_return - tax_drag
```
Only if assumptions exist, `tax_enabled`, rate set, dividend and source-eligible dividend returns supplied, `known_at <= decision_time`; else net None with reason. Eligible > dividend raises. Residence tax always excluded. `calculate_core_quality_tax_bias` = 0.0. Defaults `configs/etf_tax_assumptions_v1.yaml`: tax_enabled false, source_withholding_rate 0.15 (inert legacy), hedge_enabled false, hedge_ratio null, known_at null.

### ANA-67 Currency context and tax panel
`etf_tax_context.py:build_currency_context` L118-183, `build_etf_tax_context_panel` L308-460
Primary economic currency = unique largest weight, only if weights total 1; `trading_currency_differs_from_economic = trading != primary`. Hedge ratio/target shown only if `hedge_enabled`; hedge economics always `unavailable`. The panel joins dated domicile, distribution policy, frequency and amount evidence (needs source, as_of, known_at <= decision_time) and calls [ANA-66] without return inputs, so its `source_withholding` is `unavailable`.

### ANA-68 Macro scenario context
`analysis/macro_regime_scenarios.py:build_macro_scenario_context` L142-180, `_build_row` L207, `_confidence` L397-416
Per user-authored link: evidence must match driver, series, country, currency, unit, have a finite value, SHA-256 source and `available_at <= decision`. Pick latest (effective, observation), then max revision; differing records in one authority -> `same_revision_conflict`; tie: official_public_file before local_user_import, then available_at. Link currency = portfolio currency; link horizon = requested.
```
confidence = 1.0 (official) | 0.85 (local import) ; age = days(decision - observation)
age>365: x0.55 ; 120<age<=365: x0.75 ; revision>0: x0.95 ; "assumed_time": x0.75 ; any limitation: x0.90
```
Status `available` (all rows) | `partial` | `unavailable`. Always `context_only`, `score_eligible=false`, `forecast_authority=false`; `context_hash` = SHA-256 of canonical JSON, checked by `verify_macro_scenario_context`.

### ANA-69 Analysis parity report
`analysis/parity_report.py:build_parity_report` L168-258, `_compare_core_surfaces` L275, `_compare_portfolio` L468, `_compare_proposal_order` L605, `_compare_values` L713
Compares supplied outputs; never recalculates. Lanes: `core_analysis` (detail, bulk, holdings: `snapshot_id` = SHA-256 of the canonical `OpportunityResult` payload; then detail vs bulk and holdings); `portfolio` (ledger totals and dates = performance_series = `csv_export` last row, exact); `proposal_order` (analysis, portfolio, policy snapshot ids match); `source_package` (source vs packaged snapshot hashes). Numeric match `|a-b| <= abs + rel*max(|a|,|b|)`, abs=rel=1e-9 (`configs/analysis_parity_v1.yaml`), only for fields `baseline_z, percentile, peer_percentile, domain_scores, confidence, coverage`; all else exact. `passed` = 4 lanes pass; failed lane or credential-like field -> `failed`; missing evidence -> `incomplete`.

### ANA-70 Candle features
`analysis/candles/features.py:prepare_adjusted_ohlcv` L15, `validate_ohlcv` L68, `calculate_candle_features` L120-160
Basis: all four `adjusted_*`; else `adjusted_close` scales raw OHLC by `adjusted_close/close` (same row); partial adjusted -> unavailable. Valid: finite prices > 0, volume >= 0, high >= low, open and close inside [low, high].
```
range=H-L ; body=|C-O| ; upper_wick=H-max(O,C) ; lower_wick=min(O,C)-L ; *_fraction = x/range (None if range=0)
```
`CANDLE_SCORE_CAP = 0.25`.

### ANA-71 Candle templates and capped contribution
`candles/templates.py:detect_candle_templates` L18-68, `score_candle_contribution` L71-122
```
gap_up: open > prev close ; gap_down: open < prev close ; thr = max(2*body, 0.5*range)
bullish_rejection: lower_wick >= thr and close >= open ; bearish_rejection: upper_wick >= thr and close <= open
weights +0.10 gap_up, -0.10 gap_down, +0.15 bullish, -0.15 bearish ; contribution = clip(sum, -0.25, 0.25)
```
Sum 0 -> unavailable `conflicting_pattern_evidence`. Always `action="none"`, `action_authority=false`.

### ANA-72 Next-bar candle backtest
`candles/backtest_safety.py:backtest_candle_templates` L16-186
Signal on bar t; entry only at the open of bar t+1 (bullish = long, bearish = short, both = `ambiguous_signal`, no fill).
```
stop = entry*(1 -/+ stop_pct), target = entry*(1 +/- target_pct) (long/short) ; defaults stop_pct 0.02 in (0,1), target_pct 0.04
bar opens through stop or target -> exit at that open ; stop and target inside one bar -> "ambiguous", no exit fill ; else exit at the level ; none -> open_no_exit
```
Needs >= 2 valid bars. `simulation_only`, `action=none`, `execution_allowed=false`.


## Decision architecture v1: domains, gates, opportunity ranks, rank validation, cutover (DEC)

Package `src/etf_cockpit/analysis/decision/`. Read-only research layer that runs beside the canonical score v3 ([SIG-01..40]); every result carries `execution_allowed=false` (contracts raise `ValueError` if true). Configs: `configs/decision_domains_v1.yaml` (`decision-domains-v1.0.0`, hash scheme `sha256-lf-v1`: SHA-256 of LF-normalised bytes), `decision_opportunity_v1.yaml` (`opportunity-v1.1.0`), `decision_cutover_v1.yaml` (`decision-cutover-v1.1.0`). `top_n_selection_v1.yaml` (loaded by `portfolio/top_n_selection.py`) and `rejection_registry.yaml` (`governance/static_checks.py`) are not read by this package. Statuses are explicit (`AVAILABLE`, `UNAVAILABLE`, `N/A`, `INSUFFICIENT_EVIDENCE`, `BLOCKED`); a missing input is never zero-filled and never re-weighted into a critical domain.

### DEC-01 Peer-relative metric z-score (weighted percentile, shrinkage)
`analysis/peer_cohorts.py:normalize_peer_metric` L408-546, `calculate_peer_metric` L549-685, `weighted_empirical_cdf` L688, `effective_sample_size` L700, `bootstrap_percentile_interval` L709.
```
shape transform t(x): higher_is_better x | lower_is_better x, final percentile reversed (1-p) | target_band(lo,hi) max(lo-x, x-hi, 0), reversed | threshold_or_plateau min(x, plateau) | gate/context_only -> N/A
m = median(peers), MAD = median|v-m|; if MAD>0: peers and target clipped to m +/- 3*MAD
p = (sum w[v<x] + 0.5*sum w[v==x]) / sum w            # mid-rank weighted CDF, ties fair
ESS = (sum w)^2 / sum w^2 ; p_parent = same winsorised mid-rank percentile of the target in the parent cohort (0.5 if none)
p_shrunk = (ESS*p + 5*p_parent)/(ESS+5)
z = NormalDist().inv_cdf( clip(p_shrunk, 0.01, 0.99) )   # z in [-2.326, 2.326]
```
Params: `shrinkage_strength=5.0`, `winsor_mad=3.0`, `parent_percentile=0.5` (default), 95% bootstrap interval of the shrunk percentile (`bootstrap_samples=400`, `seed=0`, 2.5/97.5%). `minimum_support=3` (arg of `build_instrument_assessment`): fewer usable peers -> `PEER_SUPPORT_BELOW_MINIMUM`.
Edge: target None/non-finite -> `TARGET_VALUE_INVALID`; no usable peer -> `PEER_VALUES_UNAVAILABLE`; band missing for target_band -> `PeerCohortError`.
Feeds: [DEC-02], [DEC-03].

### DEC-02 Metric scoring ladder (first matching rule wins)
`analysis/decision/domains.py:_score_metric` L348-462, `build_instrument_assessment` L183-345.
Per registry metric (shape `gate` -> [DEC-04]; `context_only` -> status only, no z): evidence missing -> `UNAVAILABLE MISSING_INPUT`; status N/A or reason NOT_APPLICABLE -> `N/A METRIC_INAPPLICABLE` (leaves the denominator); `known_at > decision` -> `KNOWN_AFTER_DECISION_TIME`; `effective_at > decision` -> `EFFECTIVE_AFTER_DECISION_TIME`; `freshness <= 0` -> `STALE_EVIDENCE`; evidence shape/scope/requirement differs from registry -> `REGISTRY_CONTRACT_MISMATCH`; raw None or status UNAVAILABLE/MISSING/BLOCKED/ERROR -> `UNAVAILABLE`; registry or evidence `rank_authority` false -> `RANK_AUTHORITY_NOT_GRANTED`; else cohort = `construct_cohort` over peers whose `effective_at <=` the metric `effective_at`, scope = metric `comparison_scope`, then [DEC-01]; `PeerCohortError` -> `PEER_COHORT_UNAVAILABLE`.
Output `InstrumentDecisionAssessment`: domain slots, drivers, `source_vintage_hash` (SHA-256 of canonical JSON of metric vintages known by decision time), `comparison_universe_hash` (cohort hashes + domain references). `ScoredMetric` factors authority/freshness/reliability/coverage/uncertainty are finite in [0,1].

### DEC-03 Domain score from subfamilies (equal-weight baseline)
`analysis/decision/domains.py:_aggregate_domains` L465-625, `_confidence` L628, `_weighted_mean` L737.
```
per domain D over metrics not gate/context_only; applicable = not N/A; available = has z
coverage_D = sum w_m(available) / sum w_m(applicable)
subfamily f: z_f = sum w_m z_m / sum w_m (available only); a CRITICAL applicable metric unavailable -> f INSUFFICIENT_EVIDENCE (no z)
any f INSUFFICIENT_EVIDENCE -> D INSUFFICIENT_EVIDENCE `CRITICAL_INPUT_UNAVAILABLE`
z_D = sum sw_f z_f / sum sw_f           # sw_f = subfamily_weight, one value per (domain, subfamily)
displayed_D = 100 * weighted_empirical_cdf(reference z_D of other instruments known+effective <= decision, equal weights, z_D)
confidence = coverage * mean(authority*freshness*reliability of the metrics used)
```
Params: every registry metric `weight=1.0`, `subfamily_weight=1.0`. No applicable inputs -> `N/A NO_APPLICABLE_INPUTS`; no z -> `UNAVAILABLE RANK_EVIDENCE_UNAVAILABLE`; no reference z -> status `UNAVAILABLE CROSS_SECTIONAL_REFERENCE_UNAVAILABLE` with z kept, displayed None.
Feeds: [DEC-08], [DEC-11], [DEC-14].

### DEC-04 Generic registry and gate metric
`analysis/decision/domains.py:_gate_result` L641-688; registry `decision_domains_v1.yaml metrics`.
Registry (all `weight=1.0`, `subfamily_weight=1.0`, `rank_authority=true`, scope INDUSTRY): business_quality = profitability {gross_margin, operating_margin, net_margin; CONDITIONAL}, cash_quality {cash_conversion, accrual_ratio (lower); OPTIONAL}, earnings_quality {exceptional_item_dependence, margin_stability; lower; OPTIONAL}; capital_efficiency/returns {roic CRITICAL, roa, roe CONDITIONAL}; valuation/valuation_ratios {ev_to_sales, ev_to_ebitda, price_to_earnings, price_to_book lower; dividend_yield higher; CONDITIONAL}; others higher_is_better. Gate metric `economic_profit_spread` (capital_efficiency/returns, scope UNIVERSE, CRITICAL, `gate_operator=gt`, `gate_threshold=0.0`): `passed = raw > 0`.
Gate ladder: missing -> UNAVAILABLE; N/A -> N/A; future known/effective -> UNAVAILABLE `FUTURE_EVIDENCE_EXCLUDED`; status BLOCKED/ERROR/MISSING -> BLOCKED passed=False; `freshness<=0` -> BLOCKED `STALE_EVIDENCE`; else compare (gt/gte/lt/lte/eq) -> `GATE_PASSED`/`GATE_FAILED`. Gates never enter domain z.

### DEC-05 Critical-evidence gates (asset class, freshness, buy-label block)
`analysis/decision/gates.py:evaluate_critical_gates` L212-247, `_evidence_state` L195, `critical_asset_class` L138; policy `decision_domains_v1.yaml critical_evidence` (`critical-evidence-v1.0.0`).
Asset class: stock/equity/certificate-like -> STOCK; stock with business model bank -> BANK_STOCK; equity certificate or bank/sparebank model -> BANK; etf -> ETF; else unmapped -> single failed gate `asset_class` `ASSET_CLASS_UNMAPPED` (fail closed).
Gate passes if ANY listed evidence id is `fresh`: dated evidence needs `0 <= decision - as_of <= max_age_days*86400 s` (UTC instants); after decision or unparseable = `invalid`; older = `stale`; static gates (`max_age_days=null`) fresh when undated or dated <= decision.
| class | gate (group): evidence_any_of, max_age_days |
|---|---|
| STOCK | solvency_liquidity (attractiveness): net_debt_to_ebitda, debt_to_equity, interest_coverage, solvency, 456; owner_claim (attractiveness): shares_outstanding, market_cap, owner_claim, 456 |
| BANK | capital (attractiveness): cet1_ratio, total_capital_ratio, 456; owner_claim: eierbrok, equity_certificates, 456; inapplicable_inputs net_debt_to_ebitda, fcf_conversion, ebit_ev_yield |
| BANK_STOCK | capital as BANK; owner_claim as STOCK; same inapplicable_inputs |
| ETF | identity: identity, null; cost (risk_implementation): liquidity_cost, kid_cost, ter, null; exposure (attractiveness): etf_exposure, 456, `blocking_when_missing=false` (owner decision D2: never-collected exposure passes with reason `EVIDENCE_NOT_AVAILABLE_NON_BLOCKING`; stale/invalid still fail) |
Failed reasons: `CRITICAL_EVIDENCE_STALE|INVALID|MISSING`. `blocks_buy_label` = any gate failed; `is_buy_label` = label in `buy_labels` {strong_evidence_candidate, positive_evidence_candidate}; `failed_gate_groups` lists the score groups made `insufficient_evidence`. Sparebank `owner_claim_gate`: PASS only if `0 < eierbrok <= 1` (reconstructed else reported) and `claim_status == resolved`, else `OWNER_CLAIM_NOT_CONFIRMED`.

### DEC-06 Score gate and input completeness
`gates.py:evaluate_score_gate` L267-294, `input_completeness` L342-372.
Unavailable reason order: any failed gate with reason STALE/INVALID/UNMAPPED -> `critical_domain_insufficient`; else `coverage` non-finite or `< minimum_coverage` (0.50) -> `insufficient_coverage`; else `eligible_components` given but all in `price_only_components` {momentum, trend, relative_strength, risk} -> `insufficient_coverage`. `blocks_buy_label = unavailable or any failed gate`. Missing (not stale) evidence keeps the group-level `insufficient_evidence` handling.
`input_completeness`: exempt only inputs in the class `inapplicable_inputs`; `coverage = used/applicable`; `required = min(quality_minimum_inputs 4 (configured 6), applicable)`; status `unavailable` (none used) / `partial` (< required) / `complete`.

### DEC-07 Score authority flags
`gates.py:score_authority_flags` L375-406; contract `contracts.py:ScoreAuthorityFlags` L146.
`gates_pass = gates non-empty and all pass`; `score_rankable = score_present and gates_pass and quality in {None, complete, partial}`; `financial_safety_verified = gates_pass and quality == complete`; `forecast_calibrated`, `benchmark_eligible` = caller flags (default False). `research_decision_status`: `insufficient_evidence` (no score, a gate failed, or quality unavailable) / `partial` (quality partial) / `eligible`. A high score never implies safety, calibration or benchmark standing.

### DEC-08 Opportunity baseline, cross-sectional percentile, rank and label
`analysis/decision/opportunity.py:build_opportunity_results` L177-361, `_candidate_state` L777, `_baseline` L891, `_percentiles` L1154, `_ranks` L1168, `_opportunity_label` L1142, `_drivers` L959.
```
stock: baseline_z = 0.5*underwriting_z + 0.5*valuation_z (both required)
ETF:   baseline_z = 0.5*vehicle_z + 0.5*exposure_z (fallback opportunity slots "Vehicle Rank" / "Exposure Opportunity Rank")
percentile_i = 100*(#{z_j < z_i} + 0.5*#{z_j == z_i}) / N      # N = rankable candidates (universe) or same peer_id (peer)
rank_i = 1 + #{z_j > z_i}                                        # competition rank, 1 = best
label: pct >= 90 High Opportunity | >= 75 Attractive | >= 40 Fair/Mixed | >= 25 Low | else Unattractive
timing: momentum-ranker pct >= 75 Supportive | <= 25 Adverse | else Neutral | none Insufficient
```
Params (`decision_opportunity_v1.yaml`): `minimum_universe_support=3`, `minimum_peer_support=3` (no widening, no reweighting), `labels.{high 90.0, attractive 75.0, fair_mixed 40.0, low 25.0}` (must descend strictly), `timing.{supportive 75.0, adverse 25.0}`, `minimum_exposure_peer_sector_share=0.35` (ETF peer id, [DEC-22]).
Status overrides: eligibility BLOCKED/INELIGIBLE or gate BLOCKED/`passed=False` -> `Blocked` (blocks the action; the descriptive rank still counts); critical domain INSUFFICIENT/UNAVAILABLE/BLOCKED -> `Insufficient Evidence CRITICAL_DOMAIN_INSUFFICIENT` and not rankable; baseline missing -> `STOCK_QV_BASELINE_INPUT_UNAVAILABLE` or `ETF_VEHICLE_OR_EXPOSURE_BASELINE_UNAVAILABLE`; no AVAILABLE domain -> `DOMAIN_EVIDENCE_UNAVAILABLE`; N < 3 -> `UNIVERSE_SUPPORT_BELOW_MINIMUM`. Drivers: top 3 AVAILABLE with z>0 and top 3 with z<0. Confidence = mean confidence of AVAILABLE domains, coverage = mean domain coverage.
Feeds: [DEC-09], [DEC-10], [DEC-22].

### DEC-09 Benchmark rankers (v3, Q, V, M, R, QV, QVM, five_factor)
`opportunity.py:_benchmark_scores` L1028, `_factor_scales` L982, `_standardized` L1009, `_canonical_factor` L1112.
```
Q = underwriting_z (stock) | vehicle_z | slot "vehicle" score ;  V = valuation_z (ETF fallback: exposure z)
M, R = v3 components `momentum`, `risk` ; G = v3 `growth` (stocks only) ; v3 = canonical_score.legacy_composite_raw   [SIG-01..40]
X_z = (X - mean)/std over rankable cohort (population std; std 0 -> 0.0; < max(2, 3) finite values -> unavailable), X in {M, R, G}
QV = (Q+V)/2 ; QVM = (Q+V+M_z)/3 ; five_factor = (V+G_z+Q+M_z+R_z)/5 (all five required)
```
Each ranker gets the mid-rank percentile of [DEC-08] when >= `minimum_universe_support` (3) candidates have a finite score, else `BENCHMARK_UNIVERSE_SUPPORT_BELOW_MINIMUM`; missing inputs give `UNAVAILABLE_INPUTS:<ids>`. Comparison rankers only (QV, QVM, v3 are the same names replayed in [DEC-16]); they do not change the label.

### DEC-10 Absolute merit decision state (net excess vs VWCE)
`opportunity.py:_absolute_opportunity_decision` L399-721, `_absolute_state_for_excess` L750, `_valid_source_record` L724, `_horizon_years` L764; held mapping `portfolio/proposal_policy.py:map_opportunity_decision_state` L441.
```
cand_net = (1+forecast_return)*(1+fx_return) - 1 - candidate_acquisition_cost - uncertainty_margin
bench_net = benchmark_total_return - benchmark_acquisition_cost ; net_excess = cand_net - bench_net
net_excess <= 0 AVOID_REDUCE | <= hurdle POSITIVE_BUT_INSUFFICIENT_MARGIN | > hurdle CANDIDATE_BUY
```
Params (`absolute_merit`): `uncertainty_hurdle=0.02`, `hysteresis_band=0.002` (< hurdle), `maximum_evidence_age_days=5`, `uncertainty_margin_quantile=0.8`, benchmark `benchmark:ftse-all-world` instrument `VWCE`, `base_currency=EUR`, horizons tactical {20_sessions, 60_sessions}, valuation {1_year, 2_years, 3_years} (`sessions/252` years).
Gate chain (a failure returns `SOURCE_UNAVAILABLE` unless noted): gate_reason -> `ECONOMIC_RISK_VETO:<reason>`; label status set -> `RELATIVE_EVIDENCE_INSUFFICIENT`; VWCE anchor verified (id, version, digest, source hash, EUR), return > -1, unit `decimal_fraction`, horizon supported and inside anchor bounds; forecast available, same horizon, `forecast_calibrated` and `calibration_status=calibrated`, return > -1, margin in [0,1) -> else `RETURN_NOT_CALIBRATED`; cost model available, EUR, same horizon, both costs in [0,1); FX record unless the forecast currency is EUR (`fx_return=0.0`), FX return > -1. Every source record needs `execution_allowed=false`, 64-hex `source_hash`, `effective_at`/`known_at` <= decision, age <= 5 days.
Hysteresis with a verified previous decision (same instrument, horizon, `config_hash`): prior CANDIDATE_BUY stays if `net_excess >= max(0.02-0.002, 0)`; prior POSITIVE_BUT_INSUFFICIENT_MARGIN stays if `0 < net_excess <= 0.022`; prior HOLD_NO_TRADE stays if held and `|net_excess-0.02| <= 0.002`. Held position: `ret = mark_price/cost_basis - 1 - friction`; if `|net_excess - hurdle| <= max(hysteresis, friction)` and `ret <= hurdle` and state in {CANDIDATE_BUY, POSITIVE_BUT_INSUFFICIENT_MARGIN, HOLD_NO_TRADE} -> `HOLD_NO_TRADE`. CANDIDATE_BUY/HOLD without position evidence -> `PORTFOLIO_POSITION_STATUS_UNAVAILABLE`.
`uncertainty_margin_quantile` is consumed by `application/absolute_merit.py` (builds `uncertainty_margin`), not here. Feeds: shadow artefact [DEC-22].

### DEC-11 ETF decision composition (vehicle quality + equity exposure)
`analysis/decision/etf.py:compose_etf_decision` L57-317, `_load_etf_registries` L320, `_rank_slot` L1111, `_look_through_usable` L1156, `_is_equity_etf` L1133; registry `decision_domains_v1.yaml etf_decision_graph` (`decision-etf-v1.0.0`).
Two registries scored independently by [DEC-02..03] (`minimum_support=3`, scope `ETF_EXPOSURE_PEERS`, all weights 1.0):
- vehicle: tracking {tracking_difference_abs, tracking_error}; cost_implementation {ter (fund_cost_realised_drag), estimated_trading_cost, premium_discount_abs, spread_proxy_bps, spread_p95_bps, premium_discount_stability, order_to_daily_turnover}; diversification {look_through_hhi, look_through_top_10_share (issuer_concentration), unresolved_exposure_weight (look_through_completeness)}; structural_risk {closure_risk_score, unsecured_counterparty_exposure, collateral_concentration_stress, tax_drag, currency_mismatch}. All `lower_is_better`; CONDITIONAL: tracking x2, ter, estimated_trading_cost, look_through_hhi, unresolved_exposure_weight; rest OPTIONAL; none CRITICAL.
- exposure (equity ETF with usable look-through only): look_through_pe_ratio (exposure_valuation, lower), look_through_roic (exposure_quality, higher), expected_etf_return (exposure_expected_return, higher, OPTIONAL).
`Vehicle Rank = mean(z_D)` over vehicle domains with a z; `Exposure Opportunity Rank = mean(z_D)` over exposure domains (reason `MEAN_DOMAIN_Z_SCORE`); none -> `UNAVAILABLE NO_RANKABLE_DOMAIN_EVIDENCE`. Exposure unavailable reasons: non-equity ETF `EXPOSURE_ADAPTER_NOT_IMPLEMENTED`; look-through missing/stale/status not available|partial/holdings date or decision_time after decision `LOOK_THROUGH_UNAVAILABLE`; no peers `EXPOSURE_PEER_COHORT_UNAVAILABLE`. Vehicle and exposure z are the two equal halves of the ETF baseline [DEC-08] (`0.5*vehicle + 0.5*exposure`).
Strict peers (`strict_exposure_peers=True`): peers must carry the target's `ETF_EXPOSURE_PEERS` group id; a metric whose strict cohort has < 3 peers is dropped, not scored. Output: `opportunity_slots=(Vehicle Rank, Exposure Opportunity Rank)`, drivers plus `expected_etf_return_method`, vintage and universe hashes = SHA-256 of the `(vehicle, exposure)` hash pair.

### DEC-12 ETF evidence builders (units, freshness, authority)
`etf.py:_add_tracking_metrics` L453, `_fee_evidence` L521, `_add_fee_metric` L563, `_add_liquidity_metrics` L598, `_add_look_through_vehicle_metrics` L701, `_add_currency_metric` L746, `_exposure_scored_metrics` L394, `_metric` L1074.
`tracking_difference_abs = |TD|` (compounded TD, `data.etf_economics`), `tracking_error = TE`; need status available and `matched_end` age <= 10 days; authority 0.85, reliability 1.0, coverage 1.0 only if `coverage_ratio==1.0` and `matched_rows == horizon_days+1`, else 0.35 / 0.0. `ter`: share-class fee (ambiguous classes with differing TER -> unavailable), age <= 400 days. Liquidity: `estimated_trading_cost = estimated_cost_bps/10000`, `premium_discount_abs = |bps|`; a stale quote drops spread/cost/premium. Look-through metrics need `mapped_weight > 0` and effective <= known <= decision. `currency_mismatch` vs base `EUR`: hedged to EUR 0.0, hedged to another currency 1.0, unhedged `max(0, 1 - EUR economic weight)`. `_metric` defaults: authority 0.35, reliability 0.35, coverage 1.0, `freshness=1.0`, `uncertainty = 1 - authority`; words high/medium/low = 0.85/0.65/0.35. Missing evidence is omitted (`MISSING_INPUT`), never zero.

### DEC-13 Expected ETF return (exposure metric `expected_etf_return`)
`etf.py:_expected_return_record` L845-925, `_tracking_record` L928, `_ter_record` L954, `_trading_cost_record` L982, `_validated_record` L1018.
```
tracking path (history reliable, TD <= 10 days old, index horizon_days == economics horizon_days):
  E = index_return + TD - trading_cost                       method INDEX_PLUS_TD_MINUS_TRADING_COSTS
fallback (TER <= 400 days old, structural_drag record, index horizon_days > 0):
  E = index_return - (TER + structural_drag) * horizon_days/252 - trading_cost
                                                             method INDEX_MINUS_TER_MINUS_STRUCTURAL_DRAG_MINUS_TRADING_COSTS
```
All components must be `decimal_fraction`, finite, with `effective_at`/`known_at` <= decision and a non-empty source; any missing component -> no metric (no zero-fill). Record authority/reliability = min over components (default 0.35), coverage = min (default 1.0).

### DEC-14 Stock underwriting z and valuation z
`analysis/decision/stock.py:compose_stock_decision` L218-496, `_weighted_domain_z` L524-551, `_valuation_scored_metrics` L499, `load_stock_decision_map` L84; config `decision_domains_v1.yaml stock_decision` (`stock-decision-v1.0.0`, `rank_authority=true`, `execution_allowed=false`).
```
six underwriting domains d, each weight 1.0, scored by [DEC-02..03] (minimum_support=3):
  profitability_economic_returns {economic_profit_spread, gross_margin} | earnings_cash_quality {accrual_ratio (lower), cash_conversion}
  financial_resilience {interest_coverage, debt_to_equity (lower)} | growth_reinvestment_quality {incremental_roic, reinvestment_rate}
  capital_allocation_shareholder_treatment {shareholder_yield, diluted_share_count_change (lower), buybacks_vs_sbc_issuance}
  durability {capital_return_persistence, margin_stability (lower), recurring_revenue_share, customer_concentration (lower), supplier_concentration (lower)}
underwriting_z = sum_d w_d z_d / sum_d w_d   over AVAILABLE domains only (weights renormalised); None if none available
valuation_z = z of domain `valuation` {ev_to_sales, ev_to_ebitda, price_to_earnings, price_to_book (lower), dividend_yield (higher)} when AVAILABLE
```
All metrics CONDITIONAL, scope INDUSTRY (BUSINESS_MODEL for recurring_revenue_share and the two concentrations). `critical_domains = {domains with a CRITICAL metric} + valuation`; the shipped stock map has none, so only `valuation`, which is not an underwriting domain (it never voids underwriting_z; [DEC-08] marks the candidate `Insufficient Evidence` if valuation is not AVAILABLE). Stock baseline [DEC-08] = `0.5*underwriting_z + 0.5*valuation_z`.

### DEC-15 Stock routes and evidence acceptance
`stock.py:compose_stock_decision` L241-443, `_make_scored_metric` L802-858, `_valuation_components` L981, `_score_bearing_components` L1013, `_tactical_components` L1080, `_verified_cyclical_projection` L680.
Route order: Norwegian equity certificate (`route_sparebank_ec`) -> native SPBK result only (no generic ranking; missing/invalid -> unavailable); EC-like but unconfirmed -> `EC_CLASSIFICATION_UNCONFIRMED`; financial institution -> financial adapter (`financial:<domain>:<metric>`, scope BUSINESS_MODEL; `solvency_capital_ratio` plateau without band -> `VERSIONED_PLATEAU_THRESHOLD_UNAVAILABLE`; producer direction != registry shape -> `REGISTRY_CONTRACT_MISMATCH`); cyclical business model -> cyclical adapter (projection must match digest, instrument, model, decision time, classification token, `execution_allowed=false`; `normalised_margin` and `cycle_adjusted_ev_to_earnings` must be available); else `generic_stock`.
Metric accepted only if: value finite; status not in {missing, unavailable, quarantined, not_applicable, n/a, na}; `source_timing_status` (if present) `available`; every provenance row has source_id, effective_at, known_at (timestamps = max over rows). `authority = reliability = confidence` (number, or high/medium/low = 0.85/0.65/0.35, default 0.35), `freshness=coverage=1.0`, `uncertainty=1-confidence`.
Kept apart from the underwriting z: valuation components (relative_metrics, dcf, residual_income, driver_dcf, reverse_dcf, normalized_mid_cycle, model_disagreement, margin_of_safety; score-bearing only if the producer marks `score_eligible`; none -> `INSUFFICIENT_EVIDENCE`), expectations (agreement, magnitude, surprise, dispersion, guidance), tactical price family {momentum, trend, relative_strength} as one vote, `earnings_momentum`, `model_evidence`.

### DEC-16 Point-in-time rank replay (ranks frozen before outcomes)
`analysis/decision/rank_validation.py:replay_rank_panel` L431-662, `active_members` L400, `_window_sessions` L1649, `_forward_return_with_revisions` L1659; policy `decision_cutover_v1.yaml` (`decision-cutover-v1.1.0`).
```
members(t) = complete membership snapshot of day t, known_at <= t, valid_from <= day < valid_to (half-open; a day of `licensed_intervals` rows under reconstructed PIT may replace the completeness flag); < minimum_universe_support (20) -> date insufficient; no fallback to today's universe
score_f = fsum(w_f * feature_score_f) using the latest evidence row known by t (columns quality_score, value_score, momentum_score, ...)
  QV {quality .5, value .5} | QVM {1/3, 1/3, 1/3 quality/value/momentum} | balanced_challenger {.4, .4, .2} | v3 = column v3_score (score-engine-v3, [SIG-01..40])
rank = descending rank(method=min) per ranker and date;  any non-finite required feature -> `point_in_time_rank_inputs_incomplete`
entry = close of the execution_delay_sessions (1)-th session after t; exit = entry + holding_period_sessions (21) sessions
gross = adj_close_exit / adj_close_entry - 1 (FX-multiplied to EUR when supplied) ; net = max(-1, gross - round_trip_cost_bps/10000)
```
Edge: a holiday without an own close uses the nearest own close within 4 days (`available_session_shifted`); a delisting inside the window counts only as a reported total loss -1, else unavailable; costs = point-in-time `execution-cost-v1` round-trip bps; a date is complete only when every row has finite net, benchmark and cash returns (same window), else `forward_outcome_cost_or_comparator_incomplete`. Report status `complete` or `insufficient_evidence` with `pit_availability.coverage_fraction`.

### DEC-17 Rank metrics per ranker (IC, top-N net, t, neutrality)
`rank_validation.py:_rank_metrics` L1311-1461, `_turnover_net_mean` L1281, `_neutral_metrics` L1464, `_overlap_stride` L2237, `_turnover` L2261; t and CI from `validation.inference:mean_inference`.
```
per decision date (>= 20 scored rows): order by score desc, instrument_id asc; top = first top_n (5), bottom = last bottom_n (5)
top_net = mean(net_return of top)  (None if any missing)
turnover cost basis (default): top_net = mean(gross) - sum_i |w_now_i - w_prev_i| * round_trip_i / 2   (equal weights 1/n; first decision pays full round trip; per_decision basis: every name pays the full round trip)
rank_ic = Spearman(score, net_return) over rows with an outcome ; top_minus_bottom = top_net - bottom_net (research only, not investable)
series: mean IC, t = AR(1)-adjusted t on non-overlapping decisions, stride = 1 + max count of later label windows starting before a window ends
rank_ic_mde = smallest mean IC detectable at 80% power with critical t = 3.0 ; one-sided 95% CI ; net_return_mean = mean(top_net) ; excess_vs_benchmark/cash = mean(top_net - comparator)
```
Also decile/quintile monotonic fraction, `turnover_mean = 0.5*sum|w_t - w_{t-1}|` (top 5), sector/size-neutral IC and spread (score minus group mean; groups >= `minimum_group_support` 3), Q/V/M factor variance share (`portfolio.factor_risk`). Duplicate instrument rows make a date unavailable. `available` needs >= 2 IC values and a top return.

### DEC-18 Walk-forward development, terminal holdout, challenger selection
`rank_validation.py:evaluate_rank_validation` L665-821, `_select_from_development` L842, `fixed_terminal_holdout` L2731, `run_stored_rank_validation` L2747.
Holdout = last `ceil(0.25*n)` of the requested decision times, fixed before any replay (a holdout date without replay evidence makes the report insufficient; the boundary never moves). Development dates must have their forward window end before the first holdout date; folds = expanding walk-forward (`features.forecast_lab:build_walk_forward_splits`, `minimum_train_dates=3`, `test_dates=1`); development metrics use test-fold dates only. Challenger = the ranker outside {QV, QVM, v3} with available metrics, development `net_return_mean` > both QV and QVM, largest mean (ties by name); none if QV/QVM unavailable. Holdout metrics are computed for released rankers only (default QV, QVM, v3 + the selection), others stay sealed. Status `available` needs complete evidence (sector/size neutral and factor attribution available, replay complete, PIT coverage 1.0) and >= `minimum_decision_dates` (12) development and holdout dates; complete but fewer dates = `underpowered` (reports MDE); else `insufficient_evidence`. `validation_id = "rankval_" + sha256(canonical{config hashes, holdout/development times, rankers, row count, rows sha256, release})[:20]`.

### DEC-19 Promotion decision (frozen holdout gate)
`rank_validation.py:promotion_decision` L870-971, `_paired_lower` L859, `_stable_periods` L1589, `_valid_promotion_record` L2022.
```
default: selected v3, status insufficient_evidence
if report.status == available and QV, v3 holdout metrics available:
  L = lower one-sided 95% bound of mean(top_net_QV - top_net_v3) per holdout decision ; L None or <= 0 -> stay_on_v3 ; else selected QV, status baseline_champion
  challenger (must equal the development selection) -> promoted only if ALL hold on the holdout:
    net_return_mean > QV and > QVM ; max(rank_ic_t, top_minus_bottom_t) >= significance_t (3.0)
    stable subperiods >= minimum_stable_subperiods (3 of subperiod_count 3 chronological blocks; stable = mean top_net > QV and > QVM and mean top_minus_bottom > 0)
    paired lower 95% bound vs QV and vs QVM both > 0
rank_authority = status in {promoted, baseline_champion} and PIT coverage == 1.0 and incremental_ic = IC_selected - IC_QV is finite
record_id = "rankpromo_" + sha256(canonical record)[:20]   (schema_version 2, claim `incremental_top_portfolio_net_return_against_named_rankers`, execution_allowed=false)
```
A rationale is required. `metric_rank_authority_record` grants a metric rank authority only from a record that passes `_valid_promotion_record` (schema 2, hash matches, status promoted/baseline_champion, PIT complete, finite incremental IC, rank_authority true).

### DEC-20 Cutover resolve, consumer routing, champion monitoring
`rank_validation.py:resolve_rank_cutover` L1015, `route_consumer_rank` L1056, `route_ranked_frame` L1101, `monitor_champion_rank` L1141; config `decision_domains_v1.yaml rank_cutover: {enabled: false, promotion_record: null}`.
Resolve order (v3 stays the rank unless every step passes): config unreadable -> `cutover_config_unavailable`; flag not bool -> `cutover_flag_invalid`; disabled -> `cutover_configured_off` (shipped default); valid `stay_on_v3` record -> `recorded_stay_on_v3:<reason>`; record missing/invalid -> `promotion_record_missing_or_invalid`; selected rank v3 or `rank_authority` not true -> `promotion_record_keeps_v3_default`; else active `promoted_rank_active`. Consumers {screener, score_history, instrument_detail}; a routed row carries the active score and `v3_replay_score`; active ranker without a score -> `promoted_rank_score_unavailable_v3_comparator_retained`. `route_ranked_frame` reads `rank_score__<ranker>` columns, writes `decision_ranker`, `decision_rank_score`, `v3_replay_score`, and replaces `score` where the decision score exists.
Monitoring: drift [MOD-16] (`minimum_observations=4`, `alert_threshold=1.0`) and net comparison vs a deterministic baseline [MOD-17]; `review_required` if drift status `warning` or excess net mean < 0 (`retirement_requires_reviewer`); nothing retires or changes the champion automatically.

### DEC-21 Stored-data research evidence (price-only rankers)
`rank_validation.py:price_momentum_risk_evidence` L2482-2611, `research_policy` L2680, `composite_percentile` L1213, `value_dependence` L1231, `value_challengers` L1262.
`momentum_raw = fsum(w_h * momentum_h)` over horizons (20, 60, 120, 180) sessions with w = (0.15, 0.35, 0.35, 0.15) ([FEA-01..18] `features.momentum`); `volatility_raw` = 60-session realised volatility; `momentum_score = pct_rank_avg(momentum_raw)`, `risk_score = 1 - pct_rank_avg(volatility_raw) + 1/N`, ranked within the cut-off population. Needs 181 closes and a last close <= 7 days old, else an unscored row with a reason (kernel `etf_kernels.momentum_risk_at_cutoffs`). Without PIT fundamentals only `momentum`, `low_risk`, `momentum_low_risk` (0.5/0.5) run. `composite_percentile`: mean percentile within group, a missing rank counts 0.5, withheld below `ceil(2/3 * columns)` ranks. `value_dependence`: `n_eff = k^2 / sum(R_ij^2)` of the mean Spearman matrix of the five value inputs (earnings_yield, fcf_yield, ebit_ev_yield, pe_history_percentile, pe_vs_peers_discount). `value_challengers`: mean of 5; mean(mean of 3 P/E sub-scores, fcf_yield, ebit_ev_yield); mean of 3 yields.

### DEC-22 Decision shadow run and persisted artefact
`analysis/decision/shadow_run.py:run_decision_shadow` L68-177, `_compose_universe` L194-339, `_exposure_peer_id` L577, `_observations` L544, `_config_hashes` L621.
Runs beside the v3 signal log; no source is synthesised. Universe built only when the decision date == today (UTC), else failure `UNIVERSE_MEMBERSHIP_UNKNOWN_AT_CUTOFF`. Per enabled instrument: classification context at the decision time; stocks -> [DEC-14] (peer id `sector:<sector>`), ETFs -> [DEC-11] (peer id `sector:<dominant look-through sector>` only if its weight >= `minimum_exposure_peer_sector_share` 0.35, else `unavailable`). Peer observations = AVAILABLE metrics with `effective_at`/`known_at` <= decision, `weight=1.0`, `minimum_support = minimum_peer_support` (3). Optional absolute-merit evidence sets `forecast_calibrated` ([DEC-10]). Then [DEC-08] over all candidates. Exceptions become `failures` (`COMPOSER_INPUTS_FAILED:<type>`, `COMPOSER_FAILED`, `OPPORTUNITY_CALCULATION_FAILED`), never zero-filled.
Persisted (`atomic_write_json`, `LOG_DIR/decision_opportunity_<run_id>.json`): `{schema_version 1, artifact_version "decision-opportunity-shadow-v1", run_id (first signal run_id, else signals_<YYYYmmdd_HHMMSS>), decision_time, config_hashes {decision_opportunity_v1, decision_domains_v1, score_engine_v3: SHA-256 of file bytes or "unavailable"}, status complete|partial (any failure), results [asdict(OpportunityResult) + formula_version], instrument_assessments, failures, execution_allowed false}`.

### DEC-23 Forward-return resolution, PIT cost and fundamentals attach (rank replay inputs)
`rank_validation.py:_forward_returns` L1771-1863 (batch path, unique session dates), `_forward_return_with_revisions` L1659-1729 (path when `outcome_known_by` is set or a date repeats), `_window_sessions` L1649, `_target_return` L1738, `_terminal_return` L1748, `_delisting_outcome` L1759, `_point_in_time_costs` L1918, `_latest_known_rows` L1869, `attach_fundamental_evidence` L2614, `research_policy` L2680, `ReplayInputs` L286-397 (parses memberships, prices and costs once; caches `forward_returns` per (instrument, cut-off, entry, target); `factor_prices()` kernel arrays sorted by (date, known_at)).
```
entry session = the execution_delay_sessions-th session after the cut-off date (config 1); exit session = entry + holding_period_sessions sessions (21)
return = P_exit*fx_exit / (P_entry*fx_entry) - 1      P = adjusted_close; fx = price_multiplier(currency, day, cutoff) when supplied
entry price = close of the entry session (an outcome, not decision evidence: no known_at <= cut-off test; rows known by outcome_known_by)
  no own close that day -> next own close inside the window, at most _MAX_SESSION_SHIFT_DAYS = 4 calendar days later (status available_session_shifted); else entry_session_price_unavailable
exit price = close of the exit session, else the last own close before it within 4 days
without an entry session (label only) entry = latest close with date <= cut-off and known_at <= cut-off ("a prediction target, not a traded return")
```
Edge: latest known row per date wins; two different rows at the same newest stamp -> `entry_price_ambiguous` / `forward_price_evidence_ambiguous`; close missing or <= 0 -> `target_price_unavailable`; FX missing -> `entry_fx_unavailable` / `target_fx_unavailable`; exit beyond the data -> `forward_price_window_not_matured`. Delisting inside the window: only a reported total loss (`delisting_return = -1`) is accepted; missing -> `delisting_terminal_payoff_unverified`; any other value -> `delisting_return_holding_period_basis_unverified`; reported < -1 -> `delisting_terminal_return_invalid`.
Cost: `execution-cost-v1` rows with `known_at` <= cut-off; the latest stamp must hold exactly one row with finite `round_trip_cost_bps` >= 0, else cost unavailable (Rust `pit_cost_lookup` [RST-09]; `latest_known_per_cutoff` [RST-10] picks latest evidence rows per cut-off).
Fundamentals: `attach_fundamental_evidence` adds `quality_score`, `value_score`, `v3_score` per cut-off from the latest (effective_at, known_at) row known by it; none known -> NaN (that date is insufficient for the fundamental rankers); tied latest rows that disagree -> NaN and the instrument is listed in `attrs["fundamental_conflicts"]`; with `max_age_days` a score survives only if 0 <= (cut-off date - its `<score>_as_of` or effective date) <= max_age_days. Without PIT fundamentals `research_policy` runs only the price-derived research rankers; with them the frozen QV/QVM/v3/challenger set runs.


## Sparebank equity-certificate suite (ANA-SB)

Package `src/etf_cockpit/analysis/sparebank/` (pure, native; Norwegian savings-bank equity certificates, "EC"). Entry: `claim.py:analyse_sparebank_ec` builds `SparebankAnalysis` (routing, claim state and path, bank economics, valuation, events) with contract `CONTRACT_ID` (`models.py`); `scorecard.py:build_sparebank_scorecard` rates it. Anchors and weights are owner-judgement defaults tied to book pages (`configs/sparebank_scorecard_v1.yaml`, `formula_version sparebank-scorecard-v1.2.0`, `judgement-v1-provisional`; the book prints no numeric anchors). Everything: `execution_allowed=false`; a missing fact is `UNAVAILABLE`, never 0.

### ANA-SB-01 Scorecard input rating and axis composite
`sparebank/scorecard.py:build_sparebank_scorecard` L90-311, `_rating` L611, `_input_value` L370, `load_sparebank_scorecard_policy` L50 (formula_checksum = SHA-256 of LF-normalised YAML).
```
rating_10(x) = piecewise-linear interpolation between sorted anchors (value -> rating), clamped to the end ratings and to 0..10
axis.rating = mean(rating of its scored inputs that have a value) ; display_only inputs are shown, never rated
axis.coverage = rated / scored inputs  (axis with only display inputs: shown/total display inputs; no inputs: 0)
composite_coverage = sum(w_a * coverage_a) / sum(w_a) ; overall_coverage = mean coverage of axes that have inputs
composite_before_cap = sum(w_a * rating_a)/sum(w_a) over axes with w>0 and a rating, only if composite_coverage >= min_coverage_for_composite
```
Params (`scorecard`): `min_coverage_for_composite: 0.25`; axis weights 1.0 for funding_deposit_franchise, lending_economics, credit_concentration, capital_liquidity_resilience, efficiency_normalised_earnings, owner_valuation_expectations, structural_transition, marketability_implementation; 0.0 (shown, not scored) for owner_claim_integrity, capital_allocation, evidence_quality, portfolio_context. Transforms: `ratio_to_percent` x100, `ratio_to_basis_points` x10000, `coverage_x10` x10, headroom pp = explicit, else (closing_ratio - target) x 100, else headroom_nok/rwa x 100; ROE spread pp = ROE x 100 - COE%; owner value vs price % = (value_per_ec/price - 1) x 100; event accretion % = value_per_legacy_ec/credible_standalone - 1 (latest unique event).
Edge: bank-metric numbers without a verifiable `provenance` source are withheld (still read by gates); routing not applicable -> status BLOCKED, no axes; conflicting simultaneous events or invalid assumptions (`assumption_errors`) -> input unavailable. Tactical evidence never enters ratings.

### ANA-SB-02 Hard gates and caps (underwriting composite)
`sparebank/scorecard.py:build_sparebank_scorecard` L229-284.
```
composite = min(before_cap, min(caps)) ; caps from raw (unwithheld) inputs:
  cet1_headroom_pp < 0 (cet1_headroom_minimum_pp) -> cap 3 ; lcr_pct < 100 -> cap 3 ; nsfr_pct < 100 -> cap 3 ; days_to_trade > 20 -> cap 5
flag-only gates (unresolved_claim, failed_pit_check, invalid_valuation_denominator): reason listed, no cap (owner decision 2026-10-09)
PIT: claim.known_at > decision_time -> PIT_CHECK_FAILED -> composite None (look-ahead); missing times -> PIT_CHECK_UNVERIFIED (flag only)
composite_coverage < 0.25 -> MINIMUM_COMPOSITE_COVERAGE_NOT_MET, composite None ; status complete iff composite present and coverage == 1.0, else partial
```
Params (`hard_gates`): caps 3/3/3/5 as above, `lcr_minimum_pct 100, nsfr_minimum_pct 100, days_to_trade_limit 20`. Flag codes: OWNER_CLAIM_UNRESOLVED, INVALID_VALUATION_DENOMINATOR (price <= 0), CET1_HEADROOM_BELOW_REQUIREMENT, LCR_BELOW_MINIMUM, NSFR_BELOW_MINIMUM, DAYS_TO_TRADE_ABOVE_LIMIT. Underwriting horizon: multi-year; tactical: 1-3 months. Feeds: `analysis/decision` owner_claim_gate.

### ANA-SB-03 Scorecard anchors (value -> rating 0..10)
`configs/sparebank_scorecard_v1.yaml axes.<axis>.inputs[].anchors` (book page in `book:`). `[d]` = display_only.
| axis | input (unit) | anchors |
|---|---|---|
| funding | deposit_to_loan_ratio_pct | 40->0, 60->5, 80->10 |
| funding | loan_minus_deposit_growth_pp | 8->0, 3->5, 0->8, -5->10 |
| funding | [d] deposit_beta; [d] wholesale_maturing_12m % | 0->10, 1->0; 40->0, 20->10 |
| lending | risk_adjusted_margin_pct (NIM - CoR) | 1.5->0, 2.0->5, 2.6->10 |
| lending | nii_minus_loan_growth_pp | -6->0, 0->5, 6->10 |
| credit | cost_of_risk_bps | 100->0, 30->5, 10->10 |
| credit | stage_3_ratio_pct | 3->0, 1->5, 0.3->10 |
| credit | [d] stage_2_ratio_pct; [d] stage_3_coverage % | 20->0, 8->5, 3->10; 10->0, 40->10 |
| capital | cet1_headroom_pp | 0->0, 2->5, 5->10 |
| capital | lcr_pct; nsfr_pct | 100->0, 150->5, 200->10; 100->0, 110->5, 120->10 |
| capital | [d] leverage_ratio_pct | 3->0, 5->5, 8->10 |
| efficiency | cost_income_pct | 70->0, 50->5, 35->10 |
| efficiency | cost_to_assets_pct | 2.5->0, 1.6->5, 1.0->10 |
| efficiency | normalised ROE - cost of equity (pp) | -5->0, 0->5, 5->10 |
| allocation [d] | capital_self_funding_gap_pp; cet1_surplus_nok; payout_symmetry_gap | -6->0, -1->5, 3->10; 0->0, 1e8->10; 30->0, 0->10 |
| valuation | owner_value_vs_decision_price_pct | -30->0, 0->5, 30->10 |
| valuation | expectations_gap_pp | -4->0, 0->5, 4->10 |
| valuation | [d] owner_pb; [d] owner_pe | 0->10, 1->8, 2->4, 3->0; 0->10, 10->8, 20->5, 30->0 |
| structural | owner_value_accretion_pct | -10->0, 0->5, 10->10 |
| marketability | days_to_trade | 20->0, 5->5, 1->10 |
| marketability | median_turnover_nok_60d | 0->0, 250000->5, 2000000->10 |
| claim [w=0] | claim_coverage_x10 (0..10) ; evidence overall_coverage_x10 | 0->0, 5->5, 10->10 |
`valuation_defaults`: cost_of_equity 0.10, long_run_growth 0.03 (book p. 16/111 worked examples; labelled assumptions). `marketability`: participation_rate 0.1, reference_position_nok 100000. Critical axes (flagged): owner_claim_integrity, capital_liquidity_resilience, owner_valuation_expectations, evidence_quality.

### ANA-SB-04 Routing to the Sparebank suite
`sparebank/claim.py:routing` L37-88.
`applies = no reason code`. Needs explicit evidence of all three: jurisdiction in {no, norway, norge, norwegian}; legal form in {savings_bank, sparebank, sparebanker, savings bank ...}; instrument class in {equity_certificate, ec, egenkapitalbevis}. Codes: `*_EVIDENCE_MISSING`, `*_EVIDENCE_CONFLICT`, `JURISDICTION_NOT_NORWEGIAN`, `LEGAL_FORM_NOT_SAVINGS_BANK`, `INSTRUMENT_NOT_EQUITY_CERTIFICATE`; allowed -> `SPAREBANK_EC_ROUTE_ALLOWED`, `suite_id=CONTRACT_ID`. Routing fails -> scorecard BLOCKED ([ANA-SB-01]). Routed but claim not `resolved` -> `generic_valuation_status=inapplicable` (`GENERIC_BANK_VALUATION_INAPPLICABLE`); a generic bank valuation never replaces the owner claim.

### ANA-SB-05 Owner claim state and eierbrok reconstruction
`sparebank/claim.py:build_claim_state` L107-328, `reconstruct_eierbrok` L91, `_pool_total` L635.
```
eierbrok (owner fraction) = owner_pools / (owner_pools + self_owned_pools)
owner pools = ec_capital + overkursfond + utjevningsfond ; self-owned = sparebankens_fond + gavefond + kompensasjonsfond (kompensasjonsfond optional, flagged KOMPENSASJONSFOND_NOT_REPORTED)
reported vs reconstructed eierbrok differ by > 0.005 -> REPORTED_RECONSTRUCTED_EIERBROK_DIFFER -> status ambiguous
count check: expected = outstanding, else registered - treasury ; period_end_ec_count must equal expected (abs 1e-9) else EC_COUNT_RECONCILIATION_CONTRADICTION
coverage = observed / 6 over (reconstructed eierbrok, reported eierbrok, period_end count, weighted count, owner book, owner earnings), capped at 5/6 while kompensasjonsfond is unreported
```
Status: `stale` if known_at missing, invalid or after decision_time; `ambiguous` on an eierbrok or count contradiction; `resolved` iff eierbrok exists (reconstructed, or reported in 0..1 with owner pools) and no blocking reason (pool component or revision identity missing, unit scale invalid, period conflict); else `partial`. Dated facts must share the statement period. Pools never use accounting equity.

### ANA-SB-06 Claim path and owner per-EC figures
`sparebank/claim.py:build_claim_path` L331-380, `owner_per_ec_figures` L382-422; counts in `valuation.py:owner_valuation`.
```
per period: owner_share = O/(O+S) ; owner_earn = profit x owner_share ; self_earn = profit - owner_earn
O' = O + owner_earn - max(0, owner_earn) x owner_payout_ratio ; S' = S + self_earn - max(0, self_earn) x self_owned_payout_ratio (book eq. 2.2)
eierbrok_t = O'/(O'+S') ; owner_book_per_EC = owner book / period_end_ec_count ; owner_eps = owner earnings / weighted_average_ec_count ; owner_pb = price / owner_book_per_EC ; owner_pe = price / owner_eps
```
Missing pools, payouts, ratios or profit -> empty `ECClaimPath` with a reason code (CLAIM_POOL_EVIDENCE_MISSING, PAYOUT_EVIDENCE_MISSING, ...). Claim not `resolved` -> per-EC figures None. Entry `analyse_sparebank_ec` L424-513: routing -> claim state -> path -> per-EC figures -> `owner_claim_gate` ([DEC]) -> bank economics -> owner normalisation (claim resolved and known_at <= decision_time only) -> events -> valuation -> scorecard.

### ANA-SB-07 Bank economics: normalisation, capital, credit, funding
`sparebank/bank_economics.py:owner_normalisation` L366-484, `build_bank_economics` L499-678, `normalisation_bridge` L124, `roe_decomposition` L176, `efficiency_effects` L190, `credit_reconciliation` L215, `capital_resilience` L280, `deposit_beta` L313, `lending_economics` L331.
```
normalised = reported + sum(adjustments) ; normalised_ROE = normalised / equity_denominator ; EPS = normalised x ec_share / ec_count
owner sustainable ROE: through_cycle_loss = max(L_cur, (L_cur + L_prior)/2) ; adj = -(through_cycle_loss - L_cur) x (1 - tax) x eierbrok ; ROE = (owner earnings + adj) / closing owner book
   tax = income_tax/pretax if 0..0.5 else 0.25 statutory fallback ; unavailable if earnings, book > 0, both loss years or eierbrok missing ; explicit owner assumption overrides (labelled)
capital: closing_CET1 = CET1 + PPP - credit_loss ; ratio = closing/RWA ; headroom = closing - target x RWA ; shortfall = min(0, headroom) ; loss capacity to target = CET1 + PPP - target x RWA ; RWA capacity = closing/target
CET1 headroom_pp = (CET1 ratio - full requirement incl. buffers) x 100, only if both figures share period and scope/document ; surplus_cet1 = headroom x RWA
Stage 3 roll: close = open + new - cured - repaid - written_off ; allowance close = open + expense - releases - used_writeoffs ; net carrying = close - allowance
Stage ratio effect: numerator = (S2_close - S2_open)/loans_open ; denominator = S2_close/loans_close - S2_close/loans_open
ROE = ROA x (avg assets / avg equity) ; C/I effects: income = cost_before/income_after - cost_before/income_before ; cost = (cost_after - cost_before)/income_after
deposit_beta = deposit rate change / reference rate change (needs reference rate, window, population, change != 0)
lending: risk-adj margin = NIM - CoR ; loan - deposit growth ; NII growth - loan growth ; cost/avg assets ; equity growth - asset growth
```
Missing inputs stay `unavailable` with a reason; `resolved` needs evidence ids plus a resolved capital calculation. Percent metrics (LCR, NSFR, loan-deposit) divide by 100; `deposit_to_loan = 1/loan_deposit_ratio`.

### ANA-SB-08 Book calculations
`sparebank/book_calcs.py` L26-372. Plain numbers in, `None` out on missing or invalid input (never 0). Eq. numbers are the owner's book.
```
NIM = NII/avg interest-earning assets (eq1.6) ; risk_adj_spread = margin - credit_loss_rate (1.14) ; CoR = impairment/avg gross loans (4.59)
growth = last/first - 1 (first > 0) ; growth_gap = g1 - g2 (4.4) ; NII sensitivity = balance x margin change ; cost_to_assets = opex/avg assets
deposit franchise FD = D(cA - cD) (3.6) ; avg funding cost = sum(b x c)/sum(b) (4.22) ; marginal spread = yield - cost ; deposit beta (1.7/4.23)
MR12 = wholesale maturing <=12m / total wholesale (4.25) ; stage share ; Cure2 = S2->S1 / open S2 (4.55) ; Roll23 = S2->S3 / open S2 (4.56) ; CR3 = S3 allowance / S3 exposure (4.57)
stressed loss SL = EAD x sPD x sLGD (4.17) ; CL = SL/CET1 (4.18) ; headroom = CET1 actual - required (1.17) ; surplus CET1 = H x RWA (3.40) ; RWA capacity = CET1 avail / target
CSFR = ICG/(k* x dRWA) (5.42) ; capital raise = max(0, k* RWA_s - CET1_s) (4.70) ; payout symmetry gap PSG = pE - pG (5.45)
GVS = ROE_inc - COE (5.27) ; ROE_inc = dNI_O/dB_O only if owner book grew >= 3% of opening (5.25) ; quality spread QS = SROE - COE (3.42) ; SROE = NI_O/B_O, B_O > 0 (5.10)
ROE on required capital (5.12) ; ROE walk = reported + sum(pp adjustments) ; after-tax = amount x (1 - tax), 0 <= tax < 1
justified P/B (5.22), RI (5.28), implied ROE and COE (5.32-5.33), expectations gap (5.34): see [ANA-SB-09]
MOS = 1 - P/V (V > 0, 5.54) ; P/E = (P/B)/ROE, ROE > 0 (1.23) ; payout rate = distribution/profit ; yield = DPS/price (price > 0, DPS >= 0) ; post-raise owner book per EC = (book + raise)/(count + raise/issue_price)
```

### ANA-SB-09 Owner valuation per EC and justified value
`sparebank/valuation.py:owner_valuation` L26-101, `_book_valuation` L386-441, `normalise_valuation_assumptions` L444-482, `valuation` L485-635.
```
book_per_EC = owner book / period_end_ec_count ; EPS = owner earnings / weighted_average_ec_count ; P/B = price / book_per_EC ; P/E = price / EPS (EPS > 0) ; ROE = earnings / book (book > 0) ; RoTE on tangible owner book
justified P/B = (ROE_sus - g)/(COE - g) ; central value per EC = justified P/B x book_per_EC ; next-year RI per EC = (ROE_sus - COE) x book_per_EC
reverse: implied ROE = g + P/B (COE - g) ; implied COE = g + (ROE_sus - g)/(P/B) ; gap = ROE_sus - implied ROE (conditional inversion, not a forecast)
```
Params: `cost_of_equity`=0.10, `long_run_growth`=0.03 (config `valuation_defaults`, labelled assumptions, not evidence). `sustainable_roe` defaults to the owner-normalised ROE of [ANA-SB-07] (`analyse_sparebank_ec` L480-483). Aliases `k`/`g`/`*_pct` map to ratios; `_pct` divides by 100; conflicting aliases -> `*_ALIAS_CONFLICT`.
Edge: `period_end` vs outstanding count mismatch, unit-scale or period conflict -> `OWNER_VALUATION_CONFLICTING_EVIDENCE`. Claim not `resolved` -> unavailable. `pit_verified=False` -> every owner value withheld (`OWNER_VALUATION_PIT_UNVERIFIED`). Missing weighted count -> period-end count proxy, stated in `count_sources`. ROE_sus <= 0, g >= ROE or COE <= g -> no justified value. `certified` only if `owner_claim_gate` passes. Output always `execution_allowed=false`.
Feeds: [ANA-SB-01] axes `owner_valuation_expectations`.

### ANA-SB-10 Valuation routes (all optional assumption inputs)
`sparebank/valuation.py:stable_pb` L104-114, `dividend_valuation` L123-163, `residual_income_valuation` L166-201, `recovery_valuation` L204-213, `capital_release` L245-251, `buyback_accretion` L254-260, `scenario_value` L263-279, `price_implied_state_weight` L282-289.
```
stable: P/B = (r - g)/(k - g) ; payout = 1 - g/r ; needs k > g, 0 <= g <= r
dividend route: D_t = B_{t-1} r_t p ; B_t = B_{t-1} + B_{t-1} r_t (1-p) ; V = sum D_t/(1+k)^t + TV/(1+k)^n ; TV = B_n r (1 - g/r)/(k - g)
residual income: RI_t = B_{t-1}(r_t - k) ; V = B_0 + sum RI_t/(1+k)^t + B_n (r - k)/(k - g)/(1+k)^n
recovery: V = sum CF_t/(1+k)^t + TV/(1+k)^n (k default 0.10)
capital release: ROE_after = (E - carry)/(B - release) ; buyback: B' = (B - q P)/(n - q), V' = (V - q P)/(n - q), accretive if P < V/n
scenario value = sum w_i v_i (sum w = 1 within 1e-9, w >= 0; operator-supplied, not probabilities)
price-implied state weight w = (P - V_ref)/(V_improved - V_ref); mis_specified if w outside [0,1]
```
Edge: missing inputs -> `status=unavailable` with reason; invalid k, g or payout raise ValueError, caught by `valuation()` into an `unavailable` section.

### ANA-SB-11 Implementation and execution-side metrics (analysis only)
`sparebank/valuation.py:implementation_shortfall` L292-308, `decision_price` L311-315, `expected_irr` L318-346, `days_to_trade` L349-353, `executable_order` L356-383.
```
shortfall = side x (filled (fill - ref) + unfilled (end - ref)) + fees ; side = +1 buy, -1 sell ; pct = shortfall / (ref x (filled + unfilled))
decision price = V (1 - exit_cost) / (1 + hurdle)^years ; 0 <= exit_cost < 1
IRR: root of sum CF_t/(1+r)^t - price = 0 by bisection on [-0.99, 10], 100 steps ; None if no sign change
days_to_trade = quantity / (ADV x participation) ; 0 < participation <= 1, ADV > 0
executable_order: walk asks lowest price first up to limit ; vwap = cost/filled ; all_in = (cost + fees)/filled ; status resolved | partial
```
Params: `participation_rate`=0.1, `reference_position_nok`=100000 (config `marketability`). Edge: unfilled quantity without `end_price` -> `END_PRICE_MISSING`. No ask depth -> `DEPTH_UNAVAILABLE` plus a labelled cost estimate (`COST_MODEL_ID`), never a fill. All outputs `execution_allowed=false`; no order is sent.
Feeds: [ANA-SB-02] gate `days_to_trade > 20`; [DEC].

### ANA-SB-12 Structural events
`sparebank/events.py:analyse_events` L271-328, `conversion_event` L43-77, `primary_issue_event` L99-125, `rights_issue` L128-138, `deficit_coverage` L141-156, `merger_bridge` L172-267.
```
visible iff event known_at <= decision_time (missing/invalid known_at hidden under a PIT view)
conversion: post_count = old + foundation ; post eierbrok = (O + converted_capital)/(O + S), needs S >= capital ; cash to bank 0
secondary sale: cash_to_seller = q x p ; bank equity and EC count unchanged
primary issue: capital = q x p ; partial unless premium allocation known and foundation + external = q
rights issue: new = old x ratio (0.5) ; TERP = (old x cum + new x strike)/(old + new) ; right = max(0, cum - TERP) ; book after = (B + new x strike)/(old + new)
deficit: tier 1 absorbs min(D, fund + self_owned) pro rata to the pools ; carry to nominal EC capital ; uncovered = rest
merger: annual = (gross + recurring - lost)(1 - tax) ; per legacy EC = annual x weight/count ; year-1 flow less costs (1 - tax) x weight/count ; value = standalone + sum flow_t/(1+d)^t
```
Edge: unsupported type -> `UNSUPPORTED_EVENT`; invalid merger input -> `INVALID_MERGER_INPUT`; multi-year needs a discount rate. Legal completion without `economic_maturity` stays unresolved. `resolved` only if every event resolves; coverage 1.0 if any event is visible, else 0.

### ANA-SB-13 EC dividend history
`sparebank/dividends.py:dividend_history` L21-58.
`TTM = sum of dividends with date > last_date - 1 year ; yield = TTM / price`. Rows need `dividends` > 0 and finite plus `_price_date`; calendar-year totals; the current year is `complete=false`. No column or no events -> `unavailable` (never 0). Keeps the last 12 events.


## Portfolio: optimiser, expected returns, risk, costs, rebalancing, constraints, selection (PRT)

Package `src/etf_cockpit/portfolio/`. All outputs are advisory (`execution_allowed=false`). Returns come from adjusted prices only; missing evidence = `unavailable` + reason code, never zero or an equal-weight stand-in (one visible exception: [PRT-06] fallback).

### PRT-01 Optimiser inputs: annual covariance, shrunk mean
`portfolio/optimiser.py:PortfolioOptimiser.__init__` L105-121, `_covariance` L534, `_return_shrinkage_factor` L527 (`OPTIMISER_MODEL_VERSION="portfolio-optimiser.v3"`).
```
R = simple adjusted returns (`returns_from_adjusted_prices`, window 252) ; Sigma = 252 * Cov_daily(R) -> PSD repair [PRT-10]
Cov_daily = Ledoit-Wolf [PRT-09] (default) | sample (mode "none") | estimator chosen by [PRT-10] (mode "oos_selected", lambda .97, alpha .10)
mu = 252*mean(R) * n/(n+252)        # shrunk toward zero active baseline
```
Params: `MIN_COVARIANCE_OBSERVATIONS=20` (fewer = `insufficient_sample`, no matrix), `RETURN_SHRINKAGE_PRIOR_OBSERVATIONS=252`, `seed=42`. Caller `expected_returns` only affect `robust_mean_risk` (others warn `expected_returns_ignored:<method>`).

### PRT-02 Constraints, feasible set F, projection
`optimiser.py:OptimiserConstraints` L59, `_validate_constraints` L581, `_feasible_rows` L623, `_require_feasible` L663, `_project_feasible` L904, `_project_array` L957, `_constraint_violations` L982.
Long-only w: `sum w = 1 - cash_weight`, `min_weight <= w_i <= max_weight`, group caps `sum_g w <= cap_g`, L1 turnover `sum|w - held| <= turnover_limit`. Defaults cash 0, min 0, max 1, turnover None; valid: `0<=cash<1`, `0<=min<=max<=1`, `0<=turnover<=2`, `0<cap<=1` else `unavailable invalid_constraints`.
Projection: clip to box, fixed-point loop (<=1000, tol 1e-12) trims cap excess and refills headroom; over the turnover limit = least-squares nearest point of F (SLSQP + certificate [PRT-04]). Empty F = `constraints_infeasible`; only turnover infeasible = `turnover_limit_infeasible`. Tolerance 1e-7. Turnover limit without holdings = `current_weights_required_for_turnover_limit`.

### PRT-03 Optimiser methods: closed form and heuristics
`optimiser.py:_solve_method` L441; `METHODS` = equal_weight, inverse_volatility, minimum_variance, equal_risk_contribution, hrp_like (alias `hrp`, warned), maximum_diversification, cvar, robust_mean_risk.
- equal_weight `(1-cash)/n`; inverse_volatility `w ~ 1/std(R, ddof 1)` normalised then projected.
- equal_risk_contribution `_equal_risk_weights` L746: `y = argmin 0.5 y'Sigma y - (1/n) sum ln y` (damped Newton, <=100 iterations, tol 1e-13), `w = y/sum y`; share error > 1e-8 = LinAlgError -> fallback.
- hrp_like `_hrp_like` L773 (heuristic, not canonical HRP): sorted ids, nearest-neighbour order by `1 - corr`, recursive bisection at `len//2`, `left_share = var_R/(var_L+var_R)` (equal-weight cluster variance, floor 1e-12).
- maximum_diversification: maximise `(vol'w)/sqrt(w'Sigma w)` by [PRT-04].

### PRT-04 Min variance, max ratio, robust mean-risk, Frank-Wolfe certificate
`optimiser.py:_minimum_variance` L714, `_maximum_ratio` L723, `_certified_minimum` L682, `_robust_mean_risk` L869.
```
minimum_variance: min w'Sw on F, S = Sigma/mean(diag), SLSQP (ftol 1e-15, maxiter 1000) from an LP point of F
certificate: gap = grad.w - min_{x in F} grad.x (HiGHS LP) <= 1e-5*max(1,|f|), <=3 warm starts, else LinAlgError "optimality not certified"
max ratio: max unit.w / sqrt(w'Sw), unit = score/max|score| ; no positive feasible score -> unavailable
robust_mean_risk: score_i = mu_i - 0.5*sqrt(Sigma_ii/years), years = n/252 ; none > 0 -> `no_positive_robust_score` ; else max ratio
```
Params: `ROBUST_ESTIMATION_ERROR_Z=0.5`, `OPTIMALITY_GAP_TOLERANCE=1e-5`. Diagnostics: `estimation_penalty = 0.5 * w.se`, `mean_variance_utility = mu.w - 0.5 w'Sigma w`.

### PRT-05 CVaR minimiser (Rockafellar-Uryasev LP)
`optimiser.py:_cvar` L822-866.
`min z + sum_t u_t/(alpha T)`, `u_t >= -r_t.w - z`, `u>=0`, same F rows (HiGHS). `CVAR_ALPHA=0.05`, tail = `ceil(0.05T - 1e-12)`; tail < `MIN_CVAR_TAIL_OBSERVATIONS=5` (T<100) = `insufficient_tail_sample`. Objective reported `-expected_shortfall(portfolio, 0.05)` [PRT-11].

### PRT-06 Solve flow, fallback, fingerprint, comparison
`optimiser.py:solve` L123, `compare` L257, `weight_stability` L347, `sensitivity` L402, `_objective` L1025, `optimiser_fingerprint` L1113.
Status `success` | `unavailable` (reason_code) | `fallback` (numerical failure only: equal weight projected to F, warning `visible_equal_weight_fallback`). Objective: `annual_variance`, `diversification_ratio`, `cvar_daily_loss_5pct`, `robust_mean_to_volatility_ratio = (mu.w - penalty)/vol`.
`fingerprint = sha256(f"{model_version}|{method}|{status}|" + ",".join(f"{id}:{w:.12f}"))`.
compare: head `int(0.7T)` fits weights; tail buy-and-hold after one trade: `ret_ann = ln(path_T)*252/T_v`, `net_ann = ln((1-cost)path_T)*252/T_v`, `cost = turnover*cost_bps/1e4` (`DEFAULT_COST_BPS=10`). weight_stability: seeded block bootstrap (block 10, 8 reps), `shift = 0.5*L1`.

### PRT-07 Optional skfolio backend
`portfolio/optimiser_skfolio.py:solve_skfolio` L31-95; `sk_mean_variance`, `sk_min_cvar` (MeanRisk MINIMIZE_RISK, budget `1-cash`, group rows, `norm1(w-held)<=limit`), `sk_hrp` (no cash, group caps or turnover: `constraint_unsupported:<name>`). Covariance `oos_selected` unsupported. Failures = `skfolio_unavailable|skfolio_solve_failed|skfolio_solution_infeasible`; risk objectives only.

### PRT-08 Equilibrium prior and Black-Litterman posterior
`portfolio/expected_returns.py:equilibrium_returns` L91, `black_litterman_posterior` L119 (annual units).
```
pi = delta * Sigma @ w_mkt ;  posterior = pi + tau*Sigma P' (P tau Sigma P' + Omega)^-1 (q - P pi)     # Omega = diag(view.variance)
no views -> posterior = prior
```
Params: `DEFAULT_RISK_AVERSION=2.5`, `DEFAULT_TAU=0.05` (open parameters). ValueError: covariance non-finite/asymmetric/not PSD (1e-8), labels differ, weights negative or `|sum-1|>1e-6`, unknown asset in view, `variance<=0`, system condition > 1e12. No view source is wired in this slice (callers not verified).

### PRT-09 Ledoit-Wolf covariance (scaled-identity target)
`portfolio/robust_risk.py:ledoit_wolf_covariance` L294-327 (daily; caller x252). Used by [PRT-01] on simple returns; [PRT-10]/[PRT-11] estimators use log returns.
```
S = X'X/n (demeaned) ; m = tr(S)/p ; d2 = sum (S - mI)^2 ; b2 = max(sum_t |x_t|^4/n^2 - sum(S^2)/n, 0)
intensity = 1 if d2 <= 1e-18 else min(b2,d2)/d2 ; Sigma = (intensity*m*I + (1-intensity)*S) * n/(n-1)
```
Edge: n<2 = `insufficient_sample`; non-finite = `non_finite_returns`. Training window only.

### PRT-10 Covariance estimators, PSD repair, out-of-sample selection
`robust_risk.py:_covariance_estimators` L348, `_ewma_covariance` L416, `_winsorise` L444, `_factor_covariance` L456, `_psd_repair` L485, `_out_of_sample_selection` L516. All x252, complete rows.
Estimators: `sample`; `ewma` weights `(1-L)L^(n-1-t)` normalised, L=0.97, weighted mean removed; `shrinkage` `(1-a)S + a diag(S)`, a=0.10; `robust` clip each series to median +/- 3*1.4826*MAD; `diagonal`; `oas` (sklearn, x n/(n-1)); `factor_model = B F B' + diag(specific_vol_ann^2)` (needs [PRT-19] report). PSD repair: eigenvalue floor `max(1e-10*max diag, 1e-12)`.
Selection: needs T>=30; head `max(10, int(0.7T))` fits every estimator (factor model excluded: look-ahead); error `||Sigma_est - Sigma_tail||_F/||Sigma_tail||_F`; lowest wins; else `sample` + `out_of_sample_validation_unavailable`.

### PRT-11 Robust risk report: contributions, VaR/ES, bootstrap, liquidity
`robust_risk.py:build_robust_risk_report` L26 (`robust_risk.v2`), `_portfolio_contributions` L546, `_tail_risk_report` L622, `expected_shortfall` L151, `_bootstrap_uncertainty` L560, `_liquidity_adjusted_risk` L673, `_volatility_forecast` L589.
```
r = log adjusted returns ; vol = sqrt(w'Sigma_sel w) ; contribution_i = w_i (Sigma w)_i ; share = contribution/(w'Sigma w)
p_t = expm1(r_t) @ w (simple, weights restored daily) ; var_95 = max(0,-q05(p)) ; ES95 = max(0, -ES(p, .05)) ; max_drawdown = min(cumprod(1+p)/cummax - 1)
ES(x,a): sort ; mass = a*n ; (sum of floor(mass) worst + (mass-floor)*next)/mass     # Acerbi-Tasche
tail dependence = mean over pairs of share of k=ceil(.05n) worst days shared ; bootstrap: circular blocks (5), 100 reps, seed 42, of portfolio vol
liquidity multiplier = sqrt(1 + mean(clip(1e4*|w_i|/avg traded value_i, 0, 100))) (EUR listings only) ; GJR-GARCH 20-session vol (`models/volatility_models.py:gjr_garch_variance_forecast`), >=60 rows
```
Weights: allocation `current_weight|target_weight`, else equal weight labelled illustrative. Unpriced holdings: headline vol withheld, status `partial`. `available` only with zero warnings; <60 rows `short_return_history`.

### PRT-12 Execution cost estimate (execution-cost-v1)
`portfolio/costs.py:estimate_execution_cost` L203-429, `square_root_impact_bps` L97, `volatility_volume_impact_bps` L107; `configs/costs.yaml`.
```
V = |order EUR| ; fixed_bps = commission/V*1e4 (V>0) ; spread_eff = spread (market) | 0.5*spread (limit)
sqrt_impact = coef*sqrt(V/ADV) ; vv_impact = daily_vol*sqrt(V/ADV)*1e4*0.5 ; impact = max(vv, sqrt)
total_bps = max(0, fixed_bps + (spread_eff + slippage + fx + gap + impact) * stress * uncertainty * session_mult)
```
Params (`cost_model`): commission 1.00 EUR, spread 8, slippage 5, fx 0, gap 0, `impact_coefficient_bps 25`, `max_participation_rate 0.1`, `uncertainty_multiplier 1.25`, `commission_stress_multiplier 1.0`, `min_edge_multiplier 2.5`; `per_etf` spread/slippage: VWCE 4/3, LYP6 5/4, SPYK 6/5, SXRJ_EMU_SMALL and EXX1 7/5, NEX 9/6, FLXI 10/6, H4ZT 12/7, others 8/5. `stress=1`, `session_mult=1.25` for open/close/auction/overnight (else 1). `uncertainty=1`, but 1.25 when V>0 and ADV or vol is missing; then also `sqrt_impact >= coef*(1+sqrt(participation))` (participation 0.10 if no ADV). Example V=10,000, ADV 1e6, vol 0.01: 1+8+5+max(5,2.5)=19 bps.
Edge: NaN order raises; bad quote/stress input ignored, never a zero cost; only calibration class `imported_broker_fill` with sample count and broker authority overrides spread/slippage; unknown spread = range (eff, 2*eff); `conservative_tier` = max spread and slippage over default and all per_etf (12/7 bps). `capacity_eur = ADV*0.1`.

### PRT-13 Rebalance cost, size-neutral cost, ADV, fill feasibility
`costs.py:estimate_rebalance_cost` L432, `estimated_cost_bps` L511, `average_daily_value_eur` L544, `fill_feasibility` L620.
Rebalance: order = `value*dw` per instrument via [PRT-12]; `weighted_cost_bps = total_cost/total_order*1e4`; `composition_capacity = min_i(capacity_i*total_order/order_i)`. `estimated_cost_bps(order=None)` = size-neutral (spread+slippage+fx+gap; 13 bps default, 7 VWCE), not for gating. ADV = mean of `volume*close*fx` over last 20 sessions (zero volume counts 0; < half observed or non-EUR without fx = None). Fill: `day_capacity = volume*price*rate`; `full_fill` if order <= capacity, else `partial_fill`, `days = 1 + ceil((order - cap)/(ADV*rate))`; statuses `manual_quote_required`, `no_fill_zero_volume`, `no_fill_zero_participation`; no midpoint fill invented.

### PRT-14 Point-in-time round-trip cost table
`portfolio/cost_table.py:build_pit_cost_table` L31-103.
Row per instrument and month-end session; `known_at` = session 23:59:59 UTC. `round_trip_cost_bps = 2*estimate_execution_cost(order_value_eur, adv=ADV20_EUR, daily_volatility=vol60, conservative_tier = no per_etf spread_bps configured).total_cost_bps`; ADV = 20 sessions EUR [PRT-13]; vol60 = std (ddof 1) of simple adjusted returns over 60 sessions (>= 30 observed, > 0); FX known by the session close. Skips counted, never zero-filled: `currency_unknown`, `adv_unavailable`, `volatility_unavailable`. `cost_basis=reconstructed_model`.

### PRT-15 Target drift, rebalance score, proposed weight, sizing
`portfolio/rebalancing.py:target_weight_drift` L91, `rebalance_score` L95, `proposed_new_weight` L105, `size_new_weight` L137, `suggested_trade_value` L158.
```
drift = current - target ; rebalance_score = clip((target-current)/hard_band, -1, 1) (hard_band<=0 -> 0; non-finite -> NaN)
buy/add: chg = min(max(0, 0.5(target-cur)), max_trade_fraction) ; trim: chg = -min(max(0, 0.5(cur-target)), max_trade_fraction) ; sell -> 0
if forecast_vol > 0: chg *= min(1, 0.16/forecast_vol) ; new = max(0, cur + chg) ; trade_value = (new-cur)*V
```
Params: `max_trade_fraction_of_portfolio 0.15`, `forecast_vol = ewma_vol_ann`, `target_vol 0.16`; `portfolio_targets.yaml`: all `target_weight 0.0`, `cash_target_weight 0.05`, soft/hard bands VWCE 0.05/0.10, LYP6 0.04/0.08, others 0.03/0.06. `size_new_weight` = caps only (Kelly never enabled). Trade < `min_trade_value_eur 100` blocks `minimum_trade_size`.

### PRT-16 Single-ETF cap gate and limit table
`portfolio/risk.py:projected_weight_allowed` L64, `target_policy_issues` L9; `risk_limits.yaml`.
`limit = min(max_single_etf_weight 0.35, universe etf.max_weight)`; `(False, reason)` for non-finite, outside [0,1], invalid caps, `weight > limit` (`projected_weight_above_cap:<limit>`). Targets above cap or `|sum(targets)+cash - 1| > 0.005` give warnings only. Other `portfolio_limits`: sector 0.35, region 0.70, theme 0.25, `max_monthly_turnover 0.25`, `max_expected_drawdown_60d 0.12`, `min_edge_to_cost_ratio 2.5`, `cash_min_weight 0.02`; `signal_limits`: confidence buy 0.60 / trim 0.55, `no_trade` [-0.30, 0.50], add 0.50, strong_add 0.75, trim -0.30, sell -0.75, `default_action no_trade`.

### PRT-17 Rebalance report (full, partial, deferred, no_trade)
`rebalancing.py:build_rebalance_report` L168, `_alternative` L309, `_trade_rows` L375, `_fit_cash` L474, `_lot_quantity` L676, `_tax_estimate` L737 (`portfolio-rebalancing.v1`, tolerance 1e-6).
```
desired_i = (target_i - cur_i)*V*scale (full 1, partial 0.5, deferred/no_trade 0) ; |desired| < min_trade_eur -> deferred ; restricted -> 0
lots: buy floor(raw/lot)*lot, sell ceil capped at held ; turnover cap: scale *= limit/requested (<=25 shrink steps)
cash fit: budget = (cash - target_cash - buffer)*V - settlement + sells ; buys scaled by budget/buys, then lots removed
tracking_error_proxy = sum|target - proposed| + |target_cash - final_cash| ; feasible = final_cash >= target_cash + buffer + settlement/V
tax = max(0, lot gains)*min(1, |sell|/lot value)*tax_rate (sells; missing gains -> deferred)
```
Cost per trade = [PRT-12]. Defaults: buffers 0, `min_trade_eur 0`, `lot_size 1`, `tax_rate None`, `max_turnover None`. Raises on targets+cash != 1.

### PRT-18 Factor exposures
`portfolio/factor_risk.py:build_factor_exposures` L40, `_robust_standardise` L455 (`factor_risk.v2`).
`market`=1; `size = ln(issuer_market_cap_eur)`, `value_score_10`, `momentum_120d|60d`, `quality_score_10`, `investment_score_10`, `low_volatility = -(vol_60d_ann|vol_120d_ann|ewma_vol_ann)`; categories `industry:|country:|currency:<label>` from holdings look-through, else allocation metadata (`region_proxy` never labelled country). Numeric: `z = clip((x - median)/(1.4826 MAD), -3, 3)`. Features after `as_of` or undated dropped; missing stays NaN.

### PRT-19 Factor returns, covariance, specific risk, decomposition
`factor_risk.py:build_factor_risk_report` L108, `_select_factors` L484, `_fit_cross_sectional` L529, `_robust_fit` L592, `_factor_covariance` L616, `_portfolio_decomposition` L668.
```
per date: r = X f + e, Huber IRLS (6 iters, c = 1.345*1.4826 MAD), min rows max(5, 2K) ; factor kept if >=3 values, non-constant, valid instruments >= max(5, 2*K)
F = cov(f), eigen floor max(1e-8 max diag, 1e-12) ; specvol_i = std(e_i, ddof 1)*sqrt(252) (>=2 residuals)
x_p = w'X ; contribution_k = x_pk (252 F x_p)_k ; specific = sum w_i^2 specvol_i^2 ; vol = sqrt(sum) ; share = contribution/total
```
No `exposure_panel` = current exposures replayed over history (labelled `current_exposure_replay`); with a panel = latest matrix dated strictly before each date. Status `partial` on warnings (<60 rows, excluded factors, specific sample <20, regularised); else `unavailable` + `reason_code`.

### PRT-20 Limit status, correlation, drawdown contribution
`portfolio/risk_analytics.py:_limit_row` L197, `return_correlation_matrix` L46, `drawdown_contribution` L123.
Status: `breach` if current > limit, `watch` if > 0.9*limit, else `ok` (no limit = `info`, non-finite = `unavailable`); limits: ETF `min(max_weight, 0.35)`, sector 0.35, region 0.70, theme 0.25. Correlation: log returns on consecutive observed prices, complete rows, last 120, Pearson; non-PSD (eig < -1e-10) or < 2 assets/rows = unavailable. Drawdown contribution = `w * drawdown_current`, `risk_share = |c|/sum|c|` (not a split of portfolio drawdown).

### PRT-21 Stress scenario PnL
`portfolio/stress_testing.py:run_stress_scenario` L94, `_applicable_shocks` L357 (`stress_scenario.v1`).
`pnl_i = w_i*N*shock_i - |w_i N|*max(0, liquidity)` (N=100,000 default); shock = sum of local shocks, then `(1+s)(1+fx)-1`, or dated historical adjusted return. equity -> equity/stock/etf; rates, credit -> bond classes; fx = `fx*share*(1-hedge)` (unknown share for ETFs = `fx_exposure_unverified`); `factor:<name>` = exposure*shock (replaces the asset-class default). Shock names `equity, rates, fx, credit, commodity, liquidity`, |x|<=5. `available` | `partial` (holding without applicable shock) | `unavailable`; never zero-PnL.

### PRT-22 Reverse stress
`stress_testing.py:reverse_stress` L194.
Probe both directions at 5.0 (liquidity positive only); worst = lower PnL; `> -loss_limit` = `not_reached`; none priced = `unavailable`. Bisection on magnitude in [0, 5], 48 iterations (>=8), until `total_pnl <= -loss_limit`; returns `threshold`, `shock`, `binding_exposure` (largest `|w*exposure|`).

### PRT-23 After-trade policy constraints
`portfolio/goals_constraints.py:evaluate_constraints` L208, `_exposure_constraint` L604, `_duration_constraint` L691, `_rating_constraint` L713, `_maturity_constraint` L739, `build_what_if_scenario` L406, `build_alerts` L313 (`portfolio_policy.v1`).
Weights = after-trade targets; `WEIGHT_TOLERANCE=1e-6` (`sandbox.py`). Results `pass | blocked | unavailable (blocking) | not_applicable`; missing evidence blocks.
target: blocked if `|w - target| > tol`; band: outside `[lo-tol, hi+tol]`; cash_reserve: `< limit - tol`; max_position; max_sector|country|currency|issuer: largest bucket sum > limit+tol (missing metadata = unavailable); max_duration: `sum(d w)/sum(w)` of bonds; minimum_rating: worst of 22 grades AAA..D; maximum_maturity_days; income yield, liquidity, drawdown: evidence vs limit.
What-if status: `blocked` (blocker or stale source), `ready` (snapshot hash exists), else `unavailable`. Alerts: drift bands (soft medium, hard high), blocked constraints, stale data, drawdown, forecast deterioration, calendar.

### PRT-24 Advisory risk profiles
`portfolio/risk_profiles.py:project_risk_profile` L345; `configs/risk_profiles_v1.yaml` (`risk_profiles.v1`, default `medium`).
Profile: risk_budget_ratio / max_position / sector / country / currency: safe 0.65/0.10/0.25/0.45/0.35; safe_medium 0.82/0.15/0.35/0.55/0.45; medium 1.00/0.20/0.45/0.65/0.55; medium_aggressive 1.15/0.25/0.55/0.75/0.70; aggressive 1.30/0.35/0.65/0.85/0.80; edits stay in per-parameter guardrails (safe ratio [0.50, 0.74]). The four caps run as a policy through [PRT-23]; blocked = `blocked`; otherwise `unavailable vwce_risk_distribution_unavailable`: `risk_budget_ratio` is not converted to absolute limits without a saved VWCE distribution. No rank or recommendation.

### PRT-25 Top-N selection utility and bootstrap
`portfolio/top_n_selection.py:build_selection_run` L248, `_utility_scores` L580, `_bootstrap_fields` L539; `configs/top_n_selection_v1.yaml`.
```
U_i = sum_f w_f pct_f(i), pct = midrank (left+0.5(right-left))/n of the value among eligible candidates, 1-pct for downside_risk and cost
w: net_expected_return .35, downside_risk .20, marginal_impact .20, liquidity .10, cost .10, evidence .05 ; order U desc, id asc
bootstrap 200 resamples (seed 0): selection_probability = share rank<=N ; rank_stability = max(0, 1 - std(rank)/n) ; interval [floor q05, ceil q95]
```
Params: `top_n 10`, `maximum_top_n 25`, `minimum_raw_support 5`, `minimum_effective_support 5` (both = eligible row count). Eligible: no exclusion and six finite metrics; < 5 = `cross_asset_sample_support_below_minimum`. `marginal_impact` defaults to forecast `q05_return_difference` [PRT-27]. Exclusions: hard gates, after-trade constraints [PRT-23], `source_decision_time_after_selection_cutoff`, `common_metrics_point_in_time_unavailable`. Modes: `asset_specific` (top N per family), `cross_asset` (needs reference portfolio or VWCE anchor). `run_id = sha256(input_hash, seed)`; `execution_allowed=false`.
`marginal_active_risk` L624: `a = w - e_bench`, `MCAR_c = (S a)_c / sqrt(a'Sa)`; `a'Sa <= 1e-12` -> `sqrt(S_cc)`; missing id = None.

### PRT-26 Slice views of a selection run
`portfolio/selection_slices.py:materialise_selection_slices` L25.
Views total, sector, country, country_sector over the frozen table, no re-scoring. Slice `available` only in `cross_asset` mode, classification known, `raw_support >= 5` and `effective_support (eligible rows) >= 5` (policy copied); else `insufficient_support`/`unavailable`. Winners = top N by stored `utility_score`.

### PRT-27 Portfolio forecast aggregation (Gaussian copula)
`portfolio/forecast_aggregation.py:build_portfolio_forecast_snapshot` L95, `_aggregate_basis` L441, `_marginal_scenarios` L604, `_compare_views` L779; `configs/portfolio_forecast_v1.yaml`.
```
C = corr(saved robust covariance) ; z = N(0,I) @ chol-like root ; u = Phi(z) ; r_i = interp(u ; (.05,.10,.25,.50,.75,.90,.95), saved holding quantiles) (clamped)
R_p = sum w_i r_i (+ cash_w * saved cash return) ; mean, q05..q95, sd ; P(loss) = mean(R<0) ; P(beat cash|benchmark) needs saved horizon returns
variance_from_covariance = w' Sigma (h/252) w ; stress: all pair correlations 1.0 ; comparison: target net minus current net (mean, q05)
```
Params: `scenario_seed 42`, `scenario_count 10000`, `stress_correlation 1.0`. `coverage = sum(w_i cov_i)/total_weight`; `available` needs coverage >= 1 and net basis, else `partial` (unsupported weight reported, never zero-filled). Covariance missing an instrument, non-PSD or non-monotone quantiles = unavailable.

### PRT-28 Sparebank position-size ceilings
`portfolio/sparebank_constraints.py:compute_ceilings` L90, `confidence_factor` L79, `apply_ceiling` L132 (`sbi-ceilings.v1`).
```
ceiling = min( single_name .05 ; loss_budget .01/max(bear_loss, .05) ; liquidity ADV*.20*5/V ; free_float mcap*float*.02/V ; sector_heat max(0, .15 - sector_excl) ;
  confidence .05*CF ; [event .0075/event_loss] ; [specialist_maximum] ; [degraded .05*.5] )
CF = sum(p_k f[class_k])/sum p_k ; f: OBSERVED 1, HIGH 1, MEDIUM .6, LOW .25 ; weight = clamp(desired, 0, ceiling)
```
Any missing/invalid input = `unavailable` with reason codes; `apply_ceiling` then returns `(0.0, True)` (allows nothing). A specialist maximum is only one ceiling. `binding` = the component(s) equal to the minimum.

### PRT-29 Currency projection and session FX rate
`portfolio/currency.py:project_portfolio_currency` L40, `session_fx_rate` L227 (`currency_projection.v1`).
`projected = EUR amount * rate`; EUR identity rate 1.0; else PIT FX snapshot + cross rate. No analysis checksum/revision, no consistent path or non-finite = value None + reason, `available=False`. `session_fx_rate`: same currency exactly `Decimal(1)`; else quote on/before session known by `known_at`, else `(None, reason)`. Informational only.

### PRT-30 Performance attribution
`portfolio/attribution.py:build_performance_attribution` L30, `_linked_contributions` L413, `_cost_in_return_space` L588, `_money_weighted_return` L806 (`portfolio-attribution.v2`).
```
W_t = W_{t-1} + sum_i W_{t-1} w_i r_t,i  (constant snapshot weights, cash return 0) ; TWR = W_T - 1 = sum contributions + cash (residual reported)
cost drag = sum amount_j/NAV * W_T/W_{t_j} ; net = TWR - drag (None without NAV) ; benchmark active = prod(1+r_p) - prod(1+r_b) on joined dates (>=2)
MWR = XIRR (ACT/365F, valuation._xirr): -NAV0, -flows, closing NAV0*W_T + sum flow*W_T/W_flow
factor_k = x_pk * sum f_t,k W_{t-1} ; decision effects = (approved-model)*mean r, (realised-approved)*mean r, (held-realised)*mean r
```
Any held instrument missing a return = TWR None. Hypothetical constant-weight return, not the account return; weights sum > 1 = unavailable; costs/cashflows clipped to the canonical benchmark window (`benchmark_reference:clip_to_decision_window`).

### PRT-31 Benchmark-relative report and relative performance
`portfolio/benchmark_relative_diagnostics.py:build_benchmark_relative_report` L161, `_derived_summary` L320, `build_relative_performance` L909 (`benchmark-relative-diagnostics-v2`).
`relative = R_p - R_b`; `component_sum` = the dimension total with the largest reconciliation gap (6 dimensions: instrument, look_through, sector_theme, country, currency_fx, factor; never added together); `gap = relative - component_sum - residual`; `available` needs `|gap| <= 1e-12` (config range (0,1e-8]), a residual, `return_coverage >= 1` and all dimensions available (coverage = min per dimension, mean over 6), else `partial`. Evidence is supplied (not causal truth); `report_hash` sha256, re-verifiable.
Relative performance: `period_excess = TWR_s - TWR_b` (arithmetic); `timing_gap = MWR_s - TWR_s`; `relative_wealth = W_p/W_b - 1` (Decimal) only with identical dates, flows, timestamped available valuations and matched opening capital (0.01).

### PRT-32 Allocation drift bands and portfolio value
`portfolio/allocation.py:allocation_frame` L32, `portfolio/holdings.py:portfolio_value_with_coverage` L15.
`drift = current - target`: `over_hard` if > hard_band, `over_soft` if > soft_band, mirrored `under_*`, else `inside`; holding without target = `untargeted`; target without holding = weight 0. Value = fsum of finite `market_value_eur`; `available` only if all finite; some missing = `partial` (value None, `partial_value` + `missing_count`); none = `unavailable`.

### PRT-33 Exposure cube (look-through, conserved)
`portfolio/exposure_cube.py:build_portfolio_exposure_cube` L171, `_dimension_view` L558.
Inputs: ledger valued weights (not renormalised), holdings look-through (`max_holdings_age_days=90`, nested `max_depth=8`, range 1..32), metadata known by the decision time (late classification = fund). 22 dimensions (asset_class, sector, industry, country x3, region, currency x3, issuer, entity, market_cap, liquidity, factor, systematic/specific risk, bond issuer type, rating, maturity, duration, seniority, security). Unmapped weight goes to `Unknown/Unmapped`, never redistributed; each dimension must conserve total weight to `1e-9` (raises otherwise); `coverage_fraction = mapped/total`; stale holdings tagged.

### PRT-34 VWCE reference series, proxy splice, passive default
`portfolio/benchmark_reference.py:validate_vwce_reference_series` L707, `vwce_benchmark_series` L960, `load_passive_default_policy` L1070; contract ISIN `IE00BK5BQT80` (`benchmark_reference_contract.py`).
Fail-closed checks on the EUR Xetra listing `VWCE.DE`: yfinance provenance + checksum, identity, no FX re-conversion, `max_daily_move 0.25` (either price), accumulating class (any dividend or `adjusted/close` spread > `1e-6` = distribution counted twice), prices > 0, sorted unique dates. Benchmark series = VWCE own rows from splice date 2019-07-29; earlier levels = VWCE adjusted close at splice * `VWRL.AS` adjusted ratio to its splice row (proxy from 2012-05-22, ISIN `IE00B3RBWM25`; basis `proxy`, reconstructed PIT stamp). Passive default policy (`portfolio_policy_v1.yaml`) is `unavailable owner_approval_pending` until approved; `execution_allowed` must be false.


## Portfolio: ledger, valuation, performance, paper trading and paper bots, proposals (PRT)

Package `src/etf_cockpit/portfolio/`. Every output carries `execution_allowed=false`. TWR and MWR come only from `valuation.py`; `performance_series.py` reuses them. Missing evidence gives `unavailable` plus a reason, never a zero.

### PRT-40 Daily portfolio snapshot and flow classification
`portfolio/valuation.py:build_daily_portfolio_snapshots` L107-303, `classify_portfolio_flow` L100, `_event_totals` L572, `_dated_frame` L522 (`portfolio-valuation.v1`, calendar `XNYS`).
```
V(t) = cash + sum(qty_i*price_i) (qty 0 skipped; price finite > 0; one price per id) ; F(t) = sum(inflow) - sum(outflow)
r(t) = (V(t) - F(t))/V(t-1) - 1 ; pnl(t) = V(t) - V(t-1) - F(t) ; capital(t) = capital(t-1) + F(t) ; capital(0) = V(0)
```
Flow class: contribution|deposit|transfer_in -> in; withdrawal|transfer_out -> out; dividend|distribution; coupon|interest; fee|commission; tax; buy|sell|purchase|sale|trade|internal_transfer -> internal (no flow); else `unknown`.
Edge: amounts are non-negative magnitudes; unknown type or bad amount -> `flow_status=unavailable`, flow columns NaN. `V(t-1)=0`: r undefined, capital restarts. r kept only if `>= -1`. Rows with `available_at > decision cutoff` (or same-day, no timestamp; date-only cutoff = end of UTC day) are excluded with a reason. `snapshot_id = valsnap_ + sha256(date, prices, cash, securities, flow, statuses)[:24]`.
Feeds: [PRT-41..43], `benchmark_relative_diagnostics`.

### PRT-41 Time-weighted return
`valuation.py:link_time_weighted_return` L306-338, `expected_session_dates` L446.
`TWR = prod_{t=1..n}(1 + r(t)) - 1` (`geometrically_linked_daily_twr`). Needs >= 2 snapshots, every XNYS session between first and last date present (weekday set outside calendar range, fail closed), all statuses `available`, no r NaN or < -1, no duplicate dates; else `unavailable` (a gap is never one multi-day return). `summarise_portfolio_valuation_history`: TWR unavailable -> `unavailable`; MWR unavailable or availability not `timestamped` -> `partial`.

### PRT-42 Money-weighted return (XIRR, Modified Dietz fallback)
`valuation.py:calculate_money_weighted_return` L341-406, `_xirr` L647, `_modified_dietz` L747.
```
CF: start -V0 ; each later day -F(d) ; end +V_end ; solve sum CF_i*(1+x)^(-(d_i-d_0)/365) = 0 (bisection <= 200 it, tol 1e-13*sum|CF|)
MWR = (1+x)^(days/365) - 1 ; Dietz = (V_end - V0 - sum F)/(V0 + sum F_i*days_to_end_i/days)  (None if denominator <= 0 or < -1)
```
One sign change: bracket [-0.999999, upper doubling to 1e6]. More: 133-point grid over (-1, 1e6]; exactly one root (1e-6 apart) accepted, else Dietz with reason. Needs V0 > 0, days > 0, complete sessions.

### PRT-43 Performance series
`portfolio/performance_series.py:build_portfolio_performance_series` L118-351, `_metric_value` L558, `_convert_snapshots` L506, `_fx_total` L695.
Metrics: portfolio_value, net_invested_capital, investment_pnl, twr_index, twr_return, mwr_return, drawdown, cash_value, net_contributions, income, fees_tax, fx, benchmark. Ranges inception, YTD, 1M/3M/6M, 1Y/3Y/5Y, custom; aggregation day|week|month|quarter|year.
```
twr_index = 100*(1+TWR[range start..period end]) ; drawdown = index/running_max - 1 ; period pnl = sum of daily pnl (complete sessions)
FX: r' = (1+r)*rate(t)/rate(t-1) - 1 (rate EUR->ccy [DAT-09]) ; capital' += (capital(t)-capital(t-1))*rate(t) ; fx effect = sum V(t-1)*(rate(t)-rate(t-1))
```
Point status `available` | `partial` (missing sessions/valuations/timestamps) | `stale` | `unavailable`. `benchmark` = TWR of the cash-flow-matched VWCE shadow account [PRT-50]; needs reference `available`, `benchmark:ftse-all-world`, sha-256 `source_hash` lineage match, EUR output; else `unavailable`.

### PRT-44 Double-entry ledger invariants
`portfolio/ledger.py:Ledger._post` L265-378, `_validate_postings` L589, `_validate_balances` L630, `_validate_quantity_balances` L648, `reverse` L380, `cash_balance` L134, `post_corporate_action` L415.
```
entry valid iff >= 2 postings; Decimal finite >= 0; money posting: ccy [A-Z]{3}, exactly one positive side; per currency sum(debit) == sum(credit);
 per (instrument, lot) sum(quantity_delta) == 0; quantity-only posting: ccy None, 0/0, instrument, qty != 0; accounts exist in the entry's authority (paper|broker)
```
`posting` -> `posted` in one transaction; reversal must exactly invert (debit<->credit, qty negated); no update/delete API. `cash_balance` = sum(debit-credit) of entries whose `effective_at`, `settlement_at`, `recorded_at` (<= `known_at`) are all <= cutoff; no settlement date = not settled. Corporate action: split `delta = qty_before*(factor-1)` as quantity-only pair; cash (income|principal): `gross = amt*qty`, `net = net_amt*qty`, debit cash net, credit counter gross, debit tax `gross-net` (account required); other types raise. Violation -> `LedgerInvariantError`.

### PRT-45 Ledger replay, trial balance, FX cash conversion
`portfolio/ledger_projection.py:replay_ledger` L88-243, `_convert_cash` L246.
Included line: `effective_at <= as_of` and `recorded_at <= known_at` (default `as_of`), sorted (effective, entry, line). `qty(account, instrument, lot) = sum(quantity_delta)` (zero dropped). Cash `movement = debit - credit`: `book` all, `settled` if `settlement_at <= as_of`, `pending` if later, `unknown` if absent/unparsable. Trial row per (account, ccy): net = debits - credits -> debit_balance = max(net,0), credit_balance = max(-net,0); `trial_balance_balanced` iff debits == credits per currency. Replay does no pricing (`unpriced_instruments` lists holdings); unknown timing, lots and settlement stay explicit lists.
FX: `base_balance = book * rate` (Decimal) for the direct dated pair via `data/market_adjustments.py:derive_fx_cross` ([DAT-10]): `identity` (same ccy, 1), `available`, `conflicted`, `missing` (None, never 1.0). No base ccy -> no conversion.

### PRT-46 Statement reconciliation and reviewed adjustments
`portfolio/reconciliation.py:reconcile_imports` L237-479, `expected_postings` L482, `apply_source_adjustment` L535, `reverse_orphaned_source_entry` L644.
Visible source rows (`occurred_at <= as_of`, `decision_time <= known_at`, status accepted|correction; quarantined flagged) need a reviewer-approved mapping (distinct cash, position, clearing accounts). Expected postings: transaction = position +/-q vs clearing, `settlement_cash` on cash vs clearing; cash|transfer|fee|tax|income = `cash_amount` (0 -> error); fx = from/to amounts; opening lot = +q/-q; corporate_action and others -> error. Match iff the single unreversed entry `portfolio-import-<event_id>` has postings == expected. Discrepancies: `missing_account_mapping`, `source_without_ledger_entry`, `statement_ledger_mismatch`, `ledger_without_active_source`, `multiple_active_ledger_entries`, `invalid_source_timing`, `quarantined_source_evidence`.
Adjustment (reviewer + reason, one transaction): post the exact inverse of a mismatching or superseded entry, post the new entry, store immutable `portfolio_ledger_adjustment_v1` with `adjustment_hash = sha256(payload)`. Nothing is edited or deleted.

### PRT-47 Paper ledger integrity chain
`portfolio/paper_trading.py:PaperLedger._append` L2011, `_read_chain` L2226, `_verify_anchor` L2185 (`paper_ledger.v1`).
`event = {schema_version, account_id, sequence, event_type, occurred_at, payload, prior_event_hash}`; `event_id = paper_event_ + sha256(event)[:20]`; `event_hash = sha256(event)`; first prior = 64 zeros. Append-only JSONL, `fsync` per row, file lock. Read checks sequence == row index, schema, account, prior hash, recomputed hash. Head file `ledger.head.json` (sequence, hash, `anchor_hash`) must match the log head or trail it by one event; shorter or divergent log -> `PaperLedgerIntegrityError` (fail closed). State is a pure replay of events. Feeds [PRT-48..50, 54, 55, 57].

### PRT-48 Paper order, fill, cash and cost basis
`paper_trading.py:accept_proposal` L328, `record_fill` L810, `_apply_fill` L2463, `_apply_corporate_action` L2584.
```
value = q*price*fx ; buy: cash -= value+fee ; avg = (q0*avg0 + value + fee)/(q0+q) ; sell: cash += value-fee ; realised = value - fee - q*avg
order id = order_+sha256(account, proposal, |qty|)[:20] ; min qty 1e-8 ; default fee = order.fee*q/order.qty
```
Refused: proposal rejected/deferred/expired, shadow account, kill switch, pre-trade control denial, sell > position, cash < value+fee, fill > remaining, foreign ccy without FX, reused fill id with other terms (same terms = idempotent). Orders go accepted -> partially_filled -> filled|cancelled through `OrderLifecycle` (settlement lags `configs/settlement_v1.yaml`: US 1 day; XETRA, Euronext, Borsa Italiana, Oslo/OSE, LSE 2 days).
`ShadowCostPolicy(commission=0, adverse_bps=0, lot_size=1e-8)`: policy accounts require qty multiple of lot, fee `commission*q/order_qty`, EUR with FX 1, `price = ref*(1 +/- adverse_bps/1e4)` (buy +). Corporate actions replay inventory in effective-time order: `cash += q*dividend_per_unit*fx`, `q *= split_ratio`.

### PRT-49 Paper account snapshot
`paper_trading.py:PaperLedger._snapshot` L2736, `_update_equity_peak` L2821.
```
equity = cash + sum(mark*fx*q) (an open position without a mark -> equity, pnl, drawdown = None) ; pnl = equity - initial_cash - net_external_flows
twr_index *= equity/twr_base per complete valuation ; drawdown = index/max(peak, index) - 1
win_rate = #(trade_pnl > 0)/#trades ; payoff = mean(wins)/|mean(losses)|
```
Reconciliation status `frozen` when the incident journal is frozen or unreadable.

### PRT-50 Benchmark (VWCE) shadow account
`paper_trading.py:record_shadow_flow` L1710-1882, `_apply_shadow_flow` L2528.
Each external flow of the active account is mirrored; entry session = first session >= flow date, trade at the OPEN of the first session > flow date (same-day price never used):
```
contribution: price = open*(1+adv) ; qty = floor((cash + amount - commission)/(price*fx)/lot)*lot
withdrawal when cash < amount: price = open*(1-adv) ; qty = ceil((amount - cash + commission)/(price*fx)/lot)*lot (> units -> error)
```
Needs a verified VWCE series (`source_hash` match, `known_at` <= cutoff), same cost-policy digest as the active account, matching active-flow event, EUR FX 1, no backdated chronology. Forward path: observed open known at fill time; none -> recorded `missed` flow, cash stays uninvested. Feeds [PRT-43], [PRT-57].

### PRT-51 Paper bot target weights (stage A)
`portfolio/paper_bots.py:_build_decision` L984-1214, `_engine_sleeve_weights` L1226; `configs/paper_bots_v1.yaml` (EUR 40000, contribution 0, benchmark `VWCE`/`VWCE.DE`, `max_snapshot_age_hours 24`).
Eligible: asset type in ETF|STOCK|EQUITY_CERTIFICATE, `research_promotion_allowed`, `analysis_status=complete`, freshness ok|fresh, unique integer rank (sorted by rank, id); an unverifiable field makes the whole decision `unavailable`. VWCE price must be fresh and EUR.
```
B0: {VWCE: 1}, decides once      B1: top_n 10, weight 1/n (fewer eligible: 1/n of those; none: VWCE 1), every 1 month
B2: VWCE 0.8 + 0.2/n over first 5 with action CANDIDATE_BUY (none: VWCE 1), every 3 months      B3: as B2, every 6 months
```
Record `paper_bot_decision.v1` (targets, `prices_used`, snapshot and lineage hashes).

### PRT-52 Cadence, forward-only rule and historical replay
`paper_bots.py:run_paper_bots` L103, `_cadence_due` L507; `portfolio/paper_bots_replay.py:run_historical_replay` L33.
`due = first_month is None or (B0: offset == 0; else offset >= 0 and offset % rebalance_every_months == 0)`, offset in calendar months from the bot's first `available` decision; bad cadence = not due. Forward recorder: tz-aware `as_of` on the current UTC day (<= now + 5 min), readiness [PRT-56] passes, stored score run bound by snapshot hash, one decision per bot per month. Replay runs the same rules over stored score runs (first verifiable run per month, baseline score version pinned), reconstructed prices, strict survivorship preflight; stored in a separate store labelled "conditional historical simulation", never forward evidence.

### PRT-53 Challenger bots B2-o and B1-r
`paper_bots.py:optimiser_challenger_engine` L1251; `portfolio/paper_bot_challengers.py:build_challenger_engines` L48, `_ranker_scores` L119.
B2-o = B2 with `sk_min_cvar` sleeve weights (skfolio via `portfolio/optimiser.py:PortfolioOptimiser`, last 252 EUR adjusted-return rows known by the cut-off, `cash_weight=0.8`, `max_weight=0.2`): weights must cover exactly the chosen ids, finite, >= 0, sum to 0.2 within 1e-6, then rescale; else `NO_NEW_TRADE`. B1-r = B1 ranked by `gbdt_rank_63` ([MOD-22], 63-day horizon, PIT panel of feature vintages known by the cut-off): score desc, then rank; unscored not ranked; none -> `NO_NEW_TRADE`. Missing package = unavailable; no fallback.

### PRT-54 Paper bot order plan (stage B sizing)
`portfolio/paper_bots_execution.py:_plan` L1023, `_sizing_price` L979, `_apply_position_cap` L1176, `_apply_group_caps` L1211 (`paper_bots_execution_v1.yaml`).
```
V = cash + sum(held*eur_price) ; q* = floor_lot(w*V/(price*(1+adverse_bps/1e4)), 1) ; trade iff |dq|*price >= max(500 EUR, 0.01*V) (exits sold in full)
caps (share of V): broad ETF none; narrow ETF 0.20; unknown class 0.20; stock entry 0.08, trim to 0.08 above 0.12; sector 0.30; country 0.30 (buys cut, lowest weight first; held never sold for group caps)
```
Sizing price = last close known at the decision, <= 5 days old, never the decision-day close, split-scaled. Unpriced held instrument -> plan `unavailable`. Intents: sells, then buys by target weight desc.

### PRT-55 Paper bot fill rule, friction gate, retries
`paper_bots_execution.py:_attempt` L1504, `_run_intents` L1280, `_rule_friction_gate` L1409, `_cost_policy` L483.
```
fill at the OPEN of the first benchmark-calendar session strictly after the decision (clock 15:20 UTC); price = open*(1 +/- adverse_bps/1e4); fee = flat commission
adverse_bps = (spread + slippage + fx + gap) * opening-session multiplier (`costs.yaml`, 1000 EUR reference order); no market impact
friction gate (`signals/friction_edge.py:evaluate_friction_gate`): required = max(0, total_cost_bps - spread_bps) + spread_bps (top of range if known) + 25 uncertainty; place order iff 150 expected benefit - required > 0 (config `rule_expected_benefit_bps`, `rule_uncertainty_bps`; absent -> `benefit_unavailable`, no order)
```
Misses are recorded, never filled: no bar, zero volume, price unknown at fill time, split on session, FX unavailable, cap reached, policy refusal ([PRT-58]), cash. Buys retry <= 3 sessions (deferred while sale proceeds unsettled, then cut to affordable lots >= 500 EUR); remainder carried <= 5 sessions; 5 days without data = outage; proposal valid 7 days; fill id deterministic; delisted holdings sold at the last close.

### PRT-56 Data-readiness launch gate
`portfolio/paper_bots_readiness.py:evaluate_readiness` L367, `_evaluate_date` L568, `paper_bot_readiness_failure` L395; `configs/data_readiness_v1.yaml`.
No replay or forward bot starts unless every decision date (every 5 benchmark sessions) passes all 8 checks (any exception = FAIL): `scored_run`; `pit_membership`; `index_coverage` (covered/members >= 0.95); `universe_counts` (scoreable stocks >= 200, ETFs >= 10, score in [0,10]); `family_completeness` (admitted with every headline-weight family present and fresh >= 0.90); `prices` (admitted priced <= 5 business days old >= 0.99); `fx` (EUR rate for each foreign ccy); `gate_results` (0 rows without per-gate list). Interval: VWCE priced on >= 0.99 of sessions.

### PRT-57 Paper bot performance report
`portfolio/paper_bots_report.py:build_track_report` L102, `_metrics` L426, `_uncertainty` L522.
Per bot vs the VWCE shadow [PRT-50]: TWR, benchmark TWR, MWR, excess return, `relative_wealth = W/W_bench - 1` (aligned dates and flows only), `max_drawdown`, `pnl = V - sum F`, `turnover = traded / mean(V)`, `costs = fees + spread_slippage`, filled/missed counts. Verdict: complete calendar months only (first and current month dropped), `paired = (1+r_bot)/(1+r_bench) - 1`, needs >= 9 months (`minimum_months 6`, `MINIMUM_OBSERVATIONS 9`), AR(1)-adjusted Student-t interval at 0.95 (`validation.inference.mean_inference`): lower > 0 "Advantage confirmed at the interval level (not proof of skill)"; upper < 0 "Underperformance confirmed ..."; else "Unconfirmed advantage".

### PRT-58 Proposal decision policy
`portfolio/proposal_policy.py:build_proposal_decision` L174-317, `_resolve_authority` L496 (`proposal-policy.v1`, `proposal.v1`; `configs/authority_matrix.yaml`).
Gates (missing = fail): `optimizer_output`, `portfolio_state`, `data_freshness`, `model_confidence`, `liquidity`, `cost`, `concentration`, `account_authority`, internal `event_risk` [PRT-60], `friction_edge` (pass iff status pass and propose). Strategy, model and account capability must be registered, enabled, at the declared stage; lowest stage wins.
```
delta = round(target - current, 8) ; first match: gate fails | stage not shadow_proposal/paper | |delta| > min(max_quantity_delta) | approvals missing -> manual_review
 | delta = 0 -> no_trade | else proposal_ready (allowed, quantity_delta = delta)
```
Paper capabilities (`strategy:paper_portfolio`, `model:paper`, `broker:paper_portfolio`): `max_quantity_delta 10000`, approval `paper_simulation_review`. `proposal_id = proposal_ + sha256(input)[:20]`; alternatives no_trade, defer, reduce (delta/2), manual_review; immutable JSON re-verified against current authority and gate-policy checksums. Review report (`review_reports.py`): buy|add|add_candidate -> `consider_increase`, sell|trim|trim_candidate -> `consider_decrease`, blocked, manual_review, no_trade -> `manual_review`.

### PRT-59 Held-position near-hurdle state
`proposal_policy.py:map_opportunity_decision_state` L441.
`ret = mark/cost_basis - 1 - friction`; if `|expected_net_excess - hurdle| <= max(hysteresis, friction)` and `ret <= hurdle` and state in {CANDIDATE_BUY, POSITIVE_BUT_INSUFFICIENT_MARGIN, HOLD_NO_TRADE} -> `HOLD_NO_TRADE`. Not held: unchanged. Invalid input (non-finite, cost or mark <= 0, friction outside [0,1)) -> `SOURCE_UNAVAILABLE`.

### PRT-60 Event blackout control
`portfolio/event_controls.py:evaluate_event_control` L52, `verify_event_control` L97; `core/event_policy.py:EventBlockPolicy`.
Explicit policy only (defaults: types earnings, high_risk; risk high, critical; `pre_minutes = post_minutes = 0`). Events known by the decision time for the instrument; blackout window date-precision `[day 00:00 local - pre, day+1 00:00 local + post)`, timed `[t - pre, t + post]`. Status `blocked`, `clear`, `evidence_unavailable` (calendar missing: blocks), `context_only` (no policy: never blocks). Checksummed, replay-verified. Not an investment signal.

### PRT-61 Portfolio calendar, cash flows and maturity ladder
`portfolio/calendar.py:build_portfolio_calendar` L99, `_action_cash_flow` L545, `_terms_cash_flows` L590; `portfolio/maturity_ladder.py:build_portfolio_maturity_ladder` L13.
Facts known by `decision_time` only. `amount = amount_per_unit * quantity` converted by the cutoff FX cross [DAT-09]; FX or amount missing -> `None` + reason, never 1.0 or 0. Status estimated (rev 1), revised, confirmed (certified bond terms); conflicting action sources -> `None` amount. Bonds without terms project no flows. Calendar `unavailable` (nothing), `partial` (any warning), `available`.
Ladder: held bonds' income and maturity_proceeds flows grouped by exact (payment_date, type, ccy); sum only if every flow has an amount; totals `available|partial|unavailable`; exposure by issuer, country, currency; duration, rating, sector always `unavailable`.

### PRT-62 Candidate portfolio analysis (sandbox)
`portfolio/sandbox.py:analyse_candidate` L297-422, `_constraint_results` L559 (`portfolio_sandbox.v1`).
```
drift = target - current ; notional = drift*analysis_notional_eur ; |drift| > hard (default 0.10) above_hard_band ; > soft (0.05) above_soft_band
effect: unsupported -> inapplicable ; |drift| <= 1e-6 no_change ; <= soft inside_no_trade_band ; else increase|decrease
violated iff target > min(universe max_weight, max_single_etf_weight) or group target sum (sector|region|theme) > max_*_weight
```
Bands per instrument from `configs/portfolio_targets.yaml`. Also exposure tables, `estimate_rebalance_cost`, overlap, `source_stale` (holdings checksum or revision changed: values recomputed). Never an order.

### PRT-63 Paper outcome maturity (net return vs benchmark and cash)
`portfolio/paper_trading.py:PaperLedger.mature_outcome` L1058-1207; `mark` L1306; `apply_corporate_action` L1344.
```
per fill f (q_f, p_f, fx_f, time t_f) of one filled order, over the instrument's corporate actions a with t_f < t_a <= matured_at, in time order:
  dividends += q_f*factor_f*cash_dividend_per_unit_a*fx_a ; factor_f *= split_ratio_a
quantity = sum(q_f*factor_f) ; entry_value = sum(q_f*p_f*fx_f) ; fees = sum(fee_f) ; entry_price = entry_value/quantity
gross = dir*(adjusted_close*exit_fx*quantity + dividends - entry_value)/entry_value   (dir = +1 buy, -1 sell)
net = gross - fees/entry_value ; excess_vs_benchmark = net - benchmark_return ; excess_vs_cash = net - cash_return
```
Params: `horizon_days` integer 1..3650 (default 20); needs order status `filled` and matured_at >= last fill + horizon_days. `adjusted_close` = close of the maturity session on its own day (no later back-adjustment: splits and dividends are counted from the ledger, so a later vintage would count them twice); fills with fx != 1 need `exit_fx_rate`. Rounding: quantity, entry price, fees, dividends 8 dp; returns 12 dp. `outcome_id = outcome_ + sha256(account, order, close, benchmark, cash, horizon, source_checksum[, exit_fx])[:20]`; same evidence again returns the stored outcome, different evidence raises. `mark` appends `position_marked` (price = adjusted_close > 0, FX explicit or the position's, `price_basis=adjusted_close`); `apply_corporate_action` appends split_ratio > 0 and `cash_dividend_per_unit` >= 0 with FX (id given, else `action_` + sha256(terms)[:20]; same id with other terms raises). Feeds: `outcomes()`, [PRT-49].

### PRT-64 Paper bot price book, corporate-action sync, delisting sale
`portfolio/paper_bots_execution.py:PriceBook` L142-400, `_sync_corporate_actions` L833-905, `_liquidate_delistings` L908-962.
Price book: one bar per (instrument, date), a duplicate makes the book unusable; sessions = dates of the benchmark (VWCE) bars; a bar is visible only if its `known_at` <= the cutoff (missing or naive stamp = unavailable); `observed_open` returns the latest observation known by the cutoff and None when two observations of the same `known_at` differ in open, close, volume, currency, dividends, splits, actions_evidenced, symbol, source or provider. A bar needs `actions_evidenced = true` and finite `dividends`, `stock_splits` >= 0, else error `corporate_actions_unaccounted` (fail closed).
```
split_scale(inst, day) = prod(stock_splits of bars dated after day)           (undoes the provider's later split adjustment)
ledger_bar: open, high, low, close, dividends  *= split_scale(inst, bar date)   (nominal units; adjusted_close is never a mark)
split_ratio_between(inst, (start, end]) = prod(stock_splits); error if a split's available_at is later than the sizing or fill time
```
Sync: for each instrument ever filled, bars from its first fill day to the earlier of the `through` day and the day before the cutoff date; ratio = stock_splits or 1; `dividend = nominal dividends * ratio` (provider dividends on a split day are per post-split unit, the ledger credits prior-close units first); recorded at ex-date 00:00 UTC through `apply_corporate_action` (id `botaction_`+hash; source `paper_bot_provider_actions_gross`: gross cash, no tax or withholding); `fx = 1` without dividend, else EUR per unit of the bar currency at that time (missing = error); a bar whose `available_at` is later than min(through, cutoff) is skipped, or an error when `through >= cutoff`. On a split, earlier non-observed buys must satisfy `fill price/(1 + adverse_bps/1e4) = nominal open` within relative 1e-8, else error `legacy fill price basis unverified`.
Delisting (replay track only): per delisting, sync actions to that time, then sell the full held quantity at the last close as its own decision through the guarded order path (`_attempt`, final session, no settlement wait); order-value limits may split the sale into several intents; failure keeps the position with a warning; completion writes a `delisting_liquidation_complete` marker.


## Backtest, trading controls, validation protocol, governance, operations (BKT/TRD/VAL/GOV/OPS)

Backtest package `src/etf_cockpit/backtest/`: local research replay, `is_execution_evidence=False`, `execution_allowed=false`. Prices: adjusted close converted to EUR per session via point-in-time FX ([DAT-09], [DAT-10]); no forward-fill, no zero-fill.

### BKT-01 Backtest input gate and universe
`backtest/engine.py:run_backtest` L1653-1840, `_price_pivot` L635, `_exclude_late_listed_short_history` L215, `_point_in_time_membership_verified` L268.
Pivot adjusted_close (date x etf_id; non-finite or <=0 price -> `BacktestDataUnavailableError`). Columns = enabled universe ids with history, minus late listings (`count < MIN_INSTRUMENT_HISTORY_SESSIONS=260` AND first_seen > window start AND still trading at window end; delisted names stay). Only rows where all columns are observed are kept (`missing_observation_rows` counted, never filled). `len(pivot) < 260` -> fail closed `not_enough_data`. `survivorship_label = conditional_historical_simulation` unless membership evidence is `point_in_time_verified` (source_id, 64-hex `dataset_sha256`, `includes_delisted=true`, coverage spans window); else full_history_simulation. No target weights -> equal weight.
### BKT-02 Daily event loop and execution timing
`backtest/engine.py:run_backtest` L2223-2691 (config `backtest_default.yaml rebalance_frequency_days: 21`, `initial_value_eur: 10000`).
Strategies (7): buy_and_hold, equal_weight, momentum_only, trend_only, quality_only, quality_momentum, signal_strategy. `start_index = 220`; rebalance sessions `i in range(220, n, 21)` with `i+1 < n`. Per session `i > 220`, per strategy: `r_p = sum(w_j*r_j)` over drifted weights ([BKT-03]); `E_i = E_{i-1}*(1+r_p)`; if the pending order executes on this date `E_i = max(E_i - cost_eur, 0)`; NaN equity stops that path. Order of one rebalance at close of session `i` (signal day): (1) features/signals from data known at `i` only (`history = eur_pivot[:i+1]`); (2) target weights per strategy; (3) fill on session `i+1` at the adjusted close (`execution_delay_sessions=1`, `same_bar_execution_avoided`); (4) the signal-day return stays with the old weights; new weights hold from the next session. Notional = `E_i * max(0, 1 + r_exec)`.Feeds: [BKT-10], [BKT-15].

### BKT-03 Value-weighted drift to execution
`backtest/engine.py:_drift_to_execution` L575.
`r_exec = sum_{w_j!=0} w_j*r_j` ; `w_j' = w_j*(1+r_j)/(1+r_exec)` (cash weight stays flat, sum w < 1 = implicit cash). Any active NaN return -> weights unchanged, return NaN. `r_exec <= -1` -> unchanged weights.

### BKT-04 Baseline strategy weights
`backtest/benchmarks.py:target_weights` L19, `equal_weights` L33, `momentum_weights` L37, `trend_weights` L48, `long_only_top_n_weights` L59, `assert_long_only` L80.
```
target: config.targets weights reindexed to columns, /sum ; sum=0 -> equal 1/N ; negative/non-finite -> ValueError
momentum: needs >=181 rows else equal. mom = 0.4*(P/P[-61]-1) + 0.4*(P/P[-121]-1) + 0.2*(P/P[-181]-1)
          top max(1, N//2) by mom, equal weight 1/count, ties by id, NaN excluded
trend: needs >=200 rows else target. active = P_last > mean(last 200); w = target*active / sum ; none active -> all 0 (cash)
quality_only / quality_momentum: signals.quality_momentum:quality_momentum_weights(evidence at cutoff, mode)
```
`assert_long_only`: weights finite, >= -1e-12, sum <= 1+1e-9 else ValueError. buy_and_hold target = its own drifted holdings (never trades after the start).

### BKT-05 Signal strategy weights (live pipeline replay)
`backtest/engine.py:_signal_weight_action` L1533, `_next_signal_weights` L1552; `signals.signal_pipeline:generate_signals` (publish=False, run_id `backtest_<date>`).
Held weights come from drifted `actual_weights`. Blocked signals (`blocked_by`) are skipped. Action map: `sell` -> sell; `trim`/`trim_candidate` -> sell if suggested_new_weight == 0 else trim; `buy`/`add`/`add_candidate` -> add; else hold. Update: sell -> 0; add if `0<=s<=1` and `s > w` -> `w=s`; trim if `s < w` -> `w=s`; invalid s -> keep. If `sum > 1`: only additions shrink, `added*min(1,(sum-1)/added)`. Holds are never resized. `ai_added_value` = [BKT-15].

### BKT-06 Minimum-trade no-trade band
`backtest/engine.py:_apply_minimum_trade_band` L533 (`risk_limits.yaml portfolio_limits.min_trade_value_eur: 100`; run arg `min_trade_value_eur=None` uses config, 0 opts out).
`skip_j = |t_j - c_j| > 1e-12 AND |t_j - c_j|*notional < min_trade_eur AND NOT full_exit` (`full_exit`: target 0, current != 0, always sold). Skipped keeps current weight; if sum > 1 after skips, buys scale by `max(0, total_buy - surplus)/total_buy`; repeat until no order falls under the band (<= N+1 passes). Not applied to buy_and_hold.

### BKT-07 Capacity (participation cap) limits
`backtest/engine.py:_apply_capacity_limits` L440, `_adv_by_instrument` L600; `portfolio/costs.py:fill_feasibility` L620, `average_daily_value_eur` L544.
Active when `enforce_capacity` (yaml `enforce_capacity: true`) and volume exists. Per order `order_eur = notional*|delta|`; `day_capacity = volume_shares*raw_close_eur*participation` (`participation = clip(costs.yaml cost_model.max_participation_rate = 0.1, 0, 1)`); `order <= capacity` -> full fill else partial fill `fillable = day_capacity`, remainder cancelled at session end (`cancelled_at_session_end`), `days_to_fill = 1 + ceil((order-capacity)/(ADV*rate))`. No volume/price, FX unavailable, zero rate -> `no_fill_*` (fail closed, no midpoint fill). ADV = 20-session mean of volume*raw close*FX up to the signal session (>= half the window observed else None; zero-volume day counts 0). Unfilled sells scale buys: `keep = max(0, total_buy - sell_shortfall)/total_buy`.
### BKT-08 Trade cost path and initial purchase
`backtest/engine.py:run_backtest` inner `trade_cost` L2074, initial allocation L2114-2160; `portfolio.costs:estimate_rebalance_cost` (costs.yaml: commission 1.00 EUR, spread 8 bps, slippage 5 bps, impact_coefficient_bps 25, max_participation_rate 0.1, uncertainty_multiplier 1.25, model_version `execution-cost-v1`).
Modelled regime: `cost_eur = estimate_rebalance_cost(notional, |dw| per instrument, stress_multiplier, ADV, conservative tier for equity certificates)`; legacy regime: `cost = notional * sum|dw| * bps / 10000` with bps=13 (`transaction_cost_bps`). Initial buy: `scale = V0/max(V0 - cost, 1e-12)`; if `sum(held)*scale > 1` then `scale = 1/sum(held)`; `w0 = purchase*scale`; `E0 = max(V0 - cost, 0)`; E0 = NaN if a held name has no EUR price at the start. Costs: `turnover += sum|dw|`, `cost_drag += cost_eur`.

### BKT-09 Cost regimes and qualification
`backtest/engine.py:run_backtest_cost_regimes` L2875, `load_backtest_realism_settings` L421.
Three runs of the same strategy: `modelled_default` (the only qualifying regime), `legacy_flat_override` (13 bps), `conservative_stress` (modelled costs x `stress_cost_multiplier` = 2.0, `max(stress, 1+1e-9)`). Defaults if yaml unreadable: 13.0, 2.0, enforce_capacity true. Qualification blockers: `cost_regime_*_is_not_the_qualifying_regime`, `capacity_not_enforced`, `liquidity_evidence_unavailable`, `fx_unavailable_instruments_unfillable`; `qualifying_cost_regime = no blockers`. `legacy_override_qualifies = false`.

### BKT-10 Performance metrics (return, risk, ratios)
`backtest/metrics.py:performance_metrics` L506-609, `_adjacent_log_returns` L668, `_infer_periods_per_year` L457.
```
returns r_t = ln(E_t/E_{t-1}) over adjacent valid (>0) observations (a gap is never bridged)
years = max(last_pos - first_pos, n_returns)/252 ; CAGR = (E_last/E_first)^(1/max(years,1e-9)) - 1
vol = std(r, ddof=1)*sqrt(ppy) ; Sharpe = mean(r)*ppy / vol (rf = 0, zero target) ; vol <= 1e-12 -> None
downside = sqrt(mean(min(r,0)^2))*sqrt(ppy) over ALL obs ; Sortino = mean(r)*ppy / downside ; 0 -> None
IR = mean(r - r_bench)*ppy / (std(r - r_bench)*sqrt(ppy)) ; needs >=2 aligned, TE > 1e-12
Calmar = CAGR/|maxDD| (None when no drawdown)
```
ppy: daily median gap <= 5 d -> 252; weekly 52, monthly 12, quarterly 4, annual 1; irregular -> None. Non-daily or gappy daily series use calendar years (days/365.25), label `annualisation_basis`. Fewer than 3 valid points, <2 returns or duplicate index -> metrics None with `unavailable_reason`, never 0. Ruin (any value <= 0 after a positive start): cagr -1, max_drawdown -1, calmar -1, Sharpe None.
Feeds: [BKT-13], [BKT-14].

### BKT-11 Max drawdown and worst drawdown window
`backtest/metrics.py:max_drawdown` L14, `_worst_drawdown_window` L157.
`DD_t = E_t / max_{s<=t} E_s - 1`; `maxDD = min(0, min DD)`; any value <= 0 -> -1.0. Window: peak position to trough position of the worst DD (duration = sessions inclusive and calendar days).

### BKT-12 Tail, concentration and payoff diagnostics (descriptive)
`backtest/metrics.py:tail_event_diagnostics` L24 (`historical_tail_diagnostics.v2`), `_payoff_diagnostics` L680, constants `MIN_STRESS_OBSERVATIONS=20`, `CONCENTRATION_THRESHOLD=0.5`, `STRESS_QUANTILE=0.75`.
Descriptive only, no gate: worst 1/5/10-day compounded return; longest negative run; loss concentration = `min(1, sum(5 worst losses)/sum(all losses))` (flag >= 0.5); losses in high volatility (20-session std >= its 75th percentile). Payoff: hit_rate = wins/nonzero; payoff_ratio = avg_win/avg_loss; EV = hit*avg_win - (1-hit)*avg_loss; profile label trend-like / mean-reversion-like / mixed from hit rate, payoff and skew; `negative_payoff_asymmetry` if payoff < 0.75. Needs >= 20 nonzero returns, else None.

### BKT-13 Probabilistic Sharpe and Sharpe noise margin
`backtest/engine.py:_probabilistic_sharpe` L2928, `_sharpe_noise_margin` L2943, `_log_equity_returns` L2923.
```
SR_d = mean(r)/std(r) (daily) ; PSR = Phi( (SR_d - SR_bench_d) * sqrt(n-1) / sqrt(max(1 - skew*SR_d + (kurt-1)/4*SR_d^2, 1e-9)) )   # kurt = excess kurt + 3
margin = SR_annual - Phi^-1(1 - 1/(trials+1)) / sqrt(n-1) * sqrt(252)   # trials = 7 strategies; "not a probability and not a deflated Sharpe"
```
n < 4 or std <= 1e-12 -> None. Skew/kurtosis are pandas sample estimates.

### BKT-14 Overfitting proxy and backtest quality label
`backtest/engine.py:_pbo_probability_proxy` L2964 (`PBO_METHOD="4-fold rank proxy, no purge; not CSCV"`), `_overfitting_warning` L3043, `_backtest_quality_label` L3066.
```
PBO: log returns of the 7 strategies split in 4 folds; for each of C(4,2)=6 in-sample fold sets pick best in-sample Sharpe, rank it out-of-sample (method min); fail if rank > (7+1)/2 ; PBO = fails/total ; < 20 returns -> 1.0
stability (needs >= 40 returns): positive_folds = folds with Sharpe>0 ; doubled-cost final = F - sum_k cost_k*F/E_at_trade_k ; survives = doubled_final > start value
  stable: positive_folds>=3 AND survives ; mixed: positive_folds>=2 OR survives ; else fragile ; <40 returns -> insufficient_history
warning: PBO>=0.66 high_overfitting_risk ; PBO>=0.33 or stability in {fragile,mixed} review_required ; else no_material_warning_in_local_proxy
quality: rebalances<3 low ; stable and PBO<=0.33 medium ; stable|mixed and PBO<=0.66 medium ; else low ; report quality = medium only if every signal_strategy row is medium
```
Fold Sharpe = mean/std*sqrt(252), 0 if n<2 or std<=0.

### BKT-15 Comparators and "AI added value"
`backtest/engine.py:ai_added_value_vs_baseline` L295, `run_backtest` inner `vwce_comparator` L2772; `benchmarks.py:investable_comparator_summary` L146, `investable_comparison` L91.
`ai_added_value = calmar_signal > calmar_momentum_only + 0.03*|calmar_momentum_only|` (non-finite -> False). VWCE comparator: bench bought at start through the same capacity and cost path, `final = invested*(B_last/B_first) + (V0 - cost - invested)`; no benchmark/volume/fill -> `status unavailable` with reason. Fixed baselines `QV=quality_only`, `QVM=quality_momentum`, `v3=signal_strategy` (only if signal formula versions observed == repo score-engine-v3 identifier), `top_n_long_only=momentum_only`; a strategy that never held a position is `unavailable`, never an all-cash number. Cash row = nominal V0 (no interest). Long-short spread is `research_only_not_investable`.

### BKT-16 Event-driven order replay
`backtest/event_engine.py:EventDrivenBacktest.replay` L410, `_fill_active_orders` L486, `_market_crosses` L589, `_fill_price` L596, `_priority` L327.
Sort key `(timestamp, priority, sequence, id)`; priority cancel/expiry 0 < market 1 < signal 2 < target 3 < proposal 4 < order 5, so a bar is consumed before orders of the same timestamp (no same-bar fill). Each event needs an identity-certified calendar for its instrument and an open/auction phase, else `EventReplayError`. A bar fills active orders only if `order.timestamp < bar.timestamp`: market orders always cross; limit buy if `low <= limit`, sell if `high >= limit`. Price: market = bar open; limit buy `min(limit, open)`, sell `max(limit, open)`. Quantity `min(remaining, bar.available_quantity left)` in order of submit time, sequence, arrival. States accepted -> partially_filled -> filled | cancelled | expired. `ledger_hash = sha256(canonical JSON of events + market inputs)`; `execution_allowed=False`.

### TRD-01 Pre-trade controls (independent, fail-closed)
`trading/pre_trade_controls.py:PreTradeControls.evaluate_order` L95-278, `_current_exposure` L683, `_daily_turnover` L726; limits `configs/pre_trade_limits_v1.yaml` (`pre_trade_limits.v1`): `max_order_value 10000`, `max_position_exposure 25000`, `max_daily_turnover 50000`, `allowed_instruments [VWCE]`, `cancel_open_paper_orders_on_kill_switch true`, `max_override_ttl_seconds 3600`. Decimal maths.
```
order_value = |qty_delta| * execution_price * fx_rate            (fees excluded; qty 0, price<=0, fx<=0 -> block order_state_unknown)
exposure_now = qty*mark_price(else average_cost)*mark_fx  +  sum(remaining*price*fx of open BUY orders)   # pending sells do not reduce it
proposed_exposure = max(0, exposure_now + order_value if buy else exposure_now - order_value)
turnover_now = sum value of order_accepted events dated today UTC (paper path, cancelled included) | supplied (read_only path)
```
Block order (first failure returns, audited as `order_blocked`): limits config invalid/missing (`limits_config`) -> kill switch active -> path not in {paper, read_only} -> broker_state not current (`as_of` == evaluation instant) or not fully `reconciled` (connected, no breaks) -> read_only without broker_state -> then checks in order: `sell_quantity_within_holding` (sell <= held - open sells), `allowed_instruments`, `max_order_value` (<=), `max_position_exposure` (buys only, <=), `max_daily_turnover` (turnover_now + order_value <=). Short positions or missing positions/open orders/turnover -> block. `execution_allowed` always False.

### TRD-02 Overrides, kill switch and audit chain
`trading/pre_trade_controls.py:grant_override` L280, `_find_override` L496, `activate_kill_switch` L343, `_read_events` L546.
Override = one order, one control, one use: control in {max_order_value, max_position_exposure, max_daily_turnover, allowed_instruments}; maker != checker; expiry in the future and `<= max_override_ttl_seconds` (3600 s); unique override_id; valid when `granted_at <= now < expiry`, not used/expired, scoped to proposal (and instrument when given); re-checked under the file lock before the `override_used` event. Kill switch persists until `kill_switch_cleared`; activation cancels all non-terminal paper orders (fallback cancel-all if limits unreadable). Journal `audit.jsonl` (`pre_trade_controls_audit.v1`): sha256 hash chain, first prior hash = 64 zeros; gap or mismatch -> `PreTradeControlError`.

### TRD-03 TCA slippage and cost attribution per fill
`trading/tca.py:TCACalculator.calculate` L80-282 (schema `tca_attribution.v1`; read-only, `execution_allowed=False`).
```
dir = +1 buy, -1 sell ; reference = benchmark decision_price, else benchmark reference_price, else order execution_price (source paper_order_execution_quote)
realised_slippage = dir * qty * (fill_price - reference)         # currency units, positive = cost
realised_total    = realised_slippage + fee                        (same fee/fill currency, else None)
delay_cost  = dir * qty * (arrival_mid - decision_price)
spread_cost = qty * arrival_mid * arrival_spread_bps / 20000      # half-spread
impact_cost = realised_slippage - delay_cost - spread_cost         # residual; component sum reconciled with rel 1e-10 / abs 1e-8
realised_cost_bps = realised_total / (qty * reference) * 10000
estimated_total = forecast_total * fill_qty / order_qty ; variance = realised_total - estimated_total
```
Forecast total: `total_cost_eur`, else `order_value_eur*total_cost_bps/10000`. Benchmark used only if decision_time <= arrival_time <= fill time and available_at <= fill time, else limitation text. Qty/price must be >0, fee >=0. Missing parts stay None with `benchmark_limitations`; never zero.

### TRD-04 Completed-fill cost calibration
`trading/tca.py:calibrate_completed_fills` L288.
`calibration_eligible = completed_order AND realised_cost_bps != None` (order status filled, filled_qty + 1e-8 >= qty, fill completes order). `mean_realised_cost_bps = mean(samples)`; calibration source is `imported_broker_fill` only when broker fills exist, else `unavailable_no_broker_fills`. No samples -> None `no_completed_fills_with_known_cost`.

### TRD-05 Cash reservation and buying power
`trading/cash_reservation.py:CashReservationService.reserve` L150, `available_buying_power` L199, `record_fill` L401, `_reservation_amount` L500.
```
reserved_amount (buy) = remaining_qty * limit_price + fee_estimate * remaining_qty/original_qty ; sell = 0
buying_power = cash_balance - sum(reserved at as_of, replayed from lifecycle journal) - unavailable_unsettled
fill: buy_commitment = max(0, -cash_change) ; sale_credit = max(0, cash_change)
unavailable_unsettled: pending (settlement_date None or > as_of date) or unconfirmed commitments; sales credit blocked until settled; buys not yet in the cash source's projected fills are deducted
```
Reserve fails with `InsufficientBuyingPower` if amount > available. Journal and projection conflict, unverifiable times or missing history -> `CashReservationError` (fail closed). Decimal.

### TRD-06 Order lifecycle state machine and fill accounting
`trading/order_lifecycle.py:OrderLifecycle` (`ALLOWED_TRANSITIONS` L56, `reserve_order` L253, `record_fill` L669, `_settlement_at` L885); `core/config.py:SettlementConfig.settlement_date` L342; `configs/settlement_v1.yaml`.
States: DRAFT -> APPROVED -> RESERVED -> SUBMITTING -> ACKNOWLEDGED -> PARTIALLY_FILLED -> FILLED; also CANCEL_PENDING, CANCELLED, REJECTED, UNKNOWN, RECONCILIATION_REQUIRED. Terminal: FILLED, CANCELLED, REJECTED (no exits). Exact exit table: `ALLOWED_TRANSITIONS` L56 (UNKNOWN exits only to RECONCILIATION_REQUIRED, which only loops). `reserve_order` runs DRAFT->APPROVED->RESERVED in one `BEGIN IMMEDIATE` transaction with idempotency key (same key + different terms -> `IdempotencyConflict`) and reserves cash [TRD-05]. Fill states only through `record_fill`/`reconcile`: `fill <= remaining`; `cash_delta = -(qty*price*fx + fee)` buy, `+(qty*price*fx - fee)` sell; a fill that would take buying power < 0 is refused. Settlement date = trade date (venue-local, `DEFAULT_VENUE_TIMEZONES`) + N weekdays; N from `settlement_v1.yaml`: XETRA, Euronext, Euronext Paris, Borsa Italiana, Oslo Børs, OSE, LSE = 2 (stock/equity/etf), US = 1; unknown venue/type -> None (proceeds stay locked). Every event carries `execution_allowed=false`.

### TRD-07 Paper canary stages (cap `capped_automatic`)
`trading/canary.py:CanaryController` (`promote` L211, `paper_order_gate` L164, `evaluate_live_submission` L176, `observe_loss` L330); `CanaryConfig` default `enabled=False`, no loss limit.
Persisted stages: disabled, paper, capped_automatic (code cap; `live` flag never grants authority). Paper order gate passes only if enabled, stage in {paper, capped_automatic}, no active reconciliation break. Promotion paper -> capped_automatic needs: target == capped_automatic, config opt-in (paper + capped_automatic flags), current stage paper, `operator_enabled is True`, `loss_limit` set, authority matrix has `capped_automatic` and not diagnostic mode, sealed evidence (SHA-256 of canonical JSON) with `controls_passed`, `release_certified`, `reconciliation_clear`, `rollback_tested` all true. `observe_loss`: breach = no limit or `loss > loss_limit` -> capped_automatic demotes to paper (`auto_demoted`). Reconciliation break demotes to paper. `evaluate_live_submission` always `allowed=False` with unmet list. A paper order needs sealed proposal and control evidence (id and hash match, `allowed=true`, `execution_allowed=false`).

### TRD-08 Broker reconciliation (read-only)
`trading/broker_reconciliation.py:reconcile_broker_state` L92 (`_reconcile_positions` L255, `_reconcile_cash` L321, `_reconcile_orders` L387); contracts carry no credential fields.
Sections account, positions, cash, orders; status reconciled | break | unknown | disconnected. A broker read is current only if `observed_at == as_of` exactly (no max-age rule: older or future = unknown). Account not connected -> all sections disconnected/unknown. Local ledger must be current at `as_of`, balanced, no timing-uncertain cash entries. Compare exact Decimals: positions summed per instrument across accounts/lots, cash per currency from book balance; missing key = 0 only in a complete current section; unscoped broker rows need a single-account ledger. Break kinds: disconnected, account_unknown, positions_unknown, position_mismatch, cash_unknown, cash_mismatch, orders_unknown, open_order_mismatch. Result `order_authority_allowed=False`, `execution_allowed=False`.

### TRD-09 Operational incident journal
`trading/incidents.py:IncidentJournal.record` L46, `append_postmortem` L93, `reconcile` L137, `run_operational_drill` L362 (`operational_incident_journal.v1`).
Append-only hash-chained `journal.jsonl` plus anchored head file. Same incident id with other content -> integrity error. `requires_freeze` freezes the local paper account until `reconcile(observed, expected)` matches exactly. Post-mortem is immutable once recorded. Drills (`disconnect`, `order_break`) run on temporary synthetic ledgers only.

### VAL-01 Walk-forward splits with purge and embargo
`validation/protocol.py:build_walk_forward_splits` L142-201, `ValidationSpec` L33 (`validation-protocol.v2`). Defaults: `n_splits=5`, `test_size=20`, `horizon=1`, `embargo=0`, `final_test_size=20`, `expanding=True`, `train_size=None`; `bootstrap_repetitions=200`, `block_size=5`, `seed=42` have no effect since v2 (kept for fingerprints).
```
final_gap = final_test_size (+ horizon if strict) when the final test is reserved ; development_end = n - final_gap
purge_width = horizon (strict) | horizon-1 ; fold f: val_start = development_end - (n_splits - f)*test_size ; val = [val_start, val_start+test_size)
train = [0 (expanding) or purge_end - train_size, purge_end) with purge_end = val_start - purge_width ; purged = [purge_end, val_start) ; embargoed = [val_end, val_end+embargo)
required n >= final_gap + n_splits*test_size + horizon + embargo (+2 strict) else ValueError
```
Final-test indices are never read when selecting. Strict mode (used by inference and tuning): two training rows per fold.

### VAL-02 Trial selection, holdout and promotion decision
`validation/protocol.py:_evaluate_trials` L228-538, `evaluate_trials` L204, `promotion_threshold_checks` L597; `PROMOTION_THRESHOLDS = {min_deflated_sharpe 0.95, max_pbo 0.2, max_selected_q 0.10}`.
Scores (one series per trial id; equal finite length; optional date labels average rows per date). `validation_mean = mean over folds of fold-mean score`; selected = `max (validation_mean, id)`. Baseline trial id `baseline`. Holdout is scored only when `holdout_id`, audited use recorded, frozen candidate + predeclared comparators present and distinct; else `holdout_status` sealed_not_accessed / unavailable / development_reuse. `promotion_eligible` = stable AND all three threshold checks AND DSR, PBO, FDR available AND family verified AND holdout scored AND frozen candidate == selected AND `final_score >= baseline_final_score`; stable = selected_mean > baseline_mean AND `lower_5_family_adjusted > 0` AND >= 2 folds. Registered durable trial family is required for DSR/PBO/FDR (`trial_family_unverified` -> None). Total trial count = current + prior + external (no dependence discount).
### VAL-03 Mean inference (AR(1) Student t, non-overlapping)
`validation/inference.py:mean_inference` L57, `MeanInference` L29; `MINIMUM_OBSERVATIONS=9`, `MAX_AUTOCORRELATION=0.7`, `LEVEL=0.95`, `POWER=0.80`, `S02_VERSION="s02-inference-v1"`.
```
x = values[::stride]  (stride = horizon, non-overlapping labels) ; n = len(x) ; n<9 -> unavailable ; zero variance -> unavailable
c = x - mean ; r1 = sum(c[1:]*c[:-1]) / sum(c^2) ; r = clip(r1 + (1+3*r1)/n, 0, 0.7) ; f = (1+r)/(1-r)
SE = sqrt( sum(c^2)/(n-1) * f / n ) ; df = max(n/f - 1, 1)
lower(level) = mean - t_ppf(level, df)*SE ; p = t_sf(mean/SE, df)  (one-sided H0: mean <= 0) ; MDE = (t_ppf(0.95,df)+t_ppf(0.80,df))*SE
```
Paired use in protocol: difference selected - baseline on validation rows; family size m = max(1, trials-1); `lower_5_family_adjusted = lower(1 - 0.05/m)`; `p_family_adjusted = min(1, m*p)` (Bonferroni).

### VAL-04 Deflated Sharpe ratio (Bailey and Lopez de Prado 2014)
`validation/protocol.py:_deflated_sharpe` L653, `deflated_sharpe_probability` L680, `_periodic_sharpe` L646; `_EULER_GAMMA=0.5772156649015329`.
```
SR = mean/std(ddof=1) per period on the stride-`horizon` subsample of the selected trial's validation scores (no annualisation)
Var_SR = (1 - skew*SR + (kurt-1)/4*SR^2)/(n-1)      # skew, Pearson kurtosis from population moments
E[max] = sqrt(Var_{trials}(SR_k, ddof=1)) * ( (1-g)*Phi^-1(1-1/N) + g*Phi^-1(1-1/(N*e)) )   # N = total trial count
DSR = Phi( (SR - E[max]) / sqrt(Var_SR) )
```
None if n < 9, N <= 1, `periods_per_year` missing, < 2 finite trial Sharpes, Var_SR <= 0, or family unverified.

### VAL-05 Probability of backtest overfitting (CSCV)
`validation/protocol.py:_pbo_probability` L706, `_cscv_training_rows` L693.
Trials x dates matrix; `S = min(10, n_dates - n_dates%2)` contiguous blocks; every split picks S/2 blocks as in-sample (C(S,S/2) splits). Training rows within `purge = horizon-1` before a test block or `max(purge, embargo)` after it are dropped; empty-training splits skipped. Winner = best in-sample mean (ties: last id). `rank = #(OOS < w) + (#(OOS == w)+1)/2`; `loss = rank/(N+1) <= 0.5`. `PBO = mean(loss)`. Needs >= 2 trials, >= 4 dates each, equal lengths, verified family, no external ledger trials (else None with reason).

### VAL-06 False discovery rate (Benjamini-Yekutieli)
`validation/protocol.py:_false_discovery_rate` L757, `_by_adjusted` L767.
For each non-baseline family trial: p = one-sided p of paired difference vs baseline [VAL-03] (identical series p=1). `FDR = min(1, min_i( p_(i) * m * H_m / i ))`, `H_m = sum_{k<=m} 1/k`. Per-trial q = scipy `false_discovery_control(method="by")`; the selected trial's q must be <= 0.10 [VAL-02]. Any unavailable paired test -> FDR None.

### VAL-07 Claim against benchmarks (intersection-union)
`validation/inference.py:evaluate_claim` L83, `select_trial` L114.
Per benchmark k: [VAL-03] on excess d_k (period order, no gaps); a None period -> `not_evaluable`. `joint_lower = min_k lower_k(0.95)`, `joint_p = max_k p_k`; `supported` iff joint_lower > 0. `select_trial` = argmax of `joint_lower*252/holding_days`, tie smaller id.

### VAL-08 Bounded hyperparameter search
`validation/optimisation.py:run_bounded_optimisation` L328, `PruningRule` L150, `OptimisationQuota` L172, `_refined_parameters` L582, `_parameter_importance` L609 (`optimisation.v1`).
Trial 0 = `baseline` = first option of every parameter; later trials random draws (`random.Random(seed)`) or, from `refine_after`, one seeded step to the neighbouring grid value of the best completed trial (reflect at ends). Quota `max_trials 20`, `max_seconds 30`, `max_memory_mb 256`, serial only. Median pruner: after `warmup_trials=5` completed peers, prune when `value < median(peers at that step)`. Stop reasons: quota_reached, time_quota_exceeded, no_improvement (`patience` consecutive non-improving), cancel_requested. A trial over time or memory quota fails with score None. Resume only with the same seed, space and evidence identity (sha256 fingerprint). Objective never sees the final test (`DevelopmentOnlyContext`).

### VAL-09 Tuning registry and search space
`validation/tuning_registry.py:load_tuning_registry` L227, `TunableParameter.grid` L121, `TuningRegistry.materialise` L153, `distance_from_current` L147, `_rescale_group` L192; `configs/tuning_v1.yaml` (version `tuning-v1`).
Scope: ETF and STOCK headline evidence weights of `score_engine_v3.yaml` (10 knobs; bounds about +-0.10 around the current value, `step 0.05`). Current value is read from the source file (out of bounds -> `TuningRegistryError`). Grid = (current, lower + i*step ...). `materialise`: clip to bounds, then rescale each group to its current total by water-filling (pin members hitting a bound). `distance = mean_k |v_k - cur_k|/(upper_k - lower_k)`. Defaults (yaml `defaults`): search `max_trials 60, max_seconds 60, max_memory_mb 256, seed 42, refine_after 8, patience 25, prune_warmup_trials 5`; guards `min_tune_samples 250, min_eval_samples 60, eval_blocks 4, min_block_win_fraction 0.75 (descriptive only), change_penalty 0.02, min_improvement 0.0`; split `eval_size 120, horizon 20, embargo 0, final_test_size 60`.
### VAL-10 Walk-forward tuning and OD-4 gate
`validation/optimisation.py:run_walk_forward_tuning` L713-1035, `_development_checks` L1046, `_annualised_edge` L1038, `TuningProposal` L660 (`tuning-proposal.v2`); constants `_USEFUL_EDGE_PER_YEAR=0.01`, `_USEFUL_EDGE_UNITS="net_return_vs_vwce"`, `_SEARCH_TIME_FRACTION=0.8`.
Split (strict, [VAL-01]): tune window = folds[0].train, purged gap, `eval_blocks` evaluation folds (`test_size = eval_size/eval_blocks = 30`), horizon gap, final test (60). `objective = evaluate(params, tune_idx) - change_penalty * distance_from_current`. Search -> best trial; best == baseline or score <= baseline score -> `keep_current`. Else every completed/pruned trial is scored per date (minus penalty) on the judged window and sent as one family to `validation.protocol` [VAL-02] (final test consumed once per identity). `propose_change` only if all checks pass: `lower_5_family_adjusted > min_improvement`, DSR >= 0.95, PBO <= 0.2, selected q <= 0.10, `useful_edge` (units must be `net_return_vs_vwce` and `annual_edge = mean_margin*periods_per_year/horizon >= 0.01`), `final_test_same_sign` (final margin > 0), `promotion_eligible`. Output is a proposal only: `applied=false`, `settings_modified=false`, `owner_review_required=true`, `execution_allowed=false`.

### VAL-11 Tuning objective: panel rank IC
`validation/tuning_panel.py:load_tuning_panel` L63, `PanelRankIc` L129 (`panel-rank-ic-v1`).
Panel S sessions x I instruments x K components; raw scores clipped to [-1, 1]; missing = NaN + mask (never zero). Trial score per session: eligible components with `w > 0`: `score_i = sum_k w_k*raw_ik / sum_k w_k` (only eligible, divided by eligible weight); rankable rows = gate AND finite net forward return AND >= 1 eligible component; `IC_s = Pearson(rank(score), rank(net_fwd))` (average ranks; NaN if < 2 rows or constant). Evaluator value = mean of finite `IC_s` over the given sessions, NaN if none.

### GOV-01 Authority gate ladder
`governance/gate_policy.py:resolve_authority` L110-197
Nine gates, order and severity from `gate_policy.yaml` (caller cannot set them): 1 identity, 2 data_quality, 3 evidence, 4 model_validity, 5 risk = blocker; 6 valuation, 7 signal, 8 portfolio_fit, 9 cost = authority_warning. Rules: any failed blocker -> `not_scoreable`; failed warning on `research_candidate` -> `manual_review`; `research_promotion_allowed` = base state was `research_candidate` AND still is AND no blocker/warning failed; `portfolio_review_allowed` = usable PortfolioContext (validated, state != not_applicable, as_of date, 64-hex holdings checksum) AND no blocker/warning failed; `analysis_status` = `partial` if any blocker/warning failed else `complete`; `execution_allowed=False` always.
Edge: input must cover every policy gate exactly once; missing, duplicate or unknown gate id, or missing/invalid policy -> `analysis_status="unavailable"`, `manual_review`, failed `policy` blocker.
Feeds: [SIG-*] research states, [GOV-04].

### GOV-02 Policy-set invariants (fail closed)
`governance/models.py:AuthorityMatrixPolicy.validate_matrix` L258-281; `governance/product_scope.py:_contract_error` L332-462, `_has_positive_authority` L98-113
`execution_allowed` and `executable_authority` are `Literal[False]` in every policy. Authority matrix: exactly 7 stages (research, shadow_proposal, paper, broker_read_only, draft_order, capped_automatic, disabled); unique stage and capability ids; only `research` enabled by default. Strategy scope (schema 2.0) must list 23 required inventory ids (for example `martingale`, `grid`, `rl_agents`, `model_only_trading`).
`product_governance.yaml`: `maximum_operational_authority: manual_research`; broker_execution forbidden; order_transmission, external_upload, credential_access all false.
Edge: unreadable or contradictory file -> `GovernanceLoadResult(diagnostic_mode=True, research_state=manual_review, score_state=not_scoreable, execution_allowed=False)`.

### GOV-03 Strategy and instrument capability resolution
`governance/capability_scope.py:resolve_strategy_capability` L76-113, `resolve_instrument_capability` L164-295
Strategy: table lookup of (strategy, stage) over 7 stages (analyse, portfolio, backtest, paper, draft_order, canary, bounded_automatic); unknown strategy -> rejected `UNKNOWN_STRATEGY`.
Instrument order: protected flags (leveraged, inverse, derivative, crypto, otc, complex_structured) -> `EXCLUDED_*`; exchange in [OTC, OTCQX, OTCQB, PINK]; `minimum_market_cap_usd 300000000` -> `EXCLUDED_MICROCAP`; `minimum_average_daily_value_usd 1000000` -> `EXCLUDED_ILLIQUID_INSTRUMENT` (`strategy_scope.yaml exclusion_policy`). Then missing asset_type/security_type/cfi_code -> `CLASSIFICATION_EVIDENCE_INCOMPLETE` (unavailable); conflicting classifiers rejected; ordinary fund with unknown dealing frequency, or 1W horizon without intraday/daily dealing -> unavailable. `risk_profile` never overrides an exclusion.

### GOV-04 Legacy action to research state
`governance/migrations.py:migrate_legacy_action` L387-519; `core/research_states.py` L158-168
buy/add/add_candidate -> research_candidate; hold/trim/trim_candidate -> hold_review; sell -> avoid; no_trade -> needs_evidence; manual_review -> manual_review; unknown or missing -> `manual_review`. `migration_semantics` = `lossless` only for buy, add, add_candidate, hold, no_trade, manual_review, else `lossy`. Output always `research_promotion_allowed=False`, `portfolio_review_allowed=False`, `execution_allowed=False`, schema 2.0; a v2 row is re-normalised (carried snapshot needs matching checksum, else context dropped).
Edge: non-mapping -> TypeError; other schema -> ValueError.

### GOV-05 Release certification
`governance/release_certification.py:release_certification_report` L149-257, `_signed_manifest_status` L71-113
`status="passed"` only if no blockers. Checks: registry loads; every record outside ISSUE-0152 has `programme_status` in {integrated, hardening_required, blocked, closed, research_only, rejected, deferred}; no unresolved P0/P1 (markers P0, P0/P1, P1, P1/P2); ISSUE-0149 legal review not `hardening_required` and `legal_terms_registry.yaml` has no `professional_review_required`; signed manifest: status signed, key >= 16 bytes in `ETF_COCKPIT_RELEASE_SIGNING_KEY`, detached signature verifies, `git.head` == HEAD, no failures, no waived checks, every required check passed. `execution_allowed=False`, `network_calls=False`.
### GOV-06 Static execution-boundary scan
`governance/static_checks.py:run_static_execution_boundary_check` L1210-1260; `governance/architecture_boundaries.py:_scan` L88-123
Scan every text file (skip allow-list `docs/architecture/future/*.md`, `tests/**`); > 4 MiB = `UNSCANNED_TOO_LARGE`. Codes: EXECUTION_AUTHORITY_ENABLED (true `execution_allowed`/`executable_authority` in py, script, config), PROHIBITED_BROKER_DEPENDENCY (ccxt, ib_insync, alpaca_trade_api and others; L131-168), PROHIBITED_EXECUTION_TRANSPORT, PROHIBITED_CREDENTIAL_RESOURCE, PROHIBITED_ORDER_ENDPOINT, PROHIBITED_ORDER_SYMBOL (22 names such as place_order, submit_order; 4 safe-listed local files), PROHIBITED_UI_ORDER_CONTROL, REJECTION_REGISTRY_INVALID. `result="fail"` if any violation. Presentation layer (`app/pages|components|selectors`, `mcp`) may not import `data`, `models`, `portfolio`, `backtest`, `signals`, `chatgpt_bridge` (except `application.ui_facade`, `app.state`).

### GOV-07 Supply-chain intake
`governance/supply_chain_intake.py:supply_chain_intake_report` L183-269, `_licence_class` L39-48, `_verify_registry_signature` L126-149
Licence class from tokens: agpl/gpl -> strong_copyleft; lgpl/mpl/epl/eupl -> weak_copyleft; apache/bsd/mit/isc -> permissive; else unknown. Signature = HMAC-SHA256 over the registry checksum (SHA-256 of canonical JSON), key from `signature.key_env`, key >= 16 bytes. `status="failed"` on: missing notices file, missing licence evidence or copied files, tracked `vendor/ third_party/ external/` paths, no exact `==` pins in lock, registry or component not `approved`, signature status != `signed`. Network off, `execution_allowed=False`.
### GOV-08 Security policy and credentials
`security/policy.py:load_security_policy` L60-106, `validate_network_url` L159-173, `verify_local_api_request` L176-193, `_finding_blocks` L279-288; `security/credentials.py:CredentialVault` L24
Policy file: only `https` may be allow-listed; UI host loopback only; parser limits integers > 0; `critical`,`high` always blocking. Remote URL: https only (http only if loopback and `allow_loopback`), no userinfo or fragment, host must be allow-listed. API auth: `hmac.compare_digest` on bearer then CSRF; same message for all auth failures. Finding blocks unless status closed/fixed/false_positive/mitigated/not_applicable/resolved; unknown status blocks; active finding blocks if severity blocking or not in info/low/medium. Missing findings file -> `evidence_unavailable`. Vault: Windows DPAPI, no DPAPI -> `get` returns None, `set` fails. Config limits: `security_policy.yaml` (file 64 MiB, csv/xml 16 MiB, model 512 MiB, archive 1000 members, ratio 100).

### GOV-09 Thesis diary and local LLM commentary
`audit/thesis_diary.py:_validate_event_history` L666-700, `ThesisDiaryStore.replay` L1100-1129; `audit/local_llm.py:generate_local_audit_commentary` L257-295, `_generation_binding` L298-364
Diary: append-only events (created, redaction, review, expiry, outcome) with hash chain; no backdating (decision times non-decreasing); outcome `observed_at` in [thesis decision time, event decision time]; horizons 20/60/120. Replay at cutoff T applies events with decision_time <= T; `expired = expires_at <= T`; T before thesis decision time -> ValueError.
LLM: endpoint must be loopback; `temperature 0.1`; `max_tokens` 700 (`local_llm.yaml`, bounds 128..4000); reply must be one JSON object, schema forbids extras, `executable_authority: Literal[False]`, confidence in [0, 1]. Stored provenance is `exact_generation` (request/response/context must agree) or `synthetic_fallback`. Never computes metrics or overrides gates.

### OPS-01 Event trace tail recovery
`operations/event_store.py:load_events_with_tail_recovery` L45-93, `_verify_link` L96-114, `current_activity_view` L132-143
Per row: `prior_event_hash` == previous `event_hash` and `_event_hash(row without event_hash)` == stored; unhashed rows allowed only as a legacy prefix. A malformed complete row raises; only a last row without newline is a tail: re-judged under the writer lock, copied to `<log>.tail-<sha256[:12]>.quarantine`, then file truncated to the valid length. Activity view = highest `sequence_number` within the session of the last row (sequences restart per session); no events -> `idle`.

### OPS-02 Write-transaction startup recovery
`operations/recovery.py:recover_incomplete_transactions` L493-660
Scans `.atomic-transactions/*/journal.json`. Per journal: unreadable or non-object -> `recovery_required`; schema 3 checked by `_validate_v3_payload` (error -> `quarantined`; checks not read); schema 2 needs sealed-v1 guard, absolute sorted unique destinations, full evidence after staging (compat error -> `quarantined`, payload error -> `recovery_required`); schema 1 -> `quarantined` (manual); other schema -> `recovery_required`; journal state `recovery_required`/`quarantined` -> manual review. Otherwise `atomic_io._recover_journal(force=True)`: result `committed` (state committed or cleaned: verified generation kept) or `rolled_back` (previous complete generation restored). Quarantine error -> `quarantined`.
### OPS-03 Plugin allow-list and invocation
`plugins/registry.py:PluginRegistry.register` L66-86, `invoke` L130-151, `conformance_report` L185-229; `plugins/contracts.py:PluginManifest` L43-86
Register fails unless: id on allow-list (and version equal if pinned), `health()` exists, `writes_canonical_stores`, `executable_authority` and `network_access` all false, id unique; `authority="disabled"` can never be enabled; broker adapters only `paper_only`, `broker_read_only` or `disabled`. Invoke: disabled -> `unavailable`; operation not in manifest capabilities -> `unsupported`; payload deep-copied, context inputs deep-frozen; any exception -> `failed` with type name only. Conformance fails a plugin on: invalid health, unavailable health while enabled, any socket call during probe (sockets are patched to raise), missing capability handler while enabled.

## Application layer: services and end-to-end workflows (APP)

`application/` orchestrates; domain maths lives elsewhere. Results carry `execution_allowed=false`; writes run under the writer guard [APP-10]. `>` = call order. Triggers: `scripts/scheduled_refresh.ps1 -Job Daily|Weekly|Fill`, UI, MCP or headless scheduler. Missing data stays unavailable, never zero-filled.

### APP-01 Snapshot build
`application/snapshot_builder.py:_build_snapshot` L143-308 (`build_snapshot` L133, `ensure_backtest` L120)
`load_prices` > `load_holdings` > `DataService.validate_prices` [DAT-01] = `data_report` > `_price_snapshot_binding` > `compute_features` [APP-02] > `model_availability` [MOD-23] > `load_latest_forecasts` (bound to universe/settings revision, reference identity, price binding) else legacy `forecast_results_*.csv` without `.meta.json` (`legacy_cache`) > `generate_signals` [SIG-34] (no decision_time or forecast history, unlike [APP-03]) > `_run_decision_shadow_guard` [APP-03]. Backtest lazy [APP-13].
Edge: empty prices give empty features and signals. Feeds: UI, MCP, [APP-09], [APP-10].

### APP-02 Feature computation
`application/feature_service.py:FeatureService.compute_features` L100-192
Price binding (None = ValueError) > anchor = canonical benchmark id, else `RELATIVE_STRENGTH_FALLBACK_ANCHOR`, else None (relative_strength_60d/120d NaN) > `eur_basis_prices` [FEA-17] (FX known by decision time; no FX = no EUR price) > `compute_features` [FEA-18] > `write_features` with cache binding. `publish=False`: no write.
Feeds: [APP-01], [APP-03], [APP-07].

### APP-03 Signal run and decision shadow guard
`application/signal_service.py:SignalService.generate_signals` L57-183, `_run_decision_shadow_guard` L186-238
`decision_time` = window decision time else `as_of or max(price date)` 23:59:59 UTC. Cached features only if universe/settings revision, reference identity, price + FX binding match, else [APP-02] > `validate_prices` > `load_latest_forecasts`, [MOD-10], [MOD-11], `load_forecast_history` > `generate_signals` [SIG-34]. Shadow: `calculate_etf_liquidity` > [APP-04] > `run_decision_shadow`; an exception goes to `decision_opportunity_shadow_failures.jsonl`, never raised.

### APP-04 Absolute-merit evidence (INT-09)
`application/absolute_merit.py:build_absolute_merit` L41-114, `_uncertainty_margin` L256-289
```
expected = expm1(q50_log_return_60d) after calibrate_forecast_distribution   [MOD-06] [MOD-13]
margin = quantile_0.8(|expm1(realised_60d) - expected|) over matured out-of-fold rows; None if n < models.calibration.minimum_matured_samples
cost = estimated_cost_bps(config, id, 10_000)/1e4, valid iff 0 <= cost < 1 (candidate and VWCE)
```
Params: `configs/decision_opportunity_v1.yaml` (benchmark VWCE, `maximum_evidence_age_days` 5). Available only if status `calibrated` and margin exists; benchmark needs `vwce_anchor_series_hash` in the registry anchor. Edge: any gap = unavailable.

### APP-05 Price and FX refresh, thin tier
`application/data_service.py:DataService.refresh_yfinance_data` L814-1052, `_refresh_yfinance_fx` L449-576, `_thin_tier` L251, `_thin_due` L212
Params: `years=5`; incremental start = newest stored bar - 14 d (`INCREMENTAL_OVERLAP_DAYS`, `FX_OVERLAP_DAYS`).
`fetch_prices` (thin ids not due skipped) > `quarantine_invalid_adjusted_close` (id rejected, stored history kept) > `quarantine_invalid_ohlc` [DAT-02] > `validate_prices` [DAT-01]. Commit unless a `block` issue exists, except `insufficient_history`, `stale_data` (> `STALE_BLOCK_BUSINESS_DAYS` = 10) of an id with no new bar. Blocked batch to `data/staging/prices_<date>.parquet`. Pass > `commit_price_import` [DAT-27] > FX `<ccy>/<base>` (`validate_fx_rates` [DAT-08]) > `refresh_reference_data` > `_refresh_stock_fundamentals` (never blocks prices).
Thin tier (`data.thin_tier_refresh=false`, `data.thin_threshold_eur=100000`): median(close x volume EUR), last 60 sessions, < threshold, >= 20 valued sessions; never `universe.yaml` ids, VWCE, paper-held. Due if `sha256(id)[:8] mod 4` = business-day slot or lag >= 4 sessions.

### APP-06 Local import, rollback, MCP data views
`application/data_service.py:DataService.import_local_file` L1361-1532, `rollback_latest_price_import` L1542; `application/mcp_data_views.py` L39-143
`ManualLocalFileProvider` > validate by type (prices [DAT-01], FX [DAT-08], reference, news) > only with `commit=True`: `commit_price_import` [DAT-27], `commit_fx_import`, `commit_reference_import` or `commit_manual_news_import`. Invalid or blocked = error, no write. MCP views wrap these (`stale_after_days` 3, `backfill_score_history` `every=5`).

### APP-07 Score history run (backfill and forward nightly)
`application/score_backfill.py:backfill_score_history` L231-456, `session_dates` L134, `config_fingerprint` L159
Params: `DEFAULT_EVERY_SESSIONS=5`, calendar VWCE, `CHECKPOINT_RUNS=20`, `MIN_HISTORY_ROWS=252`, `pit_score_backfill.v2`.
`ListingHistory.from_root` > one price read > sessions = every `every`-th VWCE date > fingerprint = sha256 of policy, membership, exclusions, liquidity gate, FX policy, baseline model, formulas, universe, source; stored session kept only if it matches > `score_as_of` [APP-08] per session > persist every 20 runs and in `finally`. Forward mode: `completed_at` = t_S, `start == end`, every price `known_at <= t_S`, errors raise; rows `forward_nightly`, never rewritten by history runs. Edge: failed session = `unavailable_dates`.

### APP-08 One as-of score session and eligibility gate
`application/score_backfill.py:score_as_of` L639-802, `_eligibility_log` L840, `_liquidity_gate` L904
decision_time = as_of 23:59:59 UTC > rows <= as_of > `validate_prices(min_history_days=252, block_stale_business_days=5)` [DAT-01] > eligibility log (unadmitted ids dropped before any cross-section) > run id `backfill_<yyyymmdd>_<inputs_hash[:8]>` > `baseline_forecast` 60 d [MOD-01] > `compute_features(publish=False)` [APP-02] > `generate_signals(publish=False)` [SIG-34] > `build_universe_simple_scores` (no stored forecasts, backtest, KID, news) > `rank_and_finalize_scores` [SIG-08] [SIG-09].
Liquidity gate (stocks, equity certificates): last 63 sessions median(close x volume EUR) >= 20,000, zero-volume share <= 30%.

### APP-09 Nightly paper workflow, morning fill, weekly job
`application/daily_paper.py:run_daily_paper` L331-397, `_paper_stages` L400-459; `application/morning_fill.py:run_morning_fill` L41-88
Under `cross_process_writer_guard` (no wait): (a) S&P 500 capture > (b) S = latest VWCE session < today (none newer than last `forward_nightly` run = `no_new_session`); `backfill_score_history(S, S, every=1, completed_at=clock)` [APP-07] > (c) `evaluate_readiness` (`configs/data_readiness_v1.yaml`: 200 stocks, 10 ETFs, coverage 0.99); H = unique `snapshot_hash` of S; FAIL = stage `readiness` > (d) paper enabled, kill switch off > (e) `run_paper_bots(snapshot_hash=H)`; recorder must bind H > (f) `run_paper_bot_execution`, `ai-paper` EUR 40,000, monthly 0 > (g) always: `refresh_yfinance_data` [APP-05] > `run_yfinance_candidate_analysis` + snapshot [APP-01] > `publish` [APP-11]. Stage failure = `blocked`, exit 1; `--dry-run` skips d-f.
Fill: paper enabled, no kill switch, now < fill time; appends `data/validated/prices/session_opens.parquet`. Weekly: `refresh_stock_fundamentals.py` > `refresh_universe_stock_fundamentals`, `refresh_reference_data`; then `refresh_macro.py`.

### APP-10 Writer guard, headless session, handlers, exports
`application/headless_session.py:cross_process_writer_guard` L172-219, `HeadlessSession.refresh` L298; `application/workflow_handlers.py:headless_workflow_handlers` L42-212
Guard: thread + OS lock `data/.headless-writer.lock` (no wait; busy = `HeadlessWriterBusyError`); dead owner PID recovered, audited. `refresh` = `refresh_yfinance_data` > snapshot [APP-01] > `publish`; `rescore` = `run_yfinance_candidate_analysis` > snapshot > publish. Handlers: refresh, rescore, publish, `report_export` (`ChatGPTBridge.export_review_pack`; `as_of` = snapshot as-of), `paper_bots_run` (always unavailable), `paper_replay_run` (`run_historical_replay`). Audit import: `import_audit_input` > `import_audit_json`.

### APP-11 Scoreboard publication and missing-data penalty
`application/scoreboard_publication.py:publish_scoreboard` L387-455; `application/score_views.py:apply_missing_data_penalty` L285
Refuse if no snapshot or dataset-level `block` (instrument-scoped blocks pass). `build_market_regime` > `evaluate_forecast_calibration` [MOD-07] > `published_scores` (never penalised) > `write_simple_scoreboard` (`data/derived/scoreboard.parquet`) > `scoreboard_publication_binding.v1` (sha256 of scoreboard bytes); failure = `score_history_warning`, scoreboard stays.
```
display = round(5 + (score - 5) * coverage, 2),  coverage in [0, 1]
```
Rank re-sorted on display (unavailable last, ties by id); label and action unchanged.

### APP-12 Forecast run and pipeline steps
`application/forecast_service.py:ForecastService.run_forecasts` L99-262; `application/forecast_run.py:run_pipeline_steps` L146-197
Price binding > baseline [MOD-01] > TimesFM, Toto, Chronos-2 only with live optional models > `_evidence_gated_forecasts` ([MOD-09]) > probability admission [MOD-08] > promotion [MOD-12] > CSV + bound `.meta.json`. Steps `features, signals, forecasts, scores, backtest`; `live_optional_models` must be false; per-instrument runs refused.

### APP-13 Backtest run
`application/backtest_service.py:BacktestService.load_or_run_backtest` L322, `run_backtest` L347-474
Cache returned if every sidecar matches (universe/settings revision, payload sha256, reference identity) > prices as of date > structural evidence (failure = empty report) > `run_backtest_cost_regimes` (modelled default, 13 bp legacy, conservative stress) > `ensure_run_manifest` > `atomic_write_group` (`backtest_results.csv`, `equity_curves.csv`, `trade_log.csv`, metadata).

### APP-14 Full-universe fetch
`application/universe_fetch.py:fetch_full_universe` L695-849, `promote_staging` L597-692, `_validate_frame` L414, `_quarantine_ohlc` L381
Items = enabled universe + paper-bot benchmark + `<ccy>/EUR`. Window = [start - 400 d, min(today, end + 10 d)]. Spawn workers (`workers=4`, `yahoo_rate` 8/s) > `ProviderChain` > per frame: unique dates, adjusted basis, canonical currency, OHLC quarantine cap `max(5, len//100)`, `validate_prices` blocks (not `insufficient_history`) > staging parquet + `report.json`. `--promote`: file guard, FX first, `commit_price_import(replace_ids=())` [DAT-27].

### APP-15 Portfolio sandbox and draft proposal
`application/portfolio_sandbox.py:analyse_portfolio_candidate` L132-295, `_service_evidence` L997, `draft_portfolio_proposal` L702-763
Targets = `targets.positions[*].target_weight`, cash `cash_target_weight`, notional = sum `market_value_eur` else EUR 100,000. Binding (holdings checksum, as-of) > overlap > cost, optimiser (`max_weight = max_single_etf_weight`, `turnover_limit = max_monthly_turnover`), risk, rebalance; each needs >= 2 joint adjusted-return observations, else unavailable. Draft: change only if drift != 0; `proposal_allowed=false`.

### APP-16 Manual paper proposal
`application/paper_manual_order.py:preview_manual_paper_order` L174-382
One of quantity, amount_eur, target_weight; close `known_at <= cutoff`; PIT FX (`fx_cross_rate`).
```
qty = amount_eur / (close * eur_rate);   by weight: qty = equity*w/(close*fx_rate) - held
order_value_eur = qty * close * eur_rate;   fee = commission_eur / eur_rate
```
Sell > held = blocked. Gates: stored proposal evidence, liquidity (order <= `capacity_eur`), `evaluate_friction_gate`, `PreTradeControls`; `expires_at = min(cutoff + 15 min, source expiry)`; `confirm_token=None`.

### APP-17 Rank validation and strategy S-01
`application/rank_validation_service.py:s01_scores` L429-447, `s01_forward_eligible` L450, `build_rank_validation_report` L902
`configs/target_strategy_s01_v1.yaml`: eligible = sector known, `pe > 0`, `pe_percentile <= 0.40`, `pb > 0`, `quality >= 5.0`; fewer than 10 eligible = none. `score = mean(pct_rank(1/pe), pct_rank(1/pb), pct_rank(quality))`; top_n 3|5, hold 21|63 sessions. Forward leg: consensus age <= 45 d, `eps > 0`, `close/eps < trailing_pe`. `rank_authority=false`.

### APP-18 View-model maths
`application/ui_views/portfolio.py:series_stats` L59, `herfindahl` L158, `window_return` L171; `ui_views/comparison.py`; `ui_views/sectors.py`
`vol = std(steps, ddof=1) * sqrt(252)`; drawdown = min(v / running peak - 1); `HHI = sum (w / sum w)^2`, low < 0.15 <= moderate < 0.25 <= high; `window_return = adj_close_end / adj_close_(end - 31|92|366 d) - 1`. Comparison: index = 100 x close / first shared close; monthly gap = A minus B month-end returns; `risk_band` >= 7 Low, >= 4 Medium, else High.


# Part C — Module index

## Modules by package
One line per file, grouped in pipeline order: core, data, parsers, features, signals, models, analysis, portfolio, backtest and governance, application, UI and MCP and scripts, Rust. Format: `- <path> [<line count>] role; API; EQ: <cards>`.



### Modules: core

- core/__init__.py [1] package marker; API: -; EQ: -
- core/atomic_io.py [2494] guarded atomic file and group publication, recovery, backups; API: atomic_write_group, atomic_write_json, sha256_file; EQ: CORE-04
- core/code_digest.py [65] sha256 of kernels and import closure (cache keys); API: code_digest; EQ: -
- core/config.py [716] settings models, YAML/JSON/env loading, key resolution; API: load_config, AppConfig, ETFConfig; EQ: CORE-01, CORE-02
- core/constants.py [16] actions, roles, 252 trading days, app version; API: ALLOWED_ROLES, TRADING_DAYS_PER_YEAR, APP_VERSION; EQ: CORE-01
- core/errors.py [192] error categories, store, exception classification; API: ErrorCategory, ErrorStore, classify_exception; EQ: CORE-04
- core/event_policy.py [46] event-window preview restriction; API: EventBlockPolicy; EQ: -
- core/exceptions.py [17] CockpitError and subclasses; API: CockpitError, ConfigError, StoreValidationError; EQ: -
- core/file_guard.py [227] persistent sidecar file guards; API: PersistentFileGuard, persistent_file_guard; EQ: -
- core/frame_signature.py [59] pandas content signatures for memoisation; API: content_signature, columns_key; EQ: -
- core/http_fetch.py [111] bounded GET with approved redirects only; API: get_checked, same_host_https; EQ: -
- core/install_defaults.py [51] add shipped configs, keep owner config; API: ensure_install_defaults; EQ: -
- core/job_scheduler.py [1240] durable local job DAG scheduler; API: DurableJobScheduler, JobSpec, JobStatus; EQ: -
- core/logging.py [32] file logging and JSONL event append; API: configure_logging, append_jsonl; EQ: -
- core/migrations.py [366] startup data migrations with backup and report; API: run_migrations, run_startup_migrations; EQ: -
- core/navigation.py [169] Flet-free routes, workspaces, palette search; API: ROUTE_TITLES, WORKSPACE_GROUPS, search_commands; EQ: CORE-04
- core/pandas_values.py [78] NaN-aware text, flag, UTC timestamp coercion; API: bool_like_or_none, aware_utc_timestamp_or_none; EQ: -
- core/paths.py [134] project root, data directories, safe file stems; API: project_root, safe_file_stem, CONFIG_DIR; EQ: CORE-04
- core/performance.py [299] versioned performance budgets and reports; API: load_performance_budgets, evaluate_budget; EQ: -
- core/process.py [81] non-destructive process inspection; API: pid_is_alive; EQ: -
- core/research_states.py [397] research states, gates, authority contracts, legacy map; API: ResearchState, AuthorityDecision, resolve_research_state; EQ: CORE-03
- core/resource_profiles.py [546] hardware profiles, fail-closed resource policy; API: ResourcePolicy, detect_hardware; EQ: CORE-04
- core/runtime.py [59] require Flet 0.x, configure runtime; API: ensure_supported_flet_version; EQ: -
- core/scheduler.py [7] timestamped run id; API: current_run_id; EQ: -
- core/secure_update.py [304] offline signed update-bundle verification; API: verify_update_bundle, extract_verified_update; EQ: -
- core/session_log.py [449] JSONL session log (max 5000 events), redaction; API: log_event, log_exception, redact_text; EQ: -
- core/settings_bundle.py [874] typed revisioned local settings control; API: load_settings_bundle, save_settings, preview_settings; EQ: -
- core/timing.py [180] timed steps, cache-event records, summary; API: timed_step, timing_summary; EQ: -
- core/types.py [290] forecast, signal, data-quality dataclasses; API: ForecastResult, SignalResult, DataQualityReport; EQ: CORE-03
- core/ui_acceptance.py [832] UI action contracts and inventory validation; API: load_ui_acceptance_contracts, validate_ui_acceptance_inventory; EQ: -
- core/ui_preferences.py [86] per-user display preferences; API: load_preferences, save_preference; EQ: -
- core/values.py [127] finite-number, mapping, checksum helpers; API: finite_float_or_none, is_lowercase_sha256_hex; EQ: -
- core/versioning.py [608] version registry, run manifests, run ids; API: settings_bound_run_id, price_bound_run_label, cache_invalidation; EQ: CORE-04
- core/workflow.py [414] long-running action controller and status machine; API: WorkflowController, WorkflowStatus; EQ: -


### Modules: data (A: storage, calendar, identity, quality, history)
- data/__init__.py [1] data package marker; API: none; EQ: none
- data/alerts.py [719] typed local alerts, snooze, as-of status; API: build_alert, evaluate_alerts_as_of, AlertStore; EQ: DAT-50
- data/anomaly_ledger.py [583] quality rules, append-only anomaly findings; API: default_quality_rules, evaluate_record, AnomalyLedger; EQ: DAT-35
- data/backup_restore.py [1132] checksum-chained backups, restore, retention; API: create_backup, validate_restore, apply_backup_retention; EQ: DAT-47
- data/bitemporal.py [565] append-only valid-time and known-time observations; API: BitemporalStore, record_observation, as_of; EQ: DAT-28, DAT-29
- data/catalogue.py [1011] dataset catalogue, snapshots, lineage impact; API: DataCatalogue, register_rows, impact_analysis; EQ: DAT-51
- data/decision_journal.py [599] append-only checksummed decision journal; API: DecisionJournal, JournalEntry, supersede; EQ: DAT-48
- data/document_chunks.py [138] document chunk store, lexical search; API: chunk_pages, index_document, search; EQ: none
- data/document_embeddings.py [187] optional dense and hybrid chunk retrieval; API: index_embeddings, dense_search, hybrid_search; EQ: none
- data/duckdb_store.py [703] month-partitioned Parquet price store (pyarrow); API: write_price_part, load_prices, price_manifest_payload; EQ: DAT-24
- data/etf_cutoff.py [35] ETF point-in-time knowledge cutoff; API: etf_decision_cutoff, snapshot_etf_cutoff; EQ: DAT-53
- data/evidence_ledger.py [194] provenance records, fail-closed score eligibility; API: EvidenceLedgerEntry, ledger_entry_for_component; EQ: DAT-44
- data/export_tables.py [79] CSV-injection-safe table export; API: sanitize_csv_frame, export_table, ExportResult; EQ: none
- data/forward_evidence_diary.py [608] append-only decision manifests, versioned outcomes; API: ForwardEvidenceDiary, record_observation, update_outcome; EQ: DAT-54
- data/fx_data.py [1190] FX validation, availability stamps, cross rates; API: validate_fx_rates, commit_fx_import, fx_cross_rate; EQ: DAT-08, DAT-09, DAT-12
- data/health.py [622] data-health status rows for local stores; API: build_data_health, filter_data_health_rows, DataHealthReport; EQ: DAT-46
- data/hybrid_platform.py [863] SQLite plus Parquet analytical generations; API: HybridPlatform, publish_generation, compact_generations; EQ: DAT-32
- data/identity_master.py [1186] point-in-time identity master on local store; API: IdentityMasterStore, resolve, identity_master_exists; EQ: DAT-36
- data/import_export.py [708] preview-then-commit file imports; API: validate_import, ImportService, ImportPreview; EQ: none
- data/import_pipeline.py [630] price import commit, availability stamps, rollback; API: stamp_price_availability, commit_price_import, rollback_latest_price_import; EQ: DAT-25, DAT-26, DAT-27
- data/instrument_identity.py [792] deterministic fail-closed identity resolution; API: resolve_identity, IdentityClaim, IdentityResolution; EQ: DAT-33
- data/legal_terms.py [279] source and model terms, export permission; API: load_legal_terms, LegalTermsRegistry, filter_restricted_exports; EQ: DAT-56
- data/local_storage.py [1715] SQLite transactional store, revisions, migrations; API: TransactionalStore, connect_storage, StorageLayout; EQ: DAT-30, DAT-31
- data/market_adjustments.py [1714] point-in-time corporate-action, total-return, FX services; API: CorporateActionStore, FXObservationStore, ProviderReconciliation; EQ: DAT-05, DAT-06, DAT-07, DAT-10, DAT-11
- data/market_calendar.py [1488] exchange calendar, market phase, staleness, day counts; API: MarketCalendarService, market_state, assess_staleness; EQ: DAT-20, DAT-21, DAT-22, DAT-23
- data/ohlcv_discrepancy.py [699] OHLCV normalisation, discrepancy report, candle cap; API: normalise_ohlcv, build_discrepancy_report, compute_candle_quality_cap; EQ: DAT-13
- data/price_quarantine.py [53] quarantine invalid adjusted-close and OHLC rows; API: quarantine_invalid_adjusted_close, quarantine_invalid_ohlc; EQ: DAT-02
- data/privacy.py [126] private-field redaction, scoped deletion; API: classify_field, redact_private_fields, delete_private_data; EQ: DAT-57
- data/provenance.py [145] dataframe hash, staleness metadata; API: sha256_dataframe, price_staleness_status, calendar_staleness_status; EQ: DAT-04
- data/replay_membership.py [418] knowledge-time listing membership, replay preflight; API: ListingHistory, replay_preflight, MembershipPriceBook; EQ: DAT-39, DAT-40, DAT-41
- data/run_changes.py [806] score-run comparison per tracked dimension; API: compare_runs, select_comparison_runs, RunChange; EQ: DAT-49
- data/sample_data.py [203] deterministic synthetic ETF prices and holdings; API: generate_sample_prices, generate_sample_holdings, ensure_sample_files; EQ: none
- data/score_history.py [807] live score-history append with validation; API: append_score_run, score_history_frame, latest_sparebank_scores; EQ: DAT-42
- data/score_history_backfill.py [127] separate as-of backfilled score store; API: write_backfill_store, load_backfill_score_history, run_content_hash; EQ: DAT-42
- data/screen_store.py [424] versioned screener query store, safe CSV export; API: save_screen, load_screen, export_screen_csv; EQ: none
- data/source_conflicts.py [785] deterministic metric conflict resolution; API: resolve_conflicts, MetricPolicy, MetricClaim; EQ: DAT-34
- data/source_policy.py [187] source tiers, offline replay policy; API: load_source_policies, SourcePolicy, source_policy_report; EQ: DAT-56
- data/trust_artifacts.py [2141] per-run trust artifacts and evidence files; API: write_trust_artifacts_for_scores, write_evidence_ledger, build_score_history_frame; EQ: DAT-43, DAT-44, DAT-45
- data/universe_import.py [1205] watchlist import dry run, manifest, resume; API: dry_run_universe_import, build_universe_manifest, resume_universe_import; EQ: DAT-55
- data/universe_membership.py [1168] append-only point-in-time membership capture; API: record_configured_capture, membership_frame, import_licensed_history; EQ: DAT-37, DAT-38
- data/universe_store.py [1365] canonical universe store, validation, support decision; API: validate_universe, save_universe, load_universe; EQ: DAT-52
- data/validation.py [636] price and holdings validation, OHLC checks; API: validate_prices, validate_holdings, invalid_ohlc_mask; EQ: DAT-01, DAT-02, DAT-03


### Modules: data (B: providers, macro, fixed-income data, imports)

- data/ai_research_evidence.py [187] quarantined append-only external AI evidence; API: validate_item, append_ai_research_evidence; EQ: -
- data/alphavantage_provider.py [451] optional Alpha Vantage verification adapter; API: AlphaVantageProvider; EQ: DAT-71
- data/bond_analytics_store.py [285] verified replay store of bond analytics; API: write_bond_analytics, read_bond_analytics; EQ: -
- data/bulk_cache.py [589] content-addressed bulk download cache, safe archive extraction; API: ContentAddressedCache, safe_extract_archive; EQ: -
- data/contracts.py [141] source authority ranks, capability record, redaction; API: SourceAuthority, preferred_authority, redact_text; EQ: DAT-67
- data/ecb_cash.py [153] ECB EONIA/€STR rates, forward cash return; API: parse_ecb_rate_csv, forward_cash_returns; EQ: DAT-60, DAT-61
- data/ecb_fx.py [76] ECB euro reference rates for the FX store; API: parse_ecb_fx_csv, commit_ecb_fx; EQ: -
- data/ecb_provider.py [100] ECB data API provider (rates, FX); API: EcbProvider; EQ: -
- data/etf_e1_fetch.py [410] read-only ETF display data acquisition; API: fetch_etf_e1_reference_data; EQ: -
- data/event_calendar.py [556] availability-aware calendar events; API: validate_event, persist_calendar_events, events_available_as_of; EQ: -
- data/finnhub_provider.py [529] disabled-by-default Finnhub adapter; API: FinnhubProvider; EQ: -
- data/fixed_income_market_data.py [820] point-in-time bond curve, quote, liquidity store; API: FixedIncomeMarketDataStore, YieldCurveSnapshot; EQ: -
- data/fixed_income_risk_store.py [227] immutable store and replay of bond risk; API: write_fixed_income_risk, read_fixed_income_risk; EQ: -
- data/fixed_income_terms.py [841] point-in-time bond terms, contractual schedules; API: FixedIncomeTermsStore, generate_contractual_schedules; EQ: DAT-66
- data/fmp_provider.py [357] optional Financial Modeling Prep adapter; API: FmpProvider; EQ: -
- data/fred_provider.py [251] FRED provider, probe only; API: FredProvider; EQ: -
- data/holdings_registry.py [179] issuer holdings acquisition, only iShares enabled; API: load_funds, collect_daily; EQ: -
- data/holdings_snapshots.py [130] append-only raw holdings snapshots, gap report; API: write_snapshot, load_snapshots, gap_report; EQ: DAT-74
- data/ingest_broker.py [21] broker holdings frame import entry; API: import_holdings_frame; EQ: -
- data/instrument_lookup.py [325] resolve ISIN or ticker to a listing; API: resolve, choose, isin_checksum_ok, names_agree; EQ: DAT-68
- data/ishares_holdings.py [147] strict iShares UK holdings CSV parser; API: parse_ishares_csv, next_known_at; EQ: -
- data/lei_isin_map.py [59] GLEIF CSV to immutable LEI-ISIN map; API: load_mapping; EQ: -
- data/macro_warehouse.py [1811] bitemporal macro, curve, benchmark store, risk-free proxy; API: MacroWarehouse, interpolate_curve, transform_observations; EQ: DAT-62..65
- data/manual_notes.py [669] manual news import and credibility review; API: validate_manual_news, commit_manual_news_import; EQ: -
- data/news_context.py [809] point-in-time news ledger, contradiction rules; API: validate_news_item, persist_news_items, build_news_macro_contradictions; EQ: DAT-72
- data/portfolio_imports.py [2201] append-only portfolio import staging, reconciliation; API: PortfolioImportStore, PortfolioRebuild; EQ: -
- data/provider_registry.py [401] provider probes and status classification; API: ProviderRegistry; EQ: DAT-71
- data/providers.py [225] provider base classes, manual-file and HTTP providers; API: ProviderResult, PriceProvider, DataProvider; EQ: -
- data/reference_data.py [509] ETF factsheet and holdings import validation; API: validate_reference_dataset, commit_reference_import; EQ: DAT-73
- data/retrieval_batch.py [574] batched, rate-limited, cached, checkpointed retrieval; API: BatchRetriever, ProviderRateLimiter; EQ: DAT-71
- data/rss_provider.py [43] RSS provider, probe only; API: RssProvider; EQ: -
- data/stooq_provider.py [83] Stooq provider, probe only; API: StooqProvider; EQ: -
- data/tiingo_provider.py [304] Tiingo OHLCV adapter, hourly and daily quota; API: TiingoProvider; EQ: DAT-71
- data/twelvedata_provider.py [452] Twelve Data OHLCV adapter, sliding-window limiter; API: TwelveDataProvider, RateLimiter; EQ: DAT-71
- data/yfinance_provider.py [948] Yahoo prices, FX, metadata; process-wide pacer; API: YFinanceProvider, YahooPacer, classify_provider_error; EQ: DAT-69, DAT-70


### Modules: data (C: stock, SEC, funds, Sparebank data)
- data/capital_allocation.py [1485] Cash-flow quality, yields, reconciliation; API: capital_allocation_analysis; EQ: STK-21, STK-22
- data/capital_efficiency.py [1487] CAPM, WACC, cost-of-capital ledger, ROIC; API: compute_wacc, capm_cost_of_equity, capital_efficiency_analysis; EQ: STK-16..STK-20
- data/classification.py [1314] Point-in-time classification, confidence, sector adapter route; API: resolve_instrument_context, sector_adapter_route; EQ: STK-35
- data/earnings_surprise.py [323] Revenue SUE and filing reaction keyed to SEC receipt; API: compute_earnings_events, record_earnings_events; EQ: STK-25, STK-26
- data/esef_extensions.py [95] Reviewed ESEF extension-concept mappings; API: load_config, issuer_extension, equity_member_facts; EQ: none
- data/esef_provider.py [590] Bounded filings.xbrl.org ESEF adapter; API: FilingsXbrlOrgProvider, fetch_stock_fundamentals; EQ: none
- data/euronext_listing.py [448] Daily Euronext Oslo listing capture, savings-bank view; API: capture_euronext_oslo_listing, savings_bank_view; EQ: none
- data/fund_adapters.py [761] SEC N-PORT/N-CEN adapters, fund evidence authority; API: parse_sec_nport_archive, resolve_fund_evidence, run_sec_fund_adapters; EQ: FND-03
- data/fund_documents.py [480] Fund document registry and checksum-bound import; API: register_document, build_document_inventory, import_etf_document; EQ: FND-05
- data/fund_holdings.py [754] Holdings normalisation, authority rank, as-of selection, splits; API: normalise_holdings, select_holdings_as_of, holdings_splits; EQ: FND-01, FND-02
- data/fund_identity.py [465] Fund hierarchy, lifecycle, point-in-time evidence and readiness; API: select_prospective_fund_evidence, fund_recommendation_readiness; EQ: FND-04
- data/fundamentals.py [1011] Fundamental evidence contract, source merge, freshness; API: build_fundamental_evidence, merge_fundamental_sources, assess_fundamental_row; EQ: STK-30, STK-31
- data/oam_adapters.py [1307] National OAM filing-discovery adapters; API: oam_adapter_for_country, import_local_oam_export; EQ: none
- data/parsed_disclosures.py [1792] Store, import, review of parsed KID, SFDR, methodology, ETF reports; API: import_etf_report, review_etf_report; EQ: FND-05
- data/peer_cohort_store.py [479] Immutable store for exact peer-cohort replay; API: PeerCohortStore, read_peer_cohort_projection; EQ: none
- data/pillar3_extract.py [249] Candidate figures from Pillar 3 PDFs; API: extract_figures, detect_period; EQ: none
- data/pillar3_queue.py [214] Queue to confirm Pillar 3 figures; API: load_queue, merge_extraction, decide; EQ: none
- data/savings_bank_universe.py [130] Adds missing Norwegian savings banks to the universe; API: missing_savings_banks, sync; EQ: none
- data/sec_cik_history.py [84] Point-in-time ticker window to SEC CIK; API: map_cik, cik_text; EQ: STK-32
- data/sec_cover_identity.py [231] Dated SEC cover identities, window binding; API: parse_cover, identity_spans, select_bindings; EQ: STK-32
- data/sec_edgar_bulk.py [1102] Bounded SEC nightly bulk ZIP acquisition; API: fetch_bulk; EQ: none
- data/sec_edgar_provider.py [780] Keyless SEC EDGAR fundamentals adapter; API: SecEdgarProvider, fetch_stock_fundamentals; EQ: none
- data/sec_filing_documents.py [288] Shadow 8-K releases and 10-K sections via EdgarTools; API: fetch_8k, parse_8k, parse_10k_section_chunks; EQ: none
- data/sec_ownership.py [392] Shadow SEC insider Form 3/4/5 and 13F evidence; API: insider_purchase_features, thirteenf_view, holder_share_change; EQ: STK-38
- data/sec_pit_facts.py [222] SEC companyfacts selection, publication gate, Q4; API: select_facts, fact_known_at, acceptance_index; EQ: STK-23, STK-24
- data/sp500_capture.py [158] Nightly S&P 500 capture and coverage census; API: capture_sp500, select_instrument_bindings; EQ: STK-37
- data/sp500_history.py [279] S&P 500 half-open intervals and cross-validation; API: build_intervals, cross_validate, intervals_from_fja; EQ: STK-33
- data/sparebank_intelligence.py [649] Strict parse of sparebank-intelligence-result.v1 envelope; API: parse_envelope_bytes, compute_content_hash, seal_envelope; EQ: STK-36
- data/sparebank_run_store.py [273] Immutable file store for validated Sparebank runs; API: SparebankRunStore, RunImportOutcome; EQ: STK-36 (not read)
- data/statement_normalisation.py [379] Period views and identity checks over filing facts; API: statement_view, statement_coverage, reconcile_statement_identities; EQ: STK-27
- data/stock_fundamentals.py [1186] Stock fundamentals store, one merge rule, FX, refresh; API: period_merge_gate, periods_for, fx_rate, statements_due; EQ: STK-28, STK-29
- data/stock_notes.py [100] Personal dated append-only stock notes; API: add_note, retract_note, list_notes; EQ: none
- data/stock_peer_picks.py [66] User-picked peers per stock; API: load_user_peers, set_user_peers; EQ: none
- data/stock_research.py [4075] Stock analytics: profitability, balance sheet, valuation, growth, Monte Carlo; API: build_stock_research_report, valuation_analysis, run_monte_carlo; EQ: STK-01..STK-03, STK-05..STK-14
- data/stock_sources.py [1393] Fetchers and parsers: SEC companyfacts, yfinance, ESEF; API: fetch_yfinance, parse_edgar_companyfacts, fetch_edgar; EQ: none
- data/stoxx600_history.py [111] Research-only STOXX 600 history from licensed CSV; API: load_history, membership_rows; EQ: STK-34
- data/trade_candidate_analysis.py [875] Price-only technical screen and vendor value scores; API: refresh_candidate_analysis, analyse_candidate_prices, fetch_candidate_prices; EQ: STK-39


### Modules: data (D: ETF economics and structure)
- data/etf_economics.py [1716] typed local ETF economics store, total-return evidence, tracking difference, closure proxy; API: calculate_etf_economics, EtfEconomicsStore, TotalReturnEvidence, ClosureProxyPolicy; EQ: FEA-19, FEA-20, FEA-21
- data/etf_structure.py [1966] fail-closed ETF structure and document-risk projection, confidence caps, stress; API: project_etf_structure, structure_confidence_caps, calculate_structural_stress, load_local_structural_evidence; EQ: FEA-24, FEA-25


### Modules: parsers

- parsers/__init__.py [1] package marker; API: -; EQ: -
- parsers/contracts.py [175] parse result, warning, fixture manifest contracts; API: ParseResult, ParseWarning, load_fixture_manifest; EQ: PAR-01
- parsers/esef_ixbrl.py [836] fail-closed ESEF/iXBRL package parser; API: parse_esef_package, map_ifrs_fact; EQ: PAR-04
- parsers/etf_report.py [636] bounded ETF report field extraction; API: parse_etf_report, parse_etf_report_in_child; EQ: PAR-03
- parsers/index_methodology.py [367] index-methodology parser, holdings check; API: parse_index_methodology, assess_methodology_holdings; EQ: PAR-03
- parsers/priips_kid.py [339] PRIIPs KID extraction; API: parse_priips_kid; EQ: PAR-02
- parsers/sec_facts.py [791] SEC companyfacts, point-in-time authority selection; API: parse_companyfacts, select_authoritative_facts; EQ: PAR-04
- parsers/sec_submissions.py [372] SEC submissions and filing history; API: parse_submissions; EQ: PAR-04
- parsers/sfdr.py [211] SFDR article classification; API: parse_sfdr, parse_sfdr_text; EQ: PAR-02


### Modules: features
- features/__init__.py [1] package marker; API: none; EQ: none
- features/benchmark_attribution.py [428] broad, sector, theme return attribution with cash legs; API: build_benchmark_attribution; EQ: FEA-29
- features/cash_comparison.py [841] currency- and vintage-matched cash comparison; API: build_cash_comparison, year_fraction, total_return_from_rate; EQ: FEA-26
- features/crowding.py [488] correlation clusters, theme and risk concentration; API: correlation_matrix, build_correlation_clusters; EQ: FEA-27
- features/drawdown.py [27] current and rolling maximum drawdown; API: drawdown, rolling_max_drawdown; EQ: FEA-10, FEA-11
- features/etf_economics.py [636] ETF liquidity, capacity, premium/discount, cost; API: calculate_etf_liquidity; EQ: FEA-22, FEA-23
- features/feature_pipeline.py [357] feature table, EUR basis, robust z-score; API: compute_features, latest_features, robust_zscore; EQ: FEA-15..FEA-18
- features/feature_store.py [638] leakage-safe feature and target store, drift; API: LocalFeatureStore, labels_available_by; EQ: FEA-34
- features/forecast_lab.py [1108] forecast grading, walk-forward, net value, diagnostics; API: build_forecast_lab_workspace, build_walk_forward_splits; EQ: FEA-36, FEA-37
- features/liquidity.py [49] traded turnover, liquidity score; API: traded_turnover, liquidity_score; EQ: FEA-12, FEA-13
- features/macro.py [649] macro context, vintage-exact indicators; API: build_macro_context, macro_indicator; EQ: FEA-30
- features/momentum.py [34] skip-month and weighted momentum; API: momentum, weighted_momentum; EQ: FEA-06, FEA-07
- features/overlap.py [808] direct holdings overlap, look-through exposure; API: calculate_direct_overlap; EQ: FEA-32
- features/panel.py [479] PIT cross-sectional panel, date-grouped folds; API: build_pit_panel, date_grouped_folds; EQ: FEA-33, FEA-35
- features/regime.py [858] regime score, portfolio fit, stress probability; API: build_market_regime, build_portfolio_fit_lookup, filtered_stress_probability; EQ: FEA-28, FEA-29, FEA-31
- features/returns.py [65] price cleaning, log returns, excess return; API: daily_log_returns, horizon_log_returns, excess_return; EQ: FEA-01..FEA-05
- features/synthetic_scenarios.py [286] labelled synthetic fixtures, never evidence; API: SyntheticScenarioGenerator; EQ: FEA-38
- features/training_centre.py [1241] experiment, artefact, model-governance registry; API: LocalTrainingRegistry; EQ: FEA-39
- features/trend.py [13] simple moving average; API: simple_moving_average; EQ: FEA-14
- features/volatility.py [29] realised and EWMA volatility; API: realised_volatility, ewma_volatility; EQ: FEA-08, FEA-09


### Modules: signals (`src/etf_cockpit/signals/`, 12 files)
- signals/__init__.py [1] package docstring: signal scoring, gates and action mapping; API: none; EQ: none
- signals/actions.py [232] score + confidence + weights to preliminary action; gate result to final action and advisory wording; API: preliminary_action, apply_gate_result, advisory_action, public_research_state; EQ: SIG-29, SIG-30, SIG-31
- signals/canonical_scoring.py [1029] canonical v3 score contract: policy load, domain separation, confidence, structure cap, vintage fingerprint; API: build_canonical_score, load_score_policy, canonical_score_from_signal_row, rank_domain_weights; EQ: SIG-03, SIG-08, SIG-09, SIG-10, SIG-11, SIG-12
- signals/explanations.py [38] plain-text explanation of one signal row; API: explain_signal; EQ: none (text only)
- signals/feature_drivers.py [785] informational feature-driver rows, each bound to a claim hash; claims without traceable provenance become the text "unavailable (non-traceable claim; source provenance unavailable)."; API: build_feature_drivers, deterministic_driver_claim, claim_binding_hash, normalise_bound_claim; EQ: none (bounds: score 0..10, peer_percentile 0..100, coverage 0..1; claim hash = SHA-256)
- signals/friction_edge.py [273] friction-adjusted expected return and propose-or-hold gate; API: estimate_friction_adjusted_return, evaluate_friction_gate, estimate_friction_edge; EQ: SIG-35, SIG-36, SIG-37
- signals/gates.py [97] risk gates on a candidate action (blocked and warning codes); API: evaluate_risk_gates; EQ: SIG-28
- signals/quality_momentum.py [295] point-in-time quality-momentum reference strategy (`quality_momentum.v1`); API: build_quality_momentum_frame, quality_momentum_weights; EQ: SIG-39
- signals/scoring.py [207] cross-sectional component scores, action composite, confidence; API: component_scores, row_components, asset_class_labels; EQ: SIG-04, SIG-05, SIG-06
- signals/signal_pipeline.py [758] per-instrument signal generation: freshness, features, forecasts, edge-to-cost, gates, action; API: generate_signals, price_freshness_by_instrument; EQ: SIG-32, SIG-33, SIG-34
- signals/simple_scores.py [5511] simple score engine (10-point scale): components, evidence, labels, ranking, scoreboard I/O; API: build_simple_instrument_scores, rank_and_finalize_scores, combine_component_scores, decision_from_score; EQ: SIG-01, SIG-02, SIG-13..SIG-27, SIG-40
- signals/strategy_templates.py [464] versioned, non-executable strategy template matching (`configs/strategy_templates_v1.yaml`); API: load_strategy_templates, compute_template_matches, match_templates, strategy_template_frame; EQ: SIG-38

### Modules: models (`src/etf_cockpit/models/`, 20 files)
- models/__init__.py [1] package docstring: forecasting adapters and baseline models; API: none; EQ: none
- models/base.py [26] forecast adapter contract (`ModelInput`); API: ModelInput; EQ: none
- models/baseline_models.py [142] deterministic momentum-shrunk baseline forecast; API: baseline_forecast, observed_history_is_sparse; EQ: MOD-01
- models/calibration.py [1206] conformal calibration, realised-outcome tables, probability admission, per-horizon scoring rules, forecast target registry; API: calibrate_forecast_distribution, evaluate_forecast_calibration, probability_admission, horizon_calibration_scores; EQ: MOD-06, MOD-07, MOD-08, MOD-09, MOD-13
- models/chronos2_adapter.py [120] Chronos-2 adapter, shadow only (never counts toward promotion); API: Chronos2Adapter; EQ: MOD-12 (shadow rule)
- models/coverage_audit.py [485] coverage and subgroup model-monitoring evidence (`coverage-audit.v1`); API: build_coverage_audit, write_coverage_audit, coverage_summary_lines; EQ: MOD-23
- models/cross_sectional_ranker.py [278] optional LightGBM ranker on the PIT panel (`gbdt_rank_63`, research/shadow); API: fit, score, walk_forward_scores, challenger_policy; EQ: MOD-22
- models/distribution_store.py [272] forecast distribution validation, quantile completion, coverage widening, cost reconciliation; API: complete_return_quantiles, widen_for_coverage, net_return_distribution, build_distribution_record; EQ: MOD-02, MOD-03, MOD-04
- models/ensemble.py [114] ensemble weights and weighted-mixture quantiles; API: effective_ensemble_weights, mixture_quantiles; EQ: SIG-07, MOD-05
- models/forecast_scores.py [1085] forecast file loading, universe filter, forecast score and ensemble return distributions; API: load_latest_forecasts, forecast_component_maps, forecast_score_details, forecast_return_distributions; EQ: MOD-10, MOD-11
- models/local_weights.py [331] local model weight inventory (timesfm, toto 4m, toto 1b, chronos2, optional timesfm3), safetensors header summary (header limit 50,000,000 bytes), checkpoint content hash; weight suffixes .safetensors, .bin, .pt, .pth, .ckpt; API: model_weight_inventory, checkpoint_content_sha, read_safetensors_header, format_model_inventory_line; EQ: none (inventory only)
- models/model_promotion.py [578] evidence-based promotion of optional forecast models vs baseline (floors 100 matured, 5 origins); API: evaluate_model_promotions, promotion_floors, evidence_start, matured_probability_frame; EQ: MOD-12
- models/model_zoo.py [378] local model-zoo catalogue and deterministic research baselines (`model-zoo.v2`); API: run_model_zoo, model_zoo_catalogue, model_zoo_frame, ModelCard; EQ: MOD-19
- models/monitoring.py [260] point-in-time drift assessment and net-of-cost performance comparison; API: assess_drift, compare_net_performance, DriftAlert, DriftAssessment; EQ: MOD-16, MOD-17
- models/registry.py [143] model availability, diagnostics and the scoring gate for optional models; API: model_availability, model_diagnostics, require_scoreable_model, ModelScoringRejected; EQ: MOD-23
- models/timesfm3_adapter.py [58] TimesFM 3 adapter (subclass of the TimesFM adapter); API: TimesFM3Adapter; EQ: MOD-20
- models/timesfm_adapter.py [579] TimesFM 2.5 adapter, level forecast to log-return conversion, P(return > 0); API: TimesFMAdapter, timesfm_level_forecast_to_results, probability_positive_return; EQ: MOD-20
- models/toto_adapter.py [507] Toto 2.0 adapter and quantile to log-return conversion; API: TotoAdapter, toto_quantiles_to_log_return_results; EQ: MOD-21
- models/uncertainty.py [409] uncertainty decomposition, uncertainty gate reasons, seeded replayable scenarios; API: decompose_forecast_uncertainty, uncertainty_gate_reasons, generate_scenarios, replay_scenarios; EQ: MOD-14, MOD-15
- models/volatility_models.py [115] shadow GJR-GARCH(1,1) volatility challenger vs EWMA baseline, QLIKE report; API: ewma_variance_forecast, gjr_garch_variance_forecast, qlike, volatility_model_report; EQ: MOD-18


### Modules: analysis (stock, sector adapters, Sparebank)
- analysis/__init__.py [1] package docstring; API: none; EQ: none
- analysis/bank_metric_facts.py [422] bank metric facts from statement rows; API: _financial_metric_facts (private only); EQ: ANA-20
- analysis/cyclical_sector_adapters.py [923] cyclical-sector evidence to projection; API: build_cyclical_projection, verify_cyclical_projection; EQ: ANA-21
- analysis/financial_sector_adapters.py [764] bank, insurer, asset-manager evidence to projection; API: build_financial_institution_projection; EQ: ANA-19
- analysis/formula_registry.py [130] one formula ID per stock metric; API: FormulaSpec, formula_for, formula_ids; EQ: none
- analysis/innovation_sector_adapters.py [799] innovation-sector evidence to projection; API: build_innovation_projection; EQ: ANA-23
- analysis/peer_cohorts.py [1284] peer cohorts and robust peer percentile; API: construct_cohort, calculate_peer_metric, build_peer_projection; EQ: ANA-15..17
- analysis/real_asset_sector_adapters.py [538] REIT, utility, infrastructure evidence to projection; API: build_real_asset_projection; EQ: ANA-22
- analysis/screening.py [331] deterministic local screen queries; API: run_screen, bind_query, records_checksum; EQ: ANA-26
- analysis/sparebank/__init__.py [155] Sparebank suite exports; API: re-exports; EQ: none
- analysis/sparebank/bank_economics.py [678] bank normalisation, capital, credit, funding maths; API: owner_normalisation, build_bank_economics, capital_resilience; EQ: ANA-SB-07
- analysis/sparebank/book_calcs.py [372] pure book equations, None on missing input; API: net_interest_margin, justified_price_to_book, cet1_headroom; EQ: ANA-SB-08
- analysis/sparebank/claim.py [720] routing, owner-claim state and path, suite entry; API: routing, build_claim_state, analyse_sparebank_ec; EQ: ANA-SB-04..06
- analysis/sparebank/dividends.py [61] EC distribution history and trailing yield; API: dividend_history; EQ: ANA-SB-13
- analysis/sparebank/events.py [337] structural events and merger economics; API: analyse_events, rights_issue, merger_bridge; EQ: ANA-SB-12
- analysis/sparebank/models.py [193] frozen contracts for the suite; API: ECClaimState, SparebankAnalysis, SparebankScorecard; EQ: none
- analysis/sparebank/scorecard.py [660] coverage-aware anchor scorecard with hard gates; API: build_sparebank_scorecard; EQ: ANA-SB-01..03
- analysis/sparebank/valuation.py [669] owner per-EC valuation, IRR, shortfall, order depth; API: owner_valuation, valuation, executable_order; EQ: ANA-SB-09..11
- analysis/stock_evidence.py [1887] stock evidence and three score components; API: build_stock_evidence, linear_score, label_boundaries_from; EQ: ANA-02, 04, 09, 11-14
- analysis/stock_labels.py [146] sector and country labels; API: sector_label, country_label; EQ: none
- analysis/stock_metrics.py [1056] canonical stock ratios, TTM windows, currency; API: known_periods, flow_window, roe, roic; EQ: ANA-01, 03, 05-08, 10
- analysis/stock_peers.py [149] automatic peers by sector, region, size band; API: auto_peers, effective_peers, size_band; EQ: ANA-18
- analysis/stock_text.py [179] number format and plain-language stock text; API: describe_stock, score_headline; EQ: none
- analysis/stock_universe.py [815] universe evidence, as-traded prices, market inputs; API: build_universe_evidence, market_inputs; EQ: ANA-24, 25


### Modules: analysis (funds, fixed income, ETF, candles)

- analysis/candles/__init__.py [23] Re-exports low-authority OHLCV candle helpers; API: calculate_candle_features, detect_candle_templates; EQ: none
- analysis/candles/backtest_safety.py [186] Next-bar-open candle template simulation; ambiguous stop/target bars get no fill; API: backtest_candle_templates; EQ: ANA-72
- analysis/candles/features.py [160] Adjusted-basis OHLCV validation and descriptive candle features; API: prepare_adjusted_ohlcv, validate_ohlcv, calculate_candle_features; EQ: ANA-70
- analysis/candles/templates.py [122] Gap and rejection candle templates with capped score contribution (no action); API: detect_candle_templates, score_candle_contribution; EQ: ANA-71
- analysis/etf_tax_context.py [662] Optional non-advisory ETF tax, withholding and currency context; API: calculate_net_return_scenario, build_currency_context, build_etf_tax_context_panel; EQ: ANA-66, ANA-67
- analysis/fixed_income_analytics.py [903] Decimal bond analytics: accrued, price/yield, duration, YTC, curve value; API: calculate_fixed_income_analytics, accrued_interest, yield_from_clean_price; EQ: ANA-40..45
- analysis/fixed_income_returns.py [390] Point-in-time bond return decomposition (carry, roll, rate, spread, net); API: calculate_fixed_income_return_decomposition, uncalibrated_fixed_income_distribution; EQ: ANA-46, ANA-47
- analysis/fixed_income_risk.py [512] Bond component and curve-shock scenario risk with portfolio aggregation; API: calculate_fixed_income_risk, aggregate_portfolio_scenarios, CurveShock; EQ: ANA-48, ANA-49
- analysis/fixed_income_screener.py [618] Advisory bond screener: peer ladder, risk-penalised score, rank, bootstrap; API: build_fixed_income_screener, load_fixed_income_screener_config; EQ: ANA-50, ANA-51
- analysis/fund_analysis.py [1161] Ordinary-fund NAV total return, fee stack, applicability, lifecycle risk; API: analyze_fund, load_fund_analysis_config, FundAnalysisRecord; EQ: ANA-52..54
- analysis/fund_forecasts.py [540] Exact-horizon fund return quantiles with split-conformal calibration; API: forecast_fund_return, project_fund_recommendation, FundCalibrationEvidence; EQ: ANA-55, ANA-56
- analysis/fund_peers.py [968] Fund peer cohorts, share-class collapse, benchmark excess and tracking metrics; API: build_fund_peer_cohort, calculate_fund_benchmark_metrics; EQ: ANA-57, ANA-58
- analysis/fund_screener.py [781] Advisory top-N fund screener: funnel, tiered percentile score, country/sector views; API: build_fund_screener, parse_fund_screener_config; EQ: ANA-59, ANA-60
- analysis/look_through.py [1394] Point-in-time ETF holdings look-through: weights, concentration, exposures, P/E, ROIC; API: calculate_look_through, LookThroughSummary; EQ: ANA-61..65
- analysis/macro_regime_scenarios.py [711] Context-only macro scenario rows from dated evidence; no score or forecast authority; API: build_macro_scenario_context, verify_macro_scenario_context, macro_scenario_hash; EQ: ANA-68
- analysis/parity_report.py [905] Read-only parity of saved analysis, portfolio, proposal and package evidence; API: build_parity_report, compare_source_package, canonical_snapshot_hash; EQ: ANA-69


### Modules: analysis/decision
- analysis/decision/__init__.py [97] re-exports decision contracts, registry and composers; API: ScoredMetric, build_instrument_assessment, compose_etf_decision; EQ: none
- analysis/decision/contracts.py [341] frozen decision value contracts, execution_allowed=false guards; API: ScoredMetric, DomainSlot, OpportunityResult, ScoreAuthorityFlags; EQ: DEC-07
- analysis/decision/domains.py [776] metric registry and peer-relative domain scoring; API: load_domain_registry, build_instrument_assessment; EQ: DEC-01..04
- analysis/decision/etf.py [1230] ETF vehicle and equity-exposure decision composition; API: compose_etf_decision; EQ: DEC-11..13
- analysis/decision/gates.py [459] critical-evidence gates, score gate, authority flags; API: evaluate_critical_gates, evaluate_score_gate, score_authority_flags; EQ: DEC-05..07
- analysis/decision/opportunity.py [1273] opportunity percentiles, benchmark rankers, VWCE net-excess state; API: build_opportunity_results, load_opportunity_policy; EQ: DEC-08..10
- analysis/decision/rank_validation.py [2954] PIT rank replay, validation, promotion, cutover, monitoring; API: replay_rank_panel, evaluate_rank_validation, promotion_decision, resolve_rank_cutover; EQ: DEC-16..21
- analysis/decision/shadow_run.py [702] runs decision v1 beside v3, writes shadow JSON; API: run_decision_shadow; EQ: DEC-22
- analysis/decision/stock.py [1232] stock underwriting, valuation and route composition; API: compose_stock_decision, load_stock_decision_map; EQ: DEC-14, DEC-15


### Modules: portfolio (A: risk, optimisation, costs, selection)
- portfolio/__init__.py [1] package docstring; API: -; EQ: -
- portfolio/allocation.py [57] target vs current drift bands; API: allocation_frame, exposure_summary; EQ: PRT-32
- portfolio/attribution.py [908] linked return, cost, factor attribution; API: build_performance_attribution; EQ: PRT-30
- portfolio/benchmark_reference.py [1172] canonical benchmark, VWCE series checks; API: resolve_canonical_reference, vwce_benchmark_series; EQ: PRT-34
- portfolio/benchmark_reference_contract.py [1997] benchmark, cash, peer contract types; API: CONTRACT, REFERENCE_METHODS; EQ: PRT-34
- portfolio/benchmark_relative_diagnostics.py [1034] relative-return reconciliation, TWR/MWR; API: build_benchmark_relative_report, build_relative_performance; EQ: PRT-31
- portfolio/cost_table.py [118] month-end round-trip cost table; API: build_pit_cost_table; EQ: PRT-14
- portfolio/costs.py [697] execution-cost-v1 estimate, fill feasibility; API: estimate_execution_cost, fill_feasibility; EQ: PRT-12, PRT-13
- portfolio/currency.py [256] PIT currency projection; API: project_portfolio_currency, session_fx_rate; EQ: PRT-29
- portfolio/expected_returns.py [180] equilibrium prior, Black-Litterman; API: black_litterman_posterior; EQ: PRT-08
- portfolio/exposure_cube.py [739] conserved look-through exposure cube; API: build_portfolio_exposure_cube; EQ: PRT-33
- portfolio/factor_risk.py [921] factor exposures, returns, decomposition; API: build_factor_risk_report; EQ: PRT-18, PRT-19
- portfolio/forecast_aggregation.py [1151] Gaussian-copula portfolio forecast; API: build_portfolio_forecast_snapshot; EQ: PRT-27
- portfolio/goals_constraints.py [1014] after-trade constraints, what-if, alerts; API: evaluate_constraints, build_what_if_scenario; EQ: PRT-23
- portfolio/holdings.py [60] holdings and value with coverage; API: portfolio_value_with_coverage; EQ: PRT-32
- portfolio/optimiser.py [1130] constrained weights, optimality certificate; API: PortfolioOptimiser, optimiser_fingerprint; EQ: PRT-01..06
- portfolio/optimiser_skfolio.py [95] optional skfolio solvers; API: solve_skfolio; EQ: PRT-07
- portfolio/rebalancing.py [807] drift score, trade sizing, alternatives; API: rebalance_score, build_rebalance_report; EQ: PRT-15, PRT-17
- portfolio/risk.py [78] single-ETF cap gate; API: projected_weight_allowed; EQ: PRT-16
- portfolio/risk_analytics.py [225] limit status, correlation, drawdown share; API: return_correlation_matrix; EQ: PRT-20
- portfolio/risk_profiles.py [741] five advisory risk profiles; API: project_risk_profile; EQ: PRT-24
- portfolio/robust_risk.py [787] covariance estimators, VaR/ES, bootstrap; API: build_robust_risk_report, ledoit_wolf_covariance; EQ: PRT-09..11
- portfolio/selection_slices.py [209] slice views of a selection run; API: materialise_selection_slices; EQ: PRT-26
- portfolio/sparebank_constraints.py [149] position-size ceilings; API: compute_ceilings, apply_ceiling; EQ: PRT-28
- portfolio/stress_testing.py [461] scenario shocks, reverse stress; API: run_stress_scenario, reverse_stress; EQ: PRT-21, PRT-22
- portfolio/top_n_selection.py [954] midrank utility ranking, bootstrap stability; API: build_selection_run, marginal_active_risk; EQ: PRT-25


### Modules: portfolio (B: ledger, valuation, paper trading, bots)
- portfolio/calendar.py [857] point-in-time portfolio events and projected cash flows; API: build_portfolio_calendar, PortfolioEvent; EQ: PRT-61
- portfolio/event_controls.py [126] explicit event blackout policy, replay-verified; API: evaluate_event_control, verify_event_control; EQ: PRT-60
- portfolio/holdings_table.py [692] read-only holdings table joining bound snapshots; API: build_portfolio_holdings_table; EQ: none (join, 1e-12 rel/1e-9 abs snapshot check)
- portfolio/ledger.py [770] double-entry SQLite ledger, balanced postings, reversals; API: Ledger, LedgerPosting, LedgerInvariantError; EQ: PRT-44
- portfolio/ledger_projection.py [384] point-in-time ledger replay, trial balance, FX cash; API: replay_ledger, LedgerReplay; EQ: PRT-45
- portfolio/maturity_ladder.py [291] bond cash-flow ladder by payment date; API: build_portfolio_maturity_ladder; EQ: PRT-61
- portfolio/paper_bot_challengers.py [172] B2-o weight engine and B1-r ranker scores for forward run; API: build_challenger_engines, known_prices; EQ: PRT-53
- portfolio/paper_bots.py [1589] forward-only paper bot decision recorder (stage A); API: run_paper_bots, optimiser_challenger_engine; EQ: PRT-51, PRT-52, PRT-53
- portfolio/paper_bots_execution.py [1818] next-session-open paper execution of bot decisions (stage B); API: run_paper_bot_execution, PriceBook, forward_track; EQ: PRT-54, PRT-55
- portfolio/paper_bots_readiness.py [894] data-readiness launch gate for replay and bots; API: evaluate_readiness, paper_bot_readiness_failure, load_thresholds; EQ: PRT-56
- portfolio/paper_bots_replay.py [230] labelled conditional historical replay of paper bots; API: run_historical_replay; EQ: PRT-52
- portfolio/paper_bots_report.py [588] read-only bot performance report and uncertainty verdict; API: build_paper_bots_overview, build_track_report; EQ: PRT-57
- portfolio/paper_trading.py [3037] append-only hash-chained local paper account ledger; API: PaperLedger, ShadowCostPolicy, load_proposal_for_paper; EQ: PRT-47..50
- portfolio/performance_series.py [905] selectable performance series from saved daily snapshots; API: build_portfolio_performance_series, performance_series_to_csv; EQ: PRT-43
- portfolio/proposal_policy.py [601] deterministic non-executable proposal gates and authority checks; API: build_proposal_decision, save_proposal_decision, map_opportunity_decision_state; EQ: PRT-58, PRT-59
- portfolio/proposals.py [66] deprecated adapter over review report; API: create_manual_trade_proposal_report; EQ: none
- portfolio/reconciliation.py [948] statement-to-journal matching, append-only adjustments; API: reconcile_imports, apply_source_adjustment, map_source_account; EQ: PRT-46
- portfolio/review_reports.py [98] advisory non-executable portfolio review report; API: create_portfolio_review_report; EQ: PRT-58 (mapping)
- portfolio/sandbox.py [661] deterministic candidate portfolio analysis against bands and caps; API: analyse_candidate, create_candidate, holdings_checksum; EQ: PRT-62
- portfolio/valuation.py [771] daily snapshots, TWR linking, XIRR/Dietz MWR; API: build_daily_portfolio_snapshots, link_time_weighted_return, calculate_money_weighted_return; EQ: PRT-40..42


### Modules: backtest, trading, validation, governance, operations, audit, security, plugins
- audit/__init__.py [1] package docstring, local non-executable commentary; API: none; EQ: none
- audit/local_llm.py [472] loopback LLM audit commentary with provenance binding; API: generate_local_audit_commentary, check_local_llm_status, parse_local_llm_response; EQ: GOV-09
- audit/thesis_diary.py [1297] hash-chained thesis diary, replay and export; API: ThesisDiaryStore, build_thesis_entry, export_thesis_diary_packet; EQ: GOV-09
- backtest/__init__.py [1] package docstring, backtesting and strategy comparison; API: none; EQ: none
- backtest/benchmarks.py [223] baseline strategy weights and investable comparators; API: target_weights, momentum_weights, trend_weights; EQ: BKT-04, BKT-15
- backtest/engine.py [3082] daily-loop backtest, costs, capacity, overfitting diagnostics; API: run_backtest, run_backtest_cost_regimes, ai_added_value_vs_baseline; EQ: BKT-01..03, BKT-05..09, BKT-13..15
- backtest/event_engine.py [650] deterministic order-level replay on certified calendars; API: EventDrivenBacktest, CertifiedSessionCalendar, MarketEvent; EQ: BKT-16
- backtest/metrics.py [779] return, risk, drawdown and tail statistics; API: performance_metrics, max_drawdown, tail_event_diagnostics; EQ: BKT-10..12
- governance/__init__.py [1] package docstring, governance and static boundary checks; API: none; EQ: none
- governance/architecture_boundaries.py [142] presentation-layer import boundary scan; API: find_violations, build_report; EQ: GOV-06
- governance/capability_scope.py [359] strategy and instrument capability resolution; API: resolve_strategy_capability, resolve_instrument_capability; EQ: GOV-03
- governance/gate_policy.py [200] ordered gate ladder to research state and flags; API: resolve_authority, PortfolioContext; EQ: GOV-01
- governance/migrations.py [632] v1.x action to schema 2.0 state migration; API: migrate_legacy_action, migrate_records; EQ: GOV-04
- governance/models.py [744] immutable checksummed policy models and validators; API: PolicyModel, AuthorityMatrixPolicy, GatePolicy; EQ: GOV-02
- governance/product_scope.py [672] fail-closed policy YAML loaders and contract checks; API: load_product_governance, load_authority_matrix, load_strategy_scope; EQ: GOV-02
- governance/release_certification.py [301] release evidence report, blocked until all checks pass; API: release_certification_report; EQ: GOV-05
- governance/static_checks.py [1271] static scan for execution, broker and credential code; API: run_static_execution_boundary_check, validate_rejection_registry; EQ: GOV-06
- governance/supply_chain_intake.py [313] offline dependency provenance report, HMAC signature; API: supply_chain_intake_report, sign_supply_chain_registry; EQ: GOV-07
- operations/__init__.py [5] package docstring, typed operational records; API: none; EQ: none
- operations/event_store.py [143] hash-verified trace reader with tail quarantine; API: load_events_with_tail_recovery, append_operational_event, current_activity_view; EQ: OPS-01
- operations/models.py [91] typed operational event and write-transaction records; API: OperationalEvent, WriteTransaction; EQ: none
- operations/recovery.py [660] write-transaction journal and startup recovery; API: begin_write_transaction, mark_transaction_ready, recover_incomplete_transactions; EQ: OPS-02
- plugins/__init__.py [21] package docstring, allow-listed plugin contracts; API: none; EQ: none
- plugins/builtins.py [174] built-in plugin records and status rows; API: default_plugin_registry, plugin_status_rows; EQ: OPS-03
- plugins/contracts.py [164] strict plugin manifest, health, result, read-only context; API: PluginManifest, PluginContext, PluginResult; EQ: OPS-03
- plugins/registry.py [305] allow-list registration, safe invoke, conformance probe; API: PluginRegistry, PluginRegistrationError; EQ: OPS-03
- plugins/sparebank_model.py [82] local importer for Sparebank run envelopes; API: SparebankModelAdapter, register_sparebank_model; EQ: none
- security/__init__.py [25] package docstring, fail-closed security helpers; API: none; EQ: none
- security/credentials.py [221] Windows DPAPI provider credential vault; API: CredentialVault, canonical_provider_account; EQ: GOV-08
- security/policy.py [338] security policy, URL, token, redaction and finding checks; API: load_security_policy, validate_network_url, verify_local_api_request, redact_secrets; EQ: GOV-08
- trading/broker_contracts.py [100] read-only broker evidence contracts, no credentials; API: BrokerPosition, BrokerCash, BrokerSnapshot; EQ: TRD-08
- trading/broker_reconciliation.py [659] read-only broker versus local state comparison; API: reconcile_broker_state, BrokerBreakKind; EQ: TRD-08
- trading/canary.py [722] paper-only canary stages and promotion gates; API: CanaryController, CanaryConfig, seal_evidence; EQ: TRD-07
- trading/cash_reservation.py [502] decimal cash reservation and buying power; API: CashReservationService, InsufficientBuyingPower; EQ: TRD-05
- trading/fixture_broker.py [39] in-memory read-only broker fixture; API: FixtureBrokerAdapter; EQ: TRD-08
- trading/incidents.py [562] append-only hash-chained incident journal; API: IncidentJournal, run_operational_drill; EQ: TRD-09
- trading/order_lifecycle.py [1162] SQLite order state machine, fills, settlement dates; API: OrderLifecycle, OrderState, ALLOWED_TRANSITIONS; EQ: TRD-06
- trading/pre_trade_controls.py [823] ordered fail-closed order checks, overrides, kill switch; API: PreTradeControls, PreTradeLimits, PreTradeDecision; EQ: TRD-01, TRD-02
- trading/tca.py [451] fill cost attribution and calibration; API: TCACalculator, calibrate_completed_fills; EQ: TRD-03, TRD-04
- validation/__init__.py [21] package docstring, leakage-safe validation contracts; API: none; EQ: none
- validation/inference.py [121] AR(1) Student-t mean inference and claim test; API: mean_inference, evaluate_claim, select_trial; EQ: VAL-03, VAL-07
- validation/optimisation.py [1245] bounded search, pruning, walk-forward tuning with OD-4 gate; API: run_bounded_optimisation, run_walk_forward_tuning; EQ: VAL-08, VAL-10
- validation/protocol.py [794] walk-forward splits, deflated Sharpe, PBO, FDR, promotion checks; API: build_walk_forward_splits, evaluate_trials, promotion_threshold_checks; EQ: VAL-01, VAL-02, VAL-04..06
- validation/tuning_panel.py [165] dense score-component panel and rank-IC objective; API: load_tuning_panel, PanelRankIc; EQ: VAL-11
- validation/tuning_registry.py [330] tunable knob registry and defaults; API: load_tuning_registry, TuningRegistry; EQ: VAL-09


### Modules: application
Paths relative to src/etf_cockpit. No EQ field = no own card; no API field = no key function.
- application/__init__.py [1] package ports and facades
- application/absolute_merit.py [323] absolute-merit evidence, decision shadow; API: build_absolute_merit; EQ: APP-04
- application/activity_results.py [35] unavailable-result contract; API: activity_result_error
- application/alerts.py [274] local alerts: generate, read, dismiss, snooze; API: generate_local_alerts
- application/analysis_depth.py [1613] analysis-depth profiles, resource plans, stage cache keys; API: stage_cache_key
- application/api.py [1084] in-process typed query and command API; API: LocalApplicationApi
- application/architecture.py [23] import-boundary report for Diagnostics
- application/backtest_service.py [696] backtest run, cache, bound artefacts; API: BacktestService; EQ: APP-13
- application/backup_maintenance.py [11] startup backup temp sweep
- application/benchmark_reference.py [38] benchmark and cash reference access
- application/bulk_run.py [671] resumable bulk instrument analysis; API: BulkAnalysisService
- application/chatgpt_review.py [64] ChatGPT review-pack export, audit import; API: ChatGPTBridge; EQ: APP-10
- application/contracts.py [613] frozen typed API contracts; API: QueryRequest, PageView
- application/daily_paper.py [462] nightly single-writer paper workflow; API: run_daily_paper; EQ: APP-09
- application/data_readiness.py [14] alias of portfolio readiness gate; EQ: APP-09
- application/data_service.py [1652] provider refresh, validated commit, local import; API: DataService; EQ: APP-05, APP-06
- application/decision_views.py [300] opportunity, rank routing, screen rows; API: route_decision_rank_rows
- application/derived_cache.py [612] derived-cache binding metadata and codecs
- application/diagnostics_views.py [102] parity and resource diagnostics
- application/digest.py [495] bounded deterministic Dashboard digest; API: build_digest
- application/docling_worker.py [286] optional Docling PDF child worker; API: run_docling
- application/document_parsers.py [46] KID, SFDR, methodology parser entries
- application/economics_inputs.py [215] ETF economics, total-return inputs for snapshot
- application/etf_economics_view.py [398] ETF economics panel; API: build_etf_economics_panel
- application/evidence_documents.py [36] retained evidence document copies
- application/factor_risk_views.py [193] PIT factor-risk panel; API: load_bound_factor_risk_panel
- application/feature_observations.py [71] feature vintage per forward session; API: record_feature_observations; EQ: APP-09
- application/feature_service.py [192] feature computation, bound artefacts; API: FeatureService; EQ: APP-02
- application/filing_ingestion.py [385] SEC, ESEF, OAM raw capture and provenance
- application/filing_ingestion_workflows.py [797] SEC, ESEF, OAM ingestion workflows; API: import_esef_package
- application/financial_institution_views.py [658] bank evidence read model
- application/fixed_income_views.py [888] fixed-income terms, analytics, risk, screener
- application/forecast_lab_inputs.py [40] Forecast Lab inputs from snapshot
- application/forecast_run.py [197] forecast recipe, pipeline steps; API: run_pipeline_steps; EQ: APP-12
- application/forecast_service.py [1119] baseline and optional forecasts; API: ForecastService; EQ: APP-12
- application/headless_session.py [529] headless workflows, writer guard; API: cross_process_writer_guard, HeadlessSession; EQ: APP-10
- application/identity_views.py [429] identity, classification, peer-cohort views
- application/incident_status.py [50] paper incident freeze projection
- application/instrument_detail_loader.py [61] headless instrument-detail loader
- application/instrument_detail_view.py [3411] instrument detail view model, ETF panels; API: build_instrument_detail
- application/interactive_profile_run.py [290] bind depth runs to snapshot universe
- application/macro_context.py [443] bind macro producers to PIT snapshot
- application/market_clock.py [333] market-clock diagnostics facade
- application/market_views.py [450] market series, structure, look-through views
- application/mcp_data_views.py [149] MCP data health, import, rollback, backfill; EQ: APP-06
- application/mcp_etf_views.py [182] MCP ETF holdings, overlap, disclosure tools
- application/mcp_universe_ops.py [202] MCP universe search, staging, import
- application/monthly_decision_template.py [1277] non-executable monthly decision evidence
- application/morning_fill.py [110] session-opens job for paper fills; API: run_morning_fill; EQ: APP-09
- application/official_filing_import.py [794] offline ESEF package import
- application/onboarding_profile.py [1172] investor profile validation, persistence
- application/operation_records.py [257] operation preview records
- application/overlap.py [260] direct ETF overlap evidence
- application/paper_bots_view.py [31] paper bots forward and replay view
- application/paper_manual_order.py [663] gate-checked manual paper proposal; API: preview_manual_paper_order; EQ: APP-16
- application/paper_views.py [214] paper trade, canary, incident, TCA views
- application/pit_history.py [294] PIT fundamentals history backfill (read-only)
- application/portfolio_imports.py [268] portfolio import staging, reconciliation; API: PortfolioImportApplication
- application/portfolio_optimiser.py [29] advisory optimiser workspace facade
- application/portfolio_sandbox.py [2210] portfolio candidates, analysis, draft proposals; API: analyse_portfolio_candidate; EQ: APP-15
- application/portfolio_valuation.py [113] valuation history commands and persistence
- application/portfolio_views.py [689] holdings, valuation, exposure read models
- application/programme_map.py [585] issue registry projection
- application/quality_programme.py [40] quality-programme evidence access
- application/rank_validation_service.py [1284] PIT rank validation, S-01 strategy; API: build_rank_validation_report; EQ: APP-17
- application/recovery_centre.py [145] error and recovery read model
- application/reference_context.py [459] benchmark reference, VWCE anchor context
- application/release_metadata.py [61] changelog excerpt, rebuild timestamp
- application/research_evidence.py [307] quarantined AI research evidence
- application/research_report.py [151] research report export, grounding check
- application/run_change_context.py [190] upstream context of two score runs
- application/runtime.py [29] job scheduler, startup migrations
- application/scope_facade.py [142] capability matrix projection
- application/score_backfill.py [1155] PIT score backfill, forward nightly run; API: backfill_score_history, score_as_of; EQ: APP-07, APP-08
- application/score_explain.py [194] score explanation, instrument comparison
- application/score_views.py [385] canonical score list, display penalty; API: apply_missing_data_penalty; EQ: APP-11
- application/scoreboard_publication.py [602] scoreboard write, publication binding; API: publish_scoreboard; EQ: APP-11
- application/screening_data.py [305] screener rows from snapshot evidence
- application/sec_bulk_import.py [790] SEC companyfacts bulk import
- application/sec_evidence_refresh.py [377] SEC earnings, Form 4, 8-K refresh; API: refresh_sec_evidence
- application/sec_submissions_import.py [1113] SEC submissions, raw-filing retention
- application/sector_views.py [138] sector projections
- application/selection_views.py [907] Top-N selection, goals workspaces
- application/settings.py [56] typed settings centre boundary
- application/signal_service.py [287] signal run, decision shadow guard; API: SignalService; EQ: APP-03
- application/snapshot_builder.py [379] cockpit snapshot assembly; API: build_snapshot; EQ: APP-01
- application/sparebank_evidence.py [409] bank economics evidence per EC
- application/sparebank_intelligence_audit.py [695] Sparebank owner-claim, decision audit
- application/sparebank_intelligence_workflow.py [501] claimant identity, MODEL_UPDATE workflow
- application/sparebank_opportunity.py [718] decision layer for Sparebank runs; API: decide
- application/sparebank_peers.py [287] Sparebank peer summary
- application/sparebank_refresh.py [548] certificate filings refresh, bank rescore; API: refresh_sparebanks
- application/status_views.py [313] compact MCP status aggregators
- application/stock_service.py [175] stock fundamentals refresh, universe evidence; API: refresh_universe_stock_fundamentals; EQ: APP-09
- application/stock_views.py [346] normal-stock page view model
- application/strategy_templates.py [83] strategy-template preferences facade
- application/stress_lab.py [408] Stress Lab scenario boundary
- application/structural_evidence.py [56] structural evidence, confidence caps
- application/ui_facade.py [624] presentation compatibility facade
- application/ui_views/__init__.py [0] package marker
- application/ui_views/changes.py [255] What Changed view model
- application/ui_views/comparison.py [138] Comparison view maths; API: price_index, monthly_gap; EQ: APP-18
- application/ui_views/feature_catalogue.py [95] Feature Catalogue view
- application/ui_views/forecast_lab.py [162] Forecast Lab chart view
- application/ui_views/help.py [115] Help and Glossary view
- application/ui_views/home.py [360] Home and Simple Scores view
- application/ui_views/portfolio.py [266] Portfolio Sandbox view maths; API: series_stats, herfindahl; EQ: APP-18
- application/ui_views/portfolio_optimiser.py [7] optimiser model-version view
- application/ui_views/sectors.py [504] Sectors and Countries view maths; API: concentration; EQ: APP-18
- application/ui_views/stock_research.py [348] Stock Research view
- application/ui_views/universe.py [184] Universe page view
- application/universe_fetch.py [849] full-universe fetch, staged promotion; API: fetch_full_universe; EQ: APP-14
- application/validation.py [250] read-only validation evidence previews
- application/validation_report.py [236] validation report, audit import, settings; API: import_audit_input; EQ: APP-10
- application/valuation_views.py [592] valuation evidence, allocation views
- application/workflow_handlers.py [215] durable handlers for headless workflows; API: headless_workflow_handlers; EQ: APP-10


### Modules: app, mcp, chatgpt_bridge, root, scripts
- __init__.py [3] package marker; `__version__ = "1.1.0b1"`
- app/__init__.py [1] Flet UI package marker
- app/assets/** [48 non-code files] bg_3200.jpg, inter.woff2, countries.geojson, globe_00-35.png, 9 icons
- app/command_palette.py [10] re-exports page search; API: search_commands; EQ: IFC-02
- app/components/__init__.py [29] re-exports reusable Flet components
- app/components/cards.py [55] panel, metric card, section header, evidence chip; API: panel, metric_card, evidence_chip
- app/components/chartkit/__init__.py [28] re-exports canvas chart library
- app/components/chartkit/bars.py [312] bar, grouped, stacked bar, histogram charts; API: bar_chart, histogram
- app/components/chartkit/core.py [479] shared scales, ticks, frame, hit-test, tooltip; API: Scale, nice_ticks, fmt
- app/components/chartkit/flow.py [219] Sankey and treemap charts; API: sankey, treemap
- app/components/chartkit/lines.py [379] line chart, drawdown panel, sparkline; API: Series, Band, draw_series
- app/components/chartkit/palette.py [86] chart colours and gradients; API: rgba, mix, ramp_color
- app/components/chartkit/radial.py [262] radar, donut, gauge charts; API: radar_chart, donut_chart, gauge
- app/components/chartkit/scatter.py [91] scatter bubble chart; API: scatter_bubble
- app/components/chartkit/surface.py [134] 3D shaded surface, fixed camera; API: surface3d
- app/components/charts.py [389] app chart builders; API: history_chart, equity_drawdown_chart, allocation_donut, score_meter
- app/components/depth_selector.py [716] analysis-depth selector model and control; API: DepthSummary, summarise_depth, timing_history
- app/components/fixed_income_views.py [373] read-only bond and maturity-ladder panels; API: fixed_income_bond_panel, portfolio_maturity_ladder_panel
- app/components/flet_compat.py [12] Flet padding and border shims; API: padding_symmetric, border_all
- app/components/glass_pages.py [37] glass page panel; API: page_panel
- app/components/globe.py [551] globe and map projection, exposure fill; API: ortho_project, country_at, exposure_fill
- app/components/governance_badges.py [75] authority and lifecycle badges, gate summary; API: status_badge, build_gate_summary
- app/components/kit/__init__.py [132] re-exports final-UI component kit
- app/components/kit/_base.py [128] kit primitives: text, gradients, shadows; API: txt, vgradient, hairline
- app/components/kit/controls.py [414] Segmented, Toggle, Button, Field, Disclosure
- app/components/kit/data.py [459] Tag, ScoreBar, Badge, ListRow, DataTable, EvidenceTable
- app/components/kit/flows.py [193] GateCheck, Pipeline, Stepper
- app/components/kit/legacy.py [420] legacy card helpers mapped onto the kit; API: glass_panel, kpi_tile, status_tag
- app/components/kit/surfaces.py [336] GlassCard, Well, Note, EmptyState, FloatingPanel, CardMenu
- app/components/kit/tiles.py [300] KpiTile, StatTile, KpiStrip, Headline, VerdictRing
- app/components/overlap.py [112] direct ETF overlap panel; API: overlap_evidence_panel
- app/components/portfolio_b_style.py [79] Portfolio B styling on the kit; API: panel, metric_card
- app/components/research_surface.py [171] decision tag, unavailable card, distribution range; API: decision_tag, unavailable_card
- app/components/risk_badges.py [15] severity-coloured risk badge; API: risk_badge
- app/components/shell/__init__.py [0] empty package marker
- app/components/shell/_glass.py [74] shell glass surface, divider, menu row; API: glass, divider
- app/components/shell/depth_dialog.py [153] analysis-depth dialog from footer; API: open_depth_dialog
- app/components/shell/dock.py [155] left dock of nine workspaces, Changes badge; API: Dock, build_dock; EQ: IFC-02
- app/components/shell/footer.py [185] footer rail: quality, as-of, forecast, depth, profile; API: Footer, build_footer
- app/components/shell/loading.py [118] instant shell and skeleton body; API: build_loading_view, skeleton_body
- app/components/shell/overlay.py [95] floating layer for menus, results, toasts; API: Overlay, Toast
- app/components/shell/page_descriptions.py [49] one-line description per route; API: PAGE_DESCRIPTIONS
- app/components/shell/page_menu.py [82] page menu of active workspace; API: PageMenu, build_page_menu
- app/components/shell/page_view.py [41] shell-page contract dataclasses; API: PageView, PageChrome
- app/components/shell/search.py [364] top-bar search: pages, instruments, glossary, commands; API: Search, search_universe
- app/components/shell/status.py [130] footer values and What-changed badge count; API: footer_values, material_change_count; EQ: IFC-02
- app/components/shell/topbar.py [246] top bar: title, page menu, search, view segments; API: TopBar, build_topbar
- app/components/simple_scores.py [686] Simple Scores legend, grouped sections, colours; API: simple_score_legend, simple_score_grouped_sections
- app/components/states.py [41] empty, unavailable, error panel; API: state_panel
- app/components/tables.py [170] accessible table; API: AccessibleTable
- app/components/valuation_lab.py [253] Stock Valuation Lab panel
- app/flet_app.py [407] Flet entry: page setup, background load, web/desktop run; API: run, main, initialise_page; EQ: IFC-09
- app/formatting.py [142] number, percent, currency, timestamp formatting; API: format_number, format_percent, format_currency
- app/pages/__init__.py [1] pages package marker
- app/pages/_glass.py [36] glass helpers for Universe and Map; API: glass, kpi_row
- app/pages/_l1a_common.py [23] page_view helper
- app/pages/_l2_common.py [257] evidence-page helpers: frame read, tables, unavailable reasons; API: read_frame, evidence_table
- app/pages/_l4a_common.py [28] text-field and body helpers
- app/pages/_lab_style.py [111] Lab adapters onto the kit; API: lab_page, panel, model_status_row
- app/pages/_p1_common.py [168] layout helpers for Home, Changes, Help; API: GridLayout, grid, workflow_button
- app/pages/_p2_common.py [84] dialog and input helpers for Universe and Map; API: glass_dialog, switch_row
- app/pages/_p3_common.py [230] layout and format helpers of Research pages; API: Grid, chart_well, open_route
- app/pages/_p4_common.py [247] layout helpers of Portfolio and Lab pages; API: GridLayout, status_tag, tile_grid
- app/pages/_sparebank_intelligence_view.py [313] Sparebank specialist-intelligence audit view; API: render_intelligence_audit
- app/pages/_sparebank_view.py [676] Sparebank equity-certificate workspace; API: render_sparebank_workspace
- app/pages/backtests.py [1122] `/backtests` Backtests page
- app/pages/catalogue.py [534] `/catalogue` Data Catalogue page
- app/pages/chatgpt_audit.py [483] `/chatgpt` Audit Notes: export pack, import audit JSON
- app/pages/comparison.py [401] `/comparison` two-instrument comparison, saved workspaces; API: comparison_frame
- app/pages/dashboard.py [1914] `/` Simple Scores home: cards, digests, alerts, actions; API: dashboard_page, as_of_strip
- app/pages/data_health.py [598] `/data-health` page
- app/pages/data_models.py [965] `/data-models` Data & Models page
- app/pages/decision_journal.py [254] `/decision-journal` page
- app/pages/diagnostics.py [447] `/diagnostics` page
- app/pages/errors_recovery.py [160] `/errors` Errors & Recovery page
- app/pages/etf_detail.py [372] ETF detail sections; not bound in router (`/etf` uses instrument_detail_page)
- app/pages/etf_disclosures.py [210] ETF disclosures evidence and local import; shown via trust_evidence
- app/pages/feature_catalogue.py [198] `/feature-catalogue` page
- app/pages/filings.py [214] filings and statements evidence; shown via trust_evidence
- app/pages/forecast_lab.py [586] `/forecasts` Forecast Lab: run card, comparison, walk-forward, error vs baseline
- app/pages/forecasts.py [5] compatibility import of Forecast Lab page
- app/pages/forward_evidence.py [330] `/forward-evidence` diary and paper-proposal evidence
- app/pages/help_glossary.py [394] `/help` governance glossary; API: help_glossary_page, page_help_panel
- app/pages/import_export.py [1005] `/import-export` imports, exports, backups; API: import_export_page, fx_status_text
- app/pages/instrument_detail.py [2129] `/instrument` and `/etf` instrument detail and provenance; API: instrument_detail_page
- app/pages/jobs.py [538] `/jobs` Jobs & Activity page
- app/pages/macro_factors.py [468] `/macro` point-in-time macro and factors
- app/pages/news_context.py [217] news and context evidence; shown via trust_evidence
- app/pages/onboarding.py [609] `/onboarding` First-run Setup
- app/pages/operations.py [907] `/operations` Operations Centre: proposals, paper account
- app/pages/paper_bots.py [176] `/paper-bots` read-only forward paper bots vs VWCE shadow
- app/pages/portfolio.py [2800] `/portfolio` Sandbox: snapshot, value vs benchmark, holdings, policy; API: portfolio_page, holdings_mode_toggle
- app/pages/portfolio_optimiser.py [315] `/portfolio-optimiser` advisory optimiser lab
- app/pages/programme_map.py [168] `/roadmap` programme map and authority view
- app/pages/provider_status.py [430] provider status evidence; shown via trust_evidence
- app/pages/release_readiness.py [187] `/release-readiness` read-only gate evidence
- app/pages/risk.py [1273] `/risk` Risk Evidence page
- app/pages/screener.py [1044] `/screener` fundamentals screening, saved selections; API: screener_page, quality_risk_points
- app/pages/sectors.py [448] `/sectors` exposure strip, globe, map, bars, treemap
- app/pages/settings.py [987] `/settings` page
- app/pages/signals.py [779] `/signals` canonical score and gate evidence
- app/pages/stock_page.py [547] normal-stock sections: score, valuation, peers; API: is_normal_stock, score_card, valuation_card
- app/pages/stock_research.py [928] `/stock-research` page; API: stock_research_page, gate_sub_line
- app/pages/strategy_builder.py [270] `/strategy-builder` research-only templates
- app/pages/stress_lab.py [446] `/stress-lab` page; API: stress_lab_page, stress_factor_categories
- app/pages/system_map.py [288] `/system-map` governance surface
- app/pages/training_centre.py [592] `/training-centre` page; API: training_centre_page, render_optimisation_history
- app/pages/trust_evidence.py [1481] glass wrappers: providers, evidence ledger, filings, ETF disclosures, news; API: evidence_ledger_page, provider_status_page
- app/pages/universe_manager.py [945] `/universe` instrument table, import, composition; API: universe_manager_page, filter_records
- app/pages/what_changed.py [491] `/what-changed` run-to-run evidence comparison
- app/router.py [898] route table, lazy page binding, shell build, render, keys; API: PAGES, build_page, navigate_to, render_route_change; EQ: IFC-01, IFC-02
- app/selectors/__init__.py [3] re-exports instrument-detail view-model builders; API: build_instrument_detail
- app/state.py [1322] AppState: snapshot, activity tracking, refresh/import/export actions; API: AppState, ActivityEntry; EQ: IFC-02
- app/theme.py [238] colour, spacing, font tokens (Aurelian Clear 3), assets; API: rgba, asset_path, font_map
- app/workspaces.py [37] save/load comparison workspace JSON, execution_allowed false; API: save_workspace, load_workspace; EQ: IFC-01
- chatgpt_bridge/__init__.py [1] manual ChatGPT audit export/import bridge marker
- chatgpt_bridge/audit_packet.py [177] validate and safely extract audit zip: manifest, sha256, secrets; API: validate_audit_archive, extract_and_validate_audit_archive; EQ: IFC-06
- chatgpt_bridge/export_pack.py [1259] stage, zip, swap in review/audit packet with manifest; API: export_review_pack, SIGNAL_TABLE_COLUMNS; EQ: IFC-06
- chatgpt_bridge/import_audit.py [68] import commentary JSON as non-authoritative note; API: import_audit_json; EQ: IFC-07
- chatgpt_bridge/prompts.py [40] review prompt for ChatGPT; API: CHATGPT_REVIEW_PROMPT
- chatgpt_bridge/schemas.py [108] pydantic audit schemas v1 and v2; API: ChatGPTAudit, ChatGPTAuditV2, PortfolioReviewAudit; EQ: IFC-07
- chatgpt_bridge/validation.py [92] audit text validation: execution phrases, schema, known ids; API: validate_audit_text, validate_audit_file; EQ: IFC-07
- main.py [11] package entry: configure runtime, run Flet app; API: run; EQ: IFC-09
- mcp/__init__.py [3] optional MCP adapter marker; import needs no SDK
- mcp/audit.py [70] one audit record per call into session log; API: AuditRecord, AuditRecorder; EQ: IFC-03
- mcp/confirm.py [89] single-use client-bound confirmation tokens, TTL 900 s; API: ConfirmationStore; EQ: IFC-03
- mcp/envelope.py [35] result envelope, execution_allowed always false; API: Envelope, Provenance; EQ: IFC-03
- mcp/errors.py [51] safe MCP errors with reason codes; API: MCPToolError, AuthorizationError, RateLimitError
- mcp/http.py [336] OAuth-protected Streamable HTTP transport, loopback, core profile; API: create_http_server, scope_tier_map; EQ: IFC-05
- mcp/paging.py [120] signed cursors, page-size limits, row fitting; API: CursorCodec, page_rows; EQ: IFC-03
- mcp/prompts.py [89] 10 workflow prompt texts, no actions; API: prompt_specs; EQ: IFC-05
- mcp/registry.py [421] tool decorator, discovery, tier check, confirmation, rate limit, audited dispatch; API: tool, invoke_tool, list_tools, RateLimiter; EQ: IFC-03
- mcp/resources.py [183] 14 read-only cockpit:// resources, overflow files; API: resource_specs, read_resource; EQ: IFC-05
- mcp/serialise.py [222] JSON-safe conversion, envelope build, response budget; API: build_envelope, enforce_response_budget; EQ: IFC-03
- mcp/server.py [172] optional stdio MCP server, SDK imported lazily; API: create_server, run_server; EQ: IFC-05
- mcp/tiers.py [83] tier and profile policy, 20-tool core set; API: Tier, parse_tiers, CORE_PROFILE_TOOLS; EQ: IFC-03
- mcp/tools_data.py [272] 10 data and PIT history tools; API: data_health, data_refresh; EQ: IFC-04
- mcp/tools_etf.py [143] 6 ETF holdings, look-through, overlap, disclosure tools; API: etf_look_through, etf_overlap; EQ: IFC-04
- mcp/tools_forecast.py [610] 6 forecast, Forecast Lab, backtest, stress, pipeline tools; API: forecast_get, stress_test; EQ: IFC-04
- mcp/tools_jobs.py [138] 4 status and job tools; API: cockpit_status, job_status; EQ: IFC-04
- mcp/tools_ops.py [388] 13 gates, alerts, change, audit, settings tools; API: gates_status, audit_import; EQ: IFC-04
- mcp/tools_paper.py [387] 10 paper bot, account, paper-order tools; API: paper_order_preview, paper_order_place; EQ: IFC-04
- mcp/tools_portfolio.py [372] 11 portfolio, import, decision-journal tools; API: portfolio_overview, journal_record; EQ: IFC-04
- mcp/tools_research.py [185] 5 quarantined research evidence tools; API: research_findings, research_record_thesis; EQ: IFC-04
- mcp/tools_scores.py [526] 11 score and analysis tools; API: scores_ranked, score_explain, screen_run; EQ: IFC-04
- mcp/tools_universe.py [129] 7 identity and universe tools; API: universe_search, instrument_lookup; EQ: IFC-04
- mcp/worker.py [152] one daemon queue worker, poll 0.1 s, back-off 0.5 s; API: WorkflowWorker; EQ: IFC-05
- scripts/acquire_sp500.py [1148] live recorded S&P 500 PIT acquisition (steps, research only); EQ: IFC-08
- scripts/acquire_stoxx600.py [459] live STOXX 600 acquisition (research only); EQ: IFC-08
- scripts/active_work.py [250] validate root-owned lane observations; launches no workers
- scripts/analysis_depth_benchmark.py [192] time synthetic workloads per analysis-depth profile
- scripts/analyze_yfinance_candidates.py [331] analyse non-universe Yahoo candidates
- scripts/apply_reviewed_status_completion.py [2210] validate and apply one reviewed post-merge status completion
- scripts/backfill_score_history.py [79] backfill canonical score for past sessions; EQ: IFC-08
- scripts/build_globe_assets.py [83] build-time Blue Marble globe disc pre-render
- scripts/build_pit_cost_table.py [85] build PIT execution-cost-v1 round-trip table; EQ: IFC-08
- scripts/build_windows.bat [283] build portable Windows package: venv, kernel wheel, PyInstaller; EQ: IFC-08
- scripts/capture_euronext_listing.py [30] record Euronext Oslo listing snapshot
- scripts/check_architecture_boundaries.py [30] check application/presentation import boundary
- scripts/check_bulk_cache.py [45] validate bulk-cache inventory, no network
- scripts/check_focused_junit.py [59] verify focused PR tests ran what pytest collected
- scripts/check_legal_terms.py [50] validate legal/source/model terms registry
- scripts/check_performance_budgets.py [45] evaluate timing, memory, storage budgets
- scripts/check_privacy_backup.py [87] privacy, encrypted-backup, recovery smoke checks
- scripts/check_release_certification.py [52] fail-closed release certification report
- scripts/check_security_policy.py [54] fail-closed security policy check
- scripts/check_source_policy.py [30] validate local-first source policy
- scripts/check_supply_chain_intake.py [50] validate supply-chain intake evidence
- scripts/classify_validation.py [541] classify a change into validation tiers
- scripts/collect_holdings.py [28] forward-only iShares holdings collection; EQ: IFC-08
- scripts/create_desktop_shortcut.ps1 [46] desktop shortcut to Launch_Latest_ETF_AI_Cockpit.bat
- scripts/data_readiness.py [56] data-readiness launch gate; EQ: IFC-08
- scripts/diag/owner_identity_migration.py [65] apply owner-holdings identity fix to universe store
- scripts/diag/score_invariants.py [72] deterministic score invariants for one data root
- scripts/ecb_cash_rates.py [66] fetch ECB overnight rates or write cash table; EQ: IFC-08
- scripts/eval_retrieval.py [121] evaluate lexical, dense, hybrid chunk retrieval
- scripts/export_chatgpt_pack.py [32] export ChatGPT review pack, print path; EQ: IFC-06
- scripts/export_replay_ledger.py [284] export replay orders, fills, holdings, equity to CSV; EQ: IFC-08
- scripts/extract_pillar3.py [74] propose Pillar 3 figures for owner confirm queue
- scripts/failure_digest.py [184] compact digest of pytest JUnit and release-gate checks
- scripts/fetch_full_universe.py [44] fetch historical universe evidence; canonical writes need --promote
- scripts/first_run_setup.bat [14] create venv, install requirements-dev, run_app --smoke; EQ: IFC-08
- scripts/generate_application_api_docs.py [170] generate application API schema and guide
- scripts/generate_completion_documents.py [753] generate reconciliation, roadmap, phase documents
- scripts/generate_data_dictionary.py [531] source-derived dictionary of local schemas
- scripts/generate_github_convergence_report.py [125] deterministic GitHub sync record
- scripts/generate_github_issue_map.py [83] reviewed map of duplicate legacy GitHub issues
- scripts/generate_issue_registry.py [60] generate canonical issue registry
- scripts/generate_programme.py [412] stage, validate, atomically publish programme projection
- scripts/git_change_paths.py [35] exact Git change paths incl. removals and renames
- scripts/github_mutation_gateway.py [3788] fail-closed gateway for the one permitted GitHub mutation
- scripts/import_chatgpt_audit.py [25] import commentary audit JSON; EQ: IFC-07
- scripts/import_financedatabase.py [117] import FinanceDatabase copy as context-only identity hints
- scripts/import_full_universe.py [791] stage full-universe census via canonical importer
- scripts/import_official_filing.py [11] entry point to application filing importer
- scripts/import_vwce_anchor.py [46] import VWCE opportunity anchor (INT-09)
- scripts/import_vwce_proxy.py [130] import VWRL.AS proxy rows for VWCE before 2019-07-29
- scripts/ingest_sp500.py [636] offline resumable S&P/SEC ingest into canonical stores
- scripts/ingest_stoxx600.py [299] local STOXX 600 research ingestion
- scripts/issue0014_workflow.py [61] separated ISSUE-0014 workflow contract
- scripts/issue_registry_core.py [2320] shared parsing and modelling for completion programme
- scripts/launcher_core.py [513] launch, port choice, readiness, output-dir promotion; EQ: IFC-08
- scripts/list_ready_issues.py [35] list issues with no unresolved blocker
- scripts/mcp_tunnel.ps1 [48] bounded MCP tunnel process, off unless -Enabled; EQ: IFC-05
- scripts/norway_filing_dates.json [3] data note: filing dates from filings.xbrl.org API
- scripts/pit_history_backfill.py [18] entry point to application PIT history service
- scripts/pit_history_check.py [360] PIT audit of backfilled fundamentals history
- scripts/pit_history_merge_classification.py [52] copy Norwegian classification evidence to another root
- scripts/pit_stamp_esef_filed.py [60] stamp proven `filed` date on ESEF facts
- scripts/pit_verify_isins.py [181] verify ISINs against GLEIF ISIN-LEI (sandbox only)
- scripts/prepare_github_mutation_authority.py [559] prepare one repository-only GitHub issue mutation authority
- scripts/profile_ui.py [381] time Flet shell build per route, cProfile slowest
- scripts/programme_execution.py [362] read-only programme navigation (--check, --issue)
- scripts/quality_programme.py [314] run bounded local quality suites, write release evidence
- scripts/refresh_macro.py [52] store FRED/ALFRED vintages in macro warehouse; EQ: IFC-08
- scripts/refresh_stock_fundamentals.py [65] refresh stock fundamentals: SEC EDGAR then yfinance; EQ: IFC-08
- scripts/register_scheduled_refresh.ps1 [38] register three Windows scheduled tasks; EQ: IFC-08
- scripts/release_gate.py [1683] protected reproducible release gate, closure evidence
- scripts/render_ui_pages.py [678] screenshot routes via DevTools, detect blank or Flutter errors
- scripts/replay_paper_bots_from_backfill.py [163] replay paper bots over score backfill; EQ: IFC-08
- scripts/resolve_universe_currency.py [299] resolve universe quote currencies from Yahoo
- scripts/run_app.py [33] launch UI or `--smoke` snapshot build; EQ: IFC-09
- scripts/run_backtest.py [35] run backtest from cached prices; EQ: IFC-08
- scripts/run_daily_paper.py [47] daily paper workflow CLI, one JSON line; EQ: IFC-08
- scripts/run_forecasts.py [68] run baseline and configured optional forecasts; EQ: IFC-08
- scripts/run_mcp_server.py [55] launch stdio MCP server; EQ: IFC-05
- scripts/run_morning_fill.py [32] observe session opens for paper fills; EQ: IFC-08
- scripts/run_paper_bots.py [62] record paper bot decisions, fill, or `--replay`; EQ: IFC-08
- scripts/run_pipeline_cli.py [77] fail-closed shared pipeline CLI helpers; EQ: IFC-08
- scripts/run_rank_validation.py [158] read-only rank validation over stored PIT data; EQ: IFC-08
- scripts/run_signals.py [43] generate and print signals from cached data; EQ: IFC-08
- scripts/run_tuning.py [114] bounded tuning, proposal artefact + report; EQ: IFC-08
- scripts/run_yfinance_analysis.py [284] Yahoo fetch, validate, commit, features, signals, forecasts, backtest
- scripts/run_yfinance_candidate_forecasts.py [77] forecasts for non-universe Yahoo candidates
- scripts/scheduled_refresh.ps1 [71] run Daily, Weekly or Fill data job with log and mutex; EQ: IFC-08
- scripts/score_coverage_report.py [267] per-instrument first-failure stage report
- scripts/select_focused_tests.py [285] select focused pytest files for a PR
- scripts/sign_supply_chain_intake.py [44] detached HMAC signature for intake registry
- scripts/smoke_app.py [277] smoke modes: source, native, launcher, first-run, offline; EQ: IFC-08
- scripts/sparebank_refresh.py [34] entry point to application sparebank refresh
- scripts/status_transition_guard.py [1188] guard canonical status changes against JSON manifest
- scripts/stock_coverage_audit.py [114] normal-stock coverage audit, sources per fundamental
- scripts/supply_chain_scan.py [390] deterministic supply-chain evidence for a release
- scripts/sync_github_issues.py [937] plan issue sync; execute only with approved checksum
- scripts/sync_savings_bank_universe.py [40] list or add missing listed Norwegian savings banks
- scripts/update_data.py [29] regenerate deterministic sample data (sample provider only); EQ: IFC-08
- scripts/update_programme_control.py [491] create or update programme control-state input
- scripts/update_programme_status.py [145] generate programme status JSON and progress Markdown
- scripts/update_test_durations.py [168] refresh pytest scheduling weights from JUnit XML
- scripts/v2_runtime_attestation.py [288] attest spawned V2 agent from Codex runtime state
- scripts/validate_app.py [600] bounded local validation checks, one JSON report
- scripts/validate_completion_package.py [385] validate immutable completion-package ZIP
- scripts/validate_issue_registry.py [86] validate issue state, dependencies, ownership, roadmap
- scripts/validation_identity.py [47] shared protected identity paths for classification
- scripts/validation_summary.py [993] build and validate terminal cross-job validation summary


### Modules: Rust kernels (`rust/etf_kernels/`, PyO3 crate imported in Python as `etf_kernels`)
Rule: each kernel is the one production path of its calculation; the earlier numpy/pandas form lives only in the tests as the oracle (bit-exact parity). Per-instrument kernels take a frame sorted by (id, date) plus group offsets (group g = rows [offsets[g], offsets[g+1]); offsets must rise from 0 to the row count, else `ValueError`). Python callers (grep): features/drawdown.py, volatility.py, trend.py, liquidity.py, crowding.py; analysis/decision/rank_validation.py; analysis/stock_universe.py; data/provenance.py; core/code_digest.py.
- rust/etf_kernels/Cargo.toml [19] crate `etf_kernels` 0.1.0, cdylib, edition 2021, publish=false; pinned deps numpy =0.30.0, pyo3 =0.30.1 (extension-module, abi3-py311), rayon =1.12.0; release profile opt-level 3, lto, codegen-units 1; EQ: none
- rust/etf_kernels/pyproject.toml [10] maturin ==1.16.0 build backend; Python package `etf-kernels` 0.1.0, requires-python >=3.11, depends numpy>=1.26; EQ: none
- rust/etf_kernels/Cargo.lock [lockfile v4] pinned dependency tree; EQ: none
- rust/etf_kernels/.gitignore [1] ignores `/target`; EQ: none
- rust/etf_kernels/src/lib.rs [332] module entry; rolling max drawdown, rolling mean, rolling std, EWM mean, rolling median, pairwise correlation (rayon); API: rolling_max_drawdown, rolling_mean, rolling_std, ewm_mean, rolling_median, nancorr; EQ: RST-01, RST-02, RST-03, RST-04, RST-05, RST-06
- rust/etf_kernels/src/momentum.rs [64] point-in-time row choice per cut-off for rank validation; API: momentum_risk_at_cutoffs; EQ: RST-07
- rust/etf_kernels/src/as_traded.rs [131] as-traded month-end series; API: as_traded_month_end_series; EQ: RST-08
- rust/etf_kernels/src/pit.rs [80] point-in-time cost lookup and latest-known row per cut-off; API: pit_cost_lookup, latest_known_per_cutoff; EQ: RST-09, RST-10
- rust/etf_kernels/src/returns.rs [101] point-in-time trailing price ratios for the factor-risk return matrix; API: trailing_price_ratios; EQ: RST-11
- rust/etf_kernels/src/digest.rs [157] CSV body bytes identical to pandas astype(str) for content hashing; API: csv_rows; EQ: RST-12

### Modules: resources (`src/etf_cockpit/resources/`, package data)
- resources/__init__.py [1] marks the folder as a package so the JSON ships as package data; API: none; EQ: none
- resources/benchmark_reference_registry.json [172] packaged default benchmark-reference registry, contract `benchmark-reference-contract.v1`, `execution_allowed=false`; records of kinds benchmark (`benchmark:ftse-all-world`, constituents VWCE), cash, peer, reference, vwce_anchor, each with content_hash, effective_at/known_at, version 1.0.0 and status `unavailable` (identity-only placeholders; source-backed total-return evidence not imported); runtime copy `data/reference/benchmark_reference_registry.json`; read by `portfolio/benchmark_reference_contract.py` (L1535, L1561) [PRT]


# Part D — Configuration, interfaces, schemas, stack, tests



## Configuration files

64 files in `configs/` (62 YAML, 2 JSON: `chatgpt_schema.json`, `risk_free_proxies.json`). Entries below are grouped A (runtime/scoring), B (data/universe/sources), C (portfolio/trading/risk), D (governance/release/storage), E (UI). Loaders: `core/config.py:load_config` reads `model_settings, data_providers, portfolio_targets, risk_limits, costs, ui_settings, chatgpt_schema.json, settings(data block), score_engine_v3(action_composite.weights), settlement_v1, universe(+universe_store.json)` into `AppConfig`; other files are read by their own module (named per entry). `core/install_defaults.py:ensure_install_defaults` copies only absent `analysis_depth_profiles, euronext_listing_v1, fund_analysis_v1, stock_fundamentals_v1, universe_membership_v1, esef_extension_concepts, sparebank_scorecard_v1` (atomic group, never overwrites). `core/versioning.py` hashes policy files for the version registry. `execution_allowed: false` is stored in many policy files (for example settings, gate_policy, authority_matrix, feature_registry, product_governance, paper_bots_execution_v1, strategy_scope, and the `chatgpt_schema.json` records).

### A. Runtime settings and scoring

- `settings.yaml` — user settings bundle `settings_bundle.v1` (semantic 1.0.0, settings_version 0, content `revision` sha256). `controls`: analysis_depth=medium, asset_scopes=[stock, etf], horizon=3M, macro_provider=none, output_currency=EUR, risk_profile=medium, paper{enabled=false, execution_allowed=false, initial_cash_eur=100000}, news/rss sources empty. `data.allow_synthetic_sample_data=false`; top `execution_allowed=false`. Loaded by `core/settings_bundle.py` (atomic write with revision check), `core/config.py` (data block).
- `model_settings.yaml` — forecast and model switches. `forecast_horizons_trading_days=[5,20,60,120,180]`. models: baseline enabled; timesfm (2.5 transformers, `google/timesfm-2.5-200m-transformers`, context 2048, use_quantiles, device auto, timeout 60 s, local_files_only=true, allow_remote_download=false, mode live); toto (Toto-2.0 `1b`, context 2048, timeout 180 s, decode_block_size 768, sizes 4m/22m/313m/1b/2.5b); chronos2 enabled=false, mode disabled; lightgbm enabled=false. `promotion`: enabled=true, minimum_matured_forecasts=100, minimum_forecast_origins=5, evidence_horizon_days=60 [MOD-12]. `ensemble.allow_dynamic_weights=false`; `ensemble.weights` is forbidden here (ConfigError; injected from score_engine_v3). Loaded by `core/config.py`, `core/settings_bundle.py`, `application/forecast_service.py`, `governance/product_scope.py`.
- `score_engine_v3.yaml` — formula `score-engine-v3.4.0`; horizon primary `1-3 months`. Weight tables per asset class (ETF, STOCK): `attractiveness` (ETF momentum .1325, trend .1135, etf_exposure .574; STOCK momentum .1579, trend .1421, stock_value .35, stock_quality .35), `expected_return` (baseline .60, timesfm .20, toto .20), `risk_implementation` (risk .45, liquidity_cost .25, concentration .15), `headline_evidence` (ETF momentum .165, trend .135, risk .4083, liquidity_cost .2917, forecasts 0; STOCK momentum .1742, trend .1258, risk .1787069238, liquidity_cost .1489408789, stock_value .1787069238, stock_quality .1936452735, analyst_revision 0, forecasts 0). `action_composite.weights`: momentum .155, trend .115, risk .14, relative_strength 0, toto .21, timesfm .14, baseline_ml .07, chatgpt_thesis .07 (absent input contributes nothing, never 0). `liquidity`: default_order_size_eur 10000; participation ladder max_participation->score_10 {.001:9.5, .005:8.0, .02:6.5, .10:5.0, .40:3.5}, floor 2.0. `etf_product_quality`: headline_weight 0.0, min_peers 2, max_evidence_age_days 400, weights cost .50/tracking_difference .25/premium_discount .15/structure .10, structure_scores physical_full 9.0/physical_sampled 7.0/synthetic 4.5. Momentum+trend are one price-strength family capped at 0.30 of each table. Loaded by `core/config.py`, `signals/canonical_scoring.py`, `signals/scoring.py`, `signals/simple_scores.py`, `core/versioning.py`. See [SIG-01..40].
- `tuning_v1.yaml` — tunable-knob registry (read-only; output is a proposal, execution_allowed=false). `defaults.search`: max_trials 60, max_seconds 60, max_memory_mb 256, seed 42, refine_after 8, patience 25, prune_warmup_trials 5. `guards`: min_tune_samples 250, min_eval_samples 60, eval_blocks 4, min_block_win_fraction 0.75, change_penalty 0.02, min_improvement 0.0. `split`: eval_size 120, horizon 20, embargo 0, final_test_size 60. 10 knobs = ETF headline momentum/trend/risk/liquidity_cost and STOCK headline momentum/trend/risk/liquidity_cost/stock_value/stock_quality (bounds around current weights, step 0.05). Loader `validation/tuning_registry.py`.
- `decision_domains_v1.yaml` (624 lines) — decision architecture `decision-domains-v1.0.0`, hash_scheme sha256-lf-v1. `metrics`: 16 domain metrics (gross_margin, operating_margin, net_margin, roic, roa, roe, cash_conversion, accrual_ratio, exceptional_item_dependence, margin_stability, ev_to_sales, ev_to_ebitda, price_to_earnings, price_to_book, dividend_yield, economic_profit_spread) each with domain, subfamily, weight 1.0, comparison_scope (INDUSTRY ...), metric_shape, requirement_class CONDITIONAL, rank_authority true. `stock_decision` v `stock-decision-v1.0.0`: 6 subdomains (profitability_economic_returns, earnings_cash_quality, financial_resilience, growth_reinvestment_quality, capital_allocation_shareholder_treatment, durability) each weight 1.0 with metric lists and bank `financial_metrics`; valuation_components [relative_metrics, intrinsic_value, residual_income, reverse_dcf, normalized_mid_cycle, model_disagreement, margin_of_safety]; expectations_components [agreement, magnitude, surprise, dispersion, guidance]; tactical_price_family one_vote=true [momentum, trend, relative_strength]; separate [earnings_momentum, model_evidence]. `etf_decision_graph` `decision-etf-v1.0.0` (vehicle_metrics, exposure_metrics). `critical_evidence` `critical-evidence-v1.0.0`: quality_minimum_inputs min 4 / configured 6; score_availability minimum_coverage 0.50, price_only_components [momentum, trend, relative_strength, risk]; buy_labels [strong_evidence_candidate, positive_evidence_candidate]; per asset class STOCK/BANK/BANK_STOCK/ETF gates with `max_age_days` 456 (ETF identity/cost: null; ETF exposure `blocking_when_missing: false`). `rank_cutover`: enabled=false, promotion_record=null. Loaded by `analysis/decision/{domains,etf,gates,stock,rank_validation,shadow_run}.py`, `application/scoreboard_publication.py`. See [DEC].
- `decision_cutover_v1.yaml` — `decision-cutover-v1.1.0`: replay holding_period_sessions 21, execution_delay_sessions 1, minimum_universe_support 20; validation top_n 5, bottom_n 5, minimum_decision_dates 12, subperiod_count 3, minimum_stable_subperiods 3, minimum_group_support 3, significance_t 3.0, cost_basis turnover; monitoring minimum_observations 4, alert_threshold 1.0; rankers QV (quality .5/value .5), QVM (1/3 each of quality, value, momentum), v3 (`v3_score`), balanced_challenger (.4/.4/.2). Loaded by `analysis/decision/rank_validation.py`, `application/scoreboard_publication.py`.
- `decision_opportunity_v1.yaml` — `opportunity-v1.1.0`: minimum_universe_support 3, minimum_peer_support 3, minimum_exposure_peer_sector_share 0.35; label percentiles high 90, attractive 75, fair_mixed 40, low 25; timing supportive 75 / adverse 25; absolute_merit benchmark `benchmark:ftse-all-world` (VWCE, EUR), tactical horizons [20,60 sessions], valuation horizons [1,2,3 years], uncertainty_hurdle 0.02, hysteresis_band 0.002, maximum_evidence_age_days 5, uncertainty_margin_quantile 0.8. Loaded by `analysis/decision/{opportunity,etf,shadow_run,rank_validation}.py`.
- `top_n_selection_v1.yaml` — top_n 10 (max 25), minimum_raw_support 5, minimum_effective_support 5, bootstrap_count 200, bootstrap_seed 0, utility `common_metrics_midrank_weighted_v1`, tie_break utility desc then instrument_id asc; weights net_expected_return .35, downside_risk .20, marginal_impact .20, liquidity .10, cost .10, evidence .05. Loader `portfolio/top_n_selection.py`.
- `stock_fundamentals_v1.yaml` (296 lines) — normal-stock (non-bank) fundamentals and score inputs; excluded_sectors [Banks, Bank, Savings banks]. `sources.chain=[sec_edgar, esef, yfinance]`, core_fields [revenue, net_income_parent, equity_parent], max_fetch_error_share 0.10, yfinance_statements_only_when_due=false, SEC UA env `ETF_COCKPIT_SEC_EDGAR_USER_AGENT`. Mapping tables: `yfinance_labels`, `sec_edgar_concepts`, `esef_concepts` (+ `*_rules`). `reporting`: quarters_for_ttm 4, ttm_span_days [240,300], max_balance_staleness_days 400, max_valuation_price_age_business_days 5, balance_flow_tolerance_days 45; `growth.years=3`; `valuation`: history_years 5, history_min_points 12, share_count_tolerance 0.25, provider_cap_max_age_days 400, cost_of_equity/terminal_growth null (reverse valuation unavailable until set), stage1_years 5; `peers`: min_for_score 3, size_bands_market_cap_eur_bn [2,10,50], weights industry 3/sector 2/region 1/size_band 1, max_auto 8. `scoring`: cohort min_peers 3, negative_yield_score_cap 0; shrinkage k=4 (w=n/(n+k)); uncertainty bootstrap 200, p10/p90, label_boundaries [4.0,5.0,6.5,8.0]; 5 value inputs (e.g. earnings_yield 0..0.10) and 6 quality inputs (e.g. roe 0..0.20, net_debt_to_ebitda 4..0), each min_inputs 2, linear (low..high) -> 0..10; not_scorable industries [Biotechnology, Gold, Silver, Copper, Other Precious Metals & Mining, Other Industrial Metals & Mining, Uranium]; analyst_revision min_inputs 1, min_analysts 3; loss_subscore 0.0; `text` percentile_cheap .25, percentile_expensive .75, peer_premium_pct .10, strong_score 7.0, weak_score 4.0. Loaders `analysis/stock_metrics.py`, `application/stock_views.py`, `data/stock_fundamentals.py`. See [STK].
- `sparebank_scorecard_v1.yaml` (411 lines) — `sparebank-scorecard-v1.2.0`; judgement status `judgement-v1-provisional` (linear interpolation between anchors, clamped 0..10). `valuation_defaults`: cost_of_equity 0.10, long_run_growth 0.03. `hard_gates`: flag_only for unresolved_claim, failed_pit_check, invalid_valuation_denominator; caps: headroom below requirement 3, LCR below minimum 3, NSFR below minimum 3, days-to-trade above limit 5; lcr_minimum_pct 100, nsfr_minimum_pct 100, days_to_trade_limit 20, cet1_headroom_minimum_pp 0. `scorecard`: min_coverage_for_composite 0.25; axis_weights 1.0 for funding_deposit_franchise, lending_economics, credit_concentration, capital_liquidity_resilience, efficiency_normalised_earnings, owner_valuation_expectations, structural_transition, marketability_implementation; 0.0 (shown, not scored) for owner_claim_integrity, capital_allocation, evidence_quality, portfolio_context; marketability participation_rate 0.1, reference_position_nok 100000. 12 `axes`, each with inputs {id, source, transform, calculation_id, book page, anchors [{value, rating}]}. Loader `analysis/sparebank/scorecard.py`. See [ANA-SB].
- `fund_analysis_v1.yaml` — ordinary-fund baseline: reconciliation_tolerance and underlying_weight_tolerance "0.000001", annual_fee_day_count 365, maximum_nav_anchor_gap_days 7, dealing_cutoff_timezone UTC; horizon_days 1W 7, 1M 30, 3M 90, 6M 180, 1Y 365; frequency_minimum_horizon_days daily 1/weekly 7/biweekly 14/monthly 30/quarterly 90; peers minimum_support 3, tracking_minimum_periods 12, window_end_tolerance_days 5, fee_tier_bands_bps 25/50/100/200; forecast minimum_baseline_samples 30, minimum_matured_calibration_samples 20, target_coverage 0.90, quantiles q05/q50/q95; screener top_n 10, bootstrap_samples 500, ranking_seed 157, all four score weights "1". Loader `analysis/fund_analysis.py`.
- `fixed_income_returns_v1.yaml` — horizon_days 90, rate_shock_bps 0, spread_shock_bps 0, base_currency EUR, maximum_observation_age_days 30, minimum_peer_support 5, top_n 10, bootstrap_samples 500, ranking_seed 157, risk_penalty_bps_per_duration_year "50", maturity/duration buckets [2,5,10] years. Loader `analysis/fixed_income_screener.py`.
- `analysis_depth_profiles.yaml` — `analysis-depth-profiles.v1`; reference fixture `reference_3000_supported_instruments` (digest null: benchmark certification disabled); reference machine 20 cores, 32768 MB, "RTX 5070". Profiles (all share mandatory stages identity_gate, prices_gate, data_gate, hard_risk_gate, liquidity_gate, data_quality_gate, formulas): quick (slo 300 s, shard 64, seeds [0], deterministic_baseline only, bootstrap 0), medium (1800 s, shard 32, + core_ensemble, calibration_uncertainty, core_scenarios; stability_repeats 1), high (3600 s, shard 16, seeds 0-2, bootstrap 25, stability 3, + broader_documents, expanded_features, bootstrap_stability ...), full (36000 s, shard 8, seeds 0-4, bootstrap 100, stability 5, audit_replay, all approved models, all supported horizons). Loader `application/analysis_depth.py`.
- `analysis_parity_v1.yaml` — `analysis-parity-v1`: numeric tolerances absolute 1e-9, relative 1e-9; fields baseline_z, percentile, peer_percentile, domain_scores, confidence, coverage; required surfaces detail, bulk, holdings; portfolio artifacts ledger, performance_series, csv_export. Loader `analysis/parity_report.py`.
- `feature_registry.yaml` — policy `feature-registry` 2026-07-12: 43 feature records (dashboard, portfolio, portfolio-optimiser, signals, strategy_builder, screener, comparison, stock_research, risk, stress_lab, etf_detail, backtests, chatgpt_audit, providers, evidence, filings ... programme_map). Each: route, lifecycle (`supported` | `supported_with_limitations`), authority (research_state | portfolio_review | evidence_only | context_only | user_record), data_dependencies, required_data, issue_ids, tests, export_contracts, package_gate `source-and-packaged-smoke`, limitations, visible. Loaders `governance/product_scope.py`, `core/versioning.py`.
- `glossary.yaml` — policy `governance-glossary`: 52 `{term, definition, authority_note}` entries (alpha, beta, drawdown, calibration, pbo, dsr, mase ...). Loaders `application/status_views.py`, `application/ui_views/help.py`, `governance/product_scope.py`.

### B. Data, universe, sources, integrations

- `universe.yaml` (1093 lines) — `schema_version 1`, key `etfs`: 59 instrument records (17 etf, 25 stock, 16 equity_certificate, 1 certificate). Fields: id, name, isin, ticker, provider_symbol, exchange, currency, asset_class, instrument_type, analysis_tier (primary|secondary), data_policy (`yfinance_now_multi_provider_later`|`yfinance_only`), region, sector, theme, role (core|regional|watchlist), accumulating, ucits, ter, max_weight 1.0, min_history_days 504, isin_status, enabled. Examples: VWCE (IE00BK5BQT80, VWCE.DE, XETRA, EUR, core); AIR (Airbus, NL0000235190, AIR.PA, stock). Merged with `universe_store.json` in `core/config.py:_load_universe_config`; also `data/universe_store.py`, `application/{data_service,identity_views,mcp_universe_ops}.py`, `app/state.py`.
- `universe_membership_v1.yaml` — allowed_scopes [configured, listing:euronext_oslo:all, listing:sp500:all, listing:stoxx600:all]; configured_scope configured; configured_complete true; configured_source_id universe_store; listing_complete true. `data/universe_membership.py`, `portfolio/paper_bots_readiness.py`.
- `ishares_ucits_funds_v1.yaml` (592 lines) — iShares holdings-CSV registry, schema 1, user_agent `Mozilla/5.0`. `funds`: 6 verified entries in the instrument master (CNDX, SMEA, SEMI, EXX1, CTCE, CES1; ISIN, product_page_url, slug, expected_columns only where the live header was the 13-column variant, instrument_id, calendar{listing_id, mic, calendar_id}); `unmapped_verified_funds`: 75 entries (CSPX, SWDA, ...) ignored by loader. Forward-only: earlier as-of dates fail closed. `data/holdings_registry.py`.
- `sp500_universe_v1.yaml`, `stoxx600_universe_v1.yaml` — offline ingest run templates; every null is a required input. sp500: history_csv, wikipedia_html, companyfacts, submissions, as_of, baseline_*, csv_shape, member templates `CIK{cik}.json`, cross_validation `block` (fja05680 and Wikipedia must agree exactly), invalid_fact_policy `raise`, require_historical_pages true, currency_unit USD, scope `listing:sp500:all`, source `fja05680+wikipedia`, licence_ref null (required), announcements/cik_bindings/instrument_bindings `[]`. stoxx600: scope `listing:stoxx600:all`, GLEIF columns ISIN/LEI, request_interval 1.0, http_retries 4, page_size 100, error_limit 0, date_added_timezone null. Used by `scripts/{acquire,ingest}_{sp500,stoxx600}.py` (not by app runtime).
- `euronext_listing_v1.yaml` — `euronext-listing.v1`, provider `euronext_oslo_listing`, scope `listing:euronext_oslo:all`, timeout 20 s, minimum_rows 200; markets Oslo Børs / Growth / Expand; savings_bank_patterns [SPAREBANK, SPAREBANKEN, SPBK, SPB, SPARBNK]; include 2 names, exclude 4 (DNB BANK, PARETO BANK, INSTABANK, KRAFT BANK). `data/euronext_listing.py`, `data/savings_bank_universe.py`.
- `data_providers.yaml` — prices/fx/etf_metadata/etf_holdings `active_provider: yfinance`; prices `symbols_map` for 16 ETFs (VWCE->VWCE.DE, UCG->UCG.MI, SU->SU.PA ...); registry entries yfinance, sec_edgar, filings_xbrl_org, fred, stooq, rss, manual_local, issuer_document, index_provider all `active_provider: none`; `api_key` always empty (secrets from env overlay or vault only). `core/config.py` (`_apply_provider_env`), `core/settings_bundle.py`, `core/migrations.py`, `data/finnhub_provider.py`.
- `data_source_policy.yaml` — `data-source-policy.v1` (2026-07-17); quota_failure non_blocking; mandatory_tiers [local_user_import, official_bulk, official_cached_api]; 24 sources {provider_id, dataset_type, source_tier, mandatory_allowed, optional_provider, cache_path, licence, network_required, fair_use_note}. Mandatory-allowed: manual_local, issuer_document, filings_xbrl_org, sec_edgar, index_provider. Best-effort: yfinance, stooq, rss. Optional commercial: alphavantage, fmp, finnhub, twelvedata (8 credits/min), tiingo (50 req/h). `data/source_policy.py`, `data/{fmp,finnhub}_provider.py`.
- `data_readiness_v1.yaml` — launch gate for replay and paper bots (all decision dates must pass; `scripts/data_readiness.py`): decision_cadence_sessions 5, min_scoreable_stocks 200, min_scoreable_etfs 10, min_index_member_coverage 0.95, min_family_complete_share 0.90, min_price_coverage_share 0.99, max_stale_business_days 5, max_gate_wiring_failures 0 (column `gate_results`), fresh_statuses [ok, fresh], max_gap_ids_listed 10; stock_like types [stock, certificate, equity certificate], etf [etf]. `application/mcp_data_views.py`, `portfolio/paper_bots_readiness.py`.
- `market_calendar_corrections.yaml` — `market-calendar-corrections.v1`, ledger 2026-07-22, `corrections: []` (empty = certified baseline; guessed sessions forbidden). `application/{market_clock,forecast_service,backtest_service}.py`, `backtest/engine.py`, `data/validation.py`.
- `sample_calendar_identities.yaml` — 5 sample identities (VWCE, LYP6, SPYK, SXRJ_EMU_SMALL, EXX1): mic XETR, calendar XETR, Europe/Berlin. `data/sample_data.py`.
- `risk_free_proxies.json` — schema 1.0, `mappings: []`, execution_allowed false. `data/macro_warehouse.py`.
- `esef_extension_concepts.yaml` — reviewed issuer extension concepts (RING SumOperatingExpenses->operating_expenses magnitude; SOAG NettoRenteinntekter->net_interest_income, OperatingExpensesBeforeTaxAndImpairment; HELG ProfitLossAttributableToPrimaryCapitalReserve->ownerless_result) and 6 generic `equity_member_rules` regexes (utjevningsfond, sparebankens_fond, gavefond, kompensasjonsfond, ec_capital, overkursfond). `data/esef_extensions.py`, `application/official_filing_import.py`.
- `document_model_weights.yaml` — `document-model-weights.v1`: 9 Docling/RapidOCR weight files {path, repository, revision, sha256, bytes, licence}; a file is used only on sha256 match. `application/docling_worker.py`.
- `local_llm.yaml` — enabled true, base_url `http://localhost:1234/v1`, api_key "", model "", timeout_seconds 60, max_tokens 700. `audit/local_llm.py`.
- `mcp_v1.yaml` — remote enabled=false, 127.0.0.1:8000 path /mcp, profile core, allowed_tiers [read, research, paper]; OAuth URLs from env `ETF_COCKPIT_MCP_ISSUER_URL`/`..._RESOURCE_URL`; scope_tiers cockpit:read/research/paper; rate_limits paper_order_place 20/86400 s, ticket_export 10/86400 s, data_refresh 4/3600 s; tunnel enabled=false, max 30 min; queue worker env `ETF_COCKPIT_MCP_WORKER_ENABLED`. `mcp/http.py`.
- `chatgpt_schema.json` — response contract `schema_version 2.0` for imported audit notes: overall_view, portfolio_actions[] (etf_id, research_state, portfolio_review_state, analysis_status, `research_promotion_allowed`, `portfolio_review_allowed`, `execution_allowed=false`, gate_policy_version/checksum, conviction, reasons), ignored_signals, risk_flags, model_audit, dashboard_notes. `core/config.py`, `chatgpt_bridge/export_pack.py`.
- `audit_manifest.yaml` — export manifest v1: 36 required files under `evidence_export/` {path, schema_version (1; decision_journal_summary 2), source_authority, allow_unavailable}; always-required (allow_unavailable false): version_registry.json, configs/data_providers_redacted.json, configs/settings_bundle.json, legal_terms_registry (yaml, json), supply_chain_intake (yaml, json), checksum_manifest.json; `governance.policy_checksum_manifest=evidence/governance/policy_checksums.json`, diagnostic_mode false. `chatgpt_bridge/{audit_packet,export_pack}.py`, `core/versioning.py`.

### C. Portfolio, trading, risk, strategy scope

- `costs.yaml` — base_currency EUR, broker `manual_research_only`; `cost_model` (`execution-cost-v1`): default_commission_eur 1.00, default_spread_bps 8, default_slippage_bps 5, fx_conversion_bps 0, min_edge_multiplier 2.5, impact_coefficient_bps 25, max_participation_rate 0.10, uncertainty_multiplier 1.25, gap_stress_bps 0, commission_stress_multiplier 1.0. `per_etf` spread/slippage bps for 16 ETFs (VWCE 4/3, LYP6 5/4, SPYK 6/5, SXRJ_EMU_SMALL 7/5, EXX1 7/5, NEX 9/6, FLXI 10/6, H4ZT 12/7, others 8/5). `core/config.py`, `core/settings_bundle.py`, `portfolio/paper_bots_execution.py`. See [TRD], [PRT].
- `backtest_default.yaml` — start/end null, rebalance_frequency_days 21, initial_value_eur 10000, legacy transaction_cost_bps 13 (never execution evidence), strategies [buy_and_hold, equal_weight, momentum_only, trend_only, signal_strategy], qualification_cost_regime modelled_default, legacy_override_qualifies false, stress_cost_multiplier 2.0, enforce_capacity true. `backtest/engine.py`. See [BKT].
- `risk_limits.yaml` — `portfolio_limits`: max_single_etf_weight .35, max_sector_weight .35, max_region_weight .70, max_theme_weight .25, max_monthly_turnover .25, max_trade_fraction_of_portfolio .15, min_trade_value_eur 100, max_expected_drawdown_60d .12, min_edge_to_cost_ratio 2.5, cash_min_weight .02. `signal_limits`: min_confidence_for_buy .60, min_confidence_for_trim .55, default_action no_trade, require_two_week_confirmation true, no_trade band [-0.30, 0.50], add_threshold .50, strong_add_threshold .75, trim_threshold -.30, sell_threshold -.75. `core/config.py` (`RiskLimits`), `core/settings_bundle.py`, `data/backup_restore.py`.
- `portfolio_targets.yaml` — base EUR, cash_min_weight 0.0, cash_target_weight 0.05, `portfolio.analysis_only_context 1.0`; 16 positions all `target_weight: 0.0` (analysis only) with soft/hard bands (VWCE .05/.10, LYP6 .04/.08, others .03/.06). `core/config.py` (`PortfolioTargets`), `chatgpt_bridge/export_pack.py`.
- `portfolio_policy_v1.yaml` — inert until owner approval (`approval.status: pending_owner_approval` -> loader reports unavailable); passive_default VWCE (IE00BK5BQT80, VWCE.DE, EUR) applies when `no_active_edge_shown` (evidence `cash_flow_matched_vwce_shadow_account`). `portfolio/benchmark_reference.py`.
- `portfolio_forecast_v1.yaml` — scenario_seed 42, scenario_count 10000, stress_correlation 1.0. `portfolio/forecast_aggregation.py`.
- `risk_profiles_v1.yaml` — `risk_profiles.v1`, default medium; 5 profiles with {risk_budget_ratio, max_position_weight, max_sector_weight, max_country_weight, max_currency_weight}: safe .65/.10/.25/.45/.35; safe_medium .82/.15/.35/.55/.45; medium 1.00/.20/.45/.65/.55; medium_aggressive 1.15/.25/.55/.75/.70; aggressive 1.30/.35/.65/.85/.80; each with min/max guardrail ranges per parameter. `portfolio/risk_profiles.py`.
- `pre_trade_limits_v1.yaml` — max_order_value 10000, max_position_exposure 25000, max_daily_turnover 50000, allowed_instruments [VWCE], cancel_open_paper_orders_on_kill_switch true, max_override_ttl_seconds 3600. `trading/pre_trade_controls.py`, `portfolio/paper_bots_execution.py`. See [TRD].
- `paper_bots_v1.yaml` — initial_virtual_cash_eur 40000, monthly_contribution 0, max_snapshot_age_hours 24, decision_period utc_calendar_month, benchmark VWCE (VWCE.DE), eligibility gate `research_promotion_allowed` + analysis_status complete; bots: B0 benchmark buy-and-hold; B1 top_n 10 (horizon 3-6 m, monthly rebalance); B2 core_sleeve core .8 / sleeve .2, sleeve_top_n 5, action CANDIDATE_BUY (6-12 m, quarterly); B3 same sleeve (24-60 m, half-yearly); asset_types [ETF, STOCK, EQUITY_CERTIFICATE]. `portfolio/paper_bots.py`, `application/universe_fetch.py`.
- `paper_bots_execution_v1.yaml` — fill_rule next_session_open, fill_time_utc 15:20, lot_size 1, cost_model reference `__default__` order 1000 EUR at open session; rebalance_tolerance_weight 0.01, min_trade_value_eur 500; position_limits narrow_etf .20, unknown_class .20, stock entry .08 / trim trigger .12 / trim to .08, sector .30, country .30, ledger_absolute_exposure_ceiling_eur 1e9; max_buy_retry_sessions 3, max_order_split_sessions 5, missed_fill_grace_calendar_days 5, sizing_price_max_age_days 5, max_stale_mark_sessions 5, proposal_validity_days 7; friction gate rule_expected_benefit_bps 150, rule_uncertainty_bps 25; uncertainty confidence 0.95, minimum_months 6; replay labelled "conditional historical simulation". `portfolio/paper_bots_{execution,replay,report}.py`, `application/{data_service,morning_fill,paper_manual_order,score_backfill,sparebank_opportunity}.py`.
- `settlement_v1.yaml` — settlement lag days (stock/equity/etf): XETRA, Euronext, Euronext Paris, Borsa Italiana, Oslo Børs, OSE, LSE = 2; US = 1. `core/config.py:load_settlement_config`, `portfolio/paper_trading.py`.
- `etf_tax_assumptions_v1.yaml` — informational only: tax_enabled false, tax_residence_country null, source_withholding_rate 0.15 (inert legacy label), hedge_enabled false. `application/instrument_detail_view.py`.
- `strategy_scope.yaml` (167 lines) — schema 2.0, matrix 2026-07-21. 8 `capability_profiles` (score_research, portfolio_research, experimental_research, context_only, paper_simulation, research_only, future_only, rejected) each with 7 stage cells (analyse, portfolio, backtest, paper, draft_order, canary, bounded_automatic) {state, reason_code, prerequisites}; draft_order, canary and bounded_automatic are `unavailable` in every profile. `instrument_rules`: 11 (ordinary_stock, ordinary_etf, ordinary_bond_etf, ordinary_non_exchange_fund, fixed_rate_bond, zero_coupon_bond, floating_rate_bond, inflation_linked_bond, callable_bond, cash, fx) with match_asset_types/CFI prefix, stages, horizons [1W..5Y], allowed_actions. `exclusion_policy`: minimum_market_cap_usd 300000000, minimum_average_daily_value_usd 1000000, excluded_exchanges [OTC, OTCQX, OTCQB, PINK], excluded_product_flags [leveraged, inverse, derivative, crypto, otc, complex_structured]. `strategies`: 33 (10 rejected: futures, options, shorting, martingale, grid, rl_agents, llm_only_management, model_only_trading, return_screenshots, unvalidated_sentiment; TimesFM/Toto challengers have `score_authority: false`). `governance/product_scope.py`, `signals/strategy_templates.py`, `core/versioning.py`.
- `strategy_templates_v1.yaml` — `strategy_templates.v1`, default_enabled true, rejected types [martingale, grid, rl_agents]; 9 templates (etf_dual_momentum, trend_following, defensive_rotation, stock_quality_momentum, stock_value_momentum, low_volatility_watchlist, dividend_quality_watchlist, news_context_watchlist, manual_custom_score_blend); each `execution_allowed: false`, stages paper..bounded_automatic `unavailable`, `definition_hash: auto`. `signals/strategy_templates.py`, `application/strategy_templates.py`.
- `target_strategy_s01_v1.yaml` — `s01-value-quality-v1.0.0`: eligible = P/E percentile <= 0.40 (positive trailing P/E) and quality score >= 5.0; minimum_eligible 10; sector_basis point_in_time; top_n [3,5] equal weight; holding_period_sessions [21,63]; benchmarks [VWCE, VUSA]; forward_leg prospective_only, max_consensus_age_days 45. `application/rank_validation_service.py`.
- `mutation_thresholds_v1.yaml` — scope safety-critical packages, required_kill_rate 1.0, critical mutants hidden_bond_second_calculation, kill_switch_check_removed, pretrade_order_limit_removed, ledger_replay_cutoff_shifted. Referenced by `tests/test_mutation_critical.py`; no loader in `src/` and no match in `scripts/release_gate.py`.
- `gate_policy.yaml` — `gate-policy` 2026-07-12, `executable_authority: false`; 9 gates in order: identity, data_quality, evidence, model_validity, risk (severity `blocker`, order 1-5), valuation, signal, portfolio_fit, cost (`authority_warning`, order 6-9). `governance/migrations.py`, `governance/product_scope.py`, `core/versioning.py`. See [GOV].

### D. Governance, release, storage, plugins

- `authority_matrix.yaml` — `authority-matrix` 2026-07-21 (ADR-0070-v1), execution_allowed false. mandatory_core 5 (local_first_no_subscription, adjusted_price_returns, evidence_and_risk_gates, append_only_audit_trace, execution_disabled); optional_enrichment 4 (provider adapters, timesfm, toto, local_llm_commentary); 7 `authority_stages` (research default-on; shadow_proposal, paper, broker_read_only, draft_order, capped_automatic, disabled all default-off, all `execution_allowed false`); 155 capabilities {capability_id, kind route|dataset|model|strategy|broker, authority_stage, availability, required_approvals, max_quantity_delta 10000}: e.g. `route:/` research, `model:paper` paper, `broker:order_transmission` disabled; 5-line `completion_contract` (authority cannot be promoted by configuration alone). `governance/product_scope.py`.
- `product_governance.yaml` — canonical_name "ETF AI Cockpit"; maximum_operational_authority `manual_research`; broker_execution forbidden; execution_allowed, executable_authority, order_transmission, external_upload, credential_access, autonomous_portfolio_management, unvalidated_ai_score_authority all false; default_research_state `research_candidate`, default_portfolio_review_state `not_applicable`; 5 prohibited_claims (e.g. "guaranteed return", "AI trading bot"); 3 required_disclosures. `governance/product_scope.py`, `core/versioning.py`.
- `rejection_registry.yaml` — 3 permanent rejections: FUTURE-01 (autonomous/broker order routing), FUTURE-03 (broker credential and endpoint handling), WAVE0-NO-EXECUTION. `governance/static_checks.py`.
- `legal_terms_registry.yaml` (265 lines) — `legal-terms.v1`, registry 2026-11-19, review_status `hardening_required`, professional_review_required true; mandatory_source_ids [manual_local, issuer_document, filings_xbrl_org, sec_edgar, index_provider]; mandatory_model_ids [baseline]; 20 sources (terms_status, permitted_cache, redistribution, audit_export, attribution), 4 models (baseline, toto, timesfm, lightgbm), 2 code_and_packages, jurisdictions AU/EU/UK/US `review_required`, terms_change_policy (unknown terms -> disable optional + block release), network_policy (no network at validation). `data/legal_terms.py`, `governance/release_certification.py`, `app/pages/onboarding.py`, `chatgpt_bridge/export_pack.py`, `scripts/check_legal_terms.py`.
- `security_policy.yaml` — `security-policy.v1`: network default_deny, schemes [https], local_ui_host 127.0.0.1, http_api_exposed false; parser_limits max_file 64 MiB, csv 16 MiB, xml 16 MiB, pdf 64 MiB, model 512 MiB, archive members 1000, expanded 512 MiB, compression ratio 100; credentials in os-keychain-or-encrypted-vault, export/log not allowed; blocking severities [critical, high]. `security/policy.py`.
- `supply_chain_intake.yaml` — `supply-chain-intake.v1` (2026-11-19.1), review_status approved; policy: copied code needs approved record, dependency preferred over copying, offline-only updates, allowed boundaries [first_party, dependency, adapter, user_owned_import], prohibited [copied_core, unreviewed_vendor]; signature HMAC-SHA256 (env `ETF_COCKPIT_RELEASE_SIGNING_KEY`, path `artifacts/supply_chain_intake/latest/supply-chain-intake.sig.json`); 28 pinned components (e.g. exchange-calendars 4.13.2, skfolio 1.12.9, arch 9.0.0, lightgbm 4.7.0, scipy 1.18.1, docling-slim 2.150.0, fastembed 0.9.1, chronos-forecasting 2.3.2, bge-small-en-v1.5 ONNX weight files with sha256). `governance/supply_chain_intake.py`, `data/document_embeddings.py`, `chatgpt_bridge/export_pack.py`.
- `supply_chain_policy.yaml` — pip-audit; critical, unclassified and missing-licence findings block; secret_scan tracked-source; HMAC-SHA256; update_mode offline-only; approved_mitigations [] (each needs id, package, version, ISO expires_on); dependency_cooldown_days 7, emergency_patch_window_hours 24, end_of_life_policy block; only the missing detached intake signature is advisory. `governance/supply_chain_intake.py`, `scripts/supply_chain_scan.py`.
- `release_policy.yaml` — python_version 3.12.10, locks `requirements-release.txt` / `requirements-release-parsers.txt`, artifact_roots [build], HMAC-SHA256 with env `ETF_COCKPIT_RELEASE_SIGNING_KEY`; 11 mandatory checks: full_tests, package_build, package_smoke, source_policy, performance_budgets, bulk_cache, security_policy, privacy_backup, legal_terms, sbom, signature. `scripts/release_gate.py`, `scripts/supply_chain_scan.py`.
- `storage_policy.yaml` — `local-hybrid-storage-v1`, storage_schema_version 4: SQLite `data/storage/cockpit.sqlite3` (WAL, foreign keys required) for transactional state; DuckDB over Parquet root `data/analytics` for analytics; migrations idempotent, unknown versions fail closed; retention keep until explicit user action (no automatic deletion); backups Fernet, PBKDF2HMAC-SHA256 390000 iterations, min recovery key 16 bytes, default_retention 5, restore = preview then atomic commit; exports parquet to `exports/storage`, private fields excluded. `core/versioning.py`.
- `performance_budgets.yaml` — `performance-budgets.v1` (2026-07-17), regression_tolerance_pct 10; 13 budgets (limit): startup_cold 5000 ms, first_durable_event 2000, route_render 1000, common_query 500, refresh 10000, algorithm_scores 30000, screen_100 1000, screen_1000 3000, screen_10000 10000, backtest 30000, training 120000 ms, app_peak_memory 1024 MiB, local_storage 10737418240 bytes. `core/performance.py`, `scripts/check_performance_budgets.py`.
- `plugin_registry.yaml` — `plugin-registry.v1`, execution_allowed false; allowlist 6, all `network_access: false`: builtin.local-provider and builtin.baseline-model enabled; builtin.paper-broker, fixed-income.ecb, fixed-income.esma-firds-fitrs, fixed-income.finra-trace disabled. `plugins/builtins.py`, `security/policy.py`.

### E. UI

- `ui_acceptance.yaml` (343 lines) — version 3; 326 `controls` {key, route, control_label, callback, success_signal, controlled_error_signal, acceptance_test, control_type (button|input|navigation|evidence|file_picker)}; every UI control must map to a named acceptance test under `tests/` (e.g. `navigation.home` -> `tests/test_accessibility_contracts.py`). `core/ui_acceptance.py`.
- `ui_settings.yaml` — theme_mode dark, window 1400x900 (min 1100x720), default_page `/`, default_etf VWCE. `core/config.py` (`UISettings`), `chatgpt_bridge/export_pack.py`.


## Interfaces: UI workspaces and routes, MCP tools, ChatGPT bridge, scripts and CLI (IFC)

### IFC-01 Workspaces and routes (43 routes, 9 workspaces)
`core/navigation.py:ROUTE_TITLES` L14-58, `WORKSPACE_GROUPS` L63-73 (authority); `app/router.py:PAGES` L58-105 (lazy page factories; route set != ROUTE_TITLES set -> RuntimeError at import). `configs/feature_registry.yaml`: 43 features, all `execution_allowed: false`. Lifecycle `supported`: `/` `/signals` `/providers` `/evidence` `/diagnostics` `/errors` `/data-health` `/onboarding` `/instrument` `/system-map` `/help`; the other 32 `supported_with_limitations`. Authority: research_state `/` `/signals`; portfolio_review `/portfolio` `/portfolio-optimiser`; context_only `/chatgpt` `/news-context` `/macro` `/help`; user_record `/settings` `/onboarding` `/decision-journal`; rest evidence_only.
Dock order (Alt+1..9 opens first route of group n): Home, Universe, Research, Portfolio, Compare, Lab, Map, Changes, Help. `/instrument/<ID>` resolves to `/instrument` and sets `selected_etf`. Unknown route: "Route unavailable" panel.
| Workspace | Route = page: content |
|---|---|
| Home | `/` Simple Scores: score table in groups Primary ETFs, Primary stocks+certificates, Secondary ETFs, Secondary stocks, Sparebanken; rank-change, distribution, evidence, digest, alert cards; buttons refresh prices, run algorithms, run forecasts, export packs. `/onboarding` First-run Setup |
| Universe | `/universe` instrument table, add/edit/import/remove. `/data-health` freshness, coverage, corruption per store. `/providers` capability, cache, terms, failures. `/catalogue` dataset coverage, source, licence. `/filings` filing identity, period; SEC/ESEF/OAM import. `/etf-disclosures` KID/SFDR/methodology records. `/news-context` dated news as context only. (`/providers` `/filings` `/etf-disclosures` `/news-context` `/evidence` render via `pages/trust_evidence.py`) |
| Research | `/stock-research` statement-derived profitability, balance sheet, valuation. `/instrument` and `/etf` Instrument Detail (`instrument_detail_page`). `/signals` canonical score components, gates, state reasons. `/screener` fundamentals filters, save/export CSV. `/strategy-builder` research-only templates |
| Portfolio | `/portfolio` Sandbox: holdings, what-if, rebalance previews (nothing submitted). `/risk` exposure, factor risk, drawdown, liquidity, cost. `/portfolio-optimiser` 8 deterministic methods. `/stress-lab` replay or explicit shocks. `/decision-journal` decision beside evidence snapshot. `/forward-evidence` observations, matured outcomes. `/paper-bots` frozen paper bots vs VWCE shadow (read-only). `/operations` proposals, paper account, ledger |
| Compare | `/comparison` instrument A vs B scores, prices, evidence; export; save workspace (`app/workspaces.py`: JSON in `WORKSPACES_DIR`, `execution_allowed` forced false) |
| Lab | `/forecasts` Forecast Lab (`forecast_lab.py`): comparison, walk-forward, error vs baseline. `/backtests`. `/training-centre` experiments, registry, approval. `/feature-catalogue`. `/data-models` model tasks, versions, licences |
| Map | `/sectors` exposure strip, globe/map/bars, treemap. `/macro` point-in-time macro with release/vintage dates |
| Changes | `/what-changed` evidence, formula, policy changes between runs. `/jobs` durable job status, errors |
| Help | `/help` glossary. `/settings`. `/import-export` import preview/commit, evidence export, backup. `/diagnostics`. `/errors`. `/evidence` ledger: fact -> source, date, authority. `/chatgpt` Audit Notes (advisory). `/system-map` gates per capability. `/release-readiness`. `/roadmap` Programme Map |

### IFC-02 Shell, router, keys, footer, state
`app/router.py:build_page` L393-423, `render_route_change` L835-898, `handle_shell_key` L712-749, `navigate_to` L188; `app/components/shell/status.py:footer_values` L73, `material_change_count` L25; `app/state.py:AppState` L343.
- Render: builder runs on a worker thread; done within `SKELETON_PATIENCE_S=0.08` s -> one paint, else skeleton then final paint; newest generation wins. 12 heavy routes (`_DEFERRED_RENDER_ROUTES`: /backtests /chatgpt /comparison /diagnostics /evidence /etf /forward-evidence /instrument /settings /signals /stock-research /what-changed) show "Preparing local evidence..." first. Builder exception -> `Route failure: <route> · <detail> No action was executed.` + log event `route_render_failure`.
- Layout: narrow when width < `NARROW_LAYOUT_BREAKPOINT=1100`; body scrolls below `MIN_BODY_HEIGHT=742` (narrow 1400).
- Keys: `/` search; Esc closes overlay, else clears search; Alt+1..9 workspace. Search (`core.navigation.search_commands`, limit 8) rank 0 exact title, 1 title prefix, 2 word prefix, 3 title substring, 4 route/workspace substring.
- Footer: quality clean/ok/pass->OK, warning/review->Review, stale->Stale, blocked/failed->Failed, missing->`Unavailable`+reason (never zero). Forecast source `baseline` or `baseline + <models> (exp.)` from rows with status `ok`. Sample flag when every price `source` matches /sample/i. "What changed" badge = instruments with a `changed` dimension between the latest two runs (`compare_runs`); hidden when no history.
- `AppState`: `snapshot`, `selected_etf`, `evidence_mode`, `analysis_depth`; activity `begin/update/finish/fail/cancel_activity`; actions `refresh_yfinance_data`, `run_algorithm_scores`, `run_forecasting_models`, `import_local_upload`, `export_audit_packet`, `export_chatgpt_pack`, `create_trade_proposal` (returns a Path), `rollback_latest_prices`. The UI only calls `application/*`; no calculation in `app/`.

### IFC-03 MCP dispatch, tiers, confirmation, limits
`mcp/registry.py:invoke_tool` L306-421, `tool` L150-232, `discover_tools` L235; `mcp/tiers.py` L13-84; `mcp/confirm.py:ConfirmationStore` L24-81; `mcp/paging.py` L21-62; `mcp/serialise.py:enforce_response_budget` L146; `mcp/envelope.py:Envelope` L23.
- Tiers: `read`, `read_job`, `research`, `edit`, `paper` (last three write). Default launch: {read}, profile `core` (20 tools, `CORE_PROFILE_TOOLS`); `full` = all 83.
- Decorator: write tier without `readOnlyHint` needs confirmation + `destructiveHint`; handlers sync; parameter `execution_allowed` or `broker*` rejected at import; call argument `execution_allowed` -> INVALID_ARGUMENTS.
- Dispatch: find tool -> tier+profile check -> reject `execution_allowed` arg -> bind args -> rate limit (not for tokenless previews) -> confirmation tool without `confirm_token`: preview + `confirm_token`, nothing committed; with token: consume (payload sha256, `store_revision`, `client_id` match; single use) -> handler -> `enforce_response_budget` -> audit. `tools_paper` and `tools_portfolio` own a `dry_run` (default True) + token contract.
- Token `v1.<b64 body>.<b64 HMAC-SHA256>`: payload_sha256, store_revision, client_id, issued_at, expires_at (TTL 900 s), nonce; random 32-byte process key (restart voids tokens).
- Rate limits `RateLimiter._LIMITS` (sqlite `logs/mcp_rate_limits.sqlite3`): `paper_order_place` 20/86400 s, `ticket_export` 10/86400 s (no tool uses it), `data_refresh` 4/3600 s. `configs/mcp_v1.yaml` repeats them under `rate_limits`, but no code in `src` reads that key (grep): the code table governs.
- Paging: default 25, max 100; cursor HMAC over offset + filters sha256, TTL 3600 s. Oversized row -> `exports/mcp/row-<sha256>.json` link.
- Budget: result <= 32,000 chars (`ETF_COCKPIT_MCP_MAX_CHARS` 4000..200000); DataFrame cap 500 rows; non-finite -> null. Over budget: envelope stored as overflow JSON (24 h, `cockpit://overflow/<32 hex>`); inline `{rows_total, preview, truncated:true, resource_link, execution_allowed:false, next_cursor}`.
- Envelope (extra forbidden): `as_of`, `data_as_of`, `freshness`, `execution_allowed` Literal False, `gate_summary`, `warnings[]`, `unavailable_reason`, `provenance{run_id, universe_revision, scoreboard_binding}`, `next_cursor`, `data`.
- Audit: record per call (tool, tier, args sha256, outcome ok|refused|error, output sha256, duration_ms, client_id); 1000 kept; log events `mcp_tool_begin`/`mcp_tool_end`.
- Errors: TIER_NOT_ENABLED, CONFIRMATION_REQUIRED, RATE_LIMIT_EXCEEDED|UNAVAILABLE, INVALID_CURSOR, INVALID_ARGUMENTS, TOOL_NOT_FOUND, TOOL_CONTEXT_UNAVAILABLE, RESPONSE_BUDGET_EXCEEDED, RESOURCE_NOT_FOUND, RESOURCE_PATH_INVALID, EXPORT_PATH_INVALID|UNAVAILABLE.

### IFC-04 MCP tool table (83 tools)
`mcp/registry.py:discover_tools` L235 (imports `mcp/tools_*.py`), `list_tools` L270; `mcp/tiers.py:CORE_PROFILE_TOOLS` L25.
Flags: R read-only; J `read_job` (submits a local job, derived artifacts only); E/P/Rs edit/paper/research write; `!` confirm flow (call without `confirm_token` returns preview + token, call with token commits); `p` edit-tier read-only preview that issues a token; `*` core profile, every other tool is full-only. `cursor,limit` args omitted. Files `mcp/tools_<group>.py`.
- data (10): `data_health*(dataset,stale_after_days=3)` R; `data_readiness(start,end,every)` R; `data_provider_status(probe=false)` R; `data_validate_prices` R; `data_refresh(source,ids,years=5,rescore=true)` E! 4/h; `data_rollback_prices(reason)` E!; `data_import_preview(path,dataset_type=prices)` Ep; `data_import_commit` E!; `filing_import(path,jurisdiction,instrument_id,source_url,period,sha256)` E!; `score_history_backfill(start,end,every=5,workers=1,force=false)` J.
- etf (6): `etf_holdings(instrument_id,as_of,top_n=25,include_gaps)` R (declares core profile but is not in `CORE_PROFILE_TOOLS`: full only); `etf_look_through*(instrument_id|portfolio,decision_time)` R fail-closed PIT; `etf_overlap*(instrument_ids,weights,include_portfolio)` R; `etf_economics(instrument_id,horizon_days=252)` R; `etf_disclosures(instrument_id)` R; `etf_disclosure_import(kind,path,instrument_id,as_of,sha256)` E!.
- forecast (6): `forecast_get*(instrument_ids,horizons)` R PIT quantiles; `forecast_models_status` R; `forecast_lab_compare(horizon,models,instrument_ids)` R; `backtest_get(cost_regime,strategy)` R cached report only; `stress_test(scenario,shocks,horizon,notional=100000,portfolio=current,reverse_shock_name,loss_limit)` R; `pipeline_run(steps,live_optional_models=false)` J.
- jobs (4): `cockpit_status*(detail=brief)` R; `job_status*(job_id)` R; `job_list(status)` R; `job_cancel(job_id,reason)` read tier, not read-only, no confirmation.
- ops (13): `gates_status*(scope=app)` R; `alerts_list` R; `alert_update_preview(alert_id,action,expected_revision,until)` R; `alert_update(...,confirm_token)` E dismiss/snooze; `what_changed*(since=7d)` R; `activity_log(since,event_type)` R; `diagnostics` R; `report_export(kind=review_pack,as_of)` J; `audit_validate(path|text)` R; `audit_import(path)` E!; `settings_get(section)` R secret-stripped; `settings_change_preview(changes)` R; `settings_change_commit(changes,expected_revision)` E! provider metadata only.
- paper (10): `paper_bots_status*(as_of)` R; `paper_bots_run(as_of,dry_run=true)` P records nothing, returns unavailable (decisions come only from `scripts/run_daily_paper.py`); `paper_replay_run(as_of,survivorship=strict,export=false)` P!; `paper_account_open(name,base_currency,starting_cash)` P!; `paper_portfolio*(account_id)` R; `paper_controls_status(account_id)` R; `paper_order_preview*(account_id,instrument_id,side,quantity|amount_eur|target_weight,rationale,evidence_refs)` P! gate-checked; `paper_order_place*(proposal_id,instrument_id,quantity)` P! 20/day, fills at server-derived price and costs; `paper_order_cancel(order_id,reason)` P!; `paper_kill_switch_activate(reason)` P!.
- portfolio (11): `portfolio_overview*(as_of,currency=EUR,sections)` R; `portfolio_risk(profile_id=medium)` R; `portfolio_candidate_analyse(target_weights,cash_weight=0,notional)` R sandbox; `portfolio_optimise(objective=equal_weight,constraints)` R; `portfolio_reconcile(as_of,known_at)` R; `monthly_decision_pack(month)` R; `portfolio_import_preview(path,source_format=canonical,locale=en_US)` Ep; `portfolio_import_commit(preview_id)` E!; `portfolio_import_rollback(batch_id,reason)` E!; `journal_entries(instrument_id,since)` R; `journal_record(thesis,decision,evidence_refs,alternatives,confidence,invalidation_rules,review_date,instrument_ids)` E!.
- research (5): `research_findings*(subject,kind,since,include_news,include_theses,prepare_items)` R; `research_record_findings*(items,expected_revision)` Rs!; `research_record_thesis_preview(instrument_ids,thesis,evidence_refs,invalidation_rules,review_date)` R; `research_record_thesis(...,expected_revision)` Rs!; `research_document_search(query,as_of,limit=10)` R, hit text untrusted.
- scores (11): `scores_ranked*(asset_type,region,top_n=25,buy_eligible_only,include_gated)` R; `score_explain*(instrument_id)` R; `score_history(instrument_id,range=1Y)` R; `screen_run(filters,sort,fields,top_n)` R; `instrument_detail*(instrument_id,sections)` R; `compare_instruments*(ids 2-5,range=1Y,max_points=252)` R; `sector_overview(sectors)` R; `top_n_selection(mode=cross_asset,top_n=25,risk_profile)` R, no persisted run; `analysis_run(profile=quick)` J; `candidate_analyse(identifiers,years=5,allow_network=false)` J; `rank_validation_run(years=(1,3,5),scope=listing:euronext_oslo:all,benchmark_id)` J.
- universe (7): `universe_search(query,asset_type,tier,enabled)` R; `instrument_lookup*(identifier)` R open-world; `identity_get(instrument_id)` R; `universe_change_preview(action,instrument_id,fields)` Ep; `universe_change_commit(...,expected_revision)` E!; `universe_import_preview(source)` Ep; `universe_import_commit(source,expected_revision)` E!.

### IFC-05 MCP resources, prompts, transports, worker
`mcp/resources.py:RESOURCE_SPECS` L34-49; `mcp/prompts.py:PROMPT_SPECS` L66-77; `mcp/server.py:create_server` L93; `mcp/http.py:create_http_server` L205; `mcp/worker.py:WorkflowWorker`.
- Resources (14, `cockpit://`, read through the matching tool): `status`, `scoreboard/latest` (top 50), `instrument/{id}`, `universe`, `data/health`, `gates`, `paper/bots`, `portfolio/current`, `research/{id}`, `journal/recent` (20), `policy/{name}` (portfolio_policy_v1, risk_limits, pre_trade_limits_v1, gate_policy, authority_matrix, paper_bots_v1, strategy_templates_v1), `methodology/{topic}` (score_engine_v3, forecast_promotion, glossary, forward_evidence_diary), `exports/{path}` (json/csv/md/txt <= 1 MiB under exports, data/chatgpt_exports, data/reports, data/derived), `overflow/{id}`.
- Prompts (10, text only, no authority): health_check, weekly_review(since=7d), research_best_etfs(n=5<=20), research_best_stocks, assess_web_candidates (stops at `universe_change_preview`), sentiment_paper_trade (stops before `paper_order_place`), add_instrument, explain_instrument, monthly_decision, bots_review.
- stdio: `scripts/run_mcp_server.py --root --tiers --profile --client-id` (default client `local-stdio`; SDK missing -> exit 2).
- Remote HTTP (`configs/mcp_v1.yaml`): `remote.enabled: false`; 127.0.0.1:8000 path `/mcp` (loopback enforced), core profile, tiers read/research/paper only (never edit, read_job); OAuth issuer/resource must be HTTPS (env `ETF_COCKPIT_MCP_ISSUER_URL`, `ETF_COCKPIT_MCP_RESOURCE_URL`); scopes `cockpit:read`/`cockpit:research`/`cockpit:paper` each map to one tier; stateless HTTP; DNS-rebinding protection. `tunnel` keys are not read by `src`; `scripts/mcp_tunnel.ps1` has own params (`-Enabled`, `-MaxDurationMinutes` 1..120 default 30, `-Command`, `-ArgumentList`).
- Worker: one daemon thread drains the job queue (poll 0.1 s, back-off 0.5 s); `ETF_COCKPIT_MCP_WORKER_ENABLED=false` disables.

### IFC-06 ChatGPT export pack (manual; nothing is sent)
`chatgpt_bridge/export_pack.py:export_review_pack` L296-360, `_stage_review_pack` L374-595, `_write_audit_manifest` L677-804; `scripts/export_chatgpt_pack.py` (`--date` unused); UI `AppState.export_chatgpt_pack`.
- Output `data/audit_packets/audit_packet_<YYYY-MM-DD>/` + `.zip`, built in `.staging-<8hex>` and swapped in with backup and rollback (failed export keeps the last good pack). Feature rows dated after `as_of_date` are dropped (no look-ahead).
- Files: `00_prompt.md` (`CHATGPT_REVIEW_PROMPT`: 10 tasks; output = report with 7 headings + one JSON per `08_response_schema.json`); `01_portfolio_summary.json` (`cash_weight = max(0, 1 - sum current_weight)`; per enabled instrument current_weight, target_weight (missing -> 0.0), drift (= current when no target), role, region, sector, currency; `risk_limits`); `02_signal_table.csv` (43 columns `SIGNAL_TABLE_COLUMNS` L136-180: authority states, canonical scores, formula checksums, blocked_by, cost-edge fields; `score_1w..score_9m` always empty); `03_etf_detail_metrics.csv`; `04_model_forecasts.csv`; `05_backtest_summary.json`; `06_recent_news_events.md`; `07_questions_for_chatgpt.md`; `08_response_schema.json` (copy of `configs/chatgpt_schema.json`); `09_readme.md`; `10_validation_report.json`; `11_risk_gate_report.json`; `12`/`13` reference-data and FX inventories; `14_scoreboard.csv`; `18_derived_manifest.json`; `combined_review_packet.md`; `evidence_export/**`; `audit_manifest.json`; `checksum_manifest.json`.
- `audit_manifest.json`: `{schema_version:1, contract:"complete-audit-v1", required[42], checksums, derived, evidence, governance}`; a required record has path, schema_version, source_authority, allow_unavailable, sha256; a missing optional source gets a marker file with `unavailable_reason: source_not_available`, never an empty file. Checksum manifests exclude themselves.
- Validator `audit_packet.py:validate_audit_archive` L73-153: strict when contract is `complete-audit-v1` or any item has `source_authority`: all 29 `COMPLETE_AUDIT_REQUIRED_PATHS` declared; every required file and `checksums` entry must match its sha256; extra file -> `unlisted:<name>`; every file secret-scanned. Valid = no missing, no checksum error, no secret finding. Extraction refuses path traversal.

### IFC-07 ChatGPT audit import and schema
`chatgpt_bridge/import_audit.py:import_audit_json` L16-68; `validation.py:validate_audit_text` L60-88, `_recommends_execution` L47; `schemas.py` L11-104; `configs/chatgpt_schema.json`; `scripts/import_chatgpt_audit.py --path`; UI `/chatgpt`.
- Import: `.zip` is validated and then always rejected (import a commentary JSON note instead); reject unredacted secrets (`<key> = <value>` for api_key, access_token, refresh_token, client_secret, private_key, signing_key, token, secret, password, passwd, authorization, bearer; value must be `***redacted***`; `has_api_key`/`requires_api_key` exempt); `validate_audit_text(raw, enabled ids)`; `review_date` must be ISO `YYYY-MM-DD`; write `data/chatgpt_imports/chatgpt_audit_<date>[_<n>].json` = `{source, imported_at, as_of_date, confidence = mean(conviction) or 0.0, executable_authority:false, execution_allowed:false, can_change_scores/actions/configuration:false, audit}`; append `chatgpt_audit_imported` to `chatgpt_audits.jsonl`. An import never changes scores, actions or configuration.
- Validation order: JSON object; every string anywhere split into clauses on `. ; ! ?`; a clause holding one of 9 phrases (automatic execution, execute automatically, place the order, submit order, broker should, auto trade, autotrade, place any orders, execute trades automatically) is refused unless the whole clause is an explicit prohibition ("do not place the order without review") -> "recommends automatic trading"; schema by `schema_version`: "2.0" -> `ChatGPTAuditV2`, else v1 `ChatGPTAudit` (must be "1.0"); every `etf_id` in `portfolio_actions` and `ignored_signals` must be an enabled universe id.
- v2 (`extra=forbid`): `review_date`; `overall_view` risk_on|neutral|risk_off|unclear; `portfolio_actions[]` {etf_id; `research_state` research_candidate|watchlist|hold_review|avoid|needs_evidence|manual_review|not_scoreable; `portfolio_review_state` not_applicable|maintain_review|increase_exposure_review|reduce_exposure_review|exit_thesis_review|constraints_blocked; `analysis_status` complete|partial|unavailable; `research_promotion_allowed` and `portfolio_review_allowed` forced False; `execution_allowed` Literal False; conviction 0..1; reason_short; main_supporting_metrics, main_risks, blocked_by, manual_checks}; `ignored_signals[]` {etf_id, reason}; `risk_flags[]` {type concentration|data_quality|overfitting|model_disagreement|liquidity|cost|thesis_change; severity low|medium|high; description}; `model_audit` {toto_usefulness, timesfm_usefulness, baseline_comparison, overfitting_concerns[]}; `dashboard_notes[]`.
- v1 (import only): `action` in hold, no_trade, add_candidate, trim_candidate, manual_review, buy, add, trim, sell (advisory text).

### IFC-08 Scripts (`scripts/`; all keep `execution_allowed=false`; write only under the data root)
Shared `scripts/run_pipeline_cli.py:require_cached_inputs` L11, `run_cli` L20: `require_cached_inputs` (cached data required, else "Cached input unavailable", no sample fallback), `run_cli` (`ETF_COCKPIT_ROOT` needs `configs/universe.yaml` + `data/`; exit 1 on OSError/ValueError/KeyError).
| Script | Args | Action / side effects |
|---|---|---|
| `run_app.py` | `--smoke` | UI via `app.flet_app.run`; `--smoke` = `build_snapshot`, prints `snapshot_ok as_of= signals= backtests=` |
| `smoke_app.py` | `--mode source\|native\|portable-native\|launcher\|first-run\|offline`, `--port` 8550, `--timeout` 60 | starts `run_app.py` (OPEN_BROWSER=0, SMOKE_MODE=1), checks UI inventory vs `ui_acceptance.yaml`, title, Simple Scores labels |
| `run_signals.py`, `run_forecasts.py`, `run_backtest.py`, `update_data.py` | `--date latest\|YYYY-MM-DD`; `--etf` (repeat); none; `--sample` | `generate_signals`; `run_forecast_recipe` writes forecast cache (exit 1 if a model failed); `run_backtest` (exit 1 if `quality_label=not_available`); sample provider only |
| `run_daily_paper.py` | `--root`, `--monthly-contribution-eur 0`, `--dry-run`, `--incremental-prices`, `--skip-fundamentals`, `--refresh-fx` | `application.daily_paper.run_daily_paper`: capture, score, gated decisions, paper accounts, publish; one JSON line |
| `run_morning_fill.py` | `--root` | `run_morning_fill`: observe session opens for paper fills; exit 0 if available/skipped |
| `run_paper_bots.py` | `--as-of` (tz-aware ISO datetime), `--replay` | `run_paper_bots` then `run_paper_bot_execution` (fill at next open + VWCE shadow); `--replay` = `run_historical_replay` |
| `data_readiness.py` | `--root --start --end --every --thresholds --reconstructed` | read-only launch gate (`configs/data_readiness_v1.yaml`); exit 0 pass, 1 fail, 2 bad usage |
| `backfill_score_history.py` (`--start --end --every --workers --force`), `replay_paper_bots_from_backfill.py`, `export_replay_ledger.py`, `run_rank_validation.py`, `run_tuning.py` (`--mode synthetic\|walk-forward`), `build_pit_cost_table.py`, `ecb_cash_rates.py` (`fetch\|table`) | `--root`, `--as-of`, `--out` | separate backfill score store; conditional replay + CSV ledger; read-only rank validation; tuning writes proposal artefact only; `execution-cost-v1` table; ECB overnight rates |
| `refresh_stock_fundamentals.py`, `refresh_macro.py`, `collect_holdings.py` | `--root [--ids]`; `--workers` | SEC EDGAR then yfinance fundamentals; FRED/ALFRED vintages -> `MacroWarehouse` (context only); forward-only iShares holdings |
| `run_mcp_server.py`, `export_chatgpt_pack.py`, `import_chatgpt_audit.py` | | see IFC-05, IFC-06, IFC-07 |
| `scheduled_refresh.ps1` | `-Job Daily\|Weekly\|Fill -Root -Python` | env CUDA_VISIBLE_DEVICES=-1, OPEN_BROWSER=0; log `<Root>\logs\scheduled\<Job>-<stamp>.log`; Daily = `run_daily_paper --incremental-prices --skip-fundamentals --refresh-fx`; Weekly = `refresh_stock_fundamentals` (stamp `weekly-fundamentals.ok`, one run per Saturday-week) then `refresh_macro`; Fill = `run_morning_fill`; Daily/Weekly share mutex `Global\ETF-Cockpit-Data-Jobs` |
| `register_scheduled_refresh.ps1` | `-Root -Python` | registers `ETF-Cockpit-Daily-Prices` daily 22:30 (4 h limit), `ETF-Cockpit-Weekly-Fundamentals` Sat/Sun/Mon 10:00 (8 h), `ETF-Cockpit-Session-Opens` Mon-Fri 15:45 (1 h); existing tasks skipped |
Other scripts (purpose in module lines): acquisition/import/PIT research (`acquire_*`, `ingest_*`, `import_*`, `pit_*`; `fetch_full_universe` needs `--promote` for canonical writes); diagnostics (`render_ui_pages` blank-variance threshold 4.0, `score_coverage_report`, `validate_app`); governance, CI, release (`programme_execution --check|--issue`, `generate_programme`, `release_gate`, `check_*`). Packaging: `build_windows.bat` (maturin 1.16.0 wheel, Rust 1.100.0, optional PyInstaller, folder `build\ETF_AI_Cockpit_Portable_v1.1.0b1`), `first_run_setup.bat` (venv, `requirements-dev.txt`, `run_app.py --smoke`), `launcher_core.py` (port 8550, fallbacks 8580/8601).

### IFC-09 Application entry points
`main.py` L1-11: `configure_runtime_environment()` then `app.flet_app.run()`. `scripts/run_app.py` L17-29: adds `src` to path, same call (`--smoke` builds a snapshot instead). `app/flet_app.py:run` L350-407, `main` L251, `initialise_page` L126.
- Env: `ETF_COCKPIT_VIEW` (`web` default; `desktop`/`flet_app` = native window), `ETF_COCKPIT_PORT` (8550; int 1024..65535 else ValueError; busy -> next free port), `ETF_COCKPIT_OPEN_BROWSER` (1; 0/false/no off), `ETF_COCKPIT_ROOT`, `ETF_COCKPIT_OFFLINE`, `ETF_COCKPIT_SMOKE_MODE`, `FLET_PLATFORM`, `FLET_FORCE_WEB_SERVER`. Host always `127.0.0.1`.
- Startup: web view reuses a running instance only if `data/runtime/web_instance.json` (port, pid, identity) matches a live pid and the port serves `/cockpit-instance-<identity>.txt`. Title "ETF AI Evidence Cockpit". Skeleton shell paints first; `AppState.load()` runs on a background thread; failure -> "The local data could not be loaded. See logs/startup.log; no data was changed." Default route `config.ui.default_page`.


## Data stores and schemas

Layout (`core/paths.py`): raw inputs `data/raw/<source>`; layers `data/clean` (normalised Parquet), `data/validated/prices` (price store), `data/derived` (scores, evidence), `data/{features,forecasts,backtests,portfolios,workspaces,operations,snapshots,reports,...}`; plus `models/`, `logs/`, `exports/`, `backups/`. SQLite `data/storage/cockpit.sqlite3`; analytical Parquet `data/analytics/<dataset_id>/<generation_id>.parquet`. Policy: `configs/storage_policy.yaml`.

### Price store (`data/duckdb_store.py`, `data/validation.py`)
- `data/validated/prices/prices_daily.parquet` is the key; the store is the sibling directory `prices_daily/`: one immutable part per month `<YYYY-MM>.<generation>.parquet` (row groups of 10000, sorted by instrument then date). `manifest.json` (previous: `manifest.previous.json`) is the commit point: `{generation, digest, rows, months{month:{file, rows, sha256}}, schema}`; `digest` = sha256 of `"<month> <sha256>\n"` lines. Writers hold `writer.guard` (wait 900 s).
- Required columns: date, etf_id, open, high, low, close, adjusted_close, volume, currency. Row key = (`etf_id` or `instrument_id`, `date`). `price_store_schema` = union of part schemas (int64+double -> double); `date` = `timestamp[ns]`, no zone; `ingested_at`, `known_at`, `available_at` = `timestamp[ns, tz=UTC]` (point-in-time stamps). Rows without a valid date raise. Sources `synthetic_sample`, `sample_generator` are refused unless `data.allow_synthetic_sample_data=true`.
- Holdings CSV `data/portfolios/current_holdings.csv`: as_of_date, etf_id, units, market_price, market_value_eur, current_weight, source. Features: `data/features/features_daily.parquet`.
- DuckDB is no persistent store here: the only `duckdb.connect` is `":memory:"` in `data/hybrid_platform.py:query_generation` (`read_parquet(?)`).

### Analytical generations (`data/hybrid_platform.py`)
`publish_generation(dataset_id, generation_id, frame)`: frame must hold `stable_id` and `run_id`; the Parquet payload is staged, hashed (sha256) and catalogued in SQLite (`status` `publishing` -> `published`); same id with other content raises ValueError; stale pending generations are recovered after 5 min. `query_generation`, `compact_generations(dataset_id, keep_latest=1, confirm=False)`.

### SQLite (`data/local_storage.py`; `STORAGE_SCHEMA_VERSION = 8`; WAL, `foreign_keys=ON`; a newer database fails closed)
Migrations: v1 `transactional_records`; v2 generations and `storage_operations`; v3 and v8 `bitemporal_observations`; v4 workflow and durable-job tables; v5 `ledger_*`; v6-v7 not verified. Also `schema_migrations(version PK, name, applied_at)`.

| Table | Key | Main columns |
| --- | --- | --- |
| transactional_records | PK(entity_type, entity_id) | payload_json, revision>0, created_at, updated_at, deleted_at |
| analytical_generations | PK(dataset_id, generation_id) | relative_path UNIQUE, sha256, row_count, columns_json, stable_id_count, run_id_count, status, committed_at |
| analytical_generation_keys | PK(dataset_id, generation_id, stable_id, run_id) | FK to generations, cascade |
| storage_operations | operation_id | operation (compaction), completed_at, detail_json |
| bitemporal_observations | observation_id; UNIQUE(dataset_id, stable_id, source_id, revision) | entity_id, stable_id, value_json, valid_from/valid_to, published_at, available_at, observed_at, ingested_at, revised_at, revision, source_checksum, timezone_confidence, availability_confidence (`exact`/`inferred`), status (`active`/`retracted`/`superseded`) |
| workflow_runs | workflow_id | workflow_type, status (queued, running, succeeded, failed, cancelled, blocked), dedupe_key, input_hash, inputs/outputs/resource_json |
| durable_jobs | job_id; UNIQUE(workflow_id, job_key) | status, retry_count, max_retries, lease_owner, lease_expires_at, heartbeat_at, checkpoint_json, cancel_requested |
| durable_job_dependencies, durable_job_events | PK(job_id, dependency_job_id); event_id | events carry `previous_hash` -> `event_hash` (hash chain) |
| ledger_accounts / ledger_entries / ledger_postings | PK(account_id, authority) / (entry_id, authority) / (entry_id, authority, line_number) | authority `paper`/`broker`; account_type asset, liability, equity, income, expense; entry status `posting`/`posted`, reversal_of_entry_id; posting currency or instrument_id+quantity_delta, debit_amount/credit_amount as decimal TEXT |

Other SQLite tables (module; file location not verified): `capture_log`, `interval_revisions`, `licensed_imports`, `licensed_history` (`data/universe_membership.py`; scope, snapshot_date, known_at, licence_ref, valid_from/valid_to); `chunks`, `chunk_embeddings` (`data/document_chunks.py`, `document_embeddings.py`; PK(chunk_id, index_version, model_revision), vector BLOB); `rate_calls` (`mcp/registry.py`); `order_intents`, `order_lifecycle_events`, `order_reservations`, `unsettled_cash_commitments` (`trading/order_lifecycle.py`, `cash_reservation.py`; `execution_allowed` column, idempotency_key). The generated `docs/reference/data-dictionary.md` (`scripts/generate_data_dictionary.py --check`) lists the same tables; its "Application contracts" table is empty.

### Parquet datasets (paths only; column schemas not verified unless shown)
- `data/clean`: `fund_holdings` (security, weight, instrument_id, as_of, source, source_id, completeness, freshness, confidence, authority, score_eligible), `fx` (date column `as_of_date|date|rate_date`, rate column `rate|fx_rate|exchange_rate|mid`), `etf_economics`, `etf_fund_total_return`, `etf_benchmark_total_return`, `etf_metadata`, `etf_holdings`, `statement_facts`, `fundamentals`, `news_context`, `event_calendar`, `fund_documents`, `instrument_identity`, `source_conflicts`, `provider_probe_results`, `priips_kid_records`, `sfdr_records`, `etf_report_records`.
- `data/derived`: `scoreboard`, `score_history` (run_id, instrument_id, asset_type, data_as_of_date, evidence_score_10, evidence_quality_10, risk_friction_10, final_combined_score_10, coverage, rank, freshness_status, final_action, research_state, portfolio_review_state, ...), `score_components`, `score_metric_history`, `evidence_ledger` (evidence_id, run_id, instrument_id, component, source_id, source_authority, authority_rank, as_of_date, freshness_status, conflict_status, confidence, calculation_method, `score_eligible`, `executable_authority`, evidence_value, created_at), `feature_drivers`, `correlation_clusters`, `benchmark_attribution`, `paper_trades`, `score_history_backfill*`; JSON `version_registry.json`, `score_formula_registry.json`.

### Typed records (`core/types.py`)
`DatasetMetadata` (source_name, as_of_date, ingested_at, currency, timezone, checksum, staleness_status); `ForecastResult` (run_id, model_name, etf_id, forecast_date, horizon_days, expected_return, q05..q95_return, forecast_vol, `model_allowed_in_score=False`, promotion_status `not_proven`, calibration_status `not_evaluated`); `ComponentScores` (momentum, trend, risk, rebalance, relative_strength, toto, timesfm, baseline_ml, chatgpt_thesis, penalties); `SignalResult` (run_id, etf_id, total_score, confidence, blocked_by, research_state, portfolio_review_state, `execution_allowed: Literal[False]`, schema_version `2.0`); `DataQualityIssue`, `DataQualityReport`.

### Append-only JSONL logs
`logs/session`, `errors`, `timings`, `workflow`, `activity`, `model_runs`; paper `ledger.jsonl`; `signal_log.jsonl`; trading `audit.jsonl`; decision-journal, forward-evidence and thesis-diary `operations.jsonl`/`events.jsonl`; `chatgpt_audits.jsonl`; `invalidations.jsonl`. Directory and record schema per log: not verified.

### Code-vs-config note
`configs/storage_policy.yaml` declares `storage_schema_version: 4`; code has 8. The code value governs the migration check.


## Stack, dependencies, packaging and launchers

Source: `pyproject.toml`, `requirements*.txt`, `MANIFEST.in`, `ETF_AI_Cockpit.spec`, `*.bat`, `packaging/`, `rust/etf_kernels/` (all read at the pinned commit).

**Project**: `etf-ai-cockpit` 1.1.0b1, Python >= 3.11, build backend setuptools 84.0.0 + wheel 0.48.0, packages found under `src/`. Package data: `etf_cockpit.resources/benchmark_reference_registry.json`; `etf_cockpit.app/assets/{icons/*.png, fonts/*, background/*, globe/*, geo/*}`; data-file `configs/ui_acceptance.yaml`. Pytest: `pythonpath=src`, `testpaths=tests`, `addopts="-q -p no:cacheprovider"`, markers `serial` (unsafe for parallel runs, stays in the authoritative serial lane) and `xdist_group(name)` (report-only xdist pilot).

**Core dependencies** (`requirements.txt` = `[project].dependencies`): flet>=0.28,<1.0 · flet-web>=0.85,<1.0 · fastapi<0.145 (flet-web 0.85 passes `openapi_prefix`, removed in fastapi 0.145) · pandas>=2.2 · numpy>=1.26 · pyarrow>=15 · duckdb>=1.0 · plotly>=5.20 · pydantic>=2.7 · pyyaml>=6.0 · python-dotenv>=1.0 · requests>=2.32 · rich>=13.7 · joblib>=1.4 · cryptography>=43,<51 · scikit-learn>=1.5 · scipy>=1.13 · yfinance>=1.5 · exchange-calendars>=4.13,<5.

**Optional extras** (each also a `requirements-<name>.txt`; features degrade to deterministic baselines or `unavailable` when absent):
| extra | contents |
|---|---|
| mcp | mcp>=2,<3 (MCP server, see IFC) |
| dev | pytest>=9,<10 · hypothesis>=6.140,<7 · ruff>=0.12,<1 · mypy>=1.16,<2 · pytest-timeout>=2.4,<3 |
| parsers | arelle-release[esef] 2.47.x · pillow>=13,<14 · pdfplumber 0.11.x · defusedxml 0.7.x · feedparser 6.x · pypdf 7.x |
| quant | skfolio==1.12.9 · arch==9.0.0 · statsmodels==0.15.0 · lightgbm==4.7.0 · scipy==1.18.1 (Python >= 3.12) |
| sec | edgartools==6.1.0 · lxml==6.1.3 |
| documents | docling-slim==2.150.0 with extras convert-core, format-pdf, models-local, feat-ocr-rapidocr-onnx, feat-chunking |
| retrieval | fastembed==0.9.1 |
| models | torch>=2.11,<2.13 (`requirements-models.txt` pins torch 2.11.0+cu128 via the PyTorch cu128 index) · safetensors 0.8 · huggingface-hub 1.27 · transformers 5.15 · timesfm==3.0.2 · toto-2==2.0.0 (Python >= 3.12) · einops · gluonts[torch] 0.17 · jaxtyping · dd-unit-scaling · rotary-embedding-torch · lightning 2.6.6 · chronos-forecasting==2.3.2 |

**Release pins**: `requirements-release.txt` holds exact versions of the core stack (for example flet 0.85.3, fastapi 0.142.1, pandas 2.3.3, numpy 2.4.4, pyarrow 25.0.0, duckdb 1.5.4, pydantic 2.13.4, scikit-learn 1.9.0, scipy 1.18.1, yfinance 1.5.1, exchange-calendars 4.13.2) plus pytest 9.1.1, pytest-xdist 3.8.0, hypothesis 6.156.6, ruff 0.15.20, mypy 1.20.2, pip-audit 2.10.1, build 1.3.0; extras install with `-c requirements-release.txt`. `requirements-release-parsers.txt` pins the parser stack. `requirements-github-mutation-runtime.txt` pins cffi 2.0.0, cryptography 50.0.0, pycparser 2.23 with SHA-256 hashes.

**Rust kernels**: crate `rust/etf_kernels` (maturin 1.16.0, PyO3 abi3-py311), installed with `python -m pip install ./rust/etf_kernels`; the package is imported as `etf_kernels` [RST-01..12]. The PyInstaller spec raises if `etf_kernels` is missing: the compiled kernels are the one production path of their calculations.

**Launchers (Windows)**:
- `ETF_AI_Cockpit.bat` [54 lines]: creates `.venv` (`py -3.13`, else `python -m venv`; a broken venv is moved to `backups/venv_broken_<stamp>`), `pip install -r requirements.txt`, runs `scripts/launcher_core.py launch --mode source --root <dir> --preferred-port 8550 --open-browser 1 --timeout 60`; env `ETF_COCKPIT_ROOT` (project dir), `ETF_COCKPIT_VIEW=web`, `ETF_COCKPIT_PORT` (default 8550); falls back to the packaged exe `build\flet_dist\ETF_AI_Cockpit\ETF_AI_Cockpit.exe` (`--mode native`).
- `Run_ETF_AI_Cockpit_EXE.bat`: starts the packaged exe, probes the local web UI with curl, opens the browser.
- `Launch_Latest_ETF_AI_Cockpit.bat`: builds the latest portable package, then launches it (`--mode portable-native`; falls back to the source launcher).
- `run_diagnostics.bat`: installs requirements, runs `scripts/run_app.py --smoke`.
- `update_models.bat`: prints where to place weights (`models\timesfm\`, `models\toto\`); the app runs baseline-only until configured.

**Windows executable** (`ETF_AI_Cockpit.spec`, PyInstaller, 80 lines): entry `src/etf_cockpit/main.py`; bundles `configs`, `models/lightgbm`, `models/cached`, `flet_web`, Flet icons JSON, app assets; runs Flet's local web view (desktop client excluded); excludes torch, transformers, timesfm, toto2, tensorflow, onnxruntime, torchaudio, torchvision, gluonts, einops, jaxtyping, accelerate (optional model weights stay outside the one-file package); version resource `packaging/windows_version_info.txt`; notices `packaging/THIRD_PARTY_NOTICES.md`. `MANIFEST.in` grafts `configs` and `scripts` and includes README, README_FIRST_RUN and the requirement files.

**Repo root documents**: `AGENTS.md` (operating rules, see Tests/CI section), `README.md`, `README_FIRST_RUN.md`, `CHANGELOG.md`, `RELEASE_NOTES.md`, `CONTRIBUTING.md`, `ISSUES.md`, `IMPLEMENTATION_NOTES.md`, `ETF_AI_Portfolio_Cockpit_Master_Spec.md`; plan and report notes (`plan.md`, `PLAN_*.md`, `REPORT.md`, `HDP1_REPORT.md`) are history, not authority.


## Tests, CI, release gates and programme control

### Test layout (`tests/`)
- 887 `.py` files. Subdirectories: `ui` 103 (`test_page_*` per route, kit, charts), `bughunt` 32, `mcp` 15, `refactor_parity` 14 (golden tests), `issue0014` 9 (browser, packaged, source workflows), `application` 6, `operations` 6, `scope_boundary` 3 (execution boundary, package inventory, rejection registry), `release` 2. Top level about 697 (887 minus subdirectories; includes `conftest.py`, `mutation_harness.py`). Test count: not verified.
- pytest (`pyproject.toml`): `pythonpath=["src"]`, `testpaths=["tests"]`, `addopts="-q -p no:cacheprovider"`; markers `serial`, `xdist_group`. Python `>=3.11`; CI pins 3.12.10.
- Guard tests named by the developer guide: `test_architecture_boundaries.py`, `test_import_layering.py` (pages read data only through the application API or UI facade), `test_button_contracts.py`, `test_flet_layout_contracts.py`, `test_accessibility_contracts.py`, `test_plugin_contracts.py`, and three documentation tests (`test_documentation_integrity.py`, `test_user_documentation.py`, `test_architecture_documentation.py`).
- Acceptance threshold read: `tests/test_mutation_critical.py` loads `configs/mutation_thresholds_v1.yaml` (loader in `tests/mutation_harness.py`) and asserts `required_kill_rate == 1.0` and "mutant killed" for all four critical mutants (hidden_bond_second_calculation, kill_switch_check_removed, pretrade_order_limit_removed, ledger_replay_cutoff_shifted).
- Sharding (`tests/conftest.py`): `ETF_COCKPIT_TEST_SHARD=k/N`; LPT balancing over `tests/file_durations.json` (refresh: `scripts/update_test_durations.py`). Two phases: `-m "not serial" -n auto --dist worksteal`, then `-m serial`.

### Local commands
- `python -m pip install -e ".[dev]"`; `python -m pytest tests -q`; `python scripts/run_app.py --smoke`.
- `python scripts/validate_app.py --root . [--quick|--changed|--full|--offline|--packaged] [--issue ID] [--phase ID] [--report-only]` (one mode; default `quick`). Modes quick, changed, issue, phase, offline run `validate_issue_registry.py`, `compileall -q src scripts` and `smoke_app.py --mode offline --timeout 30`; `changed` adds the related pytest files (two-phase xdist) unless `--tests-covered-by-release-gate`; `full` and `packaged` run only `release_gate.py --output artifacts/release/latest` (timeout 3600 s). Report: `artifacts/validation/latest/validation.json`.
- Drift checks: `generate_data_dictionary.py --check`, `generate_application_api_docs.py --check`, `generate_programme.py --root . --check`.

### Release gate (`scripts/release_gate.py`)
Local-first. Policy `configs/release_policy.yaml`: 11 mandatory checks (full_tests, package_build, package_smoke, source_policy, performance_budgets, bulk_cache, security_policy, privacy_backup, legal_terms, sbom, signature). It runs the two-phase tests, builds and smoke-tests the Windows package, writes a CycloneDX SBOM and `manifest.json`, and signs it with HMAC-SHA256 (`ETF_COCKPIT_RELEASE_SIGNING_KEY`) to `manifest.sig`; also `release-report.md` and JUnit files. `check_performance_budgets.py`, `check_source_policy.py` and `check_legal_terms.py` run when their config and script exist; otherwise "skipped". A mandatory failure gives a non-zero exit. Flags: `--skip-tests`, `--skip-package`, `--skip-smoke`, `--allow-unsigned`, `--dry-run`.

### GitHub workflows (`.github/workflows/`; actions pinned by SHA; Python 3.12.10)
| Workflow | Trigger | Content |
| --- | --- | --- |
| release-gate.yml | `pull_request`; cron `17 3 * * *` | Evidence only; cannot close issues, publish or change protected state. Jobs below. |
| status-transition-guard.yml | PR touching `issues/issue_registry.json`, `CURRENT_STATUS.json` or `PROGRESS.md` | `validate_issue_registry.py`, `generate_issue_registry.py --check`, `update_programme_status.py --check`, `status_transition_guard.py --manifest .github/status-transition-guard-manifest.json`. |
| programme-convergence.yml | push to main; dispatch (`remote_snapshot`, `reviewed_sidecar`) | Read-only. Defers when the push changed the candidate or ledger. Checks head == `origin/main`, then `generate_programme.py --converge ... --stage-output artifacts/programme-convergence` (`--remote-snapshot` or `--live-read`). |
| programme-status-completion.yml | push to main changing `github-mutation-authority.jsonl`; dispatch | Only workflow with `issues: write`. Hash-locked runtime. `python -m scripts.apply_reviewed_status_completion --candidate post-merge-control-candidate.json --apply`. Queued, never cancelled. |
| supply-chain.yml | dispatch only | windows-latest; `supply_chain_scan.py`; `cargo audit` on `rust/etf_kernels/Cargo.lock`. |

release-gate jobs: `classifier` (exact head; base == fresh `origin/main`; `classify_validation.py` gives tier and `package_gate_required`) -> `preflight` (tier E: `generate_programme.py --check`, `git diff --check`; other tiers add `validate_app.py --changed --tests-covered-by-release-gate`, button-contract and architecture tests, ruff, mypy, `smoke_app.py --offline`; a changed candidate without a coupled ledger append fails), `supply-chain`, `kernels` (windows, linux; Rust 1.100.0, maturin; the app fails closed without `etf_kernels`), `release-gate` (windows/linux x shards 1..8 plus `package` = 18 jobs; shards run `--skip-package --skip-smoke` with `ETF_COCKPIT_TEST_SHARD=k/8`, `ETF_COCKPIT_XDIST_MAX=4`; `package` runs `--skip-tests`), `focused-tests` (PR without package gate: `select_focused_tests.py`; `check_focused_junit.py` requires each collected test once in JUnit), `validation-summary` (always; fails when a required job failed; writes `terminal-summary.json`).

Tiers (`classify_validation.py`): E = allowlisted semantic events and generated projections (allowlists not verified); O = prose documentation and ordinary product surface; H = protected or high-risk surface, ambiguous or unknown paths (fail upward); C = certification evidence. `package_gate_required` = tier H or C, or tier E without authorised evidence reuse (`.github/issue-transitions/reuse-evidence.json` or a green run on the merged head). `.github/issue-transitions/`: `github-mutation-authority.jsonl` (append-only ledger), `post-merge-control-candidate.json`, `protected-evidence-manifest.json`, `reuse-evidence.json`. Guard manifest (schema 1.2): `allow_downgrades=false`, `allow_other_status_changes=false`, `allowed_status_transitions[{issue_id, from, to}]`; snapshot: ISSUE-0222 in_progress -> integrated.

### Programme control
- Lifecycle, phase, dependencies and edge evidence live in `issues/programme_control_state.json`, edited only through guarded append-only transactions. Rendered views (`issues/issue_registry.json`, `issues/open.md`, readiness, roadmap, `CURRENT_STATUS.json`, `PROGRESS.md`, guard manifest) are never hand-edited.
- `generate_programme.py` (`programme-generation.v1`): stages all generators, validates, publishes the set atomically; run it, then `--check` (byte-clean).
- `programme_execution.py` (`programme-execution.v1`; `--check --issue --json --lanes --pulls --live-skill`): read-only; no network, mutation, launch or merge. NOW/NEXT = dependency-ready and open (`planned`, `ready`, `in_progress`, `implemented`, `implemented_initially`, `hardening_required`); `integrated` and `closed` are finished. Order: phase, merged products awaiting lifecycle, preserved candidates, priority P0..P3, reach, depth, ID.
- Flow: fetch `origin/main` -> `--check`, `--issue <ID>` -> work on one branch -> exact-head CI -> root merges -> one reviewed lifecycle transaction (candidate + ledger append) -> `programme-status-completion` -> zero-action readback. A product merge is not lifecycle completion.
- AGENTS.md boundaries: local-first, `execution_allowed=false`; no live orders, broker or provider writes, silent upload, deploy, release or force-push; no fabricated evidence or zero-fill; point-in-time semantics; risk and data gates override models and UI; one canonical path per financial calculation; no new production dependency or weakened test without authority; root alone accepts work, merges and mutates programme state.


# Appendix — Known code facts and index gaps

## Code versus docs and internal inconsistencies
`[checked]` = re-checked in the code at the pinned commit; `[agent]` = reported by the slice agent, not re-checked. The code is the authority.
- Two constants named `ETF_ECONOMICS_MODEL_ID`: `features/etf_economics.py:23` = "etf-economics-v1"; `data/etf_economics.py:23` = "etf-economics-analysis-v2" [checked] [FEA-19, FEA-22].
- `TotalReturnEvidence.from_local_frame` always ends with a raise ("requires a trusted canonical AdjustmentResult binding"), so `load_total_return_evidence` returns None [checked] [FEA-20].
- Forecast Lab uses `minimum_calibration_samples=3`; conformal calibration uses 30 [MOD-06]. Forecast Lab `out_of_fold` is always False, with `evidence_basis=retrospective_date_grouped` [checked] [FEA-36, FEA-37].
- `configs/risk_free_proxies.json` ships `mappings: []`, so `risk_free_rate` is unavailable by default [checked] [DAT-64].
- `data/statement_normalisation.py` has no trailing-twelve-month code; TTM is built in `analysis/stock_metrics.py` [checked] [ANA-01].
- `justified_price_to_book` docstring says "same rule as stable_pb", but `stable_pb` accepts growth == ROE and the justified form rejects it [agent] [ANA-SB-09].
- `configs/storage_policy.yaml` says `storage_schema_version: 4`; `data/local_storage.py` has `STORAGE_SCHEMA_VERSION = 8` [checked] [DAT-30, DAT-31].
- `data/duckdb_store.py` is a pyarrow Parquet store; it does not import DuckDB [checked] [DAT-24].
- `isin_status == "verified"` in `instrument_identity` and `universe_store` is a format check without a check digit; the check digit exists in `data/instrument_lookup.py:isin_checksum_ok` [checked by grep] [DAT-33, DAT-52, DAT-68].
- `trust_artifacts.py` and `score_history.py` both write `data/derived/score_history.parquet`; their column sets are not reconciled [paths checked] [DAT-42, DAT-43].
- Unused configuration: `mutation_thresholds_v1.yaml` has no loader in `src` (only `tests/mutation_harness.py`) [checked]; `maximum_observation_age_days` in `fixed_income_returns_v1.yaml` is not read by `fixed_income_screener.py` [agent]; `top_n_selection_v1.yaml` and `rejection_registry.yaml` are not loaded by `analysis/decision` [agent]; the `rate_limits` and `tunnel` keys of `configs/mcp_v1.yaml` are not read by `src`, and `mcp/registry.py:RateLimiter._LIMITS` governs [agent] [IFC-03].
- `application/sec_evidence_refresh.py` docstring says the weekly job runs it; only tests call `refresh_sec_evidence`, and the weekly script passes only `sec_provider` [checked] [APP-09].
- MCP: `etf_holdings` declares the core profile but is not in `CORE_PROFILE_TOOLS` (20 tools) [checked]; `ticket_export` has a rate limit but no tool [agent] [IFC-03, IFC-04]. The MCP and handler `paper_bots_run` always returns unavailable; decisions come only from `scripts/run_daily_paper.py` [IFC-04, APP-10].
- `static_checks` `_POLICY.violation_codes` omits `ROOT_NOT_FOUND`, `UNSCANNED_TOO_LARGE` and `RESOURCE_READ_ERROR`, which the scanner emits [agent] [GOV-06].
- Optimiser returns are simple returns; `robust_risk` uses log returns [agent] [PRT-01, PRT-09]. `alerts.py` has no numeric thresholds [agent] [DAT-50].
- The data dictionary table "Application contracts" is empty [agent, not checked].

## Parts covered by a module line only (no card, or read in part)
- Core, operations and data: job_scheduler, settings_bundle, secure_update, session_log, ui_acceptance, migrations, performance, timing, workflow, bulk_cache, event_calendar; `atomic_io` journal recovery steps; fixed_income_market_data, portfolio_imports, manual_notes, finnhub, fmp, fred, ecb_fx, ecb_provider, etf_e1_fetch, holdings_registry, ishares_holdings, bond stores; document_chunks, document_embeddings, screen_store, import_export, sample_data; identity_master, hybrid_platform, local_storage, anomaly_ledger, universe_membership (in part).
- Stock and fund data: peer_cohort_store, sparebank_run_store, stock_sources, sec_edgar_bulk, sec_edgar_provider, esef_*, oam_adapters, euronext_listing, pillar3_*, sec_filing_documents, savings_bank_universe, stock_notes, stock_peer_picks; fund_documents, fund_adapters, parsed_disclosures (in part).
- Features: training_centre replay, validation and `_commit_*`; macro observation summaries; regime helpers L367-630; `etf_economics` L729-935; `etf_structure` loaders.
- Analysis and decision: Sparebank models, sector-adapter internals, peer_cohorts L878+, stock_labels, stock_text, claim.py L516-720; macro_regime_scenarios L480-711, parity_report L785+, risk-profile preset count, candles `__init__`; decision `stock._evidence_record`, adapter helpers, `run_stored_rank_validation` internals, report dict builders.
- Portfolio: benchmark_reference_contract (header and constants), benchmark_reference (VWCE policy), attribution, goals_constraints calendar helpers, forecast_aggregation helpers, risk_profiles edit and version helpers, top_n_selection persistence, `robust_risk.integrate_fixed_income_risk`, `hrp_like`, factor_risk fit internals; holdings_table, paper_bots published-group helpers, `paper_bots_report._bot_report`, reconciliation mapping store, sandbox and calendar helpers.
- Engine and governance: order_lifecycle reconcile and `mark_unknown`, static_checks scanners, migrations helpers, product_scope loaders, thesis_diary store internals, recovery v3 validator, plugins/builtins beyond L60, optimisation ledger; configs performance_budgets, storage_policy, rejection_registry.
- Application: instrument_detail_view, monthly_decision_template, analysis_depth, sparebank_*, filing and SEC import modules, api, bulk_run, remaining views and `ui_views` modules.
- Surface and configs: app pages and components; governance, CI and acquisition scripts (docstring level); script line counts are file line counts; Sparebank axes, decision_domains graph metrics, ui_acceptance controls, per-fund iShares entries; SQLite migrations v6-v7, JSONL directories, tier path lists; tests (counted only).


