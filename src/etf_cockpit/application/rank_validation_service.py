"""Read-only application service for point-in-time rank validation.

Open defaults: validate 1, 3, and 5 year windows from stored adjusted prices;
optional cost, cash, and fundamental evidence stays unavailable when absent.
Independent windows (including replay) use at most three worker threads;
results retain the requested window order and workers never persist evidence.
A third, shadow run ranks quality and value challengers built from the stored
period store; it never shares a policy with the promotion rankers.
With benchmark VWCE, decision dates before 2019-07-29 use the VWRL.AS-spliced
comparator (OD-2 b) when the stored proxy file matches its manifest hash; all
other dates, and every date without a valid proxy, use the stored VWCE rows.
With ``reconstructed_pit`` (OD-1 b, opt-in), prices and membership are read on the
reconstructed basis: a fetched bar counts as known at its session close, labelled.
Then a decision day without a complete dated snapshot reads the stored licensed intervals of ``scope`` known by
its cut-off (from ``membership_root``, default ``root``), labelled; unbound index members are a reported gap.
The shadow rows are cached per data revision under ``data/derived/cache`` (``shadow_cache=False`` bypasses it).
"""

from __future__ import annotations

import functools
import hashlib
import json
import math
import os
import sqlite3
import time
from collections.abc import Collection, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Sequence

import numpy as np
import pandas as pd
import pyarrow.parquet
import yaml

from etf_cockpit.analysis.decision.rank_validation import (
    LICENSED_INTERVALS,
    PriceMultiplier,
    RankerSpec,
    ReplayInputs,
    VALUE_INPUTS,
    active_members,
    attach_fundamental_evidence,
    composite_percentile,
    forward_comparator_frame,
    load_rank_validation_policy,
    membership_flag_true,
    price_knowledge_gap,
    price_momentum_risk_evidence,
    rank_validation_metrics,
    rank_validation_report_dict,
    research_policy,
    run_stored_rank_validation,
    value_challengers,
    value_dependence,
    window_coverage,
    window_decision_times,
)
from etf_cockpit.analysis.stock_evidence import metric_freshness_reason
from etf_cockpit.analysis.stock_labels import sector_label
from etf_cockpit.analysis.stock_universe import StockRecord, build_universe_evidence
from etf_cockpit.core.code_digest import code_digest
from etf_cockpit.core.paths import CONFIG_DIR
from etf_cockpit.data.duckdb_store import load_prices, price_manifest_path, read_price_manifest
from etf_cockpit.data.ecb_cash import CASH_RATES_FILE, forward_cash_returns
from etf_cockpit.data.local_storage import TransactionalStore
from etf_cockpit.data.fx_data import EurRateBook, load_fx_rates, major_currency
from etf_cockpit.data.import_pipeline import reconstructed_price_availability
from etf_cockpit.data.provenance import sha256_dataframe
from etf_cockpit.portfolio.benchmark_reference import (
    VWCE_PROXY_FILE,
    VWCE_PROXY_SYMBOL,
    VWCE_SPLICE_DATE,
    vwce_benchmark_series,
)
from etf_cockpit.validation.inference import LEVEL, S02_VERSION, evaluate_claim, select_trial


_MEMBERSHIP_COLUMNS = {"instrument_id", "valid_from", "valid_to", "known_at", "snapshot_date", "snapshot_complete"}
_PRICE_RELATIVE = Path("data") / "validated" / "prices" / "prices_daily.parquet"
_FX_RELATIVE = Path("data") / "clean" / "fx.parquet"
_DEFAULT_SCOPE = "listing:euronext_oslo:all"
_VWCE_ID = "VWCE"  # the universe id (configs/universe.yaml)
_VWCE_PROXY_RELATIVE = Path("data") / "reference" / f"{VWCE_PROXY_FILE}.parquet"
_SHADOW_VERSION = "shadow-quality-value-v1"
_SHADOW_CACHE_RELATIVE = Path("data") / "derived" / "cache" / "rank_validation_shadow"
# stock-evidence metric -> (challenger column, sign); a "_neg" column carries the negated metric (high is bad)
_SHADOW_METRICS = (
    ("gross_profitability", "gross_profitability", 1.0),
    ("accruals", "sloan_accruals_neg", -1.0),
    ("dilution", "net_share_issuance_neg", -1.0),
    ("piotroski_f", "piotroski_f", 1.0),
    ("shareholder_yield", "shareholder_yield", 1.0),
)
# A shadow row is built once per filing version, so a market-cap denominator is the one known at that filing (FINAL-08).
_SHADOW_VALUATION_BASIS = {
    "shareholder_yield": "filing_version_price: trailing distributions / market cap at the filing's knowledge time; "
                         "not repriced at later decision dates",
}
_SHADOW_COMPONENTS = tuple(column for _, column, _ in _SHADOW_METRICS) + ("asset_growth_neg",)
_SHADOW_COLUMNS = ["instrument_id", "effective_at", "known_at", *_SHADOW_COMPONENTS,
                   *(f"{column}_as_of" for column in _SHADOW_COMPONENTS)]
_S01_VERSION = "s01-value-quality-v1"
_S01_CONFIG_PATH = CONFIG_DIR / "target_strategy_s01_v1.yaml"
_S01_CACHE_RELATIVE = Path("data") / "derived" / "cache" / "rank_validation_s01"
_S01_ROW_COLUMNS = ("instrument_id", "effective_at", "known_at", "s01_pe", "s01_pb", "s01_quality", "s01_sector_known",
                    "quality_score", "value_score", "momentum_score", "v3_score", *VALUE_INPUTS)
_S01_PROJECTION_SAMPLE = 12  # decision times measured before the run is projected
_S01_PROJECTION_LIMIT_SECONDS = 3600.0
# every price column a reader of the report reads (replay, comparators, shadow market inputs, VWCE splice); the rest stay unread
_PRICE_COLUMNS = frozenset({
    "instrument_id", "etf_id", "date", "known_at", "adjusted_close", "delisted", "delisting_return",
    "close", "currency", "dividends", "stock_splits", "actions_evidenced", "as_traded_split_factor", "available_at",
    "source",
})
# the columns the window replays read; the shadow and splice inputs are not kept through the replays
_WINDOW_COLUMNS = ("instrument_id", "date", "known_at", "adjusted_close", "currency", "delisted", "delisting_return")


def _read_table(path: Path | None, columns: frozenset[str] | None = None) -> pd.DataFrame:
    """The table at ``path`` (empty when absent); with ``columns``, only those of its columns, in file order."""

    if path is None or not path.is_file():
        return pd.DataFrame()
    if path.suffix.lower() != ".parquet":
        return pd.read_csv(path, usecols=None if columns is None else columns.__contains__)
    names = None if columns is None else [name for name in pyarrow.parquet.read_schema(path).names if name in columns]
    return pd.read_parquet(path, columns=names)


def _read_prices(path: Path) -> pd.DataFrame:
    """The stored price table: the month store of the parquet ``path`` when there is one, else the file as ``_read_table``.

    The month store is read through ``load_prices`` (same columns, file order); ``date`` stays the datetime column the file gave.
    """

    manifest = read_price_manifest(path) if path.suffix.lower() == ".parquet" else None
    if manifest is None:
        return _read_table(path, _PRICE_COLUMNS)
    first = next(iter(json.loads(manifest)["months"].values()), None)
    if first is None:
        return pd.DataFrame()
    names = pyarrow.parquet.read_schema(price_manifest_path(path).parent / first["file"]).names
    prices = load_prices(path, columns=[name for name in names if name in _PRICE_COLUMNS])
    if "date" in prices:
        prices["date"] = pd.to_datetime(prices["date"])
    return prices


def _load_membership(
    path: Path | None, root: Path, scope: str, as_known_at: datetime, reconstructed: bool
) -> pd.DataFrame:
    if path is not None:
        return _read_table(path)
    from etf_cockpit.data.universe_membership import membership_frame

    return membership_frame(scope, as_known_at, root=root, reconstructed=reconstructed)


