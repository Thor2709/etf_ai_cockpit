"""Re-audit 2026-12-07 (REAUDIT-001..013): regression tests for the residual findings."""

from __future__ import annotations

import hashlib
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.application.validation import evaluate_registered_trials
from etf_cockpit.features.training_centre import LocalTrainingRegistry
from etf_cockpit.validation.protocol import ValidationSpec, _paired_block_bootstrap


def _spec(**changes: object) -> ValidationSpec:
    options: dict[str, object] = {"n_splits": 3, "test_size": 10, "final_test_size": 10, "horizon": 1,
                                  "bootstrap_repetitions": 100, "block_size": 5, "seed": 17}
    options.update(changes)
    return ValidationSpec(**options)


def _registered(root, scores, spec):
    registry = LocalTrainingRegistry(root)
    experiment = registry.create_experiment("reaudit", experiment_id="experiment-reaudit")
    digest = lambda value: hashlib.sha256(value.encode()).hexdigest()  # noqa: E731
    registry.create_run(str(experiment["experiment_id"]), run_id="run", dataset_hash=digest("data"),
                        feature_hash=digest("f"), code_hash=digest("c"), environment_hash=digest("e"))
    n = len(next(iter(scores.values())))
    return evaluate_registered_trials(root, "run", scores, spec=spec,
                                      date_labels=[date(2025, 1, 1) + timedelta(days=i) for i in range(n)])


# ----- REAUDIT-008: blocks must cover the label horizon -------------------------------------------

@pytest.mark.parametrize("n", [100, 251])
def test_008_bootstrap_is_unavailable_when_two_horizon_blocks_do_not_fit(n: int) -> None:
    result = _paired_block_bootstrap(np.random.default_rng(1).normal(size=n), _spec(horizon=126), paired_with="b")
    assert result["status"] == "unavailable"
    assert "lower_5" not in result and "p_value" not in result


def test_008_bootstrap_keeps_the_horizon_block_at_the_boundary() -> None:
    result = _paired_block_bootstrap(np.random.default_rng(1).normal(size=252), _spec(horizon=126), paired_with="b")
    assert result["status"] == "available" and result["block_size"] == 126


def test_008_short_window_cannot_be_stable_for_promotion() -> None:
    from etf_cockpit.validation.protocol import evaluate_trials

    scores = {"baseline": np.zeros(80), "candidate": np.full(80, 0.01)}
    report = evaluate_trials(scores, spec=_spec(horizon=40, n_splits=2, test_size=10, final_test_size=10))
    assert report.uncertainty["status"] == "unavailable"
    assert "promotion_evidence_insufficient_or_unstable" in report.warnings


# ----- REAUDIT-013: the bootstrap null is centred ------------------------------------------------

def test_013_block_bootstrap_mean_equals_the_sample_mean_in_expectation() -> None:
    # Moving (non-circular) blocks of [10, 0, 0, 10] have expected mean 10/3, not 5.
    values = np.array([10.0, 0.0, 0.0, 10.0])
    result = _paired_block_bootstrap(values, _spec(horizon=2, block_size=2, bootstrap_repetitions=20_000), paired_with="b")
    from etf_cockpit.validation.protocol import _bootstrap_indices

    rows = _bootstrap_indices(4, 2, 17, 20_000)
    assert values[rows].mean() == pytest.approx(5.0, abs=0.05)
    counts = np.bincount(rows.ravel(), minlength=4) / rows.size
    assert counts == pytest.approx(np.full(4, 0.25), abs=0.01)  # every date equally likely: edges included
    assert result["mean"] == 5.0


def test_013_null_rejection_is_near_nominal_for_a_zero_mean_process() -> None:
    # Calibration check, not a discriminating test. Small samples (n=40, block 4) still over-reject (~9%).
    rng = np.random.default_rng(5)
    rejections = [
        _paired_block_bootstrap(rng.normal(size=200), _spec(block_size=4, seed=seed, bootstrap_repetitions=199),
                                paired_with="b")["p_value"] <= 0.05
        for seed in range(400)
    ]
    assert 0.025 <= np.mean(rejections) <= 0.08  # nominal 5%; binomial noise on 400 runs


# ----- REAUDIT-011: DSR uses non-overlapping labels only -------------------------------------------

