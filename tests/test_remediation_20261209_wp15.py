"""Remediation of 2026-12-09, work package WP15, task T-J13: one end-to-end gate on a synthetic universe of six instruments.

Each stage reads the object that the stage before returned; no stage builds its own fixture. The numbers of stage 1 are the
numbers of the unit tests of T-J07 (spec J-07) and the four rules of areas K and L are asserted on the passed objects.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import exchange_calendars as xcals
import numpy as np
import pandas as pd
import pytest

from etf_cockpit.analysis import stock_metrics as sm
from etf_cockpit.analysis import stock_universe as su
from etf_cockpit.application.feature_service import FeatureService
from etf_cockpit.backtest.engine import BacktestReport, run_backtest
from etf_cockpit.core.config import AppConfig, load_config
from etf_cockpit.core.types import SignalResult
from etf_cockpit.data.replay_membership import MAX_STALE_BUSINESS_DAYS
from etf_cockpit.data.validation import validate_prices
from etf_cockpit.features.feature_pipeline import latest_features
from etf_cockpit.portfolio.forecast_aggregation import PortfolioForecastConfig, PortfolioForecastSnapshot, build_portfolio_forecast_snapshot
from etf_cockpit.signals.signal_pipeline import generate_signals
from etf_cockpit.validation.optimisation import TuningProposal, run_walk_forward_tuning
from etf_cockpit.validation.tuning_registry import (
    GuardDefaults, SearchDefaults, SplitDefaults, TuningDefaults, load_tuning_registry,
)
from etf_cockpit.analysis.stock_evidence import StockEvidence, build_stock_evidence
from etf_cockpit.data import stock_fundamentals as store
from etf_cockpit.data.stock_fundamentals import PERIOD_COLUMNS, SNAPSHOT_COLUMNS, FX_COLUMNS

UTC = timezone.utc
SESSION_COUNT = 300
DECISION_INDEX = 250  # the decision time is the end of this session
ACQUISITION_INDEX = 200  # ACQ is acquired for cash here; its last price is this session's
IDS = ("IND", "PRF", "NCI", "BNK", "ACQ", "EUR")
SHARES = 10.0
PRICE_AT_DECISION = 130.0  # market cap 1,300
FX_AT_DECISION = 1.10  # USD per EUR on the decision session; the series moves by 0.0005 a session
HISTORY_ROWS = 200  # see stage 3
FY_YEARS = (2020, 2021, 2022, 2023, 2024)  # FY2024 is published after the decision time

SESSIONS = list(xcals.get_calendar("XETR").sessions_in_range("2024-01-02", "2026-12-31"))[:SESSION_COUNT]
DECISION_DAY = SESSIONS[DECISION_INDEX].date()
DECISION_TIME = datetime.combine(DECISION_DAY + timedelta(days=1), time(0, 0), tzinfo=UTC)  # the price of the session is known


def _stamp(year: int) -> str:
    return f"{year + 1}-02-15T00:00:00+00:00"


def _statement_row(instrument_id: str, year: int, *, currency: str, **overrides: float | None) -> dict[str, Any]:
    """One fiscal-year row of the fundamentals store (the fields of ``_period`` of tests/test_stock_evidence.py)."""

    values: dict[str, float | None] = {
        "revenue": 1000.0 * 1.1 ** (year - 2022), "gross_profit": 400.0, "ebit": 200.0, "da": 60.0, "pretax_income": 180.0, "income_tax": 45.0,
        "net_income_parent": 100.0 * 1.1 ** (year - 2022), "cfo": 220.0, "capex": 70.0, "dividends_paid": 30.0,
        "equity_parent": 900.0 + 100.0 * (year - 2022), "minority_interest": 0.0, "preferred_equity": 0.0, "ib_debt": 300.0,
        "lease_liabilities": 50.0, "cash_sti": 150.0, "shares_outstanding": SHARES,
    }
    values.update(overrides)
    if "total_liabilities" not in overrides and "total_assets" not in overrides:  # the claims outside parent equity equal the minority interest
        values["total_liabilities"] = 1000.0
        values["total_assets"] = 1000.0 + float(values["equity_parent"]) + float(values["minority_interest"] or 0.0)
    row: dict[str, Any] = {name: np.nan for name in PERIOD_COLUMNS}
    row.update(
        instrument_id=instrument_id, period_end=f"{year}-12-31", period_type="FY", fiscal_year=year, currency=currency, source="sec_edgar",
        source_ref=f"synthetic:{instrument_id}:{year}", known_at=_stamp(year), available_at=_stamp(year),
        period_days=365, reporting_standard="us-gaap", consolidation_scope="consolidated", share_class="common",
    )
    row.update({name: value for name, value in values.items() if value is not None})
    if values.get("minority_interest"):  # the SEC parse marks the parent income as observed when it saw the non-controlling interest
        row["value_status"] = json.dumps({"net_income_parent": "observed"}, sort_keys=True)
    return row


# J-07 fixture: parent income 180, parent equity 1,000 at both ends, preferred equity 200, preferred dividends 20, goodwill 100,
# other intangibles 50, market cap 1,300.
_PREFERRED = {"net_income_parent": 180.0, "equity_parent": 1000.0, "preferred_equity": 200.0, "preferred_dividends": 20.0, "goodwill": 100.0,
              "intangibles_ex_goodwill": 50.0}
_OVERRIDES: dict[str, dict[int, dict[str, float | None]]] = {
    "PRF": {2022: dict(_PREFERRED), 2023: dict(_PREFERRED)},
    # the interest is reported in every year: a history that changes its ownership scope has no ROE (the mixed-scope rule)
    "NCI": {year: dict(_PREFERRED, minority_interest=50.0) if year in (2022, 2023) else {"minority_interest": 50.0} for year in FY_YEARS},
}
_CURRENCY = {"EUR": "USD"}  # statements in USD, listed in EUR; every other instrument reports in EUR
_SECTOR = {"BNK": ("Financial Services", "Banks - Regional")}


def _prices(instrument_id: str, seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    level = 50.0 * np.exp(np.cumsum(rng.normal(0.0004, 0.01, SESSION_COUNT)))
    level = level * PRICE_AT_DECISION / level[DECISION_INDEX]
    last = ACQUISITION_INDEX + 1 if instrument_id == "ACQ" else SESSION_COUNT  # no price after the acquisition
    days = [day.date() for day in SESSIONS][:last]
    level = level[:last]
    return pd.DataFrame({
        "date": days, "etf_id": instrument_id, "open": level, "high": level * 1.004, "low": level * 0.996, "close": level,
        "adjusted_close": level, "volume": 100_000.0, "currency": "EUR", "provider_symbol": instrument_id, "source": "yfinance",
        "is_adjusted": True, "dividends": 0.0, "stock_splits": 0.0, "capital_gains": 0.0, "actions_evidenced": True,
    })


def _fx_rows() -> pd.DataFrame:
    rows = [{"pair": "EURUSD", "date": day.date().isoformat(), "rate": FX_AT_DECISION + 0.0005 * (index - DECISION_INDEX),
             "known_at": f"{day.date().isoformat()}T16:00:00+00:00"} for index, day in enumerate(SESSIONS)]
    return pd.DataFrame(rows, columns=FX_COLUMNS)


def _shares_row(instrument_id: str) -> dict[str, Any]:
    """The filed share count (a ``SHARES`` instant, published within 400 days before the decision, X-07)."""

    row: dict[str, Any] = {name: np.nan for name in PERIOD_COLUMNS}
    row.update(instrument_id=instrument_id, period_end="2024-01-31", period_type="SHARES", currency="", source="sec_dei",
               source_ref=f"synthetic:{instrument_id}:shares", known_at="2024-02-15T00:00:00+00:00", available_at="2024-02-15T00:00:00+00:00",
               shares_outstanding=SHARES)
    return row


def _snapshot_rows() -> pd.DataFrame:
    rows = []
    for instrument_id in IDS:
        sector, industry = _SECTOR.get(instrument_id, ("Industrials", "Specialty Industrial Machinery"))
        row: dict[str, Any] = {name: np.nan for name in SNAPSHOT_COLUMNS}
        row.update(instrument_id=instrument_id, known_at="2024-01-05T00:00:00+00:00", source="yfinance", status="ok", quote_currency="EUR",
                   financial_currency=_CURRENCY.get(instrument_id, "EUR"), long_name=f"Synthetic {instrument_id}", sector=sector,
                   industry=industry, country="Germany", quote_type="EQUITY", shares_outstanding=SHARES)
        rows.append(row)
    return pd.DataFrame(rows, columns=SNAPSHOT_COLUMNS)


@dataclass
class Universe:
    """The synthetic world: the temporary root with the three store files, and the price table."""

    root: Path
    prices: pd.DataFrame
    records: list[su.StockRecord] = field(default_factory=list)


@pytest.fixture(scope="module")
def universe(tmp_path_factory: pytest.TempPathFactory) -> Universe:
    root = tmp_path_factory.mktemp("wp15_root")
    paths = store.store_paths(root)
    paths["periods"].parent.mkdir(parents=True)
    rows = [
        _statement_row(instrument_id, year, currency=_CURRENCY.get(instrument_id, "EUR"), **_OVERRIDES.get(instrument_id, {}).get(year, {}))
        for instrument_id in IDS for year in FY_YEARS
    ] + [_shares_row(instrument_id) for instrument_id in IDS]
    store._write(paths["periods"], pd.DataFrame(rows, columns=PERIOD_COLUMNS))
    store._write(paths["snapshots"], _snapshot_rows())
    store._write(paths["fx"], _fx_rows())
    prices = pd.concat([_prices(instrument_id, seed) for seed, instrument_id in enumerate(IDS)], ignore_index=True)
    records = [su.StockRecord(instrument_id, f"Synthetic {instrument_id}", instrument_id, _CURRENCY.get(instrument_id, "EUR"), "Germany",
                              _SECTOR.get(instrument_id, ("Industrials",))[0]) for instrument_id in IDS]
    return Universe(root, prices, records)


@pytest.fixture(scope="module")
def stage1(universe: Universe) -> dict[str, StockEvidence]:
    """Stage 1: store rows to ``build_stock_evidence``, one instrument at a time, at the decision time."""

    config = store.load_stock_config(universe.root)
    chain = list((config.get("sources", {}) or {}).get("chain", ["sec_edgar", "esef", "yfinance"]))
    periods_frame, snapshots, fx = store.read_fundamentals(universe.root), store.read_snapshots(universe.root), store.read_fx(universe.root)
    result: dict[str, StockEvidence] = {}
    for record in universe.records:
        iid = record.instrument_id
        periods = store.periods_for(iid, periods_frame, chain)
        known = sm.known_periods(periods, DECISION_TIME)
        snapshot = store.latest_snapshot(iid, snapshots, DECISION_TIME)
        frame = su._price_frame(universe.prices, iid)
        market = su.market_inputs(frame, snapshot, known[-1].currency if known else None, DECISION_TIME, fx, config)
        result[iid] = build_stock_evidence(
            iid, periods, DECISION_TIME, market, su.analyst_inputs(store.latest_analyst(iid, periods_frame, DECISION_TIME)), config,
            no_data_reason=store.no_data_reason(iid, snapshots, DECISION_TIME, bool(known)),
            sector=_SECTOR.get(iid, ("Industrials", ""))[0], industry=_SECTOR.get(iid, ("", "Specialty Industrial Machinery"))[1],
        )
    return result




# ----- stage 2: the universe scores ----------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def stage2(universe: Universe, stage1: dict[str, StockEvidence]) -> su.UniverseEvidence:
    """Stage 2: the stage-1 instruments, with the store and the prices of the universe, to ``build_universe_evidence``."""

    records = [record for record in universe.records if record.instrument_id in stage1]
    return su.build_universe_evidence(records, universe.prices, DECISION_TIME, root=universe.root)


# ----- stage 3: signals ----------------------------------------------------------------------------------------------------

def _config(ids: list[str]) -> AppConfig:
    """The shipped configuration with a universe of the given synthetic instruments (EUR stocks on XETRA)."""

    base = load_config()
    template = next(item for item in base.universe.etfs if item.instrument_type == "stock" and item.currency == "EUR" and item.enabled)
    items = [
        template.model_copy(update={
            "id": iid, "name": f"Synthetic {iid}", "isin": f"DE000SYN{number:04d}", "ticker": iid, "provider_symbol": iid, "exchange": "XETRA",
            "currency": "EUR", "sector": _SECTOR.get(iid, ("Industrials",))[0], "enabled": True,
        })
        for number, iid in enumerate(ids)
    ]
    return base.model_copy(update={"universe": base.universe.model_copy(update={"etfs": items})})


@dataclass
class Stage3:
    config: AppConfig
    report: Any
    features: pd.DataFrame
    signals: list[SignalResult]


@pytest.fixture(scope="module")
def stage3(universe: Universe, stage2: su.UniverseEvidence) -> Stage3:
    """Stage 3: the instruments that have stage-2 evidence, with their prices up to the decision day, to ``generate_signals``."""

    config = _config([iid for iid in IDS if iid in stage2.evidence])
    known = universe.prices[pd.to_datetime(universe.prices["date"]).dt.date <= DECISION_DAY].copy()
    # 251 sessions exist at the decision time: the shipped gate of 252 rows would block every instrument at session 250.
    report = validate_prices(known, as_of_date=DECISION_DAY, min_history_days=HISTORY_ROWS,
                             block_stale_business_days=MAX_STALE_BUSINESS_DAYS, config=config)
    features = FeatureService(config, fx_rates=pd.DataFrame()).compute_features(DECISION_DAY, known, publish=False)
    holdings = pd.DataFrame([
        {"as_of_date": DECISION_DAY, "etf_id": iid, "units": 0.0, "market_price": 1.0, "market_value_eur": 0.0, "current_weight": 0.0,
         "average_cost_eur": 1.0, "unrealised_gain_eur": 0.0, "unrealised_gain_pct": 0.0, "source": "j13"}
        for iid in config.universe.enabled_ids
    ])
    signals = generate_signals(config, latest_features(features, DECISION_DAY), holdings, report, as_of_date=DECISION_DAY,
                               run_id="wp15_j13", publish=False)
    return Stage3(config, report, features, signals)


# ----- stage 4: backtest ---------------------------------------------------------------------------------------------------

REBALANCE_DAYS = 21


def _live_ids(stage3: Stage3) -> list[str]:
    """The instruments with a stage-3 signal and a current price: the report of stage 3 names the stale ones."""

    stale = {issue.etf_id for issue in stage3.report.issues if issue.code in {"stale_data", "no_prices_at_as_of", "empty_prices"}}
    return [signal.etf_id for signal in stage3.signals if signal.etf_id not in stale]


@pytest.fixture(scope="module")
def stage4(universe: Universe, stage3: Stage3) -> BacktestReport:
    """Stage 4: the instruments of the stage-3 signals that have a current price (the report names the rest) to ``run_backtest``."""

    ids = _live_ids(stage3)
    config = _config(ids)
    prices = universe.prices[universe.prices["etf_id"].isin(ids)]
    return run_backtest(config, prices, rebalance_frequency_days=REBALANCE_DAYS)


# ----- stage 5: the validation protocol ------------------------------------------------------------------------------------

_SETTINGS = "ensemble:\n  weights:\n    x: 0.5\n    y: 0.5\n"
_REGISTRY = """\
schema_version: 1
version: tuning-j13
parameters:
  - {key: ens.x, file: settings.yaml, path: [ensemble, weights, x], lower: 0.3, upper: 0.7, step: 0.1, group: ens.xy}
  - {key: ens.y, file: settings.yaml, path: [ensemble, weights, y], lower: 0.3, upper: 0.7, step: 0.1, group: ens.xy}
