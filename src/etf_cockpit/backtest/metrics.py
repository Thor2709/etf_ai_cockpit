from __future__ import annotations

import numpy as np
import pandas as pd

from etf_cockpit.core.constants import TRADING_DAYS_PER_YEAR


MIN_STRESS_OBSERVATIONS = 20
CONCENTRATION_THRESHOLD = 0.5
STRESS_QUANTILE = 0.75


def max_drawdown(equity: pd.Series) -> float:
    raw = _normalise_series(equity)
    if (raw.dropna() <= 0).any():
        return -1.0
    valid = raw.where(raw > 0.0)
    running_peak = valid.cummax()
    drawdown = valid / running_peak - 1.0
    return min(0.0, float(drawdown.min())) if drawdown.notna().any() else 0.0


def tail_event_diagnostics(
    equity: pd.Series,
    benchmark: pd.Series | None = None,
    *,
    volatility: pd.Series | None = None,
    regime: pd.Series | None = None,
    sessions: pd.DatetimeIndex | None = None,
) -> dict[str, object]:
    """Return deterministic, descriptive tail and loss-cluster evidence.

    ``sessions`` is the session grid of the market: with it a return over a skipped session is not a one-session return
    (``multi_session_return_count`` counts those pairs); drawdown and the end values read the series as given.

    ``benchmark`` is retained for API compatibility but is not used: benchmark
    tail dependence is outside this slice. Optional volatility and regime
    observations are only used when explicitly supplied; no regime is inferred
    from returns. Missing values are never filled.
    """

    del benchmark
    raw = _normalise_series(equity)
    if raw.index.has_duplicates:
        return _empty_tail_diagnostics()
    multi_session = _multi_session_return_count(raw, sessions)
    observed_returns = _observed_returns(raw, sessions)
    returns = observed_returns.dropna()
    if returns.empty:
        return _empty_tail_diagnostics(multi_session)

    drawdown_start, drawdown_end, drawdown_duration = _worst_drawdown_window(raw)
    longest_cluster = 0
    current_cluster = 0
    for value in observed_returns:
        if pd.notna(value) and float(value) < 0:
            current_cluster += 1
            longest_cluster = max(longest_cluster, current_cluster)
        else:
            current_cluster = 0

    negative_returns = returns[returns < 0]
    largest_negative_date = negative_returns.idxmin() if not negative_returns.empty else None
    concentration = _negative_return_concentration(negative_returns)
    performance_concentration = _performance_concentration(returns)
    negative_contributions = _largest_negative_contributions(returns)
    high_volatility = _losses_during_high_volatility(observed_returns, volatility)
    regime_stress = _losses_during_regime_stress(observed_returns, regime)

    return {
        "diagnostic_method": "historical_tail_diagnostics.v2",
        "diagnostic_status": "available",
        "execution_allowed": False,
        "worst_1d_return": _window_return(observed_returns, 1),
        "worst_5d_return": _window_return(observed_returns, 5),
        "worst_10d_return": _window_return(observed_returns, 10),
        "worst_drawdown_start": _as_date(drawdown_start),
        "worst_drawdown_end": _as_date(drawdown_end),
        "worst_drawdown_duration_days": (
            (pd.Timestamp(drawdown_end) - pd.Timestamp(drawdown_start)).days
            if isinstance(raw.index, pd.DatetimeIndex) and drawdown_start is not None else None
        ),
        "worst_drawdown_duration_sessions": drawdown_duration,
        "observed_session_count": int((raw.notna() & (raw > 0)).sum()),
        "multi_session_return_count": multi_session,
        "loss_cluster_max_days": longest_cluster,
        "largest_negative_period_return": float(returns.min()) if not negative_returns.empty else None,
        "largest_negative_period_date": _as_date(largest_negative_date) if not negative_returns.empty else None,
        "largest_negative_contribution_periods": negative_contributions,
        "negative_return_concentration_share": concentration["share"],
        "negative_return_concentration_status": concentration["status"],
        "negative_return_concentration_reason": concentration["reason"],
        "negative_return_concentration_method": concentration["method"],
        "few_days_explain_most_performance": performance_concentration["positive_performance_few_sessions_explain_most"],
        **performance_concentration,
        **high_volatility,
        **regime_stress,
    }


def _as_date(value: object) -> object:
    return value.date() if hasattr(value, "date") else value