def test_011_dsr_uses_every_horizon_th_date_when_labels_overlap(tmp_path) -> None:
    from etf_cockpit.validation.protocol import _deflated_sharpe, _periodic_sharpe

    rng = np.random.default_rng(11)
    candidate = np.convolve(rng.normal(0.002, 0.01, 124), np.ones(5), mode="valid")  # overlapping 5-day sums
    scores = {"baseline": candidate - 0.004, "candidate": candidate}
    spec = _spec(n_splits=2, test_size=30, final_test_size=10, horizon=5, periods_per_year=52)
    report = _registered(tmp_path, scores, spec)
    indices = np.concatenate([list(fold.validation_indices) for fold in report.folds])
    family = [values[indices][::5] for values in scores.values()]
    # Expected value from the published formula on moments computed here, not from the helper under test.
    from etf_cockpit.validation.protocol import deflated_sharpe_probability

    chosen = family[1]
    standard = (chosen - chosen.mean()) / chosen.std(ddof=0)
    sharpes = [values.mean() / values.std(ddof=1) for values in family]
    expected = deflated_sharpe_probability(
        chosen.mean() / chosen.std(ddof=1), float(np.mean(standard**3)), float(np.mean(standard**4)), len(chosen),
        float(np.var(sharpes, ddof=1)), 2,
    )
    assert report.deflated_sharpe == pytest.approx(expected)
    assert report.deflated_sharpe != pytest.approx(
        _deflated_sharpe(candidate[indices], 2, 52, [_periodic_sharpe(values[indices]) for values in scores.values()]))


# ----- REAUDIT-012: per-candidate BY q-values ------------------------------------------------------

def test_012_selected_candidate_gets_its_own_adjusted_q_value(tmp_path) -> None:
    rng = np.random.default_rng(29)
    baseline = np.zeros(80)
    scores = {"baseline": baseline, "strong": baseline + 0.01, "weak": rng.normal(0.0, 0.02, 80)}
    report = _registered(tmp_path, scores, _spec())
    q_values = report.uncertainty["false_discovery_q_values"]
    assert set(q_values) == {"strong", "weak"}
    assert report.false_discovery_rate == pytest.approx(min(q_values.values()))
    selected = next(trial.trial_id for trial in report.trials if trial.selected)
    assert report.uncertainty["selected_false_discovery_q_value"] == q_values.get(selected)


def test_012_by_adjustment_matches_the_exact_example() -> None:
    from etf_cockpit.validation.protocol import _by_adjusted

    adjusted = _by_adjusted([0.040, 0.001, 0.200])
    assert adjusted == pytest.approx([0.11, 0.0055, 0.2 * 3 * (1 + 1 / 2 + 1 / 3) / 3])


# ----- REAUDIT-005: minimum variance optimises under the turnover limit -----------------------------

