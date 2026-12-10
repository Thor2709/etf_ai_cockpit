from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from math import ceil, expm1, isfinite, log1p, sqrt
from numbers import Real
from pathlib import Path

import numpy as np
import pandas as pd

from etf_cockpit.core.paths import DERIVED_DIR, FORECASTS_DIR
from etf_cockpit.features.returns import log_price_ratio
from etf_cockpit.models.distribution_store import QUANTILE_FIELDS, QUANTILE_LEVELS


CALIBRATION_COLUMNS = [
    "instrument_id",
    "model_name",
    "horizon_days",
    "evaluated_forecasts",
    "matured_forecasts",
    "oos_mase",
    "oos_directional_accuracy",
    "q10_q90_coverage",
    "grade_coverage",
    "calibration_score_10",
    "calibration_status",
    "calibration_label",
]
_CONFORMAL_NOMINAL_COVERAGE = 0.80
_CONFORMAL_QUANTILES = (5, 10, 25, 50, 75, 90, 95)


def conformal_quantile_adjustment(
    nonconformity_scores: Iterable[object],
    *,
    minimum_matured_samples: int,
    target_coverage: float = _CONFORMAL_NOMINAL_COVERAGE,
) -> dict[str, object]:
    """Return the finite-sample split-conformal upper order statistic.

    The rank is ``ceil((n + 1) * target_coverage)`` (one based). A rank above
    ``n`` has no finite-sample guarantee, so the result is unavailable instead
    of silently capped (e.g. n=2/3 at 80% coverage). The caller supplies only
    scores from predictions whose outcomes matured strictly before its
    decision time.
    """

    minimum_value = _finite_number(minimum_matured_samples)
    coverage_value = _finite_number(target_coverage)
    if minimum_value is None or not minimum_value.is_integer() or coverage_value is None:
        return {"status": "unavailable", "reason": "Conformal thresholds are invalid.", "adjustment": None, "sample_count": 0}
    minimum = int(minimum_value)
    coverage = coverage_value
    if minimum < 1 or not 0 < coverage < 1:
        return {"status": "unavailable", "reason": "Conformal thresholds are invalid.", "adjustment": None, "sample_count": 0}
    scores = np.asarray(
        [float(value) for value in nonconformity_scores if _finite_number(value) is not None],
        dtype=float,
    )
    scores = scores[np.isfinite(scores) & (scores >= 0)]
    count = int(scores.size)
    if count < minimum:
        return {
            "status": "unavailable",
            "reason": f"Only {count} matured calibration samples are available; {minimum} are required.",
            "adjustment": None,
            "sample_count": count,
        }
    rank = ceil((count + 1) * coverage)
    if rank > count:
        return {
            "status": "unavailable",
            "reason": (
                f"{count} matured calibration samples cannot support a finite-sample "
                f"{coverage:.0%} conformal rank (rank {rank} exceeds the sample count)."
            ),
            "adjustment": None,
            "sample_count": count,
        }
    adjustment = float(np.partition(scores, rank - 1)[rank - 1])
    return {"status": "available", "reason": None, "adjustment": adjustment, "sample_count": count}


def coverage_confidence_interval(hits: Iterable[object]) -> tuple[float, float] | None:
    """Return the two-sided 95% Wilson interval for Bernoulli coverage hits."""

    values = [float(value) for value in hits if _finite_number(value) in (0.0, 1.0)]
    count = len(values)
    if not count:
        return None
    successes = sum(values)
    z = 1.96  # Standard normal 95% confidence level, conservative at small n.
    proportion = successes / count
    denominator = 1 + z * z / count
    centre = (proportion + z * z / (2 * count)) / denominator
    radius = z * sqrt((proportion * (1 - proportion) / count) + z * z / (4 * count * count)) / denominator
    return max(0.0, centre - radius), min(1.0, centre + radius)


