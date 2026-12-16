# S10 app code audit (worktree at `b757956e`)

Test driver: `research/qvmr/app_audit/test_spec_rules.py` (expected values computed by hand from the spec formulas).
Run: `PYTHONPATH=C:/dev/research/qvmr/src <venv python> -m pytest research/qvmr/app_audit -q -p no:cacheprovider`.
Result 2026-12-16: 4 passed, 1 expected failure (F-1). With `--runxfail` the F-1 test fails on its assertion
(`assert None == 0.2`), the right reason.

| ID | Spec rule | Code | Result |
|---|---|---|---|
| — | Verified zero recovery is −100 % | DEC-16 `_terminal_return` (`analysis/decision/rank_validation.py` L1748-1756) | pass |
| — | No terminal value invented from the last close | same | pass |
| F-1 | Cash or stock acquisition: credit the verified consideration once, combined `(1 + r)(1 + d) − 1` | same: any reported return other than −1 gives `delisting_return_holding_period_basis_unverified`, and the decision date then fails as incomplete | **gap** (strict xfail) |
| — | `valid_from ≤ t < valid_to`, and membership known at `t` | DAT-39 `ListingHistory.snapshot` (`data/replay_membership.py` L216-255) | pass (2 tests) |
| F-2 | The last close is not an executable liquidation price | PRT-64 `_liquidate_delistings` (`portfolio/paper_bots_execution.py` L908-962): the replay track sells the whole position with the last close as the sizing price | **gap** (code reading; a test needs the full paper-ledger context) |
| F-3 | No complete-case price matrix for changing universes | BKT-01 `run_backtest` (`backtest/engine.py` L1735-1738): `complete_mask = selected_raw.notna().all(axis=1)` keeps only sessions where every selected instrument has a price | **gap** (code reading; the backtest serves the ETF universe today) |
| N-1 | Never forward-fill a tradable price into a fill | DEC-16 holiday rule: an exit without an own close uses the last own close up to 4 days earlier (`rank_validation.py` L1721-1724) | note only: this is a valuation of a research label, not a fill |

Effect on the research: F-1 makes every window with an acquisition unavailable, which removes decision dates
non-randomly. F-2 and F-3 matter for any stock backtest that reuses these paths. All three are reported, not fixed:
a fix changes financial behaviour and needs the owner's go (stage 2 candidate).
