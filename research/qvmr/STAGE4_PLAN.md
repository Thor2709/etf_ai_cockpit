# QVM-R Research: Stage 4 Plan (Retrospective Outer Evaluation, `2020-01-01`–`2026-11-23`)

- **Branch:** `research/qvmr-stage4-20261217` (from `research/qvmr-stage3-20261217` `adb3e598`; Stage 2 at `637189ab`, Stage 1 pushed at `ff1953e9`; base `origin/main` `b757956e`)
- **Worktree:** `C:\dev\research\qvmr`
- **Owner OK:** 2026-12-17 (approved 5-line Stage 4 proposal and delegated inclusion decisions; no push signal given)
- **Execution authority:** `execution_allowed=false` (research only; no promotion, champion, or live orders)
- **Evidence tier & contamination:** **Tier 2**, strictly **retrospective / already seen** (`PREREGISTRATION.md` §1). Only prospective paper trading is confirmatory.
- **Network budget:** `0 GB` (local read-only `C:\dev\research\root-ae` only; zero Google Drive reads)
- **Pre-registration lock:** `PREREGISTRATION.md`, `out/trial_registry.csv`, and all `out/stage3_dev_*.csv` files stay untouched. Stage 4 boundary and sensitivity disclosures are appended to `out/stage2_registry_changes.csv` (`C004–C005`).

## 0. Status

| Step | What | State | Output (under `research/qvmr/`) |
|---|---|---|---|
| S4.0 | Research inclusion & calendar choices (before viewing 2020+ returns) | done | Section 1 below |
| S4.1 | Branch, `STAGE4_PLAN.md`, append `C004–C005` to change log | done | `research/qvmr-stage4-20261217`, `out/stage2_registry_changes.csv` |
| S4.2 | Enable `--include-outer` and `--six-calendar` in `etf_backtest.rs` + tests | done | `hugin_audit/src/{main.rs,etf_backtest.rs}` |
| S4.3 | Run Stage 4a (`XETRA/Euronext`, outer) and Stage 4b (`+SIX`, dev & outer) | done | `out/stage4_outer_*.csv`, `out/stage4b_six_*.csv` |
| S4.4 | Apply 3-tier hierarchy + Holm on 4 spotlight trials; write `STAGE4_REPORT.md` | done | `STAGE4_REPORT.md` |
| S4.5 | Self-review, run tests once, commit locally (no push), stop at gate | done | local commit on `research/qvmr-stage4-20261217` |

## 1. Inclusion Decisions (Frozen Before Viewing 2020–2026 Returns)

1. **Trial reporting hierarchy (Stage 4a, `XETRA/Euronext` calendar):**
   - **Primary frozen test (`K = 1`, headline verdict):** **`M01`** (`U1_EUR` CS-mom top-1 6m; fallback trial from Stage 3, labelled **`EXPLORATORY_NO_EDGE`**) vs passive baselines **`B01–B04`**.
   - **Secondary pre-registered-slot references (non-selected, cannot be claimed as winners):** **Include `M03`** (Obj 2 best Sharpe `p_joint_sr = 0.4865`), **`V09`** (only drawdown-capped eligible trial `-10.20%`, tests vol-targeting across 2020/2022), and **`C04`** (`70% VUSA + 30% D05`, falsification test of dev single-benchmark `VWCE` `p_rw_vwce = 0.0990`). Report Holm–Bonferroni across the `4` spotlight trials (`M01`, `M03`, `V09`, `C04`), matching `strategy-ae` §1.
   - **Full-registry descriptive audit:** Write all `56` rows to `out/stage4_outer_results.csv` and `out/stage4_outer_inference.csv` (with cohort RW/SPA/PBO) to prevent file-drawer bias; summarize the remaining `48` at the family level only, explicitly labelled **descriptive, not eligible for selection**.
   - *Rejected for spotlight:* `M05` and `D08` were not #1 on any pre-registered slot.
