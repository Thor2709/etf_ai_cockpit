"""WP06 remediation tests (audit 2026-12-09): rank validation, membership proof, VWCE proxy."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

import etf_cockpit.application.rank_validation_service as service
from etf_cockpit.analysis.decision import rank_validation as rv
from etf_cockpit.analysis.decision.rank_validation import (
    RankReplayReport,
    RankValidationReport,
    evaluate_rank_validation,
    promotion_decision,
    rank_validation_metrics,
)
from etf_cockpit.backtest.engine import _point_in_time_membership_verified
from etf_cockpit.data.sp500_capture import COVERAGE_RELATIVE_PATH
from tests.test_decision_rank_validation import _pit_inputs, _policy, _replay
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


# ---------------------------------------------------------------- T-B16

def _vwce_inputs_and_root(tmp_path, history=None):
    from tests.test_vwce_proxy_splice import _Provider, _proxy_history, _rank_inputs, _script

    root = tmp_path / "with_proxy"
    _script().import_vwce_proxy(root, provider=_Provider(_proxy_history() if history is None else history),
                                known_at=pd.Timestamp("2026-11-23 12:00", tz="UTC").to_pydatetime())
    return root, _rank_inputs(tmp_path)


def test_b16_1_strict_run_does_not_use_the_reconstructed_proxy(tmp_path) -> None:
    root, inputs = _vwce_inputs_and_root(tmp_path)
    report = service.build_rank_validation_report(root=root, years=(1,), benchmark_id="VWCE", **inputs)
    assert report["benchmark_proxy"] == {
        "status": "unavailable", "reason": "proxy_requires_reconstructed_pit", "proxy_source_id": "VWRL.AS",
    }
    assert "benchmark_proxy" not in report["windows"][0]


def test_b16_2_reconstructed_run_labels_the_proxy_basis(tmp_path) -> None:
    root, inputs = _vwce_inputs_and_root(tmp_path)
    report = service.build_rank_validation_report(
        root=root, years=(1,), benchmark_id="VWCE", reconstructed_pit=True, **inputs)
    assert report["benchmark_proxy"]["pit_basis"] == "reconstructed"
    assert report["windows"][0]["benchmark_proxy"]["pit_basis"] == "reconstructed"


def _registry_with_listings(*venues):
    from etf_cockpit.portfolio.benchmark_reference_contract import VwceListingObservation
    from tests.test_portfolio_sandbox import _canonical_reference_registry, _vwce_anchor

    listings = tuple(
        VwceListingObservation(f"listing:{venue.lower()}", "VWCE", venue, "EUR",
                               "2020-01-01T00:00:00Z", "2024-01-02T00:00:00Z", "a" * 64)
        for venue in venues
    )
    return _canonical_reference_registry(_vwce_anchor(listing_observations=listings))


def _snapshot_inputs(monkeypatch, *venues):
    from etf_cockpit.application import reference_context
    from etf_cockpit.core.config import load_config

    registry = _registry_with_listings(*venues)
    monkeypatch.setattr(reference_context, "load_canonical_benchmark_registry", lambda path: registry)
    return reference_context._benchmark_reference_snapshot_inputs(load_config(), "2026-07-18")


def test_b16_3_the_configured_venue_listing_is_chosen(monkeypatch) -> None:
    inputs = _snapshot_inputs(monkeypatch, "XETRA", "AMS")
    assert inputs["listing_id"] == "listing:xetra"
    assert inputs["listing_basis"] == "configured_venue"


def test_b16_4_another_venue_is_labelled(monkeypatch) -> None:
    inputs = _snapshot_inputs(monkeypatch, "AMS")
    assert inputs["listing_id"] == "listing:ams"
    assert inputs["listing_basis"] == "same_share_class_other_venue"


def test_b16_5_a_clean_import_replaces_the_old_quarantine_file(tmp_path) -> None:
    import json

    from tests.test_vwce_proxy_splice import _Provider, _proxy, _real_pattern, _script

    known = pd.Timestamp("2026-11-23 12:00", tz="UTC").to_pydatetime()
    _script().import_vwce_proxy(tmp_path, provider=_Provider(_real_pattern()), known_at=known)
    reference = tmp_path / "data" / "reference"
    assert len(pd.read_parquet(reference / "vwce_proxy_vwrl_as_quarantine.parquet")) == 2
    _script().import_vwce_proxy(tmp_path, provider=_Provider(_proxy()), known_at=known)
    assert len(pd.read_parquet(reference / "vwce_proxy_vwrl_as_quarantine.parquet")) == 0
    assert json.loads((reference / "vwce_proxy_vwrl_as.json").read_text(encoding="utf-8"))["quarantined_rows"] == {}


# ---------------------------------------------------------------- T-B10

_SESSIONS = 260
# id -> (daily drift, alternating amplitude): even horizons cancel the alternating part, so momentum follows the drift
# and volatility follows the amplitude.  Members: momentum A > C > B, volatility B < A < C.
_MEMBERS = {"A": (0.003, 0.004), "B": (0.001, 0.001), "C": (0.002, 0.008)}
_OUTSIDERS = {"X": (-0.003, 0.0005), "Y": (-0.002, 0.006), "Z": (-0.001, 0.010)}


def _price_rows(instruments) -> pd.DataFrame:
    days = pd.bdate_range("2023-01-02", periods=_SESSIONS)
    rows = []
    for name, (drift, amplitude) in instruments.items():
        for t, day in enumerate(days):
            close = 100.0 * np.exp(drift * t + amplitude * (-1) ** t)
            rows.append({"instrument_id": name, "date": day.date().isoformat(),
                         "known_at": f"{day.date().isoformat()}T23:59:59Z", "adjusted_close": close})
    return pd.DataFrame(rows)


_TIMES = [f"{day.date().isoformat()}T23:59:59Z" for day in pd.bdate_range("2023-01-02", periods=_SESSIONS)[-2:]]


def test_b10_1_member_scores_ignore_non_member_price_rows() -> None:
    both = _price_rows({**_MEMBERS, **_OUTSIDERS})
    population = {text: frozenset(_MEMBERS) for text in _TIMES}
    with_outsiders, _ = rv.price_momentum_risk_evidence(both, _TIMES, population=population)
    only_members, _ = rv.price_momentum_risk_evidence(_price_rows(_MEMBERS), _TIMES)
    assert set(with_outsiders["instrument_id"]) == set(_MEMBERS)
    key = ["known_at", "instrument_id"]
    pd.testing.assert_frame_equal(
        with_outsiders.sort_values(key).reset_index(drop=True), only_members.sort_values(key).reset_index(drop=True))
    last = with_outsiders.loc[with_outsiders["known_at"].eq(_TIMES[-1])].set_index("instrument_id")
    momentum = {"A": 1.0, "B": 1 / 3, "C": 2 / 3}
    risk = {"A": 2 / 3, "B": 1.0, "C": 1 / 3}
    for name in _MEMBERS:
        assert last.loc[name, "momentum_score"] == pytest.approx(momentum[name], abs=1e-12)
        assert last.loc[name, "risk_score"] == pytest.approx(risk[name], abs=1e-12)
    mean = (last["momentum_score"] + last["risk_score"]) / 2
    assert mean["A"] == pytest.approx(5 / 6, abs=1e-12) and mean["B"] == pytest.approx(2 / 3, abs=1e-12)


def test_b10_2_changing_non_member_rows_leaves_member_scores_unchanged() -> None:
    population = {text: frozenset(_MEMBERS) for text in _TIMES}
    base, _ = rv.price_momentum_risk_evidence(_price_rows({**_MEMBERS, **_OUTSIDERS}), _TIMES, population=population)
    rng = np.random.default_rng(7)
    for _ in range(4):
        outsiders = {name: (float(rng.uniform(-0.004, 0.004)), float(rng.uniform(0.0002, 0.012))) for name in "XYZ"}
        changed, _ = rv.price_momentum_risk_evidence(_price_rows({**_MEMBERS, **outsiders}), _TIMES, population=population)
        pd.testing.assert_frame_equal(
            base.sort_values(["known_at", "instrument_id"]).reset_index(drop=True),
            changed.sort_values(["known_at", "instrument_id"]).reset_index(drop=True))


def test_b10_3_a_cutoff_without_a_complete_snapshot_has_no_evidence_and_is_insufficient() -> None:
    from tests.test_decision_rank_validation import _pit_inputs

    inputs = _pit_inputs()
    shared = rv.ReplayInputs(inputs["memberships"], inputs["prices"], inputs["costs"])
    cutoff = pd.Timestamp(inputs["decision_times"][0])
    active = rv.active_members(shared, cutoff, 2)
    assert set(active["instrument_id"]) == {"DELISTED", "SURVIVOR"}
    inputs["memberships"].loc[:, "snapshot_complete"] = False
    incomplete = rv.ReplayInputs(inputs["memberships"], inputs["prices"], inputs["costs"])
    assert rv.active_members(incomplete, cutoff, 2) == "dated_membership_snapshot_missing_or_incomplete"
    evidence, _ = rv.price_momentum_risk_evidence(_price_rows(_MEMBERS), _TIMES, population={})
    assert evidence.empty
    assert _replay(inputs).status == "insufficient_evidence"


def test_b10_report_names_the_score_population(tmp_path) -> None:
    from tests.test_vwce_proxy_splice import _rank_inputs, _rank_report

    report = _rank_report(tmp_path, "I0", _rank_inputs(tmp_path))
    assert report["score_population"] == {
        "momentum_score": "point_in_time_members", "risk_score": "point_in_time_members",
        "quality_v2": "point_in_time_members", "quality_score": "stock_universe_cohorts",
        "value_score": "stock_universe_cohorts", "v3_score": "stock_universe_cohorts",
    }


# ---------------------------------------------------------------- T-B11

def _gbp_bars(source: str) -> pd.DataFrame:
    days = pd.bdate_range("2022-01-03", periods=40)
    return pd.DataFrame({
        "date": days, "close": 50.0, "currency": "GBp", "source": source, "dividends": 0.0, "stock_splits": 0.0,
        "actions_evidenced": True,
    })


def _market_from_file(tmp_path, source: str):
    from etf_cockpit.analysis.stock_universe import market_inputs
    from etf_cockpit.data.stock_fundamentals import load_stock_config

    path = tmp_path / f"bars_{source}.parquet"
    _gbp_bars(source).to_parquet(path)
    frame = service._read_table(path, service._PRICE_COLUMNS)
    decision = pd.Timestamp("2022-03-01", tz="UTC").to_pydatetime()
    return frame, market_inputs(frame, None, "GBP", decision, pd.DataFrame(), load_stock_config())


def test_b11_1_a_yahoo_minor_unit_label_is_ambiguous_after_the_rank_reader(tmp_path) -> None:
    frame, market = _market_from_file(tmp_path, "yfinance")
    assert "source" in frame.columns
    assert str(market.unavailable_reason).startswith("currency_unit_ambiguous")


def test_b11_2_another_source_is_converted_as_pence(tmp_path) -> None:
    _, market = _market_from_file(tmp_path, "stooq")
    assert market.unavailable_reason is None
    assert market.price == 50.0 and market.price_currency == "GBp"


def test_b11_3_the_source_enters_the_shadow_cache_key(tmp_path) -> None:
    from tests.test_shadow_rows_kernel import _cached, _shadow_prices, _store_root

    root = _store_root(tmp_path)
    for source in ("yfinance", "stooq"):
        path = tmp_path / f"prices_{source}.parquet"
        _shadow_prices().assign(source=source).to_parquet(path)
        service._shadow_rows(root, service._read_table(path, service._PRICE_COLUMNS))
    assert len(_cached(root)) == 2


# ---------------------------------------------------------------- T-C02a

def _ranked_cohort(**columns) -> pd.DataFrame:
    """Four stocks on one date; the columns of the first stock hold the values under test (its rank is read back)."""

    return pd.DataFrame({"known_at": "2024-01-02T23:59:59Z", "id": list("XYZW"), **columns})


_TOP, _LOW = [4.0, 3.0, 2.0, 1.0], [1.0, 2.0, 3.0, 4.0]  # X is first (percentile 1.0) or last (0.25) of four


def test_c02_1_missing_components_are_neutral_and_a_coverage_floor_withholds() -> None:
    names = list("abcdef")
    frame = _ranked_cohort(a=_TOP, b=_TOP, c=_LOW, d=_LOW, e=_LOW, f=_LOW)
    assert rv.composite_percentile(frame, names, "known_at").iloc[0] == pytest.approx(0.5, abs=1e-12)
    sparse = frame.copy()
    sparse.loc[0, ["c", "d", "e", "f"]] = np.nan  # two of six components present: 2 < 4
    assert np.isnan(rv.composite_percentile(sparse, names, "known_at").iloc[0])


def test_c02_2_a_sparse_row_is_pulled_to_the_centre() -> None:
    names = list("abcdef")
    frame = _ranked_cohort(a=_TOP, b=_TOP, c=_LOW, d=_LOW, e=_LOW, f=_LOW)
    frame.loc[0, ["e", "f"]] = np.nan
    score = rv.composite_percentile(frame, names, "known_at").iloc[0]
    assert score == pytest.approx((1 + 1 + 0.25 + 0.25 + 0.5 + 0.5) / 6, abs=1e-12)  # the mean of present ranks is 0.625


@pytest.mark.parametrize(("k", "present", "scored"), [(6, 4, True), (6, 3, False), (5, 4, True), (5, 3, False), (3, 2, True), (3, 1, False)])
def test_c02_3_the_floor_is_two_thirds_of_the_components_rounded_up(k, present, scored) -> None:
    names = [f"c{i}" for i in range(k)]
    frame = _ranked_cohort(**{name: _TOP for name in names})
    frame.loc[0, names[present:]] = np.nan
    assert bool(np.isfinite(rv.composite_percentile(frame, names, "known_at").iloc[0])) is scored


def test_c02_4_a_row_permutation_changes_no_value() -> None:
    names = list("abcdef")
    rng = np.random.default_rng(3)
    frame = pd.DataFrame(rng.normal(size=(12, 6)), columns=names).mask(rng.random((12, 6)) < 0.25)
    frame["known_at"] = ["t0", "t1", "t2"] * 4
    base = rv.composite_percentile(frame, names, "known_at")
    order = rng.permutation(len(frame))
    shuffled = rv.composite_percentile(frame.iloc[order], names, "known_at")
    pd.testing.assert_series_equal(shuffled.sort_index(), base.sort_index())


# ---------------------------------------------------------------- T-C10

def _panel(dates, ids, scores, returns) -> pd.DataFrame:
    rows = [
        {"decision_time": day, "ranker": "QV", "instrument_id": name, "score": score, "net_return": ret}
        for day in dates for name, score, ret in zip(ids, scores, returns)
    ]
    return pd.DataFrame(rows)


def _metric_policy(**changes):
    from dataclasses import replace

    settings = {"holding_period_sessions": 2, "minimum_universe_support": 4, "top_n": 2, "bottom_n": 1,
                "minimum_decision_dates": 2, "subperiod_count": 2, "minimum_stable_subperiods": 2,
                "minimum_group_support": 1} | changes
    return replace(rv.load_rank_validation_policy(), **settings)


def test_c10_1_score_ties_break_by_instrument_id() -> None:
    panel = _panel(["2024-01-02"], list("ACBD"), [0.9, 0.8, 0.8, 0.7], [0.10, 0.20, 0.30, 0.40])
    metrics = rv.rank_validation_metrics(panel, "QV", policy=_metric_policy())
    assert metrics["per_decision"][0]["top_net_return"] == pytest.approx((0.10 + 0.30) / 2, abs=1e-12)  # A and B, not C


def test_c10_2_a_row_permutation_of_the_panel_gives_the_same_per_decision_list() -> None:
    rng = np.random.default_rng(5)
    ids = [f"S{i:02d}" for i in range(12)]
    scores = np.round(rng.integers(0, 5, size=12) / 4.0, 2)  # many ties
    panel = pd.concat([_panel([day], ids, scores, rng.normal(size=12)) for day in ("2024-01-02", "2024-02-01", "2024-03-01")])
    base = rv.rank_validation_metrics(panel, "QV", policy=_metric_policy())["per_decision"]
    for seed in range(3):
        shuffled = panel.sample(frac=1.0, random_state=seed)
        assert rv.rank_validation_metrics(shuffled, "QV", policy=_metric_policy())["per_decision"] == base


def test_c10_3_a_duplicate_instrument_row_makes_that_date_unavailable_and_counts_it() -> None:
    clean = _panel(["2024-02-01"], list("ABCD"), [4.0, 3.0, 2.0, 1.0], [0.1, 0.2, 0.3, 0.4])
    twice = _panel(["2024-01-02"], list("ABCD"), [4.0, 3.0, 2.0, 1.0], [0.1, 0.2, 0.3, 0.4])
    twice = pd.concat([twice, twice.iloc[[0]]])
    metrics = rv.rank_validation_metrics(pd.concat([twice, clean]), "QV", policy=_metric_policy())
    assert metrics["decision_count"] == 1 and metrics["duplicate_instrument_dates"] == 1
    assert [item["decision_time"] for item in metrics["per_decision"]] == ["2024-02-01"]


# ---------------------------------------------------------------- T-D01

def test_d01_1_the_top_is_frozen_on_the_score_before_the_outcome_join() -> None:
    panel = _panel(["2024-01-02"], list("ABCDE"), [10.0, 9.0, 8.0, 7.0, 6.0], [np.nan, -0.20, 0.30, 0.10, 0.05])
    metrics = rv.rank_validation_metrics(panel, "QV", policy=_metric_policy())
    day = metrics["per_decision"][0]
    assert day["top_net_return"] is None and day["top_minus_bottom"] is None  # present: +0.05 from B and C
    assert metrics["top_return_unavailable_dates"] == 1
    assert day["outcome_coverage"] == pytest.approx(0.8, abs=1e-12)
    assert day["rank_ic"] == pytest.approx(-0.2, abs=1e-12)  # complete cases B-E only
    assert metrics["top_net_return_mean"] is None  # the date is in no mean


def test_d01_2_a_missing_top_stock_is_not_replaced_by_the_next_one() -> None:
    ids = [f"S{i:02d}" for i in range(21)]
    returns = [np.nan] + [0.10] * 5 + [0.0] * 15
    panel = _panel(["2024-01-02"], ids, [float(21 - i) for i in range(21)], returns)
    metrics = rv.rank_validation_metrics(panel, "QV", policy=_metric_policy(minimum_universe_support=20, top_n=5))
    assert metrics["per_decision"][0]["top_net_return"] is None  # present: +0.10 (B to F)
    assert metrics["top_return_unavailable_dates"] == 1


def test_d01_3_a_complete_panel_gives_the_numbers_of_the_sorted_cross_section() -> None:
    rng = np.random.default_rng(11)
    ids = [f"S{i:02d}" for i in range(25)]
    frames = [_panel([day], ids, rng.normal(size=25), rng.normal(0.01, 0.05, size=25)) for day in ("2024-01-02", "2024-02-01", "2024-03-01")]
    panel = pd.concat(frames)
    policy = _metric_policy(top_n=5, bottom_n=5, minimum_universe_support=20)
    metrics = rv.rank_validation_metrics(panel, "QV", policy=policy)
    assert metrics["top_return_unavailable_dates"] == 0
    for frame, item in zip(frames, metrics["per_decision"]):
        ordered = frame.sort_values(["score", "instrument_id"], ascending=[False, True], kind="stable")
        assert item["top_net_return"] == pytest.approx(ordered["net_return"].head(5).mean(), abs=1e-12)
        assert item["bottom_net_return"] == pytest.approx(ordered["net_return"].tail(5).mean(), abs=1e-12)
        assert item["outcome_coverage"] == 1.0
        assert item["rank_ic"] == pytest.approx(rv._spearman(frame["score"], frame["net_return"]), abs=1e-12)


def test_d01_4_a_neutral_group_whose_top_row_has_no_outcome_gives_no_spread_for_the_date() -> None:
    def date_rows(day, first_group_returns, second_group_returns):
        ids = [f"{group}{i}" for group in ("a", "b") for i in range(4)]
        frame = _panel([day], ids, [4.0, 3.0, 2.0, 1.0] * 2, first_group_returns + second_group_returns)
        return frame.assign(sector=["S1"] * 4 + ["S2"] * 4)

    panel = pd.concat([
        date_rows("2024-01-02", [0.1, 0.2, 0.3, 0.4], [np.nan, 0.2, 0.3, 0.4]),  # the top row of S2 has no outcome
        date_rows("2024-02-01", [0.4, 0.3, 0.2, 0.1], [0.4, 0.3, 0.2, 0.1]),
    ])
    policy = _metric_policy(top_n=1, bottom_n=1, minimum_universe_support=4, minimum_group_support=2)
    neutral = rv._neutral_metrics(panel, "sector", policy)
    assert neutral["top_minus_bottom_mean"] == pytest.approx(0.3, abs=1e-12)  # the second date only; present: a replacement top


# ---------------------------------------------------------------- T-D02

_DAYS = [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4), date(2024, 1, 5), date(2024, 1, 8)]  # D-1, D, D+1, D+2, D+3
_CUT = pd.Timestamp("2024-01-03T23:59:59Z")  # the decision cut-off of day D


def _stamp(day: date, hour: int = 22) -> pd.Timestamp:
    return pd.Timestamp(f"{day.isoformat()}T{hour:02d}:00:00Z")


def _closes(closes, known=None, **extra) -> pd.DataFrame:
    stamps = known or [_stamp(day) for day in _DAYS[: len(closes)]]
    return pd.DataFrame({"instrument_id": "A", "date": _DAYS[: len(closes)], "known_at": stamps,
                         "adjusted_close": closes, **extra})


def _both_paths(frame: pd.DataFrame):
    """The batch path (unique dates) and the revision path (a repeated date with the same value)."""

    return [frame, pd.concat([frame, frame.iloc[[0]].assign(known_at=_stamp(frame["date"].iloc[0], 23))], ignore_index=True)]


def test_d02_1_the_entry_is_the_close_of_the_first_session_after_the_cutoff() -> None:
    frame = _closes([100.0, 150.0, 150.0, 150.0, 150.0], known=[_stamp(_DAYS[0]), _stamp(_DAYS[1], 23) + pd.Timedelta(hours=2)]
                    + [_stamp(day) for day in _DAYS[2:]])  # the close of D is stamped after the cut-off
    entry, target = rv._window_sessions(_DAYS, _CUT, 1, 2)
    assert (entry, target) == (_DAYS[2], _DAYS[4])
    for variant in _both_paths(frame):
        assert rv._forward_returns(variant, [_CUT], [target], entries=[entry]) == [(0.0, "available")]
    assert rv._forward_returns(frame, [_CUT], [_DAYS[3]])[0][0] == pytest.approx(0.5)  # entries=None keeps the present rule


def test_d02_2_a_reconstructed_stamp_does_not_move_the_entry_to_the_decision_day() -> None:
    frame = _closes([100.0, 100.0, 110.0, 115.0, 121.0])
    entry, target = rv._window_sessions(_DAYS, _CUT, 1, 2)
    for variant in _both_paths(frame):
        assert rv._forward_returns(variant, [_CUT], [target], entries=[entry])[0] == (pytest.approx(121.0 / 110.0 - 1.0, abs=1e-12), "available")


def test_d02_3_no_row_on_the_entry_session_uses_the_next_own_close_and_no_older_close_stands_in() -> None:
    # policy v1.1 (holiday windows): the next own close inside the window, never the older close of D (100.0)
    frame = _closes([100.0, 100.0, 110.0, 115.0, 121.0]).drop(index=2)
    for variant in _both_paths(frame.reset_index(drop=True)):
        assert rv._forward_returns(variant, [_CUT], [_DAYS[4]], entries=[_DAYS[2]]) == [
            (pytest.approx(121.0 / 115.0 - 1.0, abs=1e-12), "available_session_shifted")]


def test_d02_4_the_later_known_revision_of_the_entry_close_is_used() -> None:
    frame = pd.DataFrame({
        "instrument_id": "A", "date": [_DAYS[1], _DAYS[2], _DAYS[2], _DAYS[3]],
        "known_at": [_stamp(_DAYS[1]), _stamp(_DAYS[2]), _stamp(date(2024, 1, 8)), _stamp(_DAYS[3])],
        "adjusted_close": [100.0, 110.0, 120.0, 121.0],
    })
    revised = rv._forward_returns(frame, [_CUT], [_DAYS[3]], entries=[_DAYS[2]])
    assert revised[0] == (pytest.approx(121.0 / 120.0 - 1.0, abs=1e-12), "available")
    first = rv._forward_returns(frame, [_CUT], [_DAYS[3]], entries=[_DAYS[2]], outcome_known_by=_stamp(date(2024, 1, 6)))
    assert first[0] == (pytest.approx(121.0 / 110.0 - 1.0, abs=1e-12), "available")


def test_d02_5_a_delisting_row_on_the_entry_session_gives_the_delisting_payoff() -> None:
    frame = _closes([100.0, 100.0, 40.0, 40.0, 40.0], delisted=[False, False, True, False, False],
                    delisting_return=[np.nan, np.nan, -1.0, np.nan, np.nan])
    for variant in _both_paths(frame):
        assert rv._forward_returns(variant, [_CUT], [_DAYS[4]], entries=[_DAYS[2]]) == [(-1.0, "available_delisting_return")]


def test_d02_6_the_policy_requires_a_positive_execution_delay(tmp_path) -> None:
    text = (rv._DEFAULT_POLICY_PATH).read_text(encoding="utf-8")
    assert rv.load_rank_validation_policy().execution_delay_sessions == 1
    for name, content in (("missing", text.replace("  execution_delay_sessions: 1\n", "")),
                          ("zero", text.replace("execution_delay_sessions: 1", "execution_delay_sessions: 0"))):
        path = tmp_path / f"{name}.yaml"
        path.write_text(content, encoding="utf-8")
        assert content != text
        with pytest.raises(ValueError):
            rv.load_rank_validation_policy(path)


def test_d02_7_the_exit_session_of_one_date_is_the_entry_session_of_the_next() -> None:
    sessions = [day.date() for day in pd.bdate_range("2023-01-02", periods=400)]
    windows = [rv._window_sessions(sessions, pd.Timestamp(f"{sessions[position].isoformat()}T23:59:59Z"), 1, 21)
               for position in range(0, 15 * 21, 21)]
    assert all(entry is not None and exit_ is not None for entry, exit_ in windows)
    assert all(windows[k][1] == windows[k + 1][0] for k in range(len(windows) - 1))
    assert rv._window_sessions(sessions, pd.Timestamp(f"{sessions[-2].isoformat()}T23:59:59Z"), 1, 2) == (sessions[-1], None)


def test_d02_9_the_cash_window_starts_at_the_entry_session() -> None:
    from etf_cockpit.data.ecb_cash import forward_cash_returns

    days = [date(2026, 1, day) for day in (5, 6, 7, 8, 9)]
    rates = pd.DataFrame({"rate_date": days, "rate_pct": 3.6, "source": "estr"})
    table = forward_cash_returns(rates, days[:4], 2, 1)
    first = table.iloc[0]
    assert len(table) == 1 and first["decision_date"] == "2026-01-05"
    assert (first["forward_window_start"], first["forward_window_end"]) == ("2026-01-06", "2026-01-08")
    assert first["net_return"] == pytest.approx(1.0001 ** 2 - 1.0, abs=1e-12)
    assert (first["currency"], first["comparator_id"], first["return_basis"]) == ("EUR", "ecb_overnight_cash", "simple_total_return")


def _comparator(**changes) -> pd.DataFrame:
    row = {"decision_date": "2024-01-03", "net_return": 0.01, "forward_window_start": "2024-01-04",
           "forward_window_end": "2024-01-08", "currency": "EUR", "comparator_id": "bench", "return_basis": "simple_total_return"}
    return pd.DataFrame([row | changes])


def test_d03_6_a_comparator_row_must_carry_the_window_of_the_stock_return() -> None:
    entry, target = _DAYS[2], _DAYS[4]
    assert rv._outcome_for_date(_comparator(), "2024-01-03", entry, target, None) == 0.01
    assert rv._outcome_for_date(_comparator().drop(columns=["forward_window_start", "forward_window_end"]), "2024-01-03", entry, target, None) is None
    assert rv._outcome_for_date(_comparator(forward_window_end="2024-01-05"), "2024-01-03", entry, target, None) is None
    assert rv._outcome_for_date(_comparator(forward_window_start="2024-01-03"), "2024-01-03", entry, target, None) is None


def test_d03_7_a_comparator_below_total_loss_or_in_another_currency_is_unavailable() -> None:
    entry, target = _DAYS[2], _DAYS[4]
    assert rv._outcome_for_date(_comparator(net_return=-2.0), "2024-01-03", entry, target, None) is None
    assert rv._outcome_for_date(_comparator(currency="USD"), "2024-01-03", entry, target, "EUR") is None
    assert rv._outcome_for_date(_comparator(currency="EUR"), "2024-01-03", entry, target, "EUR") == 0.01
    assert rv._outcome_for_date(_comparator(return_basis="price_return"), "2024-01-03", entry, target, None) is None


def test_d02_comparator_frame_carries_the_window_of_its_return() -> None:
    days = [day.date() for day in pd.bdate_range("2024-01-02", periods=8)]
    prices = pd.DataFrame([
        {"instrument_id": name, "date": day, "known_at": f"{day.isoformat()}T23:59:59Z", "currency": "EUR",
         "adjusted_close": 100.0 + step + (5 if name == "OTHER" else 0)}
        for name in ("BENCH", "OTHER") for step, day in enumerate(days)
    ])
    frame = rv.forward_comparator_frame(prices, "BENCH", [f"{days[1].isoformat()}T23:59:59Z"], 2, execution_delay_sessions=1)
    row = frame.iloc[0]
    assert (row["forward_window_start"], row["forward_window_end"]) == (days[2].isoformat(), days[4].isoformat())
    assert row["net_return"] == pytest.approx(104.0 / 102.0 - 1.0, abs=1e-12)
    assert (row["comparator_id"], row["return_basis"], row["currency"]) == ("BENCH", "simple_total_return", "EUR")


def test_d02_window_decision_times_leave_room_for_the_execution_delay() -> None:
    prices = pd.DataFrame({"instrument_id": "A", "date": [day.date() for day in pd.bdate_range("2022-01-03", periods=600)]})

    def latest(delay):
        times, _ = rv.window_decision_times(prices, 1, step_sessions=1, holding_period_sessions=5, execution_delay_sessions=delay)
        return times[-1][:10]

    sessions = sorted(prices["date"])
    assert latest(1) == sessions[-1 - 6].isoformat() and latest(0) == sessions[-1 - 5].isoformat()


def test_d02_replay_rows_carry_the_window_and_an_old_cash_file_gives_no_comparator() -> None:
    inputs = _pit_inputs()
    replay = _replay(inputs)
    assert replay.status == "complete"
    row = replay.rows.iloc[0]
    assert (row["forward_window_start"], row["forward_window_end"]) == ("2024-01-01", "2024-01-03")
    old_cash = inputs["cash_returns"][["decision_date", "net_return"]]
    old = _replay(inputs | {"cash_returns": old_cash})
    assert old.status == "insufficient_evidence" and old.rows["cash_net_return"].isna().all()


def test_d02_report_states_the_execution_convention(tmp_path) -> None:
    from tests.test_vwce_proxy_splice import _rank_inputs, _rank_report

    report = _rank_report(tmp_path, "I0", _rank_inputs(tmp_path))
    assert report["execution_delay_sessions"] == 1
    assert report["execution_convention"] == "close_of_first_session_after_cutoff"
    assert report["calendar_basis"] == "union_of_price_panel_sessions"


# ---------------------------------------------------------------- T-X04

_X_DAYS = pd.bdate_range("2023-01-02", periods=_SESSIONS)
_X_CUT2 = pd.Timestamp(_TIMES[-1]).tz_convert(None).normalize()


def _x_prices(stale: dict[str, int] | None = None, base=None) -> pd.DataFrame:
    """The panel of T-B10; an instrument in ``stale`` loses its rows within that many calendar days before cut-off 2."""

    frame = _price_rows(base or _MEMBERS)
    for name, gap in (stale or {}).items():
        last = (_X_CUT2 - pd.Timedelta(days=gap)).date().isoformat()
        frame = frame.loc[~(frame["instrument_id"].eq(name) & frame["date"].gt(last))]
    return frame.reset_index(drop=True)


def _x_replay(evidence: pd.DataFrame, times, ids=("A", "B", "C")):
    from dataclasses import replace

    from etf_cockpit.analysis.decision.rank_validation import RankerSpec
    from tests.test_decision_rank_validation import _comparator_rows, _policy
    from etf_cockpit.portfolio.costs import COST_MODEL_ID

    policy = replace(_policy(), rankers={"M": RankerSpec("m-v1", {"momentum": 1.0})})
    memberships = pd.DataFrame([
        {"instrument_id": name, "valid_from": date(2022, 1, 1), "valid_to": None, "known_at": pd.Timestamp("2022-01-01", tz="UTC"),
         "snapshot_date": pd.Timestamp(text).date(), "snapshot_complete": True}
        for name in ids for text in times])
    costs = pd.DataFrame([{"instrument_id": name, "known_at": pd.Timestamp("2022-01-01", tz="UTC"), "round_trip_cost_bps": 10.0,
                           "cost_model_id": COST_MODEL_ID} for name in ids])
    day = pd.Timestamp(times[-1]).date()
    return rv.replay_rank_panel(evidence, memberships, _price_rows(_MEMBERS).assign(delisted=False), costs,
                                _comparator_rows(day, 0.001, "bench"), _comparator_rows(day, 0.0001, "cash"), list(times),
                                policy=policy)


def test_x04_1_a_skipped_instrument_gets_a_row_without_scores() -> None:
    evidence, skipped = rv.price_momentum_risk_evidence(_x_prices({"B": 8}), _TIMES)
    row = evidence.loc[evidence["known_at"].eq(_TIMES[-1]) & evidence["instrument_id"].eq("B")]
    assert len(row) == 1
    assert row[["momentum_score", "risk_score", "momentum_raw", "volatility_raw"]].isna().all(axis=None)
    assert skipped[_TIMES[-1]] == {"B": "stale_last_close"}
    first = evidence.loc[evidence["known_at"].eq(_TIMES[0]) & evidence["instrument_id"].eq("B")]
    assert first["momentum_score"].notna().all()  # B was scored at cut-off 1: the later row is a different row
    without, _ = rv.price_momentum_risk_evidence(_x_prices(base={"A": _MEMBERS["A"], "C": _MEMBERS["C"]}), _TIMES)
    last = evidence.loc[evidence["known_at"].eq(_TIMES[-1]) & evidence["instrument_id"].isin(["A", "C"])]
    reference = without.loc[without["known_at"].eq(_TIMES[-1])]
    pd.testing.assert_frame_equal(last.sort_values("instrument_id").reset_index(drop=True),
                                  reference.sort_values("instrument_id").reset_index(drop=True))


def test_x04_2_the_replay_does_not_rank_a_skipped_member_on_the_row_of_an_earlier_cutoff() -> None:
    evidence, _ = rv.price_momentum_risk_evidence(_x_prices({"B": 8}), _TIMES)
    report = _x_replay(evidence, _TIMES[-1:])
    assert report.pit_availability["reasons"] == {_TIMES[-1]: "point_in_time_rank_inputs_incomplete"}


def test_x04_3_a_sparse_supplied_evidence_frame_is_read_at_both_cutoffs() -> None:
    stamp = pd.Timestamp("2023-01-02", tz="UTC")
    evidence = pd.DataFrame([
        {"instrument_id": name, "effective_at": stamp, "known_at": stamp, "quality_score": 0.5, "value_score": 0.5,
         "momentum_score": score, "v3_score": 0.5} for name, score in (("A", 0.9), ("B", 0.1), ("C", 0.5))])
    report = _x_replay(evidence, _TIMES)
    assert "point_in_time_rank_inputs_incomplete" not in report.pit_availability["reasons"].values()
    assert set(report.rows["decision_time"]) == set(_TIMES)


def test_x04_4_a_cutoff_where_every_instrument_is_skipped_gives_rows_without_scores() -> None:
    late = [f"{(_X_DAYS[-1] + pd.Timedelta(days=30)).date().isoformat()}T23:59:59Z"]
    evidence, skipped = rv.price_momentum_risk_evidence(_price_rows(_MEMBERS), late)
    assert skipped[late[0]] == {name: "stale_last_close" for name in _MEMBERS}
    assert sorted(evidence["instrument_id"]) == sorted(_MEMBERS) and (evidence["known_at"] == late[0]).all()
    assert evidence[["momentum_score", "risk_score", "momentum_raw", "volatility_raw"]].isna().all(axis=None)


def test_x04_5_a_skipped_instrument_outside_the_population_gets_no_row() -> None:
    population = {text: frozenset(_MEMBERS) for text in _TIMES}
    evidence, skipped = rv.price_momentum_risk_evidence(
        _x_prices({"X": 8}, base={**_MEMBERS, "X": _OUTSIDERS["X"]}), _TIMES, population=population)
    assert "X" not in set(evidence["instrument_id"])
    assert skipped[_TIMES[-1]] == {"X": "stale_last_close"}


# ---------------------------------------------------------------- T-F06b (REAUDIT-025)

def test_f06_2_factor_attribution_passes_the_issuer_capitalisation_without_a_constant() -> None:
    from dataclasses import replace

    from etf_cockpit.portfolio import factor_risk as fr
    from tests.test_factor_attribution_kernel import _prices, _rows

    prices = _prices(names=4)
    rows = _rows(prices, names=4).astype({"size_value": object})
    first, second = sorted(rows["decision_time"].unique())[1:3]
    rows.loc[rows["decision_time"].eq(first), "size_value"] = None
    rows.loc[rows["decision_time"].eq(second), "size_value"] = [2.5, None, float("nan"), float("inf")]
    frames: list[pd.DataFrame] = []

    def capture(_prices: object, allocation: pd.DataFrame, **_kwargs: object) -> dict[str, object]:
        frames.append(allocation.copy())
        raise ValueError("captured")

    policy = replace(rv.load_rank_validation_policy(), top_n=4)
    inputs = rv.ReplayInputs(pd.DataFrame(), prices, pd.DataFrame())
    original = rv.build_factor_risk_report
    rv.build_factor_risk_report = capture
    try:
        rv._factor_attribution(rows, "r", inputs, policy)
    finally:
        rv.build_factor_risk_report = original
    assert all("market_value_eur" not in frame for frame in frames)  # a position value is never a size
    column = [frame["issuer_market_cap_eur"] for frame in frames]
    assert any(item.isna().all() for item in column)  # all missing: missing, not 1.0
    partial = next(item for item in column if item.notna().any() and item.isna().any())
    assert sorted(partial.dropna().tolist()) == [2.5] and partial.isna().sum() == 3
    # a row without a capitalisation has no size value and a size coverage of 0
    exposures = fr.build_factor_exposures(next(frame for frame in frames if frame["issuer_market_cap_eur"].isna().all()))
    size = exposures.loc[exposures["factor"].eq("size")]
    assert size["raw_value"].isna().all() and (size["coverage"] == 0.0).all()
    assert (size["source"] == "unavailable").all()


# ---------------------------------------------------------------- T-C01 (IT-001, IT-033)

def _factorial(columns: int) -> pd.DataFrame:
    return pd.DataFrame([[(row >> bit) & 1 for bit in range(columns)] for row in range(2**columns)], columns=list("abcde"[:columns]))


def test_c01_1_three_copies_of_one_input_and_two_independent_ones() -> None:
    base = _factorial(3)
    frame = pd.DataFrame({"x1": base["a"], "x2": base["a"], "x3": base["a"], "x4": base["b"], "x5": base["c"], "known_at": "t"})
    result = rv.value_dependence(frame, ["x1", "x2", "x3", "x4", "x5"], minimum_support=8)
    assert result["n_eff"] == pytest.approx(25 / 11, abs=1e-9)


def test_c01_2_five_independent_inputs_give_five() -> None:
    base = _factorial(5).assign(known_at="t")
    result = rv.value_dependence(base, list("abcde"), minimum_support=32)
    assert result["n_eff"] == pytest.approx(5.0, abs=1e-9) and result["dates_used"] == 1


def test_c01_3_a_date_below_the_support_is_not_in_the_mean() -> None:
    full = _factorial(5).assign(known_at="t1")
    small = _factorial(5).iloc[:6].assign(known_at="t2")
    result = rv.value_dependence(pd.concat([full, small], ignore_index=True), list("abcde"), minimum_support=32)
    assert result["dates_used"] == 1 and result["dates_total"] == 2 and result["n_eff"] == pytest.approx(5.0, abs=1e-9)
    assert rv.value_dependence(small, list("abcde"), minimum_support=32)["status"] == "unavailable"


def test_c01_4_the_three_value_challengers() -> None:
    frame = pd.DataFrame([{"earnings_yield": 9.0, "fcf_yield": 2.0, "ebit_ev_yield": 4.0, "pe_history_percentile": 6.0,
                           "pe_vs_peers_discount": 3.0}])
    result = rv.value_challengers(frame).iloc[0]
    assert result["value_default"] == pytest.approx(4.8, abs=1e-12)
    assert result["value_grouped"] == pytest.approx(4.0, abs=1e-12)  # mean(mean(9, 6, 3), 2, 4)
    assert result["value_no_pe_transforms"] == pytest.approx(5.0, abs=1e-12)
    for column, needed in (("earnings_yield", 3), ("pe_history_percentile", 2), ("fcf_yield", 3)):
        missing = rv.value_challengers(frame.assign(**{column: np.nan})).iloc[0]
        assert missing.isna().sum() == needed  # NaN for every challenger that needs the sub-score, no fill


def test_c01_5_the_report_gives_the_dependence_and_the_three_challengers(tmp_path, monkeypatch) -> None:
    from tests.test_remediation_20261209_wp14 import _report, _world

    shadow = _report(_world(tmp_path), monkeypatch)["windows"][0]["sections"]["shadow_quality_value"]
    assert shadow["value_dependence"]["status"] == "available" and shadow["value_dependence"]["dates_used"] > 0
    assert set(shadow["value_challengers"]["challengers"]) == {"value_default", "value_grouped", "value_no_pe_transforms"}
    assert shadow["value_challengers"]["promotion_applied"] is False


# ---------------------------------------------------------------- T-E05b, T-E06, T-E08, T-E14 (rank validation inference)

_SERIES_B = [0.030, 0.012, 0.025, 0.018, 0.004, 0.022, 0.035, 0.009, 0.027, 0.001, 0.031, 0.016]
_SERIES_D = [0.004, -0.006, 0.009, 0.001, -0.008, 0.005, 0.007, -0.003, 0.002, -0.007, 0.006, 0.002]
_SERIES_G = [0.010, 0.022, 0.004, 0.018, 0.027, 0.013, -0.004, 0.006, -0.009, 0.011, 0.019, 0.003]
_SERIES_W = [0.01 * math.sin(0.55 * i) + 0.004 * (((7 * i) % 5) - 2) / 2 for i in range(24)]
_OFFSETS = {"QV": 0.0, "QVM": 0.001, "v3": 0.0, "c1": -0.01, "c2": 0.02, "c3": 0.005}


def _validation_replay(offsets=None, *, mutate=None) -> RankReplayReport:
    rows = []
    for position in range(12):
        day = date(2024, 1, 1) + timedelta(days=position)
        for ranker, offset in (offsets or _OFFSETS).items():
            for index in range(6):
                sector = "A" if index < 3 else "B"
                rows.append({
                    "decision_time": f"{day.isoformat()}T23:59:59Z", "decision_date": day.isoformat(),
                    "instrument_id": f"{sector}{index % 3}", "ranker": ranker, "score": float(5 - index),
                    "net_return": offset + 0.002 * (5 - index) + 0.0003 * ((index * (position + 1)) % 3),
                    "benchmark_net_return": 0.001, "cash_net_return": 0.0001, "round_trip_cost_bps": 10.0,
                    "sector": sector, "size_bucket": sector,
                    "forward_window_start": day.isoformat(), "forward_window_end": (day + timedelta(days=1)).isoformat(),
                })
    frame = pd.DataFrame(rows)
    if mutate is not None:
        frame = mutate(frame)
    return RankReplayReport(
        rows=frame, status="complete", insufficient_decision_times=(), config_hashes={"decision_cutover_v1": "frozen"},
        config_versions={}, pit_availability={"complete": True, "coverage_fraction": 1.0},
    )


_HOLDOUT_TIMES = [f"2024-01-{day:02d}T23:59:59Z" for day in (10, 11, 12)]


def test_e05_3_only_released_rankers_have_holdout_metrics() -> None:
    report = evaluate_rank_validation(_validation_replay(), holdout_decision_times=_HOLDOUT_TIMES, policy=_policy())
    assert list(report.holdout_release) == ["QV", "QVM", "c2", "v3"]  # c2 is the development choice of the three
    for name in report.holdout_release:
        assert report.holdout[name]["status"] != "sealed" and "rank_ic_mean" in report.holdout[name]
    for name in ("c1", "c3"):
        assert report.holdout[name] == {"status": "sealed", "reason": "holdout_not_released"}
    assert set(report.development) == set(_OFFSETS) and all("rank_ic_mean" in item for item in report.development.values())


def test_e05_4_an_empty_release_computes_no_holdout_metrics(monkeypatch) -> None:
    holdout_dates = set(_HOLDOUT_TIMES)
    seen: list[set[str]] = []
    original = rv._rank_metrics

    def spy(rows, ranker, policy):
        seen.append(set(rows["decision_time"].astype(str)))
        return original(rows, ranker, policy)

    monkeypatch.setattr(rv, "_rank_metrics", spy)
    report = evaluate_rank_validation(
        _validation_replay(), holdout_decision_times=_HOLDOUT_TIMES, policy=_policy(), holdout_release=())
    assert report.holdout_release == ()
    assert all(item == {"status": "sealed", "reason": "holdout_not_released"} for item in report.holdout.values())
    assert seen and not any(item & holdout_dates for item in seen)


# T-E06 (STAT-05, IT-044, IT-045)

_PERIODS = [f"2024-03-{day:02d}T23:59:59Z" for day in range(1, 13)]
_BASE = [0.010 + 0.002 * math.sin(index) for index in range(12)]


def _ranker(series, *, times=None, none_at=None) -> dict[str, object]:
    times = times or _PERIODS[: len(series)]
    values = [None if index == none_at else float(value) for index, value in enumerate(series)]
    finite = [value for value in values if value is not None]
    return {
        "status": "available", "net_return_mean": float(np.mean(finite)), "rank_ic_mean": 0.1, "rank_ic_t": 4.0,
        "top_minus_bottom_t": 4.0,
        "per_decision": [{"decision_time": time, "top_net_return": value, "top_minus_bottom": 0.01}
                         for time, value in zip(times, values)],
    }


def _promotion_inputs(qv_over_v3, challenger_over_qv, qvm_over_qv, *, periods=12, challenger_periods=None, none_at=None):
    v3 = _BASE[:periods]
    qv = [a + b for a, b in zip(v3, qv_over_v3)]
    qvm = [a + b for a, b in zip(qv, qvm_over_qv)]
    challenger = [a + b for a, b in zip(qv, challenger_over_qv)]
    count = challenger_periods or periods
    holdout = {
        "QV": _ranker(qv), "QVM": _ranker(qvm), "v3": _ranker(v3),
        "ch": _ranker(challenger[:count], none_at=none_at),
    }
    development = {"QV": _ranker([0.010] * 4), "QVM": _ranker([0.012] * 4), "ch": _ranker([0.020] * 4)}
    return RankValidationReport(
        validation_id="rankval_e06", status="available", development=development, holdout=holdout,
        holdout_decision_times=tuple(_PERIODS[:periods]), walk_forward_splits=pd.DataFrame(),
        pit_availability={"complete": True, "coverage_fraction": 1.0}, replay_config_hashes={"decision_cutover_v1": "frozen"},
    )


def _decide(report):
    return promotion_decision(report, "ch", rationale="paired bound fixture", policy=_policy())


def test_e06_1_a_challenger_whose_paired_bound_is_not_above_zero_is_not_promoted() -> None:
    report = _promotion_inputs(_SERIES_B, _SERIES_D, [-0.002] * 12)
    record = _decide(report)
    assert record["status"] == "baseline_champion" and record["selected_rank"] == "QV"
    assert record["reason"] == "paired_net_excess_lower_bound_not_above_zero:QV"
    assert record["paired_lower_bounds"]["QV"] == pytest.approx(-0.001974033108, abs=1e-9)


def test_e06_2_a_challenger_with_a_positive_paired_bound_against_both_is_promoted() -> None:
    record = _decide(_promotion_inputs(_SERIES_B, _SERIES_B, [0.004] * 12))
    assert record["status"] == "promoted" and record["selected_rank"] == "ch"
    assert record["paired_lower_bounds"]["QV"] == pytest.approx(0.013449702553, abs=1e-9)
    assert record["paired_lower_bounds"]["QVM"] == pytest.approx(0.009449702553, abs=1e-9)


def test_e06_3_a_short_or_incomplete_paired_series_gives_no_promotion() -> None:
    short = _decide(_promotion_inputs(_SERIES_B, _SERIES_B, [0.004] * 12, challenger_periods=8))
    gap = _decide(_promotion_inputs(_SERIES_B, _SERIES_B, [0.004] * 12, none_at=5))
    for record in (short, gap):
        assert record["status"] != "promoted" and record["selected_rank"] != "ch"
        assert record["reason"] == "paired_inference_unavailable:QV"


def test_e06_4_the_record_claims_a_net_return_advantage_over_named_rankers_only() -> None:
    record = _decide(_promotion_inputs(_SERIES_B, _SERIES_B, [0.004] * 12))
    assert record["claim"] == "incremental_top_portfolio_net_return_against_named_rankers"
    assert not any("benchmark" in str(key) or "vwce" in str(key).lower() for key in record)


def test_e11_1_qv_replaces_v3_only_with_a_positive_paired_bound() -> None:
    weak = _decide(_promotion_inputs(_SERIES_D, _SERIES_B, [0.004] * 12))
    assert weak["status"] == "stay_on_v3" and weak["selected_rank"] == "v3"
    assert weak["reason"] == "QV is not shown better than v3 on the frozen holdout (paired lower 95 % bound not above 0)"


def test_e11_2_qv_replaces_v3_with_a_positive_bound_and_not_on_eight_periods() -> None:
    strong = _decide(_promotion_inputs(_SERIES_B, _SERIES_D, [-0.002] * 12))
    assert strong["status"] == "baseline_champion" and strong["selected_rank"] == "QV"
    short = _decide(_promotion_inputs(_SERIES_B[:8], _SERIES_D[:8], [-0.002] * 8, periods=8))
    assert short["status"] == "stay_on_v3"


# T-E08 (IT-015, IT-016, CONSOL-068)

def _ic_panel(times, window_end=None, *, with_windows=True) -> pd.DataFrame:
    rows = []
    for position, time in enumerate(times):
        for index in range(6):
            row = {
                "decision_time": time.strftime("%Y-%m-%dT23:59:59Z"), "decision_date": time.date().isoformat(),
                "instrument_id": f"I{index}", "ranker": "QV", "score": float(index),
                "net_return": 0.01 * ((index * (position + 2)) % 5) + 0.001 * index,
                "benchmark_net_return": 0.001, "cash_net_return": 0.0001, "round_trip_cost_bps": 10.0,
            }
            if with_windows:
                row["forward_window_start"] = time.date().isoformat()
                row["forward_window_end"] = (time + (window_end or timedelta(days=1))).date().isoformat()
            rows.append(row)
    return pd.DataFrame(rows)


def _e08_policy(holding=1):
    return replace(_policy(), holding_period_sessions=holding, minimum_universe_support=2, top_n=1, bottom_n=1)


def _metrics_with_ic(monkeypatch, series, holding=1):
    values = iter(series)
    monkeypatch.setattr(rv, "_spearman", lambda left, right: next(values))
    times = [pd.Timestamp("2024-01-01") + pd.Timedelta(days=position) for position in range(len(series))]
    return rank_validation_metrics(_ic_panel(times, with_windows=False), "QV", policy=_e08_policy(holding))


def test_e08_1_one_inference_gives_the_t_value_the_mde_and_the_interval(monkeypatch) -> None:
    metrics = _metrics_with_ic(monkeypatch, _SERIES_W)
    assert metrics["rank_ic_t"] == pytest.approx(-0.016909813, abs=1e-8)
    assert metrics["rank_ic_mde"] == pytest.approx(0.014863030155, abs=1e-8)  # present: 0.006045892628
    assert metrics["rank_ic_ci"]["lower_5"] == pytest.approx(-0.008624540440, abs=1e-8)
    metrics = _metrics_with_ic(monkeypatch, _SERIES_G)
    assert metrics["rank_ic_t"] == pytest.approx(2.748182680, abs=1e-8)
    assert metrics["rank_ic_mde"] == pytest.approx(0.014161438618, abs=1e-8)  # present: 0.011802842144


def test_e08_2_the_t_value_and_the_interval_are_one_statistic(monkeypatch) -> None:
    metrics = _metrics_with_ic(monkeypatch, _SERIES_W)
    interval = metrics["rank_ic_ci"]
    assert interval["mean"] / interval["standard_error"] == pytest.approx(metrics["rank_ic_t"], rel=1e-12, abs=1e-12)
    assert metrics["t_stat_method"] == "ar1_adjusted_t_on_non_overlapping_decisions"
    assert "t_stat_hac_lag" not in metrics
    short = _metrics_with_ic(monkeypatch, _SERIES_W[:8])
    assert short["rank_ic_t"] is None and short["rank_ic_mde"] is None and short["rank_ic_ci"]["status"] == "unavailable"


def test_e08_3_the_overlap_comes_from_the_label_windows() -> None:
    first = pd.Timestamp("2024-01-01")
    times = [first + pd.Timedelta(days=30 * position) for position in range(12)]
    windows = [(time, time + pd.Timedelta(days=31)) for time in times]
    assert rv._overlap_count(windows) == 1
    assert rv._overlap_count([(first, first + pd.Timedelta(days=30)), (first + pd.Timedelta(days=30), first + pd.Timedelta(days=60))]) == 0
    policy = _e08_policy(holding=21)
    metrics = rank_validation_metrics(_ic_panel(times, timedelta(days=31)), "QV", policy=policy)
    assert metrics["t_stat_stride"] == 2 and metrics["overlap_basis"] == "exact_windows"  # present: lag 0
    plain = rank_validation_metrics(_ic_panel(times, with_windows=False), "QV", policy=policy)
    assert plain["overlap_basis"] == "calendar_approximation" and plain["t_stat_stride"] == 1  # 21 x 7 / 5 = 29.4 days


# T-E14 (REAUDIT-036, IT-048)

def _validation_id(*, mutate=None) -> str:
    report = evaluate_rank_validation(
        _validation_replay(mutate=mutate), holdout_decision_times=_HOLDOUT_TIMES, policy=_policy())
    assert report.validation_id and len(report.replay_rows_sha256) == 64
    return report.validation_id


def _shift(column, value):
    def apply(frame):
        frame = frame.copy()
        frame.loc[frame.index[7], column] = frame.loc[frame.index[7], column] + value
        return frame
    return apply


def test_e14_1_the_validation_id_follows_the_replay_rows() -> None:
    base = _validation_id()
    assert _validation_id() == base
    assert _validation_id(mutate=_shift("net_return", 0.01)) != base
    assert _validation_id(mutate=_shift("benchmark_net_return", 0.01)) != base
    assert _validation_id(mutate=lambda frame: frame.sample(frac=1.0, random_state=3)) == base


def test_e14_2_a_promotion_record_is_checked_against_its_record_id() -> None:
    record = _decide(_promotion_inputs(_SERIES_B, _SERIES_B, [0.004] * 12))
    assert record["schema_version"] == 2 and rv._valid_promotion_record(record)
    assert not rv._valid_promotion_record({**record, "selected_rank": "QV"})  # the old record_id stays
    body = {key: value for key, value in record.items() if key != "record_id"} | {"schema_version": 1}
    old = {**body, "record_id": "rankpromo_" + __import__("hashlib").sha256(rv._canonical_json(body)).hexdigest()[:20]}
    assert not rv._valid_promotion_record(old)


# T-K01b (AUD-011.b)

import etf_kernels  # noqa: E402


def _ratios(rows, *, ids=2, cut=100, window=0) -> dict[int, np.ndarray]:
    """``rows``: (key, id, known, close), sorted by (key, known, input order). Day = key. Returns key -> ratios."""
    key = np.array([row[0] for row in rows], dtype=np.int64)
    ident = np.array([row[1] for row in rows], dtype=np.int64)
    known = np.array([row[2] for row in rows], dtype=np.int64)
    close = np.array([row[3] for row in rows], dtype=np.float64)
    positions, ratios = etf_kernels.trailing_price_ratios(
        key, key.copy(), ident, known, close, np.ones(ids, dtype=bool), cut, 10**9, len(rows), window)
    return {int(key[position]): ratios[index] for index, position in enumerate(positions)}


def test_k01_5_a_later_nan_close_is_a_withdrawal_and_a_tie_with_two_values_is_nan() -> None:
    nan = float("nan")
    base = [(1, 0, 1, 100.0), (1, 1, 1, 10.0), (3, 0, 1, 102.0), (3, 1, 1, 12.0), (4, 0, 1, 103.0), (4, 1, 1, 13.0)]

    def run(extra):
        return _ratios(sorted([*base, *extra], key=lambda row: (row[0], row[2])))

    withdrawal = run([(2, 0, 1, 100.0), (2, 0, 2, nan), (2, 1, 1, 11.0)])
    assert math.isnan(withdrawal[2][0]) and math.isnan(withdrawal[3][0])  # that date and the next
    assert withdrawal[2][1] == pytest.approx(1.1) and withdrawal[4][0] == pytest.approx(103.0 / 102.0)
    tie = run([(2, 0, 1, 100.0), (2, 0, 1, 101.0), (2, 1, 1, 11.0)])
    assert math.isnan(tie[2][0]) and math.isnan(tie[3][0])
    same = run([(2, 0, 1, 100.0), (2, 0, 1, 100.0), (2, 1, 1, 11.0)])  # the same value twice is no conflict
    assert same[2][0] == pytest.approx(1.0)


def _prices(rows) -> pd.DataFrame:
    return pd.DataFrame([{
        "instrument_id": name, "date": day, "known_at": f"{stamp}T00:00:00Z", "adjusted_close": close,
    } for name, day, stamp, close in rows])


def test_k01_6_factor_prices_keep_a_withdrawal_and_order_by_known_at() -> None:
    nan = float("nan")
    rows = [("A", "2024-01-02", "2024-01-02", 100.0), ("B", "2024-01-02", "2024-01-02", 10.0),
            ("A", "2024-01-03", "2024-01-04", nan),  # the later stamp comes first in the input
            ("A", "2024-01-03", "2024-01-03", 100.0), ("B", "2024-01-03", "2024-01-03", 11.0),
            ("A", "2024-01-04", "2024-01-04", 102.0), ("B", "2024-01-04", "2024-01-04", 12.0),
            ("A", "2024-01-05", "2024-01-05", 103.0), ("B", "2024-01-05", "2024-01-05", 13.0)]
    cutoff = pd.Timestamp("2024-01-06", tz="UTC")
    for changed in (nan, 0.0, -5.0, float("inf")):
        frame = _prices([(*row[:3], changed if row[3] is nan else row[3]) for row in rows])
        inputs = rv.ReplayInputs(pd.DataFrame(), frame, pd.DataFrame())
        returns = inputs.factor_prices().log_returns(cutoff, {"A", "B"}, 0)
        assert returns["A"].isna().to_dict() == {
            pd.Timestamp("2024-01-03"): True, pd.Timestamp("2024-01-04"): True, pd.Timestamp("2024-01-05"): False}
        assert returns["B"].notna().all()
    prices = inputs.factor_prices()  # the last frame, close NaN -> inf: the A rows of 2024-01-03 are in known_at order
    third = (prices.days == date(2024, 1, 3).toordinal()) & (prices.ids == prices.names.get_loc("A"))
    assert third.sum() == 2 and (np.diff(prices.known[third]) > 0).all()


def _reference_ratios(key, day, ident, known, close, keep, cut_day, cut_stamp, end, window):
    """The kernel rule in plain Python: the passing row with the largest ``known`` decides; two values at it: NaN."""

    columns = {int(g): index for index, g in enumerate(np.flatnonzero(keep))}
    passing = [r for r in range(end) if keep[ident[r]] and day[r] <= cut_day and known[r] <= cut_stamp]
    groups: dict[int, list[int]] = {}
    for r in passing:
        groups.setdefault(int(key[r]), []).append(r)
    calendar = []
    for k in sorted(groups):
        values = [math.nan] * len(columns)
        decided: dict[int, tuple[int, int]] = {}
        for r in reversed(groups[k]):
            column = columns[int(ident[r])]
            bits = int(np.float64(close[r]).view(np.uint64))
            if column not in decided:
                decided[column] = (int(known[r]), bits)
                values[column] = float(close[r])
            elif decided[column][0] == known[r] and decided[column][1] != bits:
                values[column] = math.nan
        calendar.append((groups[k][-1], values))
    rows, ratios = [], []
    for (_, previous), (top, values) in zip(calendar, calendar[1:]):
        ratio = []
        for a, b in zip(values, previous):
            r = a / b if math.isfinite(a) and math.isfinite(b) and a > 0 and b > 0 else math.nan
            ratio.append(r if math.isfinite(r) and r > 0 else math.nan)
        if any(not math.isnan(r) for r in ratio):
            rows.append(top)
            ratios.append(ratio)
    if window:
        rows, ratios = rows[-window:], ratios[-window:]
    return np.array(rows, dtype=np.int64), np.array(ratios, dtype=np.float64).reshape(len(rows), len(columns))


def _random_rows(seed: int, *, nan_fraction: float, tie_fraction: float):
    rng = np.random.default_rng(seed)
    base = [(day, name) for day in range(1, 39) for name in range(5)]  # 190 rows
    rows = []
    for order, (day, name) in enumerate(base):
        close = float(100 * (1 + name) * math.exp(0.01 * day + 0.05 * rng.standard_normal()))
        rows.append([day, name, 10 * day + int(rng.integers(0, 3)), close, order])
    for index in rng.choice(len(rows), size=int(round(200 * tie_fraction)), replace=False):  # repeated stamps
        row = rows[int(index)]
        rows.append([row[0], row[1], row[2], row[3] * 1.01, len(rows)])
    for index in rng.choice(len(rows), size=int(round(200 * nan_fraction)), replace=False):
        rows[int(index)][3] = math.nan
    rows.sort(key=lambda row: (row[0], row[2], row[4]))
    return [tuple(row[:4]) for row in rows]


def test_k01_7_the_kernel_and_its_python_reference_agree_bit_for_bit() -> None:
    rows = _random_rows(7, nan_fraction=0.10, tie_fraction=0.05)
    assert len(rows) == 200
    key, ident, known, close = (np.array([row[i] for row in rows], dtype=dt) for i, dt in
                                enumerate((np.int64, np.int64, np.int64, np.float64)))
    keep = np.ones(5, dtype=bool)
    for window in (0, 7):
        got = etf_kernels.trailing_price_ratios(key, key.copy(), ident, known, close, keep, 10**6, 10**9, len(rows), window)
        want = _reference_ratios(key, key, ident, known, close, keep, 10**6, 10**9, len(rows), window)
        np.testing.assert_array_equal(got[0], want[0])
        assert got[1].tobytes() == want[1].tobytes()  # bit for bit, NaN positions included
        assert np.isnan(got[1]).any()
    clean = _random_rows(7, nan_fraction=0.0, tie_fraction=0.0)  # no NaN close, no repeated stamp
    key, ident, known, close = (np.array([row[i] for row in clean], dtype=dt) for i, dt in
                                enumerate((np.int64, np.int64, np.int64, np.float64)))
    rows_out, ratios = etf_kernels.trailing_price_ratios(key, key.copy(), ident, known, close, keep, 10**6, 10**9, len(clean), 0)
    table = np.zeros((38, 5))
    for day, name, _, value in clean:
        table[day - 1, name] = value
    expected = table[1:] / table[:-1]
    assert ratios.tobytes() == expected.tobytes() and len(rows_out) == 37


# T-K16 (AUD-026.a, AUD-026.b, DELTA-10-03)

def _delisting_rows(reported) -> tuple[pd.DataFrame, pd.Timestamp, date]:
    first, last = pd.Timestamp("2024-01-02T22:00:00Z"), pd.Timestamp("2024-01-04T22:00:00Z")
    rows = pd.DataFrame({
        "instrument_id": "A", "date": [first.date(), last.date()], "known_at": [first, last],
        "currency": "EUR", "adjusted_close": [100.0, 50.0], "delisted": [False, True], "delisting_return": [math.nan, reported],
    })
    return rows, first, last.date()


_K16 = [
    (0.25, (None, "delisting_return_holding_period_basis_unverified")),
    (-1.0, (-1.0, "available_delisting_return")),
    (float("nan"), (None, "delisting_terminal_payoff_unverified")),
]


@pytest.mark.parametrize("duplicated", [False, True], ids=["batched", "revision_path"])
@pytest.mark.parametrize(("reported", "expected"), _K16, ids=["partial", "total_loss", "none"])
def test_k16_1_the_strict_payoff_rule_holds_without_a_multiplier(reported, expected, duplicated) -> None:
    rows, first, target = _delisting_rows(reported)
    rows = pd.concat([rows, rows], ignore_index=True) if duplicated else rows
    assert rv._forward_returns(rows, [first], [target]) == [expected]
    assert rv._forward_return(rows, "A", first, 2, target_session=target) == expected


@pytest.mark.parametrize("duplicated", [False, True], ids=["batched", "revision_path"])
@pytest.mark.parametrize(("reported", "expected"), _K16, ids=["partial", "total_loss", "none"])
def test_k16_2_the_same_results_with_a_multiplier(reported, expected, duplicated) -> None:  # pin
    rows, first, target = _delisting_rows(reported)
    rows = pd.concat([rows, rows], ignore_index=True) if duplicated else rows
    assert rv._forward_returns(rows, [first], [target], price_multiplier=lambda *_: 1.0) == [expected]


def test_k16_3_two_cutoffs_on_one_date_keep_both_rows_and_get_no_benchmark_value() -> None:  # pin
    inputs = _pit_inputs()
    first, second = "2023-12-31T10:00:00Z", "2023-12-31T15:00:00Z"
    inputs["decision_times"] = [first, second]
    comparator = pd.concat([inputs["benchmark_returns"]] * 2, ignore_index=True)
    replay = rv.replay_rank_panel(
        inputs["evidence"], inputs["memberships"], inputs["prices"], inputs["costs"], comparator,
        inputs["cash_returns"], [first, second], policy=inputs["policy"])
    assert sorted(set(replay.rows["decision_time"])) == [first, second]
    assert replay.rows["benchmark_net_return"].isna().all()
