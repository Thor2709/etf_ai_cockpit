"""Remediation of 2026-12-09, work package WP01 (tasks T-A03, T-A01, T-A16a, T-J08a; stage 2: T-A02, T-A06, T-A15a, T-B09)."""

from __future__ import annotations

import copy
import json
import math
import random
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from statistics import NormalDist

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from etf_cockpit.analysis import stock_metrics as sm
from etf_cockpit.analysis import stock_universe as su
from etf_cockpit.analysis import stock_evidence as se
from etf_cockpit.analysis.formula_registry import FORMULA_REGISTRY
from etf_cockpit.analysis.stock_evidence import (
    MarketInputs,
    _Builder,
    build_stock_evidence,
)
from etf_cockpit.data import stock_fundamentals as store
from etf_cockpit.data import stock_sources as src
from etf_cockpit.data.stock_fundamentals import load_stock_config
from tests.test_stock_evidence import _evidence, _market
from tests.test_stock_evidence import _period as _fixture_period
from tests.test_stock_sources import _companyfacts, _fact, _frame as _yf_frame, _ticker
from tests.test_stock_metrics import BENEISH as _BENEISH_M, CUR as _BENEISH_CUR, PREV as _BENEISH_PREV

UTC = timezone.utc
DECISION = datetime(2026, 10, 9, 12, 0, tzinfo=UTC)
CONFIG = load_stock_config()
ZERO_CLAIMS = {"total_assets": 1000.0, "total_liabilities": 600.0, "equity_parent": 400.0, "minority_interest": 0.0}


def _period(year: int, **overrides) -> sm.Period:
    """The shared fixture; an override of None leaves the tag out (a tag that the balance does not report)."""

    period = _fixture_period(year, **overrides)
    return replace(period, values={name: value for name, value in period.values.items() if value is not None})


def _builder(periods, market) -> _Builder:
    return _Builder("T", periods, DECISION, market, None, CONFIG, None, None)


def _metrics(periods, price: float = 100.0, **market):
    return _evidence(periods, _market(price, **market)).metrics


def _fy(**overrides):
    return [_period(2025, **overrides)]


def _window(period: sm.Period, currency: str = "EUR") -> sm.Window:
    return sm.Window("FY", period.period_end, (period,), currency, period.known_at)


def _quarter(end: str, known: str, **overrides) -> sm.Period:
    return replace(_period(2025, **overrides), period_end=date.fromisoformat(end), period_type="Q",
                   known_at=datetime.fromisoformat(known).replace(tzinfo=UTC))


# ----- A-03: split-consistent share basis in history P/E; split evidence starts at the first stored bar ---------------

def _history_period() -> sm.Period:
    return _period(2025, net_income_parent=100.0, shares_outstanding=100.0, known="2026-02-15")


def test_a03_1_history_pe_is_constant_across_a_forward_split() -> None:
    market = _market(splits=((date(2026, 4, 15), 2.0),), splits_evidenced_from=date(2024, 1, 2))
    builder = _builder([_history_period()], market)
    assert builder._pe_at(date(2026, 3, 31), 100.0) == pytest.approx(100.0, rel=1e-12, abs=1e-12)
    assert builder._pe_at(date(2026, 5, 29), 50.0) == pytest.approx(100.0, rel=1e-12, abs=1e-12)


def test_a03_2_history_pe_is_constant_across_a_reverse_split() -> None:
    market = _market(splits=((date(2026, 4, 15), 0.2),), splits_evidenced_from=date(2024, 1, 2))
    builder = _builder([_history_period()], market)
    assert builder._pe_at(date(2026, 3, 31), 10.0) == pytest.approx(10.0, rel=1e-12, abs=1e-12)
    assert builder._pe_at(date(2026, 5, 29), 50.0) == pytest.approx(10.0, rel=1e-12, abs=1e-12)


def _frame(first: str, rows: int, *, split_on: dict[str, float] | None = None) -> pd.DataFrame:
    days = pd.bdate_range(first, periods=rows)
    ratios = [float((split_on or {}).get(str(day.date()), 0.0)) for day in days]
    return pd.DataFrame({"date": days, "stock_splits": ratios, "actions_evidenced": [True] * rows})


def _market_cap_of(period_end: date, events: dict[str, object]) -> sm.Metric:
    base = _period(2023, known="2024-02-15")
    period = sm.Period(period_end, "FY", base.known_at, "EUR", "sec_edgar", dict(base.values), field_sources={"shares_outstanding": "sec_dei"})
    market = MarketInputs(price=50.0, price_currency="EUR", price_date=date(2024, 2, 29), splits=events["splits"], splits_evidenced_from=events["splits_evidenced_from"])  # type: ignore[arg-type]
    return build_stock_evidence("T", [period], datetime(2024, 3, 1, 12, 0, tzinfo=UTC), market, None, CONFIG).metrics["market_cap"]


def test_a03_3_split_evidence_starts_at_the_first_stored_bar_and_older_share_counts_are_unavailable() -> None:
    events = su._split_events(_frame("2024-01-02", 10))
    assert events["splits_evidenced_from"] == date(2024, 1, 2)
    metric = _market_cap_of(date(2023, 12, 31), events)
    assert metric.value is None
    assert "split history is not evidenced" in (metric.reason or "")


def test_a03_4_a_share_count_dated_on_the_first_bar_keeps_market_cap() -> None:
    events = su._split_events(_frame("2024-01-02", 10))
    assert _market_cap_of(date(2024, 1, 2), events).available


def test_a03_5_history_pe_is_constant_for_any_sequence_of_evidenced_splits() -> None:
    rng = random.Random(20261209)
    for _ in range(40):
        count = rng.randint(1, 4)
        days = sorted(rng.sample(range(5, 160), count))
        ratios = [rng.choice([2.0, 3.0, 0.5, 0.2, 1.5, 4.0]) for _ in days]
        start = date(2026, 3, 1)
        splits = tuple((date.fromordinal(start.toordinal() + d), r) for d, r in zip(days, ratios))
        market = _market(splits=splits, splits_evidenced_from=date(2024, 1, 2))
        builder = _builder([_history_period()], market)
        cumulative = 1.0
        readings = []
        for sample in range(0, 170, 7):
            when = date.fromordinal(start.toordinal() + sample)
            cumulative = 1.0
            for day, ratio in splits:
                if day <= when:
                    cumulative *= ratio
            readings.append(builder._pe_at(when, 100.0 / cumulative))
        assert all(value is not None for value in readings)
        assert readings == pytest.approx([readings[0]] * len(readings), rel=1e-12)


# ----- A-01: one ordinary-share claim -----------------------------------------------------------------------------------

def test_a01_1_preferred_dividends_are_deducted_and_pe_times_yield_is_one() -> None:
    metrics = _metrics(_fy(net_income_parent=100.0, preferred_dividends=40.0, preferred_equity=400.0))
    assert metrics["pe"].value == pytest.approx(1000.0 / 60.0, rel=1e-12, abs=1e-12)
    assert metrics["earnings_yield"].value == pytest.approx(0.06, rel=1e-12, abs=1e-12)
    assert metrics["pe"].value * metrics["earnings_yield"].value == pytest.approx(1.0, rel=1e-12)


def test_a01_2_unknown_preferred_claim_makes_pe_yield_pb_and_ev_unavailable() -> None:
    metrics = _metrics(_fy(net_income_parent=100.0, preferred_equity=None, **ZERO_CLAIMS))
    for key in ("pe", "earnings_yield"):
        assert metrics[key].value is None and str(metrics[key].reason).startswith("preferred_claim_unverified")
    for key in ("pb", "ev"):
        assert metrics[key].value is None and str(metrics[key].reason).startswith("missing_preferred_equity")


def test_a01_3_a_reported_zero_preferred_claim_with_a_zero_residual_keeps_parent_income() -> None:
    metrics = _metrics(_fy(net_income_parent=100.0, preferred_equity=0.0, **ZERO_CLAIMS))
    assert metrics["pe"].value == pytest.approx(10.0, rel=1e-12)
    assert metrics["earnings_yield"].value == pytest.approx(0.10, rel=1e-12)


def test_a01_4_preferred_dividends_of_a_redeemed_claim_are_still_deducted() -> None:
    metrics = _metrics(_fy(net_income_parent=100.0, preferred_equity=0.0, preferred_dividends=40.0, **ZERO_CLAIMS))
    assert metrics["pe"].value == pytest.approx(1000.0 / 60.0, rel=1e-12)


