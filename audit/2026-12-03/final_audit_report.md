# ETF AI Cockpit audit and hardening dossier

## 5 December 2026 results

The remediation branch contains Wave 1 through Wave 4 and the deterministic S1-04 check. Main remains `47b99b32`. The local candidate is `5de1f725a2416cb5f3084f3cce8d087a726a949c`. The local unsigned Windows gate passed; the full suite recorded 11,319 collected, 11,256 passed, 0 failed, 0 errors, 61 skipped and 2 xfailed. The stable release and paper launch remain blocked.

| Work | Verified change or disposition |
| --- | --- |
| Wave 1, `d09ea695` | N07-N10 cover bounded refresh I/O, price units and corporate actions. N07 still needs a production-scale check. |
| Wave 2, `b85f0e56` and `5de1f725` | N11-N19 cover point-in-time liquidity and valuation, fiscal evidence, fixed-income freshness, Sparebank inputs and ordinary-fund cohort fallback. Yahoo values and labels normalize together, and ambiguous older Yahoo labels withhold valuation. |
| Wave 3, `efb79c28` | N20-N22 reject invalid training prices, mixed-instrument cash inputs and unsupported allocation totals. Existing drawdown, one-session-per-date, score provenance, historical cache-miss and conflicting-fill controls passed their targeted checks. |
| Wave 4, `3a80f027` | N23 withholds statistics for incomplete valuation series. Existing forecast-unit and capital-allocation regressions passed. The UI rendered all 43 routes across the sweep and fresh retries. |
| S1-04, `999a3f32` | N24 verifies both sides of the inclusive timestamp boundary. |

The register contains 54 records. The crosswalk retains 1,514 historical handles and the source inventory contains 4,739 paths. The 25-case offline retrieval repeat matched the original artifact byte for byte. It supported 14/15 answerable examples, abstained on 3/5 unanswerable examples, and quarantined 5/5 adversarial documents in the audit evaluator. The 0.62 threshold is part of that evaluator. The app retrieval path returns source hits and supplies no equivalent answerability verdict. Hybrid retrieval stays disabled.

Historical case coverage still needs a case-by-case disposition for the conditional probability-of-default horizon, ETF partial-hedge assumptions, the named Sparebank cases without specific current regressions, and the Stellantis industrial versus captive-finance debt caveat. Code evidence and an empirical outcome are reported at their measured scope. This run used isolated test, render and package roots. The real work2 store was not modified.

## 3 December historical checkpoint

