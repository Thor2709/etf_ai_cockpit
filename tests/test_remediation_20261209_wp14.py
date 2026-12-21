"""WP14 remediation tests (audit 2026-12-09): target strategy S-01 in the research replay (T-S01)."""

from __future__ import annotations

import hashlib
import math
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import etf_cockpit.application.rank_validation_service as service
from etf_cockpit.analysis.decision import rank_validation as rv
from etf_cockpit.analysis.decision.rank_validation import RankerSpec
from etf_cockpit.application.rank_validation_service import S01Config, load_s01_config, s01_scores
from etf_cockpit.portfolio.costs import COST_MODEL_ID
from tests.test_decision_rank_validation import _comparator_rows, _policy, _shadow_fy, _shadow_periods
from tests.test_remediation_20261209_wp06 import _MEMBERS, _TIMES, _price_rows

CONFIG_PATH = Path(__file__).resolve().parents[1] / "configs" / "target_strategy_s01_v1.yaml"
_S01 = RankerSpec(service._S01_VERSION, {}, "s01_score", "s01_eligible")


def _config(**changes) -> S01Config:
    return replace(load_s01_config(CONFIG_PATH), **changes)


# ---------------------------------------------------------------- scores (S01-1, S01-2, S01-3)

def _ten() -> pd.DataFrame:
    return pd.DataFrame({
        "s01_pe": [5.0 * (item + 1) for item in range(10)],
        "s01_pb": [2.0, 1.0, 4.0, 3.0] + [1.0] * 6,
        "s01_quality": [6.0, 7.0, 8.0, 9.0] + [9.0] * 6,
        "s01_sector_known": [True] * 10,
    })


def test_s01_1_scores_of_the_eligible_members() -> None:
    result = s01_scores(_ten(), _config(minimum_eligible=3))
    assert result["s01_eligible"].tolist() == [True] * 4 + [False] * 6
    assert result["s01_score"].iloc[:4].tolist() == pytest.approx([0.666667, 0.75, 0.5, 0.583333], abs=1e-6)
    assert result["s01_score"].iloc[4:].isna().all()
    assert result["s01_score"].iloc[:4].sort_values(ascending=False).index.tolist()[:2] == [1, 0]


@pytest.mark.parametrize("column, value", [
    ("s01_pe", -8.0), ("s01_pb", np.nan), ("s01_pb", -1.0), ("s01_quality", 4.9), ("s01_quality", np.nan),
    ("s01_sector_known", False),
])
def test_s01_2_one_changed_member_is_not_eligible(column, value) -> None:
    frame = _ten()
    frame.loc[0, column] = value
    result = s01_scores(frame, _config(minimum_eligible=3))
    assert not result.loc[0, "s01_eligible"] and math.isnan(result.loc[0, "s01_score"])
    if column == "s01_pe":  # a negative P/E does not enter the percentile base: nine remain, 4/9 is above 0.4
        assert result["s01_eligible"].tolist() == [False, True, True, True] + [False] * 6


def test_s01_3_fewer_eligible_than_the_minimum_gives_no_portfolio() -> None:
    frame = pd.DataFrame({
        "s01_pe": [float(item + 1) for item in range(23)], "s01_pb": 1.0, "s01_quality": 9.0, "s01_sector_known": True,
    })
    frame.loc[9:, "s01_quality"] = 1.0  # the nine cheapest pass every gate
    result = s01_scores(frame, _config(pe_percentile_max=0.5))
    assert not result["s01_eligible"].any() and result["s01_score"].isna().all()
    # the replay reason of the date
    evidence = pd.DataFrame([
        {"instrument_id": name, "effective_at": _TIMES[-1], "known_at": _TIMES[-1], "quality_score": np.nan,
         "value_score": np.nan, "momentum_score": np.nan, "v3_score": np.nan, "s01_score": np.nan, "s01_eligible": False}
        for name in _MEMBERS])
    report = _replay_s01(evidence, _TIMES[-1:])
    assert report.pit_availability["reasons"] == {_TIMES[-1]: "no_eligible_members:s01"}


# ---------------------------------------------------------------- replay (S01-5, S01-11)

def _replay_s01(evidence: pd.DataFrame, times, ranker: RankerSpec = _S01, ids=("A", "B", "C")):
    policy = replace(_policy(), rankers={"s01": ranker})
    memberships = pd.DataFrame([
        {"instrument_id": name, "valid_from": date(2022, 1, 1), "valid_to": None,
         "known_at": pd.Timestamp("2022-01-01", tz="UTC"), "snapshot_date": pd.Timestamp(text).date(), "snapshot_complete": True}
        for name in ids for text in times])
    costs = pd.DataFrame([{"instrument_id": name, "known_at": pd.Timestamp("2022-01-01", tz="UTC"),
                           "round_trip_cost_bps": 10.0, "cost_model_id": COST_MODEL_ID} for name in ids])
    day = pd.Timestamp(times[-1]).date()
    return rv.replay_rank_panel(evidence, memberships, _price_rows(_MEMBERS).assign(delisted=False), costs,
                                _comparator_rows(day, 0.001, "bench"), _comparator_rows(day, 0.0001, "cash"), list(times),
                                policy=policy)


