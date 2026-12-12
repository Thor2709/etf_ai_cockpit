"""Point-in-time replay, rank validation, promotion and cutover rules.

The replay consumes dated universe membership and evidence supplied by the
caller.  Membership uses half-open ``[valid_from, valid_to)`` intervals and a
complete snapshot marker; there is deliberately no fallback to today's
universe.  Under reconstructed PIT (OD-1 b) a day may instead carry rows whose
``membership_basis`` is ``LICENSED_INTERVALS``: the licensed intervals known by
its cutoff, labelled and never marked complete.  Daily close prices are usable at a decision time only when their
explicit ``known_at`` is no later than that cutoff.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Collection, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
from statistics import fmean
import threading
from typing import Any

import etf_kernels
import numpy as np
import pandas as pd
import yaml

from etf_cockpit.core.paths import CONFIG_DIR
from etf_cockpit.data.provenance import sha256_dataframe

from etf_cockpit.features.forecast_lab import build_walk_forward_splits
from etf_cockpit.models.monitoring import (
    DatedReturn,
    DatedValue,
    assess_drift,
    compare_net_performance,
)
from etf_cockpit.portfolio.costs import COST_MODEL_ID
from etf_cockpit.portfolio.factor_risk import build_factor_risk_report
from etf_cockpit.validation.inference import mean_inference


_DEFAULT_POLICY_PATH = CONFIG_DIR / "decision_cutover_v1.yaml"
_COST_BASES = ("turnover", "per_decision")
_MAX_SESSION_SHIFT_DAYS = 4  # a holiday (with its weekend) without an own close: the nearest own close inside the window
_DEFAULT_DOMAIN_PATH = CONFIG_DIR / "decision_domains_v1.yaml"
_DEFAULT_OPPORTUNITY_PATH = CONFIG_DIR / "decision_opportunity_v1.yaml"
_FEATURE_COLUMNS = {
    "quality": "quality_score",
    "value": "value_score",
    "momentum": "momentum_score",
    "growth": "growth_score",
    "risk": "risk_score",
}
_REPLAY_RANKERS = {"QV", "QVM", "v3"}
_SEALED_HOLDOUT = {"status": "sealed", "reason": "holdout_not_released"}
_CUTOVER_CONSUMERS = {"screener", "score_history", "instrument_detail"}
_MEMBERSHIP_COLUMNS = {
    "instrument_id",
    "valid_from",
    "valid_to",
    "known_at",
    "snapshot_date",
    "snapshot_complete",
}
LICENSED_INTERVALS = "licensed_intervals"  # membership_basis of a day read from licensed intervals (OD-1 b)
_EVIDENCE_COLUMNS = {
    "instrument_id",
    "effective_at",
    "known_at",
    "quality_score",
    "value_score",
    "momentum_score",
    "v3_score",
}


@dataclass(frozen=True)
class RankerSpec:
    """Frozen deterministic formula used to turn cutoff evidence into a rank."""

    version: str
    weights: Mapping[str, float] = field(default_factory=dict)
    score_column: str | None = None
    eligibility_column: str | None = None  # a member whose value here is not true is not in this ranker's cross-section


@dataclass(frozen=True)
class RankValidationPolicy:
    """Typed rank replay and promotion settings loaded from the v1 YAML."""

    version: str
    checksum: str
    holding_period_sessions: int
    execution_delay_sessions: int
    minimum_universe_support: int
    top_n: int
    bottom_n: int
    minimum_decision_dates: int
    subperiod_count: int
    minimum_group_support: int
    significance_t: float
    minimum_stable_subperiods: int
    drift_minimum_observations: int
    drift_alert_threshold: float
    rankers: Mapping[str, RankerSpec]
    # "turnover": the top/bottom-N net return pays half the round trip per side on the weight traded against the
    # previous decision's names; "per_decision": every decision pays the full round trip on every name
    cost_basis: str


@dataclass(frozen=True)
class RankReplayReport:
    """Frozen ranks followed by forward outcomes and their source coverage."""

    rows: pd.DataFrame
    status: str
    insufficient_decision_times: tuple[str, ...]
    config_hashes: Mapping[str, str]
    config_versions: Mapping[str, str]
    pit_availability: Mapping[str, object]
    reason: str | None = None
    execution_allowed: bool = False


@dataclass(frozen=True)
class RankValidationReport:
    """Separate walk-forward development results from a frozen holdout."""

    validation_id: str
    status: str
    development: Mapping[str, Mapping[str, object]]
    holdout: Mapping[str, Mapping[str, object]]
    holdout_decision_times: tuple[str, ...]
    walk_forward_splits: pd.DataFrame
    pit_availability: Mapping[str, object]
    replay_config_hashes: Mapping[str, str]
    reason: str | None = None
    execution_allowed: bool = False
    holdout_release: tuple[str, ...] = ()  # rankers whose holdout metrics are computed; the others are sealed (IT-046)
    replay_rows_sha256: str = ""  # digest of all replay rows; the validation_id depends on it (REAUDIT-036)


@dataclass(frozen=True)
class RankCutover:
    """Resolved consumer rank; the v3 rank remains available for replay."""

    enabled: bool
    active: bool
    ranker: str
    v3_comparator: str
    promotion_record: Mapping[str, object] | None
    reason: str
    execution_allowed: bool = False


def load_rank_validation_policy(
    path: str | Path = _DEFAULT_POLICY_PATH,
) -> RankValidationPolicy:
    """Load the documented conservative defaults; a missing policy fails closed.

    The default 21-session holding window, 20-member cross-section, Top/Bottom
    five portfolios, 12 decision observations, three chronological
    subperiods, all-subperiod stability, and ``t >= 3`` haircut are explicit
    v1 research choices.  QV and QVM formulas match the DA-004 frozen baselines;
    the balanced challenger is a fixed 40/40/20 Q/V/M weighting.  Monitoring
    defaults match Forecast Lab's four-observation, one-standardized-shift
    rule.  These settings are versioned and hashed with each replay.
    """

    return _rank_validation_policy_for_content(Path(path).read_bytes())


@lru_cache(maxsize=8)
def _rank_validation_policy_for_content(content: bytes) -> RankValidationPolicy:
    """Parse once per distinct file content (frozen result; exceptions are never cached)."""

    parsed = yaml.safe_load(content.decode("utf-8"))
    if not isinstance(parsed, Mapping) or parsed.get("schema_version") != 1:
        raise ValueError("rank validation policy requires schema_version 1")
    version = str(parsed.get("version", "")).strip()
    replay = parsed.get("replay")
    validation = parsed.get("validation")
    monitoring = parsed.get("monitoring")
    raw_rankers = parsed.get("rankers")
    if not version or not all(isinstance(item, Mapping) for item in (replay, validation, monitoring, raw_rankers)):
        raise ValueError("rank validation policy requires versioned replay, validation, monitoring and ranker mappings")

    rankers: dict[str, RankerSpec] = {}
    for name, raw in raw_rankers.items():
        if not isinstance(name, str) or not isinstance(raw, Mapping):
            raise ValueError("ranker specifications must be named mappings")
        ranker_version = str(raw.get("version", "")).strip()
        if not ranker_version:
            raise ValueError(f"ranker {name} requires a frozen version")
        score_column = raw.get("score_column")
        if score_column is not None:
            score_column = str(score_column).strip()
            if not score_column:
                raise ValueError(f"ranker {name} score_column cannot be empty")
            weights: dict[str, float] = {}
        else:
            raw_weights = raw.get("weights")
            if not isinstance(raw_weights, Mapping) or not raw_weights:
                raise ValueError(f"ranker {name} requires frozen weights")
            weights = {}
            for feature, value in raw_weights.items():
                if feature not in _FEATURE_COLUMNS or not _finite(value) or float(value) < 0:
                    raise ValueError(f"ranker {name} has an invalid feature weight")
                weights[str(feature)] = float(value)
            if not math.isclose(math.fsum(weights.values()), 1.0, abs_tol=1e-9):
                raise ValueError(f"ranker {name} weights must sum to one")
        rankers[name] = RankerSpec(ranker_version, weights, score_column)
    if not _REPLAY_RANKERS.issubset(rankers) or not any(name not in _REPLAY_RANKERS for name in rankers):
        raise ValueError("policy requires QV, QVM, v3 and at least one challenger ranker")
    if rankers["QV"].weights != {"quality": 0.5, "value": 0.5}:
        raise ValueError("QV must retain its frozen equal-weight quality/value definition")
    if rankers["QVM"].weights != {"quality": 1 / 3, "value": 1 / 3, "momentum": 1 / 3}:
        raise ValueError("QVM must retain its frozen equal-weight quality/value/momentum definition")
    if rankers["v3"].score_column != "v3_score":
        raise ValueError("v3 must remain the named score-engine-v3 replay comparator")

    subperiod_count = _positive_int(validation.get("subperiod_count"))
    minimum_stable_subperiods = _positive_int(validation.get("minimum_stable_subperiods"))
    if minimum_stable_subperiods > subperiod_count:
        raise ValueError("minimum stable subperiods cannot exceed the configured subperiod count")
    checksum = hashlib.sha256(_normalise_lf(content)).hexdigest()
    return RankValidationPolicy(
        version=version,
        checksum=checksum,
        holding_period_sessions=_positive_int(replay.get("holding_period_sessions")),
        execution_delay_sessions=_positive_int(replay.get("execution_delay_sessions")),
        minimum_universe_support=_positive_int(replay.get("minimum_universe_support")),
        top_n=_positive_int(validation.get("top_n")),
        bottom_n=_positive_int(validation.get("bottom_n")),
        minimum_decision_dates=_positive_int(validation.get("minimum_decision_dates")),
        subperiod_count=subperiod_count,
        minimum_group_support=_positive_int(validation.get("minimum_group_support")),
        significance_t=_positive_number(validation.get("significance_t")),
        minimum_stable_subperiods=minimum_stable_subperiods,
        drift_minimum_observations=_positive_int(monitoring.get("minimum_observations")),
        drift_alert_threshold=_positive_number(monitoring.get("alert_threshold")),
        rankers=rankers,
        cost_basis=_cost_basis(validation.get("cost_basis", "turnover")),
    )


def _cost_basis(value: object) -> str:
    if value not in _COST_BASES:
        raise ValueError(f"validation.cost_basis must be one of {_COST_BASES}")
    return str(value)


@dataclass(frozen=True)
class _FactorPrices:
    dates: pd.DatetimeIndex
    days: np.ndarray
    ids: np.ndarray
    known: np.ndarray
    close: np.ndarray
    names: pd.Index

    def log_returns(self, cutoff: pd.Timestamp, instrument_ids: set[str], window: int) -> pd.DataFrame:
        """``factor_risk._return_matrix`` of the rows known and dated by ``cutoff`` for ``instrument_ids``."""
        keep = np.array([str(name) in instrument_ids for name in self.names], dtype=bool)
        rows, ratios = etf_kernels.trailing_price_ratios(
            self.dates.asi8, self.days, self.ids, self.known, self.close, keep,
            cutoff.date().toordinal(), cutoff.value, len(self.ids), window,
        )
        frame = pd.DataFrame(
            ratios,
            index=pd.DatetimeIndex(self.dates.take(rows), name="date"),
            columns=pd.Index(self.names[keep], name="etf_id"),
        )
        return np.log(frame).dropna(axis=1, how="all")


PriceMultiplier = Callable[[object, date, pd.Timestamp], float | None]


class ReplayInputs:
    """Membership, price and cost frames shared by the replays and factor fits of one report (its window threads too).

    Each part is parsed on first use and then kept, with the forward return of each (instrument, cut-off, target
    session) once computed.  The frames are read only and must not change while the object is in use.
    Only with ``licensed_intervals`` (set by reconstructed PIT callers) may a day's rows labelled
    ``LICENSED_INTERVALS`` stand in for a complete snapshot; otherwise the label is ignored.
    """

    def __init__(
        self, memberships: pd.DataFrame, prices: pd.DataFrame, costs: pd.DataFrame, *,
        licensed_intervals: bool = False, price_multiplier: PriceMultiplier | None = None,
    ) -> None:
        self.memberships, self.prices, self.costs = memberships, prices, costs
        self.licensed_intervals = licensed_intervals
        self.price_multiplier = price_multiplier
        self._snapshots: tuple[pd.DataFrame, dict[object, np.ndarray]] | None = None
        self._price_stamps: tuple[pd.Series, pd.Series] | None = None
        self._sessions: list[date] | None = None
        self._positions: dict[object, np.ndarray] | None = None
        self._forward: dict[tuple[str, str, date | None, date | None], tuple[float | None, str]] = {}
        self._factor_prices: _FactorPrices | None = None
        self._lock = threading.RLock()  # window threads share the object: each part is parsed once

    def membership_snapshots(self) -> tuple[pd.DataFrame, dict[object, np.ndarray]]:
        """Parsed membership copy and its row positions per snapshot date."""
        with self._lock:
            if self._snapshots is None:
                frame = self.memberships.copy(deep=False)  # parsed columns are added; nothing is written in place
                frame["_known_at"] = _map_repeated(frame["known_at"], _aware_timestamp)
                frame["_valid_from"] = _map_repeated(frame["valid_from"], _date_value)
                frame["_valid_to"] = _map_repeated(frame["valid_to"], _optional_date_value)
                frame["_valid_to_invalid"] = [
                    not _blank(raw) and parsed is None for raw, parsed in zip(frame["valid_to"], frame["_valid_to"])
                ]
                frame["_snapshot_date"] = _map_repeated(frame["snapshot_date"], _date_value)
                self._snapshots = frame, frame.groupby("_snapshot_date", sort=False).indices
            return self._snapshots

    def identifiers_complete(self) -> bool:
        return not any(frame["instrument_id"].isna().any() for frame in (self.memberships, self.prices, self.costs))

    def _stamps(self) -> tuple[pd.Series, pd.Series]:
        with self._lock:
            if self._price_stamps is None:
                self._price_stamps = (_map_repeated(self.prices["known_at"], _aware_timestamp),
                                      _map_repeated(self.prices["date"], _date_value))
            return self._price_stamps

    def sessions(self) -> list[date]:
        """Sorted distinct price session dates of all instruments."""
        with self._lock:
            if self._sessions is None:
                self._sessions = sorted(self._stamps()[1].dropna().unique())
            return self._sessions

    def factor_prices(self) -> _FactorPrices:
        """Price rows usable for factor returns, sorted by (date, ``known_at``, input order), as kernel arrays.

        A close that is not finite or not positive stays as NaN: a withdrawal the kernel must not read past."""
        with self._lock:
            if self._factor_prices is None:
                known, dates = self._stamps()
                key = pd.to_datetime(self.prices["date"], errors="coerce")
                close = pd.to_numeric(self.prices["adjusted_close"], errors="coerce")
                ids = self.prices["instrument_id"]
                close_arr = close.to_numpy(dtype=float, na_value=np.nan)
                close = pd.Series(np.where(np.isfinite(close_arr) & (close_arr > 0.0), close_arr, np.nan), index=close.index)
                usable = np.flatnonzero((known.notna() & dates.notna() & key.notna() & ids.notna()).to_numpy())
                stamps = _map_repeated(known.iloc[usable], lambda stamp: stamp.value).to_numpy(np.int64)
                order = usable[np.lexsort((stamps, pd.DatetimeIndex(key.iloc[usable]).asi8))]  # stable: ties keep input order
                codes, names = pd.factorize(ids.iloc[order], sort=True)
                self._factor_prices = _FactorPrices(
                    pd.DatetimeIndex(key.iloc[order]),
                    _map_repeated(dates.iloc[order], date.toordinal).to_numpy(np.int64),
                    codes.astype(np.int64),
                    _map_repeated(known.iloc[order], lambda stamp: stamp.value).to_numpy(np.int64),
                    close.iloc[order].to_numpy(np.float64),
                    names,
                )
            return self._factor_prices

    def forward_returns(
        self, queries: Sequence[tuple[str, str, pd.Timestamp, date | None, date | None]],
    ) -> dict[tuple[str, str, date | None, date | None], tuple[float | None, str]]:
        """Forward return per (instrument, cut-off text, entry session, target session); missing ones in one call per instrument.

        A query is (instrument, cut-off text, cut-off, entry session, target session).
        """
        with self._lock:
            if self._positions is None:
                # row positions only: one instrument's rows are taken when needed, not a copy of every group at once
                self._positions = self.prices.groupby(self.prices["instrument_id"].astype(str), sort=False).indices
            missing: dict[str, dict[tuple[str, date | None, date | None], pd.Timestamp]] = {}
            for instrument, text, cutoff, entry, target in queries:
                if (instrument, text, entry, target) not in self._forward:
                    missing.setdefault(instrument, {})[(text, entry, target)] = cutoff
            known, dates = self._stamps()
            for instrument, wanted in missing.items():
                keys = sorted(wanted, key=lambda item: item[0])
                positions = self._positions.get(instrument, np.empty(0, dtype=np.int64))
                rows = self.prices.iloc[positions].assign(
                    _known_at=known.iloc[positions].to_numpy(), _date=dates.iloc[positions].to_numpy()
                )
                results = _forward_returns(
                    rows, [wanted[key] for key in keys], [target for _, _, target in keys],
                    entries=[entry for _, entry, _ in keys], price_multiplier=self.price_multiplier,
                )
                self._forward.update(((instrument, *key), result) for key, result in zip(keys, results))
            # only the requested keys: other window threads add to the shared cache meanwhile
            return {(instrument, text, entry, target): self._forward[(instrument, text, entry, target)]
                    for instrument, text, _, entry, target in queries}


def active_members(shared: ReplayInputs, cutoff: pd.Timestamp, minimum_support: int) -> pd.DataFrame | str:
    """The point-in-time members at ``cutoff``: the membership rows of its complete snapshot, else the reason text."""

    if not _has_columns(shared.memberships, _MEMBERSHIP_COLUMNS):
        return "dated complete universe membership is unavailable"
    membership_frame, snapshot_rows = shared.membership_snapshots()
    decision_day = cutoff.date()
    snapshot = membership_frame.iloc[snapshot_rows.get(decision_day, [])].copy()
    intervals = shared.licensed_intervals and "membership_basis" in snapshot and snapshot["membership_basis"].eq(LICENSED_INTERVALS).all()
    if snapshot.empty or not (intervals or snapshot["snapshot_complete"].map(_true_flag).all()):
        return "dated_membership_snapshot_missing_or_incomplete"
    if snapshot["_known_at"].isna().any() or snapshot["_known_at"].gt(cutoff).any():
        return "membership_not_known_at_decision_time"
    if snapshot["_valid_from"].isna().any():
        return "membership_effective_dates_incomplete"
    if snapshot["_valid_to_invalid"].any() or any(
        end is not None and end <= start for start, end in zip(snapshot["_valid_from"], snapshot["_valid_to"])
    ):
        return "membership_effective_dates_invalid"
    if snapshot["instrument_id"].astype(str).duplicated().any():
        return "membership_snapshot_has_duplicate_instruments"
    active = snapshot.loc[
        snapshot["_valid_from"].map(lambda value: value <= decision_day)
        & snapshot["_valid_to"].map(lambda value: value is None or value > decision_day)
    ].copy()
    active["instrument_id"] = active["instrument_id"].astype(str)
    if len(active) < minimum_support:
        return "point_in_time_universe_below_minimum_support"
    return active


def replay_rank_panel(
    evidence: pd.DataFrame,
    memberships: pd.DataFrame,
    prices: pd.DataFrame,
    costs: pd.DataFrame,
    benchmark_returns: pd.DataFrame,
    cash_returns: pd.DataFrame,
    decision_times: Sequence[datetime | date | str],
    *,
    policy: RankValidationPolicy | None = None,
    policy_path: str | Path = _DEFAULT_POLICY_PATH,
    domain_config_path: str | Path = _DEFAULT_DOMAIN_PATH,
    opportunity_config_path: str | Path = _DEFAULT_OPPORTUNITY_PATH,
    inputs: ReplayInputs | None = None,
) -> RankReplayReport:
    """Freeze ranks from PIT memberships/evidence, then attach net forward outcomes.

    Membership must include ``snapshot_complete`` and ``snapshot_date`` beside
    ``instrument_id``, ``valid_from``, ``valid_to`` and ``known_at``.  A date
    without a complete as-known snapshot, or without evidence for every active
    member, is returned as insufficient; current membership is never queried.
    Costs must come from ISSUE-0128's ``execution-cost-v1`` estimate and be
    supplied as explicit round-trip basis points known by each cutoff.
    ``inputs`` (built from these memberships, prices and costs) shares their
    parsing and forward returns between replays.
    """

    active_policy = policy or load_rank_validation_policy(policy_path)
    config_hashes = _frozen_config_hashes(active_policy, domain_config_path, opportunity_config_path)
    config_versions = {
        name: spec.version for name, spec in active_policy.rankers.items()
    } | {"rank_validation": active_policy.version}
    parsed_times = _decision_times(decision_times)
    if not parsed_times:
        return _empty_replay(config_hashes, config_versions, "no decision times were supplied")
    if not _has_columns(evidence, _EVIDENCE_COLUMNS):
        return _empty_replay(config_hashes, config_versions, "dated rank evidence is incomplete")
    if not _has_columns(memberships, _MEMBERSHIP_COLUMNS):
        return _empty_replay(config_hashes, config_versions, "dated complete universe membership is unavailable")
    if not _has_columns(prices, {"instrument_id", "date", "known_at", "adjusted_close"}):
        return _empty_replay(config_hashes, config_versions, "dated adjusted prices with knowledge times are unavailable")
    if not _has_columns(costs, {"instrument_id", "known_at", "round_trip_cost_bps", "cost_model_id"}):
        return _empty_replay(config_hashes, config_versions, "dated ISSUE-0128 round-trip costs are unavailable")

    evidence_frame = evidence.copy()
    for column in ("known_at", "effective_at"):
        evidence_frame[f"_{column}"] = _map_repeated(evidence_frame[column], _aware_timestamp)
    evidence_frame["_effective_date"] = _map_repeated(evidence_frame["effective_at"], _date_value)
    shared = inputs or ReplayInputs(memberships, prices, costs)
    if evidence_frame["instrument_id"].isna().any() or not shared.identifiers_complete():
        return _empty_replay(config_hashes, config_versions, "instrument identifiers are incomplete")

    # Ranks are materialized first. Forward prices and cost outcomes are joined
    # only after every per-date cross-section has been frozen.
    frozen_rows: list[dict[str, object]] = []
    insufficient: dict[str, str] = {}
    picks = _latest_known_rows(
        evidence_frame["instrument_id"], evidence_frame["effective_at"], evidence_frame["known_at"], parsed_times
    )
    for position, cutoff in enumerate(parsed_times):
        cutoff_text = cutoff.isoformat().replace("+00:00", "Z")
        decision_day = cutoff.date()
        active = active_members(shared, cutoff, active_policy.minimum_universe_support)
        if isinstance(active, str):
            insufficient[cutoff_text] = active
            continue

        latest = _latest_evidence(evidence_frame, picks, active["instrument_id"], position)
        if isinstance(latest, str):
            insufficient[cutoff_text] = latest
            continue
        required_features = set().union(
            *[set(spec.weights) for spec in active_policy.rankers.values()]
        )
        if any(not _finite(value) for feature in required_features for value in latest[_FEATURE_COLUMNS[feature]]):
            insufficient[cutoff_text] = "point_in_time_rank_inputs_incomplete"
            continue
        latest = latest.merge(
            active.drop(columns=["_known_at", "_valid_from", "_valid_to", "_snapshot_date"], errors="ignore"),
            on="instrument_id",
            how="left",
            validate="one_to_one",
            suffixes=("", "_membership"),
        )
        score_rows: list[dict[str, object]] = []
        for item in latest.to_dict("records"):
            for ranker, spec in active_policy.rankers.items():
                if spec.eligibility_column and not _true_flag(item.get(spec.eligibility_column)):
                    continue  # not in the cross-section of this ranker (S-01): no score is read
                score = (
                    _float_or_none(item.get(spec.score_column))
                    if spec.score_column
                    else math.fsum(float(item[_FEATURE_COLUMNS[feature]]) * weight for feature, weight in spec.weights.items())
                )
                if score is None or not math.isfinite(float(score)):
                    insufficient[cutoff_text] = f"rank_input_unavailable:{ranker}"
                    score_rows = []
                    break
                score_rows.append(
                    {
                        "decision_time": cutoff_text,
                        "decision_date": decision_day.isoformat(),
                        "instrument_id": str(item["instrument_id"]),
                        "ranker": ranker,
                        "score": float(score),
                        "rank": 0,
                        "config_version": spec.version,
                        "config_hash": active_policy.checksum,
                        "quality_score": _float_or_none(item.get("quality_score")),
                        "value_score": _float_or_none(item.get("value_score")),
                        "momentum_score": _float_or_none(item.get("momentum_score")),
                        "size_value": _float_or_none(item.get("size_value")),
                        "sector": item.get("sector"),
                        "size_bucket": item.get("size_bucket"),
                        "execution_allowed": False,
                    }
                )
            if cutoff_text in insufficient:
                break
        if cutoff_text not in insufficient:
            scored = {row["ranker"] for row in score_rows}
            empty = next((name for name, spec in active_policy.rankers.items() if spec.eligibility_column and name not in scored), None)
            if empty is not None:  # an eligibility ranker without a member makes the date insufficient
                insufficient[cutoff_text] = f"no_eligible_members:{empty}"
        if cutoff_text in insufficient:
            continue
        date_rows = pd.DataFrame(score_rows)
        date_rows["rank"] = date_rows.groupby("ranker", sort=False)["score"].rank(
            ascending=False, method="min"
        ).astype(int)
        frozen_rows.extend(date_rows.to_dict("records"))

    frozen = pd.DataFrame(frozen_rows)
    if frozen.empty:
        return RankReplayReport(
            rows=frozen,
            status="insufficient_evidence",
            insufficient_decision_times=tuple(insufficient),
            config_hashes=config_hashes,
            config_versions=config_versions,
            pit_availability={
                "complete": False,
                "covered_decisions": 0,
                "requested_decisions": len(parsed_times),
                "coverage_fraction": 0.0,
                "reasons": dict(insufficient),
            },
            reason="no decision date has a complete point-in-time universe and evidence panel",
        )

    all_sessions = shared.sessions()
    holding = active_policy.holding_period_sessions
    records = frozen.to_dict("records")
    cutoffs = {str(text): pd.Timestamp(text) for text in frozen["decision_time"].unique()}
    # the replay trades at the close of the first session after the cut-off (execution_delay_sessions) and holds
    # ``holding`` sessions: the entry and exit session of each decision time
    windows = {
        text: _window_sessions(all_sessions, cutoff, active_policy.execution_delay_sessions, holding)
        for text, cutoff in cutoffs.items()
    }
    forward = shared.forward_returns(
        [(str(item["instrument_id"]), text, cutoffs[text], *windows[text])
         for item in records for text in [str(item["decision_time"])]]
    )
    round_trip_costs = _point_in_time_costs(
        costs, [str(item["instrument_id"]) for item in records],
        [cutoffs[str(item["decision_time"])] for item in records],
    )
    day_windows = {cutoff.date().isoformat(): windows[text] for text, cutoff in cutoffs.items()}
    currency = "EUR" if shared.price_multiplier is not None else None  # the replay's return currency, when it converts
    comparators = {
        day: tuple(_outcome_for_date(frame, day, *day_windows[day], currency) for frame in (benchmark_returns, cash_returns))
        for day in frozen["decision_date"].unique()
    }
    outcomes: list[dict[str, object]] = []
    for item, cost in zip(records, round_trip_costs):
        instrument = str(item["instrument_id"])
        entry, target = windows[str(item["decision_time"])]
        gross, outcome_status = forward[(instrument, str(item["decision_time"]), entry, target)]
        if outcome_status in ("available", "available_session_shifted") and cost is None:
            outcome_status = "round_trip_cost_unavailable"
        net = max(-1.0, gross - float(cost) / 10_000.0) if gross is not None and cost is not None else None
        benchmark, cash = comparators[item["decision_date"]]
        row = dict(item)
        row.update(
            gross_return=gross,
            round_trip_cost_bps=cost,
            net_return=net,
            benchmark_net_return=benchmark,
            cash_net_return=cash,
            forward_status=outcome_status,
            forward_window_start=entry.isoformat() if entry is not None else None,
            forward_window_end=target.isoformat() if target is not None else None,
        )
        outcomes.append(row)
    outcome_frame = pd.DataFrame(outcomes)
    date_complete: dict[str, bool] = {}
    for cutoff in parsed_times:
        cutoff_text = cutoff.isoformat().replace("+00:00", "Z")
        if cutoff_text in insufficient:
            date_complete[cutoff_text] = False
            continue
        date_rows = outcome_frame.loc[outcome_frame["decision_time"].eq(cutoff_text)]
        complete = (
            not date_rows.empty
            and date_rows["net_return"].map(_finite).all()
            and date_rows["benchmark_net_return"].map(_finite).all()
            and date_rows["cash_net_return"].map(_finite).all()
            and date_rows["forward_status"].astype(str).str.startswith("available").all()
        )
        if not complete:
            insufficient[cutoff_text] = "forward_outcome_cost_or_comparator_incomplete"
        date_complete[cutoff_text] = bool(complete)

    covered = sum(date_complete.values())
    total = len(parsed_times)
    complete_all = covered == total
    return RankReplayReport(
        rows=outcome_frame,
        status="complete" if complete_all else "insufficient_evidence",
        insufficient_decision_times=tuple(insufficient),
        config_hashes=config_hashes,
        config_versions=config_versions,
        pit_availability={
            "complete": complete_all,
            "covered_decisions": covered,
            "requested_decisions": total,
            "coverage_fraction": covered / total if total else 0.0,
            "reasons": dict(insufficient),
        },
        reason=None if complete_all else "one or more decision dates lack complete PIT membership, evidence, prices, costs or comparators",
    )


def evaluate_rank_validation(
    replay: RankReplayReport,
    *,
    holdout_decision_times: Sequence[datetime | date | str],
    prices: pd.DataFrame | None = None,
    policy: RankValidationPolicy | None = None,
    policy_path: str | Path = _DEFAULT_POLICY_PATH,
    inputs: ReplayInputs | None = None,
    holdout_release: Collection[str] | None = None,
) -> RankValidationReport:
    """Evaluate walk-forward development data and a fixed, untouched holdout.

    ``holdout_decision_times`` must be fixed before inspecting returns.  The
    development selector receives only expanding-window test folds from the
    shared Forecast Lab split builder; holdout outcomes are summarized
    separately and never enter candidate selection.  The holdout metrics are
    computed for the released rankers only (default: QV, QVM, v3 and the
    development choice); every other entry is sealed.
    """

    active_policy = policy or load_rank_validation_policy(policy_path)
    holdout_times = _decision_times(holdout_decision_times)
    holdout_keys = tuple(item.isoformat().replace("+00:00", "Z") for item in holdout_times)
    rows = replay.rows.copy() if isinstance(replay.rows, pd.DataFrame) else pd.DataFrame()
    empty = pd.DataFrame()
    if rows.empty or not {"decision_time", "ranker", "score", "net_return"}.issubset(rows.columns):
        return _empty_validation(replay, holdout_keys, "rank replay panel is unavailable")
    all_times = tuple(sorted(rows["decision_time"].dropna().astype(str).unique()))
    holdout_set = set(holdout_keys)
    available_holdout = holdout_set & set(all_times)
    if (
        not holdout_set
        or available_holdout != holdout_set
        or any(item >= min(holdout_set) and item not in holdout_set for item in all_times)
    ):
        return _empty_validation(replay, holdout_keys, "holdout must be a chronological terminal window")
    holdout_start_date = min(_date_value(item) for item in holdout_set)
    if "forward_window_end" not in rows.columns:
        return _empty_validation(replay, holdout_keys, "replay outcome windows are unavailable for holdout isolation")
    window_end_by_time: dict[str, str | None] = {}
    for decision_time, group in rows.groupby("decision_time", sort=False):
        values = group["forward_window_end"]
        unique_values = values.dropna().astype(str).unique()
        window_end_by_time[str(decision_time)] = (
            str(unique_values[0])
            if values.notna().all() and len(unique_values) == 1
            else None
        )
    development_times = tuple(
        item
        for item in all_times
        if item not in holdout_set
        and window_end_by_time.get(item) is not None
        and _date_value(window_end_by_time[item]) < holdout_start_date
    )
    splits = build_walk_forward_splits(
        [pd.Timestamp(item).date() for item in development_times],
        minimum_train_dates=3,
        test_dates=1,
    )
    fold_dates = set()
    if not splits.empty:
        for split in splits.itertuples():
            fold_dates.update(
                item
                for item in development_times
                if split.test_start <= pd.Timestamp(item).date().isoformat() <= split.test_end
            )
    dev_rows = rows.loc[rows["decision_time"].astype(str).isin(fold_dates)].copy()
    holdout_rows = rows.loc[rows["decision_time"].astype(str).isin(available_holdout)].copy()
    rankers = sorted(set(rows["ranker"].astype(str)))
    development = {
        name: _rank_metrics(dev_rows, name, active_policy)
        for name in rankers
    }
    selected = _select_from_development(development)
    release = (
        set(holdout_release) if holdout_release is not None
        else (_REPLAY_RANKERS & set(rankers)) | ({selected} - {None})
    ) & set(rankers)
    holdout = {
        name: _rank_metrics(holdout_rows, name, active_policy) if name in release else dict(_SEALED_HOLDOUT)
        for name in rankers
    }
    if prices is not None:
        # ``inputs`` (built from these prices) keeps the factor price arrays of a window across evaluations
        shared = inputs or ReplayInputs(pd.DataFrame(), prices, pd.DataFrame())
        holdout = {
            name: dict(metrics)
            | {"factor_attribution": _factor_attribution(holdout_rows, name, shared, active_policy)}
            if name in release else metrics
            for name, metrics in holdout.items()
        }
        development = {
            name: dict(metrics)
            | {"factor_attribution": _factor_attribution(dev_rows, name, shared, active_policy)}
            for name, metrics in development.items()
        }
    else:
        holdout = {
            name: dict(metrics)
            | {"factor_attribution": {"status": "unavailable", "reason": "point-in-time price history was not supplied", "factors": []}}
            if name in release else metrics
            for name, metrics in holdout.items()
        }
        development = {
            name: dict(metrics)
            | {"factor_attribution": {"status": "unavailable", "reason": "point-in-time price history was not supplied", "factors": []}}
            for name, metrics in development.items()
        }
    dates_sufficient = (
        len(fold_dates) >= active_policy.minimum_decision_dates
        and len(available_holdout) >= active_policy.minimum_decision_dates
    )
    evidence_items = (*development.values(), *(item for name, item in holdout.items() if name in release))
    neutralisation_sufficient = all(
        item.get("sector_neutral", {}).get("status") == "available"
        and item.get("size_neutral", {}).get("status") == "available"
        for item in evidence_items
    )
    attribution_sufficient = all(
        item.get("factor_attribution", {}).get("status") == "available"
        for item in evidence_items
    )
    fully_covered = replay.status == "complete" and bool(replay.pit_availability.get("complete"))
    evidence_complete = neutralisation_sufficient and attribution_sufficient and fully_covered
    # Complete evidence on too few decision dates is underpowered (report the MDE), not missing evidence.
    status = ("available" if dates_sufficient else "underpowered") if evidence_complete else "insufficient_evidence"
    ordered = rows.sort_values(["decision_time", "ranker", "instrument_id"], kind="stable").reset_index(drop=True)
    replay_rows_sha256 = sha256_dataframe(ordered)  # all columns: scores, outcomes, costs, comparators and windows
    validation_material = {
        "config_hashes": dict(replay.config_hashes),
        "holdout_times": list(holdout_keys),
        "development_times": sorted(fold_dates),
        "rankers": rankers,
        "replay_rows": int(len(rows)),
        "replay_rows_sha256": replay_rows_sha256,
        "holdout_release": sorted(release),
    }
    validation_id = "rankval_" + hashlib.sha256(_canonical_json(validation_material)).hexdigest()[:20]
    reason = {
        "available": None,
        "underpowered": "fewer development or holdout decision dates than the minimum; see rank_ic_mde",
    }.get(status, "walk-forward, PIT, holdout, neutralisation or Q/V/M factor evidence is incomplete")
    return RankValidationReport(
        validation_id=validation_id,
        status=status,
        development=development,
        holdout=holdout,
        holdout_decision_times=holdout_keys,
        walk_forward_splits=splits.copy() if isinstance(splits, pd.DataFrame) else empty,
        pit_availability=dict(replay.pit_availability),
        replay_config_hashes=dict(replay.config_hashes),
        reason=reason,
        holdout_release=tuple(sorted(release)),
        replay_rows_sha256=replay_rows_sha256,
    )


def rank_validation_metrics(
    rows: pd.DataFrame,
    ranker: str,
    *,
    policy: RankValidationPolicy | None = None,
    policy_path: str | Path = _DEFAULT_POLICY_PATH,
) -> dict[str, object]:
    """Return rank-IC, spread, monotonicity, portfolio, neutral and turnover metrics."""

    return _rank_metrics(rows.copy(), ranker, policy or load_rank_validation_policy(policy_path))


def select_challenger(report: RankValidationReport) -> str | None:
    """Choose from development walk-forward results only; the holdout is unread."""

    return _select_from_development(report.development)


def _select_from_development(development: Mapping[str, Mapping[str, object]]) -> str | None:
    baseline_qv = development.get("QV", {})
    baseline_qvm = development.get("QVM", {})
    if not _metric_available(baseline_qv) or not _metric_available(baseline_qvm):
        return None
    candidates = []
    for ranker, metrics in development.items():
        if ranker in _REPLAY_RANKERS or not _metric_available(metrics):
            continue
        if (
            float(metrics["net_return_mean"]) > float(baseline_qv["net_return_mean"])
            and float(metrics["net_return_mean"]) > float(baseline_qvm["net_return_mean"])
        ):
            candidates.append((float(metrics["net_return_mean"]), ranker))
    return max(candidates, default=(0.0, None), key=lambda item: (item[0], item[1] or ""))[1]


def _paired_lower(report: RankValidationReport, left: str, right: str) -> float | None:
    """Lower one-sided 95 % bound of the mean of top_net_return(left) - top_net_return(right) on the holdout."""

    first = {row["decision_time"]: row["top_net_return"] for row in report.holdout.get(left, {}).get("per_decision", [])}
    second = {row["decision_time"]: row["top_net_return"] for row in report.holdout.get(right, {}).get("per_decision", [])}
    if not first or set(first) != set(second) or not all(_finite(value) for value in (*first.values(), *second.values())):
        return None
    result = mean_inference([first[time] - second[time] for time in sorted(first)])
    return result.lower(0.95) if result.status == "available" else None


def promotion_decision(
    report: RankValidationReport,
    challenger: str | None,
    *,
    rationale: str,
    policy: RankValidationPolicy | None = None,
    policy_path: str | Path = _DEFAULT_POLICY_PATH,
) -> dict[str, object]:
    """Apply the frozen holdout gate and return the auditable promotion record."""

    active_policy = policy or load_rank_validation_policy(policy_path)
    why = str(rationale or "").strip()
    if not why:
        raise ValueError("promotion decisions require a rationale")
    qv = report.holdout.get("QV", {})
    qvm = report.holdout.get("QVM", {})
    v3 = report.holdout.get("v3", {})
    candidate = report.holdout.get(str(challenger), {}) if challenger else {}
    development_selection = select_challenger(report)
    challenger_was_selected = bool(challenger and challenger == development_selection)
    selected = "v3"
    status = "insufficient_evidence"
    reason = "holdout validation is incomplete"
    candidate_stats = candidate if _metric_available(candidate) else {}
    paired_lower_bounds: dict[str, float | None] = {}
    if report.status == "available" and _metric_available(qv) and _metric_available(v3):
        champion_lower = _paired_lower(report, "QV", "v3")
        if champion_lower is None or champion_lower <= 0:
            status = "stay_on_v3"
            reason = "QV is not shown better than v3 on the frozen holdout (paired lower 95 % bound not above 0)"
        else:
            selected = "QV"
            status = "baseline_champion"
            reason = "no challenger passed every frozen holdout promotion gate"
            if challenger and challenger_was_selected and _metric_available(candidate_stats) and _metric_available(qvm):
                beats_baselines = (
                    float(candidate_stats["net_return_mean"]) > float(qv["net_return_mean"])
                    and float(candidate_stats["net_return_mean"]) > float(qvm["net_return_mean"])
                )
                t_passes = max(
                    _finite_or(candidate_stats.get("rank_ic_t"), -math.inf),
                    _finite_or(candidate_stats.get("top_minus_bottom_t"), -math.inf),
                ) >= active_policy.significance_t
                stable_periods = _stable_periods(
                    candidate_stats,
                    qv,
                    qvm,
                    active_policy,
                )
                paired_lower_bounds.update({name: _paired_lower(report, str(challenger), name) for name in ("QV", "QVM")})
                if not beats_baselines:
                    reason = "challenger did not beat both QV and QVM net of costs on the frozen holdout"
                elif not t_passes:
                    reason = "challenger failed the configured multiple-testing t haircut"
                elif stable_periods < active_policy.minimum_stable_subperiods:
                    reason = "challenger subperiods were not stable"
                else:
                    reason = "challenger beat QV and QVM net of costs and passed the t and stability gates"
                    for name in ("QV", "QVM"):  # a mean above the baseline is promoted only with a positive paired bound
                        bound = paired_lower_bounds[name]
                        if bound is None:
                            reason = f"paired_inference_unavailable:{name}"
                            break
                        if bound <= 0:
                            reason = f"paired_net_excess_lower_bound_not_above_zero:{name}"
                            break
                    else:
                        selected = str(challenger)
                        status = "promoted"
            elif challenger and not challenger_was_selected:
                reason = "challenger was not selected using development-only evidence"
    selected_metrics = report.holdout.get(selected, {})
    qv_ic = _finite_or(qv.get("rank_ic_mean"), math.nan)
    selected_ic = _finite_or(selected_metrics.get("rank_ic_mean"), math.nan)
    incremental_ic = selected_ic - qv_ic if math.isfinite(selected_ic) and math.isfinite(qv_ic) else None
    pit = dict(report.pit_availability)
    pit_complete = pit.get("complete") is True and _finite(pit.get("coverage_fraction")) and float(pit["coverage_fraction"]) == 1.0
    rank_authority = bool(
        status in {"promoted", "baseline_champion"}
        and report.validation_id
        and why
        and pit_complete
        and incremental_ic is not None
    )
    record: dict[str, object] = {
        "schema_version": 2,
        "validation_id": report.validation_id,
        "selected_rank": selected,
        "challenger": challenger,
        "status": status,
        "reason": reason,
        "rationale": why,
        "pit_availability": pit,
        "incremental_ic": incremental_ic,
        "holdout_decision_times": list(report.holdout_decision_times),
        "rank_authority": rank_authority,
        "paired_lower_bounds": paired_lower_bounds,
        "claim": "incremental_top_portfolio_net_return_against_named_rankers",
        "execution_allowed": False,
    }
    record["record_id"] = "rankpromo_" + hashlib.sha256(_canonical_json(record)).hexdigest()[:20]
    return record


def metric_rank_authority_record(
    metric_id: str,
    promotion_record: Mapping[str, object] | None,
) -> dict[str, object]:
    """Grant metric rank authority only when a complete promotion record proves it."""

    metric = str(metric_id or "").strip()
    if not metric or not _valid_promotion_record(promotion_record):
        return {"metric_id": metric, "rank_authority": False, "execution_allowed": False}
    assert promotion_record is not None
    return {
        "metric_id": metric,
        "rank_authority": True,
        "rationale": str(promotion_record["rationale"]),
        "pit_availability": dict(promotion_record["pit_availability"]),
        "incremental_ic": float(promotion_record["incremental_ic"]),
        "validation_id": str(promotion_record["validation_id"]),
        "promotion_record_id": str(promotion_record["record_id"]),
        "execution_allowed": False,
    }


@lru_cache(maxsize=8)
def _parsed_rank_cutover(text: str) -> tuple[bool, object]:
    parsed = yaml.safe_load(text)
    control = parsed.get("rank_cutover") if isinstance(parsed, Mapping) else None
    if not isinstance(control, Mapping):
        raise ValueError("decision domain config lacks rank_cutover control")
    configured_enabled = control.get("enabled")
    if not isinstance(configured_enabled, bool):
        raise ValueError("rank cutover enabled flag must be boolean")
    return configured_enabled, control.get("promotion_record")


def _configured_rank_cutover(text: str) -> tuple[bool, object]:
    """Parse the cutover control once per distinct config text; the record is returned as a private copy."""

    enabled, record = _parsed_rank_cutover(text)
    return enabled, deepcopy(record)


def resolve_rank_cutover(
    *,
    cutover_enabled: bool | None = None,
    promotion_record: Mapping[str, object] | None = None,
    domain_config_path: str | Path = _DEFAULT_DOMAIN_PATH,
    policy_path: str | Path = _DEFAULT_POLICY_PATH,
) -> RankCutover:
    """Resolve the configured cutover; missing config or record always means v3."""

    try:
        load_rank_validation_policy(policy_path)
        configured_enabled, configured_record = _configured_rank_cutover(
            Path(domain_config_path).read_text(encoding="utf-8")
        )
        selected_record = promotion_record if promotion_record is not None else configured_record
    except (OSError, UnicodeError, ValueError, yaml.YAMLError):
        return RankCutover(False, False, "v3", "v3", None, "cutover_config_unavailable")
    enabled = configured_enabled if cutover_enabled is None else cutover_enabled
    if not isinstance(enabled, bool):
        return RankCutover(False, False, "v3", "v3", None, "cutover_flag_invalid")
    if not enabled:
        return RankCutover(False, False, "v3", "v3", None, "cutover_configured_off")
    if _valid_stay_on_v3_record(selected_record):
        assert isinstance(selected_record, Mapping)
        return RankCutover(
            True,
            False,
            "v3",
            "v3",
            dict(selected_record),
            "recorded_stay_on_v3:" + str(selected_record["reason"]),
        )
    if not _valid_promotion_record(selected_record):
        return RankCutover(True, False, "v3", "v3", None, "promotion_record_missing_or_invalid")
    assert isinstance(selected_record, Mapping)
    ranker = str(selected_record["selected_rank"])
    if ranker == "v3" or selected_record.get("rank_authority") is not True:
        return RankCutover(True, False, "v3", "v3", dict(selected_record), "promotion_record_keeps_v3_default")
    return RankCutover(True, True, ranker, "v3", dict(selected_record), "promoted_rank_active")


def route_consumer_rank(
    consumer: str,
    rank_scores: Mapping[str, object],
    *,
    promotion_record: Mapping[str, object] | None = None,
    cutover_enabled: bool | None = None,
    domain_config_path: str | Path = _DEFAULT_DOMAIN_PATH,
    policy_path: str | Path = _DEFAULT_POLICY_PATH,
) -> dict[str, object]:
    """Select one rank for a facade consumer while preserving its v3 comparator."""

    if consumer not in _CUTOVER_CONSUMERS:
        raise ValueError("rank cutover consumer is unsupported")
    cutover = resolve_rank_cutover(
        cutover_enabled=cutover_enabled,
        promotion_record=promotion_record,
        domain_config_path=domain_config_path,
        policy_path=policy_path,
    )
    scores = rank_scores if isinstance(rank_scores, Mapping) else {}
    v3 = _float_or_none(scores.get("v3"))
    ranker = cutover.ranker if cutover.active else "v3"
    value = _float_or_none(scores.get(ranker))
    reason = cutover.reason
    active = cutover.active
    if cutover.active and value is None:
        reason = "promoted_rank_score_unavailable_v3_comparator_retained"
    return {
        "consumer": consumer,
        "ranker": ranker,
        "rank_score": value,
        "v3_replay_score": v3,
        "v3_replay_available": v3 is not None,
        "cutover_enabled": cutover.enabled,
        "cutover_active": active,
        "promotion_record_id": (
            str(cutover.promotion_record.get("record_id"))
            if cutover.promotion_record is not None
            else None
        ),
        "reason": reason,
        "execution_allowed": False,
    }


def route_ranked_frame(
    frame: pd.DataFrame,
    consumer: str,
    *,
    promotion_record: Mapping[str, object] | None = None,
    cutover_enabled: bool | None = None,
) -> pd.DataFrame:
    """Attach the active rank to rows carrying ``rank_score__<ranker>`` fields."""

    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return frame.copy() if isinstance(frame, pd.DataFrame) else pd.DataFrame()
    result = frame.copy()
    rank_columns = [column for column in result if str(column).startswith("rank_score__")]
    if not rank_columns:
        return result
    selected: list[dict[str, object]] = []
    for _, row in result.iterrows():
        scores = {
            str(column).removeprefix("rank_score__"): row[column]
            for column in rank_columns
        }
        selected.append(
            route_consumer_rank(
                consumer,
                scores,
                promotion_record=promotion_record,
                cutover_enabled=cutover_enabled,
            )
        )
    routes = pd.DataFrame(selected, index=result.index)
    result["decision_ranker"] = routes["ranker"]
    result["decision_rank_score"] = routes["rank_score"]
    result["v3_replay_score"] = routes["v3_replay_score"]
    if "score" in result.columns:
        result["score"] = result["decision_rank_score"].where(
            result["decision_rank_score"].notna(), result["score"]
        )
    return result


def monitor_champion_rank(
    promotion_record: Mapping[str, object],
    rank_observations: Sequence[DatedValue],
    rank_returns: Sequence[DatedReturn],
    baseline_returns: Sequence[DatedReturn],
    *,
    baseline_id: str,
    as_of: datetime | date,
    policy: RankValidationPolicy | None = None,
    policy_path: str | Path = _DEFAULT_POLICY_PATH,
) -> dict[str, object]:
    """Register a promoted rank for ISSUE-0124 drift/performance review.

    Existing monitoring primitives supply alerts and paired net performance.
    Retirement remains a named human-review state; a drift alert never retires
    or changes the champion automatically.
    """

    active_policy = policy or load_rank_validation_policy(policy_path)
    if not _valid_promotion_record(promotion_record):
        raise ValueError("rank monitoring requires a valid promotion record")
    ranker = str(promotion_record["selected_rank"])
    drift = assess_drift(
        ranker,
        list(rank_observations),
        as_of=as_of,
        settings={
            "minimum_observations": active_policy.drift_minimum_observations,
            "alert_threshold": active_policy.drift_alert_threshold,
        },
    )
    comparison = compare_net_performance(
        ranker,
        list(rank_returns),
        baseline_id,
        list(baseline_returns),
        baseline_is_deterministic=True,
        as_of=as_of,
    )
    review_required = drift.status == "warning" or (
        comparison.status == "available"
        and comparison.excess_net_mean is not None
        and comparison.excess_net_mean < 0
    )
    return {
        "model_id": ranker,
        "promotion_record_id": str(promotion_record["record_id"]),
        "validation_id": str(promotion_record["validation_id"]),
        "drift": drift,
        "performance": comparison,
        "retirement_state": "review_required" if review_required else "active",
        "retirement_requires_reviewer": review_required,
        "execution_allowed": False,
    }


def _spearman(left: pd.Series, right: pd.Series) -> float:
    """``left.corr(right, method="spearman")`` for two columns of one frame, without pandas' ``scipy.stats`` import.

    As scipy's ``spearmanr``: the Pearson correlation of average ranks on the rows where both values are present;
    NaN below two such rows or when one side is constant.
    """

    a = left.to_numpy(dtype=float, na_value=np.nan)
    b = right.to_numpy(dtype=float, na_value=np.nan)
    both = ~(np.isnan(a) | np.isnan(b))
    a, b = a[both], b[both]
    if len(a) < 2 or (a == a[0]).all() or (b == b[0]).all():
        return math.nan
    return float(np.corrcoef(pd.Series(a).rank().to_numpy(), pd.Series(b).rank().to_numpy())[1, 0])


def composite_percentile(
    frame: pd.DataFrame, columns: Sequence[str], by: str, minimum_fraction: float = 2 / 3,
) -> pd.Series:
    """Mean cross-sectional percentile of ``columns`` within each ``by`` group; a missing rank counts as 0.5.

    The mean of the available ranks gives a sparse row a larger variance and so more extreme ranks; 0.5 is the
    cohort median and moves it to the centre.  A row with fewer than ``ceil(len(columns) * minimum_fraction)``
    ranks is withheld (NaN).
    """

    ranks = frame.groupby(by)[list(columns)].rank(pct=True)
    need = math.ceil(len(columns) * minimum_fraction)
    return ranks.fillna(0.5).mean(axis=1).where(ranks.notna().sum(axis=1) >= need)


VALUE_INPUTS = ("earnings_yield", "fcf_yield", "ebit_ev_yield", "pe_history_percentile", "pe_vs_peers_discount")


def value_dependence(
    frame: pd.DataFrame, columns: Sequence[str], *, by: str = "known_at", minimum_support: int,
) -> dict[str, object]:
    """How many independent inputs the ``columns`` carry: ``n_eff = k^2 / sum(R_ij^2)`` of the mean Spearman matrix.

    For each ``by`` group (a decision date) the rows with every column present give one ``k x k`` Spearman matrix
    when there are at least ``minimum_support`` of them; a group below that, or with a constant column, is not used.
    ``R`` is the element-wise mean over the dates used (``dates_used``). Five independent inputs give 5.0.
    """

    names = list(columns)
    matrices: list[np.ndarray] = []
    groups = 0
    for _, group in frame.groupby(by, sort=True):
        groups += 1
        complete = group[names].apply(pd.to_numeric, errors="coerce").dropna()
        if len(complete) < minimum_support:
            continue
        matrix = complete.corr(method="spearman").to_numpy()
        if np.isfinite(matrix).all():
            matrices.append(matrix)
    if not matrices:
        return {"status": "unavailable", "reason": "no_date_with_enough_complete_rows", "dates_used": 0, "dates_total": groups}
    mean = np.mean(matrices, axis=0)
    return {
        "status": "available", "inputs": names, "correlation": mean.tolist(),
        "n_eff": float(len(names) ** 2 / np.sum(mean**2)), "dates_used": len(matrices), "dates_total": groups,
        "minimum_support": minimum_support,
    }


def value_challengers(frame: pd.DataFrame) -> pd.DataFrame:
    """The three predeclared value challengers (complete case: a missing needed sub-score gives NaN).

    ``value_default`` is the mean of the five sub-scores; ``value_grouped`` the mean of (the mean of the three P/E
    sub-scores, ``fcf_yield``, ``ebit_ev_yield``); ``value_no_pe_transforms`` the mean of the three yield inputs.
    """

    earnings, fcf, ebit, history, peers = (pd.to_numeric(frame[name], errors="coerce") for name in VALUE_INPUTS)

    def mean_of(*parts: pd.Series) -> pd.Series:
        return pd.concat(parts, axis=1).mean(axis=1, skipna=False)

    return pd.DataFrame({
        "value_default": mean_of(earnings, fcf, ebit, history, peers),
        "value_grouped": mean_of(mean_of(earnings, history, peers), fcf, ebit),
        "value_no_pe_transforms": mean_of(earnings, fcf, ebit),
    }, index=frame.index)


def _turnover_net_mean(
    names: pd.DataFrame, full_cost_mean: float | None, previous: dict[str, float] | None, panel: pd.DataFrame,
) -> tuple[float | None, dict[str, float] | None]:
    """Equal-weight net return that pays half the round trip per side on each weight change against the previous
    decision's names (drift between decisions is not traded). Without a previous decision (the first one, or after
    a decision without a complete mean) the full round trip of every name is paid, as under ``per_decision``; so are
    rows without gross return and cost columns (made outside the replay). A sold name pays its round trip of this
    decision (``panel``: all scored rows), else of the previous one. Like a row, the mean never passes -100 %."""

    if not {"gross_return", "round_trip_cost_bps"}.issubset(names.columns):
        return full_cost_mean, None
    costs = _round_trips(names)
    if full_cost_mean is None or not (names["gross_return"].map(_finite).all() and all(map(_finite, costs.values()))):
        return None, None
    if previous is None:
        return full_cost_mean, costs
    now = {name: cost for name, cost in _round_trips(panel).items() if _finite(cost)}
    weight, prior = 1.0 / len(costs), 1.0 / len(previous)
    traded = sum(abs(weight * (name in costs) - prior * (name in previous)) * {**previous, **now, **costs}[name] / 2
                 for name in {*costs, *previous})
    return max(-1.0, float(pd.to_numeric(names["gross_return"]).mean()) - traded), costs


def _round_trips(names: pd.DataFrame) -> dict[str, float]:
    """Round trip per name as a fraction; a value that is not a number is missing (NaN)."""

    return dict(zip(names["instrument_id"].astype(str),
                    pd.to_numeric(names["round_trip_cost_bps"], errors="coerce") / 10_000.0))


def _rank_metrics(rows: pd.DataFrame, ranker: str, policy: RankValidationPolicy) -> dict[str, object]:
    if rows.empty or not {"decision_time", "ranker", "score", "net_return"}.issubset(rows.columns):
        return {"status": "unavailable", "reason": "rank/return panel is incomplete"}
    sample = rows.loc[rows["ranker"].astype(str).eq(ranker)].copy()
    if sample.empty:
        return {"status": "unavailable", "reason": "ranker has no replay observations"}
    daily: list[dict[str, object]] = []
    score_values: list[float] = []
    return_values: list[float] = []
    decile_paths: list[list[float]] = []
    quintile_paths: list[list[float]] = []
    comparators_verified: list[bool] = []
    duplicate_dates = 0
    held: dict[str, dict[str, float] | None] = {"top": None, "bottom": None}  # names -> round trip of the last decision
    decisions = sorted(rows["decision_time"].unique())  # every decision of the panel: a gap of this ranker resets ``held``
    held_at = -2
    for decision_time, group in sample.groupby("decision_time", sort=True):
        # membership is frozen on the score, which is known at the decision time; the outcome is joined after that
        scored = group.loc[group["score"].map(_finite)].copy()
        if scored["instrument_id"].duplicated().any():  # one row per instrument and date: a repeat makes the date unavailable
            duplicate_dates += 1
            continue
        if len(scored) < policy.minimum_universe_support:
            continue
        scored["score"] = pd.to_numeric(scored["score"], errors="coerce")
        scored["net_return"] = pd.to_numeric(scored["net_return"], errors="coerce")
        ordered = scored.sort_values(["score", "instrument_id"], ascending=[False, True], kind="stable")
        top = ordered.head(min(policy.top_n, len(ordered)))
        bottom = ordered.tail(min(policy.bottom_n, len(ordered)))
        # no substitute stock and no assumed loss: a selected row without an outcome leaves the date without a mean
        top_mean = float(top["net_return"].mean()) if top["net_return"].map(_finite).all() else None
        bottom_mean = float(bottom["net_return"].mean()) if bottom["net_return"].map(_finite).all() else None
        if policy.cost_basis == "turnover":
            position = decisions.index(decision_time)
            if held_at != position - 1:
                held = {"top": None, "bottom": None}
            top_mean, held["top"] = _turnover_net_mean(top, top_mean, held["top"], scored)
            bottom_mean, held["bottom"] = _turnover_net_mean(bottom, bottom_mean, held["bottom"], scored)
            held_at = position
        valid = scored.loc[scored["net_return"].map(_finite)]  # complete cases: rank IC and buckets only
        ic = _spearman(valid["score"], valid["net_return"]) if len(valid) >= policy.minimum_universe_support else math.nan
        entry: dict[str, object] = {
            "decision_time": str(decision_time),
            "rank_ic": float(ic) if _finite(ic) else None,
            "top_net_return": top_mean,
            "bottom_net_return": bottom_mean,
            "top_minus_bottom": None if top_mean is None or bottom_mean is None else top_mean - bottom_mean,
            "outcome_coverage": len(valid) / len(scored),
            "benchmark_net_return": _mean_column(top, "benchmark_net_return"),
            "cash_net_return": _mean_column(top, "cash_net_return"),
        }
        daily.append(entry)
        # The comparison is on the same decision rows only when every top row carries a finite benchmark, cash and
        # round-trip-cost figure; net_return is the cost-netted figure from the same row.
        comparators_verified.append(
            all(
                column in top.columns and bool(top[column].map(_finite).all())
                for column in ("benchmark_net_return", "cash_net_return", "round_trip_cost_bps")
            )
        )
        score_values.extend(float(value) for value in valid["score"])
        return_values.extend(float(value) for value in valid["net_return"])
        decile = _bucket_means(valid, 10)
        quintile = _bucket_means(valid, 5)
        if decile:
            decile_paths.append(decile)
        if quintile:
            quintile_paths.append(quintile)
    if not daily:
        return {"status": "unavailable", "reason": "no decision date has a complete cross-section"}
    daily_frame = pd.DataFrame(daily).astype({
        "rank_ic": float, "top_net_return": float, "bottom_net_return": float, "top_minus_bottom": float,
        "benchmark_net_return": float, "cash_net_return": float,
    })
    ic_values = daily_frame["rank_ic"].dropna().tolist()
    spread_values = daily_frame["top_minus_bottom"].dropna().tolist()
    top_values = daily_frame["top_net_return"].dropna().tolist()  # a date without a top return is in no mean, t or bootstrap
    bottom_values = daily_frame["bottom_net_return"].dropna().tolist()
    bench_values = daily_frame["benchmark_net_return"].dropna().tolist()
    cash_values = daily_frame["cash_net_return"].dropna().tolist()
    paired_benchmark = daily_frame["top_net_return"].sub(daily_frame["benchmark_net_return"]).dropna()
    paired_cash = daily_frame["top_net_return"].sub(daily_frame["cash_net_return"]).dropna()
    excess_benchmark = fmean(paired_benchmark) if len(paired_benchmark) else None
    excess_cash = fmean(paired_cash) if len(paired_cash) else None
    sector_neutral = _neutral_metrics(sample, "sector", policy)
    size_neutral = _neutral_metrics(sample, "size_bucket", policy)
    turnovers = _turnover(sample, policy.top_n)
    decile_monotone = [all(left <= right + 1e-12 for left, right in zip(path, path[1:])) for path in decile_paths]
    quintile_monotone = [all(left <= right + 1e-12 for left, right in zip(path, path[1:])) for path in quintile_paths]
    windows = _decision_windows(sample)
    ic_times = daily_frame.loc[daily_frame["rank_ic"].notna(), "decision_time"].tolist()
    stride, overlap_basis = _overlap_stride(ic_times, windows, policy.holding_period_sessions)
    ic_inference = mean_inference(ic_values, stride=stride)  # one inference per series (rule E-0)
    ic_ok = ic_inference.status == "available"
    return {
        "status": "available" if len(ic_values) >= 2 and top_values else "insufficient_evidence",
        "decision_count": len(daily),
        "top_return_unavailable_dates": len(daily) - len(top_values),
        "duplicate_instrument_dates": duplicate_dates,
        "rank_ic_count": len(ic_values),
        "benchmark_decision_count": len(paired_benchmark),
        "cash_decision_count": len(paired_cash),
        "instrument_observation_count": len(score_values),
        "rank_ic_mean": fmean(ic_values) if ic_values else None,
        "rank_ic_t": ic_inference.t_statistic() if ic_ok else None,
        "t_stat_method": "ar1_adjusted_t_on_non_overlapping_decisions",
        "t_stat_stride": stride,  # one decision in `stride` is used: the labels of the others overlap a used window
        "overlap_basis": overlap_basis,
        # Smallest mean IC detectable at 80% power with the t haircut, on the same error as the t value.
        "rank_ic_mde": ic_inference.minimum_detectable_effect(power=0.8, critical=policy.significance_t) if ic_ok else None,
        "rank_ic_ci": {
            "status": ic_inference.status, "reason": ic_inference.reason, "mean": ic_inference.mean,
            "standard_error": ic_inference.standard_error, "degrees_of_freedom": ic_inference.degrees_of_freedom,
            "lower_5": ic_inference.lower(0.95) if ic_ok else None,
            "upper_95": ic_inference.upper(0.95) if ic_ok else None,
            "confidence_level": 0.95, "sidedness": "one_sided",
        },
        "rank_ic_positive_fraction": sum(value > 0 for value in ic_values) / len(ic_values) if ic_values else None,
        "top_net_return_mean": fmean(top_values) if top_values else None,
        "bottom_net_return_mean": fmean(bottom_values) if bottom_values else None,
        "net_return_mean": fmean(top_values) if top_values else None,
        "benchmark_net_mean": fmean(bench_values) if bench_values else None,
        "cash_net_mean": fmean(cash_values) if cash_values else None,
        "excess_vs_benchmark": excess_benchmark,
        "excess_vs_cash": excess_cash,
        "top_minus_bottom_mean": fmean(spread_values) if spread_values else None,
        "top_minus_bottom_t": _t_value(
            spread_values, daily_frame.loc[daily_frame["top_minus_bottom"].notna(), "decision_time"].tolist(),
            windows, policy.holding_period_sessions,
        ),
        # A long-short spread assumes free shorting; a long-only investor cannot earn it.
        "top_minus_bottom_status": "research_only_not_investable",
        "investable_long_only": {
            "portfolio": "top_n_long_only",
            "top_net_return_mean": fmean(top_values) if top_values else None,
            "excess_vs_benchmark": excess_benchmark,
            "excess_vs_cash": excess_cash,
            "short_leg_included": False,
            # True only when derived from the data above; None means the evidence is not established.
            "same_universe_dates_costs": True if all(comparators_verified) else None,
        },
        "decile_monotonicity_fraction": fmean(decile_monotone) if decile_monotone else None,
        "quintile_monotonicity_fraction": fmean(quintile_monotone) if quintile_monotone else None,
        "decile_paths": decile_paths,
        "quintile_paths": quintile_paths,
        "turnover_mean": fmean(turnovers) if turnovers else None,
        "sector_neutral": sector_neutral,
        "size_neutral": size_neutral,
        "per_decision": daily,
        "execution_allowed": False,
    }


def _neutral_metrics(rows: pd.DataFrame, group_column: str, policy: RankValidationPolicy) -> dict[str, object]:
    if group_column not in rows.columns:
        return {"status": "unavailable", "reason": f"{group_column} point-in-time groups are missing"}
    daily_ics: list[float] = []
    daily_spreads: list[float] = []
    spread_times: list[object] = []
    daily_times: list[object] = []
    for dt_key, group in rows.groupby("decision_time", sort=True):
        # groups, top and bottom come from the scored rows; the outcome is joined after that (D-01)
        scored = group.loc[group["score"].map(_finite) & group[group_column].notna()].copy()
        if len(scored) < policy.minimum_universe_support:
            continue
        counts = scored.groupby(group_column, dropna=True)["instrument_id"].transform("count")
        scored = scored.loc[counts >= policy.minimum_group_support].copy()
        if len(scored) < policy.minimum_universe_support:
            continue
        scored["net_return"] = pd.to_numeric(scored["net_return"], errors="coerce")
        scored["neutral_score"] = scored["score"] - scored.groupby(group_column)["score"].transform("mean")
        valid = scored.loc[scored["net_return"].map(_finite)]  # complete cases: rank IC only
        ic = _spearman(valid["neutral_score"], valid["net_return"]) if len(valid) >= policy.minimum_universe_support else math.nan
        if not _finite(ic):
            continue
        group_spreads = []
        for _, neutral_group in scored.groupby(group_column, sort=True):
            ordered = neutral_group.sort_values(
                ["neutral_score", "instrument_id"], ascending=[False, True], kind="stable"
            )
            top = ordered.head(min(policy.top_n, len(ordered)))
            bottom = ordered.tail(min(policy.bottom_n, len(ordered)))
            if not (top["net_return"].map(_finite).all() and bottom["net_return"].map(_finite).all()):
                group_spreads = []
                break  # a selected row without an outcome: the date gives no spread
            group_spreads.append(float(top["net_return"].mean() - bottom["net_return"].mean()))
        daily_times.append(dt_key)
        daily_ics.append(float(ic))
        if group_spreads:
            spread_times.append(dt_key)
            daily_spreads.append(fmean(group_spreads))
    if not daily_ics:
        return {"status": "unavailable", "reason": f"{group_column} neutral sample is too small"}
    windows = _decision_windows(rows)
    return {
        "status": "available",
        "decision_count": len(daily_ics),
        "rank_ic_mean": fmean(daily_ics),
        "rank_ic_t": _t_value(daily_ics, daily_times, windows, policy.holding_period_sessions),
        "top_minus_bottom_mean": fmean(daily_spreads) if daily_spreads else None,
        "top_minus_bottom_t": _t_value(daily_spreads, spread_times, windows, policy.holding_period_sessions),
    }


def _factor_attribution(
    rows: pd.DataFrame,
    ranker: str,
    inputs: ReplayInputs,
    policy: RankValidationPolicy,
) -> dict[str, object]:
    required = {"instrument_id", "date", "known_at", "adjusted_close"}
    if not _has_columns(inputs.prices, required):
        return {"status": "unavailable", "reason": "factor risk requires point-in-time adjusted-price history", "factors": []}
    contributions: list[dict[str, object]] = []
    for decision_time, group in rows.loc[rows["ranker"].astype(str).eq(ranker)].groupby("decision_time", sort=True):
        cutoff = _aware_timestamp(decision_time)
        if cutoff is None:
            continue
        valid = group.loc[group["score"].map(_finite)].sort_values(
            ["score", "instrument_id"], ascending=[False, True], kind="stable"
        )
        selected = valid.head(min(policy.top_n, len(valid)))
        if len(selected) < 3:
            continue
        # rows known and dated by the cut-off; the stamps are parsed once per ``inputs``
        returns = inputs.factor_prices().log_returns(cutoff, set(valid["instrument_id"].astype(str)), 252)
        allocation = pd.DataFrame(
            {
                "etf_id": valid["instrument_id"].astype(str),
                "current_weight": valid["instrument_id"].isin(selected["instrument_id"]).astype(float) / len(selected),
            }
        )
        if "size_value" in valid:  # the issuer capitalisation only; a missing one stays missing, never a constant (REAUDIT-025)
            allocation["issuer_market_cap_eur"] = valid["size_value"].map(_float_or_none).astype(float)
        features = pd.DataFrame(
            {
                "etf_id": valid["instrument_id"].astype(str),
                "date": pd.Timestamp(cutoff.date()),
                "quality_score_10": valid["quality_score"],
                "value_score_10": valid["value_score"],
                "momentum_120d": valid["momentum_score"],
            }
        )
        try:
            report = build_factor_risk_report(
                None,
                allocation,
                latest_features=features,
                window=252,
                returns=returns,
            )
        except (ArithmeticError, KeyError, TypeError, ValueError):
            continue
        portfolio = report.get("portfolio_contributions")
        if not isinstance(portfolio, pd.DataFrame) or portfolio.empty:
            continue
        for row in portfolio.to_dict("records"):
            factor = str(row.get("factor", ""))
            if factor in {"quality", "value", "momentum"}:
                contributions.append(
                    {
                        "decision_time": str(decision_time),
                        "factor": factor,
                        "variance_contribution": _float_or_none(row.get("variance_contribution")),
                        "variance_share": _float_or_none(row.get("variance_share")),
                        "factor_model_version": report.get("model_version"),
                    }
                )
    factors = {item["factor"] for item in contributions}
    status = "available" if {"quality", "value", "momentum"}.issubset(factors) else "unavailable"
    return {
        "status": status,
        "method": "portfolio.factor_risk Q/V/M variance attribution",
        "factors": contributions,
        "reason": None if status == "available" else "Q/V/M factor-risk contributions were not all estimable",
    }


def _stable_periods(
    challenger: Mapping[str, object],
    qv: Mapping[str, object],
    qvm: Mapping[str, object],
    policy: RankValidationPolicy,
) -> int:
    c_rows = {str(item["decision_time"]): item for item in challenger.get("per_decision", []) if isinstance(item, Mapping)}
    qv_rows = {str(item["decision_time"]): item for item in qv.get("per_decision", []) if isinstance(item, Mapping)}
    qvm_rows = {str(item["decision_time"]): item for item in qvm.get("per_decision", []) if isinstance(item, Mapping)}
    common = sorted(
        item for item in set(c_rows) & set(qv_rows) & set(qvm_rows)  # a period without a portfolio return is not stable
        if all(_finite(row.get(key)) for row, key in (
            (c_rows[item], "top_net_return"), (c_rows[item], "top_minus_bottom"),
            (qv_rows[item], "top_net_return"), (qvm_rows[item], "top_net_return"),
        ))
    )
    if len(common) < policy.subperiod_count:
        return 0
    stable = 0
    for period in _split_periods(common, policy.subperiod_count):
        candidate_net = fmean(float(c_rows[item]["top_net_return"]) for item in period)
        qv_net = fmean(float(qv_rows[item]["top_net_return"]) for item in period)
        qvm_net = fmean(float(qvm_rows[item]["top_net_return"]) for item in period)
        candidate_spread = fmean(float(c_rows[item]["top_minus_bottom"]) for item in period)
        if candidate_net > qv_net and candidate_net > qvm_net and candidate_spread > 0:
            stable += 1
    return stable


def _forward_return(
    prices: pd.DataFrame,
    instrument_id: str,
    cutoff: pd.Timestamp,
    holding_period_sessions: int,
    *,
    target_session: date | None = None,
    outcome_known_by: pd.Timestamp | None = None,
) -> tuple[float | None, str]:
    if target_session is None:
        all_sessions = sorted(
            value
            for value in (prices["_date"] if "_date" in prices else prices["date"].map(_date_value)).dropna().unique()
            if value > cutoff.date()
        )
        if len(all_sessions) >= holding_period_sessions:
            target_session = all_sessions[holding_period_sessions - 1]
    frame = prices.loc[prices["instrument_id"].astype(str).eq(instrument_id)]
    return _forward_returns(frame, [cutoff], [target_session], outcome_known_by=outcome_known_by)[0]


def _price_in_return_currency(
    price: float, currency: object, day: date, cutoff: pd.Timestamp, multiplier: PriceMultiplier | None,
) -> float | None:
    if multiplier is None:
        return price
    rate = multiplier(currency, day, cutoff)
    value = price * rate if rate is not None else math.nan
    return value if math.isfinite(value) and (value > 0 or price == 0) else None


def _window_sessions(
    sessions: Sequence[date], cutoff: pd.Timestamp, delay: int, holding: int,
) -> tuple[date | None, date | None]:
    """Entry session (the ``delay``-th session after the cut-off date) and exit session (``holding`` sessions later)."""

    first = bisect_right(sessions, cutoff.date()) + delay - 1
    last = first + holding
    return (sessions[first] if first < len(sessions) else None, sessions[last] if last < len(sessions) else None)


def _forward_return_with_revisions(
    frame: pd.DataFrame, cutoff: pd.Timestamp, target_session: date | None, outcome_known_by: pd.Timestamp | None,
    price_multiplier: PriceMultiplier | None, entry_session: date | None = None,
) -> tuple[float | None, str]:
    """Resolve dated price revisions after selecting the eligible evidence.

    ``entry_session`` is the session whose close is the execution price (an outcome, not decision evidence: no
    ``known_at <= cutoff`` test); without it the entry is the latest close known at the cut-off.
    """
    frame = frame.assign(_close=pd.to_numeric(frame["adjusted_close"], errors="coerce"))
    entry_columns = tuple(column for column in ("_close", "currency") if column in frame)
    shifted = False
    if entry_session is not None:
        known = frame if outcome_known_by is None else frame.loc[frame["_known"].le(outcome_known_by)]
        later = sorted(day for day in known["_date"].unique() if day >= entry_session
                       and (target_session is None or day < target_session))
        if not later or (later[0] - entry_session).days > _MAX_SESSION_SHIFT_DAYS:
            return None, "entry_session_price_unavailable"
        entry_date, unavailable, shifted = later[0], "entry_session_price_unavailable", later[0] != entry_session
        entry_rows = known.loc[known["_date"].eq(entry_date)]
    else:
        entry_rows = frame.loc[
            frame["_date"].map(lambda value: value <= cutoff.date())
            & frame["_known"].le(cutoff)
        ]
        if entry_rows.empty:
            return None, "entry_price_unavailable_at_decision_time"
        entry_date, unavailable = entry_rows["_date"].max(), "entry_price_unavailable_at_decision_time"
    entry_candidates = _latest_price_rows(entry_rows.loc[entry_rows["_date"].eq(entry_date)], entry_columns)
    if entry_candidates is None:
        return None, "entry_price_ambiguous"
    entry_value = entry_candidates.iloc[0]["_close"]
    if not _finite(entry_value) or float(entry_value) <= 0:
        return None, unavailable
    entry = _price_in_return_currency(
        float(entry_value), entry_candidates.iloc[0].get("currency"), entry_date,
        cutoff if entry_session is None else _outcome_fx_cutoff(entry_date, outcome_known_by), price_multiplier,
    )
    if entry is None:
        return None, "entry_fx_unavailable"
    if target_session is None:
        return None, "forward_price_window_not_matured"
    window_start = entry_session if entry_session is not None else cutoff.date()
    future = frame.loc[frame["_date"].map(
        lambda value: (value >= window_start if entry_session is not None else value > window_start) and value <= target_session
    )]
    if outcome_known_by is not None:
        future = future.loc[future["_known"].le(outcome_known_by)]
    outcome_columns = tuple(column for column in ("_close", "delisted", "delisting_return", "currency") if column in future)
    known_outcomes = _latest_price_rows(future, outcome_columns)
    if known_outcomes is None:
        return None, "forward_price_evidence_ambiguous"
    future = known_outcomes
    if "delisted" in future.columns:
        delisted = future.loc[future["delisted"].map(_true_flag)]
    else:
        delisted = future.iloc[0:0]
    if not delisted.empty:
        terminal = delisted.loc[delisted["_date"].eq(delisted["_date"].min())].iloc[-1]
        return _terminal_return(terminal.get("delisting_return"), terminal["_close"], entry)
    exit_day = target_session
    if entry_session is not None and not future["_date"].eq(target_session).any():
        before = [day for day in future["_date"] if entry_date < day < target_session]
        if before and (target_session - max(before)).days <= _MAX_SESSION_SHIFT_DAYS:
            exit_day, shifted = max(before), True  # no own close on the exit session: the last own close inside the window
    target = future.loc[future["_date"].eq(exit_day)]
    if len(target) != 1 or not _finite(target.iloc[0]["_close"]) or float(target.iloc[0]["_close"]) <= 0:
        return None, "target_price_unavailable"
    value, status = _target_return(float(target.iloc[0]["_close"]), target.iloc[0].get("currency"), exit_day, entry,
                                   outcome_known_by, price_multiplier)
    return value, "available_session_shifted" if shifted and status == "available" else status


def _outcome_fx_cutoff(day: date, cutoff: pd.Timestamp | None) -> pd.Timestamp:
    close = _session_end(day)
    assert close is not None  # selected price sessions have valid dates
    return close if cutoff is None else min(close, cutoff)


def _target_return(
    price: float, currency: object, day: date, entry: float, outcome_known_by: pd.Timestamp | None,
    multiplier: PriceMultiplier | None,
) -> tuple[float | None, str]:
    value = price if multiplier is None else _price_in_return_currency(
        price, currency, day, _outcome_fx_cutoff(day, outcome_known_by), multiplier,
    )
    return (None, "target_fx_unavailable") if value is None else (value / entry - 1.0, "available")


def _terminal_return(reported: object, price: object, entry: float) -> tuple[float | None, str]:
    """The outcome of a delisted position for every caller: only a reported total loss (-1) is verified (H-32)."""

    if pd.isna(reported):
        return None, "delisting_terminal_payoff_unverified"
    value, status = _delisting_outcome(reported, price, entry)
    if value is not None and value != -1.0:
        return None, "delisting_return_holding_period_basis_unverified"
    return value, status


def _delisting_outcome(reported_return: object, terminal_price: object, entry: float) -> tuple[float | None, str]:
    """Outcome of a position delisted inside its window: the reported delisting return, else the terminal price."""
    if pd.notna(reported_return):
        terminal_return = _finite_or(reported_return, math.nan)
        if not math.isfinite(terminal_return) or terminal_return < -1:
            return None, "delisting_terminal_return_invalid"
        return terminal_return, "available_delisting_return"
    if _finite(terminal_price) and float(terminal_price) >= 0:
        return float(terminal_price) / entry - 1.0, "available_delisted_terminal_price"
    return None, "delisting_terminal_value_unavailable"


def _forward_returns(
    frame: pd.DataFrame, cutoffs: Sequence[pd.Timestamp], targets: Sequence[date | None],
    *, entries: Sequence[date | None] | None = None, outcome_known_by: pd.Timestamp | None = None,
    price_multiplier: PriceMultiplier | None = None,
) -> list[tuple[float | None, str]]:
    """Resolve stamped forward returns for one instrument, batching the unique-session case.

    ``entries=None``: the entry is the latest close known at the cut-off (a label from the last known price is a
    prediction target, not a traded return).  With ``entries`` the entry is the close of that session (``None``: the
    window has not matured), whatever its stamp: an execution price is an outcome.
    """
    dates = frame["_date"] if "_date" in frame else frame["date"].map(_date_value)
    frame, dates = frame.loc[dates.notna()], dates.loc[dates.notna()]
    known = pd.to_datetime(
        frame["_known_at"] if "_known_at" in frame else frame["known_at"].map(_aware_timestamp), utc=True
    ).to_numpy(dtype="datetime64[ns]")
    stamped = ~np.isnat(known)
    frame, dates, known = frame.iloc[stamped], dates.iloc[stamped], known[stamped]
    if outcome_known_by is not None or dates.duplicated().any():
        evidence = frame.assign(_date=dates.to_numpy(), _known=pd.to_datetime(known, utc=True))
        return [
            _forward_return_with_revisions(evidence, cutoff, target, outcome_known_by, price_multiplier, entry)
            if entries is None or entry is not None else (None, "forward_price_window_not_matured")
            for cutoff, target, entry in zip(cutoffs, targets, entries if entries is not None else [None] * len(targets), strict=True)
        ]
    days = pd.to_datetime(dates).to_numpy(dtype="datetime64[D]").view(np.int64)
    order = np.argsort(days, kind="stable")
    days, stamps = days[order], known.view(np.int64)[order]
    close = pd.to_numeric(frame["adjusted_close"], errors="coerce").to_numpy(dtype=float, na_value=np.nan)[order]
    flagged = np.flatnonzero(frame["delisted"].map(_true_flag).to_numpy(dtype=bool)[order]) if "delisted" in frame else np.empty(0, np.int64)
    reported = frame["delisting_return"].to_numpy(dtype=object)[order] if "delisting_return" in frame else None
    currencies = frame["currency"].to_numpy(dtype=object)[order] if "currency" in frame else None

    cut_days = np.array([cutoff.date() for cutoff in cutoffs], dtype="datetime64[D]").view(np.int64)
    cut_stamps = np.array([cutoff.value for cutoff in cutoffs], dtype=np.int64)
    if entries is None:
        usable = (days[None, :] <= cut_days[:, None]) & (stamps[None, :] <= cut_stamps[:, None])
        entry_rows = np.where(usable, np.arange(len(days)), -1).max(axis=1, initial=-1)
        future_starts = np.searchsorted(days, cut_days, "right")
    results: list[tuple[float | None, str]] = []
    for position, target in enumerate(targets):
        if entries is None:
            entry_row, unavailable, fx_cutoff = entry_rows[position], "entry_price_unavailable_at_decision_time", cutoffs[position]
            first_row = start = future_starts[position]
            shifted = False
        else:
            if entries[position] is None:
                results.append((None, "forward_price_window_not_matured"))
                continue
            entry_day = np.datetime64(entries[position], "D").astype(np.int64)
            first_row = int(np.searchsorted(days, entry_day, "left"))  # the entry session, else the next own close
            unavailable = "entry_session_price_unavailable"
            if first_row == len(days) or days[first_row] - entry_day > _MAX_SESSION_SHIFT_DAYS or (
                    target is not None and days[first_row] >= np.datetime64(target, "D").astype(np.int64)):
                results.append((None, unavailable))
                continue
            start, entry_row = first_row + 1, first_row  # dates are unique on this path
            shifted = bool(days[first_row] != entry_day)
            fx_cutoff = _outcome_fx_cutoff(pd.Timestamp(int(days[first_row]), unit="D").date(), None)
        if entry_row < 0 or not np.isfinite(close[entry_row]) or close[entry_row] <= 0:
            results.append((None, unavailable))
            continue
        if target is None:
            results.append((None, "forward_price_window_not_matured"))
            continue
        entry = float(close[entry_row])
        if price_multiplier is not None:
            entry = _price_in_return_currency(
                entry, None if currencies is None else currencies[entry_row],
                pd.Timestamp(int(days[entry_row]), unit="D").date(), fx_cutoff, price_multiplier,
            )
        if entry is None:
            results.append((None, "entry_fx_unavailable"))
            continue
        target_day = np.datetime64(target, "D").astype(np.int64)
        low = max(int(np.searchsorted(days, target_day, "left")), start)
        end = max(int(np.searchsorted(days, target_day, "right")), start)
        if entries is not None and end == low and low > start and target_day - days[low - 1] <= _MAX_SESSION_SHIFT_DAYS:
            low, shifted = low - 1, True  # no own close on the exit session: the last own close inside the window
        first = int(np.searchsorted(flagged, first_row))
        if first < len(flagged) and flagged[first] < end:  # delisted inside the window
            terminal_day = days[flagged[first]]
            terminal = flagged[np.searchsorted(days[flagged], terminal_day, "right") - 1]
            results.append(_terminal_return(None if reported is None else reported[terminal], float(close[terminal]), entry))
        elif end - low != 1 or not (np.isfinite(close[low]) and close[low] > 0):
            results.append((None, "target_price_unavailable"))
        else:
            value, status = _target_return(
                float(close[low]), None if currencies is None else currencies[low],
                pd.Timestamp(int(days[low]), unit="D").date(), entry, None, price_multiplier,
            )
            results.append((value, "available_session_shifted" if shifted and status == "available" else status))
    return results


_LatestRows = tuple[pd.Index, np.ndarray, np.ndarray, np.ndarray]


def _latest_known_rows(
    instrument_ids: pd.Series, effective_at: pd.Series, known_at: pd.Series, cutoffs: Sequence[pd.Timestamp],
) -> _LatestRows:
    """Latest-known rows of every instrument at every cut-off, in one compiled call.

    A row is usable at a cut-off when its time-zone-aware ``known_at`` and its effective date are no later than
    it; the greatest (effective date, known_at) among them is the latest key.  Returns the instrument names
    (text, sorted), the row positions in (instrument, effective date, known_at, input) order, and per (instrument,
    cut-off) the first and last of those sorted positions holding the latest key (-1: no usable row).
    """

    effective = _map_repeated(effective_at, _date_ordinal).to_numpy(dtype=np.int64)
    known = _map_repeated(known_at, _stamp_ns).to_numpy(dtype=np.int64)
    usable = np.flatnonzero((effective != _MISSING) & (known != _MISSING))
    codes, names = pd.factorize(instrument_ids.astype(str).to_numpy()[usable], sort=True)
    order = np.lexsort((known[usable], effective[usable], codes))
    offsets = np.concatenate(([0], np.cumsum(np.bincount(codes, minlength=len(names))))).astype(np.int64)
    first, last = etf_kernels.latest_known_per_cutoff(
        effective[usable][order], known[usable][order], offsets,
        np.array([cutoff.date().toordinal() for cutoff in cutoffs], dtype=np.int64),
        np.array([cutoff.value for cutoff in cutoffs], dtype=np.int64),
    )
    return pd.Index(names, dtype=object), usable[order], first, last


def _latest_evidence(
    evidence: pd.DataFrame, picks: _LatestRows, active_ids: pd.Series, position: int,
) -> pd.DataFrame | str:
    """Latest evidence row of each active instrument at cut-off ``position``, sorted by instrument; else the reason.

    Tied latest rows must agree in every column except the key (instrument, effective date, known_at).
    """

    names, rows, first, last = picks
    codes = names.get_indexer(pd.Index(active_ids, dtype=object))
    found = np.sort(codes[codes >= 0])
    low, high = first[found, position], last[found, position]
    if not (high >= 0).any():
        return "point_in_time_evidence_unavailable"
    columns = [column for column in evidence.columns if column not in {"instrument_id", "_effective_date", "_known_at"}]
    for start, end in zip(low, high):
        if start < end and len(evidence.iloc[rows[start:end + 1]][columns].drop_duplicates()) > 1:
            return "point_in_time_evidence_has_ambiguous_latest_rows"
    if len(found) < len(active_ids) or (high < 0).any():
        return "point_in_time_evidence_incomplete_for_membership"
    latest = evidence.iloc[rows[high]]
    return latest.assign(instrument_id=latest["instrument_id"].astype(str))


def _point_in_time_costs(
    costs: pd.DataFrame, instrument_ids: Sequence[str], cutoffs: Sequence[pd.Timestamp],
) -> list[float | None]:
    """Round-trip cost of each (instrument, cut-off) query, all queries in one compiled call.

    Per instrument, the ``execution-cost-v1`` rows with a time-zone-aware ``known_at`` no later than the
    cut-off give the latest stamp; exactly one row at that stamp with a finite, non-negative number gives
    the cost, anything else ``None``.
    """

    stamps = _map_repeated(costs["known_at"], _stamp_ns).to_numpy(dtype=np.int64)
    keep = costs["cost_model_id"].astype(str).eq(COST_MODEL_ID).to_numpy() & (stamps != _MISSING)
    values = [float(item) if _finite(item) and float(item) >= 0 else math.nan
              for item in costs["round_trip_cost_bps"].astype(object).to_numpy()[keep]]
    codes, names = pd.factorize(costs["instrument_id"].astype(str).to_numpy()[keep])
    order = np.lexsort((stamps[keep], codes))
    offsets = np.concatenate(([0], np.cumsum(np.bincount(codes, minlength=len(names))))).astype(np.int64)
    found = etf_kernels.pit_cost_lookup(
        stamps[keep][order], np.array(values, dtype=float)[order], offsets,
        pd.Index(names).get_indexer(pd.Index(list(instrument_ids), dtype=object)).astype(np.int64),
        np.array([cutoff.value for cutoff in cutoffs], dtype=np.int64),
    )
    return [None if math.isnan(value) else float(value) for value in found]


_COMPARATOR_ORDER = [
    "decision_date", "net_return", "forward_window_start", "forward_window_end", "currency", "comparator_id", "return_basis",
]
_COMPARATOR_COLUMNS = set(_COMPARATOR_ORDER)


def _outcome_for_date(
    frame: pd.DataFrame, decision_date: str, entry: date | None, target: date | None, currency: str | None,
) -> float | None:
    """The comparator return of one decision date, only when its row is bound to the window of the stock return.

    A frame without the window columns (a cash table made before the execution delay) gives no comparator.
    """

    if entry is None or target is None or not _has_columns(frame, _COMPARATOR_COLUMNS) or frame["comparator_id"].nunique() != 1:
        return None
    rows = frame.loc[frame["decision_date"].astype(str).eq(str(decision_date))]
    if len(rows) != 1:
        return None
    row = rows.iloc[0]
    value = row["net_return"]
    if (
        _date_value(row["forward_window_start"]) != entry or _date_value(row["forward_window_end"]) != target
        or row["return_basis"] != "simple_total_return"
        or (currency is not None and row["currency"] != currency)
        or not _finite(value) or float(value) < -1.0
    ):
        return None
    return float(value)


def _frozen_config_hashes(
    policy: RankValidationPolicy,
    domain_path: str | Path,
    opportunity_path: str | Path,
) -> dict[str, str]:
    from etf_cockpit.analysis.decision.domains import load_domain_registry
    from etf_cockpit.analysis.decision.opportunity import load_opportunity_policy

    domain_registry = load_domain_registry(domain_path)
    opportunity_policy = load_opportunity_policy(opportunity_path)
    return {
        "decision_domains_v1": domain_registry.checksum,
        "decision_opportunity_v1": opportunity_policy.checksum,
        "decision_cutover_v1": policy.checksum,
    }


def _empty_replay(hashes: Mapping[str, str], versions: Mapping[str, str], reason: str) -> RankReplayReport:
    return RankReplayReport(
        pd.DataFrame(),
        "insufficient_evidence",
        (),
        dict(hashes),
        dict(versions),
        {"complete": False, "covered_decisions": 0, "requested_decisions": 0, "coverage_fraction": 0.0, "reasons": {}},
        reason,
    )


def _empty_validation(replay: RankReplayReport, holdout: tuple[str, ...], reason: str) -> RankValidationReport:
    return RankValidationReport(
        validation_id="",
        status="insufficient_evidence",
        development={},
        holdout={},
        holdout_decision_times=holdout,
        walk_forward_splits=pd.DataFrame(),
        pit_availability=dict(replay.pit_availability),
        replay_config_hashes=dict(replay.config_hashes),
        reason=reason,
    )


def _record_id_matches(record: Mapping[str, object]) -> bool:
    body = {key: value for key, value in record.items() if key != "record_id"}
    return record.get("record_id") == "rankpromo_" + hashlib.sha256(_canonical_json(body)).hexdigest()[:20]


def _valid_promotion_record(record: Mapping[str, object] | None) -> bool:
    if not isinstance(record, Mapping):
        return False
    pit = record.get("pit_availability")
    return bool(
        record.get("schema_version") == 2
        and _record_id_matches(record)
        and isinstance(record.get("record_id"), str)
        and bool(str(record.get("record_id")).strip())
        and isinstance(record.get("validation_id"), str)
        and bool(str(record.get("validation_id")).strip())
        and isinstance(record.get("selected_rank"), str)
        and bool(str(record.get("selected_rank")).strip())
        and record.get("status") in {"promoted", "baseline_champion"}
        and bool(str(record.get("rationale", "")).strip())
        and isinstance(pit, Mapping)
        and pit.get("complete") is True
        and _finite(pit.get("coverage_fraction"))
        and float(pit["coverage_fraction"]) == 1.0
        and _finite(record.get("incremental_ic"))
        and record.get("rank_authority") is True
    )


def _valid_stay_on_v3_record(record: Mapping[str, object] | None) -> bool:
    if not isinstance(record, Mapping):
        return False
    pit = record.get("pit_availability")
    return bool(
        record.get("schema_version") == 2
        and _record_id_matches(record)
        and record.get("status") == "stay_on_v3"
        and record.get("selected_rank") == "v3"
        and isinstance(record.get("record_id"), str)
        and bool(str(record.get("record_id")).strip())
        and isinstance(record.get("validation_id"), str)
        and bool(str(record.get("validation_id")).strip())
        and bool(str(record.get("reason", "")).strip())
        and bool(str(record.get("rationale", "")).strip())
        and isinstance(pit, Mapping)
        and record.get("rank_authority") is False
    )


def _decision_times(values: Sequence[datetime | date | str]) -> tuple[pd.Timestamp, ...]:
    result: list[pd.Timestamp] = []
    for value in values:
        timestamp = _aware_timestamp(value)
        if timestamp is None:
            raise ValueError("decision times must be timezone-aware")
        result.append(timestamp)
    if len(set(result)) != len(result):
        raise ValueError("decision times must be unique")
    return tuple(sorted(result))


def _aware_timestamp(value: object) -> pd.Timestamp | None:
    try:
        timestamp = pd.Timestamp(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if timestamp.tzinfo is None:
        return None
    return timestamp.tz_convert("UTC")


def _date_value(value: object) -> date | None:
    try:
        timestamp = pd.Timestamp(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return None if pd.isna(timestamp) else timestamp.date()


def _map_repeated(values: pd.Series, parse: Any) -> pd.Series:
    """``values.map(parse)`` with each distinct value parsed once: stored stamps and dates repeat for every instrument.

    The key keeps the type and time zone, so equal instants in different zones are parsed apart.
    A typed (non-object) column has one type and zone: its distinct values are found by codes, without a Python
    object per row; the results are the same values with the same inferred dtype.
    """

    if values.dtype != object and not isinstance(values.dtype, pd.CategoricalDtype):
        codes, uniques = pd.factorize(values, use_na_sentinel=False)
        parsed = pd.Series(uniques).map(parse)  # the same map, over the distinct values
        return pd.Series(parsed.array.take(codes), index=values.index, name=values.name)
    cache: dict[object, object] = {}

    def once(value: object) -> object:
        try:
            key = (type(value), value, getattr(value, "tzinfo", None))
            if key not in cache:
                cache[key] = parse(value)
            return cache[key]
        except TypeError:  # unhashable value
            return parse(value)

    return values.map(once)


def _optional_date_value(value: object) -> date | None:
    if value is None or value is pd.NaT or pd.isna(value):
        return None
    return _date_value(value)


def _positive_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("rank validation integer settings must be positive integers")
    return value


def _positive_number(value: object) -> float:
    if not _finite(value) or float(value) <= 0:
        raise ValueError("rank validation thresholds must be finite and positive")
    return float(value)


def _finite(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _float_or_none(value: object) -> float | None:
    return float(value) if _finite(value) else None


def _finite_or(value: object, default: float) -> float:
    return float(value) if _finite(value) else default


def _blank(value: object) -> bool:
    return (
        value is None or value is pd.NaT
        or (not isinstance(value, str) and pd.isna(value))
        or (isinstance(value, str) and value.strip() == "")
    )


def _true_flag(value: object) -> bool:
    return value is True or (isinstance(value, bool) and value) or str(value).casefold() == "true"


membership_flag_true = _true_flag  # the one completeness-flag parser (the service reads it too)


def _has_columns(frame: pd.DataFrame, columns: set[str]) -> bool:
    return isinstance(frame, pd.DataFrame) and columns.issubset(frame.columns)


def _mean_column(frame: pd.DataFrame, column: str) -> float | None:
    if column not in frame.columns:
        return None
    values = [float(value) for value in frame[column] if _finite(value)]
    return fmean(values) if values and len(values) == len(frame) else None


def _bucket_means(frame: pd.DataFrame, buckets: int) -> list[float]:
    if len(frame) < buckets * 2 or frame["score"].nunique() < buckets:
        return []
    ordered = frame.sort_values(["score", "instrument_id"], kind="stable").copy()
    ordered["bucket"] = pd.qcut(
        ordered["score"].rank(method="first"),
        q=buckets,
        labels=False,
        duplicates="drop",
    )
    means = ordered.groupby("bucket", observed=True)["net_return"].mean().sort_index()
    return [float(value) for value in means]


def _overlap_lag(decision_times: Sequence[object], holding_period_sessions: int) -> int:
    """Fallback without label windows: later decisions inside the holding period, by calendar days."""
    if holding_period_sessions <= 1 or len(decision_times) < 3:
        return 0
    parsed = sorted(ts for ts in (_aware_timestamp(item) for item in decision_times) if ts is not None)
    if len(parsed) < 3:
        return 0
    # Approximate calendar span of holding_period_sessions trading days (~7/5 calendar days per session).
    horizon_days = max(1.0, holding_period_sessions * (7.0 / 5.0))
    overlaps = 0
    for idx, ts in enumerate(parsed):
        limit = ts + pd.Timedelta(days=horizon_days)
        j = idx + 1
        while j < len(parsed) and parsed[j] < limit:
            j += 1
        overlaps = max(overlaps, j - idx - 1)
    if overlaps <= 0:
        return 0
    return min(overlaps, max(0, holding_period_sessions - 1), len(parsed) - 2)


def _decision_windows(rows: pd.DataFrame) -> dict[str, tuple[pd.Timestamp, pd.Timestamp]] | None:
    """Label window of each decision time (the union over its rows); None when the frame has no window columns."""

    if not {"forward_window_start", "forward_window_end"} <= set(rows.columns):
        return None
    frame = pd.DataFrame({
        "time": rows["decision_time"].astype(str),
        "start": pd.to_datetime(rows["forward_window_start"], errors="coerce", utc=True),
        "end": pd.to_datetime(rows["forward_window_end"], errors="coerce", utc=True),
    }).dropna()
    grouped = frame.groupby("time").agg(start=("start", "min"), end=("end", "max"))
    return {str(time): (row.start, row.end) for time, row in grouped.iterrows()}


def _overlap_count(windows: Sequence[tuple[pd.Timestamp, pd.Timestamp]]) -> int:
    """Largest number of later decisions whose window starts before this window ends (exact, T-D02 columns)."""

    ordered = sorted(windows)
    return max(
        (sum(1 for later in ordered[index + 1:] if later[0] < end) for index, (_, end) in enumerate(ordered)),
        default=0,
    )


def _overlap_stride(
    times: Sequence[object],
    windows: Mapping[str, tuple[pd.Timestamp, pd.Timestamp]] | None,
    holding_period_sessions: int,
) -> tuple[int, str]:
    """Stride of the non-overlapping decisions: exact from the label windows, else the calendar approximation."""

    keys = [str(item) for item in times]
    if windows is not None and all(key in windows for key in keys):
        return _overlap_count([windows[key] for key in keys]) + 1, "exact_windows"
    return _overlap_lag(times, holding_period_sessions) + 1, "calendar_approximation"


def _t_value(
    values: Sequence[float],
    times: Sequence[object],
    windows: Mapping[str, tuple[pd.Timestamp, pd.Timestamp]] | None,
    holding_period_sessions: int,
) -> float | None:
    stride, _ = _overlap_stride(times, windows, holding_period_sessions)
    result = mean_inference(values, stride=stride)
    return result.t_statistic() if result.status == "available" else None


def _turnover(rows: pd.DataFrame, top_n: int) -> list[float]:
    previous: dict[str, float] | None = None
    turnover: list[float] = []
    for _, group in rows.groupby("decision_time", sort=True):
        valid = group.loc[group["score"].map(_finite)].sort_values(
            ["score", "instrument_id"], ascending=[False, True], kind="stable"
        )
        selected = valid.head(min(top_n, len(valid)))
        current = {str(item): 1.0 / len(selected) for item in selected["instrument_id"]} if len(selected) else {}
        if previous is not None:
            turnover.append(0.5 * math.fsum(abs(current.get(item, 0.0) - previous.get(item, 0.0)) for item in set(current) | set(previous)))
        previous = current
    return turnover


def _split_periods(values: Sequence[str], count: int) -> list[list[str]]:
    if len(values) < count:
        return []
    return [list(values[index * len(values) // count : (index + 1) * len(values) // count]) for index in range(count)]


def _metric_available(metrics: Mapping[str, object]) -> bool:
    return metrics.get("status") == "available" and _finite(metrics.get("net_return_mean"))


def _normalise_lf(content: bytes) -> bytes:
    return content.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def _canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


# ---------------------------------------------------------------------------
# Stored-data runner support (DA-005 safe point)
#
# Everything below turns *stored* point-in-time inputs into the replay inputs
# above and renders a report.  Nothing here writes settings, champion state or
# promotion records; missing history is reported, never filled.
# ---------------------------------------------------------------------------

_MOMENTUM_HORIZONS = (20, 60, 120, 180)
_MOMENTUM_WEIGHTS = (0.15, 0.35, 0.35, 0.15)
_RISK_WINDOW_SESSIONS = 60
_MAX_PRICE_STALENESS_DAYS = 7
_HOLDOUT_FRACTION = 0.25
_RESEARCH_RANKERS = {
    "momentum": RankerSpec("research-momentum-v1", {"momentum": 1.0}),
    "low_risk": RankerSpec("research-low-risk-v1", {"risk": 1.0}),
    "momentum_low_risk": RankerSpec("research-momentum-low-risk-v1", {"momentum": 0.5, "risk": 0.5}),
}


def lookback_sessions_required() -> int:
    """Adjusted-close observations needed for every momentum horizon plus the risk window."""

    return max(max(_MOMENTUM_HORIZONS), _RISK_WINDOW_SESSIONS) + 1


def _session_end(value: object) -> pd.Timestamp | None:
    day = _date_value(value)
    if day is None:
        return None
    return pd.Timestamp(day, tz="UTC") + pd.Timedelta(hours=23, minutes=59, seconds=59)


def with_price_stamps(prices: pd.DataFrame) -> pd.DataFrame:
    """Return prices carrying ``known_at``; a missing column stays unverifiable.

    A stored close table without a knowledge timestamp may have been downloaded
    or revised long after its session date, so no timestamp is ever derived from
    the session date.  Rows without a verifiable ``known_at`` never enter a
    cutoff; ``price_knowledge_gap`` names the reason.  A frame that has the
    column is returned itself, not copied: callers must not change it.
    """

    return prices if "known_at" in prices.columns else prices.assign(known_at=None)


def price_knowledge_gap(prices: pd.DataFrame) -> str | None:
    """Reason the stored prices cannot support point-in-time use, else ``None``."""

    if not _has_columns(prices, {"known_at"}):
        return "stored prices carry no known_at column; knowledge time is not verifiable"
    if not any(_aware_timestamp(item) is not None for item in prices["known_at"]):
        return "no stored price row has a verifiable timezone-aware known_at"
    return None


_COVERAGE_SLACK_DAYS = 7


def window_coverage(prices: pd.DataFrame, years: int, *, end: date | None = None) -> dict[str, object]:
    """Whether stored history spans the requested duration, with the actual coverage.

    Sufficient only when the first stored session is within a week of the
    requested start (weekend/holiday slack) and the first window session still
    has the full indicator lookback behind it.
    """

    if not _has_columns(prices, {"instrument_id", "date"}) or prices.empty:
        return {"requested_years": years, "sufficient": False, "reason": "stored_prices_unavailable"}
    sessions = sorted(set(_map_repeated(prices["date"], _date_value).dropna()))
    if not sessions:
        return {"requested_years": years, "sufficient": False, "reason": "stored_prices_unavailable"}
    last = end or sessions[-1]
    first_wanted = (pd.Timestamp(last) - pd.DateOffset(years=years)).date()
    candidates = [item for item in sessions if first_wanted < item <= last]
    coverage: dict[str, object] = {
        "requested_years": years,
        "requested_start": first_wanted.isoformat(),
        "first_stored_session": sessions[0].isoformat(),
        "last_stored_session": last.isoformat(),
        "covered_years": round((last - sessions[0]).days / 365.25, 2),
        "sufficient": True,
        "reason": None,
    }
    if (sessions[0] - first_wanted).days > _COVERAGE_SLACK_DAYS or not candidates:
        coverage.update(sufficient=False, reason="stored_history_shorter_than_requested_duration")
    elif sessions.index(candidates[0]) + 1 < lookback_sessions_required():
        coverage.update(sufficient=False, reason="indicator_lookback_precedes_stored_history")
    return coverage


def window_decision_times(
    prices: pd.DataFrame,
    years: int,
    *,
    step_sessions: int,
    holding_period_sessions: int,
    execution_delay_sessions: int,
    end: date | None = None,
) -> tuple[tuple[str, ...], dict[str, str]]:
    """Non-overlapping decision times for the last ``years`` years, plus excluded dates.

    Dates lacking the full indicator lookback, or whose forward window has not
    matured, are returned in the reason mapping instead of being included.
    """

    if not _has_columns(prices, {"instrument_id", "date"}) or prices.empty:
        return (), {"window": "stored_prices_unavailable"}
    sessions = sorted(set(_map_repeated(prices["date"], _date_value).dropna()))
    if not sessions:
        return (), {"window": "stored_prices_unavailable"}
    last = end or sessions[-1]
    first_wanted = (pd.Timestamp(last) - pd.DateOffset(years=years)).date()
    needed = lookback_sessions_required()
    times: list[str] = []
    excluded: dict[str, str] = {}
    candidates = [item for item in sessions if first_wanted < item <= last]
    position_of = {item: index for index, item in enumerate(sessions)}
    for index in range(0, len(candidates), step_sessions):
        day = candidates[index]
        position = position_of[day]
        text = _session_end(day).isoformat().replace("+00:00", "Z")
        if position + 1 < needed:
            excluded[text] = "insufficient_price_history_for_indicator_lookback"
        elif len(sessions) - position - 1 < holding_period_sessions + execution_delay_sessions:
            excluded[text] = "forward_window_not_matured"
        else:
            times.append(text)
    return tuple(times), excluded


def _cutoff_text(cutoff: pd.Timestamp) -> str:
    return cutoff.isoformat().replace("+00:00", "Z")


def _latest_price_rows(
    group: pd.DataFrame, value_columns: Sequence[str] = ("_close",),
) -> pd.DataFrame | None:
    """Latest-known row per session date; ``None`` when tied latest rows disagree."""

    ordered = group.sort_values(["_date", "_known"], kind="stable")
    latest = ordered.loc[ordered["_known"].eq(ordered.groupby("_date")["_known"].transform("max"))]
    if latest.groupby("_date")[list(value_columns)].nunique(dropna=False).gt(1).any(axis=None):
        return None
    return latest.drop_duplicates("_date", keep="last")


_KERNEL_REASONS = {3: "invalid_price_rows", 4: "insufficient_price_history", 5: "stale_last_close"}
_MISSING = np.iinfo(np.int64).min  # not None: pandas turns ints mixed with None into float64, which drops nanoseconds


def _date_ordinal(value: object) -> int:
    day = _date_value(value)
    return _MISSING if day is None else day.toordinal()


def _stamp_ns(value: object) -> int:
    stamp = _aware_timestamp(value)
    return _MISSING if stamp is None else stamp.value


def _unsorted_series_evidence(
    group: pd.DataFrame, cutoff: pd.Timestamp, needed: int,
) -> str | tuple[list[float], float] | None:
    """One instrument at one cut-off from its rows known then (a revision or late stamp: not a prefix of its rows)."""

    from etf_cockpit.features.momentum import momentum
    from etf_cockpit.features.returns import daily_log_returns
    from etf_cockpit.features.volatility import realised_volatility

    known = group.loc[group["_known"].le(cutoff) & group["_date"].map(lambda value: value <= cutoff.date())]
    if known.empty:
        return None
    series = _latest_price_rows(known)
    if series is None:
        return "conflicting_price_rows"
    close_vals = series["_close"].to_numpy(dtype=float, na_value=np.nan)
    if not (np.isfinite(close_vals) & (close_vals > 0.0)).all():
        return "invalid_price_rows"
    if len(series) < needed:
        return "insufficient_price_history"
    if (cutoff.date() - series["_date"].iloc[-1]).days > _MAX_PRICE_STALENESS_DAYS:
        return "stale_last_close"
    close = series.set_index("_date")["_close"].astype(float)
    moves = [float(momentum(close, horizon).iloc[-1]) for horizon in _MOMENTUM_HORIZONS]
    return moves, float(realised_volatility(daily_log_returns(close), _RISK_WINDOW_SESSIONS).iloc[-1])


def price_momentum_risk_evidence(
    prices: pd.DataFrame,
    decision_times: Sequence[datetime | date | str],
    *,
    population: Mapping[str, frozenset[str]] | None = None,
) -> tuple[pd.DataFrame, dict[str, dict[str, str]]]:
    """Point-in-time momentum and risk scores from stored adjusted closes.

    Momentum reuses the canonical 20/60/120/180-session weighted log-return and
    risk the canonical annualised realised volatility.  Scores are
    cross-sectional percentile ranks at each cutoff (risk inverted so a higher
    score means lower risk).  Instruments without the full lookback or with a
    stale last close get a row without scores at that cutoff and are listed per cutoff; nothing is filled.
    With ``population`` (cut-off text -> member ids) the percentile ranks run over the members of that cut-off only,
    and a cut-off without an entry gets no rows.

    Both indicators are causal, so each is computed once over all rows of an
    instrument and read at its last row known at the cut-off.  The compiled
    kernel finds that row when the known rows are a prefix of the instrument's
    rows; otherwise the instrument is evaluated from its rows known at that cut-off.
    """

    from etf_cockpit.features.momentum import momentum
    from etf_cockpit.features.returns import daily_log_returns
    from etf_cockpit.features.volatility import realised_volatility

    columns = ["instrument_id", "effective_at", "known_at", "quality_score", "value_score",
               "v3_score", "momentum_score", "risk_score", "momentum_raw", "volatility_raw"]
    skipped: dict[str, dict[str, str]] = {}
    if not _has_columns(prices, {"instrument_id", "date", "adjusted_close"}):
        return pd.DataFrame(columns=columns), skipped
    frame = with_price_stamps(prices)
    if price_knowledge_gap(frame) is not None:
        return pd.DataFrame(columns=columns), {
            _cutoff_text(item): {"all_instruments": "price_known_at_unverifiable"}
            for item in _decision_times(decision_times)
        }
    cutoffs = _decision_times(decision_times)
    days = _map_repeated(frame["date"], _date_ordinal).to_numpy(dtype=np.int64)
    stamps = _map_repeated(frame["known_at"], _stamp_ns).to_numpy(dtype=np.int64)
    # Invalid closes stay in so conflict detection sees them; selected invalid evidence fails closed below.
    keep = (days != _MISSING) & (stamps != _MISSING)  # arrays only: no copy of the whole frame
    codes, names = pd.factorize(frame["instrument_id"].astype(str).to_numpy()[keep], sort=True)
    day, stamp = days[keep], stamps[keep]
    numeric = pd.to_numeric(frame["adjusted_close"], errors="coerce")
    close = numeric.to_numpy(dtype=float, na_value=np.nan)[keep]
    order = np.lexsort((stamp, day, codes))
    offsets = np.concatenate(([0], np.cumsum(np.bincount(codes, minlength=len(names))))).astype(np.int64)
    needed = lookback_sessions_required()
    entry, status = etf_kernels.momentum_risk_at_cutoffs(
        day[order], stamp[order], close[order], offsets,
        np.array([cutoff.date().toordinal() for cutoff in cutoffs], dtype=np.int64),
        np.array([cutoff.value for cutoff in cutoffs], dtype=np.int64),
        needed, _MAX_PRICE_STALENESS_DAYS,
    )
    flat = pd.Series(close[order])
    with np.errstate(divide="ignore", invalid="ignore"):  # bad closes outside a read window are never read
        # momentum crosses instruments only at rows without the full lookback, which are never read
        moves = np.column_stack([momentum(flat, horizon).to_numpy() for horizon in _MOMENTUM_HORIZONS])
        returns = daily_log_returns(flat)
    returns.iloc[offsets[:-1]] = np.nan  # an instrument's first return has no earlier close of its own
    vols = realised_volatility(returns, _RISK_WINDOW_SESSIONS, offsets=offsets).to_numpy()
    unsorted: dict[int, pd.DataFrame] = {}
    if (status == 2).any():
        mask = np.isin(codes, np.flatnonzero((status == 2).any(axis=1)))
        where = np.flatnonzero(keep)[mask]
        rows = pd.DataFrame({
            "_date": frame["date"].iloc[where].map(_date_value).to_numpy(),
            "_known": frame["known_at"].iloc[where].map(_aware_timestamp).to_numpy(),
            "_close": numeric.iloc[where].to_numpy(),
        })
        unsorted = {int(code): group for code, group in rows.groupby(codes[mask], sort=False)}
    records: list[dict[str, object]] = []
    for position, cutoff in enumerate(cutoffs):
        text = cutoff.isoformat().replace("+00:00", "Z")
        cross: list[dict[str, object]] = []
        reasons: dict[str, str] = {}
        for code, instrument in enumerate(names):
            kind = int(status[code, position])
            if kind == 1:
                continue
            result: str | tuple[list[float], float] | None
            if kind == 0:
                row = int(entry[code, position])
                result = [float(item) for item in moves[row]], float(vols[row])
            elif kind == 2:
                result = _unsorted_series_evidence(unsorted[code], cutoff, needed)
            else:
                result = _KERNEL_REASONS[kind]
            if result is None:
                continue
            if isinstance(result, str):
                reasons[instrument] = result
                continue
            values, vol = result
            if not all(math.isfinite(item) for item in (*values, vol)):
                reasons[instrument] = "non_finite_indicator"
                continue
            cross.append(
                {
                    "instrument_id": instrument,
                    "momentum_raw": math.fsum(w * m for w, m in zip(_MOMENTUM_WEIGHTS, values)),
                    "volatility_raw": vol,
                }
            )
        if reasons:
            skipped[text] = reasons
        members = None
        if population is not None:
            members = population.get(text)
            if members is None:
                continue
            cross = [row for row in cross if row["instrument_id"] in members]
        scored = pd.DataFrame(cross, columns=["instrument_id", "momentum_raw", "volatility_raw"])
        scored["momentum_score"] = scored["momentum_raw"].rank(method="average", pct=True)
        scored["risk_score"] = 1.0 - scored["volatility_raw"].rank(method="average", pct=True) + 1.0 / max(len(scored), 1)
        # X-04: a skipped instrument gets a row without scores, so the replay never reaches back to its row of an
        # earlier cut-off; with a population only its members get one
        unscored = pd.DataFrame({"instrument_id": sorted(reasons if members is None else set(reasons) & members)})
        unscored = unscored.reindex(columns=scored.columns)
        block = unscored if scored.empty else scored if unscored.empty else pd.concat([scored, unscored], ignore_index=True)
        if block.empty:
            continue
        block["effective_at"] = text
        block["known_at"] = text
        block["quality_score"] = float("nan")
        block["value_score"] = float("nan")
        block["v3_score"] = float("nan")
        records.extend(block.to_dict("records"))
    return pd.DataFrame.from_records(records, columns=columns), skipped


def attach_fundamental_evidence(
    price_evidence: pd.DataFrame,
    fundamentals: pd.DataFrame,
    score_columns: Sequence[str] = ("quality_score", "value_score", "v3_score"),
    *,
    max_age_days: int | None = None,
) -> pd.DataFrame:
    """Attach supplied quality/value/v3 scores to each cutoff using only rows known by it.

    ``fundamentals`` needs ``instrument_id``, ``effective_at``, ``known_at`` and
    the score columns (default quality, value and v3; ``score_columns`` names
    others).  Instruments with no row known by the cutoff keep NaN, so the
    fundamental rankers report that date as insufficient.  Tied latest rows
    that disagree are a conflict: the instrument keeps NaN and is listed per
    cutoff in ``result.attrs["fundamental_conflicts"]``; agreeing ties collapse.
    When a maximum age is supplied, each score expires using its own
    ``<score>_as_of`` date when present, else the row's effective date.
    """

    score_columns = list(score_columns)
    required = {"instrument_id", "effective_at", "known_at", *score_columns}
    result = price_evidence.copy()
    if not _has_columns(fundamentals, required) or result.empty:
        return result
    funds = fundamentals.assign(instrument_id=fundamentals["instrument_id"].astype(str))
    groups = [
        (cutoff_text, group, cutoff)
        for cutoff_text, group in result.groupby("known_at", sort=False)
        if (cutoff := _aware_timestamp(cutoff_text)) is not None
    ]
    names, rows, first, last = _latest_known_rows(
        funds["instrument_id"], funds["effective_at"], funds["known_at"], [cutoff for _, _, cutoff in groups]
    )
    conflicts: dict[str, list[str]] = {}
    compare_columns = score_columns + [
        f"{column}_as_of" for column in score_columns
        if max_age_days is not None and f"{column}_as_of" in funds
    ]
    for position, (cutoff_text, group, cutoff) in enumerate(groups):
        found = np.flatnonzero(last[:, position] >= 0)
        if not len(found):
            continue
        chosen: list[int] = []
        for code in found:  # sorted by instrument
            start, end = first[code, position], last[code, position]
            tied = funds.iloc[rows[start:end + 1]][compare_columns] if start < end else None
            if tied is not None:
                tied = tied.assign(**{column: pd.to_numeric(tied[column], errors="coerce") for column in score_columns})
            if tied is not None and len(tied.drop_duplicates()) > 1:
                conflicts.setdefault(str(cutoff_text), []).append(str(names[code]))
                continue
            chosen.append(rows[end])
        by_instrument = funds.iloc[chosen].set_index("instrument_id")
        instrument_ids = group["instrument_id"].astype(str)
        for column in score_columns:
            values = pd.to_numeric(instrument_ids.map(by_instrument[column]), errors="coerce")
            if max_age_days is not None:
                date_column = f"{column}_as_of" if f"{column}_as_of" in by_instrument else "effective_at"
                as_of = pd.to_datetime(instrument_ids.map(by_instrument[date_column]), errors="coerce", utc=True, format="mixed")
                age = (cutoff.normalize() - as_of.dt.normalize()).dt.days
                values = values.where(age.between(0, max_age_days))
            result.loc[group.index, column] = values
    result.attrs["fundamental_conflicts"] = conflicts
    return result


def research_policy(policy: RankValidationPolicy, *, fundamentals: bool) -> RankValidationPolicy:
    """Policy copy limited to the rankers whose inputs the runner can supply.

    Without PIT fundamentals only the price-derived research rankers run; with
    them the frozen QV/QVM/v3/challenger set runs.  The policy file is untouched.
    """

    from dataclasses import replace

    return replace(policy, rankers=dict(policy.rankers) if fundamentals else dict(_RESEARCH_RANKERS))


def forward_comparator_frame(
    prices: pd.DataFrame,
    instrument_id: str,
    decision_times: Sequence[datetime | date | str],
    holding_period_sessions: int,
    *,
    execution_delay_sessions: int,
    price_multiplier: PriceMultiplier | None = None,
) -> pd.DataFrame:
    """Forward holding-period returns of one stored instrument (benchmark comparator), bound to their window.

    Each row carries the entry and exit session of its return: the replay uses the row only when they equal the
    window of the stock return it is compared with.
    """

    rows: list[dict[str, object]] = []
    if _has_columns(prices, {"instrument_id", "date", "adjusted_close"}):
        cutoffs = _decision_times(decision_times)
        dates = _map_repeated(prices["date"], _date_value)
        sessions = sorted(set(dates.dropna()))  # the sessions count those of all instruments
        windows = [_window_sessions(sessions, cutoff, execution_delay_sessions, holding_period_sessions) for cutoff in cutoffs]
        own = prices["instrument_id"].astype(str).eq(str(instrument_id)).to_numpy()
        frame = with_price_stamps(prices.loc[own]).assign(_date=dates.to_numpy()[own])
        returns = _forward_returns(
            frame, cutoffs, [target for _, target in windows], entries=[entry for entry, _ in windows],
            price_multiplier=price_multiplier,
        )
        entry_currency = dict(zip(frame["_date"], frame["currency"])) if "currency" in frame else {}
        for cutoff, (entry, target), (value, status) in zip(cutoffs, windows, returns):
            if value is not None and status.startswith("available"):
                rows.append({
                    "decision_date": cutoff.date().isoformat(), "net_return": float(value),
                    "forward_window_start": entry.isoformat(), "forward_window_end": target.isoformat(),
                    "currency": "EUR" if price_multiplier is not None else entry_currency.get(entry),
                    "comparator_id": str(instrument_id), "return_basis": "simple_total_return",
                })
    return pd.DataFrame(rows, columns=_COMPARATOR_ORDER)


def fixed_terminal_holdout(
    decision_times: Sequence[datetime | date | str],
    *,
    fraction: float = _HOLDOUT_FRACTION,
) -> tuple[str, ...]:
    """Terminal holdout fixed from the *requested* decision dates, before any replay.

    Neither prices, outcomes nor replay coverage are inspected, so the boundary
    cannot move with held-out evidence availability.
    """

    times = sorted(_cutoff_text(item) for item in _decision_times(decision_times))
    count = max(1, math.ceil(len(times) * fraction))
    return tuple(times[-count:]) if len(times) > count else ()


def run_stored_rank_validation(
    evidence: pd.DataFrame,
    memberships: pd.DataFrame,
    prices: pd.DataFrame,
    costs: pd.DataFrame,
    benchmark_returns: pd.DataFrame,
    cash_returns: pd.DataFrame,
    decision_times: Sequence[datetime | date | str],
    *,
    policy: RankValidationPolicy,
    holdout_fraction: float = _HOLDOUT_FRACTION,
    inputs: ReplayInputs | None = None,
    holdout_release: Collection[str] | None = None,
) -> tuple[RankReplayReport, RankValidationReport]:
    """Fix the holdout from requested dates, then replay and validate.

    A terminal holdout date the replay could not cover stays in the holdout and
    makes the validation insufficient; the boundary never moves to covered dates.
    ``inputs`` shares the parsed memberships/prices/costs between the replays of
    one window; it must be built from these frames (prices carrying ``known_at``).
    """

    holdout = fixed_terminal_holdout(decision_times, fraction=holdout_fraction)
    # replay and evaluation only read the frame (each copies what it changes): no full copy per replay
    stamped = prices if "known_at" in prices.columns else with_price_stamps(prices)
    inputs = inputs or ReplayInputs(memberships, stamped, costs)
    replay = replay_rank_panel(
        evidence, memberships, stamped, costs, benchmark_returns, cash_returns,
        decision_times, policy=policy, inputs=inputs,
    )
    if not holdout:
        return replay, _empty_validation(
            replay, (), "no terminal holdout window can be fixed from the requested decision dates"
        )
    covered = (
        set(replay.rows["decision_time"].dropna().astype(str))
        if not replay.rows.empty and "decision_time" in replay.rows.columns
        else set()
    )
    missing = sorted(set(holdout) - covered)
    if missing:
        return replay, _empty_validation(
            replay, holdout, f"terminal holdout dates without replay evidence: {', '.join(missing)}"
        )
    return replay, evaluate_rank_validation(
        replay, holdout_decision_times=holdout, prices=stamped, policy=policy, inputs=inputs,
        holdout_release=holdout_release,
    )


def champion_monitoring_registration(monitoring: Mapping[str, object]) -> dict[str, object]:
    """JSON-safe monitoring registration record built from ``monitor_champion_rank`` output.

    Nothing is persisted here: the record is returned for a reviewed lifecycle
    step to store.  ``persisted`` and ``retired`` are always False.
    """

    drift = monitoring.get("drift")
    performance = monitoring.get("performance")
    return {
        "schema_version": 1,
        "model_id": str(monitoring.get("model_id", "")),
        "promotion_record_id": str(monitoring.get("promotion_record_id", "")),
        "validation_id": str(monitoring.get("validation_id", "")),
        "drift_status": str(getattr(drift, "status", "unavailable")),
        "performance_status": str(getattr(performance, "status", "unavailable")),
        "retirement_state": str(monitoring.get("retirement_state", "review_required")),
        "retirement_requires_reviewer": bool(monitoring.get("retirement_requires_reviewer", True)),
        "persisted": False,
        "retired": False,
        "execution_allowed": False,
    }


def decision_doc_entry(promotion_record: Mapping[str, object]) -> str:
    """Markdown decision-record text for the decision doc; returned, never written."""

    pit = promotion_record.get("pit_availability")
    coverage = pit.get("coverage_fraction") if isinstance(pit, Mapping) else None
    lines = [
        f"### Rank decision {promotion_record.get('record_id', 'unrecorded')}",
        f"- Validation id: {promotion_record.get('validation_id') or 'unavailable'}",
        f"- Status: {promotion_record.get('status', 'unavailable')}; selected rank: {promotion_record.get('selected_rank', 'v3')}",
        f"- Reason: {promotion_record.get('reason', 'unavailable')}",
        f"- Rationale: {promotion_record.get('rationale', 'unavailable')}",
        f"- PIT coverage fraction: {coverage if coverage is not None else 'unavailable'}",
        f"- Incremental IC vs QV: {promotion_record.get('incremental_ic')}",
        f"- rank_authority: {promotion_record.get('rank_authority') is True}; execution_allowed: false",
    ]
    return "\n".join(lines) + "\n"


def cutover_consumer_evidence(
    rank_scores: Mapping[str, Mapping[str, object]],
    *,
    promotion_record: Mapping[str, object] | None = None,
    cutover_enabled: bool | None = None,
) -> dict[str, dict[str, object]]:
    """Per-consumer routing outcome (rank used plus the v3 comparator) for audit."""

    return {
        consumer: route_consumer_rank(
            consumer,
            rank_scores.get(consumer, {}),
            promotion_record=promotion_record,
            cutover_enabled=cutover_enabled,
        )
        for consumer in sorted(_CUTOVER_CONSUMERS)
    }


_REPORT_METRIC_KEYS = (
    "status", "reason", "decision_count", "top_return_unavailable_dates", "duplicate_instrument_dates", "rank_ic_count", "benchmark_decision_count", "cash_decision_count",
    "instrument_observation_count", "rank_ic_mean", "rank_ic_t",
    "rank_ic_mde", "rank_ic_ci", "rank_ic_positive_fraction", "top_net_return_mean", "bottom_net_return_mean", "benchmark_net_mean",
    "cash_net_mean", "excess_vs_benchmark", "excess_vs_cash", "top_minus_bottom_mean", "top_minus_bottom_t",
    "top_minus_bottom_status", "investable_long_only",
    "decile_monotonicity_fraction", "quintile_monotonicity_fraction", "turnover_mean",
)


def _mean_bucket_path(paths: Sequence[Sequence[float]]) -> list[float]:
    usable = [list(path) for path in paths if path]
    if not usable or len({len(path) for path in usable}) != 1:
        return []
    return [fmean(values) for values in zip(*usable)]


def _report_metrics(metrics: Mapping[str, object]) -> dict[str, object]:
    entry = {key: metrics.get(key) for key in _REPORT_METRIC_KEYS if key in metrics}
    entry["mean_decile_net_returns"] = _mean_bucket_path(metrics.get("decile_paths") or [])
    for key in ("sector_neutral", "size_neutral", "factor_attribution"):
        value = metrics.get(key)
        entry[key] = value.get("status", "unavailable") if isinstance(value, Mapping) else "unavailable"
    return entry


def rank_validation_report_dict(
    replay: RankReplayReport,
    validation: RankValidationReport,
    *,
    label: str,
    requested_decision_times: Sequence[str],
    excluded_decision_times: Mapping[str, str],
) -> dict[str, object]:
    """JSON-safe report: rank-IC, deciles, Top/Bottom net of cost, holdout kept separate.

    The report never carries a promotion record and never sets ``rank_authority``.
    """

    insufficient = {**dict(excluded_decision_times), **dict(replay.pit_availability.get("reasons", {}))}
    return {
        "label": label,
        "status": validation.status,
        "reason": validation.reason or replay.reason,
        "validation_id": validation.validation_id or None,
        "requested_decision_times": list(requested_decision_times),
        "covered_decisions": replay.pit_availability.get("covered_decisions", 0),
        "coverage_fraction": replay.pit_availability.get("coverage_fraction", 0.0),
        "insufficient_windows": insufficient,
        "holdout_decision_times": list(validation.holdout_decision_times),
        "config_hashes": dict(validation.replay_config_hashes or replay.config_hashes),
        "development": {name: _report_metrics(item) for name, item in validation.development.items()},
        "holdout": {name: _report_metrics(item) for name, item in validation.holdout.items()},
        "promotion_applied": False,
        "rank_authority": False,
        "execution_allowed": False,
    }


__all__ = [
    "RankCutover",
    "RankReplayReport",
    "RankValidationPolicy",
    "RankValidationReport",
    "RankerSpec",
    "evaluate_rank_validation",
    "load_rank_validation_policy",
    "metric_rank_authority_record",
    "monitor_champion_rank",
    "promotion_decision",
    "rank_validation_metrics",
    "replay_rank_panel",
    "resolve_rank_cutover",
    "route_consumer_rank",
    "route_ranked_frame",
    "select_challenger",
    "attach_fundamental_evidence",
    "champion_monitoring_registration",
    "composite_percentile",
    "value_challengers",
    "value_dependence",
    "cutover_consumer_evidence",
    "decision_doc_entry",
    "fixed_terminal_holdout",
    "forward_comparator_frame",
    "active_members",
    "lookback_sessions_required",
    "membership_flag_true",
    "price_knowledge_gap",
    "price_momentum_risk_evidence",
    "rank_validation_report_dict",
    "research_policy",
    "run_stored_rank_validation",
    "window_coverage",
    "window_decision_times",
    "with_price_stamps",
]