def _interval_membership(
    memberships: pd.DataFrame, root: Path, scope: str, cutoffs: Sequence[str]
) -> tuple[pd.DataFrame, list[str]]:
    """OD-1 b: each cut-off day without a complete dated snapshot takes the ``scope`` intervals that cover it and are
    known by the cut-off (``ListingHistory``, reconstructed rule), labelled ``LICENSED_INTERVALS``; also returns
    those days. A complete dated snapshot wins for its day; a day without such intervals keeps its rows. Self
    captures enter only as complete dated snapshots; their closures still end older licensed intervals."""

    from etf_cockpit.data.replay_membership import RECONSTRUCTED_PIT, ListingHistory

    history = ListingHistory._listing_records(root, reconstructed=True)
    history = replace(history, revisions=tuple(row for row in history.revisions if row["scope"] == scope),
                      captures=tuple(row for row in history.captures if row["scope"] == scope))
    if not any(row["source_kind"] == "licensed" for row in history.revisions):  # no licensed intervals: frame as loaded
        return memberships, []
    complete = memberships["snapshot_complete"].map(membership_flag_true).groupby(memberships["snapshot_date"].astype(str)).all()
    rows: list[dict[str, object]] = []
    used: list[str] = []
    for text in sorted(set(cutoffs)):
        day, cutoff = text[:10], pd.Timestamp(text).to_pydatetime()
        if complete.get(day, False):
            continue
        eligible = set(history.snapshot(cutoff, history.instrument_ids).eligible_ids)
        covering: dict[str, dict[str, object]] = {}
        for row in history.intervals_as_of(cutoff):
            key = str(row["instrument_id"])
            if row["source_kind"] == "licensed" and key in eligible and str(row["valid_from"]) <= day and (row["valid_to"] is None or day < str(row["valid_to"])):
                covering[key] = max(covering.get(key, row), row, key=lambda item: str(item["valid_from"]))
        if covering:
            used.append(day)
            rows += [{
                "instrument_id": key, "valid_from": row["valid_from"], "valid_to": row["valid_to"],
                "known_at": row["known_at"], "snapshot_date": day, "snapshot_complete": False,
                "pit_basis": RECONSTRUCTED_PIT, "membership_basis": LICENSED_INTERVALS,
            } for key, row in sorted(covering.items())]
    if not used:
        return memberships, used
    kept = memberships.loc[~memberships["snapshot_date"].astype(str).isin(used)]
    return pd.concat([kept, pd.DataFrame(rows)], ignore_index=True), used


def _unbound_index_members(root: Path, scope: str) -> dict[str, object]:
    """Index members of ``scope`` without an instrument binding (census sidecar): a coverage gap, never filled."""

    from etf_cockpit.data.sp500_capture import COVERAGE_RELATIVE_PATH

    census = _read_table(root / COVERAGE_RELATIVE_PATH)
    if not {"scope", "binding_status", "reason"} <= set(census.columns):
        return {"status": "unavailable", "reason": "index coverage census is missing"}
    unbound = census.loc[census["scope"].eq(scope) & census["binding_status"].ne("bound")]
    return {"intervals": int(len(unbound)), "by_reason": {str(key): int(value) for key, value in unbound["reason"].value_counts().items()}}


