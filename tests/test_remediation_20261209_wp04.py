"""WP04 remediation (2026-12-09): earnings and SEC point-in-time evidence (T-B01, T-B03, T-B02, T-C07)."""

from __future__ import annotations

import dataclasses
from datetime import datetime, timezone
import json
from pathlib import Path
import random

import pandas as pd
import pytest

UTC = timezone.utc


# ----- T-B01: an 8-K Item 2.02 proves a quarter only as the latest period it names; the earliest wins -----------

def _receipt_of(releases, period_ends, *, quarter_end="2025-06-30", quarter_filed="2025-08-05"):
    """``releases``: (accession, form, filed, accepted); returns the five values of ``_receipt``."""
    from etf_cockpit.data.earnings_surprise import _receipt

    acceptances = {accn: {"accepted": accepted, "filed": filed} for accn, _form, filed, accepted in releases}
    acceptances["q"] = {"accepted": f"{quarter_filed}T14:00:00+00:00", "filed": quarter_filed}
    quarter = {"end": quarter_end, "filed": quarter_filed, "accn": "q", "known": datetime.fromisoformat(f"{quarter_filed}T14:00:00+00:00")}
    tables = [{"accessionNumber": [r[0] for r in releases], "form": [r[1] for r in releases], "items": ["2.02"] * len(releases)}]
    return _receipt(quarter, tables, acceptances, period_ends)


_REL_JUL24 = ("a2", "8-K", "2025-07-24", "2025-07-24T20:05:00+00:00")
_REL_JUL10 = ("a1", "8-K", "2025-07-10", "2025-07-10T20:05:00+00:00")


def test_b01_1_a_release_that_names_only_the_prior_quarter_is_not_the_receipt() -> None:
    assert _receipt_of([_REL_JUL24], {"a2": ("2025-03-31",)})[2] == "periodic filing"


def test_b01_2_a_release_whose_latest_named_period_is_the_quarter_is_the_receipt() -> None:
    accepted, _gate, source, accn, count = _receipt_of([_REL_JUL24], {"a2": ("2024-06-30", "2025-06-30")})
    assert (source, accn, count) == ("8-K item 2.02", "a2", 1)
    assert accepted == datetime(2025, 7, 24, 20, 5, tzinfo=UTC)


def test_b01_3_the_earliest_proving_release_wins_and_the_count_is_reported() -> None:
    accepted, _gate, source, accn, count = _receipt_of([_REL_JUL24, _REL_JUL10], {"a1": ("2025-06-30",), "a2": ("2025-06-30",)})
    assert (accepted, source, accn, count) == (datetime(2025, 7, 10, 20, 5, tzinfo=UTC), "8-K item 2.02", "a1", 2)


def test_b01_4_a_late_periodic_filing_does_not_take_the_next_quarters_release() -> None:
    # Q1 10-Q filed late (2025-08-20); the Q2 release of 2025-07-24 names Q1 only as a comparison period.
    result = _receipt_of([_REL_JUL24], {"a2": ("2025-03-31", "2025-06-30")}, quarter_end="2025-03-31", quarter_filed="2025-08-20")
    assert result[2] == "periodic filing" and result[3] is None and result[4] == 0


def test_b01_5_an_amended_release_is_not_a_receipt() -> None:
    amended = ("a2", "8-K/A", "2025-07-24", "2025-07-24T20:05:00+00:00")
    assert _receipt_of([amended], {"a2": ("2025-06-30",)})[2] == "periodic filing"


def _two_release_case():
    """The `_case()` issuer with a second item 2.02 release for 2022Q1, filed a day after the first."""
    from tests.test_earnings_surprise import _case, _release_q1

    facts, submissions = _case()
    recent = submissions["filings"]["recent"]
    for column, value in (("accessionNumber", "8-K-2022-Q1-B"), ("filingDate", "2022-04-29"),
                          ("acceptanceDateTime", "2022-04-29T20:05:00Z"), ("form", "8-K"), ("items", "2.02")):
        recent[column].append(value)
    first = _release_q1()
    second = type(first)("8-K-2022-Q1-B", "8-K", first.issuer_cik, "2022-04-29", datetime(2022, 4, 29, 20, 5, tzinfo=UTC),
                         ("2.02",), (), "unavailable", "no_explicit_release_time", "cd" * 32, period_ends=("2022-03-31",))
    return facts, submissions, [second, first]


