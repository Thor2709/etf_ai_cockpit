"""WP06 remediation tests (audit 2026-12-09): rank validation, membership proof, VWCE proxy."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

import etf_cockpit.application.rank_validation_service as service
from etf_cockpit.analysis.decision import rank_validation as rv
from etf_cockpit.backtest.engine import _point_in_time_membership_verified
from etf_cockpit.data.sp500_capture import COVERAGE_RELATIVE_PATH
from tests.test_decision_rank_validation import _pit_inputs, _replay
from tests.test_rank_validation_interval_membership import SCOPE, _store

# ---------------------------------------------------------------- T-B08

_FULL_EVIDENCE = {
    "status": "point_in_time_verified", "source_id": "membership-fixture", "dataset_sha256": "a" * 64,
    "coverage_start": "2019-01-01", "coverage_end": "2026-06-26", "includes_delisted": True,
}


def test_b08_1_placeholder_source_is_not_verified() -> None:
    placeholder = {"status": "point_in_time_verified", "source_id": "unverified_placeholder"}
    assert not _point_in_time_membership_verified(placeholder, date(2020, 1, 2), date(2025, 1, 2))


def test_b08_2_full_evidence_must_cover_the_panel() -> None:
    first, last = date(2020, 1, 2), date(2026, 6, 26)
    assert _point_in_time_membership_verified(_FULL_EVIDENCE, first, last)
    assert not _point_in_time_membership_verified({**_FULL_EVIDENCE, "coverage_end": "2026-06-25"}, first, last)
    assert not _point_in_time_membership_verified({**_FULL_EVIDENCE, "coverage_start": "2020-01-03"}, first, last)
    assert not _point_in_time_membership_verified({**_FULL_EVIDENCE, "dataset_sha256": "A" * 64}, first, last)
    assert not _point_in_time_membership_verified({**_FULL_EVIDENCE, "includes_delisted": "true"}, first, last)
    assert not _point_in_time_membership_verified({**_FULL_EVIDENCE, "coverage_end": "2026-02-30"}, first, last)


_FLAGS = [(True, True), ("true", True), (False, False), ("False", False), (float("nan"), False), (1, False), ("yes", False)]


@pytest.mark.parametrize(("flag", "complete"), _FLAGS, ids=[repr(flag) for flag, _ in _FLAGS])
def test_b08_3_one_completeness_flag_parser(tmp_path, flag, complete) -> None:
    inputs = _pit_inputs()
    inputs["memberships"]["snapshot_complete"] = pd.Series([flag] * len(inputs["memberships"]), dtype=object)
    replay_complete = _replay(inputs).status == "complete"
    root = tmp_path / "store"
    (root / COVERAGE_RELATIVE_PATH).parent.mkdir(parents=True)
    _store(root)
    frame = pd.DataFrame([{
        "instrument_id": "I0", "valid_from": "2022-01-01", "valid_to": None, "known_at": "2024-01-01T00:00:00Z",
        "snapshot_date": "2024-03-01", "snapshot_complete": flag,
    }])
    _, used = service._interval_membership(frame, root, SCOPE, ["2024-03-01T23:59:59Z"])
    assert replay_complete is complete
    assert (used == []) is complete  # a complete snapshot keeps its day; an incomplete one is replaced by intervals


def _with_valid_to(valid_to, valid_from=date(2023, 1, 1)):
    inputs = _pit_inputs()
    memberships = inputs["memberships"].copy()
    memberships["valid_to"] = memberships["valid_to"].astype(object)
    memberships["valid_from"] = memberships["valid_from"].astype(object)
    row = memberships.index[memberships["instrument_id"].eq("DELISTED")][0]
    memberships.at[row, "valid_to"] = valid_to
    memberships.at[row, "valid_from"] = valid_from
    inputs["memberships"] = memberships
    return _replay(inputs)


def test_b08_4_unparseable_valid_to_is_not_an_open_end() -> None:
    replay = _with_valid_to("2025-02-30")
    assert replay.status == "insufficient_evidence"
    assert "membership_effective_dates_invalid" in str(replay.pit_availability["reasons"])


def test_b08_5_valid_to_equal_to_valid_from_is_invalid() -> None:
    replay = _with_valid_to(date(2023, 1, 1))
    assert replay.status == "insufficient_evidence"
    assert "membership_effective_dates_invalid" in str(replay.pit_availability["reasons"])


@pytest.mark.parametrize("missing", [None, np.nan, pd.NaT, ""])
def test_b08_6_missing_valid_to_is_an_open_end(missing) -> None:
    replay = _with_valid_to(missing)
    assert replay.status == "complete"
    assert "DELISTED" in set(replay.rows["instrument_id"])