def _vwce_comparator_prices(root: Path, prices: pd.DataFrame) -> tuple[pd.DataFrame | None, str | None]:
    """Prices whose VWCE rows are the VWRL.AS-spliced benchmark series, else ``(None, reason)``: stored rows only.

    Proxy rows on a day that is no stored session are dropped (not filled): the comparator keeps the replay sessions.
    """

    parquet = root / _VWCE_PROXY_RELATIVE
    try:
        proxy = pd.read_parquet(parquet)
        manifest = json.loads(parquet.with_suffix(".json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, "proxy_file_missing"
    except (OSError, ValueError, pyarrow.ArrowException):
        return None, "proxy_file_unreadable"
    if not {"date", "adjusted_close", "known_at"} <= set(proxy.columns):
        return None, "proxy_file_unreadable"
    if not isinstance(manifest, dict) or manifest.get("source_hash") != sha256_dataframe(proxy):
        return None, "proxy_hash_mismatch"
    is_vwce = prices["instrument_id"].astype(str).eq(_VWCE_ID)
    series = vwce_benchmark_series(prices.loc[is_vwce], proxy)
    if series is None:
        return None, "splice_unavailable"
    sessions = set(pd.to_datetime(prices["date"].unique(), errors="coerce").normalize())
    is_proxy = series["benchmark_basis"].eq("proxy")
    series = series.loc[~is_proxy | pd.to_datetime(series["date"].where(is_proxy)).dt.normalize().isin(sessions)]
    # the comparator reads only the other instruments' session dates: one row per date, not a second full price frame
    others = prices.loc[~is_vwce, ["instrument_id", "date"]].drop_duplicates("date")
    return pd.concat([others, series.assign(instrument_id=_VWCE_ID)], ignore_index=True), None


@functools.cache
def _code_version() -> str:
    """sha256 of the compiled kernels and the static import closure of this module (the shadow-rows code)."""

    import etf_cockpit

    return code_digest(Path(etf_cockpit.__file__).parent, __name__)


def _shadow_rows(root: Path, prices: pd.DataFrame, *, reconstructed: bool = False, cache: bool = True) -> pd.DataFrame:
    """One row per instrument and ``known_at`` version of the period store: the challenger columns as known then.

    The stock-evidence build runs at each version's ``known_at``, so a row holds only facts learned by then.
    A metric that is unavailable stays NaN; nothing is filled. With ``cache``, the rows are kept per data revision
    (sha256 of the period store, snapshots, FX, the price rows used, the PIT basis, the stock config and the code).
    """

    from etf_cockpit.analysis import stock_metrics as sm
    from etf_cockpit.analysis.stock_evidence import build_stock_evidence
    from etf_cockpit.analysis.stock_universe import (
        as_traded_kernel_ready, as_traded_prefixes, market_inputs, with_as_traded_factors,
    )
    from etf_cockpit.data import stock_fundamentals as store

    frame = store.read_periods(root)
    if frame.empty:
        return pd.DataFrame(columns=_SHADOW_COLUMNS)
    config = store.load_stock_config(root)
    chain = list((config.get("sources", {}) or {}).get("chain", ["sec_edgar", "esef", "yfinance"]))
    snapshots, fx = store.read_snapshots(root), store.read_fx(root)
    traded = pd.DataFrame()
    if "close" in prices:
        dates = pd.to_datetime(prices["date"], errors="coerce")
        if getattr(dates.dt, "tz", None) is not None:
            dates = dates.dt.tz_localize(None)  # session dates are calendar days; market_inputs compares them tz-naive
        traded = prices.copy(deep=False)  # read only: date and _known are new arrays, no second copy of every column
        traded["date"] = dates.dt.normalize()
        traded = traded.dropna(subset=["date"]) if traded["date"].isna().any() else traded
        # a bar is usable once known: its stored stamp, else the end of its session day (the rule market_inputs applies)
        traded["_known"] = (
            pd.to_datetime(traded["known_at"], errors="coerce", utc=True) if "known_at" in traded
            else (traded["date"] + pd.Timedelta(days=1)).dt.tz_localize("UTC")
        )
    path = None
    if cache:
        ids = set(frame["instrument_id"].astype(str))
        used = traded.loc[traded["instrument_id"].astype(str).isin(ids)] if not traded.empty else traded
        parts = [sha256_dataframe(item) for item in (frame, snapshots, fx, used)]
        parts += [json.dumps(config, sort_keys=True, default=str), reconstructed, _code_version()]
        path = root / _SHADOW_CACHE_RELATIVE / f"{hashlib.sha256(json.dumps(parts).encode('utf-8')).hexdigest()}.parquet"
        if path.is_file():
            return pd.read_parquet(path)
    # grouped once: a per-instrument mask scanned the full price frame once per instrument
    period_rows = store.group_rows(frame)
    price_rows = store.group_rows(traded) if not traded.empty else None
    rows: list[dict[str, object]] = []
    for instrument in sorted(frame["instrument_id"].astype(str).unique()):
        periods = store.periods_for(instrument, period_rows(instrument), chain)
        history = price_rows(instrument).sort_values("date") if price_rows is not None else traded
        versions = [(known, visible) for known in sorted({period.known_at for period in periods}) if (visible := sm.known_periods(periods, known))]
        # The kernel reads only eligible price rows. The full split series reverses vendor back-adjustment.
        stamps = history["_known"] if not history.empty else None
        bars_all = history.drop(columns="_known") if stamps is not None else history
        prepared = None
        if stamps is not None and stamps.notna().all() and stamps.is_monotonic_increasing and as_traded_kernel_ready(bars_all):
            cuts = np.array([pd.Timestamp(known).tz_convert("UTC").tz_localize(None) for known, _ in versions], dtype="datetime64[ns]")
            ends = np.searchsorted(stamps.to_numpy(dtype="datetime64[ns]"), cuts, side="right")
            prepared = as_traded_prefixes(bars_all, [(len(bars_all), known) for known, _ in versions])
        elif stamps is not None:
            bars_all = with_as_traded_factors(bars_all)
        for index, (known, visible) in enumerate(versions):
            if prepared is None:
                bars = bars_all.loc[stamps <= known] if stamps is not None else bars_all
            else:
                bars = bars_all.iloc[: ends[index]]
            market = market_inputs(
                bars, store.latest_snapshot(instrument, snapshots, known), visible[-1].currency, known, fx, config,
                None if prepared is None else prepared[index],
            )
            metrics = build_stock_evidence(instrument, periods, known, market, None, config).metrics
            row: dict[str, object] = {
                "instrument_id": instrument, "effective_at": visible[-1].period_end.isoformat(), "known_at": known.isoformat(),
            }
            for key, column, sign in _SHADOW_METRICS:
                metric = metrics.get(key)
                row[column] = sign * float(metric.value) if metric is not None and metric.available else float("nan")
                row[f"{column}_as_of"] = metric.as_of if metric is not None else None
            latest = sm.latest_balance(visible, ["total_assets"])
            prior = sm.opening_balance(visible, latest.period_end, ["total_assets"]) if latest is not None else None
            row["asset_growth_neg"] = (
                -(latest.values["total_assets"] / prior.values["total_assets"] - 1.0)
                if prior is not None and prior.currency == latest.currency and prior.values["total_assets"] > 0
                else float("nan")
            )
            row["asset_growth_neg_as_of"] = latest.period_end.isoformat() if latest is not None else None
            rows.append(row)
    result = pd.DataFrame(rows, columns=_SHADOW_COLUMNS)
    if path is not None:
        temp = path.with_name(f"{path.stem}.{os.getpid()}.tmp")
        try:  # a cache that cannot be written (read-only root) only costs the next run its reuse
            path.parent.mkdir(parents=True, exist_ok=True)
            result.to_parquet(temp)
            os.replace(temp, path)
        except OSError:
            temp.unlink(missing_ok=True)
    return result


@dataclass(frozen=True)
class S01Config:
    """The frozen parameters of the target strategy S-01 (``configs/target_strategy_s01_v1.yaml``)."""

    version: str
    pe_percentile_max: float
    quality_score_min: float
    minimum_eligible: int
    sector_basis: str
    top_n: tuple[int, ...]
    holding_period_sessions: tuple[int, ...]
    benchmarks: tuple[str, ...]
    forward_mode: str
    max_consensus_age_days: int
    sha256: str  # of the file bytes


def _exact_keys(value: object, keys: Sequence[str], name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or set(value) != set(keys):
        raise ValueError(f"{name} must have exactly the keys {sorted(keys)}")
    return value


def _positive_ints(value: object, name: str) -> tuple[int, ...]:
    if not isinstance(value, list) or not value or any(isinstance(item, bool) or not isinstance(item, int) or item <= 0 for item in value):
        raise ValueError(f"{name} must be a non-empty list of positive integers")
    return tuple(value)


def _number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def load_s01_config(path: str | Path = _S01_CONFIG_PATH) -> S01Config:
    """Load S-01; an unknown or missing key and an invalid value are rejected."""

    content = Path(path).read_bytes()
    parsed = _exact_keys(
        yaml.safe_load(content.decode("utf-8")),
        ("schema_version", "version", "eligibility", "selection", "holding_period_sessions", "benchmarks", "forward_leg"),
        "target strategy S-01",
    )
    if parsed["schema_version"] != 1 or not str(parsed["version"]).strip():
        raise ValueError("target strategy S-01 requires schema_version 1 and a version")
    eligibility = _exact_keys(
        parsed["eligibility"], ("pe_percentile_max", "quality_score_min", "minimum_eligible", "sector_basis"), "eligibility",
    )
    selection = _exact_keys(parsed["selection"], ("top_n",), "selection")
    forward = _exact_keys(parsed["forward_leg"], ("mode", "max_consensus_age_days"), "forward_leg")
    top_n = _positive_ints(selection["top_n"], "top_n")
    holdings = _positive_ints(parsed["holding_period_sessions"], "holding_period_sessions")
    percentile = _number(eligibility["pe_percentile_max"], "pe_percentile_max")
    minimum = eligibility["minimum_eligible"]
    benchmarks = parsed["benchmarks"]
    if not 0.0 < percentile <= 1.0:
        raise ValueError("pe_percentile_max must be in (0, 1]")
    if eligibility["sector_basis"] not in {"point_in_time", "latest_label"}:
        raise ValueError("sector_basis must be point_in_time or latest_label")
    if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 2 * max(top_n):
        raise ValueError("minimum_eligible must be an integer of at least twice the largest top_n")
    if not isinstance(benchmarks, list) or not benchmarks or any(not isinstance(item, str) or not item.strip() for item in benchmarks):
        raise ValueError("benchmarks must be a non-empty list of instrument ids")
    if forward["mode"] != "prospective_only":
        raise ValueError("forward_leg.mode must be prospective_only")
    (age,) = _positive_ints([forward["max_consensus_age_days"]], "max_consensus_age_days")
    return S01Config(
        version=str(parsed["version"]).strip(), pe_percentile_max=percentile,
        quality_score_min=_number(eligibility["quality_score_min"], "quality_score_min"), minimum_eligible=minimum,
        sector_basis=str(eligibility["sector_basis"]), top_n=top_n, holding_period_sessions=holdings,
        benchmarks=tuple(item.strip() for item in benchmarks), forward_mode=str(forward["mode"]),
        max_consensus_age_days=age, sha256=hashlib.sha256(content).hexdigest(),
    )


def s01_scores(frame: pd.DataFrame, config: S01Config) -> pd.DataFrame:
    """Columns ``s01_score`` (NaN = no score) and ``s01_eligible``. ``frame``: the members of one decision time."""

    pe, pb, quality = frame["s01_pe"], frame["s01_pb"], frame["s01_quality"]
    has_pe = pe.notna() & (pe > 0)
    pe_percentile = pe.where(has_pe).rank(pct=True)  # average rank / count of positive P/E
    eligible = (
        frame["s01_sector_known"].astype(bool) & has_pe & (pe_percentile <= config.pe_percentile_max)
        & pb.notna() & (pb > 0) & quality.notna() & (quality >= config.quality_score_min)
    )
    if int(eligible.sum()) < config.minimum_eligible:
        eligible = eligible & False
    chosen = frame.loc[eligible]
    ranks = pd.concat([
        (1.0 / chosen["s01_pe"]).rank(pct=True),  # earnings yield
        (1.0 / chosen["s01_pb"]).rank(pct=True),  # book yield
        chosen["s01_quality"].rank(pct=True),
    ], axis=1)
    return pd.DataFrame({"s01_score": ranks.mean(axis=1).reindex(frame.index), "s01_eligible": eligible})


def s01_forward_eligible(
    *, close: float, trailing_pe: float, eps_current: float | None, consensus_known_at: datetime | None,
    cutoff: datetime, quote_currency: str, financial_currency: str, split_dates: Sequence[date], max_age_days: int,
) -> bool:
    """The forward leg of S-01 (prospective only): any missing part makes the member not eligible."""

    if consensus_known_at is None or consensus_known_at > cutoff or cutoff - consensus_known_at > timedelta(days=max_age_days):
        return False
    if eps_current is None or not math.isfinite(eps_current) or eps_current <= 0:
        return False
    if not quote_currency or quote_currency != financial_currency:
        return False
    if any(consensus_known_at.date() <= day <= cutoff.date() for day in split_dates):
        return False
    return close / eps_current < trailing_pe


def _s01_metric(evidence: object, key: str, cutoff: datetime, stale_days: int) -> float:
    """A metric counts only when it is available and fresh at the cut-off (the rule of the stock pages); else NaN."""

    metric = None if evidence is None else evidence.metrics.get(key)
    if metric is None or not metric.available or metric_freshness_reason(metric, cutoff, stale_days) is not None:
        return float("nan")
    return float(metric.value) if metric.value is not None and math.isfinite(float(metric.value)) else float("nan")


def _s01_rows(
    root: Path, prices: pd.DataFrame, inputs: ReplayInputs, decision_times: Sequence[str], policy, config: S01Config,
    *, cache: bool = True,
) -> tuple[pd.DataFrame | None, dict[str, object]]:
    """One row per point-in-time member and decision time: the S-01 inputs as known at the cut-off, then the scores.

    The values come from ``build_universe_evidence`` (the builder of the stock pages). Returns the rows (None when
    the projected run exceeds 60 minutes) and ``{"seconds_per_decision_time", "cache", "no_members", ...}``.
    """

    from etf_cockpit.data import stock_fundamentals as store

    times = sorted(set(decision_times))
    stock_config = store.load_stock_config(root)
    stale_days = int((stock_config.get("reporting", {}) or {}).get("max_balance_staleness_days", 400))
    path = None
    if cache:
        periods = store.read_periods(root)
        ids = set(periods["instrument_id"].astype(str)) if not periods.empty else set()
        used = prices.loc[prices["instrument_id"].astype(str).isin(ids)]
        parts = [sha256_dataframe(item) for item in (periods, store.read_snapshots(root), store.read_fx(root), used, inputs.memberships)]
        parts += [json.dumps(stock_config, sort_keys=True, default=str), _code_version(), policy.minimum_universe_support,
                  times, config.sha256, _S01_VERSION]
        path = root / _S01_CACHE_RELATIVE / f"{hashlib.sha256(json.dumps(parts, default=str).encode('utf-8')).hexdigest()}.parquet"
        if path.is_file():
            rows = pd.read_parquet(path)
            seen = set(rows["known_at"].astype(str))
            return rows, {"seconds_per_decision_time": None, "cache": "hit",
                          "no_members": {text: "no_rows_in_cache" for text in times if text not in seen}}
    latest_sector: dict[str, str] = {}
    if config.sector_basis == "latest_label":  # labelled look-ahead: the latest stored label for every date
        snapshots = store.read_snapshots(root)
        snapshot_rows = store.group_rows(snapshots)
        far = datetime(9999, 12, 31, tzinfo=timezone.utc)
        latest_sector = {
            str(item): str((store.latest_snapshot(str(item), snapshot_rows(str(item)), far) or {}).get("sector") or "")
            for item in snapshots["instrument_id"].astype(str).unique()
        } if not snapshots.empty else {}
    traded = prices.rename(columns={"instrument_id": "etf_id"})
    frames: list[pd.DataFrame] = []
    no_members: dict[str, str] = {}
    started = time.perf_counter()
    built = 0
    for text in times:
        cutoff = pd.Timestamp(text)
        active = active_members(inputs, cutoff, policy.minimum_universe_support)
        if isinstance(active, str):
            no_members[text] = active
            continue
        names = sorted(active["instrument_id"].astype(str))
        records = [StockRecord(name, name, name, "", "", latest_sector.get(name, "")) for name in names]
        moment = cutoff.to_pydatetime()
        universe = build_universe_evidence(records, traded, moment, root=root, config=stock_config)
        rows = []
        for name in names:
            evidence = universe.evidence.get(name)
            quality = None if evidence is None else evidence.components.get("stock_quality")
            score = None if quality is None else quality.score_10
            subs = {item.key: item.score for item in getattr(evidence.components.get("stock_value"), "inputs", ())} if evidence else {}
            rows.append({
                **{key: float(subs[key]) if subs.get(key) is not None else float("nan") for key in VALUE_INPUTS},
                "instrument_id": name, "effective_at": text, "known_at": text,
                "s01_pe": _s01_metric(evidence, "pe", moment, stale_days), "s01_pb": _s01_metric(evidence, "pb", moment, stale_days),
                "s01_quality": float(score) if score is not None and math.isfinite(float(score)) else float("nan"),
                "s01_sector_known": bool(sector_label(getattr(universe.profiles.get(name), "sector", None))),
                "quality_score": float("nan"), "value_score": float("nan"), "momentum_score": float("nan"), "v3_score": float("nan"),
            })
        frame = pd.DataFrame(rows)
        frames.append(frame.join(s01_scores(frame, config)))
        built += 1
        if built == _S01_PROJECTION_SAMPLE:
            projected = (time.perf_counter() - started) / built * len(times)
            if projected > _S01_PROJECTION_LIMIT_SECONDS:
                return None, {"projected_seconds": projected, "sample_decision_times": built}
    seconds = (time.perf_counter() - started) / built if built else None
    result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(
        columns=[*_S01_ROW_COLUMNS, "s01_score", "s01_eligible"])
    if path is not None and frames:
        temp = path.with_name(f"{path.stem}.{os.getpid()}.tmp")
        try:  # a cache that cannot be written (read-only root) only costs the next run its reuse
            path.parent.mkdir(parents=True, exist_ok=True)
            result.to_parquet(temp)
            os.replace(temp, path)
        except OSError:
            temp.unlink(missing_ok=True)
    return result, {"seconds_per_decision_time": seconds, "cache": "miss" if cache else "off", "no_members": no_members}


def _cash_frame(root: Path, sessions: Sequence[date], holding: int, delay: int) -> pd.DataFrame | None:
    """The forward cash returns of ``holding`` sessions from the stored ECB overnight rates; None without the file."""

    path = root / "data" / "reference" / f"{CASH_RATES_FILE}.parquet"
    if not path.is_file():
        return None
    return forward_cash_returns(pd.read_parquet(path), list(sessions), holding, delay)


def _s01_eligibility(rows: pd.DataFrame, times: Sequence[str]) -> list[dict[str, object]]:
    """Per decision time: the members, those with a known sector, with a positive P/E, and the eligible ones."""

    by_time = {text: frame for text, frame in rows.groupby(rows["known_at"].astype(str))} if not rows.empty else {}
    entries = []
    for text in sorted(times):
        frame = by_time.get(text)
        entries.append({
            "decision_time": text,
            "members": 0 if frame is None else int(len(frame)),
            "sector_known": 0 if frame is None else int(frame["s01_sector_known"].astype(bool).sum()),
            "positive_pe": 0 if frame is None else int((frame["s01_pe"] > 0).sum()),
            "eligible": 0 if frame is None else int(frame["s01_eligible"].astype(bool).sum()),
        })
    return entries


def _eur_price_multiplier(fx: pd.DataFrame) -> PriceMultiplier:
    @functools.lru_cache(maxsize=4)
    def book(cutoff: pd.Timestamp) -> EurRateBook:
        return EurRateBook(fx, known_by=cutoff)

    @functools.cache
    def rate(currency: str, day: date, cutoff: pd.Timestamp) -> float | None:
        value = float(book(cutoff).series(currency, (day,)).rates.iloc[0])
        return value if np.isfinite(value) and value > 0 else None

    def multiplier(currency: object, day: date, cutoff: pd.Timestamp) -> float | None:
        major = major_currency(currency)
        if major == "EUR":
            return 1.0
        return rate(major, day, cutoff) if major else None

    return multiplier


def _s01_prepare(
    root: Path, full_prices: pd.DataFrame, inputs: ReplayInputs, prices: pd.DataFrame, years: Sequence[int], policy,
) -> dict[str, object]:
    """Everything S-01 needs from the whole report, or ``{"status": "unavailable", "reason": ...}``."""

    from etf_cockpit.data import stock_fundamentals as store

    config = load_s01_config()
    if not (root / "data" / "reference" / f"{CASH_RATES_FILE}.parquet").is_file():
        return {"status": "unavailable", "reason": "ecb_cash_rates_missing"}
    periods = store.read_periods(root)
    if periods.empty:
        return {"status": "unavailable", "reason": "stock_fundamentals_store_empty"}
    steps: dict[int, dict[int, tuple[tuple[str, ...], dict[str, str]]]] = {}
    for window_years in years:
        if window_coverage(prices, window_years)["sufficient"]:
            steps[window_years] = {
                holding: window_decision_times(
                    prices, window_years, step_sessions=holding, holding_period_sessions=holding,
                    execution_delay_sessions=policy.execution_delay_sessions,
                ) for holding in config.holding_period_sessions
            }
    times = sorted({text for window in steps.values() for found, _ in window.values() for text in found})
    if not times:
        return {"status": "unavailable", "reason": "no_decision_times"}
    rows, info = _s01_rows(root, full_prices, inputs, times, policy, config)
    if rows is None:
        return {"status": "unavailable", "reason": "s01_evidence_projected_above_60_minutes", **info}
    analyst = periods.loc[periods["period_type"].astype(str).eq("ANALYST") & periods["eps_current"].notna()] if "eps_current" in periods else periods.iloc[0:0]
    return {
        "status": "built", "config": config, "rows": rows, "info": info, "steps": steps,
        "first_consensus_known_at": None if analyst.empty else str(pd.to_datetime(analyst["known_at"], utc=True).min().isoformat()),
    }


class InferenceLedgerError(RuntimeError):
    """A trial id is registered with another definition: a changed definition needs a new trial id (S-02)."""


_S01_COST_BASIS = "round_trip_cost_on_every_position_every_period"
_S02_FLAGS = {"promotion_applied": False, "rank_authority": False, "execution_allowed": False}
_S02_TEXT = {  # the words of S-02 section 6; the report never says rejected, confirmed, proven or significant
    "supported_on_development": "Supported on development data only (exploratory).",
    "supported_retrospective": "Supported on reconstructed history; no authority.",
    "supported": "Supported.",
}
_S02_REFUSED = {"status": "refused", "reason": "holdout_already_used"}
_S02_LIMITS = {  # what the inference does not cover (AUD-042.a, .c, .d; H-42, H-43)
    "dependence_model": "ar1_on_non_overlapping_periods",
    "not_covered": ["dependence_beyond_lag_1", "skewness_below_minus_1"],
    "cost_basis": _S01_COST_BASIS,
    "benchmark_return_basis": "adjusted_close_total_return",
}


def _s02_words(status: str, source: Mapping[str, object] | None = None, reason: str = "") -> str:
    if status == "not_evaluable":
        return f"Not evaluable: {reason}."
    if status == "not_supported":
        mde = max(item["mde"] for item in source["benchmarks"].values())  # type: ignore[index, union-attr]
        return f"Not supported. The data could detect a mean excess return of {mde:.4f} per period."
    return _S02_TEXT[status]


def _s02_unavailable(reason: str) -> dict[str, object]:
    return {"version": S02_VERSION, "status": "not_evaluable", "reason": reason,
            "text": _s02_words("not_evaluable", reason=reason), **_S02_FLAGS}


def _s02_prospective_periods(holding: int) -> int:
    return 12 if holding <= 21 else 9  # fixed at registration (S-02 stage 5)


def _s02_ends(rows: pd.DataFrame) -> dict[str, str]:
    """Decision time -> end date of its forward window; a time without an outcome window has none."""

    if rows.empty or "forward_window_end" not in rows:
        return {}
    found = rows.dropna(subset=["forward_window_end"]).drop_duplicates("decision_time")
    return {str(text): str(end)[:10] for text, end in zip(found["decision_time"], found["forward_window_end"])}


def _s02_trial(runs: Mapping[str, Mapping[str, object]]) -> dict[str, object]:
    """One S-02 trial from its replays (one per benchmark)."""

    first = next(iter(runs.values()))
    ends: dict[str, str] = {}
    for run in runs.values():
        for text, end in run["ends"].items():  # type: ignore[union-attr]
            ends.setdefault(text, end)
    return {
        "ranker": first["ranker"], "top_n": first["policy"].top_n, "holding": first["policy"].holding_period_sessions,  # type: ignore[attr-defined]
        "definition_sha256": first["definition_sha256"], "times": first["times"], "holdout_times": first["holdout_times"],
        "ends": ends, "runs": dict(runs),
    }


def _s02_series(run: Mapping[str, object], times: Sequence[str]) -> list[float | None]:
    """d_k = top-N net return - benchmark net return of ``times``; None where a period has no portfolio or benchmark return."""

    rows = run["rows"]
    if rows.empty or "decision_time" not in rows:  # type: ignore[union-attr]
        return [None] * len(times)  # the replay made no row: no period has a return
    stage = rows.loc[rows["decision_time"].astype(str).isin(set(times))]  # type: ignore[index]
    metrics = rank_validation_metrics(stage, run["ranker"], policy=run["policy"])  # type: ignore[arg-type]
    per_decision = {item["decision_time"]: item for item in metrics.get("per_decision", [])}  # type: ignore[union-attr]
    values: list[float | None] = []
    for text in times:
        item = per_decision.get(text) or {}
        top, benchmark = item.get("top_net_return"), item.get("benchmark_net_return")
        finite = all(value is not None and math.isfinite(value) for value in (top, benchmark))
        values.append(float(top) - float(benchmark) if finite else None)
    return values


def _s02_stage_times(times: Sequence[str], holdout_times: Sequence[str], ends: Mapping[str, str]) -> list[str]:
    """The development periods: before the holdout, and only those whose window ends before its first decision day."""

    held = set(holdout_times)
    if not held:
        return []
    first = min(held)[:10]
    return [text for text in sorted(times) if text not in held and (ends.get(text) is None or ends[text] < first)]


def _s02_claim(excess: Mapping[str, Sequence[float | None]], level: float, holding: int) -> dict[str, object]:
    claim = evaluate_claim(excess, level=level)
    for item in claim.get("benchmarks", {}).values():  # type: ignore[union-attr]
        item["mde_per_year"] = item["mde"] * 252.0 / holding
    return claim


def _s02_register(store: TransactionalStore, trial_id: str, trial: Mapping[str, object], now: datetime) -> dict[str, object]:
    payload = {
        "trial_id": trial_id, "definition_sha256": trial["definition_sha256"], "ranker": trial["ranker"],
        "top_n": trial["top_n"], "holding_period_sessions": trial["holding"], "benchmarks": sorted(trial["runs"]),  # type: ignore[arg-type]
        "protocol_version": S02_VERSION, "registered_at": now.isoformat(),
        "prospective_periods": _s02_prospective_periods(int(trial["holding"])),  # type: ignore[arg-type]
    }
    with store.transaction() as connection:  # read first: the store would overwrite an existing record
        record = store.get("inference.trial", trial_id)
        if record is None:
            return store.put_in_transaction(connection, "inference.trial", trial_id, payload).payload
    if record.payload["definition_sha256"] != payload["definition_sha256"]:
        raise InferenceLedgerError(f"trial {trial_id} is registered with another definition; use a new trial id")
    return record.payload


def _s02_use(
    trial_id: str, trial: Mapping[str, object], stage: str, times: Sequence[str], result: Mapping[str, object], now: datetime,
) -> dict[str, object]:
    evidence = {name: run["rows_sha256"] for name, run in sorted(trial["runs"].items())}  # type: ignore[union-attr]
    return {
        "trial_id": trial_id, "definition_sha256": trial["definition_sha256"], "stage": stage, "decision_times": list(times),
        "evidence_sha256": hashlib.sha256(json.dumps(evidence, sort_keys=True).encode("utf-8")).hexdigest(),
        "result": dict(result), "used_at": now.isoformat(),
    }


def _s02_span(record: object) -> tuple[str, str]:
    return record.payload["decision_times"][0][:10], record.entity_id.rsplit(":", 1)[1]  # type: ignore[attr-defined]


def _s02_holdout(
    store: TransactionalStore, trial_id: str, trial: Mapping[str, object], *, release: bool, now: datetime,
) -> dict[str, object]:
    """The holdout stage of the selected trial. Only a release run reads holdout rows, once per span (the ledger)."""

    holding = int(trial["holding"])  # type: ignore[arg-type]
    if not release:  # a stored result is a record, not a read
        mine = [
            item for item in store.list("inference.stage_use")
            if item.payload["stage"] == "holdout" and item.payload["trial_id"] == trial_id
            and item.payload["definition_sha256"] == trial["definition_sha256"]
        ]
        return max(mine, key=lambda item: item.payload["used_at"]).payload["result"] if mine else {"status": "sealed"}
    times = sorted(trial["holdout_times"])  # type: ignore[arg-type]
    ends = [trial["ends"].get(text) for text in times]  # type: ignore[attr-defined]
    if not times or any(end is None for end in ends):
        return {"status": "not_evaluable", "reason": "holdout_window_unavailable"}
    last = max(ends)  # type: ignore[type-var]
    record_id = f"holdout:{times[0]}:{last}"
    with store.transaction() as connection:
        existing = store.get("inference.stage_use", record_id)
        if existing is not None:
            return existing.payload["result"] if existing.payload["trial_id"] == trial_id else dict(_S02_REFUSED)
        for item in store.list("inference.stage_use"):
            first_used, last_used = _s02_span(item)
            if item.payload["stage"] == "holdout" and times[0][:10] <= last_used and first_used <= last:
                return dict(_S02_REFUSED)
        claim = _s02_claim({name: _s02_series(run, times) for name, run in sorted(trial["runs"].items())}, LEVEL, holding)  # type: ignore[union-attr]
        store.put_in_transaction(connection, "inference.stage_use", record_id, _s02_use(trial_id, trial, "holdout", times, claim, now))
        return claim


def _s02_prospective(
    store: TransactionalStore, trial_id: str, trial: Mapping[str, object], registered: Mapping[str, object], *, now: datetime,
) -> dict[str, object]:
    """The first P periods after the registration of the trial, tested once (no repeated looks)."""

    holding, required = int(trial["holding"]), int(registered["prospective_periods"])  # type: ignore[arg-type]
    start = pd.Timestamp(str(registered["registered_at"]))
    periods = [text for text in sorted(trial["times"]) if pd.Timestamp(text) > start][:required]  # type: ignore[arg-type]
    series = {name: _s02_series(run, periods) for name, run in sorted(trial["runs"].items())}  # type: ignore[union-attr]
    leading = 0
    while leading < len(periods) and all(values[leading] is not None for values in series.values()):
        leading += 1
    ends = [trial["ends"].get(text) for text in periods]  # type: ignore[attr-defined]
    if leading < required or any(end is None for end in ends):
        return {"status": "pending", "periods": leading, "required": required}
    record_id = f"prospective:{periods[0]}:{max(ends)}"  # type: ignore[type-var]
    with store.transaction() as connection:
        existing = store.get("inference.stage_use", record_id)
        if existing is not None:
            return existing.payload["result"]
        spans = {item.entity_id: [item.payload["registered_at"][:10], None] for item in store.list("inference.trial")}
        for item in store.list("inference.stage_use"):
            if item.payload["stage"] == "prospective":
                spans[item.payload["trial_id"]][1] = _s02_span(item)[1]
        first, last = str(registered["registered_at"])[:10], max(ends)  # type: ignore[type-var]
        overlapping = sum(  # this trial and every trial whose prospective span meets its span
            1 for name, (begin, end) in spans.items() if name == trial_id or (begin <= last and (end is None or first <= end))
        )
        claim = _s02_claim(series, 1.0 - 0.05 / overlapping, holding)
        store.put_in_transaction(connection, "inference.stage_use", record_id, _s02_use(trial_id, trial, "prospective", periods, claim, now))
        return claim


def _s02_section(
    root: Path, trials: Mapping[str, Mapping[str, object]], *, window_years: int, release_holdout: bool = False,
    now: datetime | None = None,
) -> dict[str, object]:
    """Inference protocol S-02 (``S02_VERSION``) on the trials of one window; it sets no flag and gives no authority.

    Registers every trial, selects one on development data, tests it at the family level (Bonferroni), and reads
    the holdout only when ``release_holdout`` asks for it, once per span. The prospective stage runs after the
    holdout passed. ``trials``: id -> ``_s02_trial``.
    """

    now = now or datetime.now(timezone.utc)
    try:
        store = TransactionalStore(root)
    except (OSError, sqlite3.Error) as error:
        return _s02_unavailable(f"ledger_unavailable:{type(error).__name__}")
    with store:
        registered = {name: _s02_register(store, name, trial, now) for name, trial in sorted(trials.items())}
        family = len(store.list("inference.trial"))
        series, claims = {}, {}
        for name, trial in sorted(trials.items()):
            times = _s02_stage_times(trial["times"], trial["holdout_times"], trial["ends"])  # type: ignore[arg-type]
            series[name] = {bench: _s02_series(run, times) for bench, run in sorted(trial["runs"].items())}  # type: ignore[union-attr]
            claims[name] = _s02_claim(series[name], LEVEL, int(trial["holding"]))  # type: ignore[arg-type]
        selected = select_trial(claims, {name: int(trial["holding"]) for name, trial in trials.items()})  # type: ignore[arg-type]
        section: dict[str, object] = {
            "version": S02_VERSION, "window_years": window_years, "family_size": family,
            "trials": {
                name: {"definition_sha256": registered[name]["definition_sha256"], "registered_at": registered[name]["registered_at"],
                       "development": claims[name]} for name in sorted(trials)
            },
            "selected_trial": selected, "development_adjusted": None, "adjusted_p": None, "limits": dict(_S02_LIMITS),
            "holdout": {"status": "sealed"}, "prospective": {"status": "not_started", "reason": "holdout_not_passed"},
        }
        status, source, reason = "not_evaluable", None, ""
        if selected is None:
            reason = next((str(claim["reason"]) for _, claim in sorted(claims.items())), "no_trial_in_the_run")
        else:
            trial = trials[selected]
            adjusted = _s02_claim(series[selected], 1.0 - 0.05 / family, int(trial["holding"]))  # type: ignore[arg-type]
            section["development_adjusted"] = adjusted
            section["adjusted_p"] = min(1.0, family * float(adjusted["joint_p"])) if "joint_p" in adjusted else None  # type: ignore[arg-type]
            status = {"supported": "supported_on_development", "not_supported": "not_supported"}.get(str(adjusted["status"]), "not_evaluable")
            source, reason = adjusted, str(adjusted.get("reason", ""))
            if adjusted["status"] == "supported":
                holdout = section["holdout"] = _s02_holdout(store, selected, trial, release=release_holdout, now=now)
                if holdout["status"] == "not_supported":
                    status, source = "not_supported", holdout
                elif holdout["status"] == "supported":
                    status = "supported_retrospective"
                    prospective = section["prospective"] = _s02_prospective(store, selected, trial, registered[selected], now=now)
                    if prospective["status"] == "not_supported":
                        status, source = "not_supported", prospective
                    elif prospective["status"] == "supported":
                        status = "supported"
        section.update(
            status=status, text=_s02_words(status, source, reason),
            evidence_class="prospective" if section["prospective"]["status"] in {"supported", "not_supported"} else "reconstructed_point_in_time",  # type: ignore[index]
            **_S02_FLAGS,
        )
        if selected is None:
            section["reason"] = reason
        return section


def build_rank_validation_report(
    *,
    root: Path,
    years: Sequence[int] = (1, 3, 5),
    scope: str = _DEFAULT_SCOPE,
    benchmark_id: str | None = None,
    prices_path: Path | None = None,
    membership_path: Path | None = None,
    membership_root: Path | None = None,
    costs_path: Path | None = None,
    cash_path: Path | None = None,
    fundamentals_path: Path | None = None,
    reconstructed_pit: bool = False,
    shadow_cache: bool = True,
    s02_release_holdout: bool = False,
) -> dict[str, object]:
    """Build the research-only report without changing any rank authority.

    Section ``inference_s02`` (the longest sufficient window) registers its trials in the ledger of ``root``; only
    ``s02_release_holdout`` lets it read the holdout of the selected trial, once per span.
    """

    resolved_root = Path(root).resolve()
    selected_years = tuple(int(value) for value in years)
    if not selected_years or any(value <= 0 for value in selected_years):
        raise ValueError("years must contain positive integers")
    prices_file = Path(prices_path) if prices_path is not None else resolved_root / _PRICE_RELATIVE
    prices = _read_prices(prices_file)
    if "instrument_id" not in prices and "etf_id" in prices:  # the stored price file names its id column etf_id
        prices = prices.rename(columns={"etf_id": "instrument_id"})
    costs = _read_table(Path(costs_path) if costs_path is not None else None)
    cash = _read_table(Path(cash_path) if cash_path is not None else None)
    fundamentals = _read_table(Path(fundamentals_path) if fundamentals_path is not None else None)
    base_policy = load_rank_validation_policy()
    report: dict[str, object] = {
        "schema_version": 1,
        "kind": "rank_validation_report",
        "generated_for": "research_only",
        "policy_version": base_policy.version,
        "price_known_at_basis": "stored_known_at_column_required",
        "forward_return_currency": "EUR",
        "forward_return_basis": "close_to_close_research",
        "execution_delay_sessions": base_policy.execution_delay_sessions,
        "execution_convention": "close_of_first_session_after_cutoff",
        "calendar_basis": "union_of_price_panel_sessions",
        "inputs": {
            "prices_rows": int(len(prices)), "costs_rows": int(len(costs)),
            "cash_rows": int(len(cash)), "fundamental_rows": int(len(fundamentals)),
            "benchmark_id": benchmark_id,
        },
        "windows": [], "promotion_applied": False, "rank_authority": False,
        "execution_allowed": False,
    }
    if reconstructed_pit:  # OD-1 b: read time only, nothing is written
        report.update(price_known_at_basis="reconstructed_session_close", pit_basis="reconstructed")
        if not prices.empty and "date" in prices:
            prices = reconstructed_price_availability(prices)
    if prices.empty or not {"instrument_id", "date", "adjusted_close"}.issubset(prices.columns):
        report.update(status="unavailable", reason="stored adjusted-close history is unavailable")
        return report
    gap = price_knowledge_gap(prices)
    if gap is not None:
        report.update(status="unavailable", reason=gap)
        return report
    report["inputs"]["price_rows_without_verifiable_known_at"] = int(  # type: ignore[index]
        sum(
            int(count)  # one parse per distinct stamp: the stamps repeat for every instrument of a session
            for item, count in prices["known_at"].value_counts(dropna=False).items()
            if pd.isna(pd.to_datetime(item, errors="coerce", utc=True))
        )
    )
    parsed_dates = pd.Series(pd.to_datetime(prices["date"].unique(), errors="coerce"))  # each session once, not per row
    if parsed_dates.isna().all():
        report.update(status="unavailable", reason="stored adjusted-close dates are unavailable")
        return report
    last_session = max(item for item in parsed_dates.dt.date if item is not None)
    first_session = min(item for item in parsed_dates.dt.date if item is not None)
    as_known_at = datetime(last_session.year, last_session.month, last_session.day, 23, 59, 59, tzinfo=timezone.utc)
    store = Path(membership_root).resolve() if membership_root is not None else resolved_root
    memberships = _load_membership(Path(membership_path) if membership_path is not None else None, store, scope, as_known_at, reconstructed_pit)
    report["inputs"]["membership_rows"] = int(len(memberships))  # type: ignore[index]
    licensed_intervals = reconstructed_pit and membership_path is None  # a file's labels never relax the snapshot rule
    if licensed_intervals:  # the decision days of every sufficient window
        cutoffs = [
            text for window_years in selected_years if window_coverage(prices, window_years)["sufficient"]
            for text in window_decision_times(
                prices, window_years, step_sessions=base_policy.holding_period_sessions,
                holding_period_sessions=base_policy.holding_period_sessions,
                execution_delay_sessions=base_policy.execution_delay_sessions,
            )[0]
        ]
        memberships, interval_days = _interval_membership(memberships, store, scope, cutoffs)
        if interval_days:
            report["membership_intervals"] = {
                "pit_basis": "reconstructed", "scope": scope, "decision_days": len(interval_days),
                "unbound_index_members": _unbound_index_members(store, scope),
            }
    from etf_cockpit.data.stock_fundamentals import load_stock_config

    reporting = load_stock_config(resolved_root).get("reporting", {}) or {}
    fundamental_max_age = int(reporting.get("max_balance_staleness_days", 400))
    shadow_rows = _shadow_rows(resolved_root, prices, reconstructed=reconstructed_pit, cache=shadow_cache)
    shadow_components = [name for name in _SHADOW_COMPONENTS if shadow_rows[name].notna().any()]
    spliced = None
    s01_possible = (resolved_root / "data" / "reference" / f"{CASH_RATES_FILE}.parquet").is_file()
    if reconstructed_pit and (benchmark_id == _VWCE_ID or s01_possible):  # reconstructed stamps only; S-01 compares with VWCE too
        spliced, proxy_reason = _vwce_comparator_prices(resolved_root, prices)
        if benchmark_id == _VWCE_ID:
            report["benchmark_proxy"] = {
                "status": "unavailable" if spliced is None else "used", "reason": proxy_reason,
                "proxy_source_id": VWCE_PROXY_SYMBOL, "pit_basis": "reconstructed",
            }
    elif benchmark_id == _VWCE_ID:
        report["benchmark_proxy"] = {
            "status": "unavailable", "reason": "proxy_requires_reconstructed_pit", "proxy_source_id": VWCE_PROXY_SYMBOL,
        }
    full_prices = prices  # S-01 reads the close and split columns of the stock pages' builder
    prices = prices[[name for name in prices.columns if name in _WINDOW_COLUMNS]]
    fx_path = resolved_root / _FX_RELATIVE
    try:
        fx = load_fx_rates(fx_path) if fx_path.is_file() else pd.DataFrame()
    except (OSError, ValueError, pyarrow.ArrowException):
        fx = pd.DataFrame()
    price_multiplier = _eur_price_multiplier(fx)
    # one parse of memberships, prices and costs for every replay of every window; the windows only read it
    inputs = ReplayInputs(
        memberships, prices, costs, licensed_intervals=licensed_intervals, price_multiplier=price_multiplier,
    )
    s01 = _s01_prepare(resolved_root, full_prices, inputs, prices, selected_years, base_policy)
    del full_prices
    inference_years = max(s01["steps"]) if s01["status"] == "built" else None  # the one window of S-02

    def run_window(window_years: int) -> dict[str, object]:
        coverage = window_coverage(prices, window_years)
        if not coverage["sufficient"]:
            return {
                "requested_years": window_years, "status": "insufficient_evidence",
                "reason": coverage["reason"], "coverage": coverage,
                "decision_times": 0, "excluded_decision_times": 0, "sections": {},
            }
        times, excluded = window_decision_times(
            prices, window_years,
            step_sessions=base_policy.holding_period_sessions,
            holding_period_sessions=base_policy.holding_period_sessions,
            execution_delay_sessions=base_policy.execution_delay_sessions,
        )
        # every cross-sectional score ranks the point-in-time members of its cut-off only (REAUDIT-037)
        population = {
            text: frozenset(active["instrument_id"]) for text in times
            if not isinstance(active := active_members(inputs, pd.Timestamp(text), base_policy.minimum_universe_support), str)
        } if _MEMBERSHIP_COLUMNS <= set(memberships.columns) else None  # no dated membership: the replay is insufficient anyway
        evidence, skipped = price_momentum_risk_evidence(prices, times, population=population)

        def comparator_frame(instrument_id: str, decision_times: Sequence[str], holding: int) -> tuple[pd.DataFrame, int]:
            """Forward returns of one stored instrument for ``decision_times``, and the rows taken from the VWCE splice."""

            frame = forward_comparator_frame(
                prices, instrument_id, decision_times, holding,
                execution_delay_sessions=base_policy.execution_delay_sessions, price_multiplier=price_multiplier,
            )
            if spliced is None or instrument_id != _VWCE_ID:
                return frame, 0
            splice = VWCE_SPLICE_DATE.isoformat()  # only dates before the splice use the spliced series: their entry row is a proxy row
            proxied = forward_comparator_frame(
                spliced, instrument_id, [text for text in decision_times if text[:10] < splice], holding,
                execution_delay_sessions=base_policy.execution_delay_sessions, price_multiplier=price_multiplier,
            )
            parts = [item for item in (proxied, frame.loc[frame["decision_date"].ge(splice)]) if not item.empty]
            return (pd.concat(parts, ignore_index=True) if parts else proxied), len(proxied)

        benchmark, proxied_rows = (
            comparator_frame(benchmark_id, times, base_policy.holding_period_sessions) if benchmark_id else (pd.DataFrame(), 0)
        )
        window: dict[str, object] = {
            "requested_years": window_years, "status": "evaluated", "coverage": coverage,
            "first_price_date": first_session.isoformat(), "last_price_date": last_session.isoformat(),
            "decision_times": len(times), "excluded_decision_times": len(excluded),
            "instrument_skips": {key: len(value) for key, value in skipped.items()},
        }
        if spliced is not None and benchmark_id == _VWCE_ID:
            window["benchmark_proxy"] = {
                "proxy_source_id": VWCE_PROXY_SYMBOL, "proxy_decision_dates": proxied_rows, "pit_basis": "reconstructed",
            }
        sections: dict[str, object] = {}
        inferring = window_years == inference_years
        collected: dict[str, dict[str, object]] = {}  # S-02 trials of this window
        held: dict[str, tuple[pd.DataFrame, RankerSpec]] = {}  # the shadow trials: evidence and ranker

        def replay_section(
            label: str, policy, run_evidence: pd.DataFrame, *, benchmark_frame: pd.DataFrame | None = None,
            cash_frame: pd.DataFrame | None = None, decision_times: Sequence[str] | None = None,
            excluded_times: Mapping[str, str] | None = None, release: Collection[str] | None = None,
            capture: dict[str, object] | None = None,
        ) -> dict[str, object]:
            requested = times if decision_times is None else decision_times
            skipped_times = excluded if excluded_times is None else excluded_times
            replay, validation = run_stored_rank_validation(
                run_evidence, memberships, prices, costs, benchmark if benchmark_frame is None else benchmark_frame,
                cash if cash_frame is None else cash_frame, requested, policy=policy, inputs=inputs,
                **({} if release is None else {"holdout_release": release}),  # S-02: only its own replays seal the holdout
            )
            section = rank_validation_report_dict(
                replay, validation, label=label,
                requested_decision_times=requested, excluded_decision_times=skipped_times,
            )
            if capture is not None:  # the rows of an S-02 trial; its series are read later, stage by stage
                capture.update(
                    rows=replay.rows, policy=policy, ranker=next(iter(policy.rankers)), rows_sha256=validation.replay_rows_sha256,
                    holdout_times=validation.holdout_decision_times, times=list(requested), ends=_s02_ends(replay.rows),
                    definition_sha256=section["config_hashes"]["decision_cutover_v1"],  # type: ignore[index]
                )
            conflicts = run_evidence.attrs.get("fundamental_conflicts")
            if conflicts:
                section["fundamental_conflicts"] = conflicts
            return section

        def value_section() -> tuple[dict[str, object], dict[str, object]]:
            """C-01: the dependence of the five value inputs and the three value challengers, on the S-01 evidence rows."""

            if s01["status"] != "built":
                missing = {"status": "unavailable", "reason": f"s01_evidence_unavailable: {s01['reason']}"}
                return dict(missing), dict(missing)
            rows = s01["rows"].loc[s01["rows"]["known_at"].isin(times)]
            dependence = value_dependence(rows, VALUE_INPUTS, minimum_support=base_policy.minimum_universe_support)
            challenged = rows.join(value_challengers(rows))
            names = ("value_default", "value_grouped", "value_no_pe_transforms")
            for name in names:  # complete case: only members with every needed sub-score are in the cross-section
                challenged[f"{name}_eligible"] = challenged[name].notna()
                held[name] = (challenged, RankerSpec(_SHADOW_VERSION, {}, name, f"{name}_eligible"))
            per_name = {
                name: replay_section(
                    f"shadow_quality_value_{name}_{window_years}y",
                    replace(base_policy, rankers={name: RankerSpec(_SHADOW_VERSION, {}, name, f"{name}_eligible")}), challenged,
                ) for name in names
            }
            return dependence, {
                "status": "evaluated", "challengers": per_name,
                "development": {name: item["development"][name] for name, item in per_name.items() if name in item["development"]},
                "holdout": {name: item["holdout"][name] for name, item in per_name.items() if name in item["holdout"]},
                "cross_section": "complete_case", "promotion_applied": False, "rank_authority": False, "execution_allowed": False,
            }

        def s01_section() -> dict[str, object]:
            if s01["status"] != "built":
                return {key: value for key, value in s01.items() if key in {"status", "reason", "projected_seconds", "sample_decision_times"}}
            config, rows, steps = s01["config"], s01["rows"], s01["steps"][window_years]
            sessions = inputs.sessions()
            variants: dict[str, object] = {}
            for holding, (times_h, excluded_h) in steps.items():
                cash_h = _cash_frame(resolved_root, sessions, holding, base_policy.execution_delay_sessions)
                rows_h = rows.loc[rows["known_at"].isin(times_h)]
                frames = {name: comparator_frame(name, times_h, holding)[0] for name in config.benchmarks}
                for top_n in config.top_n:
                    policy_v = replace(
                        base_policy, holding_period_sessions=holding, top_n=top_n, bottom_n=top_n,
                        checksum=hashlib.sha256(f"{base_policy.checksum}|{config.sha256}|n={top_n}|h={holding}".encode()).hexdigest(),
                        rankers={"s01": RankerSpec(_S01_VERSION, {}, "s01_score", "s01_eligible")},
                    )
                    runs: dict[str, dict[str, object]] = {name: {} for name in config.benchmarks}
                    variants[f"s01_n{top_n}_h{holding}"] = {
                        "top_n": top_n, "holding_period_sessions": holding,
                        "benchmarks": {
                            name: replay_section(
                                f"s01_n{top_n}_h{holding}_{name}_{window_years}y", policy_v, rows_h, benchmark_frame=frames[name],
                                cash_frame=cash_h, decision_times=times_h, excluded_times=excluded_h,
                                release=(), capture=runs[name] if inferring else None,  # S-02 alone releases a holdout
                            ) for name in config.benchmarks
                        },
                    }
                    if inferring:
                        collected[f"s01_n{top_n}_h{holding}"] = _s02_trial(runs)
            eligibility = _s01_eligibility(rows, sorted({text for found, _ in steps.values() for text in found}))
            funded = [item["decision_time"][:10] for item in eligibility if item["eligible"] > 0]
            return {
                "status": "evaluated", "version": _S01_VERSION, "config_sha256": config.sha256, "sector_basis": config.sector_basis,
                "variants": variants, "eligibility": eligibility,
                "dates_without_portfolio": sum(1 for item in eligibility if item["eligible"] == 0),
                "first_date_with_portfolio": funded[0] if funded else None,
                "seconds_per_decision_time": s01["info"]["seconds_per_decision_time"],
                "forward_leg": {"status": "prospective_only", "first_consensus_known_at": s01["first_consensus_known_at"]},
                "cost_basis": _S01_COST_BASIS, "cross_section": "eligible_members",
                "promotion_applied": False, "rank_authority": False, "execution_allowed": False,
            }

        def s02_section() -> dict[str, object] | None:
            if s01["status"] != "built":
                return _s02_unavailable(f"s01_unavailable:{s01['reason']}")
            if not inferring:
                return None
            comparators = {name: comparator_frame(name, times, base_policy.holding_period_sessions)[0] for name in s01["config"].benchmarks}
            for name, (frame, spec) in held.items():  # the shadow trials, on both S-01 benchmarks
                runs = {bench: {} for bench in comparators}
                for bench, runs_bench in runs.items():
                    replay_section(
                        f"s02_{name}_{bench}_{window_years}y", replace(base_policy, rankers={name: spec}), frame,
                        benchmark_frame=comparators[bench], release=(), capture=runs_bench,
                    )
                collected[name] = _s02_trial(runs)
            return _s02_section(
                resolved_root, collected, window_years=window_years, release_holdout=s02_release_holdout,
            )

        runs = [("price_factors", research_policy(base_policy, fundamentals=False), evidence)]
        if fundamentals.empty:
            sections["fundamental_factors"] = {
                "status": "unavailable",
                "reason": "no point-in-time fundamentals evidence supplied; not filled",
            }
        else:
            runs.append((
                "fundamental_factors", research_policy(base_policy, fundamentals=True),
                attach_fundamental_evidence(evidence, fundamentals, max_age_days=fundamental_max_age),
            ))
        if not shadow_components:
            sections["shadow_quality_value"] = {
                "status": "unavailable",
                "reason": "no quality or value challenger has an available value in the period store; not filled",
            }
        else:
            shadow_evidence = attach_fundamental_evidence(
                evidence, shadow_rows, shadow_components, max_age_days=fundamental_max_age,
            )
            for name in shadow_components:
                if name not in shadow_evidence:
                    shadow_evidence[name] = float("nan")
            # quality_v2: mean cross-sectional percentile of the components; a missing one is neutral (0.5) and a
            # row with fewer than two thirds of them is withheld (RET-03)
            shadow_evidence["quality_v2"] = composite_percentile(shadow_evidence, shadow_components, "known_at")
            held["quality_v2"] = (shadow_evidence, RankerSpec(_SHADOW_VERSION, {}, "quality_v2"))
            scored = int(shadow_evidence["quality_v2"].notna().sum())
            quality_v2_policy = {
                "missing": "neutral_0.5", "components": len(shadow_components),
                "minimum_components": math.ceil(len(shadow_components) * 2 / 3),
                "rows_scored": scored, "rows_withheld": len(shadow_evidence) - scored,
            }
            # one replay per challenger: a challenger available only late must not discard the cut-offs of the others
            per_challenger = {
                name: replay_section(
                    f"shadow_quality_value_{name}_{window_years}y",
                    replace(base_policy, rankers={name: RankerSpec(_SHADOW_VERSION, {}, name)}), shadow_evidence,
                )
                for name in (*shadow_components, "quality_v2")
            }
            first = next(iter(per_challenger.values()))
            sections["shadow_quality_value"] = {
                "label": f"shadow_quality_value_{window_years}y",
                "status": "evaluated",  # each challenger carries its own validation status under "challengers"
                "challengers": per_challenger,
                "development": {name: item["development"][name] for name, item in per_challenger.items() if name in item["development"]},
                "holdout": {name: item["holdout"][name] for name, item in per_challenger.items() if name in item["holdout"]},
                "holdout_decision_times": first["holdout_decision_times"],
                "unavailable_challengers": [name for name in _SHADOW_COMPONENTS if name not in shadow_components],
                "valuation_basis": dict(_SHADOW_VALUATION_BASIS),
                "quality_v2_policy": quality_v2_policy,
                "promotion_applied": False, "rank_authority": False, "execution_allowed": False,
            }
        shadow_section = sections["shadow_quality_value"]
        shadow_section["value_dependence"], shadow_section["value_challengers"] = value_section()
        for label, policy, run_evidence in runs:
            sections[label] = replay_section(f"{label}_{window_years}y", policy, run_evidence)
        sections["target_strategy_s01"] = s01_section()
        if (inference := s02_section()) is not None:
            sections["inference_s02"] = inference
        window["sections"] = sections
        return window

    max_workers = min(3, len(selected_years))
    with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="rank-window") as executor:
        report["windows"] = list(executor.map(run_window, selected_years))
    report["parallelism"] = {
        "unit": "requested_year_windows_including_replay", "executor": "thread_pool",
        "max_workers": max_workers, "output_order": "requested",
    }
    report["score_population"] = {
        "momentum_score": "point_in_time_members", "risk_score": "point_in_time_members",
        "quality_v2": "point_in_time_members", "quality_score": "stock_universe_cohorts",
        "value_score": "stock_universe_cohorts", "v3_score": "stock_universe_cohorts",
    }
    report["status"] = "reported"
    return report


__all__ = ["build_rank_validation_report"]