def _events(facts, submissions, eight_ks):
    from etf_cockpit.data.earnings_surprise import compute_earnings_events
    from tests.test_earnings_surprise import _prices

    prices, benchmark = _prices()
    return compute_earnings_events("ZZA", facts, submissions, prices, benchmark, country="US", eight_ks=eight_ks)


def test_b01_3_the_event_reports_the_number_of_proving_releases() -> None:
    facts, submissions, eight_ks = _two_release_case()
    events = {e["quarter_end"]: e for e in _events(facts, submissions, eight_ks)["events"]}
    q1 = events["2022-03-31"]
    assert q1["receipt_source"] == "8-K item 2.02" and q1["sec_receipt_time"] == "2022-04-28T20:05:00+00:00"
    assert (q1["receipt_candidates"], q1["receipt_ambiguity"]) == (2, "multiple_item_2_02_releases")
    other = events["2021-12-31"]
    assert (other["receipt_candidates"], other["receipt_ambiguity"]) == (0, None)


def test_b01_7_the_events_do_not_depend_on_the_row_order_of_the_submissions() -> None:
    facts, submissions, eight_ks = _two_release_case()
    expected = _events(facts, submissions, eight_ks)
    assert {e["quarter_end"]: e["receipt_source"] for e in expected["events"]}["2022-03-31"] == "8-K item 2.02"
    recent = submissions["filings"]["recent"]
    rng = random.Random(7)
    for _ in range(5):
        order = list(range(len(recent["accessionNumber"])))
        rng.shuffle(order)
        shuffled = {"filings": {"recent": {column: [values[i] for i in order] for column, values in recent.items()}}}
        assert _events(facts, shuffled, list(reversed(eight_ks))) == expected


def test_b01_6_a_stored_8k_row_without_period_evidence_is_parsed_again_as_revision_2(tmp_path: Path, monkeypatch) -> None:
    from etf_cockpit.application import sec_evidence_refresh as ser
    from etf_cockpit.data.bitemporal import BitemporalStore
    from etf_cockpit.data.sec_filing_documents import EightKFiling
    from tests.test_sec_evidence_refresh import ACC_8K, NOW, _sec_documents, _setup

    config, _fake, provider = _setup(tmp_path, _sec_documents((
        (ACC_8K, "8-K", "2026-07-30", "2026-07-30T20:15:00.000Z", "2.02,9.01", "ex991.htm"),)))
    receipt = datetime(2026, 7, 30, 20, 15, tzinfo=UTC)
    filing = EightKFiling(ACC_8K, "8-K", "0000777001", "2026-07-30", receipt, ("2.02", "9.01"), (),
                          "unavailable", "no_explicit_release_time", "ab" * 32, period_ends=("2026-06-30",))
    old = {key: value for key, value in json.loads(json.dumps(dataclasses.asdict(filing), default=str)).items()
           if key != "period_ends"}
    with BitemporalStore(tmp_path) as ledger:  # a row stored before REAUDIT-004: no period evidence
        ledger.record_observation(
            dataset_id=ser.EIGHT_K_DATASET, entity_id="ZZA", stable_id=ACC_8K, value=old, source_id="sec_8k",
            source_checksum="ab" * 32, revision=1, valid_from=receipt, published_at=receipt, observed_at=receipt,
            available_at=receipt, run_id="old", availability_confidence="exact")
    parsed: list[str] = []
    monkeypatch.setattr(ser, "find_spec", lambda _name: object())
    monkeypatch.setattr(ser, "_documents_parser", lambda: None)
    monkeypatch.setattr(ser, "_ownership_parser", lambda: None)
    monkeypatch.setattr(ser, "fetch_8k", lambda _provider, _cik, accession, **_kw: parsed.append(accession) or filing)

    ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=NOW)
    assert parsed == [ACC_8K]
    with BitemporalStore(tmp_path) as ledger:
        rows = sorted(ledger.observations(ser.EIGHT_K_DATASET, entity_id="ZZA"), key=lambda o: o.revision)
    assert [row.revision for row in rows] == [1, 2]
    assert "period_ends" not in rows[0].value and rows[1].value["period_ends"] == ["2026-06-30"]
    assert datetime.fromisoformat(rows[1].revised_at) == NOW and datetime.fromisoformat(rows[1].available_at) == receipt

    ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=NOW)
    assert parsed == [ACC_8K]  # the revision-2 row carries period evidence: never parsed again