def _evidence(rows) -> pd.DataFrame:
    return pd.DataFrame([
        {"instrument_id": name, "effective_at": text, "known_at": text, "quality_score": np.nan, "value_score": np.nan,
         "momentum_score": np.nan, "v3_score": np.nan, "s01_score": score, "s01_eligible": eligible}
        for text, name, score, eligible in rows])


def test_s01_5_a_member_that_is_not_eligible_is_not_in_the_frozen_rows() -> None:
    rows = [(_TIMES[0], "A", 0.9, True), (_TIMES[0], "B", 0.5, True), (_TIMES[0], "C", 0.1, True),
            (_TIMES[1], "A", 0.9, True), (_TIMES[1], "B", np.nan, False), (_TIMES[1], "C", 0.1, True)]
    report = _replay_s01(_evidence(rows), _TIMES)
    second = report.rows.loc[report.rows["decision_time"].eq(_TIMES[1])]
    assert sorted(second["instrument_id"]) == ["A", "C"]
    first = report.rows.loc[report.rows["decision_time"].eq(_TIMES[0])]
    assert sorted(first["instrument_id"]) == ["A", "B", "C"]


def test_s01_5_a_member_without_a_row_makes_the_date_insufficient() -> None:
    rows = [(_TIMES[0], name, 0.5, True) for name in "AB"]  # C is a member without a row: nothing is carried or filled
    report = _replay_s01(_evidence(rows), _TIMES[:1])
    assert report.pit_availability["reasons"] == {_TIMES[0]: "point_in_time_evidence_incomplete_for_membership"}


def test_s01_11_a_ranker_without_an_eligibility_column_behaves_as_before() -> None:
    assert RankerSpec("v", {}, "x").eligibility_column is None
    rows = [(_TIMES[1], "A", 0.9, False), (_TIMES[1], "B", np.nan, False), (_TIMES[1], "C", 0.1, False)]
    plain = RankerSpec("v", {}, "s01_score")  # the eligibility column is not read: the NaN score makes the date insufficient
    report = _replay_s01(_evidence(rows), _TIMES[1:], ranker=plain)
    assert report.pit_availability["reasons"] == {_TIMES[1]: "rank_input_unavailable:s01"}


# ---------------------------------------------------------------- loader (S01-10)

def _write(tmp_path, text: str) -> Path:
    path = tmp_path / "s01.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_s01_10_the_loader_reads_the_shipped_file_and_rejects_bad_ones(tmp_path) -> None:
    shipped = load_s01_config(CONFIG_PATH)
    assert shipped.version == "s01-value-quality-v1.0.0" and shipped.top_n == (3, 5)
    assert shipped.holding_period_sessions == (21, 63) and shipped.benchmarks == ("VWCE", "VUSA")
    assert shipped.sha256 == hashlib.sha256(CONFIG_PATH.read_bytes()).hexdigest()
    text = CONFIG_PATH.read_text(encoding="utf-8").replace("\r\n", "\n")
    for bad in (
        text + "extra_key: 1\n",
        text.replace("sector_basis: point_in_time", "sector_basis: guess"),
        text.replace("minimum_eligible: 10", "minimum_eligible: 9"),
        text.replace("top_n: [3, 5]", "top_n: [3, 0]"),
        text.replace("  max_consensus_age_days: 45\n", ""),
        text.replace("pe_percentile_max: 0.40", "pe_percentile_max: 1.5"),
    ):
        with pytest.raises(ValueError):
            load_s01_config(_write(tmp_path, bad))


# ---------------------------------------------------------------- forward leg (S01-9)

def _forward(**changes) -> bool:
    cutoff = datetime(2024, 3, 1, 23, 59, 59, tzinfo=timezone.utc)
    arguments = dict(
        close=100.0, trailing_pe=25.0, eps_current=5.0, consensus_known_at=cutoff - timedelta(days=10), cutoff=cutoff,
        quote_currency="USD", financial_currency="USD", split_dates=(), max_age_days=45,
    )
    return service.s01_forward_eligible(**{**arguments, **changes})


def test_s01_9_forward_leg_needs_every_part() -> None:
    cutoff = datetime(2024, 3, 1, 23, 59, 59, tzinfo=timezone.utc)
    assert _forward()
    assert not _forward(consensus_known_at=cutoff - timedelta(days=46))
    assert not _forward(consensus_known_at=cutoff + timedelta(seconds=1))
    assert not _forward(quote_currency="EUR")
    assert not _forward(split_dates=(date(2024, 2, 20),))
    assert not _forward(eps_current=0.0) and not _forward(eps_current=-1.0)
    assert not _forward(eps_current=4.0)  # forward P/E 25 is not below the trailing P/E 25