def _clean_series(values: pd.Series | None) -> pd.Series:
    clean = _normalise_series(values)
    return clean[clean > 0].dropna()


def _normalise_series(values: pd.Series | None) -> pd.Series:
    if values is None:
        return pd.Series(dtype=float)
    return pd.to_numeric(values, errors="coerce").replace([np.inf, -np.inf], np.nan).sort_index(kind="mergesort")


def _on_sessions(values: pd.Series, sessions: pd.DatetimeIndex | None) -> pd.Series:
    """The series on the session grid (a skipped session is a NaN row); without a grid, as given."""

    return values if sessions is None else values.reindex(sessions.union(values.index))


def _usable_returns(values: pd.Series) -> pd.Series:
    # A fall to zero is a -100 % return; a negative value stays invalid and a value after zero has no return.
    previous = values.shift(1)
    return values.notna() & (values >= 0) & previous.notna() & (previous > 0)


def _observed_returns(values: pd.Series, sessions: pd.DatetimeIndex | None = None) -> pd.Series:
    values = _on_sessions(values, sessions)
    return values.pct_change(fill_method=None).where(_usable_returns(values)).replace([np.inf, -np.inf], np.nan)


def _multi_session_return_count(values: pd.Series, sessions: pd.DatetimeIndex | None) -> int:
    """Valid neighbour pairs of the series that are not neighbours on the session grid."""

    if sessions is None:
        return 0
    return int(_usable_returns(values).sum() - _usable_returns(_on_sessions(values, sessions)).sum())


def _valid_segments(values: pd.Series) -> list[pd.Series]:
    valid = (values.notna() & (values > 0)).to_numpy(dtype=bool)
    segments: list[pd.Series] = []
    start: int | None = None
    for position, is_valid in enumerate(valid):
        if is_valid and start is None:
            start = position
        elif not is_valid and start is not None:
            segments.append(values.iloc[start:position])
            start = None
    if start is not None:
        segments.append(values.iloc[start:])
    return segments


def _worst_drawdown_window(values: pd.Series) -> tuple[object, object, int]:
    numeric = values.dropna()
    if numeric.empty:
        return None, None, 0
    positive_seen = False
    peak = -np.inf
    peak_pos = 0
    worst_dd = 0.0
    best_start = 0
    best_end = 0
    has_drawdown = False
    arr = values.to_numpy(dtype=float)
    for pos, val in enumerate(arr):
        if not np.isfinite(val):
            continue
        if val > 0.0:
            if not positive_seen or val > peak:
                peak = val
                peak_pos = pos
                positive_seen = True
            dd = val / peak - 1.0
            if not has_drawdown or dd < worst_dd:
                worst_dd = dd
                best_start = peak_pos
                best_end = pos
                has_drawdown = True
        elif positive_seen:
            dd = -1.0
            if not has_drawdown or dd < worst_dd:
                worst_dd = dd
                best_start = peak_pos
                best_end = pos
                has_drawdown = True
    if not has_drawdown:
        return None, None, 0
    return values.index[best_start], values.index[best_end], best_end - best_start + 1


def _window_return(returns: pd.Series, window: int) -> float | None:
    if len(returns) < window:
        return None
    values = (1.0 + returns).rolling(window, min_periods=window).apply(np.prod, raw=True) - 1.0
    return float(values.min()) if values.notna().any() else None


