"""Wave 2 adversarial hardening regression tests (N11-N19).

Each test proves an independently reproduced valuation, fundamentals, ETF,
fixed-income, fund-peer, or Sparebank defect fails before repair and passes
afterward without weakening any existing contract.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from etf_cockpit.analysis.fixed_income_analytics import (
    ContractualCashFlow,
    DayCountConvention,
    FixedIncomeValuationInput,
    ObservedBondPrice,
)
from etf_cockpit.analysis.fund_analysis import (
    FUND_RETURN_CONTRACT,
    FundAnalysisRecord,
    FundLifecycleRisk,
    FundReturnDecomposition,
    load_fund_analysis_config,
)
from etf_cockpit.analysis.fund_peers import FundPeerFund, build_fund_peer_cohort
from etf_cockpit.analysis.sparebank import analyse_sparebank_ec
from etf_cockpit.analysis.stock_metrics import Period
from etf_cockpit.analysis import stock_universe as su
from etf_cockpit.application import fixed_income_views as fi_views
from etf_cockpit.application.stock_views import _fiscal_rows
from etf_cockpit.data.classification import ClassificationEvidence, resolve_instrument_context
from etf_cockpit.data.contracts import SourceAuthority
from etf_cockpit.data.fund_identity import FundShareClass, FundStructure
from etf_cockpit.data import stock_fundamentals as store
from etf_cockpit.data.stock_research import (
    _actual_for_period,
    _period_rows,
    _valuation_inputs_comparable,
    build_stock_research_report,
    valuation_analysis,
)
from etf_cockpit.features import etf_economics as feat_etf_econ


UTC = timezone.utc
SHA = hashlib.sha256(b"wave2-fixture").hexdigest()
SPAREBANK_FIXTURES = Path(__file__).parent / "fixtures" / "sparebank"


def _stock_research_statements() -> pd.DataFrame:
    rows = []
    for year, revenue, op_inc, ni, fcf, equity, debt, cash, pre_tax, tax, shares in (
        (2022, 800.0, 120.0, 90.0, 80.0, 400.0, 200.0, 50.0, 115.0, 25.0, 100.0),
        (2023, 900.0, 135.0, 100.0, 90.0, 450.0, 200.0, 60.0, 130.0, 30.0, 100.0),
        (2024, 1000.0, 150.0, 112.0, 100.0, 500.0, 200.0, 70.0, 145.0, 33.0, 100.0),
    ):
        period_end = f"{year}-12-31"
        filed = f"{year + 1}-02-15T00:00:00Z"
        for metric, value in (
            ("revenue", revenue),
            ("operating_income", op_inc),
            ("net_income", ni),
            ("free_cash_flow", fcf),
            ("equity", equity),
            ("debt", debt),
            ("cash", cash),
            ("income_before_tax", pre_tax),
            ("tax_expense", tax),
            ("shares_outstanding", shares),
        ):
            rows.append(
                {
                    "instrument_id": "ACME",
                    "canonical_metric": metric,
                    "value": value,
                    "period_type": "annual",
                    "period_key": f"FY{year}",
                    "period_end": period_end,
                    "fiscal_year": str(year),
                    "fiscal_period": "FY",
                    "filed": filed,
                    "effective_at": period_end,
                    "known_at": filed,
                    "currency": "EUR",
                    "consolidation_scope": "consolidated",
                    "source_id": f"sec:{year}:{metric}",
                    "restatement_kind": "original",
                    "accession": f"000-{year}",
                }
            )
    return pd.DataFrame(rows)


def test_n11_etf_economics_midnight_decision_and_mixed_minor_unit_currency() -> None:
    """N11 (A.C3.S09.N003): explicit midnight UTC timestamp must not promote to 23:59:59Z,
    and _native_currency must preserve minor units (GBp) and reject mixed currencies.
    """
    midnight_str = feat_etf_econ._as_of_timestamp("2025-06-10T00:00:00Z", None)
    midnight_dt = feat_etf_econ._as_of_timestamp(datetime(2025, 6, 10, 0, 0, 0, tzinfo=UTC), None)
    date_only_str = feat_etf_econ._as_of_timestamp("2025-06-10", None)
    date_only_obj = feat_etf_econ._as_of_timestamp(date(2025, 6, 10), None)

    assert midnight_str == pd.Timestamp("2025-06-10T00:00:00Z")
    assert midnight_dt == pd.Timestamp("2025-06-10T00:00:00Z")
    assert date_only_str == pd.Timestamp("2025-06-10T23:59:59Z")
    assert date_only_obj == pd.Timestamp("2025-06-10T23:59:59Z")

    cfg = SimpleNamespace(universe=SimpleNamespace(find=lambda _iid: None))
    gbp_mixed = pd.DataFrame({"currency": ["GBP", "GBp"]})
    assert feat_etf_econ._native_currency(cfg, gbp_mixed, "ETF-UK") is None
    gbp_pence = pd.DataFrame({"currency": ["GBp", "GBp"]})
    assert feat_etf_econ._native_currency(cfg, gbp_pence, "ETF-UK") == "GBp"


def test_n12_stock_research_quarter_rows_do_not_receive_fy_alias() -> None:
    """N12 (B.C4.S10.N001): quarterly rows must not get FY{year} alias, so full-year
    actual lookup returns FY2025 revenue instead of Q1 revenue.
    """
    frame = pd.DataFrame(
        [
            {
                "canonical_metric": "revenue",
                "value": 250.0,
                "period_type": "quarterly",
                "period_key": "2025Q1",
                "period_end": "2025-03-31",
                "fiscal_year": "2025",
                "filed": "2025-05-01T00:00:00Z",
                "restatement_kind": "original",
                "accession": "q1",
                "source_id": "src-q1",
            },
            {
                "canonical_metric": "revenue",
                "value": 1000.0,
                "period_type": "annual",
                "period_key": "2025FY",
                "period_end": "2025-12-31",
                "fiscal_year": "2025",
                "filed": "2026-02-20T00:00:00Z",
                "restatement_kind": "original",
                "accession": "fy",
                "source_id": "src-fy",
            },
        ]
    )
    periods = _period_rows(frame)
    quarter_row = next(row for row in periods if row["period_key"] == "2025Q1")
    assert "FY2025" not in quarter_row["period_aliases"]
    assert "2025" not in quarter_row["period_aliases"]
    assert _actual_for_period(periods, "revenue", "FY2025") == pytest.approx(1000.0)


def test_n13_stock_research_reverse_dcf_gap_and_capital_efficiency_reject_future_known_provenance() -> None:
    """N13 (B.C5.S06.N001): reverse-DCF reference and capital-efficiency assumption
    provenance with known_at > as_known_at must fail PIT timing checks.
    """
    statements = _stock_research_statements()
    as_known_at = "2025-06-01T00:00:00Z"
    market_inputs = {
        "share_price": 12.0,
        "market_cap": 1200.0,
        "shares_outstanding": 100.0,
        "share_count_period_end": "2024-12-31",
        "reporting_currency": "EUR",
        "share_price_source_id": "mkt:px",
        "share_price_effective_at": "2025-05-30",
        "share_price_known_at": "2025-05-30T20:00:00Z",
        "market_cap_source_id": "mkt:cap",
        "market_cap_effective_at": "2025-05-30",
        "market_cap_known_at": "2025-05-30T20:00:00Z",
        "shares_outstanding_source_id": "mkt:sh",
        "shares_outstanding_effective_at": "2024-12-31",
        "shares_outstanding_known_at": "2025-02-15T00:00:00Z",
    }
    assumptions = {
        "as_of": "2025-05-30T00:00:00Z",
        "forecast_years": 5,
        "discount_rate": 0.09,
        "cost_of_equity": 0.09,
        "wacc": 0.09,
        "terminal_growth": 0.02,
        "cash_flow_claim_type": "fcfe",
        "tax_rate": 0.25,
        "cost_of_capital": 0.09,
        "source_provenance": {
            "dcf": {
                "source_id": "assump:dcf",
                "effective_at": "2025-05-30",
                "known_at": "2025-05-30T00:00:00Z",
            },
            "tax_rate": {
                "source_id": "future:tax",
                "effective_at": "2025-05-30",
                "known_at": "2025-08-01T00:00:00Z",
            },
            "cost_of_capital": {
                "source_id": "future:wacc",
                "effective_at": "2025-05-30",
                "known_at": "2025-08-01T00:00:00Z",
            },
        },
        "reverse_dcf_reference": {
            "growth": 0.08,
            "source_provenance": [
                {
                    "source_id": "future:rev-ref",
                    "effective_at": "2025-05-30",
                    "known_at": "2025-08-01T00:00:00Z",
                }
            ],
        },
    }
    val = valuation_analysis(
        statements,
        instrument_id="ACME",
        market_inputs=market_inputs,
        assumptions=assumptions,
        as_known_at=as_known_at,
        strict_comparability=False,
        sector="Industrials",
        classification_context={"sector": "Industrials", "status": "resolved"},
    )
    assert val["reverse_dcf"]["status"] == "available"
    assert val["reverse_dcf_gap"]["status"] == "unavailable"

    report = build_stock_research_report(
        statements,
        instrument_id="ACME",
        sector="Industrials",
        classification_context={"sector": "Industrials", "status": "resolved"},
        market_inputs=market_inputs,
        assumptions=assumptions,
        as_known_at=as_known_at,
    )
    cap_metrics = report["capital_efficiency"]["reported"]["metrics"]
    assert cap_metrics["economic_profit_spread"]["source_timing_status"] == "unavailable"


def test_n14_stock_research_strict_valuation_rejects_mixed_period_types_and_gbp_pence() -> None:
    """N14 (B.C4.S06.N001 + GBp): strict valuation comparability must reject same-end-date
    annual FCF mixed with quarterly Q4 revenue, and GBP statements vs GBp market currency.
    """
    frame = pd.DataFrame(
        [
            {
                "canonical_metric": "free_cash_flow",
                "value": 400.0,
                "period_type": "annual",
                "period_end": "2025-12-31",
                "filed": "2026-02-20T00:00:00Z",
                "currency": "GBP",
                "consolidation_scope": "consolidated",
            },
            {
                "canonical_metric": "revenue",
                "value": 300.0,
                "period_type": "quarterly",
                "period_end": "2025-12-31",
                "filed": "2026-02-20T00:00:00Z",
                "currency": "GBP",
                "consolidation_scope": "consolidated",
            },
        ]
    )
    mixed_period = _valuation_inputs_comparable(
        frame,
        ("free_cash_flow", "revenue"),
        {"reporting_currency": "GBP"},
    )
    assert mixed_period["status"] == "unavailable"

    annual_only = frame.assign(period_type="annual")
    gbp_vs_pence = _valuation_inputs_comparable(
        annual_only,
        ("free_cash_flow", "revenue"),
        {"reporting_currency": "GBp"},
    )
    assert gbp_vs_pence["status"] == "unavailable"


def test_n15_stock_universe_bar_currency_priority_gbp_pence_and_historical_pe_series() -> None:
    """N15 (B.C3.S03.N001 & B.C5.S03.N001): bar currency must take precedence over snapshot
    quote_currency, unscaled GBp bars must keep GBp currency, and historical month-end series
    must normalise per-bar GBp/GBP and exclude foreign-currency bars.
    """
    cfg = {"reporting": {"minor_currency_units": {"GBp": ["GBP", 0.01]}}}
    fx = pd.DataFrame(columns=store.FX_COLUMNS)
    decision = datetime(2026, 4, 15, 12, 0, tzinfo=UTC)

    eur_prices = pd.DataFrame(
        {
            "etf_id": ["T"] * 2,
            "date": pd.to_datetime(["2026-03-31", "2026-04-10"]),
            "close": [98.0, 100.0],
            "currency": ["EUR", "EUR"],
            "stock_splits": [0.0, 0.0],
            "actions_evidenced": [True, True],
        }
    )
    snapshot_usd = {"quote_currency": "USD", "known_at": "2026-04-10T10:00:00Z"}
    market_eur = su.market_inputs(eur_prices, snapshot_usd, "EUR", decision, fx, cfg)
    assert market_eur.price == pytest.approx(100.0)
    assert market_eur.price_currency == "EUR"

    gbp_pence_prices = pd.DataFrame(
        {
            "etf_id": ["UK"] * 2,
            "date": pd.to_datetime(["2026-03-31", "2026-04-10"]),
            "close": [4800.0, 5000.0],
            "currency": ["GBp", "GBp"],
            "stock_splits": [0.0, 0.0],
            "actions_evidenced": [True, True],
        }
    )
    market_pence = su.market_inputs(gbp_pence_prices, None, "GBP", decision, fx, cfg)
    assert market_pence.price == pytest.approx(5000.0)
    assert market_pence.price_currency == "GBp"

    ambiguous_yahoo = gbp_pence_prices.assign(source="yfinance")
    market_ambiguous = su.market_inputs(ambiguous_yahoo, None, "GBP", decision, fx, cfg)
    assert market_ambiguous.price is None
    assert "currency_unit_ambiguous" in market_ambiguous.unavailable_reason
    assert market_ambiguous.price_series == ()

    mixed_hist = pd.DataFrame(
        {
            "etf_id": ["UK2"] * 4,
            "date": pd.to_datetime(["2026-01-30", "2026-02-27", "2026-03-31", "2026-04-10"]),
            "close": [1000.0, 12.0, 1100.0, 10.0],
            "currency": ["GBp", "USD", "GBp", "GBP"],
            "stock_splits": [0.0, 0.0, 0.0, 0.0],
            "actions_evidenced": [True, True, True, True],
        }
    )
    market_mixed = su.market_inputs(mixed_hist, None, "GBP", decision, fx, cfg)
    assert market_mixed.price_currency == "GBP"
    series_map = dict(market_mixed.price_series)
    assert date(2026, 2, 27) not in series_map  # USD bar excluded without daily FX
    assert series_map[date(2026, 1, 30)] == pytest.approx(10.0)  # 1000 GBp -> 10 GBP
    assert series_map[date(2026, 3, 31)] == pytest.approx(11.0)  # 1100 GBp -> 11 GBP


def test_n16_fixed_income_screener_rejects_saved_valuation_with_stale_observed_price(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N16 (B.C2.S13.N001): saved bond valuation with recent decision_time but 500-day-old
    observed_price.as_of must be rejected by maximum_observation_age_days.
    """
    decision = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)
    stale_observed = ObservedBondPrice(
        clean_price=Decimal("99.50"),
        currency="EUR",
        price_unit="per_100",
        source_id="stale-vendor",
        source_checksum=SHA,
        as_of=datetime(2025, 5, 1, 12, 0, tzinfo=UTC),  # > 500 days old
        retrieved_at=datetime(2025, 5, 1, 12, 5, tzinfo=UTC),
    )
    saved_val = FixedIncomeValuationInput(
        instrument_id="BOND-STALE",
        terms_version_id="terms-v1",
        currency="EUR",
        face_value=Decimal("100"),
        settlement_date=date(2026, 10, 1),
        maturity_date=date(2028, 10, 1),
        coupon_rate=Decimal("0.05"),
        coupon_frequency=1,
        day_count=DayCountConvention.ACT_ACT_ISDA,
        cashflows=(
            ContractualCashFlow(
                date(2027, 10, 1),
                Decimal("5"),
                "coupon",
                "terms-v1",
                date(2026, 10, 1),
                date(2027, 10, 1),
            ),
            ContractualCashFlow(
                date(2028, 10, 1),
                Decimal("5"),
                "coupon",
                "terms-v1",
                date(2027, 10, 1),
                date(2028, 10, 1),
            ),
            ContractualCashFlow(date(2028, 10, 1), Decimal("100"), "principal", "terms-v1"),
        ),
        decision_time=datetime(2026, 9, 30, 12, 0, tzinfo=UTC),  # recent decision_time!
        clean_price=Decimal("99.50"),
        observed_price=stale_observed,
    )
    # Write a minimal valid screener config (max_age=30 days)
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "fixed_income_returns_v1.yaml").write_text(
        "\n".join(
            [
                "schema_version: 1",
                "horizon_days: 90",
                "rate_shock_bps: 50",
                "spread_shock_bps: 50",
                "base_currency: EUR",
                "maximum_observation_age_days: 30",
                "minimum_peer_support: 1",
                "top_n: 5",
                "bootstrap_samples: 10",
                "ranking_seed: 7",
                "risk_penalty_bps_per_duration_year: 10",
                "maturity_buckets_years: [1, 3, 5, 10]",
                "duration_buckets_years: [1, 3, 5, 10]",
            ]
        ),
        encoding="utf-8",
    )

    class _FakeTerms:
        instrument_id = "BOND-STALE"
        version_id = "terms-v1"
        security_type = "corporate_bond"
        issuer_id = "ISSUER-1"
        country = "DE"
        currency = "EUR"
        seniority = "senior_unsecured"
        coupon_type = "fixed_rate"
        maturity_date = date(2028, 10, 1)

    class _FakeResolution:
        status = "available"
        terms = _FakeTerms()
        coupon_schedule = ()
        redemption_schedule = ()
        reason_codes = ()

    class _FakeTermsStore:
        def __init__(self, _root: Path) -> None:
            pass

        def __enter__(self) -> _FakeTermsStore:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def resolve(self, _iid: str, **_kwargs: object) -> _FakeResolution:
            return _FakeResolution()

    monkeypatch.setattr(fi_views, "fixed_income_terms_exists", lambda _root: True)
    monkeypatch.setattr(fi_views, "FixedIncomeTermsStore", _FakeTermsStore)
    monkeypatch.setattr(fi_views, "classification_store_exists", lambda _root: False)
    monkeypatch.setattr(
        fi_views,
        "_fixed_income_saved_valuation_inputs",
        lambda _root, _dt: {"BOND-STALE": saved_val},
    )
    monkeypatch.setattr(fi_views, "_fixed_income_saved_risk_inputs", lambda _root, _dt: {})
    monkeypatch.setattr(
        fi_views,
        "load_fixed_income_market_data_projection",
        lambda _iid, **_kwargs: {"status": "unavailable", "observations": [], "precise_liquidity_available": False},
    )
    monkeypatch.setattr(fi_views, "_persist_fixed_income_screener_snapshot", lambda _root, _snap: False)

    result = fi_views.load_fixed_income_screener(
        storage_root=tmp_path,
        decision_time=decision,
        instrument_ids=("BOND-STALE",),
    )
    row = result["rows"][0]
    assert "canonical_valuation_stale_or_terms_mismatch" in row["reason_codes"]
    assert row["baseline_total_return"] is None


