"""QVM-R stage 1, step S10: the app's own calculations against the research spec rules.

Expected values are computed by hand from the spec formulas. A strict xfail marks a confirmed gap between the code
and the spec (finding id in the reason); it turns red if the code changes, so the finding is then re-checked.

    PYTHONPATH=<worktree>/src python -m pytest research/qvmr/app_audit -q -p no:cacheprovider
"""

import math
from datetime import datetime, timezone

import pytest

from etf_cockpit.analysis.decision import rank_validation as rv
from etf_cockpit.data.replay_membership import ListingHistory

UTC = timezone.utc


def test_bankruptcy_with_verified_zero_recovery_is_a_total_loss():
    # spec 5.5: (1 + r)(1 + d) - 1 with d = -1 is -1 for any regular return r.
    assert rv._terminal_return(-1.0, 0.0, 100.0) == (-1.0, "available_delisting_return")


def test_missing_terminal_outcome_is_not_invented_from_the_last_close():
    # spec 5.5: the last recorded close is not an executable liquidation price; unresolved stays unresolved.
    value, status = rv._terminal_return(math.nan, 80.0, 100.0)
    assert value is None and status == "delisting_terminal_payoff_unverified"


@pytest.mark.xfail(strict=True, reason="F-1: DEC-16 never credits a verified acquisition consideration")
def test_cash_acquisition_consideration_is_credited_once():
    # entry 100, last close 118 (r = 0.18), verified cash consideration 120 (d = 120/118 - 1):
    # combined = 1.18 * (120/118) - 1 = 0.20.
    value, _ = rv._terminal_return(120.0 / 118.0 - 1.0, 118.0, 100.0)
    assert value == pytest.approx(0.20)


def _revision(instrument: str, valid_from: str, valid_to: str | None, known_at: str) -> dict[str, object]:
    return {
        "scope": "sp500", "source_kind": "licensed", "instrument_id": instrument, "interval_id": f"{instrument}-{valid_from}",
        "valid_from": valid_from, "valid_to": valid_to, "known_at": known_at, "snapshot_date": known_at[:10], "revision_id": 1,
    }


def test_membership_interval_is_half_open():
    # spec 5.3: eligible(i, t) = valid_from <= t < valid_to
    history = ListingHistory(revisions=(_revision("X", "2020-01-02", "2020-06-01", "2019-12-31T00:00:00+00:00"),))
    assert history.snapshot(datetime(2020, 1, 1, 12, tzinfo=UTC), ["X"]).eligible_ids == ()
    assert history.snapshot(datetime(2020, 1, 2, 12, tzinfo=UTC), ["X"]).eligible_ids == ("X",)
    assert history.snapshot(datetime(2020, 5, 29, 12, tzinfo=UTC), ["X"]).eligible_ids == ("X",)
    assert history.snapshot(datetime(2020, 6, 1, 12, tzinfo=UTC), ["X"]).eligible_ids == ()


def test_membership_unknown_at_the_decision_time_is_not_used():
    # spec 5.3: the membership evidence must be available at t, not only effective at t.
    history = ListingHistory(revisions=(_revision("Y", "2020-01-02", None, "2020-03-01T00:00:00+00:00"),))
    assert history.snapshot(datetime(2020, 2, 3, 12, tzinfo=UTC), ["Y"]).eligible_ids == ()
    assert history.snapshot(datetime(2020, 3, 2, 12, tzinfo=UTC), ["Y"]).eligible_ids == ("Y",)