def test_a01_5_price_to_book_removes_the_preferred_claim_from_equity() -> None:
    metrics = _metrics(_fy(equity_parent=500.0, preferred_equity=100.0), price=60.0)
    assert metrics["pb"].value == pytest.approx(1.5, rel=1e-12)


def test_a01_6_history_pe_uses_the_same_ordinary_earnings_as_the_current_pe() -> None:
    periods = [_period(year, net_income_parent=100.0, preferred_dividends=20.0) for year in (2022, 2023, 2024, 2025)]
    month_ends = [date(2024, 3, 31), date(2024, 4, 30), date(2024, 5, 31), date(2024, 6, 30), date(2024, 7, 31), date(2024, 8, 31),
                  date(2024, 9, 30), date(2024, 10, 31), date(2024, 11, 30), date(2024, 12, 31), date(2025, 1, 31), date(2025, 2, 28)]
    series = tuple((day, 100.0) for day in month_ends)
    builder = _builder(periods, _market(100.0, price_series=series))
    assert [builder._pe_at(day, close) for day, close in series] == pytest.approx([12.5] * 12, rel=1e-12)
    metrics = _metrics(periods, price_series=series)
    assert metrics["pe"].value == pytest.approx(12.5, rel=1e-12)
    assert metrics["pe_percentile"].value == pytest.approx(1.0)


def test_a01_7_income_to_common_needs_no_balance_totals() -> None:
    metrics = _metrics(_fy(net_income_parent=60.0, net_income_common=60.0, preferred_equity=None, total_assets=None, total_liabilities=None))
    assert metrics["pe"].value == pytest.approx(1000.0 / 60.0, rel=1e-12)
    assert "preferred_claim_unverified" not in str(metrics["pe"].reason)


def _ttm(third: dict, fourth: dict | None = None, first: dict | None = None) -> list[sm.Period]:
    base = {"net_income_parent": 25.0, "minority_interest": 0.0}
    return [
        _quarter("2025-03-31", "2025-05-01", **{**base, "preferred_dividends": 5.0, **(first or {})}),
        _quarter("2025-06-30", "2025-08-01", **{**base, "preferred_dividends": 5.0}),
        _quarter("2025-09-30", "2025-11-01", **{**base, **third}),
        _quarter("2025-12-31", "2026-02-15", **{**base, **(fourth if fourth is not None else {"preferred_equity": 0.0, **ZERO_CLAIMS})}),
    ]


def test_a01_8_a_ttm_window_mixes_evidence_per_period() -> None:
    metrics = _metrics(_ttm({"preferred_equity": 0.0, **ZERO_CLAIMS}))
    assert metrics["pe"].value == pytest.approx(1000.0 / 90.0, rel=1e-12)  # 100 - (5 + 5)


def test_a01_9_one_period_without_evidence_makes_the_ttm_pe_unavailable_and_names_it() -> None:
    metrics = _metrics(_ttm({"preferred_equity": None}))
    reason = str(metrics["pe"].reason)
    assert metrics["pe"].value is None and reason.startswith("preferred_claim_unverified") and "2025-09-30" in reason


@settings(max_examples=40, deadline=None)
@given(income=st.floats(min_value=1.0, max_value=1e9), share=st.floats(min_value=0.0, max_value=0.999), cap=st.floats(min_value=1.0, max_value=1e12))
def test_a01_11_pe_and_earnings_yield_are_reciprocal(income: float, share: float, cap: float) -> None:
    metrics = _metrics(_fy(net_income_parent=income, preferred_dividends=income * share), price=cap / 10.0)
    pe, ey = metrics["pe"].value, metrics["earnings_yield"].value
    assert pe * ey == pytest.approx(1.0, rel=1e-12)
    assert pe >= cap / income * (1 - 1e-12)


# ----- A-16: claim evidence, enterprise value, data layer -----------------------------------------------------------------

def test_a16_1_income_to_common_wins_and_nothing_is_deducted_twice() -> None:
    period = _period(2025, net_income_parent=100.0, net_income_common=88.0, preferred_dividends=5.0)
    assert se._ordinary_income(_window(period))[0] == pytest.approx(88.0)
    metrics = _metrics([period])
    assert metrics["pe"].value == pytest.approx(11.3636364, abs=5e-8)
    assert metrics["earnings_yield"].value == pytest.approx(0.088, rel=1e-12)


def test_a16_2_reported_preferred_dividends_give_the_ordinary_income() -> None:
    period = _period(2025, net_income_parent=100.0, preferred_dividends=40.0)
    assert se._ordinary_income(_window(period))[0] == pytest.approx(60.0)
    assert _metrics([period])["pe"].value == pytest.approx(16.6666667, abs=5e-8)


def test_a16_3_a_proven_zero_claim_keeps_parent_income() -> None:
    period = _period(2025, net_income_parent=100.0, preferred_equity=0.0, **ZERO_CLAIMS)
    assert se._ordinary_income(_window(period))[0] == pytest.approx(100.0)
    assert _metrics([period])["pe"].value == pytest.approx(10.0, rel=1e-12)


def test_a16_4_temporary_equity_blocks_the_zero_claim_proof_unless_it_is_the_minority() -> None:
    def ordinary(minority):
        return se._ordinary_income(_window(_period(2025, net_income_parent=100.0, preferred_equity=0.0, total_assets=1000.0,
                                               total_liabilities=550.0, equity_parent=400.0, minority_interest=minority)))

    unknown = ordinary(None)
    assert unknown[0] is None and str(unknown[1]).startswith("preferred_claim_unverified")
    assert ordinary(50.0)[0] == pytest.approx(100.0)
    assert ordinary(30.0)[0] is None


def test_a16_5_the_zero_claim_proof_needs_the_balance_totals_but_price_to_book_does_not() -> None:
    period = _period(2025, net_income_parent=100.0, preferred_equity=0.0, total_assets=1000.0, total_liabilities=None, equity_parent=400.0, minority_interest=0.0)
    metrics = _metrics([period])
    assert metrics["pe"].value is None and str(metrics["pe"].reason).startswith("preferred_claim_unverified")
    assert metrics["pb"].value == pytest.approx(2.5, rel=1e-12)


def test_a16_6_a_ttm_window_mixes_income_to_common_dividends_and_the_balance_proof() -> None:
    base = {"minority_interest": 0.0}
    periods = [
        _quarter("2025-03-31", "2025-05-01", net_income_parent=21.0, net_income_common=20.0, **base),
        _quarter("2025-06-30", "2025-08-01", net_income_parent=23.0, net_income_common=22.0, **base),
        _quarter("2025-09-30", "2025-11-01", net_income_parent=25.0, preferred_dividends=3.0, **base),
        _quarter("2025-12-31", "2026-02-15", net_income_parent=30.0, preferred_equity=0.0, **{**ZERO_CLAIMS}),
    ]
    assert _metrics(periods)["pe"].value == pytest.approx(10.6382979, abs=5e-8)


def test_a16_7_a_figure_in_another_currency_is_not_evidence() -> None:
    period = _period(2025, currency="USD", net_income_parent=100.0, net_income_common=88.0, preferred_dividends=5.0, __currency_net_income_common="EUR")
    assert se._ordinary_income(_window(period, "USD"))[0] == pytest.approx(95.0)


def _ev_period(**overrides):
    # The spec's totals (assets 2000, liabilities 1400) put the 40 of temporary equity at 2 % of assets, above the 1 % tolerance of the
    # existing balance identity, which blocks net debt until T-J08b adds the temporary-equity leg. Assets 5000 and liabilities 4300 keep the
    # claims at 100 and the net debt at 200 (EV 1300) with the leg below the tolerance.
    values = {"total_assets": 5000.0, "total_liabilities": 4300.0, "equity_parent": 600.0, "minority_interest": 60.0, "preferred_equity": 0.0}
    values.update(overrides)
    return [_period(2025, **values)]


def test_a16_8_enterprise_value_adds_temporary_equity_through_the_residual() -> None:
    ev = _metrics(_ev_period())["ev"]
    assert ev.value == pytest.approx(1300.0)  # 1000 + net debt 200 + claims 100
    assert "claims outside parent equity" in ev.formula