def _orthogonal_returns(scales: list[float], rows: int = 304) -> pd.DataFrame:
    # Zero-mean, mutually orthogonal square waves: the sample covariance is diag(scales**2) up to one factor.
    columns = {f"A{index}": scale * 0.01 * np.where((np.arange(rows) // 2**index) % 2 == 0, 1.0, -1.0)
               for index, scale in enumerate(scales)}
    return pd.DataFrame(columns, index=pd.bdate_range("2024-01-01", periods=rows))


def test_005_minimum_variance_is_optimal_inside_the_turnover_limit() -> None:
    from etf_cockpit.portfolio.optimiser import OptimiserConstraints, PortfolioOptimiser

    returns = _orthogonal_returns([1.0, 2.0, 3.0])  # covariance proportional to diag(1, 4, 9)
    current = pd.Series(1 / 3, index=returns.columns)
    constraints = OptimiserConstraints(cash_weight=0.0, min_weight=0.0, max_weight=1.0, turnover_limit=0.2)
    solution = PortfolioOptimiser(returns, covariance_shrinkage="none").solve(
        "minimum_variance", constraints=constraints, current_weights=current)
    assert solution.status == "success"
    # Interpolation toward the unconstrained optimum gives (0.4333, 0.2960, 0.2706): 6.7% more variance.
    assert solution.weights.to_numpy() == pytest.approx([13 / 30, 1 / 3, 7 / 30], abs=1e-5)
    assert float((solution.weights - current).abs().sum()) <= 0.2 + 1e-7


@pytest.mark.parametrize("seed", range(5))
def test_005_turnover_optimum_beats_every_sampled_feasible_portfolio(seed: int) -> None:
    from etf_cockpit.portfolio.optimiser import OptimiserConstraints, PortfolioOptimiser

    rng = np.random.default_rng(seed)
    returns = pd.DataFrame(rng.normal(size=(300, 5)) @ rng.normal(size=(5, 5)) * 0.01,
                           columns=list("ABCDE"), index=pd.bdate_range("2024-01-01", periods=300))
    current = pd.Series(rng.dirichlet(np.ones(5)), index=returns.columns)
    constraints = OptimiserConstraints(cash_weight=0.0, min_weight=0.0, max_weight=0.6, turnover_limit=0.15,
                                       group_labels={"A": "g", "B": "g"}, group_max_weights={"g": max(0.5, float(current[["A", "B"]].sum()))})
    optimiser = PortfolioOptimiser(returns, covariance_shrinkage="none")
    solution = optimiser.solve("minimum_variance", constraints=constraints, current_weights=current)
    assert solution.status == "success"  # seed 3 holds A above the 0.6 cap: the feasible intersection still exists
    assert float((solution.weights - current).abs().sum()) <= 0.15 + 1e-7
    sigma = optimiser.covariance.to_numpy()
    best = float(solution.weights.to_numpy() @ sigma @ solution.weights.to_numpy())
    base = current.to_numpy()
    for target in rng.dirichlet(np.ones(5), size=2000):
        step = target - base
        candidate = base + step * min(1.0, 0.15 / max(float(np.abs(step).sum()), 1e-12))
        if candidate.max() <= 0.6 and candidate[:2].sum() <= constraints.group_max_weights["g"]:
            assert best <= float(candidate @ sigma @ candidate) + 1e-10


# ----- REAUDIT-009/010: one strict, domain-aware validator on the signal intent -----------------------

_VALID = {"attractiveness": 0.9, "risk_implementation": 0.9, "evidence_confidence": 0.9, "coverage": 0.9, "forecast_weight": 0.0}


def _intent(distribution=None, **scalars):
    from etf_cockpit.core.config import load_config
    from etf_cockpit.signals.actions import preliminary_action

    options = {"confidence": 1.0, "current_weight": 0.0, "drift": 0.0, "hard_band": 0.05, "trend_200": 0.0, **scalars}
    return preliminary_action(load_config(), score_distribution=distribution, **options)


def test_009_valid_distribution_keeps_its_analytical_intent() -> None:
    assert _intent(dict(_VALID)) == "buy"
    assert _intent({**_VALID, "forecast_weight": 0.0, "expected_return": None}) == "buy"  # disabled forecast: no veto
    assert _intent({**_VALID, "forecast_weight": 0.5, "expected_return": 0.8}) == "buy"


_BAD = (True, False, np.bool_(True), float("nan"), float("inf"), float("-inf"), "0.9", None)


@pytest.mark.parametrize("field", ["attractiveness", "risk_implementation", "evidence_confidence", "coverage"])
@pytest.mark.parametrize("value", _BAD)
def test_009_malformed_score_fields_fail_closed(field: str, value: object) -> None:
    assert _intent({**_VALID, field: value}) == "hold"


@pytest.mark.parametrize("value", _BAD)
def test_009_malformed_enabled_forecast_and_confidence_fail_closed(value: object) -> None:
    assert _intent({**_VALID, "forecast_weight": 0.5, "expected_return": value}) == "hold"
    assert _intent({**_VALID, "forecast_weight": value}) == "hold"
    assert _intent(dict(_VALID), confidence=value) == "hold"


@pytest.mark.parametrize("field,value", [
    ("attractiveness", 10.0), ("attractiveness", -0.01), ("risk_implementation", 2.0), ("evidence_confidence", 2.0),
    ("coverage", 5.0), ("coverage", 1.0001), ("forecast_weight", -0.1),
])
def test_010_out_of_domain_scores_fail_closed(field: str, value: float) -> None:
    assert _intent({**_VALID, field: value}) == "hold"


def test_010_boundaries_are_inside_the_domain() -> None:
    assert _intent({**_VALID, "attractiveness": 1.0, "coverage": 1.0, "evidence_confidence": 1.0, "risk_implementation": 1.0}) == "buy"
    assert _intent({**_VALID, "forecast_weight": 0.5, "expected_return": 1.5}) == "hold"
    assert _intent(dict(_VALID), confidence=1.5) == "hold"


@pytest.mark.parametrize("scalar", ["confidence", "current_weight", "drift", "hard_band", "trend_200"])
def test_009_legacy_path_rejects_boolean_scalars(scalar: str) -> None:
    from etf_cockpit.core.config import load_config
    from etf_cockpit.signals.actions import preliminary_action

    options = {"confidence": 1.0, "current_weight": 0.0, "drift": 0.0, "hard_band": 0.05, "trend_200": 0.0, scalar: True}
    assert preliminary_action(load_config(), total_score=0.9, **options) == "hold"
    options[scalar] = {"confidence": 1.0, "hard_band": 0.05}.get(scalar, 0.0)
    assert preliminary_action(load_config(), total_score=0.9, **options) == "buy"


# ----- REAUDIT-001: an unreported preferred claim is unknown, not zero --------------------------------

_YEARS = (2022, 2023, 2024, 2025)


def _stock(**overrides):
    from tests.test_stock_evidence import _evidence, _period

    return _evidence([_period(year, **overrides) for year in _YEARS]).metrics


def test_001_unreported_preferred_claim_blocks_pb_and_ev() -> None:
    metrics = _stock(preferred_equity=None)  # the balance carries no preferred_equity tag
    assert metrics["pb"].value is None and "preferred" in str(metrics["pb"].reason)
    assert metrics["ev"].value is None and "preferred" in str(metrics["ev"].reason)
    assert metrics["ev_ebit"].value is None


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -5.0])
def test_001_invalid_preferred_amount_is_not_zero(bad: float) -> None:
    metrics = _stock(preferred_equity=bad)
    assert metrics["pb"].value is None and metrics["ev"].value is None