def _empty_tail_diagnostics(multi_session_return_count: int = 0) -> dict[str, object]:
    return {
        "diagnostic_method": "historical_tail_diagnostics.v2",
        "diagnostic_status": "unavailable",
        "execution_allowed": False,
        "worst_1d_return": None,
        "worst_5d_return": None,
        "worst_10d_return": None,
        "worst_drawdown_start": None,
        "worst_drawdown_end": None,
        "worst_drawdown_duration_days": None,
        "worst_drawdown_duration_sessions": None,
        "observed_session_count": 0,
        "multi_session_return_count": multi_session_return_count,
        "loss_cluster_max_days": 0,
        "largest_negative_period_return": None,
        "largest_negative_period_date": None,
        "largest_negative_contribution_periods": [],
        "negative_return_concentration_share": None,
        "negative_return_concentration_status": "unavailable",
        "negative_return_concentration_reason": "no finite negative return observations are available",
        "negative_return_concentration_method": "five worst observed loss sessions divided by total observed loss magnitude",
        "few_days_explain_most_performance": None,
        "performance_concentration_basis": "unavailable",
        "performance_concentration_method": "best/worst up-to-five observed sessions divided by same-sign gross log contribution",
        "performance_concentration_status": "unavailable",
        "performance_concentration_share": None,
        "positive_performance_concentration_share": None,
        "positive_performance_concentration_status": "unavailable",
        "positive_performance_few_sessions_explain_most": None,
        "negative_performance_concentration_share": None,
        "negative_performance_concentration_status": "unavailable",
        "negative_performance_few_sessions_explain_most": None,
        "losses_during_high_volatility": None,
        "high_volatility_loss_status": "unavailable",
        "high_volatility_loss_reason": "at least 20 finite return observations and 20 aligned realized-volatility observations are required",
        "high_volatility_loss_method": "loss-session alignment with 20-session realized volatility at or above its 75th percentile",
        "losses_during_regime_stress": None,
        "regime_stress_loss_status": "unavailable",
        "regime_stress_loss_reason": "regime observations were not supplied",
        "regime_stress_loss_method": "loss-session alignment with explicitly labelled stress regimes",
    }


def _negative_return_concentration(negative_returns: pd.Series) -> dict[str, object]:
    method = "five worst observed loss sessions divided by total observed loss magnitude"
    if negative_returns.empty:
        return {
            "share": None,
            "few_days_explain_most": None,
            "status": "unavailable",
            "reason": "no finite negative return observations are available",
            "method": method,
        }
    total_loss = float(-negative_returns.sum())
    if not np.isfinite(total_loss) or total_loss <= 0:
        return {
            "share": None,
            "few_days_explain_most": None,
            "status": "unavailable",
            "reason": "negative return magnitude is not finite",
            "method": method,
        }
    worst_losses = negative_returns.nsmallest(min(5, len(negative_returns)))
    share = float(min(1.0, -worst_losses.sum() / total_loss))
    return {
        "share": share,
        "few_days_explain_most": bool(share >= CONCENTRATION_THRESHOLD),
        "status": "available",
        "reason": "",
        "method": method,
    }


def _performance_concentration(returns: pd.Series) -> dict[str, object]:
    """Measure concentration of positive and negative gross log performance."""

    with np.errstate(divide="ignore"):  # a -100 % return has no log: it is dropped, not bridged
        log_returns = np.log1p(returns).replace([np.inf, -np.inf], np.nan).dropna()
    positive = log_returns[log_returns > 0]
    negative = log_returns[log_returns < 0]
    positive_share = _same_sign_concentration_share(positive, positive=True)
    negative_share = _same_sign_concentration_share(negative, positive=False)
    positive_status = "available" if positive_share is not None else "unavailable"
    negative_status = "available" if negative_share is not None else "unavailable"
    gross_log_return = float(log_returns.sum()) if not log_returns.empty else 0.0
    if gross_log_return > 0:
        basis = "positive_gross_log_return"
        selected_share = positive_share
    elif gross_log_return < 0:
        basis = "negative_gross_log_return"
        selected_share = negative_share
    else:
        basis = "flat_gross_log_return"
        selected_share = None
    return {
        "performance_concentration_basis": basis,
        "performance_concentration_method": "best/worst up-to-five observed sessions divided by same-sign gross log contribution",
        "performance_concentration_status": "available" if selected_share is not None else "unavailable",
        "performance_concentration_share": selected_share,
        "gross_log_return": gross_log_return,
        "positive_performance_concentration_share": positive_share,
        "positive_performance_concentration_status": positive_status,
        "positive_performance_few_sessions_explain_most": None if positive_share is None else bool(round(positive_share, 12) > 0.5),
        "negative_performance_concentration_share": negative_share,
        "negative_performance_concentration_status": negative_status,
        "negative_performance_few_sessions_explain_most": None if negative_share is None else bool(round(negative_share, 12) > 0.5),
        "few_days_explain_most_performance": None if selected_share is None else bool(round(selected_share, 12) > 0.5),
    }


def _same_sign_concentration_share(values: pd.Series, *, positive: bool) -> float | None:
    if values.empty:
        return None
    gross = float(values.sum() if positive else -values.sum())
    if not np.isfinite(gross) or gross <= 0:
        return None
    selected = values.nlargest(min(5, len(values))) if positive else values.nsmallest(min(5, len(values)))
    share = float((selected.sum() if positive else -selected.sum()) / gross)
    return min(1.0, share)