def test_a16_9_enterprise_value_does_not_need_the_minority_tag() -> None:
    assert _metrics(_ev_period(minority_interest=None))["ev"].value == pytest.approx(1300.0)
    assert _metrics(_ev_period(minority_interest=None, total_assets=4900.0))["ev"].value == pytest.approx(1200.0)


def test_a16_10_inconsistent_totals_make_enterprise_value_unavailable() -> None:
    for overrides in ({"minority_interest": 150.0}, {"minority_interest": None, "total_assets": 4850.0}):
        ev = _metrics(_ev_period(**overrides))["ev"]
        assert ev.value is None and str(ev.reason).startswith("claims_identity_inconsistent")


def test_a16_11_missing_totals_and_mixed_currencies_make_enterprise_value_unavailable() -> None:
    ev = _metrics(_ev_period(total_liabilities=None))["ev"]
    assert ev.value is None and str(ev.reason).startswith("missing_balance_totals") and "total_liabilities" in ev.reason
    older = [_period(year, **ZERO_CLAIMS) for year in (2022, 2023, 2024)]
    ev = _metrics(older + _ev_period(total_liabilities=None))["ev"]
    assert ev.value is None and str(ev.reason).startswith("missing_balance_totals")  # no older balance is used
    ev = _metrics(_ev_period(__currency_minority_interest="USD"))["ev"]
    assert ev.value is None and str(ev.reason).startswith("currency_mismatch")


def test_a16_12_the_claims_tolerance_is_a_millionth_of_total_assets() -> None:
    def claims(**overrides):
        return se._claims_outside_parent_equity(_period(2025, **overrides))[0]

    base = {"total_assets": 1e9, "total_liabilities": 6e8, "minority_interest": None}
    assert claims(**base, equity_parent=4e8 - 500) == 0.0
    assert claims(**base, equity_parent=4e8 - 2000) == pytest.approx(2000.0)
    mixed = _period(2025, total_assets=1e9, total_liabilities=6e8, equity_parent=3.5e8, minority_interest=5e7 + 12.5)
    assert se._claims_outside_parent_equity(mixed)[0] == pytest.approx(5e7)
    assert se._temporary_equity_is_zero(mixed) is True


@settings(max_examples=40, deadline=None)
@given(cap=st.floats(min_value=1.0, max_value=1e12), debt=st.floats(min_value=0.0, max_value=1e12), preferred=st.floats(min_value=0.0, max_value=1e12),
       claims=st.floats(min_value=0.0, max_value=1e12), liabilities=st.floats(min_value=1.0, max_value=1e12), equity=st.floats(min_value=1.0, max_value=1e12))
def test_a16_13_enterprise_value_holds_the_claims_between_liabilities_and_parent_equity(cap, debt, preferred, claims, liabilities, equity) -> None:
    assets = liabilities + equity + claims
    period = _period(2025, ib_debt=debt, lease_liabilities=0.0, cash_sti=0.0, preferred_equity=preferred, equity_parent=equity,
                     total_liabilities=liabilities, total_assets=assets, minority_interest=None)
    ev = _metrics([period], price=cap / 10.0)["ev"]
    assert ev.value is not None
    assert abs(ev.value - cap - debt - preferred - claims) <= 1e-6 * assets + 1e-12 * ev.value  # float noise of the sum itself


def _sec(*, equity: float = 1000.0, instants: dict | None = None, flows: dict | None = None) -> dict:
    payload = copy.deepcopy(_companyfacts())
    gaap = payload["facts"]["us-gaap"]
    gaap["StockholdersEquity"] = {"units": {"USD": [_fact(None, "2025-03-31", 500.0, "2025-05-01"), _fact(None, "2025-12-31", equity, "2026-02-10")]}}
    for concept, (unit, value, filed) in (instants or {}).items():
        gaap[concept] = {"units": {unit: [_fact(None, "2025-12-31", value, filed)]}}
    for concept, facts in (flows or {}).items():
        gaap[concept] = {"units": {"USD": [_fact(*fact) for fact in facts]}}
    return payload


def _rows(payload: dict, config: dict | None = None) -> dict:
    rows = src.parse_edgar_companyfacts(payload, config or CONFIG, source_ref="test")
    return {(row["period_end"], row["period_type"]): row for row in rows}


def _fy_row(payload: dict, config: dict | None = None) -> dict:
    return _rows(payload, config)[("2025-12-31", "FY")]


def _state(row: dict, name: str) -> str | None:
    return json.loads(row.get("value_status") or "{}").get(name)


IDENTITY = {"CommonStockValue": ("USD", 10.0, "2026-02-10"), "AdditionalPaidInCapital": ("USD", 600.0, "2026-02-10"),
            "RetainedEarningsAccumulatedDeficit": ("USD", 450.0, "2026-02-10"),
            "AccumulatedOtherComprehensiveIncomeLossNetOfTax": ("USD", -20.0, "2026-02-10"), "TreasuryStockValue": ("USD", 40.0, "2026-02-10")}


def test_a01_10_zero_issued_preferred_shares_derive_a_zero_claim() -> None:
    row = _fy_row(_sec(instants={"PreferredStockSharesIssued": ("shares", 0.0, "2026-02-10")}))
    assert row["preferred_equity"] == 0.0 and _state(row, "preferred_equity") == "derived"


def test_a16_14_income_to_common_is_parsed_and_differenced() -> None:
    flows = {
        "NetIncomeLoss": [("2025-01-01", "2025-12-31", 100.0, "2026-02-10")],
        "NetIncomeLossAvailableToCommonStockholdersBasic": [("2025-01-01", "2025-03-31", 15.0, "2025-05-01"),
                                                           ("2025-01-01", "2025-06-30", 40.0, "2025-08-01"),
                                                           ("2025-01-01", "2025-12-31", 88.0, "2026-02-10")],
    }
    rows = _rows(_sec(flows=flows))
    assert rows[("2025-12-31", "FY")]["net_income_common"] == 88.0
    q2 = rows[("2025-06-30", "Q")]
    assert q2["net_income_common"] == 25.0 and _state(q2, "net_income_common") == "derived"


def test_a16_15_the_first_preferred_dividend_concept_wins() -> None:
    flows = {"PreferredStockDividendsAndOtherAdjustments": [("2025-01-01", "2025-12-31", 7.0, "2026-02-10")],
             "PreferredStockDividendsIncomeStatementImpact": [("2025-01-01", "2025-12-31", 5.0, "2026-02-10")]}
    assert _fy_row(_sec(flows=flows))["preferred_dividends"] == 7.0


def test_a16_16_the_equity_identity_derives_a_zero_preferred_claim() -> None:
    row = _fy_row(_sec(instants=IDENTITY))
    assert row["preferred_equity"] == 0.0 and _state(row, "preferred_equity") == "derived"
    assert "preferred_equity" not in _fy_row(_sec(equity=1050.0, instants=IDENTITY))


def test_a16_17_the_identity_is_not_used_against_other_preferred_evidence() -> None:
    issued = {**IDENTITY, "PreferredStockSharesOutstanding": ("shares", 1000.0, "2026-02-10")}
    liquidation = {**IDENTITY, "PreferredStockLiquidationPreferenceValue": ("USD", 5_000_000.0, "2026-02-10")}
    later = {name: (unit, value, "2026-03-15") for name, (unit, value, _) in IDENTITY.items()}
    for instants in (issued, liquidation, later):
        assert "preferred_equity" not in _fy_row(_sec(instants=instants))


def test_a16_18_a_zero_carrying_value_with_issued_shares_is_conflicted() -> None:
    row = _fy_row(_sec(instants={"PreferredStockValue": ("USD", 0.0, "2026-02-10"), "PreferredStockSharesIssued": ("shares", 5000.0, "2026-02-10")}))
    assert "preferred_equity" not in row and _state(row, "preferred_equity") == "conflicted"
    for shares in ({"PreferredStockSharesIssued": ("shares", 0.0, "2026-02-10")}, {}):
        row = _fy_row(_sec(instants={"PreferredStockValue": ("USD", 0.0, "2026-02-10"), **shares}))
        assert row["preferred_equity"] == 0.0 and _state(row, "preferred_equity") != "derived"