def calibrate_forecast_distribution(
    forecasts: pd.DataFrame,
    prices: pd.DataFrame,
    distribution: Mapping[str, object] | None,
    *,
    instrument_id: str,
    decision_time: object,
    settings: object | None,
) -> dict[str, object]:
    """Apply a point-in-time split-conformal adjustment to one forecast band.

    Rows are matched on instrument and exact horizon, require successful,
    score-eligible predictions with explicit 10th and 90th quantiles, and use
    adjusted-close outcomes at the corresponding trading-session horizon.
    Outcomes on the decision date are excluded because date-only prices do
    not establish whether they were known before an intraday decision.
    """

    output = dict(distribution) if isinstance(distribution, Mapping) else {}
    probability_fields = ("probability_loss", "probability_beat_cash", "probability_beat_benchmark")
    for field in probability_fields:
        output[field] = None
    output["probability_calibration_status"] = "unavailable"
    output["probability_calibration_reason"] = "Matching calibrated probability evidence is unavailable."
    metadata: dict[str, object] = {
        "status": "unavailable",
        "reason": "Forecast calibration inputs are unavailable.",
        "sample_count": 0,
        "empirical_coverage": None,
        "coverage_confidence_interval": None,
        "confidence_interval_method": "wilson_95",
        "nominal_coverage": _CONFORMAL_NOMINAL_COVERAGE,
        "coverage_tolerance": None,
        "adjustment": None,
        "poor_calibration": False,
        "model_construction": [],
        # The nonconformity scores use the median of the member bands; the production band is the (never
        # narrower) mixture band, so the adjustment errs wide. One adjustment, measured on the q10-q90
        # band, moves every level.
        "nonconformity_band_basis": "median_of_member_bands",
        "widening_scope": "one_adjustment_from_the_q10_q90_band_applied_to_every_level",
    }
    output["conformal_calibration"] = metadata

    model_construction = _distribution_model_construction(output)
    if model_construction is None:
        metadata["reason"] = "Target model identity is missing or invalid for calibration."
        return output
    metadata["model_construction"] = model_construction

    minimum = _setting_number(settings, "minimum_matured_samples", integer=True)
    tolerance = _setting_number(settings, "coverage_tolerance")
    if minimum is None or minimum < 2 or tolerance is None or not 0 <= tolerance <= 0.2:
        metadata["reason"] = "Forecast calibration configuration is missing or invalid."
        return output
    metadata["coverage_tolerance"] = tolerance
    cutoff = _decision_cutoff(decision_time)
    if cutoff is None:
        metadata["reason"] = "A valid decision time is required for point-in-time calibration."
        return output
    horizon = _finite_number(output.get("horizon_days"))
    q10 = _finite_number(output.get("q10_return"))
    q50 = _finite_number(output.get("q50_return"))
    q90 = _finite_number(output.get("q90_return"))
    if horizon is None or horizon <= 0 or not horizon.is_integer() or q10 is None or q50 is None or q90 is None:
        metadata["reason"] = "A valid horizon and complete q10/q50/q90 forecast band are required."
        return output
    output = _repair_distribution_quantiles(output)
    output["conformal_calibration"] = metadata
    if not isinstance(forecasts, pd.DataFrame) or forecasts.empty:
        metadata["reason"] = "Historical forecast rows are unavailable."
        return output
    forecast_columns = {
        "etf_id", "model_name", "forecast_date", "horizon_days", "expected_return",
        "q10_return", "q90_return", "status", "model_allowed_in_score", "model_id",
        "prediction_id", "fold_id", "out_of_fold",
    }
    if not forecast_columns.issubset(forecasts.columns):
        metadata["reason"] = "Historical forecasts are missing out-of-fold model and prediction provenance."
        return output
    known_columns = [column for column in ("created_at", "known_at") if column in forecasts.columns]
    if not known_columns:
        metadata["reason"] = "Historical forecasts are missing a verifiable knowledge timestamp."
        return output
    price_columns = {"etf_id", "date", "adjusted_close"}
    if not isinstance(prices, pd.DataFrame) or prices.empty or not price_columns.issubset(prices.columns):
        metadata["reason"] = "A dated adjusted-close price snapshot is unavailable."
        return output

    decision_day = cutoff.normalize()
    price_columns = ["date", "adjusted_close", *(column for column in ("is_stale", "stale", "staleness_status", "freshness_status") if column in prices)]
    price_frame = prices.loc[prices["etf_id"].astype(str).eq(str(instrument_id)), price_columns].copy()
    price_frame["date"] = pd.to_datetime(price_frame["date"], errors="coerce", utc=True, format="mixed").dt.normalize()
    price_frame["adjusted_close"] = pd.to_numeric(price_frame["adjusted_close"], errors="coerce")
    price_frame = price_frame.loc[
        price_frame["date"].notna()
        & price_frame["date"].lt(decision_day)
    ].sort_values("date", kind="stable")
    if price_frame["date"].duplicated().any():
        metadata["reason"] = "Conflicting price rows prevent point-in-time calibration."
        return output
    price_dates = pd.DatetimeIndex(price_frame["date"])
    closes = price_frame["adjusted_close"].to_numpy(dtype=float)
    stale_prices = price_frame.apply(_price_is_stale, axis=1).to_numpy(dtype=bool)
    if len(price_dates) <= int(horizon):
        metadata["reason"] = "The price snapshot does not contain matured target sessions."
        return output

    history = forecasts.loc[
        forecasts["etf_id"].astype(str).eq(str(instrument_id))
        & pd.to_numeric(forecasts["horizon_days"], errors="coerce").eq(int(horizon))
        & forecasts["status"].astype(str).str.lower().eq("ok")
        & forecasts["model_allowed_in_score"].astype(str).str.lower().isin({"true", "1", "yes"})
    ].copy()
    history["forecast_date"] = pd.to_datetime(history["forecast_date"], errors="coerce", utc=True, format="mixed").dt.normalize()
    # A row written (or first known) after the decision time cannot have been available then, even
    # when its origin and outcome dates precede it (backfills, late reruns); an unreadable stamp fails closed.
    for known_column in known_columns:
        known = pd.to_datetime(history[known_column], errors="coerce", utc=True, format="mixed")
        history[f"_known_{known_column}"] = known
        # Forecast-origin boundary: the row must also have been known by the end of its origin session,
        # otherwise it may embed outcomes that followed the origin.
        origin_end = history["forecast_date"] + pd.Timedelta(days=1) - pd.Timedelta(nanoseconds=1)
        history = history.loc[known.notna() & known.le(cutoff) & known.le(origin_end)].copy()
    history["expected_return"] = pd.to_numeric(history["expected_return"], errors="coerce")
    history["q10_return"] = pd.to_numeric(history["q10_return"], errors="coerce")
    history["q90_return"] = pd.to_numeric(history["q90_return"], errors="coerce")
    history["model_id"] = history["model_id"].map(_nonempty_text)
    history["prediction_id"] = history["prediction_id"].map(_nonempty_text)
    history["fold_id"] = history["fold_id"].map(_nonempty_text)
    history["_model_member"] = history.apply(lambda row: _matching_model_member(row, model_construction), axis=1)
    history["_out_of_fold"] = history["out_of_fold"].map(_truthy)
    history["_run_id"] = history["run_id"].map(_nonempty_text) if "run_id" in history else ""
    history = history.loc[
        history["forecast_date"].notna()
        & history["forecast_date"].lt(decision_day)
        & history["_model_member"].notna()
        & history["_out_of_fold"]
        & history["fold_id"].notna()
        & history["prediction_id"].notna()
        & history["expected_return"].notna()
        & history["q10_return"].notna()
        & history["q90_return"].notna()
    ]
    if history.empty:
        metadata["reason"] = "No matching out-of-fold predictions with verifiable provenance are available."
        return output

    candidates: dict[tuple[str, tuple[str, str, int]], dict[str, object]] = {}
    conflicts: set[tuple[str, tuple[str, str, int]]] = set()
    for row in history.to_dict(orient="records"):
        origin = price_dates.get_indexer([row["forecast_date"]])[0]
        if origin < 0 or origin + int(horizon) >= len(price_dates):
            continue
        target_day = price_dates[origin + int(horizon)]
        if not target_day < decision_day:
            continue
        # Prices expose a date-only maturity boundary, so timestamps after its normalized
        # session boundary are not proven available at maturity.
        if any(pd.Timestamp(row[f"_known_{column}"]) > target_day for column in known_columns):
            continue
        if stale_prices[origin] or stale_prices[origin + int(horizon)]:
            continue
        expected = _finite_number(row.get("expected_return"))
        lower = _finite_number(row.get("q10_return"))
        upper = _finite_number(row.get("q90_return"))
        origin_close = closes[origin]
        target_close = closes[origin + int(horizon)]
        if (
            expected is None
            or lower is None
            or upper is None
            or lower > upper
            or not isfinite(origin_close)
            or not isfinite(target_close)
            or origin_close <= 0
            or target_close <= 0
        ):
            continue
        # Forecast returns are log returns (see models.base), so the realised
        # outcome is a log return too.
        actual = log_price_ratio(target_close, origin_close)
        if not isfinite(actual):
            continue
        prediction_id = str(row["prediction_id"])
        outcome_identity = (str(instrument_id), target_day.date().isoformat(), int(horizon))
        dedupe_key = (prediction_id, outcome_identity)
        candidate = {
            "model_member": int(row["_model_member"]),
            "forecast_date": row["forecast_date"],
            "run_id": str(row["_run_id"] or ""),
            "prediction_id": prediction_id,
            "expected": expected,
            "lower": lower,
            "upper": upper,
            "actual": actual,
            "target_day": target_day,
            "outcome_identity": outcome_identity,
        }
        previous = candidates.get(dedupe_key)
        if previous is not None:
            if any(previous[field] != candidate[field] for field in ("model_member", "forecast_date", "run_id", "expected", "lower", "upper", "actual")):
                conflicts.add(dedupe_key)
            continue
        candidates[dedupe_key] = candidate

    for key in conflicts:
        candidates.pop(key, None)

    # Runs of the same ensemble on one instrument/horizon/target day are not
    # independent: collapse them to one event per realised outcome, keeping the
    # most conservative (largest-nonconformity, any-miss) observation.
    events: dict[tuple[object, ...], dict[tuple[object, ...], dict[int, dict[str, object]]]] = {}
    for candidate in candidates.values():
        run_key = (candidate["forecast_date"], candidate["run_id"])
        members = events.setdefault(candidate["outcome_identity"], {}).setdefault(run_key, {})
        member = int(candidate["model_member"])
        if member in members:
            # Multiple distinct predictions from one ensemble member make
            # this historical ensemble outcome ambiguous.
            members[member] = {}
        elif members.get(member) != {}:
            members[member] = candidate

    scores: list[float] = []
    hits: list[float] = []
    expected_members = set(range(len(model_construction)))
    for runs in events.values():
        outcome_scores: list[float] = []
        outcome_hits: list[float] = []
        for members in runs.values():
            if set(members) != expected_members or any(not member for member in members.values()):
                continue
            member_rows = list(members.values())
            actual = float(member_rows[0]["actual"])
            lower = float(np.median([float(member["lower"]) for member in member_rows]))
            upper = float(np.median([float(member["upper"]) for member in member_rows]))
            if lower > upper:
                continue
            # Interval nonconformity is zero inside the historical q10–q90 band.
            outcome_scores.append(max(lower - actual, actual - upper, 0.0))
            outcome_hits.append(float(lower <= actual <= upper))
        if outcome_scores:
            scores.append(max(outcome_scores))
            hits.append(min(outcome_hits))

    metadata["sample_count"] = len(scores)
    coverage_interval = coverage_confidence_interval(hits)
    metadata["empirical_coverage"] = None if not hits else round(float(np.mean(hits)), 6)
    metadata["coverage_confidence_interval"] = (
        None if coverage_interval is None else [round(coverage_interval[0], 6), round(coverage_interval[1], 6)]
    )
    adjustment = conformal_quantile_adjustment(scores, minimum_matured_samples=minimum)
    if adjustment["status"] != "available":
        metadata["reason"] = adjustment["reason"] or "Matured calibration evidence is unavailable."
        return output

    metadata["adjustment"] = adjustment["adjustment"]
    if coverage_interval is None:
        metadata["reason"] = "Empirical coverage could not be calculated from matured outcomes."
        return output
    acceptable_low = _CONFORMAL_NOMINAL_COVERAGE - tolerance
    acceptable_high = _CONFORMAL_NOMINAL_COVERAGE + tolerance
    poor_calibration = coverage_interval[1] < acceptable_low or coverage_interval[0] > acceptable_high
    empirical = float(metadata["empirical_coverage"])
    # An interval that merely overlaps the tolerance band does not establish
    # calibration: the point estimate must not fall below it. Coverage above the
    # band means conservative (wider than needed) intervals and stays usable.
    within_tolerance = empirical >= acceptable_low
    metadata["poor_calibration"] = poor_calibration
    if poor_calibration:
        metadata["status"] = "poor_calibration"
        metadata["reason"] = "Matured interval coverage is outside the configured tolerance; confidence is reduced."
    elif within_tolerance:
        metadata["status"] = "calibrated"
        metadata["reason"] = (
            "Matured interval coverage is within the configured tolerance."
            if empirical <= acceptable_high
            else "Matured interval coverage exceeds the configured tolerance (conservative intervals) and is not rejected."
        )
    else:
        metadata["status"] = "inconclusive"
        metadata["reason"] = (
            "Matured interval coverage is outside the configured tolerance but the confidence interval "
            "does not reject it; calibration is not established."
        )
    if metadata["status"] != "calibrated":
        output["probability_calibration_reason"] = (
            "Probability evidence is unavailable because interval calibration is "
            + ("poor." if poor_calibration else "not established.")
        )
    else:
        probability_evidence = _matching_probability_evidence(
            output, model_construction, minimum, decision_day, instrument_id=str(instrument_id), horizon_days=int(horizon)
        )
        if probability_evidence is not None:
            output.update(probability_evidence)
            output["probability_calibration_status"] = "available"
            output["probability_calibration_reason"] = None

    conformal_adjustment = float(adjustment["adjustment"])
    output = _widen_distribution_quantiles(output, conformal_adjustment)
    output["conformal_calibration"] = metadata
    return output