# ----- T-B03: period identity, Q4 vintage and unknown filing time in quarter selection ----------------------

def _revenue_facts(*rows):
    """``rows``: (start, end, value, accession, filed) as one us-gaap Revenues companyfacts payload."""
    return {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [
        {"start": start, "end": end, "val": value, "accn": accn, "filed": filed} for start, end, value, accn, filed in rows]}}}}}


def _stamps(**filings):
    """acceptance index: accession -> (filed date, acceptance time of day UTC); a None time is an unstamped filing."""
    return {accn: {"filed": filed, "accepted": f"{filed}T{clock}+00:00"} for accn, (filed, clock) in filings.items() if clock}


def _quarters_of(rows, acceptances=None):
    from etf_cockpit.data.earnings_surprise import _quarters

    return _quarters(_revenue_facts(*rows), acceptances or {})


_PRIOR_Q = ("2024-10-01", "2024-12-31", 90, "p", "2025-02-01")  # the fact that ends the day before 2025-01-01
_Q_A = ("2025-01-01", "2025-03-31", 100, "x", "2025-05-01")
_Q_B = ("2025-01-08", "2025-03-31", 92, "y", "2025-05-02")


@pytest.mark.parametrize("reverse", [False, True], ids=["a_then_b", "b_then_a"])
def test_b03_1_two_quarters_with_one_end_keep_the_one_that_continues_the_fiscal_calendar(reverse) -> None:
    rows = [_PRIOR_Q, _Q_A, _Q_B]
    quarters, ambiguous = _quarters_of(rows[::-1] if reverse else rows)
    assert {q["end"]: q["val"] for q in quarters}["2025-03-31"] == 100
    assert "2025-03-31" not in ambiguous


def test_b03_2_two_quarters_that_both_continue_the_calendar_are_omitted_and_listed() -> None:
    other_prior = ("2024-10-08", "2025-01-07", 85, "o", "2025-02-02")  # a fact ending 2025-01-07
    rows = [_PRIOR_Q, other_prior, _Q_A, _Q_B]
    quarters, ambiguous = _quarters_of(rows)
    assert "2025-03-31" not in {q["end"] for q in quarters} and ambiguous == ["2025-03-31"]
    from etf_cockpit.data.earnings_surprise import compute_earnings_events

    result = compute_earnings_events("ZZA", _revenue_facts(_Q_A, _Q_B, _PRIOR_Q, other_prior), {}, pd.DataFrame(), pd.DataFrame(), country="US")
    assert result["ambiguous_quarters"] == ["2025-03-31"]


def test_b03_3_a_53_week_year_has_four_quarters_and_no_ambiguity() -> None:
    rows = [("2025-01-01", "2025-04-01", 10, "q1", "2025-05-01"), ("2025-04-02", "2025-07-01", 11, "q2", "2025-08-01"),
            ("2025-07-02", "2025-09-30", 12, "q3", "2025-11-01"), ("2025-10-01", "2026-01-06", 13, "q4", "2026-02-10")]  # 91, 91, 91, 98 days
    quarters, ambiguous = _quarters_of(rows)
    assert [q["val"] for q in quarters] == [10, 11, 12, 13] and ambiguous == []