def test_a16_19_the_parse_without_line_items_derives_nothing() -> None:
    payload = _sec(instants=IDENTITY, flows={"NetIncomeLossAvailableToCommonStockholdersBasic": [("2025-01-01", "2025-12-31", 88.0, "2026-02-10")]})
    row = _fy_row(payload, src.without_line_items(CONFIG))
    assert "preferred_equity" not in row and "net_income_common" not in row


def _yahoo_row(income: dict, balance: dict) -> dict:
    info = {"financialCurrency": "EUR", "currency": "EUR", "quoteType": "EQUITY", "longName": "Test plc", "sharesOutstanding": 10.0}
    frames = {"income": _yf_frame(["2025-12-31"], {label: [value] for label, value in income.items()}),
              "balance": _yf_frame(["2025-12-31"], {label: [value] for label, value in balance.items()})}
    return src.fetch_yfinance("T.L", CONFIG, now=datetime(2026, 10, 9, 12, 0, tzinfo=UTC), ticker_factory=lambda _s: _ticker(info, **frames)).rows[0]


def test_a16_20_yfinance_rows_carry_income_to_common_and_a_derived_preferred_claim() -> None:
    row = _yahoo_row({"Net Income": 100.0, "Net Income Common Stockholders": 88.0}, {"Stockholders Equity": 500.0, "Common Stock Equity": 450.0})
    assert row["net_income_parent"] == 88.0 and row["net_income_common"] == 88.0
    assert row["preferred_equity"] == 50.0 and _state(row, "preferred_equity") == "derived"
    assert "stockholders_equity_row" not in row and "common_equity_row" not in row
    equal = _yahoo_row({"Net Income": 100.0}, {"Stockholders Equity": 450.0, "Common Stock Equity": 450.0})
    assert equal["preferred_equity"] == 0.0 and _state(equal, "preferred_equity") == "derived"
    assert "preferred_equity" not in _yahoo_row({"Net Income": 100.0}, {"Common Stock Equity": 450.0})
    reported = _yahoo_row({"Net Income": 100.0}, {"Stockholders Equity": 500.0, "Common Stock Equity": 450.0, "Preferred Stock Equity": 60.0})
    assert reported["preferred_equity"] == 60.0 and _state(reported, "preferred_equity") is None


def test_a16_21_an_old_store_without_the_column_reads_it_as_not_reported(tmp_path) -> None:
    columns = [name for name in store.PERIOD_COLUMNS if name not in ("net_income_common", "net_income_common_currency")]
    base = {name: None for name in columns}
    common = {**base, "instrument_id": "T", "currency": "EUR", "source": "sec_edgar", "known_at": "2026-02-15T00:00:00+00:00"}
    statement = {**common, "period_end": "2025-12-31", "period_type": "FY", "fiscal_year": 2025, "net_income_parent": 100.0, "preferred_dividends": 40.0, "revenue": 1000.0}
    shares = {**common, "source": "sec_dei", "period_end": "2026-02-01", "period_type": "SHARES", "available_at": "2026-02-15T00:00:00+00:00", "shares_outstanding": 10.0}
    path = store.store_paths(tmp_path)["periods"]
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([statement, shares], columns=columns).to_parquet(path)
    frame = store.read_fundamentals(tmp_path)
    assert "net_income_common" in frame.columns and frame["net_income_common"].isna().all()
    periods = store.periods_for("T", frame, ("sec_edgar", "sec_dei", "yfinance"))
    assert periods and all("net_income_common" not in period.values for period in periods)
    assert _evidence(periods, _market(100.0)).metrics["pe"].value == pytest.approx(1000.0 / 60.0, rel=1e-12)  # rule (b)


# ----- J-08: temporary equity as a stored balance field -----------------------------------------------------------------

def test_j08_3_sec_parse_stores_temporary_equity_when_reported() -> None:
    concept = "TemporaryEquityCarryingAmountAttributableToParent"
    row = _fy_row(_sec(instants={concept: ("USD", 50.0, "2026-02-10")}))
    assert row["temporary_equity"] == 50.0
    assert "temporary_equity" not in _fy_row(_sec())


# ===== Stage 2 ===============================================================================================================

# ----- A-02: price-rolled provider cap is a labelled, age-limited gross-error check ------------------------------------------

PRICE_DATE = date(2026, 10, 8)
NO_FX = pd.DataFrame(columns=store.FX_COLUMNS)


def _bars(first: str, close: float = 50.0, *, splits: dict[str, float] | None = None) -> pd.DataFrame:
    days = pd.bdate_range(first, "2026-10-08")
    return pd.DataFrame({
        "etf_id": "T", "date": days, "close": close, "currency": "EUR", "dividends": 0.0,
        "stock_splits": [float((splits or {}).get(str(day.date()), 0.0)) for day in days], "actions_evidenced": True,
    })


def _cap_snapshot(days_before: int, cap: float = 1000.0) -> dict[str, object]:
    return {"known_at": datetime.combine(PRICE_DATE - timedelta(days=days_before), datetime.min.time(), tzinfo=UTC),
            "market_cap_provider": cap, "quote_currency": "EUR"}


def _cap_metric(days_before: int, shares: float, *, cap: float = 1000.0) -> tuple[MarketInputs, sm.Metric]:
    market = su.market_inputs(_bars("2025-01-02"), _cap_snapshot(days_before, cap), "EUR", DECISION, NO_FX, CONFIG)
    periods = [_period(2025, shares_outstanding=shares, known="2026-02-15")]
    return market, build_stock_evidence("T", periods, DECISION, market, None, CONFIG).metrics["market_cap"]


def test_a02_1_a_reverse_split_does_not_move_the_rolled_cap() -> None:
    bars = _bars("2025-01-02", splits={"2026-09-28": 0.5})  # stored closes are split-adjusted: equal before and after
    market = su.market_inputs(bars, _cap_snapshot(20), "EUR", DECISION, NO_FX, CONFIG)
    assert market.market_cap_provider == pytest.approx(1000.0, rel=1e-12)


def test_a02_2_the_rolled_cap_is_a_labelled_cross_check() -> None:
    market, cap = _cap_metric(20, 24.0)  # 50 x 24 = 1,200 against 1,000
    assert cap.available and cap.value == pytest.approx(1200.0, rel=1e-12)
    assert "rolled to the price date by price only" in str(cap.source)
    assert "rolled to the price date by price only" in str(market.market_cap_provider_basis)


def test_a02_3_a_filed_cap_beyond_the_tolerance_is_unavailable() -> None:
    _market_inputs, cap = _cap_metric(20, 26.0)  # 1,300 against 1,000
    assert not cap.available and "differ by more than 25%" in str(cap.reason)


def test_a02_4_a_provider_cap_older_than_the_limit_is_no_cross_check() -> None:
    market, cap = _cap_metric(401, 24.0)
    assert market.market_cap_provider is None and market.market_cap_provider_basis is None
    assert not cap.available and "no provider share count or market cap is known" in str(cap.reason)
    at_the_limit, _ = _cap_metric(400, 24.0)  # the limit is inclusive
    assert at_the_limit.market_cap_provider == pytest.approx(1000.0, rel=1e-12)


# ----- A-06: registry text of the reverse trailing P/E ----------------------------------------------------------------------

def test_a06_1_implied_growth_from_a_trailing_pe() -> None:
    assert sm.implied_growth_from_pe(10.0, 0.6, 0.10).value == pytest.approx(0.0377358491, abs=1e-10)


def test_a06_2_implied_growth_from_a_second_trailing_pe() -> None:
    assert sm.implied_growth_from_pe(15.0, 0.4, 0.10).value == pytest.approx(0.0714285714, abs=1e-10)


def test_a06_3_the_registry_states_the_formula_the_code_computes() -> None:
    spec = FORMULA_REGISTRY["implied_growth_pe"]
    assert spec.numerator == "cost of equity x P/E - payout" and "P/E + payout" in spec.denominator


# ----- A-15 (a): finite-output invariant for every stock metric ---------------------------------------------------------------

def test_a15_1_a_multiple_beyond_the_float_range_is_not_meaningful() -> None:
    metric = sm.multiple("pe", "P/E", 1e308, 1e-308, formula="f", denominator_name="earnings")
    assert metric.status == sm.NOT_MEANINGFUL and metric.value is None