def _distribution_model_construction(distribution: Mapping[str, object]) -> list[dict[str, str | None]] | None:
    raw = distribution.get("per_model_distributions")
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)) and raw:
        entries = [item for item in raw if isinstance(item, Mapping)]
        if len(entries) != len(raw):
            return None
    else:
        entries = [distribution]
    construction = []
    for entry in entries:
        model_id = _nonempty_text(entry.get("model_id"))
        if model_id is None:
            return None
        construction.append(
            {
                "model_name": _nonempty_text(entry.get("model_name")),
                "model_id": model_id,
                "model_version": _nonempty_text(entry.get("model_version")),
                "target_id": _nonempty_text(entry.get("target_id")),
            }
        )
    ordered = sorted(construction, key=lambda item: (item["model_id"] or "", item["model_version"] or "", item["target_id"] or ""))
    keys = [tuple(item.values()) for item in ordered]
    return None if not ordered or len(keys) != len(set(keys)) else ordered


def _matching_model_member(row: pd.Series, construction: list[dict[str, str | None]]) -> int | None:
    model_id = _nonempty_text(row.get("model_id"))
    model_name = _nonempty_text(row.get("model_name"))
    model_version = _nonempty_text(row.get("model_version"))
    target_id = _nonempty_text(row.get("target_id"))
    for index, member in enumerate(construction):
        if (
            model_id == member["model_id"]
            and (member["model_name"] is None or (model_name or "").casefold() == member["model_name"].casefold())
            and model_version == member["model_version"]
            and target_id == member["target_id"]
        ):
            return index
    return None


def _matching_probability_evidence(
    distribution: Mapping[str, object],
    construction: list[dict[str, str | None]],
    minimum_samples: int,
    decision_day: pd.Timestamp,
    *,
    instrument_id: str,
    horizon_days: int,
) -> dict[str, float] | None:
    evidence = distribution.get("probability_calibration_evidence")
    if not isinstance(evidence, Mapping) or evidence.get("status") != "calibrated":
        return None
    # Evidence is bound to one instrument and horizon; undeclared or different bindings are never reused.
    evidence_horizon = _finite_number(evidence.get("horizon_days"))
    if (
        _nonempty_text(evidence.get("instrument_id")) != instrument_id
        or evidence_horizon is None
        or not evidence_horizon.is_integer()
        or int(evidence_horizon) != horizon_days
    ):
        return None
    count = _finite_number(evidence.get("sample_count"))
    evidence_time = _decision_cutoff(evidence.get("matured_through"))
    if (
        count is None
        or not count.is_integer()
        or count < minimum_samples
        or evidence.get("model_construction") != construction
        or evidence_time is None
        or not evidence_time.normalize() < decision_day.normalize()
    ):
        return None
    probabilities = evidence.get("probabilities")
    if not isinstance(probabilities, Mapping):
        return None
    output = {field: _finite_number(probabilities.get(field)) for field in ("probability_loss", "probability_beat_cash", "probability_beat_benchmark")}
    if any(value is None or not 0.0 <= value <= 1.0 for value in output.values()):
        return None
    return {field: float(value) for field, value in output.items() if value is not None}