_FY = ("2024-01-01", "2024-12-31", 1200, "fy", "2025-02-20")
_NINE = ("2024-01-01", "2024-09-30", 850, "q3", "2024-11-05")


def test_b04_1_the_ninth_month_leg_is_the_latest_version_filed_before_the_annual_report() -> None:
    quarters, _ = _quarters_of([_FY, _NINE, ("2024-01-01", "2024-09-30", 900, "q3a", "2024-12-10")])  # a 10-Q/A
    assert {q["end"]: q["val"] for q in quarters}["2024-12-31"] == 300


def test_b04_2_a_restated_ninth_month_figure_of_the_next_year_is_not_the_original_cycle() -> None:
    quarters, _ = _quarters_of([_FY, _NINE, ("2024-01-01", "2024-09-30", 900, "q3b", "2025-11-04")])
    assert {q["end"]: q["val"] for q in quarters}["2024-12-31"] == 350


def test_b04_4_a_direct_fourth_quarter_fact_is_used_without_subtraction() -> None:
    quarters, _ = _quarters_of([_FY, _NINE, ("2024-10-01", "2024-12-31", 310, "q4", "2025-02-20")])
    assert {q["end"]: q["val"] for q in quarters}["2024-12-31"] == 310


_NO_Q4 = {"us-gaap:Revenues": {"unit": "USD", "kind": "duration", "q4_additive": True}}


@pytest.mark.parametrize("as_of", ["2025-03-01", "2025-12-01", "2026-03-01"])
def test_b04_3_the_derived_q4_uses_both_legs_of_one_reporting_cycle(as_of) -> None:
    from etf_cockpit.data.sec_pit_facts import select_facts

    def row(start, end, fp, value, accn, filed):
        return {"start": start, "end": end, "fp": fp, "val": value, "accn": accn, "filed": filed}

    rows = [row("2024-01-01", "2024-09-30", "Q3", 90, "n1", "2024-11-05"), row("2024-01-01", "2024-12-31", "FY", 120, "f1", "2025-02-20"),
            row("2024-01-01", "2024-09-30", "Q3", 110, "n2", "2025-11-04"), row("2024-01-01", "2024-12-31", "FY", 140, "f2", "2026-02-19")]
    payload = {"facts": {"us-gaap": {"Revenues": {"units": {"USD": rows}}}}}
    selected = select_facts(payload, as_of, specs=_NO_Q4)
    (q4,) = [r for r in selected if r["fp"] == "Q4"]
    assert q4["val"] == 30


def test_b04_3_two_ninth_month_versions_of_one_filing_with_different_values_give_no_q4() -> None:
    from etf_cockpit.data.sec_pit_facts import select_facts

    rows = [{"start": "2024-01-01", "end": "2024-09-30", "fp": "Q3", "val": value, "accn": accn, "filed": "2024-11-05"}
            for value, accn in ((90, "n1"), (91, "n2"))]
    rows.append({"start": "2024-01-01", "end": "2024-12-31", "fp": "FY", "val": 120, "accn": "f1", "filed": "2025-02-20"})
    skipped: dict = {}
    selected = select_facts({"facts": {"us-gaap": {"Revenues": {"units": {"USD": rows}}}}}, "2025-03-01", specs=_NO_Q4, skipped=skipped)
    assert not [r for r in selected if r["fp"] == "Q4"] and skipped["conflicting_values_same_filing"] >= 1


def test_b05_1_a_filing_without_acceptance_time_does_not_win_a_same_day_tie() -> None:
    stamps = _stamps(a=("2025-04-30", "10:00:00"))
    quarters, ambiguous = _quarters_of([("2025-01-01", "2025-03-31", 100, "z", "2025-04-30"),
                                        ("2025-01-01", "2025-03-31", 100, "a", "2025-04-30")], stamps)
    (quarter,) = quarters
    assert quarter["accn"] == "a" and quarter["known"] == datetime(2025, 4, 30, 10, tzinfo=UTC) and ambiguous == []


