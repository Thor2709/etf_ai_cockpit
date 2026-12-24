"""Historical score backfill: the canonical score recomputed as of past sessions, point-in-time (application; ADR-0002).

For each historical session the real score engine runs on the data known at that session (prices up to the session,
FX known by its close, stock fundamentals through their own known-at gate). The score is written to the separate backfill
store (``data/derived/score_history_backfill.parquet``), never to the live published history, with full snapshot lineage and
a ``historical_backfill`` provenance label. Any term that has no point-in-time source is unavailable with its reason (the
engine's own fail-closed behaviour), never zero-filled, reweighted or read as of today.

Only the deterministic baseline return quantiles are recomputed from as-of prices, without calibration, for friction/cost inputs.
Withheld on purpose (no known-at in the stores): stored forecasts, TimesFM/Toto and calibration, the stored backtest trust, the cash-curve
comparison, ETF holdings without knowledge times, PRIIPS KIDs, configured ETF product-quality metadata, stored news counts and the trade-candidate
report. Listing membership is selected as known at each session; missing history is reported explicitly.
"""

from __future__ import annotations

import hashlib
import json
import os
import pickle
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa

from etf_cockpit.application.feature_service import FeatureService
from etf_cockpit.analysis.stock_universe import with_as_traded_factors
from etf_cockpit.data.replay_membership import (
    DELISTING_UNVERIFIED_STATUS, ETF_UNIVERSE_CAVEAT, ListingHistory, MAX_STALE_BUSINESS_DAYS, MEMBERSHIP_POLICY,
    OBSERVED_TRADING_COLUMNS, OBSERVED_TRADING_STATUS, STRICT_MODE, SURVIVORSHIP_MODES, delisting_unverified_instruments,
    unverified_instruments,
)
from etf_cockpit.application.reference_context import (
    _benchmark_reference_snapshot_inputs,
    _reference_context_from_inputs,
)
from etf_cockpit.core.config import AppConfig, load_config
from etf_cockpit.core.values import finite_float_or_none
from etf_cockpit.core.versioning import build_version_registry
from etf_cockpit.data import duckdb_store
from etf_cockpit.data.duckdb_store import load_prices
from etf_cockpit.data.fx_data import fx_cross_rate_memo, fx_rates_for_prices, fx_run_memo
from etf_cockpit.data.import_pipeline import reconstructed_price_availability
from etf_cockpit.data.reference_data import load_reference_dataset
from etf_cockpit.data.score_history_backfill import (
    BACKFILL_PROVENANCE,
    FORWARD_PROVENANCE,
    STORE_PROVENANCES,
    backfill_history_path,
    load_backfill_eligibility,
    load_backfill_manifest,
    load_backfill_score_history,
    run_content_hash,
    write_backfill_store,
)
from etf_cockpit.data.trust_artifacts import build_score_history_frame
from etf_cockpit.data.validation import validate_prices
from etf_cockpit.features.crowding import build_correlation_clusters, correlation_matrix
from etf_cockpit.features.feature_pipeline import eur_basis_prices, latest_features
from etf_cockpit.features.regime import build_benchmark_attribution_lookup, build_market_regime, build_portfolio_fit_lookup
from etf_cockpit.core.types import DataQualityReport, ForecastResult
from etf_cockpit.models.baseline_models import baseline_forecast
from etf_cockpit.models.forecast_scores import PRIMARY_MODEL_HORIZON_DAYS
from etf_cockpit.signals.canonical_scoring import load_score_policy, policy_snapshot
from etf_cockpit.signals.signal_pipeline import BASELINE_MODEL_VERSION, generate_signals
from etf_cockpit.signals.simple_scores import (
    AsOfScoreSources,
    SimpleInstrumentScore,
    build_universe_simple_scores,
    rank_and_finalize_scores,
    simple_scoreboard_frame,
)
from etf_cockpit.portfolio.paper_bots_execution import EXECUTION_CONFIG_PATH, _config_file, load_execution_config
from etf_cockpit.portfolio.valuation import PAPER_BENCHMARK_CALENDAR, expected_session_dates

PIT_POLICY_VERSION = "pit_score_backfill.v3"
CALENDAR_INSTRUMENT_ID = "VWCE"  # the benchmark calendar defines the sessions (as in the paper bots)
DEFAULT_EVERY_SESSIONS = 5  # weekly
CHECKPOINT_RUNS = 20  # persist the store after this many newly scored sessions
MIN_HISTORY_ROWS = 252  # eligibility: at least this many price rows before the date (the engine's own history gate)
# Replay-universe liquidity gate for stocks and equity certificates (not ETFs: single-venue ETF volume understates their liquidity).
# The score engine has a liquidity score ladder but no hard gate, so this is the only gate; thresholds are the owner-set defaults.
LIQUIDITY_WINDOW_SESSIONS = 63
LIQUIDITY_MIN_MEDIAN_VALUE_EUR = 20_000.0
LIQUIDITY_MAX_ZERO_VOLUME_SHARE = 0.30
LIQUIDITY_GATED_TYPES = frozenset({"stock", "equity_certificate"})
WITHHELD_SOURCES = (
    "stored_forecasts_and_calibration",
    "timesfm",
    "toto",
    "stored_backtest_trust",
    "cash_curve_comparison",
    "etf_holdings_exposure",
    "priips_kid_records",
    "etf_product_quality_metadata",
    "stored_news_inventory",
    "trade_candidate_report",
    "etf_structure_confidence_caps",
)
SURVIVORSHIP_CAVEAT = (
    "SURVIVORSHIP: listing intervals and bounded ETF observed-trading evidence are applied using their knowledge times. "
    "Instruments without either are survivorship-unverified and explicitly ineligible; "
    "missing historical identities or prices are never invented."
)
_BASE_HISTORY_EXTRA = (
    "analysis_status",
    "research_promotion_allowed",
    "legacy_action",
    "gate_policy_version",
    "gate_policy_checksum",
    "current_price",  # the forward recorder prices its decisions from the run itself (SDD C4/C5)
    "instrument_currency",
)


@dataclass
class BackfillResult:
    status: str
    path: Path | None
    sessions_requested: int = 0
    runs_written: int = 0
    runs_kept: int = 0
    unavailable_dates: dict[str, str] = field(default_factory=dict)
    eligibility: pd.DataFrame = field(default_factory=pd.DataFrame)
    reason: str | None = None
    survivorship_unverified: list[str] = field(default_factory=list)


def session_dates(prices: pd.DataFrame, start: date, end: date, *, every: int = DEFAULT_EVERY_SESSIONS, calendar_id: str = CALENDAR_INSTRUMENT_ID) -> list[date]:
    """Every ``every``-th benchmark-calendar session in ``[start, end]`` (the first session on or after ``start`` is the first)."""

    if every < 1:
        raise ValueError("every must be at least 1 session")
    if prices.empty or not {"etf_id", "date"}.issubset(prices.columns):
        return []
    if calendar_id == CALENDAR_INSTRUMENT_ID:
        return list(expected_session_dates(start, end, PAPER_BENCHMARK_CALENDAR).date[::every])
    dates = sorted({value for value in _as_dates(prices.loc[prices["etf_id"].astype(str).eq(calendar_id), "date"]) if start <= value <= end})
    return dates[::every]


def research_reference_order_value_eur(root: Path) -> float:
    """The paper bots' configured reference order (``cost_model`` of the paper_bots_execution_v1.yaml the bots read for ``root``).

    No historical portfolio exists, so as-of research costs ask whether a buy of the bots' reference order clears costs.
    """

    path = _config_file(root, "paper_bots_execution_v1.yaml", EXECUTION_CONFIG_PATH)
    value = load_execution_config(path)[1]["cost_model"].get("reference_order_value_eur")
    number = None if isinstance(value, bool) else finite_float_or_none(value)
    if number is None or number <= 0:
        raise ValueError(f"{path}: cost_model.reference_order_value_eur must be a finite number above 0, got {value!r}")
    return number