# ---------------------------------------------------------------- decision times (S01-6)

def test_s01_6_decision_times_of_step_63_are_a_subset_of_step_21() -> None:
    prices = pd.DataFrame([{"instrument_id": "A", "date": day.date().isoformat()} for day in pd.bdate_range("2021-01-04", periods=900)])
    first, _ = rv.window_decision_times(prices, 2, step_sessions=21, holding_period_sessions=21, execution_delay_sessions=1)
    second, _ = rv.window_decision_times(prices, 2, step_sessions=63, holding_period_sessions=63, execution_delay_sessions=1)
    assert second and set(second) <= set(first)


# ---------------------------------------------------------------- the integrated section

_IDS = [f"I{item}" for item in range(6)]
# trailing P/E, P/B, quality: with a percentile limit of 0.6 the positive-P/E members I0..I2 are cheap, I2 has no quality
_VALUES = {
    "I0": (10.0, 1.5, 7.0, "Technology"), "I1": (12.0, 2.0, 6.0, "Industrials"), "I2": (14.0, 2.5, 4.0, "Utilities"),
    "I3": (40.0, 3.0, 8.0, "Health Care"), "I4": (50.0, 4.0, 9.0, "Energy"), "I5": (-5.0, 1.0, 9.0, "Materials"),
}


def _fake_builder(unknown: frozenset[str] = frozenset(), calls: list | None = None):
    def metric(value: float, cutoff: datetime):
        return SimpleNamespace(available=True, value=value, status="ok", as_of=(cutoff - timedelta(days=30)).date().isoformat())

    def build(records, prices, decision_time, *, root=None, config=None):
        if calls is not None:
            calls.append(decision_time)
        evidence, profiles = {}, {}
        for record in records:
            pe, pb, quality, sector = _VALUES[record.instrument_id]
            evidence[record.instrument_id] = SimpleNamespace(
                metrics={"pe": metric(pe, decision_time), "pb": metric(pb, decision_time)},
                components={"stock_quality": SimpleNamespace(score_10=quality, inputs=()),
                            "stock_value": SimpleNamespace(score_10=5.0, inputs=tuple(
                                SimpleNamespace(key=key, score=float((int(record.instrument_id[1]) * (3 + place) + place * place) % 9 + 1))
                                for place, key in enumerate(rv.VALUE_INPUTS)))},
            )
            profiles[record.instrument_id] = SimpleNamespace(sector="" if record.instrument_id in unknown else sector)
        return SimpleNamespace(evidence=evidence, profiles=profiles, excluded={})

    return build


def _world(tmp_path, *, late_benchmark: int = 0, ecb: bool = True) -> dict:
    days = [day.date().isoformat() for day in pd.bdate_range("2023-01-02", periods=520)]
    rows = []
    for name in (*_IDS, "B0", "B1"):
        start = late_benchmark if name == "B1" else 0
        for t, day in enumerate(days):
            if t < start:
                continue
            close = 100.0 * math.exp(0.0004 * (1 + len(name) + int(name[1])) * t + 0.03 * math.sin(t / (4.0 + int(name[1]))))
            rows.append({"instrument_id": name, "date": day, "known_at": f"{day}T23:59:59Z", "currency": "EUR",
                         "adjusted_close": close, "close": close, "stock_splits": 0.0, "actions_evidenced": True})
    prices = pd.DataFrame(rows)
    prices.to_parquet(tmp_path / "prices.parquet")
    pd.DataFrame([
        {"instrument_id": name, "valid_from": "2022-01-01", "valid_to": None, "known_at": f"{day}T00:00:00Z",
         "snapshot_date": day, "snapshot_complete": True} for name in _IDS for day in days
    ]).to_csv(tmp_path / "membership.csv", index=False)
    pd.DataFrame([
        {"instrument_id": name, "known_at": "2023-01-01T00:00:00Z", "round_trip_cost_bps": 10.0, "cost_model_id": COST_MODEL_ID}
        for name in (*_IDS, "B0", "B1")
    ]).to_csv(tmp_path / "costs.csv", index=False)
    root = tmp_path / "root"
    (root / "data" / "clean").mkdir(parents=True)
    _shadow_periods().to_parquet(root / "data" / "clean" / "stock_fundamentals.parquet")
    if ecb:
        (root / "data" / "reference").mkdir(parents=True)
        rates = pd.DataFrame({"rate_date": pd.bdate_range("2022-12-01", "2025-03-01"), "rate_pct": 3.0, "source": "estr"})
        rates.to_parquet(root / "data" / "reference" / "ecb_overnight_rates.parquet")
    return {"root": root, "tmp": tmp_path}