def test_b05_2_an_unordered_same_day_filing_with_another_value_makes_the_period_ambiguous() -> None:
    stamps = _stamps(a=("2025-04-30", "10:00:00"))
    quarters, ambiguous = _quarters_of([("2025-01-01", "2025-03-31", 100, "z", "2025-04-30"),
                                        ("2025-01-01", "2025-03-31", 90, "a", "2025-04-30")], stamps)
    assert quarters == [] and ambiguous == ["2025-03-31"]


def test_b03_quarters_do_not_depend_on_the_row_order() -> None:
    rows = [_PRIOR_Q, _Q_A, _Q_B, _FY, _NINE, ("2024-01-01", "2024-09-30", 900, "q3a", "2024-12-10"),
            ("2025-01-01", "2025-03-31", 100, "z", "2025-05-01")]
    expected = _quarters_of(rows)
    rng = random.Random(11)
    for _ in range(8):
        shuffled = rows[:]
        rng.shuffle(shuffled)
        assert _quarters_of(shuffled) == expected


# ----- T-B02: corrected and withdrawn earnings features are appended at their knowledge time ---------------

_RECEIPT = "2025-07-24T20:05:00+00:00"
_ANNOUNCED = "2025-07-24T19:55:00+00:00"
_REVISED = datetime(2026, 12, 10, 8, tzinfo=UTC)


def _feature_name() -> str:
    from etf_cockpit.data.earnings_surprise import FEATURES

    return FEATURES[0]


def _event(value, *, exact=True, announced=_ANNOUNCED):
    result = ({"status": "unavailable", "reason": "seasonal_pair_missing"} if value is None
              else {"status": "available", "value": value, "available_at": "2025-07-25T00:00:00+00:00", "inputs": {"n": 6}})
    return {"quarter_end": "2025-06-30", "sec_receipt_time": _RECEIPT, "exact_acceptance": exact,
            "public_announcement_time": announced, "features": {_feature_name(): result}}


def _record(store, value, *, revised_at=_REVISED, run_id="r", **kw):
    from etf_cockpit.data.earnings_surprise import record_earnings_events

    record_earnings_events(store, "ZZA", [_event(value, **kw)], run_id=run_id, revised_at=revised_at)


def _stored(store):
    from etf_cockpit.data.earnings_surprise import DATASET_ID

    return sorted(store.observations(DATASET_ID, entity_id="ZZA"), key=lambda o: o.revision)


def _frame(store, tmp_path):
    from etf_cockpit.data.earnings_surprise import earnings_information_features
    from etf_cockpit.features.feature_store import LocalFeatureStore

    return earnings_information_features(store, LocalFeatureStore(tmp_path), "ZZA")


def _known_at(frame, stamp):
    """The feature value of the latest frame row available at ``stamp``."""
    rows = frame[frame["available_at"].map(datetime.fromisoformat) <= datetime.fromisoformat(stamp)]
    return rows[_feature_name()].iloc[-1] if len(rows) else None


def test_b02_1_a_changed_value_is_appended_as_a_revision_at_the_revision_time(tmp_path: Path) -> None:
    from etf_cockpit.data.bitemporal import BitemporalStore

    with BitemporalStore(tmp_path / "ledger") as store:
        _record(store, 1.8, revised_at=None)
        _record(store, 0.7)
        rows = _stored(store)
        frame = _frame(store, tmp_path)
    assert [r.revision for r in rows] == [1, 2] and rows[1].value["value"] == 0.7
    assert datetime.fromisoformat(rows[1].available_at) == _REVISED
    assert _known_at(frame, "2026-12-09T00:00:00+00:00") == 1.8 and _known_at(frame, "2026-12-11T00:00:00+00:00") == 0.7