def _largest_negative_contributions(returns: pd.Series) -> list[dict[str, object]]:
    losses = returns[returns < 0].sort_values(kind="mergesort").head(5)
    return [
        {"date": _as_date(index), "return": float(value)}
        for index, value in losses.items()
    ]


def _losses_during_high_volatility(
    returns: pd.Series,
    volatility: pd.Series | None,
) -> dict[str, object]:
    prefix = "high_volatility_loss"
    method = "loss-session alignment with 20-session realized volatility at or above its 75th percentile"
    if volatility is None:
        observed_volatility = returns.rolling(20, min_periods=20).std()
    else:
        method = "loss-session alignment with supplied volatility at or above its 75th percentile"
        observed_volatility = pd.to_numeric(volatility, errors="coerce").replace([np.inf, -np.inf], np.nan)
    aligned = pd.concat(
        [returns.rename("return"), observed_volatility.rename("volatility")], axis=1, join="inner"
    ).dropna()
    if len(aligned) < MIN_STRESS_OBSERVATIONS:
        return {
            "losses_during_high_volatility": None,
            f"{prefix}_status": "unavailable",
            f"{prefix}_reason": f"at least {MIN_STRESS_OBSERVATIONS} aligned finite observations are required",
            f"{prefix}_method": method,
        }
    threshold = float(aligned["volatility"].quantile(STRESS_QUANTILE))
    if not np.isfinite(threshold):
        return {
            "losses_during_high_volatility": None,
            f"{prefix}_status": "unavailable",
            f"{prefix}_reason": "volatility threshold is not finite",
            f"{prefix}_method": method,
        }
    losses = aligned["return"] < 0
    high_volatility_losses = losses & (aligned["volatility"] >= threshold)
    return {
        "losses_during_high_volatility": bool(high_volatility_losses.any()),
        f"{prefix}_status": "available",
        f"{prefix}_reason": "",
        f"{prefix}_method": method,
        "high_volatility_threshold": threshold,
        "high_volatility_loss_sessions": int(high_volatility_losses.sum()),
        "loss_sessions_observed": int(losses.sum()),
    }


def _losses_during_regime_stress(
    returns: pd.Series,
    regime: pd.Series | None,
) -> dict[str, object]:
    prefix = "regime_stress_loss"
    method = "loss-session alignment with explicitly labelled stress regimes"
    if regime is None:
        return {
            "losses_during_regime_stress": None,
            f"{prefix}_status": "unavailable",
            f"{prefix}_reason": "regime observations were not supplied",
            f"{prefix}_method": method,
        }
    labels = regime.astype("string").str.strip().str.lower()
    aligned = pd.concat([returns.rename("return"), labels.rename("regime")], axis=1, join="inner").dropna()
    if len(aligned) < MIN_STRESS_OBSERVATIONS:
        return {
            "losses_during_regime_stress": None,
            f"{prefix}_status": "unavailable",
            f"{prefix}_reason": f"at least {MIN_STRESS_OBSERVATIONS} aligned finite observations are required",
            f"{prefix}_method": method,
        }
    stress_labels = {"stress", "stressed", "crisis", "risk-off", "risk_off", "defensive"}
    stress = aligned["regime"].isin(stress_labels)
    if not stress.any():
        return {
            "losses_during_regime_stress": None,
            f"{prefix}_status": "unavailable",
            f"{prefix}_reason": "no recognised regime-stress labels are available",
            f"{prefix}_method": method,
        }
    return {
        "losses_during_regime_stress": bool(((aligned["return"] < 0) & stress).any()),
        f"{prefix}_status": "available",
        f"{prefix}_reason": "",
        f"{prefix}_method": method,
        "regime_stress_loss_sessions": int(((aligned["return"] < 0) & stress).sum()),
        "regime_stress_sessions_observed": int(stress.sum()),
    }


# Observations spaced wider than this many calendar days are not daily sessions.
_DAILY_SPACING_MAX_DAYS = 5.0
_CALENDAR_DAYS_PER_YEAR = 365.25