def _report(world, monkeypatch, *, config: S01Config | None = None, builder=None, **changes) -> dict:
    monkeypatch.setattr(service, "load_rank_validation_policy", lambda: replace(_policy(), holding_period_sessions=20))
    monkeypatch.setattr(service, "load_s01_config", lambda *a, **k: config or _config(
        pe_percentile_max=0.6, minimum_eligible=2, top_n=(1,), holding_period_sessions=(20, 60), benchmarks=("B0", "B1")))
    monkeypatch.setattr(service, "build_universe_evidence", builder or _fake_builder())
    tmp = world["tmp"]
    return service.build_rank_validation_report(
        root=world["root"], years=(1,), benchmark_id="B0", prices_path=tmp / "prices.parquet",
        membership_path=tmp / "membership.csv", costs_path=tmp / "costs.csv", shadow_cache=False, **changes)


def test_s01_7_the_section_has_four_variants_and_two_benchmarks(tmp_path, monkeypatch) -> None:
    config = _config(pe_percentile_max=0.6, minimum_eligible=2, top_n=(1, 2), holding_period_sessions=(20, 60),
                     benchmarks=("B0", "B1"))
    report = _report(_world(tmp_path), monkeypatch, config=config)
    section = report["windows"][0]["sections"]["target_strategy_s01"]
    assert section["status"] == "evaluated" and section["version"] == service._S01_VERSION
    assert set(section["variants"]) == {"s01_n1_h20", "s01_n2_h20", "s01_n1_h60", "s01_n2_h60"}
    hashes = set()
    for variant in section["variants"].values():
        assert set(variant["benchmarks"]) == {"B0", "B1"}
        for part in variant["benchmarks"].values():
            hashes.add(part["config_hashes"]["decision_cutover_v1"])
            assert part["promotion_applied"] is False and part["rank_authority"] is False and part["execution_allowed"] is False
    assert len(hashes) == 4  # one per variant, equal across the benchmarks
    assert section["config_sha256"] == config.sha256 and section["sector_basis"] == "point_in_time"
    assert section["cost_basis"] == "round_trip_cost_on_every_position_every_period"
    assert section["cross_section"] == "eligible_members"
    assert section["promotion_applied"] is False and section["rank_authority"] is False and section["execution_allowed"] is False
    assert section["forward_leg"]["status"] == "prospective_only"
    assert section["seconds_per_decision_time"] is not None
    assert {"decision_time", "members", "sector_known", "positive_pe", "eligible"} <= set(section["eligibility"][0])


def test_s01_3_dates_without_a_portfolio_are_insufficient(tmp_path, monkeypatch) -> None:
    world = _world(tmp_path)
    config = _config(pe_percentile_max=0.6, minimum_eligible=4, top_n=(1, 2), holding_period_sessions=(20,), benchmarks=("B0",))
    section = _report(world, monkeypatch, config=config)["windows"][0]["sections"]["target_strategy_s01"]
    count = len(section["eligibility"])
    assert count > 0 and section["dates_without_portfolio"] == count and section["first_date_with_portfolio"] is None
    variant = section["variants"]["s01_n1_h20"]["benchmarks"]["B0"]
    reasons = set(variant["insufficient_windows"].values()) - {"forward_window_not_matured"}
    assert reasons == {"no_eligible_members:s01"}


def test_s01_4_a_later_filing_and_a_later_price_do_not_change_the_row(tmp_path) -> None:
    from tests.test_shadow_rows_kernel import _shadow_prices

    cutoff = "2024-09-02T12:00:00Z"
    root = tmp_path / "root"
    (root / "data" / "clean").mkdir(parents=True)
    periods = _shadow_periods()
    fiscal = periods["period_type"].eq("FY")
    periods.loc[fiscal, "net_income_common"] = periods.loc[fiscal, "net_income_parent"]  # the filer's own ordinary earnings
    periods["net_income_common_currency"] = periods["net_income_common_currency"].astype(object)
    periods.loc[fiscal, "net_income_common_currency"] = "EUR"
    late = periods.loc[periods["instrument_id"].eq("I0") & periods["period_type"].eq("FY") & periods["fiscal_year"].eq(2023)].tail(1).copy()
    for key, value in _shadow_fy(0, 2023, 900.0).items():
        late[key] = value
    late["known_at"] = "2024-09-02T12:00:01Z"
    late["net_income_parent"] = late["net_income_common"] = 5000.0
    leaked_root = tmp_path / "leaked"
    (leaked_root / "data" / "clean").mkdir(parents=True)
    periods.to_parquet(root / "data" / "clean" / "stock_fundamentals.parquet")
    pd.concat([periods, late], ignore_index=True).to_parquet(leaked_root / "data" / "clean" / "stock_fundamentals.parquet")
    prices = _shadow_prices()
    cut = prices.loc[prices["date"].le("2024-09-02")]
    memberships = pd.DataFrame([
        {"instrument_id": f"I{item}", "valid_from": "2022-01-01", "valid_to": None, "known_at": "2024-09-01T00:00:00Z",
         "snapshot_date": "2024-09-02", "snapshot_complete": True} for item in range(6)])
    inputs = rv.ReplayInputs(memberships, cut, pd.DataFrame())
    policy = replace(_policy(), minimum_universe_support=2)
    config = _config(minimum_eligible=2, top_n=(1,))
    clean, _ = service._s01_rows(root, cut, inputs, [cutoff], policy, config, cache=False)
    leaked, _ = service._s01_rows(leaked_root, prices, inputs, [cutoff], policy, config, cache=False)
    columns = ["instrument_id", "known_at", "s01_pe", "s01_pb", "s01_quality", "s01_sector_known"]
    pd.testing.assert_frame_equal(clean[columns].reset_index(drop=True), leaked[columns].reset_index(drop=True))
    assert clean["s01_pe"].notna().any()  # the comparison is not between two empty frames


