# DA-005 (#811) Rank Validation & Forecast Challenger Report (2026-12-03)

- **Generated (UTC):** `2026-12-03T02:58:02.220711+00:00`
- **Authority Guards:** `rank_authority=false`, `promotion_applied=false`, `execution_allowed=false` (verified unchanged).
- **Frozen Policy Contract:** `configs/decision_cutover_v1.yaml` (`significance_t >= 3.0`, subperiod stability, QV/QVM net holdout dominance).
- **Untouched Holdout Disclosure:** `work2/data/derived/score_history_backfill.parquet` was previously inspected during development; it is **not** an untouched holdout. Prospective forward capture is required for independent promotion certification.

## Empirical `work2` Score Backfill Replay (21-Session Forward Horizon, 20 bps RT Cost)

- Evaluated decision dates with 21-session forward outcomes: **`251`** (`2021-11-22` to `2026-10-28`)
- Overlap HAC truncation lag applied: **`0`**
- Cross-sectional Spearman Rank IC mean: **`-0.01505`**
- Rank IC Newey-West HAC t-stat: **`-1.005`** (vs naive IID t-stat: `-1.005`)
- Top-10 minus Bottom-10 net spread mean: **`-0.00857`** (HAC t-stat: `-2.802`)
- Top-10 net 21d return mean: **`0.00135`** vs Equal-Weight eligible mean: **`0.00811`** vs VWCE mean: **`0.00881`**
- **DA-005 Scientific Promotion Verdict:** **`INCONCLUSIVE / INSUFFICIENT_EVIDENCE`** (`t >= 3.0` HAC gate NOT cleared on untouched holdout; keep `rank_authority=false`, `promotion_applied=false`).

## Real Post-Cutoff Forecast Challenger Check (Latest 20-Session `VWCE` Window)

- Realised 20-session `VWCE` log return: **`0.00936`** (`2026-11-03` -> `2026-12-01`)

| Model / Baseline | Predicted 20d Log Return | Abs Error | Contamination / Cutoff Note | Diagnostics |
|---|---:|---:|---|---|
| `Naive random walk (0.0)` | 0.00000 | 0.00936 | no_pretraining | none |
| `Trailing 128d mean` | 0.00958 | 0.00022 | in_window_statistical | none |
| `Chronos-2 (shadow)` | 0.01137 | 0.00202 | amazon/chronos-2 (2025 pretraining; 2026 VWCE post-cutoff) | in_80pct_interval=True |
| `TimesFM-3.0` | 0.02993 | 0.02057 | timesfm-3.0-pytorch (2026 VWCE post-cutoff) | horizon_20d_level=173.17 |

- **Forecast Scientific Verdict:** `INCONCLUSIVE` (single recent post-cutoff window verifies real inference parity; multi-year prospective non-overlapping observation is required to establish predictive value over naive baselines).