def test_001_explicit_zero_and_positive_claims_keep_their_formulas() -> None:
    zero = _stock(preferred_equity=0.0)
    positive = _stock(preferred_equity=400.0, preferred_dividends=40.0)
    assert zero["pb"].value == pytest.approx(500.0 / 1200.0)
    assert positive["pb"].value == pytest.approx(500.0 / 800.0)
    assert positive["ev"].value == pytest.approx(zero["ev"].value + 400.0)
    assert "preferred" in positive["pb"].formula and "preferred" in positive["ev"].formula


def test_001_preferred_dividends_are_deducted_after_redemption() -> None:
    # Preferred redeemed by the balance date, but the TTM window still paid its dividends.
    redeemed = _stock(preferred_equity=0.0, preferred_dividends=40.0)
    assert redeemed["pe"].value == pytest.approx(500.0 / (100.0 * 1.1**3 - 40.0))


def test_001_non_positive_ordinary_equity_gives_no_pb() -> None:
    assert _stock(preferred_equity=1200.0, preferred_dividends=0.0)["pb"].value is None
    assert _stock(preferred_equity=1500.0, preferred_dividends=0.0)["pb"].value is None


# ----- REAUDIT-002: a price-rolled provider cap is labelled, not independent evidence ----------------

def test_002_rolled_provider_cap_carries_its_price_only_basis() -> None:
    from tests.test_audit_20261206_wp02 import CONFIG, DECISION, NO_FX, _daily

    from etf_cockpit.analysis import stock_universe as su

    dates = pd.bdate_range("2026-06-01", "2026-10-08")
    prices = _daily("2026-06-01", "2026-10-08", [100.0] * (len(dates) - 1) + [150.0])
    snapshot = {"known_at": "2026-07-01T00:00:00Z", "market_cap_provider": 10e9, "shares_outstanding": 1e8, "quote_currency": "EUR"}
    rolled = su.market_inputs(prices, snapshot, "EUR", DECISION, NO_FX, CONFIG)
    assert "rolled" in str(rolled.market_cap_provider_basis) and "2026-07-01" in str(rolled.market_cap_provider_basis)
    same_day = su.market_inputs(prices, {**snapshot, "known_at": "2026-10-08T21:00:00Z"}, "EUR", DECISION, NO_FX, CONFIG)
    assert same_day.market_cap_provider_basis == "provider snapshot of 2026-10-08"


def test_002_market_cap_source_names_a_price_rolled_cross_check() -> None:
    from tests.test_stock_evidence import _evidence, _market, _period

    basis = "provider snapshot of 2026-07-01 rolled to the price date by price only (share changes not evidenced)"
    metrics = _evidence([_period(y) for y in _YEARS], market=_market(market_cap_provider=500.0, market_cap_provider_basis=basis)).metrics
    assert basis in str(metrics["market_cap"].source)



