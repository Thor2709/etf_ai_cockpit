# QVM-R Research: Stage 3 Plan (ETF Development Backtests & Inference, `<= 2019-12-31`)

- **Branch:** `research/qvmr-stage3-20261217` (from `research/qvmr-stage2-20261217` `637189ab`; Stage 1 pushed at `ff1953e9`; base `origin/main` `b757956e`)
- **Worktree:** `C:\dev\research\qvmr`
- **Owner OK:** 2026-12-17 (accepted 5-line Stage 3 proposal; no push requested for Stage 2)
- **Execution authority:** `execution_allowed=false` (research only; no live orders, no production code edits)
- **Network budget:** `0 GB` (local read-only `C:\dev\research\root-ae` only; zero Google Drive reads)
- **Pre-registration lock:** `PREREGISTRATION.md` and `out/trial_registry.csv` (`56` rows) are **immutable**. Any unavoidable clarification discovered during implementation is appended to `out/stage2_registry_changes.csv`.
- **Outer-window lock:** Stage 3 evaluates **development windows only**, strictly enforcing `exit_date <= 2019-12-31` so zero `2020–2026` prices enter Stage 3 returns or selection.

## 0. Status

| Step | What | State | Output (under `research/qvmr/`) |
|---|---|---|---|
| S3.0 | Branch, inspect prior `bootcal` Rust inference | done | `research/qvmr-stage3-20261217` |
| S3.1 | Rust inference module (CBB12, NW, Sharpe diff, RW, SPA, DSR, PBO, P95 UCB) | done | `hugin_audit/src/etf_infer.rs` |
| S3.2 | Rust ETF backtest engine + synthetic 3-asset & `B01`/`B02` parity checks | done | `hugin_audit/src/etf_backtest.rs` |
| S3.3 | Run all `56` trials on dev (`exit <= 2019-12-31`), verify parity & missing windows | done | `out/stage3_dev_results.csv`, `out/stage3_dev_inference.csv`, `out/stage3_dev_cohorts.csv`, `out/stage3_dev_monthly.csv` |
| S3.4 | Apply frozen Stage 3 selection rule, write `STAGE3_REPORT.md` | done | `STAGE3_REPORT.md` |
| S3.5 | Self-review, run tests once, commit locally, stop at Stage 3 gate | done | local commit (no push) |

## 1. Key Conventions (from `PREREGISTRATION.md`)

- **Rebalance:** last common trading session of each calendar month (`VUSA` ∩ `VWCE_SPLICED` ∩ `XEON.DE` from `2013-06-05`; `VUSA` ∩ `XEON.DE` for `2012-05-22`–`2013-06-04`; `IWDA.L` ∩ `XEON.DE` before `2012-05-22` — see `C001` in `out/stage2_registry_changes.csv`). Execution on `t + 1` common session.
- **No forward-fill on prices; FX gap cap 5 business days:** missing signal or execution close fails the window closed. `USD/EUR` carries backward at most 5 Mon–Fri days; gaps `> 5` bdays fail closed.
- **Costs:** primary `pit_execution_costs_v1.parquet` (`known_at <= t`, half round-trip per traded side); `2×` stress; flat `10/20/40 bps` round-trip sensitivity; ECB ACT/360 cash sensitivity (`0` cost on cash leg).
- **Inference:** ports `bootcal` (`strat-ae/research/strategy_ae/bootcal/src/main.rs`) Bartlett NW + Götze–Künsch studentised CBB12 (`B=1999`), Romano–Wolf step-down, Hansen SPA, and 6-month CBB P95/ES95 UCB; adds paired CBB12 Sharpe-difference test, Bailey–López de Prado DSR, and CSCV PBO (`S=8`, purge `1` month).
- **Zero new dependencies:** offline `cargo build --release --offline` with existing `Cargo.toml`.

## 2. Log

- 2026-12-17: Created `research/qvmr-stage3-20261217` from `637189ab`. Read `bootcal/src/main.rs` (zero-dependency calibrated CBB12/RW/SPA/tail implementation).
- 2026-12-17: Completed S3.1–S3.5. First run (`24.6 s`, `C:` `86.03 -> 86.02 GB`) flagged `cbb_mean` `lcb95` overflow (`-1.379e+143`) on degenerate/short series and missing `XEON.DE` XETRA intersection (`6/52` in cohorts). Added 2 failing unit tests first, fixed both (`C001–C002`), logged unstudentised CBB12 Sharpe-diff (`C003`) in `out/stage2_registry_changes.csv`. `cargo test --release --offline`: `23 passed; 0 failed` (0 warnings). Rerun (`25.6 s`, `C:` `85.70 -> 85.57 GB`, `0 GB` Drive reads): `parity B01 = 3.55e-15`, `B02 = 4.44e-16`; `max(exit_date) = 2019-12-02`; `34/34` EUR active trials at `0.00%` missing; `all_common_2015_2019` (`49` mo, `n=34`) `p_spa = 1.00000` vs `VUSA` / `0.41600` vs `VWCE`; `core_2014_2019` (`65` mo, `n=34`) `p_spa = 1.00000` vs `VUSA` / `0.08200` vs `VWCE`. Verdict: `EXPLORATORY_NO_EDGE`; frozen single transparency candidate: `M01`.