"""
# Two trials; the guards are sized to the sessions that the backtest of stage 4 leaves after its warm-up.
_DEFAULTS = TuningDefaults(
    SearchDefaults(max_trials=2, max_seconds=120.0, seed=5, refine_after=None, patience=None, prune_warmup_trials=5),
    GuardDefaults(min_tune_samples=20, min_eval_samples=10, eval_blocks=2, min_block_win_fraction=0.75, change_penalty=0.01, min_improvement=0.0),
    SplitDefaults(eval_size=20, horizon=2, embargo=0, final_test_size=10),
)


@dataclass
class Stage5:
    proposal: TuningProposal
    sample_count: int


@pytest.fixture(scope="module")
def stage5(tmp_path_factory: pytest.TempPathFactory, stage4: BacktestReport) -> Stage5:
    """Stage 5: the daily returns of the stage-4 signal strategy are the samples of ``run_walk_forward_tuning`` (two trials)."""

    config_dir = tmp_path_factory.mktemp("wp15_tuning")
    (config_dir / "settings.yaml").write_text(_SETTINGS, encoding="utf-8")
    (config_dir / "tuning.yaml").write_text(_REGISTRY, encoding="utf-8")
    registry = load_tuning_registry(config_dir / "tuning.yaml")
    curve = stage4.equity_curves["signal_strategy"].dropna()
    returns = curve.pct_change().dropna()
    dates = [pd.Timestamp(day).date() for day in returns.index]
    values = returns.to_numpy(dtype=float)

    def evaluate(parameters: dict[str, float], indices: list[int], context: Any) -> float:
        # Point in time: sample i reads only the return of its own date; the two parameters only tilt the mean.
        score = float(np.mean(values[list(indices)])) * (1.0 + float(parameters["ens.x"]) - float(parameters["ens.y"]))
        context.report(0, score)
        return score

    evaluate.identity = "synthetic:wp15-j13"  # type: ignore[attr-defined]
    proposal = run_walk_forward_tuning(config_dir / "store", "j13", registry, evaluate, dates, data_provenance="synthetic", defaults=_DEFAULTS)
    return Stage5(proposal, len(dates))


# ----- stage 6: the portfolio forecast -------------------------------------------------------------------------------------

HORIZON_SESSIONS = 30
_QUANTILES = (5, 10, 25, 50, 75, 90, 95)


@dataclass
class Stage6:
    snapshot: PortfolioForecastSnapshot
    weights: dict[str, float]


@pytest.fixture(scope="module")
def stage6(universe: Universe, stage3: Stage3, stage4: BacktestReport, stage5: Stage5) -> Stage6:
    """Stage 6: the weights of the stage-3 signals on the stage-4 universe, with the prices of the universe, to the forecast."""

    ids = _live_ids(stage3)
    equal = 1.0 / len(ids)
    suggested = {signal.etf_id: signal.suggested_new_weight for signal in stage3.signals if signal.etf_id in ids}
    target = {iid: (suggested[iid] if suggested.get(iid) is not None else equal) for iid in ids}
    total = sum(target.values())
    target = {iid: value / total for iid, value in target.items()}
    wide = (universe.prices[universe.prices["etf_id"].isin(ids)].assign(date=lambda frame: pd.to_datetime(frame["date"]))
            .pivot(index="date", columns="etf_id", values="adjusted_close")[ids])
    wide = wide.loc[wide.index <= pd.Timestamp(DECISION_DAY)]
    daily = wide.pct_change().dropna()
    horizon_returns = (wide.shift(-HORIZON_SESSIONS) / wide - 1.0).dropna()
    costs = {"fee": 0.004, "spread": 0.002, "impact": 0.001, "fx": 0.003}

    def distribution(iid: str) -> dict[str, object]:
        gross = {f"q{level:02d}_return": float(np.quantile(horizon_returns[iid], level / 100.0)) for level in _QUANTILES}
        net = {key: value - sum(costs.values()) for key, value in gross.items()}
        return {
            "status": "available", "horizon_days": HORIZON_SESSIONS, "decision_time": DECISION_TIME.isoformat(), "analysis_run_id": "wp15-j13",
            "coverage_ratio": 1.0, "gross_quantiles": gross, "net_quantiles": net, "net_status": "available",
            "return_components": {"price_return": gross["q50_return"], "income_return": 0.0, "fx_return": 0.0}, "cost_deductions": costs,
            "per_model_distributions": [{"q50_return": gross["q50_return"]}],
        }

    stamp = DECISION_TIME.isoformat()
    identity = {"portfolio_id": "wp15-j13", "snapshot_id": "wp15-j13-snapshot", "as_of": stamp}
    portfolio = {**identity, "source_checksum": "synthetic", "sealed": True, "total_value": 1000.0, "cash_weight": 0.0,
                 "positions": {iid: {"weight": equal, "market_value": 1000.0 * equal} for iid in ids}}
    analysis = {**identity, "analysis_run_id": "wp15-j13", "candidate_id": "wp15-j13-candidate", "decision_time": stamp, "status": "complete",
                "policy_status": "available", "distributions": {iid: distribution(iid) for iid in ids}, "target_weights": target,
                "cash_weight": 0.0, "cash_return": None, "benchmark_return": None}
    covariance = (daily.cov() * 252.0)
    risk = {**identity, "candidate_id": "wp15-j13-candidate", "status": "available", "model_version": "robust_risk.v1", "execution_allowed": False,
            "selected_estimator": "sample",
            "covariances": {"sample": {"columns": ids, "index": ids, "data": covariance.to_numpy().tolist()}}}
    snapshot = build_portfolio_forecast_snapshot(portfolio, analysis, risk, horizon_days=HORIZON_SESSIONS, output_currency="EUR",
                                                 config=PortfolioForecastConfig(scenario_seed=168, scenario_count=4000, stress_correlation=1.0))
    return Stage6(snapshot, target)


# ----- J13-1: stage 1 -------------------------------------------------------------------------------------------------------

def _value(evidence: StockEvidence, key: str) -> float | None:
    return evidence.metrics[key].value


def test_j13_1_preferred_stock_instrument_has_the_ordinary_claim_numbers(stage1: dict[str, StockEvidence]) -> None:
    prf = stage1["PRF"]
    assert _value(prf, "market_cap") == pytest.approx(1300.0, rel=1e-12, abs=1e-12)
    assert _value(prf, "pe") == pytest.approx(1300.0 / 160.0, rel=1e-12, abs=1e-12)  # 8.125
    assert _value(prf, "pb") == pytest.approx(1300.0 / 800.0, rel=1e-12, abs=1e-12)  # 1.625
    assert _value(prf, "ptbv") == pytest.approx(1300.0 / 650.0, rel=1e-12, abs=1e-12)  # 2.0
    assert _value(prf, "roe") == pytest.approx(0.18, rel=1e-12, abs=1e-12)
    assert _value(prf, "rote") == pytest.approx(180.0 / 850.0, rel=1e-9)  # 0.2117647


def test_j13_1_non_controlling_interest_keeps_the_rote_of_the_same_fixture(stage1: dict[str, StockEvidence]) -> None:
    assert _value(stage1["NCI"], "rote") == pytest.approx(_value(stage1["PRF"], "rote"), rel=1e-9)
    assert _value(stage1["NCI"], "rote") == pytest.approx(180.0 / 850.0, rel=1e-9)


def test_j13_1_instrument_with_foreign_statements_has_its_market_multiples_in_the_reporting_currency(stage1: dict[str, StockEvidence]) -> None:
    eur = stage1["EUR"]
    fx_on_price_date = FX_AT_DECISION  # the rate of the price date (the decision session), not a later or earlier one
    cap = PRICE_AT_DECISION * SHARES * fx_on_price_date  # USD
    assert _value(eur, "market_cap") == pytest.approx(cap, rel=1e-12, abs=1e-12)
    assert _value(eur, "pe") == pytest.approx(cap / 110.0, rel=1e-12, abs=1e-12)  # FY2023 parent income 110
    assert _value(eur, "pb") == pytest.approx(cap / 1000.0, rel=1e-12, abs=1e-12)  # FY2023 parent equity 1,000


def test_j13_1_acquired_instrument_has_no_market_cap_and_the_reason_names_the_price(stage1: dict[str, StockEvidence]) -> None:
    cap = stage1["ACQ"].metrics["market_cap"]
    assert cap.value is None
    assert "price" in str(cap.reason).lower()


# ----- J13-2: stages 2 to 6 -------------------------------------------------------------------------------------------------

def test_j13_2_stage_2_scores_every_instrument_from_the_objects_of_stage_1(stage1: dict[str, StockEvidence], stage2: su.UniverseEvidence) -> None:
    assert set(stage2.evidence) == set(IDS) and not stage2.excluded
    non_empty = [iid for iid, evidence in stage2.evidence.items() if any(metric.available for metric in evidence.metrics.values())]
    assert sorted(non_empty) == sorted(IDS)
    for iid in IDS:  # the peer context does not change the metric of one instrument
        for key in ("market_cap", "pe", "pb", "ptbv", "roe", "rote"):
            assert stage2.evidence[iid].metrics[key].value == stage1[iid].metrics[key].value, (iid, key)
    # T-A16d: the bank is valued on the shipped bank set, not on the generic value inputs
    assert [item.key for item in stage2.evidence["BNK"].components["stock_value"].inputs] == [
        "earnings_yield", "ptbv", "pe_history_percentile", "pe_vs_peers_discount", "dividend_yield"]
    assert stage2.evidence["PRF"].components["stock_quality"].status == "available"


def test_j13_2_stage_3_signals_for_all_six_and_the_price_components_are_fresh(stage2: su.UniverseEvidence, stage3: Stage3) -> None:
    assert sorted(signal.etf_id for signal in stage3.signals) == sorted(stage2.evidence)
    assert all(signal.execution_allowed is False for signal in stage3.signals)
    current = [signal for signal in stage3.signals if signal.status == "ok"]
    assert sorted(signal.etf_id for signal in current) == ["BNK", "EUR", "IND", "NCI", "PRF"]  # ACQ has no price on the decision day
    assert next(signal for signal in stage3.signals if signal.etf_id == "ACQ").blocked_by == ["stale_data"]
    # K07-1 (T-K07a): a report without a stale issue for the instrument gives "ok" freshness on the price components.
    for signal in current:
        components = {component["key"]: component for component in signal.canonical_score.components}
        for key in ("momentum", "trend", "risk"):
            assert components[key]["freshness_status"] == "ok", (signal.etf_id, key)
            assert components[key]["score_eligible"] is True, (signal.etf_id, key)
        assert signal.canonical_score.coverage > 0, signal.etf_id


def test_j13_2_stage_4_backtest_runs_on_the_instruments_of_the_signals(stage3: Stage3, stage4: BacktestReport) -> None:
    assert sorted(stage4.metadata["universe_ids"]) == sorted(_live_ids(stage3))
    assert len(stage4.results) == 7 and "signal_strategy" in set(stage4.results["strategy_name"])
    assert len(stage4.equity_curves) > 0 and stage4.equity_curves.notna().all().all()
    assert (stage4.results["execution_allowed"] == False).all()  # noqa: E712  (a column of bools)
    assert (stage4.trade_log["execution_allowed"] == False).all()  # noqa: E712
    assert stage4.metadata["reference_identity"]["execution_allowed"] is False


def test_j13_2_stage_4_rule_of_k11_2_no_holding_period_and_a_pbo_method(stage4: BacktestReport) -> None:
    # K11-2 (T-K11a): the holding period is not the rebalance interval; the interval has its own key; the PBO proxy is labelled.
    results = stage4.results
    assert results["median_holding_period_days"].isna().all()  # None in a result row is NaN in the frame
    assert (results["rebalance_interval_days"] == REBALANCE_DAYS).all()
    assert "pbo_method" in results.columns and results["pbo_method"].notna().all()


def test_j13_2_stage_5_validation_protocol_runs_on_the_returns_of_stage_4(stage4: BacktestReport, stage5: Stage5) -> None:
    body = stage5.proposal.to_dict()
    assert stage5.sample_count == len(stage4.equity_curves["signal_strategy"].dropna()) - 1
    assert stage5.proposal.decision in {"keep_current", "propose_change"}
    assert body["execution_allowed"] is False and body["applied"] is False and body["settings_modified"] is False
    assert stage5.proposal.guards["search"]["max_trials"] == 2


def test_j13_2_stage_5_rule_of_l04_6_the_block_win_fraction_is_not_a_gate(stage5: Stage5) -> None:
    assert stage5.proposal.guards["min_block_win_fraction_enforced"] is False  # L04-6 (T-L04b)


def test_j13_2_stage_6_forecast_snapshot_uses_the_weights_of_the_stage_4_universe(stage4: BacktestReport, stage6: Stage6) -> None:
    snapshot = stage6.snapshot
    assert snapshot.status == "available", snapshot.reason
    assert sorted(stage6.weights) == sorted(stage4.metadata["universe_ids"]) and sum(stage6.weights.values()) == pytest.approx(1.0, rel=1e-12)
    assert sorted(snapshot.provenance["covariance_instrument_ids"]) == sorted(stage6.weights)
    assert snapshot.current["net"]["status"] == "available" and snapshot.target["net"]["status"] == "available"
    assert snapshot.execution_allowed is False and snapshot.assumptions["execution_allowed"] is False


def test_j13_2_stage_6_rule_of_l05_2_the_covariance_horizon_is_in_sessions(stage6: Stage6) -> None:
    assert stage6.snapshot.assumptions["horizon_covariance_scale"] == "sessions_over_252"  # L05-2 (T-L05)