def _nonempty_text(value: object) -> str | None:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        return None
    text = str(value).strip()
    return text or None


def _truthy(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().casefold() in {"true", "1", "yes"}


def _repair_distribution_quantiles(distribution: Mapping[str, object]) -> dict[str, object]:
    """Repair present quantiles with a cumulative maximum in probability order."""

    output = dict(distribution)
    for prefix in ("", "net_"):
        fields = [f"{prefix}q{level:02d}_return" for level in _CONFORMAL_QUANTILES]
        present = [(field, _finite_number(output.get(field))) for field in fields]
        valid = [(field, value) for field, value in present if value is not None]
        if valid:
            repaired = np.maximum.accumulate([value for _, value in valid])
            for (field, _), value in zip(valid, repaired, strict=True):
                output[field] = float(value)
    return output


def _widen_distribution_quantiles(distribution: Mapping[str, object], adjustment: float) -> dict[str, object]:
    output = dict(distribution)
    fields = [f"q{level:02d}_return" for level in _CONFORMAL_QUANTILES]
    for field in fields:
        value = _finite_number(output.get(field))
        if value is not None:
            level = int(field[1:3])
            output[field] = value - adjustment if level < 50 else value + adjustment if level > 50 else value
    for field in [f"net_{name}" for name in fields]:
        value = _finite_number(output.get(field))
        if value is not None:
            level = int(field[5:7])
            output[field] = value - adjustment if level < 50 else value + adjustment if level > 50 else value
    return _repair_distribution_quantiles(output)


def _setting_number(settings: object | None, name: str, *, integer: bool = False) -> int | float | None:
    if isinstance(settings, Mapping):
        value = settings.get(name)
    else:
        value = getattr(settings, name, None)
    number = _finite_number(value)
    if number is None or (integer and not number.is_integer()):
        return None
    return int(number) if integer else number


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    number = float(value)
    return number if isfinite(number) else None


def _decision_cutoff(value: object) -> pd.Timestamp | None:
    if value is None:
        return None
    parsed = pd.to_datetime(value, errors="coerce", utc=True, format="mixed")
    return None if pd.isna(parsed) else pd.Timestamp(parsed)


def _price_is_stale(row: pd.Series) -> bool:
    for column in ("is_stale", "stale"):
        value = row.get(column)
        if value is not None and not pd.isna(value) and str(value).strip().lower() in {"true", "1", "yes"}:
            return True
    for column in ("staleness_status", "freshness_status"):
        value = row.get(column)
        if value is not None and not pd.isna(value) and str(value).strip().casefold() in {"stale", "warning", "block", "unknown"}:
            return True
    return False


def calibration_status() -> str:
    return "Forecast calibration is calculated from matured local forecast artefacts in data/forecasts."


def load_forecast_history(directory: Path = FORECASTS_DIR) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    for path in sorted(directory.glob("*.csv")):
        try:
            frame = pd.read_csv(path)
        except Exception:
            continue
        if frame.empty:
            continue
        # Filesystem write time is conservative for copied legacy files: never infer
        # creation from their origin or run label. A supplied row timestamp takes precedence.
        if "created_at" not in frame:
            frame["created_at"] = pd.Timestamp(path.stat().st_mtime, unit="s", tz="UTC").isoformat()
        frame["source_file"] = str(path)
        frames.append(frame)
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def _origin_session_dates(values: pd.Series) -> pd.Series:
    """Written session date of a forecast origin; a value without an ISO date prefix falls back to its UTC date."""

    written = pd.to_datetime(values.astype(str).str.extract(r"^\s*(\d{4}-\d{2}-\d{2})")[0], errors="coerce")
    fallback = pd.to_datetime(values, errors="coerce", utc=True, format="mixed").dt.tz_convert(None).dt.normalize()
    return written.fillna(fallback)


def evaluate_forecast_calibration(forecasts: pd.DataFrame, prices: pd.DataFrame) -> pd.DataFrame:
    """Evaluate only forecasts whose target date is present in local prices.

    The function deliberately leaves current, not-yet-matured forecasts as pending. It does
    not backfill missing model runs or pretend that TimesFM/Toto were calibrated when only
    current-date forecasts exist.
    """
    if forecasts.empty or prices.empty:
        return pd.DataFrame(columns=CALIBRATION_COLUMNS)
    required_forecasts = {"model_name", "etf_id", "forecast_date", "horizon_days", "expected_return", "status"}
    required_prices = {"etf_id", "date", "adjusted_close"}
    if not required_forecasts.issubset(forecasts.columns) or not required_prices.issubset(prices.columns):
        return pd.DataFrame(columns=CALIBRATION_COLUMNS)

    forecast_frame = forecasts.copy()
    forecast_frame["model_name"] = forecast_frame["model_name"].astype(str).str.lower()
    forecast_frame["instrument_id"] = forecast_frame["etf_id"].astype(str)
    # Keep the session date as written (same convention as the promotion history), not the UTC date.
    forecast_frame["forecast_date"] = _origin_session_dates(forecast_frame["forecast_date"])
    forecast_frame["horizon_days"] = pd.to_numeric(forecast_frame["horizon_days"], errors="coerce")
    forecast_frame["expected_return"] = pd.to_numeric(forecast_frame["expected_return"], errors="coerce")
    forecast_frame["q10_return"] = pd.to_numeric(forecast_frame.get("q10_return"), errors="coerce")
    forecast_frame["q90_return"] = pd.to_numeric(forecast_frame.get("q90_return"), errors="coerce")
    if "model_allowed_in_score" in forecast_frame:
        allowed = forecast_frame["model_allowed_in_score"].astype(str).str.lower().isin({"true", "1", "yes"})
    else:
        allowed = pd.Series(True, index=forecast_frame.index)
    forecast_frame = forecast_frame[
        (forecast_frame["status"].astype(str).str.lower() == "ok")
        & allowed
        & forecast_frame["forecast_date"].notna()
        & forecast_frame["horizon_days"].map(_whole_positive_horizon)
        & forecast_frame["expected_return"].notna()
    ].copy()
    if forecast_frame.empty:
        return pd.DataFrame(columns=CALIBRATION_COLUMNS)

    price_frame = prices.copy()
    price_frame["date"] = pd.to_datetime(
        price_frame["date"], errors="coerce", utc=True, format="mixed"
    ).dt.tz_convert(None).dt.normalize()
    price_frame["adjusted_close"] = pd.to_numeric(price_frame["adjusted_close"], errors="coerce")
    price_frame = price_frame.dropna(subset=["date", "adjusted_close"])
    pivots = {
        str(instrument_id): group.sort_values("date").set_index("date")["adjusted_close"].astype(float)
        for instrument_id, group in price_frame.groupby("etf_id", sort=False)
    }

    rows: list[dict[str, object]] = []
    for (instrument_id, model_name, horizon_days), group in forecast_frame.groupby(
        ["instrument_id", "model_name", "horizon_days"], sort=False
    ):
        series = pivots.get(str(instrument_id))
        if series is None or len(series) < 5:
            rows.append(_pending_row(str(instrument_id), str(model_name), int(horizon_days), len(group), "no_price_history"))
            continue
        matured: list[dict[str, float]] = []
        for _, forecast in group.iterrows():
            if not target_matches_evaluation(forecast.get("target_id"), int(forecast["horizon_days"])):
                continue
            actual = _actual_horizon_return(series, forecast["forecast_date"], int(forecast["horizon_days"]))
            if actual is None:
                continue
            expected = float(forecast["expected_return"])
            q10 = _finite_or_none(forecast.get("q10_return"))
            q90 = _finite_or_none(forecast.get("q90_return"))
            matured.append(
                {
                    "expected": expected,
                    "actual": actual,
                    "absolute_error": abs(expected - actual),
                    "direction_hit": float(np.sign(expected) == np.sign(actual)),
                    "covered": float(q10 is not None and q90 is not None and q10 <= actual <= q90),
                    "has_interval": float(q10 is not None and q90 is not None),
                    "horizon_days": float(forecast["horizon_days"]),
                }
            )
        if not matured:
            rows.append(_pending_row(str(instrument_id), str(model_name), int(horizon_days), len(group), "pending_no_matured_forecasts"))
            continue
        eval_frame = pd.DataFrame(matured)
        # The naive-error scale uses only prices up to the first forecast origin, never later outcomes.
        history = series.loc[series.index <= pd.Timestamp(group["forecast_date"].min())]
        scale = _mase_scale(history, int(round(float(eval_frame["horizon_days"].median()))))
        mase = float(eval_frame["absolute_error"].mean() / scale) if scale is not None and scale > 0 else None
        directional = float(eval_frame["direction_hit"].mean())
        interval_rows = eval_frame[eval_frame["has_interval"] > 0]
        coverage = float(interval_rows["covered"].mean()) if not interval_rows.empty else None
        # Coverage is measured on interval-bearing rows only; it may support a grade of the whole
        # matured sample only when both denominators are the same rows.
        grade_coverage = coverage if len(interval_rows) == len(eval_frame) else None
        score, status, label = _calibration_score_and_label(len(eval_frame), mase, directional, grade_coverage)
        rows.append(
            {
                "instrument_id": str(instrument_id),
                "model_name": str(model_name),
                "horizon_days": int(horizon_days),
                "evaluated_forecasts": int(len(group)),
                "matured_forecasts": int(len(eval_frame)),
                "oos_mase": None if mase is None else round(mase, 4),
                "oos_directional_accuracy": round(directional, 4),
                "q10_q90_coverage": None if coverage is None else round(coverage, 4),
                "grade_coverage": None if grade_coverage is None else round(grade_coverage, 4),
                "calibration_score_10": score,
                "calibration_status": status,
                "calibration_label": label,
            }
        )
    return pd.DataFrame(rows, columns=CALIBRATION_COLUMNS)


def write_forecast_calibration(frame: pd.DataFrame, directory: Path = DERIVED_DIR) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    output = frame.copy() if not frame.empty else pd.DataFrame(columns=CALIBRATION_COLUMNS)
    parquet_path = directory / "model_calibration.parquet"
    csv_path = directory / "model_calibration.csv"
    output.to_parquet(parquet_path, index=False)
    output.to_csv(csv_path, index=False)
    return parquet_path, csv_path


def calibration_lookup(frame: pd.DataFrame) -> dict[str, dict[str, object]]:
    if frame.empty:
        return {}
    output: dict[str, dict[str, object]] = {}
    for instrument_id, group in frame.groupby("instrument_id", sort=False):
        scored = pd.to_numeric(group.get("calibration_score_10"), errors="coerce").dropna()
        statuses = sorted({str(value) for value in group.get("calibration_status", pd.Series(dtype=str)).dropna().unique()})
        matured = int(pd.to_numeric(group.get("matured_forecasts"), errors="coerce").fillna(0).sum())
        if not scored.empty:
            score = round(float(scored.mean()), 1)
            label = _overall_label(score, matured, statuses)
        elif matured <= 0:
            score = None
            label = "Calibration pending: no matured local forecast rows"
        else:
            score = None
            label = "Calibration limited: forecast rows exist but metrics are incomplete"
        output[str(instrument_id)] = {
            "score": score,
            "label": label,
            "matured_forecasts": matured,
            "statuses": ", ".join(statuses) if statuses else "unknown",
        }
    return output


def _actual_horizon_return(series: pd.Series, forecast_date: pd.Timestamp, horizon_days: int) -> float | None:
    clean = series.dropna().sort_index()
    if horizon_days <= 0 or clean.empty:
        return None
    start_pos = clean.index.searchsorted(pd.Timestamp(forecast_date), side="right") - 1
    if start_pos < 0:
        return None
    target_pos = start_pos + horizon_days
    if target_pos >= len(clean):
        return None
    start_price = float(clean.iloc[start_pos])
    target_price = float(clean.iloc[target_pos])
    if start_price <= 0 or target_price <= 0:
        return None
    # Forecasts are log returns (see models.base): keep the outcome in log units.
    return log_price_ratio(target_price, start_price)


def _whole_positive_horizon(value: object) -> bool:
    """A horizon is a whole, finite, positive count of sessions; 5.7 is never truncated to 5."""

    number = _finite_number(value)
    return number is not None and number > 0 and number == int(number)


def realised_horizon_return(series: pd.Series, forecast_date: pd.Timestamp, horizon_days: int) -> float | None:
    """Public view of the matured log return used by calibration; None until the target session exists."""

    return _actual_horizon_return(series, forecast_date, horizon_days)


def calibration_grade(matured: int, mase: float | None, directional: float, coverage: float | None = None) -> str:
    """Good requires observed q10-q90 coverage within 0.10 of the nominal 0.80."""

    return _calibration_score_and_label(matured, mase, directional, coverage)[1]


def _mase_scale(series: pd.Series, horizon_days: int) -> float | None:
    clean = series.dropna().sort_index().astype(float)
    log_prices = np.log(clean.where(clean > 0))
    returns = log_prices.diff(max(1, int(horizon_days))).replace([np.inf, -np.inf], np.nan).dropna().abs()
    if returns.empty:
        returns = log_prices.diff().replace([np.inf, -np.inf], np.nan).dropna().abs()
    if returns.empty:
        return None
    return max(float(returns.mean()), 1e-9)


def _pending_row(
    instrument_id: str, model_name: str, horizon_days: int, evaluated: int, status: str
) -> dict[str, object]:
    return {
        "instrument_id": instrument_id,
        "model_name": model_name,
        "horizon_days": int(horizon_days),
        "evaluated_forecasts": int(evaluated),
        "matured_forecasts": 0,
        "oos_mase": None,
        "oos_directional_accuracy": None,
        "q10_q90_coverage": None,
        "grade_coverage": None,
        "calibration_score_10": None,
        "calibration_status": status,
        "calibration_label": "Calibration pending: wait until forecast horizons mature against later yfinance prices.",
    }


def _calibration_score_and_label(n: int, mase: float | None, directional: float, coverage: float | None = None) -> tuple[float, str, str]:
    if n < 3:
        return 4.0, "limited", f"Limited calibration: only {n} matured forecast rows."
    # An 80% central band must achieve 70%-90% empirical coverage to be good.
    coverage_passes = coverage is not None and isfinite(coverage) and 0.70 <= coverage <= 0.90
    if mase is not None and mase <= 1.0 and directional >= 0.55 and coverage_passes:
        return 8.0, "good", "Good calibration: useful point forecasts and q10-q90 coverage within 0.10 of 0.80."
    if mase is not None and mase <= 1.5 and directional >= 0.50:
        return 6.0, "mixed", "Mixed calibration: useful but not yet strong enough for high authority."
    return 3.5, "weak", "Weak calibration: forecast error or direction accuracy is not good enough."


def _overall_label(score: float, matured: int, statuses: list[str]) -> str:
    status_text = ", ".join(statuses) if statuses else "unknown"
    if score >= 7.0:
        return f"Calibrated evidence: {matured} matured rows, status {status_text}"
    if score >= 5.0:
        return f"Partly calibrated: {matured} matured rows, status {status_text}"
    return f"Low calibration trust: {matured} matured rows, status {status_text}"


def _finite_or_none(value: object) -> float | None:
    try:
        number = float(value)
    except Exception:
        return None
    return number if np.isfinite(number) else None


# --- Forecast honesty: target registry, return space, probability admission, per-horizon scores ---

LOG_RETURN_SPACE = "log"
SIMPLE_RETURN_SPACE = "simple"
MIN_EFFECTIVE_DATES = 5
"""Default minimum number of distinct forecast dates before per-horizon scores are reported as ok
(the promotion settings' ``minimum_forecast_origins`` default)."""


class TargetMismatchError(ValueError):
    """A model that predicts one target was evaluated or combined on another."""


@dataclass(frozen=True)
class ForecastTarget:
    """What a forecast predicts; evaluation must use the same target."""

    target_id: str
    return_space: str
    horizon_days: int
    calendar: str
    currency: str
    dividend_treatment: str
    fx_treatment: str
    input_cutoff: str
    benchmark_id: str | None
    cost_policy: str


def adjusted_log_return_target(
    horizon_days: int,
    *,
    currency: str = "listing",
    calendar: str = "instrument_sessions",
    benchmark_id: str | None = None,
) -> ForecastTarget:
    """Registered horizon target: adjusted-close log return, dividends in the adjusted price, FX once.

    The id names every field this factory can vary (currency, calendar, benchmark); only the default
    specification is in ``TARGET_REGISTRY``."""

    if isinstance(horizon_days, bool) or not isinstance(horizon_days, int) or horizon_days <= 0:
        raise ValueError("horizon_days must be a positive integer")
    base = f"adj_close_log_return_{horizon_days}d"
    default = currency == "listing" and calendar == "instrument_sessions" and benchmark_id is None
    return ForecastTarget(
        target_id=base if default else f"{base}[{currency}|{calendar}|{benchmark_id or 'none'}]",
        return_space=LOG_RETURN_SPACE,
        horizon_days=horizon_days,
        calendar=calendar,
        currency=currency,
        dividend_treatment="reinvested_in_adjusted_close",
        fx_treatment="listing_currency_no_conversion" if currency == "listing" else "converted_once_at_horizon_end",
        input_cutoff="forecast_date_close",
        benchmark_id=benchmark_id,
        cost_policy="gross_of_costs",
    )


TARGET_REGISTRY: dict[str, ForecastTarget] = {
    target.target_id: target
    for target in (adjusted_log_return_target(horizon) for horizon in (5, 20, 60, 120, 180, 504, 1260))
}


def require_same_target(forecast_target_id: object, evaluation_target_id: object) -> ForecastTarget:
    """Return the registered target both sides name, or raise :class:`TargetMismatchError`."""

    forecast_id = _nonempty_text(forecast_target_id)
    evaluation_id = _nonempty_text(evaluation_target_id)
    if forecast_id is None or evaluation_id is None:
        raise TargetMismatchError("Both the forecast and the evaluation must name a target_id.")
    if forecast_id != evaluation_id:
        raise TargetMismatchError(f"Forecast target {forecast_id!r} cannot be evaluated on target {evaluation_id!r}.")
    target = TARGET_REGISTRY.get(forecast_id)
    if target is None:
        raise TargetMismatchError(f"Target {forecast_id!r} is not in the target registry.")
    return target


def target_matches_evaluation(target_id: object, horizon_days: int) -> bool:
    """Registered targets must be the log-return target of the evaluated horizon (the realised outcome
    is the adjusted-close log return); missing or unregistered identities fail closed."""

    identity = _nonempty_text(target_id)
    target = TARGET_REGISTRY.get(identity) if identity is not None else None
    if target is None:
        return False
    return target.return_space == LOG_RETURN_SPACE and target.horizon_days == horizon_days


def log_to_simple_return(log_return: object) -> float | None:
    """``exp(y) - 1``; ``None`` for a non-finite input. Every percentage display and arithmetic comparison
    of a model's log return goes through this one conversion."""

    value = _finite_number(log_return)
    return None if value is None or value > 700 else float(expm1(value))


def simple_to_log_return(simple_return: object) -> float | None:
    """``log(1 + r)``; ``None`` unless ``r`` is finite and above -100%."""

    value = _finite_number(simple_return)
    return None if value is None or value <= -1.0 else float(log1p(value))


def format_log_return_percent(log_return: object, digits: int = 2) -> str:
    """Display a log return as the simple-return percentage (0.10 -> ``"10.52%"``)."""

    simple = log_to_simple_return(log_return)
    return "unavailable" if simple is None else f"{simple * 100:.{digits}f}%"


PROBABILITY_CALIBRATED = "calibrated"
PROBABILITY_UNAVAILABLE = "unavailable"
MIN_PROBABILITY_FOLDS = 3
MAX_RELIABILITY_GAP = 0.10


def probability_admission(
    frame: pd.DataFrame,
    *,
    folds: int = MIN_PROBABILITY_FOLDS,
    minimum_dates_per_fold: int = MIN_EFFECTIVE_DATES,
) -> dict[str, object]:
    """Admit a probability for display only after out-of-sample chronological calibration.

    ``frame`` needs ``forecast_date``, ``target_date``, ``probability`` (P(up)) and ``outcome`` (0/1)
    of matured forecasts. Dates are split into ``folds`` contiguous chronological folds. Every fold after the
    first must beat the base rate known before it (the frequency of earlier folds; the first fold is
    only a warm-up) on Brier score, and every fold's reliability gap (weighted mean absolute bin gap)
    must stay within ``MAX_RELIABILITY_GAP``. Anything else is ``unavailable`` with the reason.

    The admission estimand is row-weighted (``weighting`` is ``"rows"``): the fold Brier score, the base-rate
    score and the reliability gap are means over forecast rows. Each fold detail also reports the
    date-balanced Brier scores (means of the per-date means) for information; they do not enter the rule.
    """

    def unavailable(reason: str, details: list[dict[str, object]] | None = None) -> dict[str, object]:
        return {"status": PROBABILITY_UNAVAILABLE, "reason": reason, "folds": details or [], "weighting": "rows"}

    if not {"forecast_date", "target_date", "probability", "outcome"}.issubset(frame.columns):
        return unavailable("forecast_date, target_date, probability and outcome columns are required")
    data = frame[["forecast_date", "target_date", "probability", "outcome"]].copy()
    data["forecast_date"] = pd.to_datetime(data["forecast_date"], errors="coerce", utc=True).dt.normalize()
    data["target_date"] = pd.to_datetime(data["target_date"], errors="coerce", utc=True).dt.normalize()
    data["probability"] = pd.to_numeric(data["probability"], errors="coerce")
    data["outcome"] = pd.to_numeric(data["outcome"], errors="coerce")
    data = data.dropna(subset=["forecast_date", "target_date", "probability", "outcome"])
    data = data[
        data["target_date"].ge(data["forecast_date"])
        & data["probability"].between(0, 1)
        & data["outcome"].isin([0, 1])
    ].sort_values("forecast_date")
    dates = sorted(data["forecast_date"].unique())
    if folds < 2 or len(dates) < folds * minimum_dates_per_fold:
        return unavailable(f"at least {folds * minimum_dates_per_fold} distinct forecast dates are required")
    details: list[dict[str, object]] = []
    for index, fold_dates in enumerate(np.array_split(np.arange(len(dates)), folds)):
        first, last = dates[int(fold_dates[0])], dates[int(fold_dates[-1])]
        fold = data[(data["forecast_date"] >= first) & (data["forecast_date"] <= last)]
        prior = data[(data["forecast_date"] < first) & data["target_date"].lt(first)]
        brier = float(((fold["probability"] - fold["outcome"]) ** 2).mean())
        clipped = fold["probability"].clip(1e-6, 1 - 1e-6)
        log_loss = float(-(fold["outcome"] * np.log(clipped) + (1 - fold["outcome"]) * np.log(1 - clipped)).mean())
        bins = np.minimum((fold["probability"] * 5).astype(int), 4)
        gap_sum = sum(
            abs(float(group["probability"].mean()) - float(group["outcome"].mean())) * len(group)
            for _, group in fold.groupby(bins)
        )
        base_rate = float(prior["outcome"].mean()) if not prior.empty else None
        details.append({
            "fold": index,
            "forecasts": int(len(fold)),
            "prior_matured_forecasts": int(len(prior)),
            "effective_dates": int(len(fold_dates)),
            "brier": brier,
            "base_rate_brier": None if base_rate is None else float(((base_rate - fold["outcome"]) ** 2).mean()),
            "date_balanced_brier": float(
                ((fold["probability"] - fold["outcome"]) ** 2).groupby(fold["forecast_date"]).mean().mean()
            ),
            "date_balanced_base_rate_brier": None if base_rate is None else float(
                ((base_rate - fold["outcome"]) ** 2).groupby(fold["forecast_date"]).mean().mean()
            ),
            "log_loss": log_loss,
            "reliability_gap": float(gap_sum / len(fold)),
        })
        if index > 0 and prior.empty:
            return unavailable(f"fold {index} has no prior matured outcomes", details)
    for detail in details:
        base_brier = detail["base_rate_brier"]
        if base_brier is not None and not float(detail["brier"]) < float(base_brier):
            return unavailable(f"fold {detail['fold']} Brier does not beat the earlier-fold base rate", details)
        if float(detail["reliability_gap"]) > MAX_RELIABILITY_GAP:
            return unavailable(f"fold {detail['fold']} reliability gap exceeds {MAX_RELIABILITY_GAP}", details)
    return {"status": PROBABILITY_CALIBRATED, "reason": None, "folds": details, "weighting": "rows"}


def user_facing_probability(value: object, admission: Mapping[str, object] | None) -> float | None:
    """The probability to show: only an admitted (calibrated) one; heuristics and unadmitted values are ``None``."""

    if not isinstance(admission, Mapping) or admission.get("status") != PROBABILITY_CALIBRATED:
        return None
    probability = _finite_number(value)
    return probability if probability is not None and 0.0 <= probability <= 1.0 else None


def format_heuristic_probability(value: object) -> str:
    """Label for a logistic score: always marked heuristic, never presented as a probability."""

    score = _finite_number(value)
    return "unavailable" if score is None or not 0.0 <= score <= 1.0 else f"heuristic score {score * 100:.0f}% (uncalibrated)"


_CRPS_GRID = (np.arange(2000) + 0.5) / 2000


def _quantile_crps(actual: np.ndarray, rows: pd.DataFrame, levels: list[tuple[float, str]]) -> np.ndarray:
    """CRPS = 2 * integral of the pinball loss over probability, on a fine midpoint grid; exact for a uniform."""

    taus = np.array([level for level, _ in levels], dtype=float)
    values = rows.reindex(columns=[field for _, field in levels]).apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
    result = np.full(len(actual), np.nan)
    for position, (outcome, row) in enumerate(zip(actual, values)):
        keep = np.isfinite(row)
        tau, quantile = taus[keep], row[keep]
        if len(tau) < 2:
            continue
        curve = np.interp(_CRPS_GRID, tau, quantile)
        low, high = _CRPS_GRID < tau[0], _CRPS_GRID > tau[-1]
        curve[low] = quantile[0] + (_CRPS_GRID[low] - tau[0]) * (quantile[1] - quantile[0]) / (tau[1] - tau[0])
        curve[high] = quantile[-1] + (_CRPS_GRID[high] - tau[-1]) * (quantile[-1] - quantile[-2]) / (tau[-1] - tau[-2])
        result[position] = 2.0 * float(np.mean(_pinball(np.full(len(curve), outcome), curve, _CRPS_GRID)))
    return result


def _pinball(actual: np.ndarray, predicted: np.ndarray, level: float) -> np.ndarray:
    error = actual - predicted
    return np.maximum(level * error, (level - 1.0) * error)


def _independent_date_count(origins: pd.Series, targets: pd.Series) -> int:
    """Longest chain of origin dates whose label windows do not overlap (each origin is at or after the previous target)."""

    spans = pd.DataFrame({"origin": origins, "target": targets}).dropna().groupby("origin")["target"].max().sort_index()
    count, last = 0, None
    for origin, target in spans.items():
        if last is None or origin >= last:
            count, last = count + 1, target
    return count


def _date_balanced_mean(
    values: pd.Series, dates: pd.Series, independent_dates: int | None
) -> tuple[float | None, float | None]:
    valid = values.notna() & np.isfinite(values)
    if not valid.any():
        return None, None
    per_date = values[valid].groupby(dates[valid]).mean()
    count = min(len(per_date), independent_dates or 0)
    spread = float(per_date.std(ddof=1) / sqrt(count)) if len(per_date) >= 2 and count >= 2 else None
    return float(per_date.mean()), spread


def horizon_calibration_scores(frame: pd.DataFrame, *, minimum_dates: int = MIN_EFFECTIVE_DATES) -> pd.DataFrame:
    """Per-horizon pinball, CRPS (of the quantile function interpolated linearly between the available,
    unevenly spaced levels 5/10/25/50/75/90/95 and extended linearly to 0 and 1), Brier, coverage and
    sharpness of matured forecasts, with date-clustered standard errors.

    ``frame`` needs ``forecast_date``, ``horizon_days``, ``actual`` (realised log return) and the
    ``qNN_return`` columns (a missing level is skipped); ``probability`` is optional (P(actual > 0),
    scored with Brier); ``target_date`` is optional. Forecasts of one origin date share the market
    move, so each score is the date-balanced mean (the mean of the per-date means) and ``status`` is
    ``ok`` only with at least ``minimum_dates`` dates ("100 forecasts from 5 origins" is 5 effective
    dates). Its standard error is the spread of the per-date means over the square root of
    ``independent_dates``, the longest chain of origin dates whose label windows (origin to
    ``target_date``) do not overlap; without ``target_date`` it is ``None`` (no date is guessed from the
    horizon). The ``status`` rule counts ``effective_dates``, not ``independent_dates``.
    """

    columns = [
        "horizon_days", "forecasts", "invalid_quantile_rows", "effective_dates", "independent_dates", "pinball", "pinball_se", "crps", "brier", "brier_se",
        "coverage_80", "coverage_se", "sharpness_80", "status",
    ]
    if not {"forecast_date", "horizon_days", "actual"}.issubset(frame.columns):
        return pd.DataFrame(columns=columns)
    data = frame.copy()
    data["forecast_date"] = pd.to_datetime(data["forecast_date"], errors="coerce", utc=True).dt.normalize()
    if "target_date" in data:
        data["target_date"] = pd.to_datetime(data["target_date"], errors="coerce", utc=True).dt.normalize()
    data["horizon_days"] = pd.to_numeric(data["horizon_days"], errors="coerce")
    data["actual"] = pd.to_numeric(data["actual"], errors="coerce")
    data = data.dropna(subset=["forecast_date", "horizon_days", "actual"])
    data = data.loc[data["horizon_days"].map(_whole_positive_horizon)].copy()
    if data.empty:
        return pd.DataFrame(columns=columns)
    levels = [(level / 100.0, field) for level, field in zip(QUANTILE_LEVELS, QUANTILE_FIELDS) if field in data]
    rows: list[dict[str, object]] = []
    for horizon, group in data.groupby("horizon_days", sort=True):
        required = ["actual", "q10_return", "q50_return", "q90_return"]
        complete = group.reindex(columns=required).apply(pd.to_numeric, errors="coerce")
        valid = np.isfinite(complete).all(axis=1)
        valid &= complete["q10_return"].le(complete["q50_return"]) & complete["q50_return"].le(complete["q90_return"])
        present = group.reindex(columns=[field for _, field in levels]).apply(pd.to_numeric, errors="coerce")
        ordered = present.apply(lambda row: bool(np.all(np.diff(row.dropna().to_numpy(float)) >= 0)), axis=1)
        complete_rows = valid.copy()
        valid &= ordered
        effective_dates = int(group.loc[valid, "forecast_date"].nunique())
        valid_group = group.loc[valid]
        independent = (
            _independent_date_count(valid_group["forecast_date"], valid_group["target_date"])
            if "target_date" in valid_group
            else None
        )
        actual = complete.loc[valid, "actual"].to_numpy(dtype=float)
        losses = []
        for level, field in levels:
            predicted = pd.to_numeric(valid_group[field], errors="coerce").to_numpy(dtype=float)
            losses.append(pd.Series(_pinball(actual, predicted, level), index=valid_group.index))
        pinball_series = pd.concat(losses, axis=1).mean(axis=1, skipna=True) if losses else pd.Series(dtype=float)
        pinball, pinball_se = _date_balanced_mean(pinball_series, valid_group["forecast_date"], independent)
        crps_series = pd.Series(_quantile_crps(actual, valid_group, levels), index=valid_group.index)
        crps, _ = _date_balanced_mean(crps_series, valid_group["forecast_date"], independent)
        low = complete.loc[valid, "q10_return"]
        high = complete.loc[valid, "q90_return"]
        covered = ((complete.loc[valid, "actual"] >= low) & (complete.loc[valid, "actual"] <= high)).astype(float)
        coverage, coverage_se = _date_balanced_mean(covered, valid_group["forecast_date"], independent)
        sharpness, _ = _date_balanced_mean(high - low, valid_group["forecast_date"], independent)
        brier = brier_se = None
        if "probability" in group:
            probability = pd.to_numeric(valid_group["probability"], errors="coerce")
            probability_valid = probability.between(0, 1)
            if probability_valid.any():
                probability = probability.loc[probability_valid]
                outcome = (complete.loc[probability.index, "actual"] > 0).astype(float)
                brier, brier_se = _date_balanced_mean(
                    (probability - outcome) ** 2, valid_group.loc[probability.index, "forecast_date"], independent
                )
        rows.append({
            "horizon_days": int(horizon),
            "forecasts": int(valid.sum()),
            "invalid_quantile_rows": int((complete_rows & ~ordered).sum()),
            "effective_dates": effective_dates,
            "independent_dates": independent,
            "pinball": pinball,
            "pinball_se": pinball_se,
            "crps": crps,
            "brier": brier,
            "brier_se": brier_se,
            "coverage_80": coverage,
            "coverage_se": coverage_se,
            "sharpness_80": sharpness,
            "status": ("ok" if effective_dates >= minimum_dates and all(_finite_number(value) is not None for value in (pinball, coverage, sharpness)) else "insufficient_effective_dates"),
        })
    return pd.DataFrame(rows, columns=columns)