# ----- REAUDIT-004: an 8-K is the quarter's release only with period evidence -------------------------

def test_004_period_ends_are_read_from_the_release_text() -> None:
    from etf_cockpit.data.sec_filing_documents import _period_ends

    text = ("Results for the three and six months ended June 30, 2025 ... fiscal year ended Sept. 27, 2025; "
            "quarter ended December 31 2025. Guidance for the year ending December 31, 2026. Dated May 1, 2025.")
    assert _period_ends(text) == ("2025-06-30", "2025-09-27", "2025-12-31")


def _receipt_case(period_ends: dict[str, tuple[str, ...]], accessions=("a2",)):
    from datetime import UTC, datetime

    from etf_cockpit.data.earnings_surprise import _receipt

    acceptances = {"a1": {"accepted": "2025-07-10T20:00:00+00:00", "filed": "2025-07-10"},
                   "a2": {"accepted": "2025-07-30T20:00:00+00:00", "filed": "2025-07-30"},
                   "q": {"accepted": "2025-08-05T14:00:00+00:00", "filed": "2025-08-05"}}
    quarter = {"end": "2025-06-30", "filed": "2025-08-05", "accn": "q", "known": datetime(2025, 8, 5, 14, tzinfo=UTC)}
    tables = [{"accessionNumber": list(accessions), "form": ["8-K"] * len(accessions), "items": ["2.02"] * len(accessions)}]
    return _receipt(quarter, tables, acceptances, period_ends)


def test_004_sole_8k_without_period_evidence_falls_back_to_the_periodic_filing() -> None:
    assert _receipt_case({})[2] == "periodic filing"  # unparsed release
    assert _receipt_case({"a2": ("2024-12-31",)})[2] == "periodic filing"  # it updates prior-year results


def test_004_period_evidenced_release_is_the_receipt() -> None:
    assert _receipt_case({"a2": ("2025-06-30",)})[3] == "a2"
    assert _receipt_case({"a2": ("2025-06-30",)}, accessions=("a2", "a2"))[3] == "a2"  # one accession listed twice
    both = _receipt_case({"a1": ("2025-06-30",), "a2": ("2025-06-30",)}, accessions=("a1", "a2"))  # T-B01: the earliest proving release wins
    assert (both[2], both[3], both[4]) == ("8-K item 2.02", "a1", 2)
    assert _receipt_case({"a2": ("2025-06-30",)}, accessions=("a1", "a2"))[3] == "a2"  # a1 names no quarter


def test_004_stored_8k_rows_round_trip_their_period_evidence() -> None:
    import dataclasses
    import json
    from datetime import UTC, datetime

    from etf_cockpit.application.sec_evidence_refresh import _eight_k
    from etf_cockpit.data.sec_filing_documents import EightKFiling

    filing = EightKFiling("a", "8-K", "0000000001", "2025-07-30", datetime(2025, 7, 30, 20, tzinfo=UTC), ("2.02",), (),
                          "unavailable", "no_explicit_release_time", "ab" * 32, period_ends=("2025-06-30",))
    stored = json.loads(json.dumps(dataclasses.asdict(filing), default=lambda item: item.isoformat()))
    assert _eight_k(stored) == filing
    old = {key: value for key, value in stored.items() if key != "period_ends"}
    assert _eight_k(old).period_ends == ()


# ----- REAUDIT-003/007: Toto point statistic and dependence assumption are named -----------------------

def test_007_toto_point_statistic_names_the_calculation() -> None:
    from datetime import date

    from etf_cockpit.models.toto_adapter import toto_quantiles_to_log_return_results

    # Skewed daily deciles (Exp(1) - 1): the median of a 2-day sum is not the sum of daily medians.
    levels = np.linspace(0.1, 0.9, 9)
    daily = -np.log(1 - levels) - 1.0
    quantiles = np.repeat(daily[:, None, None, None], 2, axis=3)
    one, two = toto_quantiles_to_log_return_results(quantiles=quantiles, horizons=[1, 2], etf_id="A",
                                                     forecast_date=date(2025, 1, 9), run_id="r", model_version="m")
    assert one.point_statistic == "median"
    assert two.point_statistic == "median_of_sum_of_independent_daily_draws"  # REAUDIT-003: assumption in the name
    assert two.q50_return != pytest.approx(2 * daily[4], abs=0.02)  # not the sum of medians (-0.614)