def test_n17_stock_views_fiscal_rows_block_invalid_conflicted_and_stale_facts() -> None:
    """N17 (E.C5.S02.N001): fiscal FY table must gate every field through Period.usable
    and never print blocked values or derive FCF from invalid CFO/capex.
    """
    period = Period(
        period_end=date(2025, 12, 31),
        period_type="FY",
        known_at=datetime(2026, 2, 15, tzinfo=UTC),
        currency="EUR",
        source="sec_edgar",
        values={
            "revenue": 9_999_000_000.0,
            "ebit": 1_234_000_000.0,
            "__currency_ebit": "currency_mismatch",
            "net_income_parent": 500_000_000.0,
            "cfo": 700_000_000.0,
            "capex": 200_000_000.0,
            "equity_parent": 3_000_000_000.0,
        },
        value_status={
            "revenue": "conflicted",
            "cfo": "invalid",
            "equity_parent": "stale",
        },
    )
    rows = _fiscal_rows([period], "EUR")
    assert len(rows) == 1
    row = rows[0]
    assert row["revenue"].startswith("—") and "conflicted" in row["revenue"]
    assert row["ebit"].startswith("—") and "conflicted" in row["ebit"]
    assert row["fcf"].startswith("—") and "invalid" in row["fcf"]
    assert row["equity"].startswith("—") and "stale" in row["equity"]
    assert not row["net_income"].startswith("—")


