# Point-in-Time (PIT) Leakage & Replay Audit Report (2026-12-03)

- **Generated (UTC):** `2026-12-03T02:58:02.220068+00:00`
- **Future-perturbation invariance test (`replay_rank_panel`):** `PASS (bit-exact identical)`
- **Negative-horizon guard (`F06`):** `PASS` (non-positive/non-int/bool horizons raise `ValueError`).
- **Duplicate benchmark alignment (`F07`):** `PASS` (`excess_return` rejects duplicate indices).
- **Regime breadth duplicate/vintage isolation (`N01`):** `PASS` (`_candidate_pct_above_sma200` picks latest valid `(observation, known_at)` per instrument).
- **Overlapping-horizon statistical inference (`N03`):** `PASS` (`rank_validation._t_stat` applies Newey-West Bartlett HAC for overlapping decision dates).

## Real `work2` PIT Limitations Observed (Read-Only)
- Reconstructed historical backfills (`pit_score_backfill.v2`) remain distinct from contemporaneous observed forward captures; delisted constituents without a licensed feed remain unverified (`D9`).
- Legacy unstamped/partially-stamped price/FX provenance counts are recorded verbatim in `paper_readiness.json` (`f23_live_db_audit`).