def _sub(tmp_path, name: str):
    path = tmp_path / name
    path.mkdir()
    return path


def test_s01_8_a_decision_time_before_the_first_benchmark_session_is_insufficient_for_that_benchmark(tmp_path, monkeypatch) -> None:
    base = dict(pe_percentile_max=0.6, minimum_eligible=2, top_n=(1,), holding_period_sessions=(20,))
    both = _report(_world(_sub(tmp_path, "a"), late_benchmark=300), monkeypatch, config=_config(**base, benchmarks=("B0", "B1")))
    only = _report(_world(_sub(tmp_path, "b"), late_benchmark=300), monkeypatch, config=_config(**base, benchmarks=("B0",)))
    variants = both["windows"][0]["sections"]["target_strategy_s01"]["variants"]["s01_n1_h20"]["benchmarks"]
    assert "forward_outcome_cost_or_comparator_incomplete" in variants["B1"]["insufficient_windows"].values()
    assert "forward_outcome_cost_or_comparator_incomplete" not in variants["B0"]["insufficient_windows"].values()
    assert variants["B0"] == only["windows"][0]["sections"]["target_strategy_s01"]["variants"]["s01_n1_h20"]["benchmarks"]["B0"]


def test_s01_12_a_longer_holding_uses_comparators_of_its_own_window(tmp_path, monkeypatch) -> None:
    world = _world(tmp_path)
    sessions = sorted({pd.Timestamp(item).date() for item in pd.read_parquet(world["tmp"] / "prices.parquet")["date"]})
    table = service._cash_frame(world["root"], sessions, 60, 1)
    positions = {day: index for index, day in enumerate(sessions)}
    assert len(table) > 0
    for row in table.itertuples():
        assert positions[date.fromisoformat(row.forward_window_end)] - positions[date.fromisoformat(row.forward_window_start)] == 60
    short = service._cash_frame(world["root"], sessions, 20, 1)
    monkeypatch.setattr(service, "_cash_frame", lambda root, sessions, holding, delay: short)  # 20-session windows for H = 60
    section = _report(world, monkeypatch)["windows"][0]["sections"]["target_strategy_s01"]
    long_run = section["variants"]["s01_n1_h60"]["benchmarks"]["B0"]
    assert long_run["status"] != "available" and long_run["holdout"].get("s01", {}).get("cash_net_mean") is None
    assert set(long_run["insufficient_windows"].values()) <= {
        "forward_outcome_cost_or_comparator_incomplete", "no_eligible_members:s01", "forward_window_not_matured"}
    assert len(long_run["insufficient_windows"]) >= 1


def test_s01_13_without_an_ecb_rates_file_the_section_is_unavailable(tmp_path, monkeypatch) -> None:
    with_rates = _report(_world(_sub(tmp_path, "a")), monkeypatch)
    without = _report(_world(_sub(tmp_path, "b"), ecb=False), monkeypatch)
    section = without["windows"][0]["sections"]["target_strategy_s01"]
    assert section == {"status": "unavailable", "reason": "ecb_cash_rates_missing"}
    for label in ("price_factors", "fundamental_factors"):
        assert without["windows"][0]["sections"][label] == with_rates["windows"][0]["sections"][label]


# ---------------------------------------------------------------- T-S02b (S-02 integration, report words)
# The series are injected through ``service._s02_series``; the replay and the metrics are not under test here.

from etf_cockpit.data.local_storage import TransactionalStore  # noqa: E402

_NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)
_STEP = 21
_GRID = pd.bdate_range("2019-01-02", periods=90 * _STEP + 30)
_REGISTERED = datetime.combine(_GRID[59 * _STEP].date() + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)


def _grid(count: int, last: int = 59) -> tuple[list[str], dict[str, str]]:
    """``count`` decision times, step = holding = 21, delay 1: the end of a period is the entry of the next one."""

    indices = [last - count + 1 + item for item in range(count)]
    times = [f"{_GRID[index * _STEP].date().isoformat()}T23:59:59Z" for index in indices]
    return times, {text: _GRID[(index + 1) * _STEP + 1].date().isoformat() for text, index in zip(times, indices)}


def _trial(name: str = "a", *, level: float = 0.02, holding: int = 21, count: int = 36, last: int = 59, sha: str = "h1",
           none_at: int | None = None, benchmarks=("VWCE", "VUSA")) -> dict:
    times, ends = _grid(count, last)
    runs = {}
    for shift, benchmark in enumerate(benchmarks):
        series = {text: level + 0.002 * math.sin(1.3 * (index + shift)) for index, text in enumerate(times)}
        if none_at is not None and shift == 0:
            series[times[none_at]] = None
        runs[benchmark] = {"series": series, "rows_sha256": f"rows-{name}-{benchmark}-{count}"}
    return {"ranker": name, "top_n": 5, "holding": holding, "definition_sha256": sha, "times": times,
            "holdout_times": times[-math.ceil(count * 0.25):], "ends": ends, "runs": runs}


@pytest.fixture
def reads(monkeypatch) -> list:
    seen: list = []

    def series(run, times):
        seen.append(tuple(times))
        return [run["series"].get(text) for text in times]

    monkeypatch.setattr(service, "_s02_series", series)
    return seen


def _s02(root, trials: dict, *, release: bool = False, now: datetime = _NOW) -> dict:
    return service._s02_section(root, trials, window_years=3, release_holdout=release, now=now)


def _records(root, kind: str) -> list:
    with TransactionalStore(root, read_only=True) as store:
        return list(store.list(kind))


def test_s02_6_a_trial_is_registered_once_and_the_family_never_shrinks(tmp_path, reads) -> None:
    root = tmp_path / "root"
    first = _s02(root, {"a": _trial("a")})
    again = _s02(root, {"a": _trial("a")})
    (record,) = _records(root, "inference.trial")
    assert record.entity_id == "a" and record.revision == 1  # the same definition: no second write
    assert record.payload == {
        "trial_id": "a", "definition_sha256": "h1", "ranker": "a", "top_n": 5, "holding_period_sessions": 21,
        "benchmarks": ["VUSA", "VWCE"], "protocol_version": "s02-inference-v1", "registered_at": _NOW.isoformat(),
        "prospective_periods": 12,
    }
    assert first["family_size"] == again["family_size"] == 1
    with pytest.raises(service.InferenceLedgerError):
        _s02(root, {"a": _trial("a", sha="other")})  # a changed definition is a new trial id
    later = _s02(root, {"b": _trial("b")})
    assert later["family_size"] == 2 and set(later["trials"]) == {"b"}  # "a" is not in this run and still counts


def test_s02_7_a_default_run_reads_no_holdout_row(tmp_path, reads) -> None:
    trial = _trial("a")
    section = _s02(tmp_path / "root", {"a": trial})
    assert section["holdout"] == {"status": "sealed"} and section["status"] == "supported_on_development"
    assert _records(tmp_path / "root", "inference.stage_use") == []
    assert reads and not set(trial["holdout_times"]) & {text for call in reads for text in call}


def test_s02_7_a_release_run_reads_the_holdout_once_and_records_it(tmp_path, reads) -> None:
    root = tmp_path / "root"
    first = _s02(root, {"a": _trial("a")}, release=True)
    assert first["holdout"]["status"] == "supported" and first["status"] == "supported_retrospective"
    (record,) = _records(root, "inference.stage_use")
    assert record.payload["stage"] == "holdout" and record.payload["trial_id"] == "a"
    assert record.payload["result"] == first["holdout"] and len(record.payload["decision_times"]) == 9
    reads.clear()
    second = _s02(root, {"a": _trial("a")}, release=True)
    (same,) = _records(root, "inference.stage_use")
    assert second["holdout"] == first["holdout"] and same.revision == record.revision == 1
    assert not set(_trial("a")["holdout_times"]) & {text for call in reads for text in call}  # the record answers


def test_s02_7_an_overlapping_span_is_refused_for_another_trial_and_another_window(tmp_path, reads) -> None:
    root = tmp_path / "root"
    _s02(root, {"a": _trial("a")}, release=True)
    other = _s02(root, {"c": _trial("c")}, release=True)  # another trial, the same span
    assert other["holdout"] == {"status": "refused", "reason": "holdout_already_used"}
    assert other["status"] == "supported_on_development"
    longer = _s02(root, {"a": _trial("a", count=48)}, release=True)  # the same trial, a longer window: another span
    assert longer["holdout"] == {"status": "refused", "reason": "holdout_already_used"}
    assert len(_records(root, "inference.stage_use")) == 1