def test_a15_2_a_yield_beyond_the_float_range_is_not_meaningful() -> None:
    metric = sm.yield_of("y", "Y", 1e308, 1e-308, formula="f")
    assert metric.status == sm.NOT_MEANINGFUL and metric.value is None


def test_a15_3_cash_rollforward_legs_beyond_the_float_range_fail_with_an_exact_reason() -> None:
    check = sm.cash_rollforward_check(1e308, 1e308, -1e308, -1e308, 0.0, 0.0)
    assert check.status == "failed" and check.blocks and "representable range" in str(check.reason)


def test_a15_4_balance_identity_legs_beyond_the_float_range_fail_with_an_exact_reason() -> None:
    check = sm.balance_identity_check(1e308, -1e308, -1e308, 0.0)
    assert check.status == "failed" and check.blocks and "representable range" in str(check.reason)


_AMOUNT = st.one_of(st.floats(allow_nan=False, allow_infinity=False), st.sampled_from([1e308, -1e308, 1e-308, 5e-324, 1e154, 1e200, 0.0, 1.0]))
_ALTMAN = ("current_assets", "current_liabilities", "retained_earnings", "ebit", "revenue", "total_assets", "total_liabilities")
_BENEISH = ("revenue", "receivables", "gross_profit", "current_assets", "ppe_net", "total_assets", "da", "sga", "total_liabilities", "net_income_parent", "cfo")


@settings(max_examples=400, deadline=None)
@given(st.lists(_AMOUNT, min_size=4, max_size=4), st.lists(_AMOUNT, min_size=len(_ALTMAN) + 1, max_size=len(_ALTMAN) + 1),
       st.lists(_AMOUNT, min_size=2 * len(_BENEISH), max_size=2 * len(_BENEISH)))
def test_a15_6_every_ok_metric_has_a_finite_value(v: list[float], altman: list[float], beneish: list[float]) -> None:
    a, b, c, d = v
    metrics = [
        sm.roe(a, b, c), sm.roic(a, b, c), sm.margin("m", "M", a, b), sm.net_debt_to_ebitda(a, b), sm.debt_to_equity(a, b),
        sm.multiple("pe", "P/E", a, b, formula="f", denominator_name="x"), sm.yield_of("y", "Y", a, b, formula="f"),
        sm.dividend_yield(a, b), sm.accruals_ratio(a, b, c), sm.cash_conversion(a, b), sm.interest_cover(a, b), sm.dilution(a, b),
        sm.gross_profitability(a, b), sm.sbc_adjusted_fcf(a, b), sm.funds_from_operations(a, b, c, d),
        sm.flow_ratio("f", "F", a, b, formula="f", denominator_name="x"), sm.cagr(a, b, abs(c) + 0.5, key="g", label="G"),
        sm.implied_growth_from_pe(a, b, c),
        sm.altman_z(dict(zip(_ALTMAN, altman[:-1])), altman[-1]),
        sm.beneish_m(dict(zip(_BENEISH, beneish[: len(_BENEISH)])), dict(zip(_BENEISH, beneish[len(_BENEISH):]))),
    ]
    for metric in metrics:
        if metric.status == sm.OK:
            assert metric.value is not None and math.isfinite(metric.value), (metric.key, metric.value)


# ----- B-09: sector exclusion at the decision time -------------------------------------------------------------------------

def _sector_universe(monkeypatch: pytest.MonkeyPatch, rows: list[dict], snapshots: list[dict], decision: datetime) -> su.UniverseEvidence:
    records = su.stock_records(rows, CONFIG)
    frame = pd.DataFrame([{"status": "ok", "source": "yfinance", "quote_currency": "EUR", **row} for row in snapshots], columns=store.SNAPSHOT_COLUMNS)
    monkeypatch.setattr(store, "read_fundamentals", lambda _root: pd.DataFrame(columns=store.PERIOD_COLUMNS))
    monkeypatch.setattr(store, "read_snapshots", lambda _root: frame)
    monkeypatch.setattr(store, "read_fx", lambda _root: pd.DataFrame(columns=store.FX_COLUMNS))
    monkeypatch.setattr(store, "periods_for", lambda _iid, _frame, _chain: [_period(y) for y in (2022, 2023, 2024, 2025)])
    monkeypatch.setattr(su, "load_user_peers", lambda _root: {})
    ids = [record.instrument_id for record in records]
    prices = pd.DataFrame({
        "etf_id": ids * 2, "date": pd.to_datetime(["2019-12-31"] * len(ids) + [(decision - timedelta(days=2)).strftime("%Y-%m-%d")] * len(ids)),
        "close": [50.0] * (2 * len(ids)), "currency": ["EUR"] * (2 * len(ids)), "dividends": [0.0] * (2 * len(ids)),
        "stock_splits": [0.0] * (2 * len(ids)), "actions_evidenced": [True] * (2 * len(ids)),
    })
    return su.build_universe_evidence(records, prices, decision, config=CONFIG)


def _stock(iid: str, sector: str) -> dict:
    return {"id": iid, "instrument_type": "stock", "ticker": iid, "sector": sector}


def _sector_snapshot(iid: str, known: str, sector: str) -> dict:
    return {"instrument_id": iid, "known_at": f"{known}T00:00:00+00:00", "sector": sector}


def test_b09_1_a_sector_change_applies_from_the_snapshot_that_reports_it(monkeypatch: pytest.MonkeyPatch) -> None:
    rows, snapshots = [_stock("B", "Industrials")], [_sector_snapshot("B", "2025-01-01", "Banks")]
    after = _sector_universe(monkeypatch, rows, snapshots, datetime(2025, 6, 1, tzinfo=UTC))
    assert "B" not in after.evidence and "B" not in after.profiles
    assert after.excluded["B"] == "out_of_scope_sector: Banks (snapshot_known_at_decision)"
    before = _sector_universe(monkeypatch, rows, snapshots, datetime(2024, 6, 1, tzinfo=UTC))
    assert "B" in before.evidence and "B" not in before.excluded


def test_b09_2_a_universe_bank_with_an_earlier_industrial_snapshot_is_included(monkeypatch: pytest.MonkeyPatch) -> None:
    evidence = _sector_universe(monkeypatch, [_stock("B", "Banks")], [_sector_snapshot("B", "2020-01-01", "Industrials")], datetime(2020, 6, 1, tzinfo=UTC))
    assert "B" in evidence.evidence and "B" not in evidence.excluded


def test_b09_3_a_universe_bank_without_a_snapshot_is_excluded_on_the_universe_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    evidence = _sector_universe(monkeypatch, [_stock("B", "Banks")], [], datetime(2025, 6, 1, tzinfo=UTC))
    assert "B" not in evidence.evidence and evidence.excluded["B"].endswith("(universe_current)")
    assert evidence.excluded["B"].startswith("out_of_scope_sector: Banks")


def test_b09_4_the_evidenced_ids_of_a_universe_without_banks_are_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_stock("A", "Industrials"), _stock("B", "Technology"), _stock("C", "Health Care")]
    assert [record.instrument_id for record in su.stock_records(rows + [_stock("D", "Banks")], CONFIG)] == ["A", "B", "C", "D"]  # the sector test moved
    evidence = _sector_universe(monkeypatch, rows, [], datetime(2026, 3, 1, tzinfo=UTC))
    assert set(evidence.evidence) == {"A", "B", "C"} and not evidence.excluded


# ----- C-04, C-03: the uncertainty band is labelled; the peer P/E freshness rule and the shrinkage are pinned -------------

def _band_cohorts() -> dict[str, dict[str, dict[str, float]]]:
    return {"sector": {m: {f"P{i}": 0.05 + 0.02 * i for i in range(7)} for m in ("roe", "roic", "ebit_margin", "fcf_conversion", "revenue_cagr")}}


def test_c04_1_the_band_basis_says_what_the_band_is_and_is_not() -> None:
    quality = _evidence([_fixture_period(y) for y in (2022, 2023, 2024, 2025)], cohort_values=_band_cohorts()).components["stock_quality"]
    assert quality.band_low is not None
    assert "peer-rank sensitivity" in str(quality.band_basis) and "no coverage guarantee" in str(quality.band_basis)
    assert "not accounting, forecast or return uncertainty" in str(quality.band_basis)


