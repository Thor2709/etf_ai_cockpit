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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Sequence

import numpy as np
import pandas as pd
import pyarrow.parquet

from etf_cockpit.analysis.decision.rank_validation import (
    LICENSED_INTERVALS,
    PriceMultiplier,
    RankerSpec,
    ReplayInputs,
    active_members,
    attach_fundamental_evidence,
    composite_percentile,
    forward_comparator_frame,
    load_rank_validation_policy,
    membership_flag_true,
    price_knowledge_gap,
    price_momentum_risk_evidence,
    rank_validation_report_dict,
    research_policy,
    run_stored_rank_validation,
    window_coverage,
    window_decision_times,
)
from etf_cockpit.core.code_digest import code_digest
from etf_cockpit.data.fx_data import EurRateBook, load_fx_rates, major_currency
from etf_cockpit.data.import_pipeline import reconstructed_price_availability
from etf_cockpit.data.provenance import sha256_dataframe
from etf_cockpit.portfolio.benchmark_reference import (
    VWCE_PROXY_FILE,
    VWCE_PROXY_SYMBOL,
    VWCE_SPLICE_DATE,
    vwce_benchmark_series,
)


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
) -> dict[str, object]:
    """Build the research-only report without changing any rank authority."""

    resolved_root = Path(root).resolve()
    selected_years = tuple(int(value) for value in years)
    if not selected_years or any(value <= 0 for value in selected_years):
        raise ValueError("years must contain positive integers")
    prices_file = Path(prices_path) if prices_path is not None else resolved_root / _PRICE_RELATIVE
    prices = _read_table(prices_file, _PRICE_COLUMNS)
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
    if benchmark_id == _VWCE_ID and reconstructed_pit:  # the proxy rows carry reconstructed stamps only
        spliced, proxy_reason = _vwce_comparator_prices(resolved_root, prices)
        report["benchmark_proxy"] = {
            "status": "unavailable" if spliced is None else "used", "reason": proxy_reason,
            "proxy_source_id": VWCE_PROXY_SYMBOL, "pit_basis": "reconstructed",
        }
    elif benchmark_id == _VWCE_ID:
        report["benchmark_proxy"] = {
            "status": "unavailable", "reason": "proxy_requires_reconstructed_pit", "proxy_source_id": VWCE_PROXY_SYMBOL,
        }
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
        benchmark = (
            forward_comparator_frame(
                prices, benchmark_id, times, base_policy.holding_period_sessions,
                execution_delay_sessions=base_policy.execution_delay_sessions, price_multiplier=price_multiplier,
            )
            if benchmark_id else pd.DataFrame()
        )
        window: dict[str, object] = {
            "requested_years": window_years, "status": "evaluated", "coverage": coverage,
            "first_price_date": first_session.isoformat(), "last_price_date": last_session.isoformat(),
            "decision_times": len(times), "excluded_decision_times": len(excluded),
            "instrument_skips": {key: len(value) for key, value in skipped.items()},
        }
        if spliced is not None:  # only dates before the splice use the spliced series: their entry row is a proxy row
            splice = VWCE_SPLICE_DATE.isoformat()
            proxied = forward_comparator_frame(
                spliced, benchmark_id, [text for text in times if text[:10] < splice], base_policy.holding_period_sessions,
                execution_delay_sessions=base_policy.execution_delay_sessions, price_multiplier=price_multiplier,
            )
            parts = [frame for frame in (proxied, benchmark.loc[benchmark["decision_date"].ge(splice)]) if not frame.empty]
            benchmark = pd.concat(parts, ignore_index=True) if parts else proxied
            window["benchmark_proxy"] = {
                "proxy_source_id": VWCE_PROXY_SYMBOL, "proxy_decision_dates": len(proxied), "pit_basis": "reconstructed",
            }
        sections: dict[str, object] = {}

        def replay_section(label: str, policy, run_evidence: pd.DataFrame) -> dict[str, object]:
            replay, validation = run_stored_rank_validation(
                run_evidence, memberships, prices, costs, benchmark, cash, times, policy=policy, inputs=inputs
            )
            section = rank_validation_report_dict(
                replay, validation, label=label,
                requested_decision_times=times, excluded_decision_times=excluded,
            )
            conflicts = run_evidence.attrs.get("fundamental_conflicts")
            if conflicts:
                section["fundamental_conflicts"] = conflicts
            return section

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
        for label, policy, run_evidence in runs:
            sections[label] = replay_section(f"{label}_{window_years}y", policy, run_evidence)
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
