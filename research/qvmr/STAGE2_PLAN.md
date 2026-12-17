# QVM-R Research: Stage 2 Plan (ETF-First Data Audit & Pre-Registration)

- **Branch:** `research/qvmr-stage2-20261217` (from `research/qvmr-stage1-20261216` `ff1953e9`, pushed as backup; base `origin/main` `b757956e`)
- **Worktree:** `C:\dev\research\qvmr`
- **Owner OK:** 2026-12-17 (accepted ETF-first Stage 1 gate choices and 5-line Stage 2 proposal)
- **Execution authority:** `execution_allowed=false` (no live orders, no production code edits, no strategy returns computed in Stage 2)
- **Network budget:** `0 GB` (local read-only `C:\dev\research\root-ae` and `universe_store.json` only; zero Google Drive archive reads)

## 0. Status

| Step | What | State | Output (under `research/qvmr/`) |
|---|---|---|---|
| S2.0 | Branch, read schemas & prior `strategy-ae` baseline | done | `research/qvmr-stage2-20261217` |
| S2.1 | Rust ETF inventory & reference alignment tool (`etf-audit`) | done | `hugin_audit/src/etf_audit.rs` |
| S2.2 | Run `etf-audit` and inspect ETF universe, FX, `VWRL.AS`→`VWCE`, ECB cash | done | `out/etf_universe_inventory.csv`, `out/etf_fx_inventory.csv`, `out/etf_reference_checks.csv` |
| S2.3 | Freeze ETF-first pre-registration & trial registry (`<= 60` trials) | done | `PREREGISTRATION.md`, `out/trial_registry.csv` |
| S2.4 | Self-review, run tests once, commit locally, stop at Stage 2 gate | done | local commit (no push) |

## 1. Stage 1 Gate Decisions Recorded (2026-12-17)

1. **Path:** ETF-first. Single-stock S&P 500 research and paid pre-2016 membership/delisting data are deferred.
2. **App findings `F-1`–`F-3`:** Deferred (no financial-behavior PRs; none blocks a fixed-universe ETF study).
3. **Deferred checks:**
   - `eu_sample` unrecorded-adjustment diagnostic: skipped (Europe broad is D / NO-GO without membership or `MI`).
   - SEC EDGAR filing-date check (`work2`): skipped (not running fundamental US stock strategies).
   - Full `4,102`-symbol S9 `splice`: queued for unmetered internet.
4. **Branch backup:** `research/qvmr-stage1-20261216` (`ff1953e9`) pushed to `origin` (`Thor2709/etf_ai_cockpit.git`); no PR, no merge.

## 2. Scope and Constraints

- **In:** Audit the local `root-ae` ETF price/cost/FX coverage, the `VWRL.AS`→`VWCE` benchmark splice (`2019-07-29`), and ECB EONIA+€STR overnight rates (`2019-10-01` split). Write `PREREGISTRATION.md` and `out/trial_registry.csv` (`<= 60` frozen trials) before computing any strategy return.
- **Out:** Strategy backtests / return computations (Stage 3), single-stock strategies, app code changes (`src/etf_cockpit/`), Google Drive reads, downloads, pushes/PRs/merges.
- **Contamination disclosure:** `strategy-ae` (`research/strategy-ae-20261211`) and earlier `R214`/`S-01` work already examined `2010–2026` (S&P 500 stocks, `VUSA.AS`, `VWCE`). No historical window in `2010–2026` is an untouched holdout; all Stage 3/4 backtests are Tier 2 (reconstructed PIT, seen history) and require prospective paper trading for confirmatory evaluation.
- **Language:** Rust only for all new code (`hugin_audit`, offline build). No subagents. No imputed or zero-filled values.
- **Note on QVM-R spec §7:** The verbatim spec text pasted in the earlier session is not stored in this workspace; `PREREGISTRATION.md` applies the recorded `<= 60`-trial cap, dual EUR benchmarks (`VUSA.AS` and `VWRL.AS`→`VWCE`), EONIA+€STR cash, `pit_execution_costs_v1`, and frozen trial registry.

## 3. Inputs (read-only)

- `C:\dev\research\root-ae\data\validated\prices\prices_daily.parquet` (`21,694,459` rows, `TIMESTAMP(NANOS)`)
- `C:\dev\research\root-ae\data\clean\fx.parquet` (`109,966` rows)
- `C:\dev\research\root-ae\data\reference\ecb_overnight_rates.parquet` (`7,142` rows) & `ecb_cash_returns.csv`
- `C:\dev\research\root-ae\data\reference\vwce_proxy_vwrl_as.parquet` (`1,569` rows)
- `C:\dev\research\root-ae\data\reference\pit_execution_costs_v1.parquet` (`775,467` rows)
- `C:\Users\thor2\Desktop\Trading App\etf_ai_cockpit\configs\universe_store.json` (read-only instrument master metadata)

## 4. Log

- 2026-12-17: Created branch `research/qvmr-stage2-20261217` from `ff1953e9`; inspected all 5 `root-ae` parquet schemas via `hugin_audit file-schema` (`0.1 s`, `0 GB` Drive read); reviewed `strategy-ae` `REPORT.md`, `PREREGISTRATION.md`, `benchmark_reference.py::vwce_benchmark_series`, and `ecb_cash.py`.
- 2026-12-17: Built and ran `hugin_audit etf-audit` (`69.3 s`, `0.00 GB` Drive read). Found `4,122` distinct IDs in `prices_daily.parquet`: `61` ETFs in `universe_store.json` + `111` additional EODHD-typed ETFs among `1,324` unlisted IDs (`172` ETFs audited; including `XEON.DE`, `IWDA.L`, `EIMI.L`, `IWMO.L`, `IWQU.L`, `IWVL.L`, `XDEW.L`, `ITPS.SW`, `CSEMAS.SW`). Verified `VWRL.AS`→`VWCE` splice (`2019-07-29`, factor `1.03379329`, `3,441` spliced rows, `max_gap=6`), `VUSA` (`3,719` rows from `2012-05-22`, `3,439` overlap with spliced `VWCE`), and ECB EONIA+€STR (`7,142` rows to `2026-11-23`, `0` gaps > 5 d; `11` spliced `VWCE` sessions after `ecb_last`). Quarantined corrupted/colliding IDs (`SC0J.DE`, `H4ZT`, `ROGS`, `SPCX`, `XMLA.L`, stale `2026-10-23` listings, duplicates). Wrote `PREREGISTRATION.md` and `out/trial_registry.csv` (`56` rows: `52` active trials + `4` baselines, zero strategy returns computed). Stage 2 complete; stopped at Stage 2 gate.