def test_s02_7_a_failed_development_stage_reads_no_holdout_row(tmp_path, reads) -> None:
    trial = _trial("n", level=-0.02)
    section = _s02(tmp_path / "root", {"n": trial}, release=True)
    assert section["status"] == "not_supported" and section["holdout"] == {"status": "sealed"}
    assert _records(tmp_path / "root", "inference.stage_use") == []
    assert not set(trial["holdout_times"]) & {text for call in reads for text in call}


def test_s02_8_the_embargo_drops_the_last_period_before_the_holdout() -> None:
    times, ends = _grid(36)
    holdout = tuple(times[-9:])
    development = service._s02_stage_times(times, holdout, ends)
    assert len(holdout) == 9 and len(development) == 26
    assert times[26] not in development and development == times[:26]
    assert ends[times[26]] >= holdout[0][:10] and ends[times[25]] < holdout[0][:10]  # strict "before"


_TEXT = {
    "not_evaluable": "Not evaluable: period_without_return:VWCE.",
    "supported_on_development": "Supported on development data only (exploratory).",
    "supported_retrospective": "Supported on reconstructed history; no authority.",
    "supported": "Supported.",
}
_FORBIDDEN = ("rejected", "confirmed", "proven", "significant")


def _assert_words(section: dict, status: str) -> None:
    assert section["status"] == status
    if status == "not_supported":
        assert section["text"].startswith("Not supported. The data could detect a mean excess return of ")
        assert section["text"].endswith(" per period.")
    else:
        assert section["text"] == _TEXT[status]
    assert not any(word in str(section).lower() for word in _FORBIDDEN)
    assert section["promotion_applied"] is False and section["rank_authority"] is False
    assert section["execution_allowed"] is False


def test_s02_9_every_status_has_its_text_and_the_flags_stay_false(tmp_path, reads) -> None:
    _assert_words(_s02(tmp_path / "a", {"x": _trial("x", none_at=3)}), "not_evaluable")
    _assert_words(_s02(tmp_path / "b", {"x": _trial("x", level=-0.02)}), "not_supported")
    _assert_words(_s02(tmp_path / "c", {"x": _trial("x")}), "supported_on_development")
    _assert_words(_s02(tmp_path / "d", {"x": _trial("x")}, release=True), "supported_retrospective")
    root = tmp_path / "e"
    _s02(root, {"x": _trial("x")}, release=True, now=_REGISTERED)
    _assert_words(_s02(root, {"x": _trial("x", count=48, last=71)}), "supported")


def test_s02_11_the_prospective_stage_waits_for_its_periods_and_tests_once(tmp_path, reads) -> None:
    root = tmp_path / "root"
    _s02(root, {"x": _trial("x")}, release=True, now=_REGISTERED)  # registered after period 59 of the grid
    pending = _s02(root, {"x": _trial("x", count=47, last=70)})  # 11 periods after the registration
    assert pending["prospective"] == {"status": "pending", "periods": 11, "required": 12}
    assert pending["status"] == "supported_retrospective"
    assert [item.payload["stage"] for item in _records(root, "inference.stage_use")] == ["holdout"]
    done = _s02(root, {"x": _trial("x", count=48, last=71)})  # 12 periods
    assert done["prospective"]["status"] == "supported" and done["prospective"]["level"] == 0.95
    assert done["status"] == "supported" and done["evidence_class"] == "prospective"
    uses = [item for item in _records(root, "inference.stage_use") if item.payload["stage"] == "prospective"]
    assert len(uses) == 1 and len(uses[0].payload["decision_times"]) == 12
    more = _s02(root, {"x": _trial("x", count=50, last=73)})  # 14 periods: the first 12 are the test
    again = [item for item in _records(root, "inference.stage_use") if item.payload["stage"] == "prospective"]
    assert more["prospective"] == done["prospective"] and len(again) == 1 and again[0].revision == 1


def test_s02_11_trials_with_overlapping_prospective_spans_share_the_level(tmp_path, reads) -> None:
    root = tmp_path / "root"
    _s02(root, {"x": _trial("x"), "y": _trial("y", level=0.001)}, release=True, now=_REGISTERED)
    section = _s02(root, {"x": _trial("x", count=48, last=71), "y": _trial("y", level=0.001, count=48, last=71)})
    assert section["selected_trial"] == "x" and section["prospective"]["level"] == 0.975