def test_c04_2_oracle_of_the_band_width_of_two_independent_inputs() -> None:
    # z(0.9) and the half-width of the mean of two independent unit-variance inputs (z / sqrt 2): the comonotonic sum is wider
    z = NormalDist().inv_cdf(0.9)
    assert z == pytest.approx(1.281552, abs=5e-7)
    assert z / math.sqrt(2.0) == pytest.approx(0.906194, abs=5e-7)


def test_c03_7_a_stale_own_pe_gives_no_peer_discount_without_a_cohort() -> None:
    peers = {"pe": {"P1": 20.0, "P2": 22.0, "P3": 24.0}}
    value = _evidence([_fixture_period(2023)], peer_values=peers).components["stock_value"]
    sub = next(item for item in value.inputs if item.key == "pe_vs_peers_discount")
    assert sub.score is None


def test_c03_8_shrinkage_weight_is_n_over_n_plus_four() -> None:
    cohorts = {"sector": {"roe": {f"P{i}": 0.10 + 0.01 * (i - 3) for i in range(7)}}}  # median 0.10
    for years, weight in ((1, 0.2), (4, 0.5), (5, 5 / 9)):
        periods = [_fixture_period(2025 - n, net_income_parent=100.0, equity_parent=500.0, minority_interest=0.0) for n in range(years)]
        ev = _evidence(periods, cohort_values=cohorts)
        roe = next(item for item in ev.components["stock_quality"].inputs if item.key == "roe")
        assert roe.raw_value == pytest.approx(0.20, abs=1e-6)
        assert roe.shrink_weight == pytest.approx(weight, abs=1e-6)
        assert roe.shrunk_value == pytest.approx(weight * 0.20 + (1 - weight) * 0.10, abs=1e-6)


# ----- J-07: ordinary-share scope of P/TBV, ROTE and ROE ----------------------------------------------------------------------

def _ordinary(**overrides) -> list[sm.Period]:
    values = {"net_income_parent": 180.0, "equity_parent": 1000.0, "preferred_equity": 200.0, "preferred_dividends": 20.0, "goodwill": 100.0,
              "intangibles_ex_goodwill": 50.0, "minority_interest": 0.0}
    values.update(overrides)
    return [_period(2024, **values), _period(2025, **values)]


def test_j07_1_price_to_tangible_book_is_on_the_ordinary_claim() -> None:
    ptbv = _metrics(_ordinary(), price=130.0)["ptbv"]  # market cap 1,300
    assert ptbv.value == pytest.approx(1300.0 / 650.0, rel=1e-12)
    assert "preferred stock" in ptbv.formula
    assert "preferred stock" in FORMULA_REGISTRY["ptbv"].denominator


def test_j07_2_an_unknown_preferred_claim_makes_price_to_tangible_book_unavailable() -> None:
    metrics = _metrics(_ordinary(preferred_equity=None), price=130.0)
    assert metrics["ptbv"].value is None and str(metrics["ptbv"].reason).startswith("missing_preferred_equity")
    assert metrics["rote"].available


def test_j07_3_return_on_tangible_equity_is_available_with_a_non_controlling_interest() -> None:
    rote = _metrics(_ordinary(minority_interest=50.0), price=130.0)["rote"]
    assert rote.value == pytest.approx(180.0 / 850.0, rel=1e-9)
    assert "parent basis, preferred stock included" in FORMULA_REGISTRY["rote"].note


def test_j07_4_without_a_non_controlling_interest_rote_and_roe_are_as_before() -> None:
    metrics = _metrics(_ordinary(), price=130.0)
    assert metrics["rote"].value == pytest.approx(180.0 / 850.0, rel=1e-9)
    assert metrics["roe"].value == pytest.approx(0.18, rel=1e-12)


def test_j07_5_return_on_equity_uses_the_closing_equity() -> None:
    periods = [_period(2024, net_income_parent=20.0, equity_parent=100.0, minority_interest=0.0),
               _period(2025, net_income_parent=20.0, equity_parent=200.0, minority_interest=0.0)]
    assert _metrics(periods)["roe"].value == pytest.approx(0.10, rel=1e-12)


# ----- J-08: temporary equity in the balance identity; split-adjusted provider shares; lease reason; EV without the minority tag --

def test_j08_1_reported_temporary_equity_is_a_leg_of_the_balance_identity() -> None:
    assert sm.balance_identity_check(1000.0, 600.0, 350.0, 0.0, temporary_equity=50.0).status == "ok"
    plain = sm.balance_identity_check(1000.0, 600.0, 350.0, 0.0)
    assert plain.status == "failed" and plain.difference == pytest.approx(50.0)


def test_j08_2_the_temporary_equity_leg_is_optional_and_never_forces_a_pass() -> None:
    assert sm.balance_identity_check(1000.0, 600.0, 350.0, 0.0, temporary_equity=None).status == "failed"
    assert sm.balance_identity_check(1000.0, 600.0, 400.0, 0.0, temporary_equity=50.0).status == "ok"  # balances without the leg
    assert sm.balance_identity_check(1000.0, 600.0, 350.0, 0.0, temporary_equity=30.0).status == "failed"


def _shares_builder(provider: float, filed: float, splits=(), evidenced=date(2024, 1, 2)) -> _Builder:
    market = _market(shares_fallback=provider, shares_fallback_known_at=datetime(2026, 2, 20, tzinfo=UTC),
                     splits=splits, splits_evidenced_from=evidenced)
    return _builder([_period(2025, shares_outstanding=filed, **ZERO_CLAIMS)], market)


def test_j08_4_a_provider_count_known_before_a_split_is_put_on_the_price_date_basis() -> None:
    builder = _shares_builder(100.0, 100.0, splits=((date(2026, 4, 15), 2.0),))
    assert builder.shares()[0] == pytest.approx(200.0)
    assert builder.market_cap()[0] is not None


def test_j08_5_without_a_split_the_share_cross_check_is_as_before() -> None:
    assert _shares_builder(100.0, 100.0).shares()[0] == pytest.approx(100.0)
    builder = _shares_builder(100.0, 150.0)
    assert builder.shares()[0] is None and "differ by more than 25%" in str(builder.share_count_reason)


def test_j08_6_unreported_lease_liabilities_are_named_in_the_roic_reason() -> None:
    def roic(**overrides):
        return _metrics([_period(year, minority_interest=0.0, **overrides) for year in (2022, 2023, 2024, 2025)])["roic"]

    missing, zero = roic(lease_liabilities=None), roic(lease_liabilities=0.0)
    assert missing.available and zero.available and missing.value == pytest.approx(zero.value, rel=1e-12)
    assert "lease liabilities are not reported" in str(missing.reason)
    assert "lease liabilities are not reported" not in str(zero.reason)
    cash_only = roic(lease_liabilities=None, cash_sti=None, cash=150.0)
    assert "lease liabilities are not reported" in str(cash_only.reason) and "reported cash only" in str(cash_only.reason)


def test_j08_7_enterprise_value_without_the_minority_tag_follows_the_residual_claim() -> None:
    assert _metrics(_ev_period(minority_interest=None))["ev"].value == pytest.approx(1300.0)
    ev = _metrics(_ev_period(minority_interest=None, total_liabilities=None))["ev"]
    assert ev.value is None and str(ev.reason).startswith("missing_balance_totals")


# ----- J-09: price of a peer snapshot in the major currency unit ---------------------------------------------------------------

def _peer_snapshot(currency: str) -> dict:
    return {"market_cap_provider": 1e9, "shares_outstanding": 1e8, "quote_currency": currency, "known_at": datetime(2026, 10, 1, tzinfo=UTC)}


def test_j09_1_a_peer_snapshot_price_is_labelled_with_the_major_currency() -> None:
    minor = CONFIG["reporting"]["minor_currency_units"]
    market = su._market_from_snapshot(_peer_snapshot("GBp"), DECISION, minor)
    assert market.price == pytest.approx(10.0) and market.price_currency == "GBP"


def test_j09_2_a_major_currency_snapshot_is_unchanged() -> None:
    minor = CONFIG["reporting"]["minor_currency_units"]
    market = su._market_from_snapshot(_peer_snapshot("USD"), DECISION, minor)
    assert market.price == pytest.approx(10.0) and market.price_currency == "USD"


# ----- J-10: Beneish M refuses a negative depreciation; the tax-rate convention is pinned -------------------------------------