def _calendar_years(raw_equity: pd.Series, valid_positions: np.ndarray) -> float | None:
    """Elapsed calendar years for non-daily series; None keeps the session-count convention.

    A weekly or monthly series counted in rows would be annualised as if every row
    were a session (260 weekly rows read as 1.03 years instead of 5).  Daily
    session series keep the established sessions / 252 convention.
    """

    index = raw_equity.index
    if not isinstance(index, pd.DatetimeIndex) or len(valid_positions) < 2:
        return None
    valid_index = index[valid_positions]
    gaps = np.asarray((valid_index[1:] - valid_index[:-1]).total_seconds(), dtype=float) / 86_400.0
    if gaps.size == 0 or float(np.median(gaps)) <= _DAILY_SPACING_MAX_DAYS:
        return None
    elapsed_days = float((valid_index[-1] - valid_index[0]).total_seconds()) / 86_400.0
    return elapsed_days / _CALENDAR_DAYS_PER_YEAR if elapsed_days > 0 else None


_SESSION_DENSITY_FLOOR = 0.9  # a complete exchange calendar stays above 0.95 over 90 days
_DENSITY_MIN_CALENDAR_DAYS = 90


def _sparse_daily_years(raw_equity: pd.Series, valid_positions: np.ndarray) -> float | None:
    """Calendar years of a daily-spaced series that lacks more than 10 % of the sessions; else None."""

    index = raw_equity.index
    if not isinstance(index, pd.DatetimeIndex) or len(valid_positions) < 2:
        return None
    days = float((index[valid_positions[-1]] - index[valid_positions[0]]).total_seconds()) / 86_400.0
    span = int(valid_positions[-1] - valid_positions[0])
    expected = days * TRADING_DAYS_PER_YEAR / _CALENDAR_DAYS_PER_YEAR
    if days >= _DENSITY_MIN_CALENDAR_DAYS and span < _SESSION_DENSITY_FLOOR * expected:
        return days / _CALENDAR_DAYS_PER_YEAR
    return None


def _infer_periods_per_year(
    raw_equity: pd.Series,
    valid_positions: np.ndarray,
    explicit: float | None = None,
) -> tuple[float | None, str]:
    """Resolve periodic annualisation factor without assuming 252 for weekly/monthly/irregular series."""

    if explicit is not None:
        if isinstance(explicit, bool) or not isinstance(explicit, (int, float, np.number)):
            raise ValueError("periods_per_year must be a positive finite number")
        value = float(explicit)
        if not np.isfinite(value) or value <= 0.0:
            raise ValueError("periods_per_year must be a positive finite number")
        return value, "explicit"

    index = raw_equity.index
    if not isinstance(index, pd.DatetimeIndex) or len(valid_positions) < 2:
        return float(TRADING_DAYS_PER_YEAR), "default_daily_sessions"

    valid_index = index[valid_positions]
    gaps = np.asarray((valid_index[1:] - valid_index[:-1]).total_seconds(), dtype=float) / 86_400.0
    positive_gaps = gaps[gaps > 0.0]
    if positive_gaps.size == 0:
        return None, "non_positive_time_spacing"
    median_gap = float(np.median(positive_gaps))
    if median_gap <= _DAILY_SPACING_MAX_DAYS:
        return float(TRADING_DAYS_PER_YEAR), "inferred_daily_sessions"
    if 5.5 <= median_gap <= 8.5:
        q25, q75 = np.percentile(positive_gaps, [25, 75])
        if float(positive_gaps.max()) / max(float(positive_gaps.min()), 1e-9) <= 10.0 or (q75 - q25) <= 0.5 * median_gap:
            return 52.0, "inferred_weekly"
    if 26.0 <= median_gap <= 34.0:
        q25, q75 = np.percentile(positive_gaps, [25, 75])
        if float(positive_gaps.max()) / max(float(positive_gaps.min()), 1e-9) <= 10.0 or (q75 - q25) <= 0.5 * median_gap:
            return 12.0, "inferred_monthly"
    if 85.0 <= median_gap <= 96.0:
        q25, q75 = np.percentile(positive_gaps, [25, 75])
        if float(positive_gaps.max()) / max(float(positive_gaps.min()), 1e-9) <= 10.0 or (q75 - q25) <= 0.5 * median_gap:
            return 4.0, "inferred_quarterly"
    if 355.0 <= median_gap <= 375.0:
        return 1.0, "inferred_annual"

    q25, q75 = np.percentile(positive_gaps, [25, 75])
    ratio = float(positive_gaps.max()) / max(float(positive_gaps.min()), 1e-9)
    if ratio > 10.0 and (q75 - q25) > 0.5 * median_gap:
        return None, "unknown_irregular_frequency"
    return _CALENDAR_DAYS_PER_YEAR / median_gap, "inferred_calendar_spacing"