def test_s02_12_only_a_passed_prospective_stage_gives_supported(tmp_path, reads) -> None:
    root = tmp_path / "root"
    retrospective = _s02(root, {"x": _trial("x")}, release=True)
    assert retrospective["status"] == "supported_retrospective"
    assert retrospective["evidence_class"] == "reconstructed_point_in_time"
    assert retrospective["prospective"]["status"] == "pending"  # registered after every period of this grid: none yet


def test_e10_1_a_negative_trial_stays_in_the_report_and_a_reversed_one_is_a_new_trial(tmp_path, reads) -> None:
    root = tmp_path / "root"
    negative = _s02(root, {"neg": _trial("neg", level=-0.02)})
    assert negative["status"] == "not_supported" and negative["selected_trial"] == "neg"
    for item in negative["development_adjusted"]["benchmarks"].values():
        assert item["lower"] < 0 and item["mde"] > 0
    both = _s02(root, {"neg": _trial("neg", level=-0.02), "rev": _trial("rev", level=0.02)})
    assert set(both["trials"]) == {"neg", "rev"} and both["selected_trial"] == "rev"
    assert both["trials"]["neg"]["development"]["status"] == "not_supported"
    assert _records(root, "inference.stage_use") == [] and both["holdout"] == {"status": "sealed"}


def test_s02_integration_a_default_report_registers_the_family_and_seals_every_holdout(tmp_path, monkeypatch) -> None:
    world = _world(tmp_path)
    window = _report(world, monkeypatch)["windows"][0]
    section = window["sections"]["inference_s02"]
    assert section["version"] == "s02-inference-v1" and section["window_years"] == 1
    assert section["family_size"] == len(_records(world["root"], "inference.trial")) >= 2
    assert {"s01_n1_h20", "s01_n1_h60"} <= set(section["trials"])
    assert section["holdout"] == {"status": "sealed"} and _records(world["root"], "inference.stage_use") == []
    assert section["promotion_applied"] is False and section["rank_authority"] is False and section["execution_allowed"] is False
    for variant in window["sections"]["target_strategy_s01"]["variants"].values():
        for part in variant["benchmarks"].values():
            assert all(item["status"] == "sealed" for item in part["holdout"].values())  # S-02 alone releases a holdout


# ---------------------------------------------------------------- T-L13 (AUD-042): limits and pins

def test_l13_1_the_section_states_the_limits_of_its_inference(tmp_path, reads) -> None:
    limits = _s02(tmp_path / "root", {"a": _trial("a")})["limits"]
    assert limits == {
        "dependence_model": "ar1_on_non_overlapping_periods",
        "not_covered": ["dependence_beyond_lag_1", "skewness_below_minus_1"],
        "cost_basis": "round_trip_cost_on_every_position_every_period",
        "benchmark_return_basis": "adjusted_close_total_return",
    }


def test_l13_1_the_cost_basis_is_the_one_of_the_s01_section(tmp_path, monkeypatch) -> None:
    window = _report(_world(tmp_path), monkeypatch)["windows"][0]["sections"]
    assert window["inference_s02"]["limits"]["cost_basis"] == window["target_strategy_s01"]["cost_basis"]


def test_l13_2_select_trial_ranks_by_the_annualised_bound() -> None:  # pin (AUD-042.b)
    from etf_cockpit.validation.inference import select_trial

    def claim(bound):
        return {"status": "supported" if bound > 0 else "not_supported", "joint_lower": bound}

    holding = {"short": 21, "long": 63, "other": 21}
    assert select_trial({"short": claim(-0.004), "long": claim(-0.010)}, holding) == "long"  # -4.8 % against -4.0 % a year
    assert select_trial({"short": claim(0.004), "long": claim(0.010)}, holding) == "short"  # 0.048 against 0.040
    for sign, winner in ((1, "other"), (-1, "short")):  # equal H: the larger bound wins, for both signs
        assert select_trial({"short": claim(sign * 0.004), "other": claim(sign * 0.006)}, holding) == winner


def test_l13_3_a_benchmark_return_is_the_adjusted_close_total_return() -> None:  # pin (AUD-042.d)
    sessions = pd.bdate_range("2024-01-02", periods=6)
    prices = pd.DataFrame({
        "instrument_id": "BENCH", "date": sessions.date.astype(str), "known_at": [f"{day.date()}T23:59:00Z" for day in sessions],
        "close": 100.0, "adjusted_close": [99.0, 98.0, 99.0, 100.0, 100.0, 100.0],  # a dividend lowers the early adjusted close
    })
    frame = rv.forward_comparator_frame(prices, "BENCH", ["2024-01-02T23:59:59Z"], 2, execution_delay_sessions=1)
    assert frame["net_return"].tolist() == pytest.approx([100.0 / 98.0 - 1.0], abs=1e-12)
    assert frame["net_return"].iloc[0] == pytest.approx(0.020408163265, abs=1e-11)
