# QVM-R ETF-First Research: Closure Note

- **Closed date:** 2026-12-17
- **Owner decision:** Close QVM-R ETF-first as `EXPLORATORY_NO_EDGE`; push stage 2–4 branches to `origin` as backup (no PR, no merge); do not build a prospective paper-trading tracker.
- **Execution authority:** `execution_allowed=false`. Nothing is promoted; zero production files (`src/etf_cockpit/`, `configs/`) were edited.
- **Evidence tier:** Tier 2 only (reconstructed PIT closes, spliced `VWRL.AS` -> `VWCE`, EUR base, `2010–2026` previously seen).

## Final Verdict

**`EXPLORATORY_NO_EDGE`.** Across `52` pre-registered active UCITS ETF trials (`5` families) and `4` baselines (`out/trial_registry.csv`, `0 GB` Google Drive reads in stages 2–4), no active strategy beats passive `VUSA` (S&P 500 EUR) or spliced `VWCE` (All-World EUR) with statistical support:

- **Development (`<= 2019-12-31`, `STAGE3_REPORT.md`):** `0 / 34` eligible EUR active trials passed `Romano–Wolf p <= 0.10` jointly vs `VUSA` and `VWCE` (`all_common_2015_2019` `p_spa = 1.0000` vs `VUSA`, `0.4160` vs `VWCE`; `core_2014_2019` `p_spa = 1.0000` vs `VUSA`, `0.0820` vs `VWCE`). Frozen fallback transparency trial: `M01`.
- **Retrospective outer (`2020-01-02`–`2026-11-02`, `82` mo, `STAGE4_REPORT.md`):** `M01` returned `6.93%` PIT CAGR (`-7.03%/yr` vs `VUSA` `14.67%`, `-4.76%/yr` vs `VWCE` `12.11%`, max DD `-25.33%`, `p_joint_ex = 0.8480`, `p_joint_sr = 0.9785`). Holm–Bonferroni `p = 1.0000` across all `4` spotlight trials (`M01`, `M03`, `V09`, `C04`). Descriptively, `0 / 52` beat `VUSA`; only `C04` (`70% VUSA + 30% D05`) beat `VWCE` (`+0.68%/yr`, `p = 0.3155`, driven by `70% VUSA`). `V09` cut max DD to `-14.69%` (vs `-21.88%` `VUSA`) at `-4.21%/yr` lower return.
- **Stage 4b `+SIX` calendar sensitivity (`C004`):** Removed Swiss holiday drops (`B04` missingness `33.33% -> 0.00%` dev, `20.99% -> 2.44%` outer), yet `0 / 10` active `U2_MULTI` trials beat `VUSA` or `VWCE` in either period (`p_rw = 1.0000`).
- **Conclusion:** Consistent with `research/strategy-ae-20261211`, the best-supported choice for the total-return objective is the passive benchmark itself (`VUSA` / `VWCE`).

## Branch & Artifact Index (remote `Thor2709/etf_ai_cockpit`, base `origin/main` `b757956e`)

| Stage | Branch | Commit | Key Outputs |
|---|---|---|---|
| Stage 1 | `research/qvmr-stage1-20261216` | `ff1953e9` | `DATA_INTEGRITY_REPORT.md`, `PLAN.md`, `out/app_audit.md` |
| Stage 2 | `research/qvmr-stage2-20261217` | `637189ab` | `STAGE2_PLAN.md`, `PREREGISTRATION.md`, `out/trial_registry.csv` |
| Stage 3 | `research/qvmr-stage3-20261217` | `adb3e598` | `STAGE3_PLAN.md`, `STAGE3_REPORT.md`, `out/stage3_dev_*.csv`, `out/stage2_registry_changes.csv` (`C001–C003`) |
| Stage 4 | `research/qvmr-stage4-20261217` | `37fffd03` (+ this closure) | `STAGE4_PLAN.md`, `STAGE4_REPORT.md`, `out/stage4_outer_*.csv`, `out/stage4b_six_*.csv`, `C004–C005`, `CLOSURE.md` |

## Deferred Items (Out of Scope / Unmetered Internet Later)

- Full `4,102`-symbol S9 Yahoo/EODHD `splice` (deferred while on metered internet).
- Single-stock S&P 500 backtests and paid pre-2016 PIT data.
- Broader defensive asset classes absent pre-2017 in `root-ae` (physical gold ETC, long-duration EUR sovereign bonds).
- App code findings `F-1`–`F-3` (`out/app_audit.md`) and mislabeled `configs/universe_store.json` entries (`PREREGISTRATION.md` §2).
- `U3_FACTOR` LSE `*.L` ETFs (`~12%–15%` missing weekday rows; `1.15 * L` staleness cap left unchanged).