def _beneish_with_da(cur_da: float, prev_da: float = 50.0) -> sm.Metric:
    return sm.beneish_m(dict(_BENEISH_CUR, da=cur_da), dict(_BENEISH_PREV, da=prev_da))


def test_j10_8_beneish_m_refuses_a_negative_depreciation_in_either_year() -> None:
    for metric in (_beneish_with_da(-40.0), _beneish_with_da(60.0, prev_da=-50.0)):
        assert metric.status == sm.UNAVAILABLE and metric.value is None
        assert "negative" in str(metric.reason)
    depi_old = (50.0 / 350.0) / (60.0 / 390.0)
    depi_new = (50.0 / 350.0) / (40.0 / 370.0)
    assert _beneish_with_da(40.0).value == pytest.approx(_BENEISH_M + 0.115 * (depi_new - depi_old), rel=1e-12)  # J10-8 positive depreciation: the value of the existing test, DEPI aside


def test_j10_10_the_effective_tax_rate_convention_is_pinned() -> None:
    assert sm.effective_tax_rate(10.0, -5.0) == 0.0
    assert sm.effective_tax_rate(None, 5.0) is None


# ----- A-04: ROIC checks the currency of each available balance ---------------------------------------------------------------

def _roic_period(**overrides) -> list[sm.Period]:
    values = {"equity_parent": 800.0, "ib_debt": 300.0, "cash_sti": 100.0, "lease_liabilities": 0.0, "minority_interest": 0.0}
    values.update(overrides)
    return [_period(2025, **values)]


def test_a04_1_a_closing_balance_in_another_currency_without_an_opening_balance_is_unavailable() -> None:
    usd = {"__currency_equity_parent": "USD", "__currency_ib_debt": "USD", "__currency_cash_sti": "USD"}
    roic = _metrics(_roic_period(**usd))["roic"]
    assert roic.value is None and roic.reason == "currency_mismatch between NOPAT and invested capital"


def test_a04_2_a_closing_balance_in_the_nopat_currency_without_an_opening_balance_gives_the_value() -> None:
    assert _metrics(_roic_period())["roic"].value == pytest.approx(150.0 / 1000.0, rel=1e-12)


def test_a04_3_a_closing_field_marker_in_another_currency_is_unavailable() -> None:
    roic = _metrics(_roic_period(__currency_cash_sti="USD"))["roic"]
    assert roic.value is None and roic.reason == "currency_mismatch between NOPAT and invested capital"


# ----- X-07: one age rule for the filed share count, on its publication date ----------------------------------------------------

def _filed_shares(age_days: int, *, provider: float | None = None) -> _Builder:
    published = DECISION - timedelta(days=age_days)
    period = replace(_period(2025, shares_outstanding=100.0, **ZERO_CLAIMS), period_end=date(2024, 12, 31), known_at=published)
    extra = {} if provider is None else {"shares_fallback": provider, "shares_fallback_known_at": DECISION - timedelta(days=30)}
    return _builder([period], _market(**extra))


def test_a16_26_a_filed_share_count_published_over_the_limit_gives_no_market_cap() -> None:
    stale = _filed_shares(401)
    assert stale.shares()[0] is None and "published more than 400 days" in str(stale.share_count_reason)
    assert _filed_shares(400).shares()[0] == pytest.approx(100.0)


def test_a16_27_a_provider_count_that_agrees_does_not_replace_a_current_filed_count() -> None:
    assert _filed_shares(401, provider=100.0).shares()[0] is None
    assert _filed_shares(400, provider=100.0).shares()[0] == pytest.approx(100.0)


def _yearly_filer(publication_age: int) -> _Builder:
    when = date(2026, 4, 10)
    income = _period(2025, net_income_parent=100.0, shares_outstanding=None, known="2026-02-15")  # income window ends 100 days before `when`
    published = sm.as_utc(when) - timedelta(days=publication_age)
    shares = sm.Period(when - timedelta(days=470), "SHARES", published, "EUR", "sec_edgar", {"shares_outstanding": 100.0},
                       field_sources={"shares_outstanding": "sec_dei"})
    return _builder([income, shares], _market())


def test_a16_28_a_yearly_filer_has_a_history_pe_while_its_share_publication_is_current() -> None:
    assert _yearly_filer(350)._pe_at(date(2026, 4, 10), 100.0) == pytest.approx(100.0, rel=1e-12)  # cover date 470 days, publication 350
    assert _yearly_filer(401)._pe_at(date(2026, 4, 10), 100.0) is None


# ----- K-05: EDGAR filing end from the duration facts; parent-income guard; ESEF share-conflict label -----------------------

def _facts_payload(**gaap) -> dict:
    return {"facts": {"us-gaap": {name: {"units": {"USD": [{**fact, "accn": "0001"} for fact in facts]}} for name, facts in gaap.items()}}}


def test_k05_1_a_subsequent_event_fact_does_not_remove_the_fiscal_year_row() -> None:
    payload = _facts_payload(
        Revenues=[_fact("2025-01-01", "2025-12-31", 1e9, "2026-02-20")],
        CashAndCashEquivalentsAtCarryingValue=[_fact(None, "2025-12-31", 5e7, "2026-02-20"), _fact(None, "2026-02-15", 4e7, "2026-02-20")],
    )
    rows = [row for row in src.parse_edgar_companyfacts(payload, CONFIG, source_ref="test") if row["period_type"] == "FY"]
    assert [row["period_end"] for row in rows] == ["2025-12-31"]
    assert rows[0]["revenue"] == 1e9 and rows[0]["cash"] == 5e7


def test_k04_6_a_negative_minority_interest_with_unverified_parent_income_is_blocked() -> None:
    config = {**CONFIG, "sec_edgar_concepts": {**CONFIG["sec_edgar_concepts"], "net_income_parent": ["ProfitLoss"]}}
    payload = _facts_payload(ProfitLoss=[_fact("2025-01-01", "2025-12-31", 90.0, "2026-02-10")],
                             MinorityInterest=[_fact(None, "2025-12-31", -5.0, "2026-02-10")])
    row = next(row for row in src.parse_edgar_companyfacts(payload, config, source_ref="test") if row["period_type"] == "FY")
    assert "net_income_parent" not in row


def test_k05_3_the_esef_share_rule_says_that_a_later_filing_can_withhold_a_count() -> None:
    assert "a later filing can withhold" in str(src.parse_esef_statement_facts.__doc__)


# ----- A-05: closing-capital ROIC; cash-only label ------------------------------------------------------------------

def test_a05_1_roic_divides_by_closing_capital_and_the_opening_balance_is_only_a_guard() -> None:
    assert sm.roic(20.0, 100.0, 200.0).value == pytest.approx(0.10, abs=1e-15)
    assert sm.roic(20.0, 5000.0, 200.0).value == pytest.approx(0.10, abs=1e-15)  # the size of the opening does not enter
    assert sm.roic(20.0, 0.0, 200.0).status == sm.NOT_MEANINGFUL  # a guard, not a denominator
    assert "Closing-capital ROIC" in str(sm.roic.__doc__)  # T-A05 (IT-029): the docstring states the definition


def _roic_periods(**overrides) -> list[sm.Period]:
    """NOPAT 70 (EBIT 100, tax rate 30 %); equity 400 + debt 100 = 500 before cash; no minority interest."""

    values = dict(ebit=100.0, pretax_income=100.0, income_tax=30.0, minority_interest=0.0, equity_parent=400.0, ib_debt=100.0,
                  lease_liabilities=0.0, total_assets=1400.0, total_liabilities=1000.0)
    values.update(overrides)
    return [_period(2024, **values), _period(2025, **values)]


def test_a05_2_cash_only_capital_stays_available_and_says_so() -> None:
    cash_only = _metrics(_roic_periods(cash_sti=None, cash=50.0))["roic"]
    assert cash_only.value == pytest.approx(70.0 / 450.0, rel=1e-12) and cash_only.status == sm.OK
    assert "short-term investments are unknown; invested capital uses reported cash only" in str(cash_only.reason)
    reported = _metrics(_roic_periods(cash_sti=150.0))["roic"]  # cash 50 and investments 100 reported
    assert reported.value == pytest.approx(0.20, rel=1e-12) and "uses reported cash only" not in str(reported.reason)


# ----- A-14: modified accounting scores are marked as variants; no published threshold in the code --------------------