2. **Stage 4b separate SIX-aware calendar for `U2_MULTI`: INCLUDE as exploratory sensitivity.**
   - *Evidence from Stage 2/3 (zero 2020+ returns viewed):* `ITPS.SW` and `CSEMAS.SW` have `95.85%` and `95.26%` weekday coverage and `max_gap_days = 6` (cleaner than `IMAE.AS` `11`, `SXRV_NASDAQ100` `14`, `SXRJ_EMU_SMALL` `10`). Of `B04`'s `30/90` post-`C001` missing dev windows, `26` touch known Swiss public holidays (Aug 1 Swiss National Day and Jan 2 Berchtoldstag, each knocking out 2 adjacent monthly windows plus resetting turnover to 100% re-entry; only `4` touch solely other dates). `ITPS.SW` is the only non-equity/non-cash defensive ETF pre-2017 in the archive.
   - *Design (`C004`):* Keep Stage 4a strictly on the Stage 3 `XETRA/Euronext` calendar. Add `--six-calendar` intersecting `ITPS.SW` and `CSEMAS.SW` (from `2012-05-22`) to emit `out/stage4b_six_dev_*.csv` and `out/stage4b_six_outer_*.csv` (`results`, `inference`, `cohorts`), labelled `EXPLORATORY_SENSITIVITY`. Zero forward-fill, zero look-ahead.
3. **`U3_FACTOR` `1.15 * L` staleness rule: KEEP UNCHANGED (do NOT loosen).**
   - *Evidence:* `IWDA.L` (`84.96%`), `IWMO.L` (`85.52%`), `IWQU.L` (`86.81%`), and `IWVL.L` (`88.42%`, `max_gap = 19`) have genuine missing weekday rows (`~15%`, far beyond UK bank holidays). Loosening `1.15 * L` would disguise multi-week feed gaps.
4. **Outer split boundary (`C005`):**
   - Load data through `2026-11-23` (last ECB overnight rate date) so `252d + 21d` lookbacks are warmed up at `2019-12-30`.
   - Filter outer windows to `entry_date >= 2020-01-01 && exit_date <= 2026-11-23` (first entry `2020-01-02` / `03`, last exit `2026-11-02`). The single bridge month `2019-12-02 -> 2020-01-02` is excluded from both Stage 3 and Stage 4 so zero 2019 holding returns enter Stage 4.

## 2. Log

- 2026-12-17: Completed S4.0 inclusion research (`etf_universe_inventory.csv`, `B04` missing dates, `strategy-ae` `REPORT.md` §1) and created `research/qvmr-stage4-20261217` from `adb3e598`.
- 2026-12-17: Completed S4.2–S4.5. Added 2 failing unit tests (`calendar_six_mode_excludes_swiss_holiday`, `outer_windows_exclude_dec_2019_bridge`), implemented `--include-outer` and `--six-calendar`, passed `25 / 25` tests (0 warnings). Stage 4a (`13.4 s`, `82` mo, `2020-01-02 -> 2026-11-02`, parity `8.88e-16` / `8.88e-16`, `0` cost fallbacks): `M01` `6.93%` PIT (`-7.03%/yr` vs `VUSA`, `-4.76%/yr` vs `VWCE`, `p_joint_ex = 0.8480`, `p_joint_sr = 0.9785`); Holm `= 1.0000` on all 4 spotlight trials; `0/52` beat `VUSA`, `1/52` beat `VWCE` (`C04` `+0.68%/yr`). Stage 4b (`13.2 s`, `+SIX` dev & outer, parity `<= 2.66e-15`): `B04` missingness fell `33.33% -> 0.00%` (dev) and `20.99% -> 2.44%` (outer); `0/10` active `U2_MULTI` beat `VUSA` or `VWCE` in either period. `C:` free `84.06 -> 84.03 GB` (`0 GB` Drive reads). Verdict: `EXPLORATORY_NO_EDGE`.