def config_fingerprint(
    config: AppConfig,
    excluded: Mapping[str, str] | None,
    membership: ListingHistory | None = None,
    *,
    reference_order_value_eur: float | None = None,
) -> tuple[str, dict[str, object]]:
    """Identity of everything that shapes a stored session besides its input data: a changed run configuration must recompute it."""

    if reference_order_value_eur is None:
        from etf_cockpit.core.paths import ROOT

        reference_order_value_eur = research_reference_order_value_eur(ROOT)

    formulas: dict[str, str] = {}
    for asset_type in ("ETF", "Stock"):
        try:
            policy = load_score_policy(asset_type)
            formulas[asset_type] = f"{policy.formula_version}@{policy.formula_checksum}"
        except Exception:  # an unreadable policy is part of the identity, never a silent default
            formulas[asset_type] = "unavailable"
    identities = config.universe.by_id()
    universe = hashlib.sha256(
        json.dumps(
            sorted(
                (key, str(getattr(identities[key], "instrument_type", "")), str(getattr(identities[key], "currency", "")))
                for key in config.universe.enabled_ids
            ),
        ).encode("utf-8")
    ).hexdigest()
    material: dict[str, object] = {
        "pit_policy_version": PIT_POLICY_VERSION,
        "membership_policy": MEMBERSHIP_POLICY,
        "membership_hash": (membership or ListingHistory()).fingerprint(),
        "excluded_instruments": {str(key): str(value) for key, value in sorted((excluded or {}).items())},
        "liquidity_gate": {
            "types": sorted(LIQUIDITY_GATED_TYPES), "window_sessions": LIQUIDITY_WINDOW_SESSIONS,
            "min_median_traded_value_eur": LIQUIDITY_MIN_MEDIAN_VALUE_EUR, "max_zero_volume_share": LIQUIDITY_MAX_ZERO_VOLUME_SHARE,
        },
        "min_history_rows": MIN_HISTORY_ROWS,
        "max_stale_business_days": MAX_STALE_BUSINESS_DAYS,
        "fx_policy": "canonical_available_at",
        "baseline_forecast": {
            "model_name": "baseline", "model_version": BASELINE_MODEL_VERSION,
            "horizon_days": PRIMARY_MODEL_HORIZON_DAYS, "calibrated": False, "use": "friction_cost_only",
            "reference_order_value_eur": reference_order_value_eur,
        },
        "calendar_instrument_id": CALENDAR_INSTRUMENT_ID,
        "benchmark_exchange_calendar": PAPER_BENCHMARK_CALENDAR,
        "universe_hash": universe,
        "formulas": formulas,
        "score_engine_hash": _score_engine_hash(),
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode("utf-8")).hexdigest(), material


