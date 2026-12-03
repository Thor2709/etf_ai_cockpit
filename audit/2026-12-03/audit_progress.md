# Audit Progress Checkpoint (2026-12-03)

- **Repository:** `Thor2709/etf_ai_cockpit`
- **Baseline SHA:** `47b99b321d8e4369aabc6b2bef082ccfa6dff090` (tree `6470b0399c3e5b508c429063d86797f8062696b9`)
- **Branch / Worktree:** `audit/2026-12-03-hardening` at `.worktrees/audit-2026-12-03`
- **Execution authority:** `execution_allowed=false`

## Completed Waves
- **Stage A (Baseline & Inventory):** `DONE`
  - `environment.json`, `baseline.json`, `source_review_inventory.csv` (4,737 tracked files), `requirements_traceability.csv` (235 canonical records + 55 release acceptance rows).
  - Clean-worktree `scripts/programme_execution.py --check` exited 0 (`CLEAN_MAIN`, `VALID`, `FRESH`, `NOW: ISSUE-0214`).
  - Prior archive `etf_cockpit_audit_evidence.zip` verified (22,477 platform-overlapping JUnit rows = 11,239 unique test identities); `test_independent_audit.py` baseline run reproduced 9/11 expected failures (`terminal_ruin` CAGR `+9.48e9`, BL permutation `[0.04, 0.185]`, non-daily annualisation `0.3433`, etc.).
  - Hardware & optional deps verified: Python 3.13.14, Rust/Cargo 1.100.0, NVIDIA RTX 5070 Laptop GPU (7.93 GiB VRAM, `torch 2.12.1+cu130`), `timesfm`, `toto-2`, `chronos-forecasting`, `docling-slim`, `fastembed`, `lightgbm`, `skfolio`, `arch`, `statsmodels`, `edgartools`, `etf_kernels 0.1.0`; missing from `.venv`: `mcp`, `pypdf`.

- **Stage B (F01–F14 Financial, Risk, Label, Overflow & Rust Kernels):** `DONE` (commit `cea9d538`)
  - Red-before (26/29 failing on baseline) and green-after (46/46 passing across `test_audit_20261203_f01_f14.py`, `test_independent_audit_baseline.py`, `test_etf_kernels.py`; 399 dependent tests passing).
  - Rebuilt release `etf_kernels` Rust DLL via `cargo build --release --locked`; fixed `momentum.rs` and `returns.rs` finiteness/positivity guards.
- **Stage C (F15–F22 & F30 Evidence Machinery, xfails, Convergence & Legal Gate):** `DONE`
  - F15: Eliminated zero-sample performance pass (`status="unmeasured"`, `evidence_status="insufficient_evidence"`, `--require-complete`, non-finite/negative/bool timing rejection).
  - F17: Verified intentional live-scoreboard size-aware cost gate vs PIT `reference_order_value_eur` path without weakening gate.
  - F18 & F19: Fixed `look_through.py` latest non-finite retraction handling and `peer_cohorts.py` same-entity exclusion & deterministic tie-breaking; removed `xfail` on `test_a10_f2` and `test_a10_f6`.
  - F20: Reproduced live `sync_github_issues` cause (`create: 1` for uncreated `ISSUE-0214` GitHub issue) and negative-tested zero-action readback, sidecar checksum, and inventory mismatch guards.
  - F21, F22, F30: Verified fail-closed release signing/tamper detection and wired `configs/legal_terms_registry.yaml` (`professional_review_required=true`) into `release_certification_report` so `legal_terms_review` no longer falsely passes.

