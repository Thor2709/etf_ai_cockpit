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

- **Stage D3 (Real Optional AI/Quant Runtime, 13-Budget Perf & Stress, Security/Resilience & UI/E2E):** `DONE`
  - **N06 (P1 Security — CSV Formula Injection, CWE-1236):** Reproduced raw `=CMD|...` / `+SUM(...)` / `@HYPERLINK(...)` emission in `data/export_tables.py::export_table`; fixed with `_neutralize_csv_value` preserving signed numerics/percentages (red-before, 12/12 green-after including `test_u3_research_compare_ui.py`).
  - **Real Optional AI/Quant Runtime (`ai_runtime_report.md`):** Real local execution (no mocks) verified PASS on CPU + NVIDIA RTX 5070 CUDA for `Chronos-2 (shadow)`, `TimesFM-3.0`, and `Toto-2.0-4m` (`cpu_gpu_diff <= 7.63e-6`); plus real PASS for `LightGBM 4.7.0`, `skfolio 1.12.9`, `ARCH 9.0.0`, `statsmodels 0.15.0`, `FastEmbed 0.9.1 (bge-small-en-v1.5-onnx-Q)`, `Docling 2.150.0 (offline child worker)`, and `EdgarTools 6.1.0`. Missing packages honestly recorded as `BLOCKED_NOT_INSTALLED`: `mcp`, `pypdf`, `pip-audit`. Documented §8 memory conflict: TimesFM-3.0 pushes RSS to `1,865 MiB` (CPU) / `2,549 MiB` + `1,294 MiB VRAM` (GPU) vs `1,024 MiB` core budget.
  - **13-Budget Performance & Stress (`performance_samples.csv` 128 samples, `performance_report.json`):** All 13/13 budgets measured and pass on core Windows profile (`startup_cold` p50 371 ms, `first_durable_event` 0.04 ms, `screen_100/1000/10000` 0.60/0.87/2.47 ms, `app_peak_memory` 203 MiB, operational `work2` storage 3.30 GiB ≤ 10 GiB; total `work2` incl. raw/snapshots = `24.58 GiB > 10 GiB` breach honestly reported). Stress proven: Rust `rolling_mean` 5M obs = 34.9 ms, `rolling_median` 1M obs = 599 ms (87× bottleneck), `nancorr` 1000×1000 = 248->38.7 ms (1–8t), SQLite concurrency barrier 2/4/8/16/32 threads = 0 errors/deadlocks.
  - **Security & Resilience (`security_matrix.csv`, `resilience_report.md`):** 9/10 security checks PASS (SQLi, zip-slip, abs-path, CSV injection, SSRF/redirect, secret redaction, execution_allowed=False, HMAC signature tamper/wrong-key with symmetric limitation noted, loopback-only); `SEC-10` supply-chain scan reports honest `INSUFFICIENT_EVIDENCE` (F21: missing `pip-audit`, `pypdf` license metadata, detached intake signature). 5/5 fault-injection/backup-restore drills PASS (`RPO=0`, `RTO=111.9 ms`, 3-gen incremental chain protected); `DRILL-06` 24h/72h soak honestly `INSUFFICIENT_EVIDENCE`.
  - **UI / E2E / Launcher / MCP:** Real headless browser render (`scripts/render_ui_pages.py`) passed `/` and `/portfolio` with 0 console errors (`/screener` timed out; verify canonical route name); E2E/launcher/UI-smoke/parity/MCP pytest suite passed `363 passed, 1 skipped (mcp pkg), 1 xfail`.

## In Progress
- **Stage E:** Real `work2` read-only audit (F23/F24), `ISSUE-0214` paper readiness & isolated accelerated-clock ledger reconciliation, `DA-005` (`#811`) PIT rank validation & forecast challenger evaluation, and Financial RAG evaluation.

## Remaining
- Stage F (final full Windows pytest suite, ruff, mypy, programme/certification/supply-chain checks, defect register, release evidence manifest, certification report, self-review, final 5-part report).