def performance_metrics(
    equity: pd.Series,
    benchmark: pd.Series | None = None,
    turnover: float = 0.0,
    cost_drag: float = 0.0,
    *,
    periods_per_year: float | None = None,
    sessions: pd.DatetimeIndex | None = None,
) -> dict[str, object]:
    """Return and risk metrics of one equity curve; an unavailable value is ``None`` with a reason, never 0.0.

    Sharpe and Sortino use the annualised mean log return against a zero target (no risk-free rate input).
    Annualisation counts sessions (252 a year); a daily-spaced series that lacks more than 10 % of the
    sessions uses calendar time, but a series that lacks less than 10 % keeps the session convention (its CAGR
    exponent can be up to 11 % high). ``annualisation_basis`` names the convention used.
    """

    raw_equity = _normalise_series(equity)
    if raw_equity.index.has_duplicates:
        return _unavailable_metrics(raw_equity, benchmark, turnover, cost_drag, "duplicate_session_labels")
    observed = raw_equity.dropna()

    # Detect insolvency / total loss before positive-only filtering can erase ruin.
    if len(observed) >= 2 and float(observed.iloc[0]) > 0.0 and bool((observed <= 0.0).any()):
        return _ruin_metrics(raw_equity, benchmark, turnover, cost_drag, sessions)

    equity = _clean_series(raw_equity)
    if len(equity) < 3:
        return _unavailable_metrics(raw_equity, benchmark, turnover, cost_drag, "fewer_than_three_valid_observations", sessions)
    returns = _adjacent_log_returns(raw_equity, sessions)
    if len(returns) < 2:
        return _unavailable_metrics(raw_equity, benchmark, turnover, cost_drag, "fewer_than_two_adjacent_returns", sessions)
    # The annualisation span covers the elapsed sessions, gaps included.
    valid_positions = np.flatnonzero((raw_equity.notna() & (raw_equity > 0)).to_numpy())
    inferred_periods, _ = _infer_periods_per_year(
        raw_equity, valid_positions, explicit=periods_per_year
    )
    years = max(int(valid_positions[-1] - valid_positions[0]), len(returns)) / TRADING_DAYS_PER_YEAR
    calendar_years = _calendar_years(raw_equity, valid_positions)
    sparse_years = (
        _sparse_daily_years(raw_equity, valid_positions)
        if calendar_years is None and periods_per_year is None
        else None
    )
    basis = "sessions_252"
    if calendar_years is not None:
        years, basis = calendar_years, "calendar_time"
    elif sparse_years is not None:
        years, basis, inferred_periods = sparse_years, "calendar_time", len(returns) / sparse_years
    elif periods_per_year is not None and inferred_periods is not None:
        years = max(int(valid_positions[-1] - valid_positions[0]), len(returns)) / inferred_periods
        basis = "explicit_periods"

    cagr = float((equity.iloc[-1] / equity.iloc[0]) ** (1.0 / max(years, 1e-9)) - 1.0)
    mdd = max_drawdown(raw_equity)
    unavailable_ratios: list[str] = []
    calmar: float | None = float(cagr / abs(mdd)) if mdd < 0 else None
    if calmar is None:
        unavailable_ratios.append("calmar:no_drawdown")

    if inferred_periods is None:
        vol: float | None = None
        sharpe: float | None = None
        sortino: float | None = None
        information: float | None = None
    else:
        scale = float(np.sqrt(inferred_periods))
        vol = float(returns.std() * scale)
        sharpe = float((returns.mean() * inferred_periods) / vol) if vol > 1e-12 else None
        if sharpe is None:
            unavailable_ratios.append("sharpe:zero_volatility")
        # Downside deviation against a zero target over ALL observations (root mean square of the shortfall).
        downside = float(np.sqrt(np.mean(np.minimum(returns.to_numpy(dtype=float), 0.0) ** 2))) * scale
        sortino = float((returns.mean() * inferred_periods) / downside) if downside > 1e-12 else None
        if sortino is None:
            unavailable_ratios.append("sortino:no_downside")
        information = None
        if benchmark is not None and not benchmark.empty:
            bench_raw = _normalise_series(benchmark)
            if not bench_raw.index.has_duplicates:
                # Both series are measured over the same start and end dates (the benchmark on the equity grid).
                bench_returns = _adjacent_log_returns(bench_raw.reindex(raw_equity.index), sessions)
                aligned = pd.concat([returns, bench_returns], axis=1, sort=False).dropna()
                if len(aligned) >= 2:
                    active = aligned.iloc[:, 0] - aligned.iloc[:, 1]
                    tracking_error = float(active.std() * scale)
                    if tracking_error > 1e-12:
                        information = float(active.mean() * inferred_periods / tracking_error)
    return {
        "cagr": cagr,
        "volatility": vol,
        "sharpe": sharpe,
        "sortino": sortino,
        "max_drawdown": mdd,
        "calmar": calmar,
        "turnover": turnover,
        "cost_drag": cost_drag,
        "information_ratio": information,
        "annualisation_basis": basis,
        "unavailable_reason": None,
        "ratio_unavailable_reasons": ";".join(sorted(unavailable_ratios)),
        **_payoff_diagnostics(returns),
        **tail_event_diagnostics(raw_equity, benchmark=benchmark, sessions=sessions),
    }