- **Repository:** `Thor2709/etf_ai_cockpit`
- **Baseline:** `47b99b321d8e4369aabc6b2bef082ccfa6dff090` (PR #1206, tree `6470b0399c3e5b508c429063d86797f8062696b9`)
- **Candidate Code Head:** `38a7d9c1855f095a96290c71c71a052cf91b8fb7` (tree `c5c77653949da8bc7f1669c4c64bd960398a93db`) on branch `audit/2026-12-03-hardening`
- **Safety Invariants:** `execution_allowed=false`, `controls.paper.enabled=false`, `rank_authority=false`, `promotion_applied=false`
- **Root Checkout & Real Data Integrity:** Root repository untouched at `47b99b32`; `C:\dev\queues\DATA\work2` (`24.58 GiB`) inspected strictly read-only (`0` writes).

## 1. Baseline, Current State, and Full Inventory

- **Tracked Inventory (`source_review_inventory.csv`):** `4,737` tracked files (`613` `src/*.py`, `834` `tests/*.py`, `101` `scripts/*.py`, `6` Rust `*.rs`, `5` GitHub workflows, `63` configs, `2,402` docs, `7` governance files, `2` packaging files, `694` assets/fixtures/other).
- **Prior Archive Reconciled (`baseline.json`):** `etf_cockpit_audit_evidence.zip` (`SHA256 11a2bb2e...`) contained `22,477` platform-overlapping JUnit rows (`11,239` unique test identities). Baseline `test_independent_audit.py` reproduced `9/11` failures (`terminal_ruin` CAGR `+9.48e9`, BL permutation `[0.04, 0.185]`, non-daily annualisation `0.3433`, etc.).
- **Host & Lock Environment (`environment.json`):** Windows 11 AMD64, 20 logical cores, `NVIDIA GeForce RTX 5070 Laptop GPU` (`7.93 GiB VRAM`, `torch 2.12.1+cu130`), Rust/Cargo `1.100.0`, Python `3.13.14` (differs from CI pinned `3.12.10`; missing `pip-audit`, `pypdf`, `mcp`).
- **Requirements Traceability (`requirements_traceability.csv`):** `500` total rows (`235` canonical records including `166/166` June–July spec IDs + `69` post-July additions; `55` acceptance rows `T-01..T-55`; `210` November features from `DECISIONS_210.csv` with `0` broken target paths).

## 2. Defect Register and Fixes (`defect_register.csv`: 37 Total Tickets)

### Seeded Defects Repaired & Verified (`18` Code/Evidence Fixes)
- **`F01`–`F14`** (`cea9d538`, `2fe700ed`, `38a7d9c1`): Terminal/intermediate ruin handling without positive-filter erasure (`backtest/metrics.py`, `backtest/engine.py`), frequency-aware annualisation (`52/12/4/1` & `None` for irregular spacing) preserving the frozen 87-column persisted schema, Black-Litterman symmetric/PSD/column-alignment/weight-sum/solve validation (`portfolio/expected_returns.py`), non-positive/non-finite/overflow/negative-horizon/duplicate-index return guards (`features/returns.py`, `features/momentum.py`), fail-closed risk & signal gates (`portfolio/risk.py`, `signals/gates.py`), NFKC + ISO country/sector canonicalisation (`analysis/stock_labels.py`), IEEE-754 overflow protection via `math.fsum` (`features/liquidity.py`, `portfolio/holdings.py`), total partial-fill sessions & explicit currency requirement (`portfolio/costs.py`), and Rust `+inf` finiteness guards rebuilt with `cargo build --release --locked` (`rust/etf_kernels/src/momentum.rs`, `returns.rs`, `rank_validation.py`).
- **`F15`, `F18`, `F19`, `F30`** (`d3762026`, `38a7d9c1`): Eliminated zero-sample performance pass (`core/performance.py`, `scripts/check_performance_budgets.py --require-complete`), fixed look-through retraction vs ROIC carry-forward and removed `xfail` on `test_a10_f2` (`analysis/look_through.py`), added same-entity exclusion & deterministic tie-breaking and removed `xfail` on `test_a10_f6` (`analysis/peer_cohorts.py`), and wired `configs/legal_terms_registry.yaml` (`professional_review_required: true`) into `governance/release_certification.py` without violating ADR-0002 layering.
- **`F17`, `F29`** (`already_fixed_verified`): Confirmed intentional size-aware live cost gate vs explicit `reference_order_value_eur` PIT path without weakening gate; confirmed safe default flags (`macro_provider: none`, `chronos2.enabled: false`, `lightgbm.enabled: false`, `controls.paper.enabled: false`, `execution_allowed: false`).

### Newly Discovered Live Defects Beyond F01–F30 (`7` Total: `6` Fixed, `1` Open Operational)
- **`N01`** (`C.C2.S21.N002`/`C.C5.S04.N001`, P1, `fixed_regression_verified`): `features/regime.py::_candidate_pct_above_sma200` deduplicated by instrument ID using latest valid `(observation, known_at)` vintage; excludes same-stamp signal conflicts.
- **`N02`** (`E.C5.S23.N001`, P1, `fixed_regression_verified`): `application/ui_views/portfolio.py` + `app/pages/portfolio.py` prevent deposits, cash, P&L, and drawdown series from being labelled as investment return; rejects non-positive index/price series.
- **`N03`** (`C.C5.S23.N001`, P1, `fixed_regression_verified`): `analysis/decision/rank_validation.py::_t_stat` applies Newey-West (1987) Bartlett-kernel HAC variance on overlapping decision dates (`9.40 -> 2.75 < 3.0`), preserving exact classical IID on non-overlapping dates.
- **`N04`** (`A.C2.S09.N001`, P1, `fixed_regression_verified`): `data/fx_data.py::_parse_currency_pairs` rejects minor-unit currencies (`GBp`, `GBX`, `ILA`, `ZAc`) before `.str.upper()` preventing silent 100x FX errors.
- **`N05`** (P2, `fixed_regression_verified`): Unified `portfolio/valuation.py::_xirr` and `portfolio/attribution.py::_xirr` onto one canonical ACT/365F (`365.0`) overflow-safe solver rejecting multi-root ambiguity while solving unique grid roots.
- **`N06`** (P1 Security, CWE-1236, `fixed_regression_verified`): `data/export_tables.py::export_table` neutralizes spreadsheet formula injection (`=`, `+`, `@`, `-expr`, leading tabs/newlines) while preserving signed numeric values and percentages.
- **`N07`** (P1 Operational, `reproduced` open): Real `work2` nightly log `Daily-20261201-2230.log` crashed `exit=1` with `MemoryError: Unable to allocate 1.29 GiB for shape (8, 21671563) float64`, blocking `ISSUE-0214` 2-clean-shadow-nights readiness.

### External/Operational/Scientific Tickets Honestly Classified (`F16`, `F20`–`F28`)
- `F16`, `F20`, `F21`, `F22`, `F23`, `F24`, `F25`, `F27`, `F28`: `blocked` pending owner actions, Linux CI, missing packages (`mcp`, `pypdf`, `pip-audit`), `work2` migration, legal review, release signing, or missing original Drive archives.
- `F26` (`DA-005`): Scientific `NO_INCREMENTAL_VALUE / INCONCLUSIVE` (`not_reproduced` as a software defect).

## 3. Independent Verification, Oracle, Performance, Security & AI Evidence

- **Full Windows Two-Phase Pytest Suite (`test_inventory.csv` on `38a7d9c1`):** **`11,298` collected -> `11,279` passed, `0` failed, `0` errors, `17` skipped, `2` xfailed** (`619.46s` total wall clock; `junit-parallel.xml` + `junit-serial.xml` SHA-256 recorded in `release_evidence_manifest.json`).
- **Named Critical Mutations (`tests/test_audit_20261203_mutations.py`):** **`10/10` (100%) killed**.
- **Property & Rust FFI Differential Suite (`tests/test_audit_20261203_property_ffi.py`):** `470` randomized Hypothesis examples + Unicode/signed-zero/non-finite CSV + bounds checks -> **`5/5` PASS**.
- **Primary-Source Financial Oracle (`financial_reconciliation.csv`):** **`178/179` PASS** (`36` real companies including `32` `work2/raw/sec_edgar` 10-K JSONs + `STLAM.MI` + `3` negative-earnings issuers; `18` real ETFs; `12` analytical bonds; `22` FX/XIRR/corp-action/backtest events); `1` Stellantis captive-finance debt schema caveat (`DIVERGENCE_DETECTED`).
- **Real Optional AI/Quant Runtime (`ai_runtime_report.md`) & RAG (`rag_evaluation.csv`):** `10` installed stacks executed locally without mocks on CPU + RTX 5070 CUDA (`Chronos-2`, `TimesFM-3.0`, `Toto-2.0-4m` `diff <= 7.63e-6`, `LightGBM`, `skfolio`, `ARCH`, `statsmodels`, `FastEmbed`, `Docling`, `EdgarTools`). Offline RAG 25-query eval: Supported `14/15` (`93.3%`), Injection `5/5` (`100%`), Abstention `3/5` (`60%` — threshold calibration gap).
- **Performance & Stress (`performance_samples.csv`, `performance_report.json`):** `13/13` core Windows budgets measured & `PASS` (`128` samples, peak core RSS `203 MiB`, operational `work2` `3.30 GiB`); total `work2` (`24.58 GiB`) exceeds `10 GiB` budget; Rust `rolling_median` 1M = `599 ms` (`87x` slower than mean); SQLite WAL 2–32 threads `0` errors.
- **Security & Resilience (`security_matrix.csv`, `resilience_report.md`):** `9/10` security checks `PASS`, `SEC-10` `INSUFFICIENT_EVIDENCE` (missing `pip-audit`/`pypdf`/detached signature); `5/5` recovery drills `PASS` (`RPO=0`, `RTO=111.9 ms`); `DRILL-06` 24h/72h soak `INSUFFICIENT_EVIDENCE`.
- **Real `work2` Paper & `DA-005` (`paper_readiness.json`, `paper_ledger_reconciliation.csv`, `pit_leakage_report.md`, `rank_validation_report.md`):** `59/59` isolated paper ledger events reconciled `< 2.2e-11` EUR; `ISSUE-0214` `BLOCKED` (`1 < 2` clean shadow nights due to `N07` OOM, `98.59% < 99%` freshness, `56.95% < 90%` family completeness); `DA-005` 251-date replay Rank IC `-0.01505`, HAC `t = -1.005` (`INCONCLUSIVE`).

## 4. Historical Claim & 210-Feature Reconciliation (`bughunt_crosswalk.csv`, `requirements_traceability.csv`)

- **`#995` Bughunt Crosswalk (`1,514` handles = `459` baseline + `1,055` intake):** All `12` Google Docs exported and `#927–#997` (`71` issues) + `6` PRs fetched. Of `244` unresolved intake handles, **`179`** recovered with concrete finding detail from lane cursors, **`33`** located as summary-only runs, and **`32`** confirmed absent from accessible Drive documents. `4` live defects from `#995` reproduced and fixed (`N01–N04`); `234/234` native regression tests for candidate fixes pass.
- **Original Spec & November 210 Features (`500` total rows):** `166/166` June–July spec issues present in canonical registry (`+69` post-July = `235`); all `210` November features mapped (`94` RETAIN, `49` UPGRADE, `30` NEW, `18` REJECT, `8` DEFER, `6` NO_VIABLE_CANDIDATE, `5` REQUIRES_DATA; `0` broken target paths).

## 5. Self-Review, Complexity Audit, Rollback & Resume Commands

- **Self-Review Findings Resolved Before Final Run (`38a7d9c1`):**
  1. Removed ADR-0002 layering violation (`governance/release_certification.py -> data/legal_terms.py`) via direct YAML read.
  2. Removed `4` unrequested extra keys from `backtest/metrics.py::performance_metrics()` to preserve the frozen 87-column `backtest_results.csv` schema (fixed all `4` golden parity failures without touching any fixture).
  3. Fixed `_xirr` grid-root boundary double-counting (`portfolio/valuation.py`), removed dead constant `_FORMULA_PREFIXES` (`data/export_tables.py`), and eliminated duplicated loop in `features/regime.py`.
- **Independent Reviewer Limitation:** Second-agent review unavailable due to `No subagents (owner 2026-11-30)`.
- **Rollback Path:** All changes reside solely on isolated local branch `audit/2026-12-03-hardening` above unchanged baseline `47b99b321d8e4369aabc6b2bef082ccfa6dff090`; revert cleanly via `git checkout main` or `git worktree remove`.
- **Exact Next Commands (Pending Owner Go Signal):**
  1. Push branch & open PR for pinned `Python 3.12.10` Linux + Windows CI: `git -C .worktrees/audit-2026-12-03 push -u origin audit/2026-12-03-hardening`
  2. Sync `ISSUE-0214` via reviewed mutation workflow after owner approval (`F20`).
  3. Refactor nightly price refresh to chunked/columnar execution to clear `N07` OOM and capture 2 consecutive clean shadow nights before enabling `ISSUE-0214` paper trading.
