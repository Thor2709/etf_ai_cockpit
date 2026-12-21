"""Focused regression tests for issue #937 fundamentals semantics."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from etf_cockpit.analysis import stock_metrics as sm
from etf_cockpit.analysis.stock_evidence import MarketInputs, _Builder, build_stock_evidence
from etf_cockpit.data import stock_fundamentals as store
from etf_cockpit.data import stock_sources as sources
from etf_cockpit.data.capital_efficiency import capital_efficiency_analysis
from etf_cockpit.data.stock_fundamentals import load_stock_config
from etf_cockpit.data.stock_research import profitability_analysis, valuation_analysis

UTC = timezone.utc
DECISION = datetime(2026, 10, 12, 12, 0, tzinfo=UTC)
CONFIG = load_stock_config()


def _fact(start: str | None, end: str, value: float, filed: str) -> dict[str, object]:
    row: dict[str, object] = {"end": end, "val": value, "filed": filed}
    if start is not None:
        row["start"] = start
    return row


def _sec_payload(*, facts: dict[str, object] | None = None) -> dict[str, object]:
    base: dict[str, object] = {
        "Revenues": {"units": {"USD": [_fact("2025-01-01", "2025-12-31", 500.0, "2026-02-10")]}},
        "NetCashProvidedByUsedInOperatingActivities": {
            "units": {"USD": [_fact("2025-01-01", "2025-12-31", 80.0, "2026-02-10")]}
        },
    }
    base.update(facts or {})
    return {"facts": {"us-gaap": base, "dei": {}}}


def _period(
    year: int,
    *,
    known_at: str | None = None,
    source: str = "sec_edgar",
    **overrides: float,
) -> sm.Period:
    values: dict[str, float] = {
        "revenue": 100.0 + year,
        "gross_profit": 40.0,
        "ebit": 20.0,
        "da": 5.0,
        "pretax_income": 18.0,
        "income_tax": 4.5,
        "net_income_parent": 12.0,
        "cfo": 25.0,
        "capex": 8.0,
        "dividends_paid": 2.0,
        "equity_parent": 100.0 + year,
        "minority_interest": 0.0,
        "ib_debt": 30.0,
        "lease_liabilities": 5.0,
        "cash_sti": 10.0,
        "shares_outstanding": 10.0,
    }
    values.update(overrides)
    known = datetime.fromisoformat(known_at or f"{year + 1}-02-15").replace(tzinfo=UTC)
    return sm.Period(date(year, 12, 31), "FY", known, "EUR", source, values,
                     field_sources={"shares_outstanding": "sec_dei"})


def test_cash_only_sec_balance_keeps_cash_and_uses_a_covered_lower_bound() -> None:
    payload = _sec_payload(
        facts={
            "CashAndCashEquivalentsAtCarryingValue": {
                "units": {"USD": [_fact(None, "2025-12-31", 100.0, "2026-02-10")]}
            },
            "LongTermDebtNoncurrent": {"units": {"USD": [_fact(None, "2025-12-31", 120.0, "2026-02-10")]}},
            "LongTermDebtCurrent": {"units": {"USD": [_fact(None, "2025-12-31", 30.0, "2026-02-10")]}},
        }
    )
    row = next(r for r in sources.parse_edgar_companyfacts(payload, CONFIG, source_ref="test") if r["period_type"] == "FY")

    assert row["cash"] == 100.0
    assert "cash_sti" not in row  # missing STI is unknown, never zero-filled
    periods = store.periods_for("T", pd.DataFrame([{**row, "instrument_id": "T"}]), ["sec_edgar"])
    evidence = build_stock_evidence("T", periods, DECISION, MarketInputs(), None, CONFIG)
    net_debt = evidence.metrics["net_debt"]
    assert net_debt.value == 50.0
    assert "lower bound" in net_debt.formula and "short-term investments are unknown" in net_debt.formula


def test_intangible_only_capex_is_retained_as_partial_and_fcf_fails_closed() -> None:
    payload = _sec_payload(
        facts={
            "PaymentsToAcquireIntangibleAssets": {
                "units": {"USD": [_fact("2025-01-01", "2025-12-31", 20.0, "2026-02-10")]}
            }
        }
    )
    row = next(r for r in sources.parse_edgar_companyfacts(payload, CONFIG, source_ref="test") if r["period_type"] == "FY")

    assert row["capex_extra"] == 20.0
    assert "capex" not in row  # the total remains partial without the PPE leg
    period = store.periods_for("T", pd.DataFrame([{**row, "instrument_id": "T"}]), ["sec_edgar"])[0]
    evidence = build_stock_evidence("T", [period], DECISION, MarketInputs(), None, CONFIG)
    assert evidence.metrics["fcf"].status == sm.UNAVAILABLE
    assert "partial" in str(evidence.metrics["fcf"].reason)


def _research_statements() -> pd.DataFrame:
    metrics = {
        2024: {"net_income": 12.0, "equity": 55.0, "operating_income": 18.0, "debt": 40.0, "cash": 8.0, "income_before_tax": 24.0, "tax_expense": 6.0},
        2025: {"net_income": 15.0, "equity": 60.0, "operating_income": 22.0, "debt": 37.0, "cash": 10.0, "income_before_tax": 20.0, "tax_expense": 5.0},
        2026: {"net_income": 20.0, "equity": 68.0, "operating_income": 27.0, "debt": 35.0, "cash": 12.0, "income_before_tax": 18.0, "tax_expense": 4.5},
    }
    rows = []
    for year, period_values in metrics.items():
        for metric, value in period_values.items():
            rows.append(
                {
                    "instrument_id": "ACME",
                    "canonical_metric": metric,
                    "value": value,
                    "period_type": "annual",
                    "period_key": f"FY{year}",
                    "period_end": f"{year}-12-31",
                    "fiscal_year": year,
                    "source_id": f"filing-{year}",
                    "filed": f"{year + 1}-02-15",
                    "restatement_kind": "reported",
                }
            )
    return pd.DataFrame(rows)


@pytest.mark.parametrize("lease", [0.0, 20.0])
def test_roe_roic_formula_parity_across_metrics_research_and_capital_efficiency(lease: float) -> None:
    frame = _research_statements()
    lease_rows = frame[frame["canonical_metric"].eq("debt")].copy()
    lease_rows["canonical_metric"] = "lease_liabilities"
    lease_rows["value"] = lease
    frame = pd.concat([frame, lease_rows], ignore_index=True)
    research = profitability_analysis(frame, instrument_id="ACME", tax_rate=0.25)
    comparable_frame = frame.assign(currency="EUR", consolidation_scope="consolidated", end=frame["period_end"], start=frame["fiscal_year"].astype(str) + "-01-01", fiscal_period="FY")
    strict = profitability_analysis(comparable_frame, instrument_id="ACME", tax_rate=0.25, strict_comparability=True, sector="Technology")
    assert strict["metrics"]["roic"]["value"] == pytest.approx(research["metrics"]["roic"]["value"])
    capital = capital_efficiency_analysis(frame, instrument_id="ACME", tax_rate=0.25, profitability_output=research)
    metrics_roe = sm.roe(20.0, 60.0, 68.0)
    metrics_roic = sm.roic(20.25, 87.0 + lease, 91.0 + lease)

    native = build_stock_evidence("T", [_period(2025, equity_parent=68.0, ib_debt=35.0, cash_sti=12.0, lease_liabilities=lease, ebit=27.0)], DECISION, MarketInputs(), None, CONFIG)
    assert native.metrics["roic"].value == pytest.approx(metrics_roic.value)
    assert research["metrics"]["roe"]["value"] == pytest.approx(metrics_roe.value)
    assert research["metrics"]["roic"]["value"] == pytest.approx(metrics_roic.value)
    assert capital["reported"]["metrics"]["roic"]["value"] == pytest.approx(metrics_roic.value)
    assert research["metrics"]["roe"]["formula"] == metrics_roe.formula
    assert research["metrics"]["roic"]["formula"] == capital["reported"]["metrics"]["roic"]["formula"]


@pytest.mark.parametrize("source", ["yfinance", "sec_edgar"])
def test_stale_report_is_display_only_and_never_score_eligible(source: str) -> None:
    stale_periods = [
        _period(2023, known_at="2026-10-12", source=source),
        _period(2024, known_at="2026-10-12", source=source),
    ]
    evidence = build_stock_evidence("T", stale_periods, DECISION, MarketInputs(price=50.0, price_currency="EUR"), None, CONFIG)
    quality = evidence.components["stock_quality"]

    assert quality.score_10 is None
    assert quality.status == "stale"
    assert quality.freshness == "stale"
    assert quality.used_count == 0
    assert quality.input_count == 6
    assert "shown but not scored" in quality.why


def test_stale_metrics_do_not_inflate_quality_evidence() -> None:
    periods = [_period(year, known_at="2026-10-12", source="yfinance") for year in (2022, 2023, 2024)]
    evidence = build_stock_evidence("T", periods, DECISION, MarketInputs(price=50.0, price_currency="EUR"), None, CONFIG)
    quality = evidence.components["stock_quality"]

    assert quality.input_count == 6
    assert quality.used == ()
    assert all(item.score is None for item in quality.inputs)


def test_quality_component_exposes_the_two_of_six_case_without_claiming_solvency() -> None:
    periods = [
        sm.Period(
            date(year, 12, 31),
            "FY",
            datetime(year + 1, 2, 15, tzinfo=UTC),
            "EUR",
            "sec_edgar",
            {"revenue": 100.0 + (year - 2021) * 10.0, "net_income_parent": 12.0, "equity_parent": 100.0 + year},
        )
        for year in range(2022, 2026)
    ]
    cohorts = {
        "sector": {
            "roe": {"P1": 0.05, "P2": 0.10, "P3": 0.15},
            "revenue_cagr": {"P1": 0.05, "P2": 0.10, "P3": 0.20},
        }
    }
    quality = build_stock_evidence("T", periods, DECISION, MarketInputs(), None, CONFIG, cohort_values=cohorts).components["stock_quality"]

    assert quality.input_count == 6
    assert quality.used_count == 2
    assert "2 of 6 inputs" in quality.why
    assert quality.status == "available"


@pytest.mark.parametrize("snapshot_shares", [20.0, 100.0], ids=["2-to-1-adr", "10-to-1-split"])
def test_share_count_disagreement_requires_reconciliation(snapshot_shares: float) -> None:
    periods = [_period(year, shares_outstanding=10.0) for year in (2022, 2023, 2024, 2025)]
    market = MarketInputs(
        price=50.0,
        price_currency="EUR",
        price_date=date(2026, 10, 11),
        shares_fallback=snapshot_shares,
        shares_fallback_known_at=datetime(2026, 10, 11, tzinfo=UTC),
    )
    evidence = build_stock_evidence("T", periods, DECISION, market, None, CONFIG)

    assert evidence.metrics["market_cap"].status == sm.UNAVAILABLE
    assert evidence.metrics["market_cap"].value is None
    assert "reconcil" in str(evidence.metrics["market_cap"].reason).lower()
    assert evidence.metrics["pe"].status == sm.UNAVAILABLE


def _nci_payload() -> dict[str, object]:
    return _sec_payload(
        facts={
            "OperatingIncomeLoss": {"units": {"USD": [_fact("2025-01-01", "2025-12-31", 20.0, "2026-02-10")]}},
            "IncomeTaxExpenseBenefit": {"units": {"USD": [_fact("2025-01-01", "2025-12-31", 5.0, "2026-02-10")]}},
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": {"units": {"USD": [_fact("2025-01-01", "2025-12-31", 20.0, "2026-02-10")]}},
            "StockholdersEquity": {"units": {"USD": [_fact(None, "2025-12-31", 100.0, "2026-02-10")]}},
            "LongTermDebtNoncurrent": {"units": {"USD": [_fact(None, "2025-12-31", 30.0, "2026-02-10")]}},
            "LongTermDebtCurrent": {"units": {"USD": [_fact(None, "2025-12-31", 0.0, "2026-02-10")]}},  # reported zero: both long-term portions are verified
            "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [_fact(None, "2025-12-31", 10.0, "2026-02-10")]}},
            "ShortTermInvestments": {"units": {"USD": [_fact(None, "2025-12-31", 0.0, "2026-02-10")]}},
            "NetIncomeLoss": {"units": {"USD": [_fact("2025-01-01", "2025-12-31", 100.0, "2026-02-10")]}},
            "PaymentsToAcquirePropertyPlantAndEquipment": {
                "units": {"USD": [_fact("2025-01-01", "2025-12-31", 10.0, "2026-02-10")]}
            },
            "MinorityInterest": {"units": {"USD": [_fact(None, "2025-12-31", 20.0, "2026-02-10")]}},
            # a complete balance: assets - liabilities - parent equity = minority interest, and a reported zero preferred claim (A-01 fixture rule)
            "Assets": {"units": {"USD": [_fact(None, "2025-12-31", 200.0, "2026-02-10")]}},
            "Liabilities": {"units": {"USD": [_fact(None, "2025-12-31", 80.0, "2026-02-10")]}},
            "PreferredStockValue": {"units": {"USD": [_fact(None, "2025-12-31", 0.0, "2026-02-10")]}},
        }
    )


# NetIncomeLoss is "attributable to the parent" by its us-gaap definition, so it is not in this list (see the next test).
@pytest.mark.parametrize("income_concepts", [["ProfitLoss"], ["OtherConcept", "NetIncomeLoss"], ["OtherConcept"], ["NetIncomeLossAvailableToCommonStockholdersBasic", "NetIncomeLoss"]])
def test_unattributed_consolidated_income_is_unavailable_when_nci_exists(income_concepts: list[str]) -> None:
    """P1-06, B102-N003 and B105-N001: consolidated earnings never stand in for parent income."""
    config = deepcopy(CONFIG)
    config["sec_edgar_concepts"]["net_income_parent"] = income_concepts
    payload = _nci_payload()
    selected = income_concepts[0]
    if selected != "NetIncomeLoss":
        payload["facts"]["us-gaap"][selected] = payload["facts"]["us-gaap"]["NetIncomeLoss"]
    row = next(r for r in sources.parse_edgar_companyfacts(payload, config, source_ref="test") if r["period_type"] == "FY")

    assert "net_income_parent" not in row
    periods = store.periods_for("T", pd.DataFrame([{**row, "instrument_id": "T"}]), ["sec_edgar"])
    assert all(not period.has("net_income_parent") for period in periods), [period.values for period in periods]
    evidence = build_stock_evidence("T", periods, DECISION, MarketInputs(), None, CONFIG)
    assert evidence.metrics["net_income"].status == sm.UNAVAILABLE
    assert "non-controlling interests" in str(evidence.metrics["net_income"].reason)
    assert evidence.metrics["pe"].status == sm.UNAVAILABLE
    assert evidence.metrics["fcf_conversion"].status == sm.UNAVAILABLE
    assert "non-controlling interests" in str(evidence.metrics["fcf_conversion"].reason)

    assert evidence.metrics["roic"].status == sm.UNAVAILABLE
    assert "ownership" in str(evidence.metrics["roic"].reason)

    initial_payload = deepcopy(payload)
    initial_payload["facts"]["us-gaap"]["MinorityInterest"]["units"]["USD"][0]["val"] = 0.0
    initial_payload["facts"]["us-gaap"]["Assets"]["units"]["USD"][0]["val"] = 180.0  # the residual follows the minority interest
    initial = next(r for r in sources.parse_edgar_companyfacts(initial_payload, config, source_ref="first") if r["period_type"] == "FY")
    later = {**row, "known_at": "2026-03-10"}
    fallback = {**initial, "source": "yfinance", "known_at": "2026-03-11"}
    reported_shares = {
        "period_end": initial["period_end"], "period_type": "SHARES", "currency": "",
        "known_at": initial["known_at"], "available_at": initial["known_at"],
        "source": "sec_dei", "shares_outstanding": 10.0,
    }
    versions = store.periods_for("T", pd.DataFrame([{**item, "instrument_id": "T"} for item in (initial, later, fallback, reported_shares)]), ["sec_edgar", "yfinance"])
    market = MarketInputs(price=50.0, price_currency="USD", shares_fallback=10.0, shares_fallback_known_at=datetime(2026, 2, 10, tzinfo=UTC))
    earlier = build_stock_evidence("T", versions, datetime(2026, 2, 20, tzinfo=UTC), market, None, CONFIG)
    assert earlier.metrics["net_income"].value == 100.0
    assert earlier.metrics["pe"].value == 5.0
    assert earlier.metrics["fcf_conversion"].value == 0.7
    assert earlier.metrics["roic"].status == sm.OK
    current = build_stock_evidence("T", versions, DECISION, market, None, CONFIG)
    assert not sm.known_periods(versions, DECISION)[-1].has("net_income_parent")
    # T-J08c: income available to common stockholders is net of NCI by definition, so P/E may use the filer's own figure
    common = sm.known_periods(versions, DECISION)[-1].has("net_income_common")
    assert common == ("NetIncomeLossAvailableToCommonStockholdersBasic" in income_concepts)
    for metric in ("net_income", "pe", "fcf_conversion", "roic"):
        if metric == "pe" and common:
            assert current.metrics["pe"].status == sm.OK and current.metrics["pe"].value == 5.0
            continue
        assert current.metrics[metric].status == sm.UNAVAILABLE
        assert current.metrics[metric].value is None


def test_parent_income_from_net_income_loss_survives_nci_but_consolidated_ratios_stay_unavailable() -> None:
    row = next(r for r in sources.parse_edgar_companyfacts(_nci_payload(), CONFIG, source_ref="test") if r["period_type"] == "FY")

    assert row["net_income_parent"] == 100.0 and row["minority_interest"] == 20.0
    assert json.loads(row["value_status"])["net_income_parent"] == "observed"
    shares = {"period_end": row["period_end"], "period_type": "SHARES", "currency": "", "known_at": row["known_at"],
              "available_at": row["known_at"], "source": "sec_dei", "shares_outstanding": 10.0}
    periods = store.periods_for("T", pd.DataFrame([{**item, "instrument_id": "T"} for item in (row, shares)]), ["sec_edgar"])
    market = MarketInputs(price=50.0, price_currency="USD", shares_fallback=10.0, shares_fallback_known_at=datetime(2026, 2, 10, tzinfo=UTC))
    evidence = build_stock_evidence("T", periods, DECISION, market, None, CONFIG)
    assert evidence.metrics["net_income"].value == 100.0
    assert evidence.metrics["pe"].value == 5.0
    # B105-N001: free cash flow and NOPAT are consolidated, the income and equity parent-only
    for metric in ("fcf_conversion", "roic"):
        assert evidence.metrics[metric].status == sm.UNAVAILABLE
        assert "non-controlling interests" in str(evidence.metrics[metric].reason)


MIXED_SCOPE_METRICS = ("net_margin", "accruals", "piotroski_f", "beneish_m", "ffo", "ffo_yield", "fcf_conversion")
# T-J07 (AUD-007.c): rote uses parent income and parent equity
PARENT_SCOPE_METRICS = ("net_income", "pe", "earnings_yield", "roe", "rote", "net_income_cagr")


def test_under_nci_parent_income_feeds_only_parent_scope_metrics() -> None:
    lines = {"total_liabilities": 150.0, "current_assets": 120.0, "current_liabilities": 60.0, "receivables": 30.0,
             "ppe_net": 90.0, "sga": 10.0, "share_issuance": 0.0, "goodwill": 20.0, "intangibles_ex_goodwill": 5.0,
             "gain_on_property_sales": 1.0, "real_estate_impairment": 0.5}

    def evidence(nci: float):
        periods = [_period(year, minority_interest=nci, total_assets=150.0 + 100.0 + year + nci, **lines) for year in range(2021, 2026)]
        return build_stock_evidence("T", periods, DECISION, MarketInputs(price=50.0, price_currency="EUR", price_date=date(2026, 10, 11)), None, CONFIG).metrics

    without, with_nci = evidence(0.0), evidence(20.0)
    assert all(without[key].status != sm.UNAVAILABLE for key in MIXED_SCOPE_METRICS), {k: without[k].reason for k in MIXED_SCOPE_METRICS}
    for key in MIXED_SCOPE_METRICS:
        assert with_nci[key].status == sm.UNAVAILABLE and with_nci[key].value is None, key
    for key in PARENT_SCOPE_METRICS:
        assert with_nci[key].value == pytest.approx(without[key].value), key


def test_under_nci_roe_keeps_its_observation_count_for_shrinkage() -> None:
    def observations(nci: float) -> int:
        periods = [_period(year, minority_interest=nci) for year in range(2021, 2026)]
        return _Builder("T", periods, DECISION, MarketInputs(), None, CONFIG, None, None)._observations("roe")

    assert observations(20.0) == observations(0.0) == 5


def test_under_nci_a_parent_scope_reason_names_the_real_cause() -> None:
    def reasons(nci: float) -> dict[str, str | None]:
        periods = [sm.Period(date(2025, month, 28), "Q", datetime(2025, month + 1, 20, tzinfo=UTC), "EUR", "sec_edgar",
                             {"net_income_parent": 3.0, "equity_parent": 100.0, "minority_interest": nci}) for month in (3, 6)]
        metrics = build_stock_evidence("T", periods, DECISION, MarketInputs(price=50.0, price_currency="EUR", price_date=date(2026, 10, 11)), None, CONFIG).metrics
        return {key: metrics[key].reason for key in ("net_income", "pe", "roe")}

    assert reasons(20.0) == reasons(0.0)
    assert "consecutive quarters" in str(reasons(20.0)["net_income"])


def _quarter_payload(q1_concept: str) -> dict[str, object]:
    return _sec_payload(facts={
        q1_concept: {"units": {"USD": [_fact("2025-01-01", "2025-03-31", 10.0, "2025-05-01")]}},
        "NetIncomeLoss": {"units": {"USD": [*([_fact("2025-01-01", "2025-03-31", 10.0, "2025-05-01")] if q1_concept == "NetIncomeLoss" else []),
                                            _fact("2025-01-01", "2025-06-30", 25.0, "2025-08-01")]}},
        "MinorityInterest": {"units": {"USD": [_fact(None, "2025-06-30", 5.0, "2025-08-01")]}},
    })


def test_derived_quarter_keeps_parent_income_only_when_every_operand_is_net_income_loss() -> None:
    config = deepcopy(CONFIG)
    config["sec_edgar_concepts"]["net_income_parent"] = ["NetIncomeLoss", "ProfitLoss"]
    q2 = next(r for r in sources.parse_edgar_companyfacts(_quarter_payload("NetIncomeLoss"), config, source_ref="t") if r["period_end"] == "2025-06-30")
    assert q2["net_income_parent"] == 15.0 and json.loads(q2["value_status"])["net_income_parent"] == "derived"
    kept = store.periods_for("T", pd.DataFrame([{**q2, "instrument_id": "T"}]), ["sec_edgar"])[-1]
    assert kept.values["net_income_parent"] == 15.0
    mixed = next(r for r in sources.parse_edgar_companyfacts(_quarter_payload("ProfitLoss"), config, source_ref="t") if r["period_end"] == "2025-06-30")
    assert "net_income_parent" not in mixed  # H1 NetIncomeLoss minus a consolidated ProfitLoss Q1


def _filing_rows(ib_debt: float, status: str) -> list[dict[str, object]]:
    return [{"period_end": f"{2016 + i // 4}-{3 * (i % 4) + 1:02d}-28", "period_type": "Q", "fiscal_year": 2016 + i // 4, "currency": "USD",
             "source": "sec_edgar", "source_ref": "t", "known_at": f"{2016 + i // 4}-{3 * (i % 4) + 2:02d}-20", "revenue": 10.0 + i,
             "ib_debt": ib_debt, "ib_debt_currency": "USD", "value_status": status, "period_days": 90, "reporting_standard": "us-gaap",
             "consolidation_scope": "consolidated", "share_class": "all_classes"} for i in range(40)]


def test_a_reparse_at_the_same_filing_date_wins_and_a_second_refresh_appends_nothing() -> None:
    stored, _ = store.append_period_rows(pd.DataFrame(columns=store.PERIOD_COLUMNS), "T", _filing_rows(0.0, json.dumps({"ib_debt": "partial"})))
    corrected = _filing_rows(80.0, json.dumps({"ib_debt": "derived"}))
    stored, added = store.append_period_rows(stored, "T", corrected)
    assert added == 40  # same known_at (filing date): the corrected parse is a new version, no PIT rule moves

    latest = store.periods_for("T", stored, ["sec_edgar"])
    assert {period.values.get("ib_debt") for period in latest} == {80.0}
    assert all(period.value_status.get("ib_debt") == "derived" for period in latest)
    assert store.append_period_rows(stored, "T", corrected)[1] == 0
    assert store.append_period_rows_batch(stored, "T", corrected) == []


def test_yahoo_acquisition_cannot_be_used_for_a_pre_acquisition_decision() -> None:
    acquired = sm.Period(
        date(2023, 12, 31),
        "FY",
        datetime(2026, 10, 12, tzinfo=UTC),
        "USD",
        "yfinance",
        {"revenue": 500.0},
    )
    decision = datetime(2024, 1, 31, tzinfo=UTC)

    assert sm.known_periods([acquired], decision) == []


def test_diluted_weighted_average_shares_do_not_replace_point_in_time_shares() -> None:
    statements = pd.DataFrame(
        [
            {"instrument_id": "ACME", "canonical_metric": "free_cash_flow", "value": 100.0, "period_type": "annual", "period_key": "FY2025", "period_end": "2025-12-31", "fiscal_year": 2025, "source_id": "filing-2025", "filed": "2026-02-15", "restatement_kind": "reported"},
            {"instrument_id": "ACME", "canonical_metric": "diluted_shares_outstanding", "value": 15.0, "period_type": "annual", "period_key": "FY2025", "period_end": "2025-12-31", "fiscal_year": 2025, "source_id": "filing-2025", "filed": "2026-02-15", "restatement_kind": "reported"},
        ]
    )
    report = valuation_analysis(
        statements,
        instrument_id="ACME",
        market_inputs={"shares_outstanding": 10.0, "market_cap": 1000.0, "net_debt": 0.0},
        assumptions={
            "discount_rate": 0.10,
            "terminal_growth": 0.02,
            "forecast_years": 3,
            "scenarios": {"base": {"growth": 0.05}},
        },
        strict_comparability=False,
    )
    base = report["intrinsic_value"]["scenarios"]["base"]

    assert base["per_share"] == pytest.approx(base["equity_value"] / 10.0)


def test_yahoo_lease_exceeding_total_debt_does_not_create_negative_gross_debt() -> None:
    balance = pd.DataFrame(
        {pd.Timestamp("2025-12-31"): [10.0, 20.0]},
        index=["Total Debt", "Capital Lease Obligations"],
    )
    empty = pd.DataFrame()
    ticker = SimpleNamespace(
        info={"financialCurrency": "EUR", "currency": "EUR", "quoteType": "EQUITY", "longName": "Test"},
        income_stmt=empty,
        cashflow=empty,
        balance_sheet=balance,
        quarterly_income_stmt=empty,
        quarterly_cashflow=empty,
        quarterly_balance_sheet=empty,
        eps_trend=empty,
        eps_revisions=empty,
    )
    result = sources.fetch_yfinance("T", CONFIG, now=DECISION, ticker_factory=lambda _symbol: ticker)

    assert result.rows
    assert "ib_debt" not in result.rows[0]


def test_sparse_newer_statement_row_keeps_previous_cash_flow_evidence() -> None:
    base = {column: None for column in store.PERIOD_COLUMNS}
    base.update(
        instrument_id="T",
        period_end="2025-12-31",
        period_type="FY",
        fiscal_year=2025,
        currency="USD",
        source="sec_edgar",
        source_ref="filing-1",
        known_at="2026-02-15T00:00:00+00:00",
        revenue=500.0,
        cfo=80.0,
        capex=20.0,
    )
    sparse = {**base, "source_ref": "filing-2", "known_at": "2026-03-15T00:00:00+00:00", "revenue": 520.0, "cfo": None, "capex": None}
    frame = pd.DataFrame([base, sparse], columns=store.PERIOD_COLUMNS)

    periods = store.periods_for("T", frame, ["sec_edgar"])
    latest = periods[-1]
    assert latest.known_at == datetime(2026, 3, 15, tzinfo=UTC)
    assert latest.values["revenue"] == 520.0
    assert latest.values["cfo"] == 80.0
    assert latest.values["capex"] == 20.0


def test_cash_sti_currency_conflict_blocks_cash_only_fallback() -> None:
    payload = _sec_payload(facts={
        "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [_fact(None, "2025-12-31", 10.0, "2026-02-10")]}},
        "ShortTermInvestments": {"units": {"EUR": [_fact(None, "2025-12-31", 5.0, "2026-02-10")]}},
        "LongTermDebtNoncurrent": {"units": {"USD": [_fact(None, "2025-12-31", 30.0, "2026-02-10")]}},
    })
    rows = sources.parse_edgar_companyfacts(payload, CONFIG, source_ref="test")
    periods = store.periods_for("T", pd.DataFrame([{**row, "instrument_id": "T"} for row in rows]), ["sec_edgar"])
    metric = build_stock_evidence("T", periods, DECISION, MarketInputs(), None, CONFIG).metrics["net_debt"]
    assert metric.status == sm.UNAVAILABLE
    assert metric.value is None
    assert "currency_mismatch" in str(metric.reason)


def test_sparse_sec_publication_does_not_refresh_carried_stale_fields() -> None:
    old = _period(2023)
    rows = [dict(instrument_id="T", period_end="2023-12-31", period_type="FY", known_at="2024-02-15", currency="EUR", source="sec_edgar", **old.values),
            dict(instrument_id="T", period_end="2023-12-31", period_type="FY", known_at="2026-10-12", currency="EUR", source="sec_edgar", shares_outstanding=11.0)]
    periods = store.periods_for("T", pd.DataFrame(rows), ["sec_edgar"])
    assert periods[-1].values["ebit"] == 20.0
    assert periods[-1].values["__known_at_ebit"] == "2024-02-16T04:59:59.999999+00:00"
    assert len(sm.known_periods(periods, datetime(2024, 3, 1, tzinfo=UTC))) == 1
    evidence = build_stock_evidence("T", periods, DECISION, MarketInputs(), None, CONFIG)
    assert evidence.components["stock_quality"].freshness == "stale"
    assert evidence.components["stock_quality"].used_count == 0
    assert all(item.score is None for item in evidence.components["stock_quality"].inputs)