def _ruin_metrics(
    raw_equity: pd.Series,
    benchmark: pd.Series | None,
    turnover: float,
    cost_drag: float,
    sessions: pd.DatetimeIndex | None = None,
) -> dict[str, object]:
    return {
        "cagr": -1.0,
        "volatility": None,
        "sharpe": None,
        "sortino": None,
        "max_drawdown": -1.0,
        "calmar": -1.0,
        "turnover": turnover,
        "cost_drag": cost_drag,
        "information_ratio": None,
        "annualisation_basis": None,
        "unavailable_reason": None,
        "ratio_unavailable_reasons": "sharpe:ruin;sortino:ruin",
        **_payoff_diagnostics(pd.Series(dtype=float)),
        **tail_event_diagnostics(raw_equity, benchmark=benchmark, sessions=sessions),
    }


def _unavailable_metrics(
    raw_equity: pd.Series,
    benchmark: pd.Series | None,
    turnover: float,
    cost_drag: float,
    reason: str,
    sessions: pd.DatetimeIndex | None = None,
) -> dict[str, object]:
    """Too little evidence for a return metric: each one is None with the reason; never 0.0."""

    duplicates = raw_equity.index.has_duplicates
    # Counts every finite value: an all-zero book still has the max drawdown of -100 % that max_drawdown() gives it.
    observed = int(raw_equity.notna().sum())
    return {
        "cagr": None,
        "volatility": None,
        "sharpe": None,
        "sortino": None,
        "max_drawdown": None if duplicates or observed < 2 else max_drawdown(raw_equity),
        "calmar": None,
        "turnover": turnover,
        "cost_drag": cost_drag,
        "information_ratio": None,
        "annualisation_basis": None,
        "unavailable_reason": reason,
        "ratio_unavailable_reasons": "",
        **_payoff_diagnostics(pd.Series(dtype=float)),
        **(_empty_tail_diagnostics() if duplicates else tail_event_diagnostics(raw_equity, benchmark=benchmark, sessions=sessions)),
    }


def _adjacent_log_returns(values: pd.Series, sessions: pd.DatetimeIndex | None = None) -> pd.Series:
    """Log returns between consecutive observations that are both valid; a gap is never bridged, a skipped session is a gap."""

    values = _on_sessions(values, sessions)
    valid = values.notna() & (values > 0)
    adjacent = valid & valid.shift(1, fill_value=False)
    clean = values.where(valid)
    with np.errstate(divide="ignore", invalid="ignore"):
        log_prices = np.log(clean)
    return (log_prices - log_prices.shift(1)).where(adjacent).replace([np.inf, -np.inf], np.nan).dropna()