def test_b02_2_a_changed_value_without_a_revision_time_appends_nothing(tmp_path: Path) -> None:
    from etf_cockpit.data.bitemporal import BitemporalStore

    with BitemporalStore(tmp_path / "ledger") as store:
        _record(store, 1.8, revised_at=None)
        _record(store, 0.7, revised_at=None)
        assert [r.revision for r in _stored(store)] == [1]


def test_b02_3_a_feature_that_is_no_longer_available_is_withdrawn_at_the_revision_time(tmp_path: Path) -> None:
    from etf_cockpit.data.bitemporal import BitemporalStore

    with BitemporalStore(tmp_path / "ledger") as store:
        _record(store, 1.8, revised_at=None)
        _record(store, None)
        _record(store, None, run_id="again")  # idempotent: the withdrawn row is not withdrawn twice
        rows = _stored(store)
        frame = _frame(store, tmp_path)
    assert [(r.revision, r.status) for r in rows] == [(1, "active"), (2, "retracted")]
    assert datetime.fromisoformat(rows[1].available_at) == _REVISED
    assert _known_at(frame, "2026-12-09T00:00:00+00:00") == 1.8
    assert pd.isna(_known_at(frame, "2026-12-11T00:00:00+00:00"))


def test_b02_4_an_identical_recomputation_appends_nothing(tmp_path: Path) -> None:
    from etf_cockpit.data.bitemporal import BitemporalStore

    with BitemporalStore(tmp_path / "ledger") as store:
        _record(store, 1.8, revised_at=None)
        _record(store, 1.8)
        _record(store, 1.8, run_id="second")
        assert [r.revision for r in _stored(store)] == [1]


def test_b02_5_an_equal_value_with_better_availability_evidence_is_a_revision(tmp_path: Path) -> None:
    from etf_cockpit.data.bitemporal import BitemporalStore

    with BitemporalStore(tmp_path / "ledger") as store:
        _record(store, 1.8, exact=False, revised_at=None)
        _record(store, 1.8, exact=True)
        rows = _stored(store)
    assert [(r.revision, r.availability_confidence) for r in rows] == [(1, "inferred"), (2, "exact")]


def test_b02_6_a_withdrawn_feature_that_returns_is_a_new_revision_not_before_the_revision_time(tmp_path: Path) -> None:
    from etf_cockpit.data.bitemporal import BitemporalStore

    later = datetime(2026, 12, 17, 8, tzinfo=UTC)
    with BitemporalStore(tmp_path / "ledger") as store:
        _record(store, 1.8, revised_at=None)
        _record(store, None)
        _record(store, 1.8, revised_at=later, run_id="back")
        rows = _stored(store)
        frame = _frame(store, tmp_path)
    assert [(r.revision, r.status) for r in rows] == [(1, "active"), (2, "retracted"), (3, "active")]
    assert datetime.fromisoformat(rows[2].available_at) >= later
    assert pd.isna(_known_at(frame, "2026-12-11T00:00:00+00:00")) and _known_at(frame, "2026-12-18T00:00:00+00:00") == 1.8


def test_b05_3_the_feature_frame_carries_the_availability_confidence(tmp_path: Path) -> None:
    from etf_cockpit.data.bitemporal import BitemporalStore

    with BitemporalStore(tmp_path / "inferred") as store:
        _record(store, 1.8, exact=False, revised_at=None)
        frame = _frame(store, tmp_path)
    assert list(frame["availability_confidence"]) == ["inferred"]
    with BitemporalStore(tmp_path / "exact") as store:
        _record(store, 1.8, revised_at=None)
        assert list(_frame(store, tmp_path)["availability_confidence"]) == ["exact"]


# ----- T-C07: revenue surprise with seasonal drift ---------------------------------------------------------