def test_n18_sparebank_scorecard_rejects_conflicted_valuation_assumptions_and_nonpositive_price() -> None:
    """N18 (B.C4.S23.N001): conflicting valuation aliases (cost_of_equity vs k) must withhold
    assumption-dependent ROE spread and owner-value scorecard ratings; negative price must withhold.
    """
    evidence = json.loads((SPAREBANK_FIXTURES / "teaching_bank.json").read_text(encoding="utf-8"))
    bank_metrics = (
        {"metric": "cost_of_risk", "value": 0.001, "source_id": "fixture:cost-of-risk"},
        {"metric": "cost_income_ratio", "value": 0.4, "source_id": "fixture:cost-income"},
    )
    bank_econ = {
        "reported_earnings": 100.0,
        "average_common_equity": 1000.0,
        "cet1": 150.0,
        "ppp": 0.0,
        "credit_loss": 0.0,
        "rwa": 1000.0,
        "target_ratio": 0.1,
        "funding": {"lcr": 2.0, "nsfr": 1.2, "provenance": {"lcr": "fixture:lcr", "nsfr": "fixture:nsfr"}},
        "provenance": {name: f"fixture:{name}" for name in ("cet1", "ppp", "credit_loss", "rwa", "target_ratio")},
    }
    conflicted = analyse_sparebank_ec(
        evidence,
        decision_time="2025-01-02T00:00:00Z",
        price=100.0,
        bank_metrics=bank_metrics,
        bank_economics_evidence=bank_econ,
        valuation_assumptions={
            "cost_of_equity": 0.05,
            "k": 0.12,
            "long_run_growth": 0.02,
            "central_owner_value_per_ec": 130.0,
        },
    )
    assert conflicted.valuation["status"] == "unavailable"
    assert conflicted.valuation["central_owner_value_per_ec"]["status"] == "unavailable"
    roe_input = next(
        row for row in conflicted.scorecard.axes["efficiency_normalised_earnings"]["inputs"]
        if row["id"] == "normalised_roe_minus_cost_of_equity_pp"
    )
    assert roe_input["value"] is None
    assert roe_input["rating_10"] is None
    owner_input = conflicted.scorecard.axes["owner_valuation_expectations"]["inputs"][0]
    assert owner_input["id"] == "owner_value_vs_decision_price_pct"
    assert owner_input["rating_10"] is None

    neg_price = analyse_sparebank_ec(
        evidence,
        decision_time="2025-01-02T00:00:00Z",
        price=-100.0,
        bank_metrics=bank_metrics,
        bank_economics_evidence=bank_econ,
        valuation_assumptions={"central_owner_value_per_ec": 130.0, "cost_of_equity": 0.05},
    )
    owner_input = neg_price.scorecard.axes["owner_valuation_expectations"]["inputs"][0]
    assert owner_input["id"] == "owner_value_vs_decision_price_pct"
    assert owner_input["rating_10"] is None