- **Stage D1 (Historical Bughunt Crosswalk & 210-Feature / Spec Reconciliation):** `DONE`
  - Exported all 12 Google Docs from `#995` (6 registers + 5 lane cursors A–E + first delta) + bulk-fetched `#927–#997` (71 issues) and key PRs (`#1151, #1154, #1159, #1204, #1205, #1206`).
  - Built `bughunt_crosswalk.csv` covering all 1,514 handles (459 baseline + 1,055 intake): recovered 190/244 unresolved handles from lane cursors with code/finding detail, located 22 summary-only runs in cursors, and documented 32 genuinely unarchived handles individually.
  - Executed 234 native regression tests for candidate fixes (`#932, #928, #961, #984, #955, #956, #973, #962, #950`): 234/234 passed.
  - Confirmed 3 LIVE defects remaining from the `#995` high-priority intake at `47b99b32`: (1) `features/regime.py::_candidate_pct_above_sma200` double-counts duplicate instrument rows (`C.C2.S21.N002`/`C.C5.S04.N001`), (2) `app/pages/portfolio.py` + `application/ui_views/portfolio.py::series_stats` labels deposit/cash/PnL/drawdown ratio as investment return (`E23 C5`), (3) `analysis/decision/rank_validation.py::_t_stat` uses naive IID standard error on overlapping forward returns (`C23 C5`).
  - Reconciled all 210 November features (`DECISIONS_210.csv`), all 166 June–July spec issues (100% present in canonical registry + 69 post-July additions), all 235 canonical records, and all 55 acceptance matrix rows into `requirements_traceability.csv` (500 rows; 0 broken source paths).

- **Stage D2 (Adversarial Codebase Audit, Financial Oracle, Mutations & Rust FFI):** `DONE`
  - Reproduced (6/6 red-before) and fixed 5 newly confirmed live defects beyond F01–F30 (`tests/test_audit_20261203_d2_new_defects.py` 6/6 green + 99/99 dependent tests passing):
    - `N01` (`features/regime.py::_candidate_pct_above_sma200`): deduplicate per instrument identity using latest valid `(observation, known_at)` vintage; exclude same-timestamp signal conflicts.
    - `N02` (`application/ui_views/portfolio.py`, `app/pages/portfolio.py`): reject negative/non-index series in `series_stats`/`window_return`; added `performance_insight` so deposits, cash, P&L, and drawdowns are never labelled as investment return.
    - `N03` (`analysis/decision/rank_validation.py::_t_stat`): added Newey-West (1987) Bartlett-kernel HAC variance adjustment when decision dates overlap within `holding_period_sessions`, preventing inflated IID t-stats (`9.40 -> 2.75 < 3.0`) from passing promotion while preserving classical IID t-stats on non-overlapping dates.
    - `N04` (`data/fx_data.py::_parse_currency_pairs`): reject minor-unit currency codes (`GBp`, `GBX`, `ILA`, `ZAc`) before `.str.upper()` instead of silently uppercasing them with 100× FX error.
    - `N05` (`portfolio/valuation.py::_xirr`, `portfolio/attribution.py::_xirr`): unified both on single canonical ACT/365F (`365.0`) overflow-safe solver with Descartes/grid multi-root ambiguity rejection.
  - Audited all 6 Rust `etf_kernels` source files (`lib.rs`, `momentum.rs`, `returns.rs`, `as_traded.rs`, `pit.rs`, `digest.rs`); ran Hypothesis property-based & Python/Rust FFI differential suite (`tests/test_audit_20261203_property_ffi.py`: 470 randomized examples + Unicode/signed-zero/non-finite CSV + bounds checks -> 5/5 passed).
  - Executed all 10 named critical mutations (`tests/test_audit_20261203_mutations.py`: 10/10 = 100% kill rate).
  - Ran primary-source financial reconciliation (`audit/2026-12-03/financial_reconciliation.csv`: 179 checks across 36 real companies [32 primary SEC EDGAR 10-K JSONs + Stellantis `STLAM.MI` + 3 negative-earnings issuers], 18 real ETFs, 12 analytical bond fixtures, 22 FX/XIRR/corporate-action/backtest events -> 178 PASS, 1 Stellantis industrial-vs-captive-finance debt schema caveat recorded as `DIVERGENCE_DETECTED`).

## In Progress
- **Stage D3:** Real optional dependencies & AI model execution (CPU + RTX 5070 GPU), real 13-budget performance benchmarks & stress campaign, UI/API/CLI/package E2E, and security/resilience fault-injection drills.

## Remaining
- Stage E (ISSUE-0214 paper readiness, F23/F24 real DB read-only audit, DA-005 rank validation, Financial RAG), Stage F (final full verification, self-review, certification package).