_VARIANT_NOTE = "variant: thresholds published for the original model are not validated for this variant"


def test_a14_1_the_three_registry_notes_mark_the_variant() -> None:
    for key in ("piotroski_f", "altman_z", "beneish_m"):
        assert _VARIANT_NOTE in FORMULA_REGISTRY[key].note, key  # T-A14 (QUAL-01, QUAL-02, QUAL-03)


_F_PREV = dict(net_income_parent=10.0, cfo=15.0, total_assets=100.0, ib_debt=50.0, current_assets=120.0, current_liabilities=100.0,
               gross_profit=40.0, revenue=100.0, share_issuance=0.0)
_F_CUR = dict(_F_PREV, net_income_parent=15.0, cfo=40.0, total_assets=200.0, current_assets=150.0, gross_profit=67.5, revenue=150.0)


def test_a14_2_piotroski_reads_roa_and_turnover_on_ending_assets() -> None:
    # Assets 100 then 100 (prior year), 100 then 200 (current year). The canonical model divides by beginning assets:
    # ROA 15 / 100 = 15 % > 10 % (True) and turnover 150 / 100 = 1.5 > 1.0 (True). This variant divides by ending assets:
    # 15 / 200 = 7.5 % < 10 % and 150 / 200 = 0.75 < 1.0, so both tests score False. Known difference (T-A14, QUAL-01).
    assert sm.piotroski_f(_F_CUR, _F_PREV).value == 7.0
    assert sm.piotroski_f(dict(_F_CUR, net_income_parent=21.0), _F_PREV).value == 8.0  # 10.5 % > 10 %: only ROA-up flips
    assert sm.piotroski_f(dict(_F_CUR, revenue=210.0, gross_profit=94.5), _F_PREV).value == 8.0  # 1.05 > 1.0: only turnover flips
    both = dict(_F_CUR, net_income_parent=21.0, revenue=210.0, gross_profit=94.5)
    assert sm.piotroski_f(both, _F_PREV).value == 9.0


def test_a14_3_beneish_lvgi_is_total_liabilities_over_total_assets() -> None:
    prev = dict(_BENEISH_PREV, total_assets=1000.0, total_liabilities=500.0)
    flat = sm.beneish_m(dict(_BENEISH_CUR, total_assets=1000.0, total_liabilities=500.0), prev).value  # LVGI 1.0
    up = sm.beneish_m(dict(_BENEISH_CUR, total_assets=1000.0, total_liabilities=700.0), prev).value  # (70 / 100) / (50 / 100) = 1.4
    assert up - flat == pytest.approx(-0.327 * (1.4 - 1.0), rel=1e-9)  # only the LVGI term moves


def test_a14_4_no_published_threshold_of_the_three_scores_appears_in_the_code() -> None:
    import re
    from pathlib import Path

    import etf_cockpit

    literal = re.compile(r"(?<![\d.])(?:-2\.22|-1\.78|1\.81|2\.99)(?!\d)")  # M > -2.22, -1.78; Z 1.81 / 2.99
    root = Path(etf_cockpit.__file__).parent
    found = [f"{path.relative_to(root)}:{number}" for folder in ("analysis", "app") for path in sorted((root / folder).rglob("*.py"))
             for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1) if literal.search(line)]
    assert found == []  # T-A14: thresholds of the original models are not validated for these variants


# ----- C-02 (IT-037): a metric set states its own minimum input count -------------------------------------------------

_SET_KEYS = ("earnings_yield", "fcf_yield", "ebit_ev_yield", "pe_history_percentile")


def _set_component(scores, **spec_extra):
    sets = {"tiny": {"sectors": ["Utilities"], "value": {key: 1 for key in _SET_KEYS}, **spec_extra}}
    config = {**CONFIG, "scoring": {**CONFIG["scoring"], "metric_sets": sets}}
    builder = _Builder("T", [], DECISION, _market(), None, config, None, None, sector="Utilities")
    subs = [se.SubScore(key, key, 0.1, "0.1", score, None if score is not None else "missing") for key, score in zip(_SET_KEYS, scores)]
    return builder._assemble("stock_value", "Value", subs, "value", "test", "2026-01-01", "fresh")


def test_c02_7_a_set_applies_its_own_minimum_in_place_of_the_group_minimum() -> None:
    assert _set_component([10.0, 6.0, None, None], value_min_inputs=3).score_10 is None  # the group minimum 2 would score it
    assert _set_component([10.0, 6.0, 2.0, None], value_min_inputs=3).score_10 == pytest.approx(6.0)
    assert _set_component([10.0, None, None, None], value_min_inputs=1).score_10 == pytest.approx(10.0)  # a lower minimum counts too


@pytest.mark.parametrize("minimum", [None, 0, 5, True, "3", 2.5])
def test_c02_8_a_set_without_a_valid_minimum_is_not_scored_and_says_why(minimum) -> None:
    extra = {} if minimum is None else {"value_min_inputs": minimum}
    component = _set_component([10.0, 6.0, 2.0, 8.0], **extra)  # all four inputs scored: only the missing minimum withholds the score
    assert component.score_10 is None and "metric set tiny has no valid value_min_inputs" in component.why


def test_c02_8_a_stock_without_a_set_is_scored_with_the_group_minimum() -> None:
    builder = _Builder("T", [], DECISION, _market(), None, CONFIG, None, None, sector="Utilities")
    subs = [se.SubScore(key, key, 0.1, "0.1", score, None) for key, score in zip(_SET_KEYS, (10.0, 6.0, None, None))]
    assert builder._assemble("stock_value", "Value", subs, "value", "test", "2026-01-01", "fresh").score_10 == pytest.approx(8.0)


# ----- C-08 (RET-04): the annual opening balance lies 325 to 405 days before the end (tests only) ---------------------

_ASSET_END = date(2025, 12, 31)


def _assets_period(end: date, assets: float) -> sm.Period:
    return sm.Period(end, "FY", datetime(2026, 1, 15, tzinfo=UTC), "EUR", "sec_edgar", {"total_assets": assets})


@pytest.mark.parametrize("days, found", [(364, True), (371, True), (325, True), (405, True), (324, False), (406, False)])
def test_c08_1_the_opening_balance_is_found_from_325_to_405_days_back(days: int, found: bool) -> None:
    periods = [_assets_period(_ASSET_END, 120.0), _assets_period(_ASSET_END - timedelta(days=days), 100.0)]
    opening = sm.opening_balance(periods, _ASSET_END, ["total_assets"])
    assert (opening is not None) is found


def test_c08_1_the_asset_growth_column_is_nan_outside_the_interval(tmp_path) -> None:
    import etf_cockpit.application.rank_validation_service as service

    days = (364, 371, 325, 405, 324, 406)
    rows = []
    for index, back in enumerate(days):
        for end, assets, known in ((_ASSET_END - timedelta(days=back), 100.0, "2026-01-15"), (_ASSET_END, 120.0, "2026-02-15")):
            rows.append({"instrument_id": f"I{index}", "period_end": end.isoformat(), "period_type": "FY", "fiscal_year": end.year,
                         "currency": "EUR", "source": "sec_edgar", "source_ref": f"acc-{index}-{end}", "known_at": f"{known}T12:00:00Z",
                         "total_assets": assets})
    path = store.store_paths(tmp_path)["periods"]
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).reindex(columns=store.PERIOD_COLUMNS).to_parquet(path)
    shadow = service._shadow_rows(tmp_path, pd.DataFrame(), cache=False)
    latest = shadow[shadow["effective_at"] == _ASSET_END.isoformat()].sort_values("known_at").groupby("instrument_id").last()
    got = [float(latest.loc[f"I{index}", "asset_growth_neg"]) for index in range(len(days))]
    assert got[:4] == [pytest.approx(-0.2)] * 4  # 120 / 100 - 1 = 0.2, negated
    assert all(math.isnan(value) for value in got[4:])


def test_c08_2_the_nearest_candidate_is_the_opening_balance() -> None:
    near, far = _assets_period(_ASSET_END - timedelta(days=360), 100.0), _assets_period(_ASSET_END - timedelta(days=372), 90.0)
    for periods in ([near, far], [far, near]):  # 5 days from the target against 7 days
        assert sm.opening_balance(periods, _ASSET_END, ["total_assets"]).values["total_assets"] == 100.0