def _payoff_diagnostics(returns: pd.Series) -> dict[str, object]:
    disclaimer = (
        "Descriptive payoff profile only; no trade recommendation is derived from payoff profile; "
        "execution_allowed=false."
    )
    clean = returns.replace([np.inf, -np.inf], np.nan).dropna().astype(float)
    nonzero = clean[clean != 0]
    # The payoff statistics read the active periods (zero returns removed); the mean of all periods and the active share say what that leaves out.
    basis = {
        "payoff_basis": "active_periods",
        "active_period_fraction": float(len(nonzero) / len(clean)) if len(clean) else None,
        "expected_value_all_periods": float(clean.mean()) if len(clean) else None,
    }
    if nonzero.empty:
        return {
            "return_hit_rate": None,
            "average_win_return": None,
            "average_loss_return": None,
            "payoff_ratio": None,
            "expected_value_per_period": None,
            **basis,
            "payoff_asymmetry_warning": "insufficient_return_distribution",
            "skew": None,
            "payoff_profile": "insufficient data",
            "losses_dominate_wins": None,
            "loss_dominance_warning": "insufficient_return_distribution",
            "payoff_profile_disclaimer": disclaimer,
        }
    wins = nonzero[nonzero > 0]
    losses = nonzero[nonzero < 0]
    hit_rate = float(len(wins) / len(nonzero))
    average_win = float(wins.mean()) if not wins.empty else None
    average_loss = abs(float(losses.mean())) if not losses.empty else None
    payoff_ratio = None
    if average_win is not None and average_loss is not None and average_loss > 0:
        payoff_ratio = float(average_win / average_loss)
    expected_value = None
    if average_win is not None and average_loss is not None:
        expected_value = float(hit_rate * average_win - (1.0 - hit_rate) * average_loss)
    standard_deviation = float(nonzero.std()) if len(nonzero) > 1 else 0.0
    skew = (
        float(nonzero.skew())
        if (
            len(nonzero) >= MIN_STRESS_OBSERVATIONS
            and standard_deviation > 0
            and not np.isclose(standard_deviation, 0.0)
        )
        else None
    )
    sufficient_distribution = len(nonzero) >= MIN_STRESS_OBSERVATIONS and not wins.empty and not losses.empty
    if not sufficient_distribution:
        payoff_profile = "insufficient data"
    elif hit_rate < 0.50 and (
        (payoff_ratio is not None and payoff_ratio >= 1.5) or (skew is not None and skew > 0.2)
    ):
        payoff_profile = "trend-like"
    elif hit_rate >= 0.55 and (
        (payoff_ratio is not None and payoff_ratio < 1.0) or (skew is not None and skew < -0.2)
    ):
        payoff_profile = "mean-reversion-like"
    else:
        payoff_profile = "mixed"
    total_win_magnitude = float(wins.sum()) if not wins.empty else None
    total_loss_magnitude = abs(float(losses.sum())) if not losses.empty else None
    losses_dominate_wins = None
    if total_win_magnitude is not None and total_loss_magnitude is not None and expected_value is not None:
        losses_dominate_wins = bool(
            total_loss_magnitude > total_win_magnitude or expected_value < 0
        )
    warning = "balanced_or_positive_payoff"
    if average_loss is None:
        warning = "no_losing_periods_in_sample"
    elif average_win is None:
        warning = "no_winning_periods_in_sample"
    elif payoff_ratio is None:
        warning = "insufficient_return_distribution"
    elif payoff_ratio < 0.75:
        warning = "negative_payoff_asymmetry"
    elif hit_rate >= 0.60 and payoff_ratio < 1.0:
        warning = "high_hit_rate_low_payoff"
    if losses_dominate_wins is None:
        loss_dominance_warning = "insufficient_return_distribution"
    elif losses_dominate_wins:
        loss_dominance_warning = "losses_dominate_wins"
    else:
        loss_dominance_warning = "wins_dominate_losses"
    return {
        "return_hit_rate": round(hit_rate, 4),
        "average_win_return": None if average_win is None else round(average_win, 6),
        "average_loss_return": None if average_loss is None else round(average_loss, 6),
        "payoff_ratio": None if payoff_ratio is None else round(payoff_ratio, 4),
        "expected_value_per_period": None if expected_value is None else round(expected_value, 6),
        **basis,
        "payoff_asymmetry_warning": warning,
        "skew": None if skew is None else round(skew, 6),
        "payoff_profile": payoff_profile,
        "losses_dominate_wins": losses_dominate_wins,
        "loss_dominance_warning": loss_dominance_warning,
        "payoff_profile_disclaimer": disclaimer,
    }