def _seasonal_quarters(differences, *, late=()):
    """Quarters whose year-over-year differences are ``differences`` for positions 4 onwards."""
    from datetime import date, timedelta

    ends = [date(2020 + (3 + 3 * p) // 12, (3 + 3 * p) % 12 + 1, 1) - timedelta(days=1) for p in range(4 + len(differences))]
    values = [1000.0] * 4
    for difference in differences:
        values.append(values[-4] + difference)
    return [{"end": end.isoformat(), "val": value, "known": datetime(2030, 1, 1, tzinfo=UTC) if p in late else datetime(2024, 1, 1, tzinfo=UTC)}
            for p, (end, value) in enumerate(zip(ends, values))]


_HISTORY = (98, 99, 100, 100, 101, 102)


def _drift_sue(history, current, **kw):
    from etf_cockpit.data.earnings_surprise import _sue

    quarters = _seasonal_quarters([*history, current], **kw)
    return _sue(quarters, len(quarters) - 1, datetime(2025, 1, 1, tzinfo=UTC))


def test_c07_1_expected_seasonal_growth_is_not_a_surprise() -> None:
    assert _drift_sue(_HISTORY, 100)["value"] == pytest.approx(0.0, abs=1e-12)
    assert _drift_sue(_HISTORY, 103)["value"] == pytest.approx(3 / 2 ** 0.5, rel=1e-12)


def test_c07_2_the_unavailable_reasons_are_unchanged() -> None:
    assert _drift_sue((100,) * 6, 103)["reason"] == "zero_seasonal_dispersion"
    assert _drift_sue(_HISTORY[:5], 103)["reason"] == "fewer_than_6_seasonal_differences"


def test_c07_4_a_history_quarter_known_at_or_after_the_receipt_is_not_in_the_history() -> None:
    history = (*_HISTORY, 5)  # the quarter of the last difference (position 10) is known after the receipt
    result = _drift_sue(history, 103, late={10})
    assert result["status"] == "available" and result["inputs"]["n_differences"] == 6
    assert result["value"] == pytest.approx(3 / 2 ** 0.5, rel=1e-12)


def test_c07_3_the_refresh_records_the_v2_feature_and_the_reader_ignores_the_old_one(tmp_path: Path) -> None:
    from etf_cockpit.application import sec_evidence_refresh as ser
    from etf_cockpit.data.bitemporal import BitemporalStore
    from etf_cockpit.data.earnings_surprise import DATASET_ID, FEATURES
    from tests.test_sec_evidence_refresh import NOW, _REVENUE, _sec_documents, _setup

    assert FEATURES == ("sue_revenue_v2", "filing_reaction_3s")
    receipt = "2026-08-05T14:00:00+00:00"
    with BitemporalStore(tmp_path) as ledger:  # a row of the old definition, as stored before this task
        ledger.record_observation(
            dataset_id=DATASET_ID, entity_id="ZZA", stable_id="2026-06-30:sue_revenue", source_id="sec_receipt",
            source_checksum="ab" * 32, revision=1, valid_from=receipt, published_at=receipt, observed_at=receipt,
            available_at=receipt, run_id="old", availability_confidence="exact",
            value={"feature": "sue_revenue", "value": 999.0, "event_key": "2026-06-30", "event_definition": "sec_receipt",
                   "sec_receipt_time": receipt, "public_announcement_time": "unavailable", "pit_grade": "observed", "inputs": {}})
    config, _fake, provider = _setup(tmp_path, _sec_documents())
    ser.refresh_sec_evidence(config, root=tmp_path, provider=provider, now=NOW)
    with BitemporalStore(tmp_path) as ledger:
        features = {(o.value["event_key"], o.value["feature"]) for o in ledger.observations(DATASET_ID, entity_id="ZZA")}
    assert ("2026-06-30", "sue_revenue") in features and ("2026-06-30", "sue_revenue_v2") in features

    def drift(i):
        import statistics

        history = [_REVENUE[j] - _REVENUE[j - 4] for j in range(max(4, i - 8), i)]
        return (_REVENUE[i] - _REVENUE[i - 4] - statistics.fmean(history)) / statistics.stdev(history)

    value, _detail, reason = ser.sue_revenue_feature(tmp_path, "ZZA", NOW)
    assert reason is None and value == pytest.approx(drift(13)) and value != 999.0