def test_n19_fund_peers_preserves_asset_class_when_early_optional_dimension_missing() -> None:
    """N19 (B.C5.S09.N001): missing optional early dimension (benchmark_objective) must not
    truncate before asset_class or fall back past asset_class to mix equity and bond funds.
    """
    decision = "2025-01-02T00:00:00Z"
    effective = "2025-01-01T00:00:00Z"

    def make_fund(fid: str, cid: str, *, asset_class: str, ret: str) -> FundPeerFund:
        fields = {
            "instrument_type": "ordinary_fund",
            "asset_class": asset_class,
            "share_class_id": cid,
            "fund_structure": "unit_trust",
            "mandate": "active",
            "asset_region": "global",
            "dealing_liquidity_class": "daily",
        }
        evidence = tuple(
            ClassificationEvidence(
                evidence_id=f"{cid}:{name}",
                instrument_id=cid,
                field=name,
                value=value,
                source="fixture",
                authority=SourceAuthority.OFFICIAL,
                source_id=f"classification:{cid}:{name}",
                confidence=0.95,
                valid_from="2020-01-01T00:00:00Z",
                available_at="2020-01-02T00:00:00Z",
            )
            for name, value in fields.items()
        )
        ctx = resolve_instrument_context(evidence, instrument_id=cid, effective_at=effective, decision_time=decision)
        decomp = FundReturnDecomposition(
            contract_version=FUND_RETURN_CONTRACT,
            fund_id=fid,
            share_class_id=cid,
            decision_time=datetime(2025, 1, 2, tzinfo=UTC),
            requested_horizon="1Y",
            status="available",
            nav_currency="EUR",
            selected_currency="EUR",
            distribution_policy="accumulating",
            currency_hedge_policy="unhedged",
            hedge_currency=None,
            start_nav_date=date(2024, 1, 1),
            end_nav_date=date(2025, 1, 1),
            start_nav_per_share=Decimal("100"),
            end_nav_per_share=Decimal("100") * (Decimal(1) + Decimal(ret)),
            nav_change_return=Decimal(ret),
            reinvested_distributions_return=Decimal("0"),
            class_fee_return=Decimal("0"),
            fx_return=Decimal("0"),
            fx_start_rate=Decimal("1"),
            fx_end_rate=Decimal("1"),
            total_return=Decimal(ret),
            residual=Decimal("0"),
            reconciliation_tolerance=Decimal("0.000001"),
            reason_codes=(),
            evidence_references=(f"return:{cid}",),
        )
        rec = FundAnalysisRecord(
            contract_version="fund-analysis.v1",
            record_id=f"rec-{cid}",
            fund_id=fid,
            share_class_id=cid,
            decision_time=datetime(2025, 1, 2, tzinfo=UTC),
            status="available",
            benchmark_id=None,
            total_fee_bps=Decimal("50"),
            fee_stack_status="complete",
            return_decomposition=decomp,
            lifecycle_risk=FundLifecycleRisk(
                "fund-lifecycle-risk.v1", False, False, False, False, False, ()
            ),
            metric_applicability=(),
            blockers=(),
            assumptions=(),
            evidence_references=(f"return:{cid}",),
        )
        return FundPeerFund(
            analysis_record=rec,
            share_class=FundShareClass(
                cid,
                fid,
                "accumulating",
                (f"source:{cid}",),
                f"distribution:{cid}",
            ),
            structure=FundStructure.ORDINARY_FUND,
            context=ctx,
        )

    config = replace(load_fund_analysis_config(), peer_minimum_support=3)
    target = make_fund("EQ-TARGET", "EQ-TARGET-A", asset_class="equity", ret="0.12")
    peers = (
        make_fund("EQ-PEER-1", "EQ-PEER-1-A", asset_class="equity", ret="0.10"),
        make_fund("BD-PEER-1", "BD-PEER-1-A", asset_class="fixed_income", ret="0.02"),
        make_fund("BD-PEER-2", "BD-PEER-2-A", asset_class="fixed_income", ret="0.03"),
        make_fund("BD-PEER-3", "BD-PEER-3-A", asset_class="fixed_income", ret="0.04"),
    )
    result = build_fund_peer_cohort(
        target,
        peers,
        effective_at=effective,
        decision_time=decision,
        config=config,
    )
    assert "asset_class" in result.cohort.cohort_key
    assert all(not member.startswith("BD-PEER-") for member in result.cohort.members)
    assert result.cohort.members == ("EQ-PEER-1-A",)
    assert result.status == "unavailable"
    assert result.abstention_reason == "insufficient_peer_support"