def _score_engine_hash() -> str:
    """Hash package sources, including the formula registry and score-path dependencies.

    Conservatively include the whole package so a new transitive score dependency cannot
    escape invalidation. Normalise line endings for identical Windows/Linux identities.
    """

    package = Path(__file__).resolve().parents[1]
    digest = hashlib.sha256()
    for source in sorted(package.rglob("*.py")):
        digest.update(source.relative_to(package).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(source.read_bytes().replace(b"\r\n", b"\n"))
        digest.update(b"\0")
    return digest.hexdigest()


def backfill_score_history(
    root: Path,
    start: date,
    end: date,
    *,
    every: int = DEFAULT_EVERY_SESSIONS,
    config: AppConfig | None = None,
    prices: pd.DataFrame | None = None,
    fx_rates: pd.DataFrame | None = None,
    force: bool = False,
    excluded: Mapping[str, str] | None = None,
    progress: Callable[[str], None] | None = None,
    workers: int = 1,
    survivorship_mode: str = STRICT_MODE,
    completed_at: datetime | None = None,
) -> BackfillResult:
    """Compute and store the canonical score for each selected historical session; resumable.

    A stored session is kept only when it was produced with the same run configuration (exclusions, liquidity gate, universe,
    formula, FX policy: ``config_fingerprint``); a session stored under another configuration is recomputed, so the stored
    rows always match the configuration of the latest run. ``force`` recomputes every selected session.

    ``excluded`` maps instrument ids to the reason they are removed from the replay universe (identity or data defects): they
    are dropped before scoring, logged as ineligible with that reason and influence no peer, correlation or rank.
    FX follows the canonical availability rule only (rows carry ``available_at``; ``EurRateBook`` and the FX snapshot gate on it).

    ``workers`` > 1 scores the sessions in parallel processes. Every session is independent (it reads only prices known at its
    own close) and results are consumed in session order, so the stored output equals the serial run.

    ``survivorship_mode`` "strict" (default) keeps the fail-closed listing gate. "unverified-delistings" additionally treats an
    instrument as listed from its first price date (evidence ``listing_from_price_history``, usable from the end of that day);
    such rows are logged as ``listed_delisting_unverified`` and the manifest carries ``survivorship_unverified_label``.

    ``completed_at`` (t_S) makes this the forward nightly run of the one session ``start == end`` (SDD C4): rows get the
    ``forward_nightly`` provenance and ``run_completed_at`` = t_S, stored forward rows of that session are reused, and a
    scoring error raises. Historical runs never rewrite a session that has forward rows.
    """

    root = Path(root)
    if survivorship_mode not in SURVIVORSHIP_MODES:
        raise ValueError(f"Unknown survivorship mode {survivorship_mode!r}")
    if completed_at is not None and start != end:
        raise ValueError("a forward score run scores exactly one session (start == end)")
    say = progress or (lambda _message: None)
    config = config or load_config()
    membership = ListingHistory.from_root(root, reconstructed=completed_at is None)
    config = _historical_config(config, membership)
    # Only the enabled ids, whole history: the next lines keep exactly these ids, and the split factors and the inputs hash read each one's full series.
    # (`or None`: load_prices cannot filter on an empty id list.) From the store two reads of one generation: here the
    # columns that the membership, the sessions and the FX choice read; every column only for the ids a session can keep
    # (below: score_as_of reads no other row). The whole read of 4,260 ids peaked above 5 GB (2026-12-11).
    # The first read also takes every integer and bool column: Arrow gives them int64 and bool only when the rows read
    # hold no null (else float64 and object), so their dtype is the whole read's only when read over the same rows.
    store = duckdb_store.PRICE_PARQUET
    schema = duckdb_store.stored_price_schema(store) if prices is None and duckdb_store.price_store_exists(store) else None
    names = None if schema is None else schema.names
    flipping = [] if schema is None else [item.name for item in schema if pa.types.is_integer(item.type) or pa.types.is_boolean(item.type)]
    digest = None if names is None else duckdb_store.price_store_digest(store)
    if names is None:
        frame = load_prices(config=config, etf_ids=config.universe.enabled_ids or None) if prices is None else prices.copy()
    else:
        frame = load_prices(config=config, etf_ids=config.universe.enabled_ids or None,
                            columns=[name for name in dict.fromkeys((*OBSERVED_TRADING_COLUMNS, "currency", *flipping)) if name in names])
    if frame.empty or not {"etf_id", "date", "adjusted_close"}.issubset(names or frame.columns):
        return BackfillResult("unavailable", None, reason="No stored price history to score.")
    frame["date"] = _as_dates(frame["date"])
    enabled = frame["etf_id"].astype(str).isin(set(config.universe.enabled_ids))
    if not enabled.all():  # the store read asked for these ids only: no second copy of the whole history
        frame = frame[enabled].copy()
    membership = membership.with_observed_trading(frame, config)
    if survivorship_mode != STRICT_MODE:
        first_dates = frame.groupby(frame["etf_id"].astype(str))["date"].min()
        membership = membership.with_price_history({key: value for key, value in first_dates.items()}, survivorship_mode)
    sessions = session_dates(frame, start, end, every=every)
    if not sessions:
        return BackfillResult("unavailable", None, reason=f"No {CALENDAR_INSTRUMENT_ID} session between {start} and {end}.")
    fx = fx_rates if fx_rates is not None else _load_fx(frame)
    registry_signature = str(build_version_registry().get("registry_signature", "unavailable"))
    reference_order_value = research_reference_order_value_eur(root)  # the file the bots read for this root, once per run
    fingerprint, applied = config_fingerprint(config, excluded, membership, reference_order_value_eur=reference_order_value)

    existing = load_backfill_score_history(root, STORE_PROVENANCES)  # a later write keeps the forward rows
    existing_eligibility = load_backfill_eligibility(root, STORE_PROVENANCES)
    previous_manifest = load_backfill_manifest(root)
    stored_fingerprint: dict[str, str] = {}
    if not existing.empty:
        column = existing["config_fingerprint"] if "config_fingerprint" in existing.columns else pd.Series("unfingerprinted", index=existing.index)
        stored_fingerprint = dict(zip(existing["as_of_date"].astype(str), column.fillna("unfingerprinted").astype(str)))
    forward_days = set(existing.loc[existing["provenance"].astype(str).eq(FORWARD_PROVENANCE), "as_of_date"].astype(str)) if not existing.empty else set()
    if completed_at is not None:
        done = forward_days  # reuse rule: a stored forward run of S keeps its H
    else:
        done = forward_days | (set() if force else {day for day, value in stored_fingerprint.items() if value == fingerprint})
    changed = [session for session in sessions if session.isoformat() in stored_fingerprint and session.isoformat() not in done and not force]
    if changed:
        say(f"{len(changed)} stored sessions were produced with a different run configuration and are recomputed")
    new_histories: list[pd.DataFrame] = []
    new_eligibility: list[pd.DataFrame] = []
    unavailable: dict[str, str] = {}

    def persist() -> BackfillResult:
        replaced = {
            str(value) for part in new_histories for value in part["as_of_date"].unique()
        } | set(unavailable)
        kept = existing.loc[~existing["as_of_date"].astype(str).isin(replaced)] if not existing.empty else existing
        history = _concat([kept, *new_histories])
        kept_eligibility = (
            existing_eligibility.loc[~existing_eligibility["as_of_date"].astype(str).isin(replaced)]
            if not existing_eligibility.empty
            else existing_eligibility
        )
        eligibility_log = _concat([kept_eligibility, *new_eligibility])
        if not history.empty:
            history = history.sort_values(["as_of_date", "rank", "instrument_id"], kind="stable").reset_index(drop=True)
        stored_days = set(history["as_of_date"].astype(str)) if not history.empty else set()
        remembered = {
            day: reason for day, reason in (previous_manifest.get("unavailable_dates") or {}).items() if day not in stored_days and day not in replaced
        }
        fingerprints = (
            sorted(set(history["config_fingerprint"].fillna("unfingerprinted").astype(str)))
            if "config_fingerprint" in history.columns
            else [fingerprint] if history.empty else ["unfingerprinted"]
        )
        known_configs = dict(previous_manifest.get("configurations") or {})
        known_configs[fingerprint] = applied
        configurations = {key: known_configs.get(key, {"unknown": "stored before configuration fingerprints existed"}) for key in fingerprints}
        manifest: dict[str, object] = {
            "schema_version": "score_history_backfill.v2",
            "provenances": sorted(set(history["provenance"].astype(str))) if not history.empty else [],
            "pit_policy_version": PIT_POLICY_VERSION,
            "withheld_sources": list(WITHHELD_SOURCES),
            "survivorship_caveat": SURVIVORSHIP_CAVEAT,
            "etf_universe_caveat": ETF_UNIVERSE_CAVEAT,
            "membership_policy": MEMBERSHIP_POLICY,
            "survivorship_unverified": unverified_instruments(eligibility_log),
            "survivorship_mode": survivorship_mode,
            "survivorship_unverified_label": bool(delisting_unverified_instruments(eligibility_log)),
            "delisting_unverified": delisting_unverified_instruments(eligibility_log),
            "missing_listing_metadata": sorted(set(membership.instrument_ids) - set(config.universe.by_id())),
            "calendar_instrument_id": CALENDAR_INSTRUMENT_ID,
            "benchmark_exchange_calendar": PAPER_BENCHMARK_CALENDAR,
            "every_sessions": every,
            "configurations": configurations,
            "mixed_configuration": len(fingerprints) > 1,
            "runs": int(history["run_id"].nunique()) if not history.empty else 0,
            "first_as_of": str(history["as_of_date"].min()) if not history.empty else None,
            "last_as_of": str(history["as_of_date"].max()) if not history.empty else None,
            "unavailable_dates": {**remembered, **unavailable},
            "execution_allowed": False,
        }
        if len(fingerprints) == 1 and fingerprints[0] == fingerprint:  # what was actually applied to every stored row
            manifest.update(
                {key: applied[key] for key in ("excluded_instruments", "liquidity_gate", "min_history_rows", "max_stale_business_days", "fx_policy")}
            )
        path = write_backfill_store(root, history, eligibility_log, manifest)
        return BackfillResult(
            "available" if not history.empty else "unavailable", path, len(sessions), runs_written=len(new_histories),
            runs_kept=int(kept["run_id"].nunique()) if not kept.empty else 0,
            unavailable_dates=unavailable, eligibility=eligibility_log,
            reason=None if not history.empty else "No session could be scored.",
            survivorship_unverified=unverified_instruments(eligibility_log),
        )

    todo = [(index, session) for index, session in enumerate(sessions, start=1) if session.isoformat() not in done]
    if not todo and not existing.empty:
        # Nothing to recompute: the store (and its manifest, including remembered unavailable dates) is left untouched.
        return BackfillResult(
            "available", backfill_history_path(root), len(sessions), runs_written=0, runs_kept=int(existing["run_id"].nunique()),
            eligibility=existing_eligibility,
            survivorship_unverified=unverified_instruments(existing_eligibility),
        )
    if names is not None:  # every column for the ids a session to score can keep, with the row labels of the first read
        enabled_ids = config.universe.enabled_ids
        dropped = [set(membership.snapshot(session, enabled_ids).reasons) for _index, session in todo]
        keep = {key for gone in dropped for key in enabled_ids if key not in gone} or set(enabled_ids)  # none: the whole read
    if names is not None and keep:
        first = frame.loc[frame["etf_id"].astype(str).isin(keep).to_numpy(), ["etf_id", "date"]]
        dtypes = frame.dtypes  # the whole read's dtypes: the first read covers its rows
        del frame
        frame = load_prices(config=config, etf_ids=sorted(keep))
        frame["date"] = _as_dates(frame["date"])
        for name in flipping:  # int64 -> float64 and bool -> object give the whole read's values (Arrow's own conversion)
            if frame[name].dtype != dtypes[name]:
                frame[name] = frame[name].astype(dtypes[name])
        if (duckdb_store.price_store_digest(store) != digest or len(frame) != len(first)
                or any(frame[name].dtype != dtype for name, dtype in dtypes.items())
                or not (frame["etf_id"].to_numpy() == first["etf_id"].to_numpy()).all()
                or not (frame["date"].to_numpy() == first["date"].to_numpy()).all()):
            raise RuntimeError("The price store changed between the score run's two reads; run it again.")
        frame.index = first.index
        del first
    try:
        # As-traded factors once per run (S6); score_as_of reuses them (with_as_traded_factors is idempotent).
        try:
            as_traded = with_as_traded_factors(frame)
        except Exception as exc:  # fail closed per session, as score_as_of does; a forward run fails loudly (SDD C4)
            if completed_at is not None:
                raise
            unavailable.update({session.isoformat(): f"{type(exc).__name__}: {str(exc)[:200]}" for _index, session in todo})
            as_traded, todo = frame, []
        del frame  # the run reads as_traded only; one whole history is held, not two
        run_prices = _RunPrices.parse(as_traded, membership) if todo else None
        # FX quote days validated once per run (S6, OD-14): the memo is keyed by a day's quote rows, so a session reuses
        # only a result for rows its own book holds. The run FX memo (B2, B5) reads the FX frame once for all sessions;
        # each pool worker opens the same memo for its own sessions.
        last = max((session for _index, session in todo), default=start)
        with fx_cross_rate_memo(), fx_run_memo(fx, known_by=_session_close(last)):
            for index, session, outcome in _score_sessions(config, as_traded, todo, fx, registry_signature, excluded, workers, membership, completed_at, reference_order_value, run_prices):
                say(f"[{index}/{len(sessions)}] scored as of {session}")
                if isinstance(outcome, str):  # fail closed per session: never store a partial or guessed run
                    unavailable[session.isoformat()] = outcome
                    say(f"  unavailable: {outcome}")
                    continue
                run, eligibility = outcome
                eligibility["config_fingerprint"] = fingerprint
                eligibility["provenance"] = BACKFILL_PROVENANCE if completed_at is None else FORWARD_PROVENANCE
                new_eligibility.append(eligibility)
                if run is None:
                    unavailable[session.isoformat()] = "no eligible scored instrument"
                    continue
                run["config_fingerprint"] = fingerprint
                new_histories.append(run)
                if len(new_histories) % CHECKPOINT_RUNS == 0:
                    persist()
    finally:
        result = persist()  # also preserve completed sessions when a process pool dies
    return result


@dataclass(frozen=True)
class _RunPrices:
    """A run's price frame parsed once (B3): each session cuts by day and id code instead of re-parsing every row.

    ``membership`` was observed on these rows (``with_observed_trading``), so a session does not observe it again.
    """

    prices: pd.DataFrame
    membership: ListingHistory
    dates: pd.Series  # _as_dates(prices["date"])
    days: np.ndarray  # the same dates as datetime64[D]; NaT never passes a cut
    codes: np.ndarray  # each row's position in ``ids``
    ids: pd.Index  # the distinct ids as text

    @classmethod
    def parse(cls, prices: pd.DataFrame, membership: ListingHistory) -> _RunPrices:
        dates = _as_dates(prices["date"])
        codes, ids = pd.factorize(prices["etf_id"].astype(str))
        return cls(prices, membership, dates, pd.to_datetime(dates).to_numpy(dtype="datetime64[D]"), codes, pd.Index(ids))


def _write_run_frame(path: Path, run: _RunPrices) -> str:
    """One Arrow IPC file of ``run``. Text columns go as codes + a dictionary; any column whose values or
    missing markers Arrow would not return exactly (e.g. NaN in a text column, ``None`` in a bool column) goes pickled."""

    prices = run.prices
    arrays: dict[str, pa.Array] = {"__index": pa.array(prices.index.to_numpy()) if prices.index.dtype.kind == "i" else pa.nulls(len(prices))}
    kinds: dict[str, str] = {}
    pickled: dict[str, object] = {} if prices.index.dtype.kind == "i" else {"__index": prices.index}
    for name in prices.columns:
        column = prices[name]
        values = column.to_numpy()
        if name == "date":
            kinds[name] = "date"  # equals run.dates; rebuilt from the day ordinals
            continue
        if isinstance(column.dtype, np.dtype) and column.dtype.kind in "biufmM":
            arrays[name], kinds[name] = pa.array(values), "numpy"  # no null mapping: NaN/NaT stay values (zero-copy read)
            continue
        if isinstance(column.dtype, pd.DatetimeTZDtype):
            arrays[name], kinds[name] = pa.Array.from_pandas(column), "arrow"
            continue
        missing = column.isna().to_numpy()
        if column.dtype == object and pd.api.types.infer_dtype(values, skipna=True) in {"string", "empty"} and all(value is None for value in values[missing]):
            arrays[name], kinds[name] = pa.array(values, type=pa.string(), from_pandas=True).dictionary_encode(), "dict"
            continue
        pickled[name], kinds[name] = values, "pickle"
    arrays["__days"] = pa.array(run.days.view("int64"))
    arrays["__codes"] = pa.array(np.asarray(run.codes, dtype="int64"))
    payload = pickle.dumps(pickled, protocol=pickle.HIGHEST_PROTOCOL)
    metadata = {"columns": json.dumps(kinds), "ids": json.dumps([str(value) for value in run.ids]), "pickled": payload}
    table = pa.Table.from_arrays(list(arrays.values()), names=list(arrays), metadata=metadata)
    with pa.OSFile(str(path), "wb") as sink, pa.ipc.new_file(sink, table.schema) as writer:
        writer.write_table(table)
    return hashlib.sha256(payload).hexdigest()  # the parent hands it to the workers: a file replaced after this write is refused


def _read_run_frame(path: Path, membership: ListingHistory, expected_digest: str) -> _RunPrices:
    """The run frame of ``path``, memory-mapped (numeric columns without a copy)."""

    table = pa.ipc.open_file(pa.memory_map(str(path))).read_all()
    metadata = table.schema.metadata
    kinds = json.loads(metadata[b"columns"])
    payload = metadata[b"pickled"]
    if hashlib.sha256(payload).hexdigest() != expected_digest:
        raise ValueError("run frame metadata changed after it was written")
    pickled = pickle.loads(payload)
    ids = pd.Index(json.loads(metadata[b"ids"]), dtype=object)

    def numpy(name: str) -> np.ndarray:
        return table.column(name).combine_chunks().to_numpy(zero_copy_only=False)

    index = pickled["__index"] if "__index" in pickled else pd.Index(numpy("__index"))
    days = numpy("__days").view("datetime64[D]")
    dates = _as_dates(pd.Series(days, index=index))
    columns: dict[str, object] = {}
    for name, kind in kinds.items():
        if kind == "date":
            columns[name] = dates
        elif kind == "numpy":
            columns[name] = numpy(name)
        elif kind == "arrow":
            columns[name] = table.column(name).to_pandas().set_axis(index)
        elif kind == "dict":
            array = table.column(name).combine_chunks()
            codes = array.indices.fill_null(-1).to_numpy(zero_copy_only=False)
            columns[name] = np.append(array.dictionary.to_numpy(zero_copy_only=False).astype(object), None)[codes]
        else:
            columns[name] = pickled[name]
    prices = pd.DataFrame(columns, index=index, copy=False)
    return _RunPrices(prices, membership, prices["date"], days, numpy("__codes"), ids)


_WORKER_STATE: dict[str, Any] = {}


def _worker_init(config: AppConfig, frame_file: Path, fx_rates: pd.DataFrame | None, registry_signature: str, excluded: Mapping[str, str] | None, membership: ListingHistory, reference_order_value_eur: float | None = None, known_by: datetime | None = None, frame_digest: str = "") -> None:  # "" never matches a digest: refused
    os.environ["CUDA_VISIBLE_DEVICES"] = "-1"  # an empty value deletes the variable on Windows: the GPU stays visible
    _WORKER_STATE.update(config=config, frame_file=frame_file, frame_digest=frame_digest, fx=fx_rates, registry=registry_signature, excluded=excluded, membership=membership, reference=reference_order_value_eur, known_by=known_by)


def _score_one(config: AppConfig, prices: pd.DataFrame, session: date, fx_rates: pd.DataFrame | None, registry_signature: str, excluded: Mapping[str, str] | None, membership: ListingHistory, completed_at: datetime | None = None, reference_order_value_eur: float | None = None, run_prices: _RunPrices | None = None):
    try:
        return score_as_of(
            config, prices, session, fx_rates=fx_rates, version_registry_signature=registry_signature, excluded=excluded,
            membership=membership, completed_at=completed_at, reference_order_value_eur=reference_order_value_eur, run_prices=run_prices,
        )
    except Exception as exc:  # reported as the session's unavailable reason; a forward run fails loudly (SDD C4)
        if completed_at is not None:
            raise
        return f"{type(exc).__name__}: {str(exc)[:200]}"


def _worker_score(session: date):
    state = _WORKER_STATE
    if "run_prices" not in state:  # once per worker: map the run frame and open the run FX memo for all its sessions
        run_prices = _read_run_frame(state["frame_file"], state["membership"], state["frame_digest"])
        scopes = ExitStack()
        scopes.enter_context(fx_cross_rate_memo())
        scopes.enter_context(fx_run_memo(state["fx"], known_by=state["known_by"]))
        state.update(run_prices=run_prices, scopes=scopes)
    run_prices = state["run_prices"]
    return _score_one(state["config"], run_prices.prices, session, state["fx"], state["registry"], state["excluded"], state["membership"], None, state["reference"], run_prices)


def _session_close(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=timezone.utc)


def _score_sessions(config, frame, todo, fx, registry_signature, excluded, workers, membership, completed_at=None, reference_order_value_eur=None, run_prices=None):
    """Yield ``(index, session, outcome)`` in session order; outcome is ``(run, eligibility)`` or an error string.

    Pool workers (BF4) map one prepared Arrow file of this run (deleted at the end) instead of a pickled frame each.
    """

    if workers <= 1 or len(todo) <= 1:  # a forward run has one session, so it always takes this branch
        for index, session in todo:
            yield index, session, _score_one(config, frame, session, fx, registry_signature, excluded, membership, completed_at, reference_order_value_eur, run_prices)
        return
    import multiprocessing
    import tempfile
    from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

    if run_prices is None or run_prices.prices is not frame:  # a caller without the run parse: score_as_of's own parse
        run_prices = _RunPrices.parse(frame, membership.with_observed_trading(frame, _historical_config(config, membership)))
    handle, name = tempfile.mkstemp(prefix="score_backfill_frame-", suffix=".arrow")
    os.close(handle)
    frame_file = Path(name)
    try:
        frame_digest = _write_run_frame(frame_file, run_prices)
        try:
            pool = ProcessPoolExecutor(
                max_workers=min(workers, len(todo)),
                mp_context=multiprocessing.get_context("spawn"),
                initializer=_worker_init,
                initargs=(config, frame_file, fx, registry_signature, excluded, run_prices.membership, reference_order_value_eur, _session_close(max(session for _index, session in todo)), frame_digest),
            )
        except PermissionError:
            # Some Windows sandboxes deny multiprocessing's named pipes. No tasks
            # have been submitted yet; independent sessions can still run in threads.
            import warnings

            warnings.warn("Process pool unavailable; scoring sessions with parallel threads.", RuntimeWarning, stacklevel=2)
            with ThreadPoolExecutor(max_workers=min(workers, len(todo))) as threads:
                futures = [(index, session, threads.submit(_score_one, config, frame, session, fx, registry_signature, excluded, membership, None, reference_order_value_eur, run_prices))
                           for index, session in todo]
                for index, session, future in futures:
                    yield index, session, future.result()
            return
        with pool:
            futures = [(index, session, pool.submit(_worker_score, session)) for index, session in todo]
            for index, session, future in futures:
                yield index, session, future.result()
    finally:
        try:
            frame_file.unlink(missing_ok=True)
        except OSError:  # still mapped by a worker that has not exited (Windows)
            pass


@policy_snapshot()  # one read of each score policy per session run (SP-4)
def score_as_of(
    config: AppConfig,
    prices: pd.DataFrame,
    as_of: date,
    *,
    fx_rates: pd.DataFrame | None = None,
    version_registry_signature: str = "unavailable",
    excluded: Mapping[str, str] | None = None,
    membership: ListingHistory | None = None,
    completed_at: datetime | None = None,
    reference_order_value_eur: float | None = None,
    run_prices: _RunPrices | None = None,
) -> tuple[pd.DataFrame | None, pd.DataFrame]:
    """The canonical score history run for one session plus its eligibility log; only data known at ``as_of`` is read.

    With ``completed_at`` (t_S, forward mode, SDD C4) every consumed price row must carry ``known_at`` <= t_S (else raise);
    an instrument with an unstamped consumed row is not admitted (``price_unstamped``).
    ``run_prices`` (a backfill run) is used only when it was parsed from this very ``prices`` and ``membership``.
    """

    decision_time = datetime(as_of.year, as_of.month, as_of.day, 23, 59, 59, tzinfo=timezone.utc)
    if completed_at is not None and completed_at < decision_time:
        raise ValueError(f"forward run completed at {completed_at.isoformat()}, before the session end {decision_time.isoformat()}")
    if membership is None:
        from etf_cockpit.core.paths import ROOT

        membership = ListingHistory.from_root(ROOT, reconstructed=completed_at is None)
    if reference_order_value_eur is None:
        from etf_cockpit.core.paths import ROOT

        reference_order_value_eur = research_reference_order_value_eur(ROOT)
    config = _historical_config(config, membership)
    log_config = config
    if run_prices is None or run_prices.prices is not prices or run_prices.membership is not membership:
        run_prices = _RunPrices.parse(prices, membership.with_observed_trading(prices, config))
    membership = run_prices.membership
    snapshot = membership.snapshot(as_of, config.universe.enabled_ids)
    excluded = {**snapshot.reasons, **dict(excluded or {})}
    config = config.model_copy(update={"universe": config.universe.model_copy(update={
        "etfs": [item for item in config.universe.etfs if item.id in snapshot.eligible_ids and item.id not in excluded]
    })})
    kept_ids = ~run_prices.ids.isin(excluded) & run_prices.ids.isin(config.universe.enabled_ids)
    rows = (run_prices.days <= np.datetime64(as_of, "D")) & kept_ids[run_prices.codes]
    known = with_as_traded_factors(prices).take(np.flatnonzero(rows))  # .loc[rows].copy() without its second copy
    known["date"] = run_prices.dates.to_numpy()[rows]
    if completed_at is None:
        known = reconstructed_price_availability(known)
    else:
        stamps = pd.to_datetime(known["known_at"], utc=True, errors="coerce", format="mixed") if "known_at" in known.columns else pd.Series(pd.NaT, index=known.index)
        late = known.loc[stamps > pd.Timestamp(completed_at)]
        if not late.empty:
            raise ValueError(f"price known after run time: {sorted(set(late['etf_id'].astype(str)))[:10]}")
        unstamped = set(known.loc[stamps.isna(), "etf_id"].astype(str))
        excluded = {**excluded, **{key: "price_unstamped" for key in unstamped}}
        known = known.loc[~known["etf_id"].astype(str).isin(unstamped)]
        config = config.model_copy(update={"universe": config.universe.model_copy(update={
            "etfs": [item for item in config.universe.etfs if item.id not in unstamped]
        })})
    if not config.universe.enabled_ids:
        eligibility = _eligibility_log(log_config, as_of, known, DataQualityReport(as_of, []), pd.DataFrame(), [], excluded, fx_rates, set())
        return None, _membership_log(eligibility, snapshot)
    created_at = (completed_at or decision_time).isoformat()
    # Admission precedes every cross-sectional operation, including features,
    # baseline forecasts and peer cohorts. Preserve the full input for the log.
    log_known = known
    report = validate_prices(known, as_of_date=as_of, min_history_days=MIN_HISTORY_ROWS, block_stale_business_days=MAX_STALE_BUSINESS_DAYS, config=config)
    # Only the FX gaps are read: the columns they depend on, and no full converted copy held for the rest of the run.
    fx_unavailable = eur_basis_prices(
        known[[name for name in ("etf_id", "date", "adjusted_close", "currency") if name in known.columns]], fx_rates,
        configured_currency={item.id: item.currency for item in config.universe.etfs},
        known_by=decision_time,
    ).unavailable
    admission_features = pd.DataFrame()
    admission_features.attrs["fx_unavailable"] = fx_unavailable
    admission = _eligibility_log(
        log_config, as_of, known, report, admission_features, [], excluded, fx_rates, set(), require_score=False,
    )
    admitted_ids = set(admission.loc[admission["eligible"], "instrument_id"])
    config = config.model_copy(update={"universe": config.universe.model_copy(update={
        "etfs": [item for item in config.universe.etfs if item.id in admitted_ids]
    })})
    known = known.take(np.flatnonzero(known["etf_id"].astype(str).isin(admitted_ids)))
    if not config.universe.enabled_ids:
        return None, _membership_log(admission, snapshot)
    inputs_hash = hashlib.sha256((_inputs_hash(config, known, fx_rates, as_of) + snapshot.fingerprint).encode()).hexdigest()
    run_id = f"backfill_{as_of:%Y%m%d}_{inputs_hash[:8]}"
    baselines = _baseline_forecasts(known, as_of, run_id)

    reference_inputs = _benchmark_reference_snapshot_inputs(config, as_of, None)
    context = _reference_context_from_inputs(reference_inputs, purpose="comparison", analysis_id=f"backfill:{as_of.isoformat()}")
    features = FeatureService(config, reference_context=context, fx_rates=fx_rates if fx_rates is not None else pd.DataFrame()).compute_features(
        as_of, known, publish=False
    )
    latest = latest_features(features, as_of)
    signals = (
        []
        if latest.empty
        else generate_signals(
            config,
            latest,
            _flat_holdings(config, as_of),
            report,
            as_of_date=as_of,
            run_id=run_id,
            decision_timestamp=pd.Timestamp(decision_time),
            publish=False,
        )
    )
    enabled = set(config.universe.enabled_ids)
    metadata: dict[str, object] = {
        item.id: {"sector": item.sector, "theme": item.theme} for item in config.universe.etfs if item.id in enabled
    }
    # One correlation matrix for both cluster builds: ``known`` holds no row after ``as_of``, so the ranked build's
    # uncapped window is the same window.
    correlations = correlation_matrix(known, as_of=as_of)
    benchmark_args = dict(
        benchmark_id=context.benchmark_data_id,
        benchmark_reference=context.projection,
        benchmark_registry=context.registry,
        peer_member_ids=context.peer_member_ids,
    )
    source_kwargs: dict[str, object] = {}
    if "etf_holdings" in {item.name for item in fields(AsOfScoreSources)}:
        holdings = load_reference_dataset("etf_holdings")
        # Legacy snapshots with no knowledge time are not PIT evidence. The engine
        # owns vintage/date selection, including rejection of future known_at rows.
        source_kwargs["etf_holdings"] = holdings if "known_at" in holdings.columns else pd.DataFrame()
    scores = build_universe_simple_scores(
        config,
        signals,
        pd.DataFrame(),
        known,
        as_of_sources=AsOfScoreSources(
            decision_time=decision_time,
            expected_return_distributions={key: asdict(value) for key, value in baselines.items()},
            reference_order_value_eur=reference_order_value_eur,
            **source_kwargs,
        ),
        fx_rates=fx_rates if fx_rates is not None else pd.DataFrame(),
        calibration_by_id={},
        regime=build_market_regime(known, pd.DataFrame(), **benchmark_args),
        portfolio_fit=build_portfolio_fit_lookup(known, **benchmark_args),
        benchmark_attribution=build_benchmark_attribution_lookup(known, metadata=metadata, **benchmark_args),
        cash_comparison_lookup={},
        crowding=build_correlation_clusters(known, metadata, as_of=as_of, matrix=correlations),
        backtest_trust={},
    )
    no_lineage = {score.display_id for score in scores if score.canonical_score is None}
    features.attrs["fx_unavailable"] = {**fx_unavailable, **features.attrs.get("fx_unavailable", {})}
    eligibility = _eligibility_log(log_config, as_of, log_known, report, features, scores, excluded, fx_rates, no_lineage)
    eligibility = _membership_log(eligibility, snapshot)
    eligible_ids = set(eligibility.loc[eligibility["eligible"], "instrument_id"])
    ranked = rank_and_finalize_scores(
        [score for score in scores if score.display_id in eligible_ids], known, metadata, news_inventory={}, correlations=correlations,
    )
    if not ranked:
        return None, eligibility
    run = _history_run(
        ranked, run_id, created_at, as_of, inputs_hash, eligibility, version_registry_signature, baselines,
        provenance=BACKFILL_PROVENANCE if completed_at is None else FORWARD_PROVENANCE,
    )
    run["membership_policy"] = MEMBERSHIP_POLICY
    run["membership_status"] = run["instrument_id"].map(eligibility.set_index("instrument_id")["membership_status"])
    run["membership_inputs_hash"] = snapshot.fingerprint
    run["snapshot_hash"] = run_content_hash(run)
    return run, eligibility


def _historical_config(config: AppConfig, membership: ListingHistory) -> AppConfig:
    """Restore retained delisted identities, without enabling manually disabled names."""
    items = [item.model_copy(update={"enabled": True})
             if item.lifecycle in {"delisted", "merged"} else item
             for item in config.universe.etfs]
    return config.model_copy(update={"universe": config.universe.model_copy(update={"etfs": items})})


def _membership_log(eligibility, snapshot):
    eligibility["membership_status"] = eligibility["instrument_id"].map(
        lambda key: "survivorship_unverified" if key in snapshot.unverified_ids
        else DELISTING_UNVERIFIED_STATUS if key in snapshot.delisting_unverified_ids
        else OBSERVED_TRADING_STATUS if key in snapshot.observed_trading_ids
        else "listed" if key in snapshot.eligible_ids else "outside_listing_interval"
    )
    eligibility["membership_inputs_hash"] = snapshot.fingerprint
    eligibility["pit_basis"] = snapshot.pit_basis  # "reconstructed" when observed trading admitted an id (OD-1 = b)
    return eligibility


def _baseline_forecasts(known: pd.DataFrame, as_of: date, run_id: str) -> dict[str, ForecastResult]:
    """Uncalibrated baseline quantiles at the canonical 60-session horizon; no model-score admission.

    The caller supplies only prices known at the close. The baseline's own history,
    sparsity and freshness checks return no forecast when its inputs are insufficient.
    """

    forecasts: dict[str, ForecastResult] = {}
    for instrument_id, rows in known.groupby("etf_id", sort=True):
        adjusted = rows.set_index(pd.DatetimeIndex(pd.to_datetime(rows["date"])))["adjusted_close"]
        for forecast in baseline_forecast(str(instrument_id), adjusted, [PRIMARY_MODEL_HORIZON_DAYS], as_of, run_id):
            forecasts[str(instrument_id)] = forecast
    return forecasts


def _eligibility_log(
    config: AppConfig,
    as_of: date,
    known: pd.DataFrame,
    report: DataQualityReport,
    features: pd.DataFrame,
    scores: Sequence[SimpleInstrumentScore],
    excluded: Mapping[str, str],
    fx_rates: pd.DataFrame | None,
    no_lineage: set[str],
    *,
    require_score: bool = True,
) -> pd.DataFrame:
    """Per configured instrument at ``as_of``: eligible or the reason not.

    The engine's data-quality gate (history, staleness, price integrity), the FX path to EUR, a produced score, the explicit
    replay exclusions, a canonical v3 score with formula lineage (a run with a lineage-less row cannot be replayed)
    and, for stocks and equity certificates, the trailing liquidity gate.
    """

    blocking: dict[str, list[str]] = {}
    for issue in report.issues:
        if getattr(issue, "severity", "") == "block":
            blocking.setdefault(str(issue.etf_id), []).append(str(issue.code))
    fx_unavailable = dict(features.attrs.get("fx_unavailable", {}) or {})
    rows_by_id = known.groupby(known["etf_id"].astype(str)).size().to_dict() if not known.empty else {}
    score_by_id = {score.display_id: score for score in scores}
    identities = config.universe.by_id()
    liquidity = _liquidity_gate(config, known, fx_rates, as_of)
    rows: list[dict[str, object]] = []
    for instrument_id in config.universe.enabled_ids:
        identity = identities.get(instrument_id)
        score = score_by_id.get(instrument_id)
        asset_type = score.asset_type if score is not None else str(getattr(identity, "instrument_type", "") or "")
        reasons: list[str] = []
        if instrument_id in excluded:
            reasons.append(f"excluded: {excluded[instrument_id]}")
        elif not rows_by_id.get(instrument_id):
            reasons.append("no_price_history_yet")  # unknown pre-listing = absent
        else:
            reasons.extend(f"data_quality:{code}" for code in sorted(set([*blocking.get(instrument_id, []), *blocking.get("ALL", [])])))
            if instrument_id in fx_unavailable:
                reasons.append(f"fx_unavailable: {str(fx_unavailable[instrument_id])[:120]}")
            if require_score and score is None:
                reasons.append("no_score_produced")
            elif require_score and score.final_score_10 is None:
                reasons.append(f"score_unavailable: {str(score.one_line_reason)[:120]}")
            if instrument_id in no_lineage and score is not None and score.final_score_10 is not None:
                reasons.append("no_canonical_score: no v3 snapshot lineage (native Sparebank scorecard pending); not replayable")
            if instrument_id in liquidity:
                reasons.append(liquidity[instrument_id])
        rows.append(
            {
                "as_of_date": as_of.isoformat(),
                "instrument_id": instrument_id,
                "asset_type": asset_type,
                "price_rows": int(rows_by_id.get(instrument_id, 0)),
                "eligible": not reasons,
                "reasons": "; ".join(reasons),
            }
        )
    return pd.DataFrame(rows)


def _liquidity_gate(config: AppConfig, known: pd.DataFrame, fx_rates: pd.DataFrame | None, as_of: date) -> dict[str, str]:
    """Instruments of the gated types that fail the trailing liquidity gate at ``as_of`` (id -> reason).

    Median traded value (raw close x volume, converted with the same point-in-time EUR rate as the score features) over the
    last 63 sessions known at ``as_of`` must be at least EUR 20,000 and at most 30% of those sessions may have zero volume.
    A window that cannot be converted to EUR fails the gate (never assumed liquid).
    """

    enabled = set(config.universe.enabled_ids)
    gated = {item.id for item in config.universe.etfs if item.instrument_type in LIQUIDITY_GATED_TYPES and item.id in enabled}
    # The columns the gate and its EUR conversion read: no copy of every price column of the gated rows.
    columns = [name for name in ("etf_id", "date", "adjusted_close", "close", "volume", "currency") if name in known.columns]
    window = known.loc[known["etf_id"].astype(str).isin(gated), columns]
    if window.empty:
        return {}
    window = window.sort_values(["etf_id", "date"], kind="stable").groupby("etf_id", sort=False).tail(LIQUIDITY_WINDOW_SESSIONS)
    eur = eur_basis_prices(
        window, fx_rates, configured_currency={item.id: str(item.currency or "EUR") for item in config.universe.etfs},
        known_by=datetime(as_of.year, as_of.month, as_of.day, 23, 59, 59, tzinfo=timezone.utc),
    ).frame
    volume = pd.to_numeric(eur["volume"], errors="coerce")
    # eur_basis_prices already converts ``close`` to EUR with the same-session rate; converting again would apply the rate twice.
    value = pd.to_numeric(eur["close"], errors="coerce") * volume
    failures: dict[str, str] = {}
    for instrument_id, index in eur.groupby(eur["etf_id"].astype(str)).groups.items():
        if len(index) < LIQUIDITY_WINDOW_SESSIONS:
            continue  # too short a history is reported by the engine's history gate
        zero_share = float((volume.loc[index].fillna(0.0) <= 0).mean())
        usable = value.loc[index].dropna()
        if len(usable) < len(index):
            failures[instrument_id] = f"liquidity_gate_unavailable: {len(index) - len(usable)} of {len(index)} sessions cannot be valued in EUR"
        elif float(usable.median()) < LIQUIDITY_MIN_MEDIAN_VALUE_EUR:
            failures[instrument_id] = (
                f"liquidity_gate: median traded value EUR {float(usable.median()):,.0f} over {LIQUIDITY_WINDOW_SESSIONS} sessions "
                f"< EUR {LIQUIDITY_MIN_MEDIAN_VALUE_EUR:,.0f}"
            )
        elif zero_share > LIQUIDITY_MAX_ZERO_VOLUME_SHARE:
            failures[instrument_id] = f"liquidity_gate: zero-volume sessions {zero_share:.0%} > {LIQUIDITY_MAX_ZERO_VOLUME_SHARE:.0%}"
    return failures


def _history_run(
    ranked: Sequence[SimpleInstrumentScore],
    run_id: str,
    created_at: str,
    as_of: date,
    inputs_hash: str,
    eligibility: pd.DataFrame,
    version_registry_signature: str,
    baselines: Mapping[str, ForecastResult],
    *,
    provenance: str = BACKFILL_PROVENANCE,
) -> pd.DataFrame:
    frame = build_score_history_frame(ranked, run_id=run_id, created_at=created_at, version_registry_signature=version_registry_signature)
    board = simple_scoreboard_frame(list(ranked)).set_index("instrument_id")
    for column in _BASE_HISTORY_EXTRA:
        frame[column] = frame["instrument_id"].map(board[column])
    frame["research_promotion_allowed"] = frame["research_promotion_allowed"].map(lambda value: value is True)
    # Persist the resolved policy severities and reasons belonging to each
    # published score, rather than reconstructing gates from summary flags.
    gates_by_id = {
        score.display_id: json.dumps([
            {"gate_id": gate.gate_id, "passed": gate.passed, "severity": gate.severity.value, "reason": gate.message}
            for gate in score.authority_decision.gates
        ], sort_keys=True)
        if score.authority_decision is not None else "[]"
        for score in ranked
    }
    frame["gate_results"] = frame["instrument_id"].map(gates_by_id)
    unavailable_terms = {
        score.display_id: sorted(
            component.key for component in score.components if component.score_10 is None or str(component.status).casefold() != "ok"
        )
        for score in ranked
    }
    frame["provenance"] = provenance
    frame["as_of_date"] = as_of.isoformat()
    frame["as_of_inputs_hash"] = inputs_hash
    frame["pit_policy_version"] = PIT_POLICY_VERSION
    frame["pit_terms_unavailable"] = frame["instrument_id"].map(lambda key: "|".join(unavailable_terms.get(key, [])))
    frame["pit_coverage"] = json.dumps(_pit_coverage(ranked, eligibility), sort_keys=True)
    frame["survivorship_caveat"] = SURVIVORSHIP_CAVEAT
    for column in (
        "model_name", "model_version", "forecast_date", "horizon_days", "target_id", "quantile_method",
        "q10_return", "q50_return", "q90_return", "prob_positive_return", "prob_beat_benchmark",
        "probability_calibration_status", "calibration_status",
    ):
        frame[column] = frame["instrument_id"].map(lambda key: getattr(baselines.get(key), column, None))
    frame["forecast_provenance"] = frame["instrument_id"].map(
        lambda key: "baseline_only_non_calibrated" if key in baselines else "unavailable"
    )
    # The score engine labels the forecast by model components; the history carries only the uncalibrated baseline quantiles,
    # so a row with a baseline is "partial" (no TimesFM/Toto, no calibration), never "available".
    frame["forecast_status"] = frame["instrument_id"].map(lambda key: "partial" if key in baselines else "unavailable")
    frame["expected_return_order_value_source"] = "paper_bots_reference_order_value_eur"
    frame["snapshot_hash"] = ""
    frame["snapshot_hash"] = run_content_hash(frame)
    return frame


def _pit_coverage(ranked: Sequence[SimpleInstrumentScore], eligibility: pd.DataFrame) -> dict[str, object]:
    """Which score terms were available or unavailable (with the commonest reasons) in this run, and what was withheld."""

    terms: dict[str, dict[str, Any]] = {}
    for score in ranked:
        for component in score.components:
            entry = terms.setdefault(component.key, {"available": 0, "unavailable": 0, "reasons": Counter()})
            if component.score_10 is not None and str(component.status).casefold() == "ok":
                entry["available"] += 1
            else:
                entry["unavailable"] += 1
                entry["reasons"][str(component.why or component.explanation)[:140]] += 1
    summary = {
        key: {"available": value["available"], "unavailable": value["unavailable"], "reasons": dict(value["reasons"].most_common(3))}
        for key, value in sorted(terms.items())
    }
    return {
        "policy": PIT_POLICY_VERSION,
        "scored_instruments": len(ranked),
        "eligible_instruments": int(eligibility["eligible"].sum()) if not eligibility.empty else 0,
        "configured_instruments": int(len(eligibility)),
        "withheld_sources": list(WITHHELD_SOURCES),
        "terms": summary,
    }


def _flat_holdings(config: AppConfig, as_of: date) -> pd.DataFrame:
    """No portfolio: the score never depends on today's holdings (not point-in-time)."""

    return pd.DataFrame(
        [
            {
                "as_of_date": as_of, "etf_id": etf_id, "units": 0.0, "market_price": 1.0, "market_value_eur": 0.0,
                "current_weight": 0.0, "average_cost_eur": 1.0, "unrealised_gain_eur": 0.0, "unrealised_gain_pct": 0.0,
                "source": "backfill",
            }
            for etf_id in config.universe.enabled_ids
        ]
    )


def _inputs_hash(config: AppConfig, known: pd.DataFrame, fx: pd.DataFrame | None, as_of: date) -> str:
    """Identity of the as-of inputs: the price rows known at the date, the FX rows dated by then, the universe and the date."""

    digest = hashlib.sha256()
    digest.update(as_of.isoformat().encode())
    digest.update(",".join(sorted(config.universe.enabled_ids)).encode())
    columns = [column for column in ("etf_id", "date", "close", "adjusted_close", "volume", "currency", "as_traded_split_factor") if column in known.columns]
    if not known.empty:
        ordered = known[columns].astype({"date": str}).sort_values(["etf_id", "date"], kind="stable")
        digest.update(pd.util.hash_pandas_object(ordered, index=False).to_numpy().tobytes())
    if fx is not None and not fx.empty:
        fx_known = fx
        if "available_at" in fx.columns:
            fx_known = fx.loc[pd.to_datetime(fx["available_at"], errors="coerce", utc=True) < pd.Timestamp(as_of + timedelta(days=1), tz="UTC")]
        elif "as_of_date" in fx.columns:
            fx_known = fx.loc[pd.to_datetime(fx["as_of_date"], errors="coerce").dt.date <= as_of]
        digest.update(pd.util.hash_pandas_object(fx_known.astype(str), index=False).to_numpy().tobytes())
    return digest.hexdigest()


def _as_dates(values: pd.Series) -> pd.Series:
    """``pd.to_datetime(values, errors="coerce").dt.date``, with one ``date`` object per session (not one per row)."""

    stamps = pd.to_datetime(values, errors="coerce")
    codes, sessions = pd.factorize(stamps.dt.normalize(), use_na_sentinel=False)
    return pd.Series(pd.Series(sessions).dt.date.to_numpy(dtype=object)[codes], index=stamps.index, name=stamps.name, dtype=object)


def _concat(parts: Sequence[pd.DataFrame]) -> pd.DataFrame:
    usable = [part for part in parts if part is not None and not part.empty]
    return pd.concat(usable, ignore_index=True, sort=False) if usable else pd.DataFrame()


def _load_fx(prices: pd.DataFrame) -> pd.DataFrame:
    try:
        return fx_rates_for_prices(prices)
    except Exception:
        return pd.DataFrame()


def eligible_counts_by_year(eligibility: pd.DataFrame) -> pd.DataFrame:
    """Eligible instruments per year (the last session of each year) by asset type, from the eligibility log."""

    if eligibility.empty:
        return pd.DataFrame()
    frame = eligibility.copy()
    frame["year"] = frame["as_of_date"].astype(str).str[:4]
    last = frame.groupby("year")["as_of_date"].transform("max")
    final = frame.loc[frame["as_of_date"].eq(last) & frame["eligible"]]
    return final.groupby(["year", "asset_type"]).size().unstack(fill_value=0)


FUNDAMENTAL_TERMS = ("stock_value", "stock_quality", "analyst_revision", "etf_exposure", "etf_product_quality")
SMOKE_TEST_LABEL = "SMOKE TEST - price/partial data, not an assessment"


def term_coverage_by_year(history: pd.DataFrame) -> pd.DataFrame:
    """Share of scored instruments with each score term available, averaged over the runs of each year."""

    if history.empty or "pit_coverage" not in history.columns:
        return pd.DataFrame()
    rows = []
    for run_id, group in history.groupby("run_id", sort=False):
        coverage = json.loads(str(group["pit_coverage"].iloc[0]))
        for term, entry in coverage.get("terms", {}).items():
            total = entry["available"] + entry["unavailable"]
            if total:
                rows.append({"year": str(group["as_of_date"].iloc[0])[:4], "term": term, "share": entry["available"] / total})
    return pd.DataFrame(rows).groupby(["year", "term"])["share"].mean().unstack("year").round(3) if rows else pd.DataFrame()


def run_label(history: pd.DataFrame) -> str:
    """"SMOKE TEST" unless every fundamentals/holdings term had point-in-time data somewhere in the store."""

    coverage = term_coverage_by_year(history)
    missing = [term for term in FUNDAMENTAL_TERMS if term not in coverage.index or float(coverage.loc[term].max()) <= 0.0]
    if missing:
        return f"{SMOKE_TEST_LABEL} (no point-in-time data for: {', '.join(missing)})"
    return "full pipeline (point-in-time fundamentals and holdings present)"


def never_eligible(eligibility: pd.DataFrame) -> pd.DataFrame:
    """Instruments never eligible at any scored session, with their commonest reason."""

    if eligibility.empty:
        return pd.DataFrame(columns=["instrument_id", "reason"])
    rows = []
    for instrument_id, group in eligibility.groupby("instrument_id"):
        if group["eligible"].any():
            continue
        reason = Counter(group["reasons"]).most_common(1)[0][0]
        rows.append({"instrument_id": instrument_id, "asset_type": group["asset_type"].iloc[0], "reason": reason})
    return pd.DataFrame(rows)


__all__ = [
    "BackfillResult",
    "DEFAULT_EVERY_SESSIONS",
    "LIQUIDITY_MIN_MEDIAN_VALUE_EUR",
    "PIT_POLICY_VERSION",
    "SMOKE_TEST_LABEL",
    "SURVIVORSHIP_CAVEAT",
    "backfill_score_history",
    "config_fingerprint",
    "eligible_counts_by_year",
    "never_eligible",
    "run_label",
    "score_as_of",
    "session_dates",
    "term_coverage_by_year",
]
