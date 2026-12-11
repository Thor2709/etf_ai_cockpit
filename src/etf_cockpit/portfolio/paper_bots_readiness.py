"""Data-readiness launch gate (PLAN-T4-20261023, D10): no replay or paper bot starts on incomplete data (portfolio; ADR-0002).

``evaluate_readiness`` checks every decision date of an interval against the stored point-in-time inputs and fails closed:

* the date has a stored score run and an eligibility log;
* point-in-time membership is verified for every admitted instrument;
* enough scoreable stocks and ETFs;
* enough admitted instruments with every headline-weight > 0 family available and fresh;
* prices (per date for admitted instruments, and benchmark prices over the interval's sessions);
* FX to EUR for every foreign currency of an admitted instrument (the canonical ``EurRateBook``);
* per-gate results stored for every scored row.

Only existing stores are read through the existing loaders; nothing is written. An unavailable input is a FAIL with its reason,
never an assumed pass. ``execution_allowed`` stays false.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

from etf_cockpit.core.paths import CODE_CONFIG_DIR, CONFIG_DIR, ROOT
from etf_cockpit.core.config import load_config
from etf_cockpit.data.duckdb_store import SYNTHETIC_PRICE_SOURCES, load_prices, price_store_exists, read_price_manifest
from etf_cockpit.data.fx_data import EurRateBook, load_fx_rates, major_currency
from etf_cockpit.data.import_pipeline import RECONSTRUCTED_PIT, _aware_utc, reconstructed_price_availability
from etf_cockpit.data.replay_membership import (
    ETF_UNIVERSE_CAVEAT,
    OBSERVED_TRADING_COLUMNS,
    OBSERVED_TRADING_STATUS,
    ListingHistory,
    _timestamp,
    stored_price_columns,
)
from etf_cockpit.data.score_history_backfill import (
    STORE_PROVENANCES,
    load_backfill_eligibility,
    load_backfill_manifest,
    load_backfill_score_history,
)
from etf_cockpit.signals.canonical_scoring import headline_evidence_weights

# The fixed VWCE benchmark defines readiness sessions, as in score_backfill.
CALENDAR_INSTRUMENT_ID = "VWCE"
_CONFIG_NAME = "data_readiness_v1.yaml"
# The data root (ETF_COCKPIT_ROOT) may be a checkout without this file: fall back to the configs next to this code.
CONFIG_PATH = CONFIG_DIR / _CONFIG_NAME if (CONFIG_DIR / _CONFIG_NAME).is_file() else CODE_CONFIG_DIR / _CONFIG_NAME
# The month store of the validated path is the only one a commit writes; the single files are stale or gone.
PRICES_RELATIVE_PATH = Path("data") / "validated" / "prices" / "prices_daily.parquet"
# Every price column the checks read (``_Context``, ``_price_rows``, ``with_observed_trading``); the others stay unread.
_PRICE_COLUMNS = (*OBSERVED_TRADING_COLUMNS, "known_at", "pit_basis", "adjusted_close", "currency")
# ``load_session_inputs``: beside each instrument's last visible sessions the gate of one day reads only that day (the
# schedule) and the observed-trading window of MAX_STALE_BUSINESS_DAYS (5) business days; 14 calendar days hold 10.
_SESSION_WINDOW_DAYS = 14
_SESSION_CHUNK_ROWS = 2_000_000  # rows of the month range read at a time (the whole store: 21.7 M rows)
FX_RELATIVE_PATH = Path("data") / "clean" / "fx.parquet"
INDEX_COVERAGE_RELATIVE_PATH = Path("data/derived/universe_membership/index_coverage.parquet")
# Index scopes currently declared in universe_membership_v1.yaml; venue listing scopes are not index cohorts.
INDEX_SCOPE_PREFIXES = ("listing:sp500:", "listing:stoxx600:")
CHECKS = ("scored_run", "pit_membership", "index_coverage", "universe_counts", "family_completeness", "prices", "fx", "gate_results")
CAVEATS = (
    "ETF observed-trading evidence requires per-bar available_at; undated price knowledge cannot establish it.",
    "Family availability is read from the stored score rows (pit_terms_unavailable, missing_components); it is not re-derived.",
    "Delisted prices without a free source stay unverified (D9).",
    ETF_UNIVERSE_CAVEAT,
)


@dataclass(frozen=True)
class ReadinessThresholds:
    policy_version: str
    decision_cadence_sessions: int
    min_scoreable_stocks: int
    min_scoreable_etfs: int
    stock_count_asset_types: frozenset[str]
    etf_count_asset_types: frozenset[str]
    min_family_complete_share: float
    stock_like_asset_types: frozenset[str]
    etf_policy_asset_types: frozenset[str]
    fresh_statuses: frozenset[str]
    min_price_coverage_share: float
    max_stale_business_days: int
    max_gate_wiring_failures: int
    gate_results_column: str
    max_gap_ids_listed: int
    min_index_member_coverage: float = 0.95


def load_thresholds(path: Path = CONFIG_PATH) -> ReadinessThresholds:
    """Read versioned thresholds; index coverage defaults to 0.95, other missing/invalid entries raise ``ValueError``."""

    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"data readiness thresholds cannot be read: {path} ({type(exc).__name__})") from exc
    if not isinstance(raw, dict):
        raise ValueError("data readiness thresholds must be a mapping")

    def number(key: str, *, integer: bool, low: float, high: float | None = None) -> Any:
        value = raw.get(key, 0.95 if key == "min_index_member_coverage" else None)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ValueError(f"data readiness threshold {key} must be a finite number")
        if integer and float(value) != int(value):
            raise ValueError(f"data readiness threshold {key} must be an integer")
        if value < low or (high is not None and value > high):
            raise ValueError(f"data readiness threshold {key} is out of range")
        return int(value) if integer else float(value)

    def names(key: str) -> frozenset[str]:
        value = raw.get(key)
        if not isinstance(value, list) or not value or not all(isinstance(item, str) and item.strip() for item in value):
            raise ValueError(f"data readiness threshold {key} must be a non-empty list of names")
        return frozenset(item.strip().casefold() for item in value)

    column = raw.get("gate_results_column")
    if not isinstance(column, str) or not column.strip():
        raise ValueError("data readiness threshold gate_results_column must be a column name")
    if raw.get("execution_allowed") is not False:
        raise ValueError("data readiness policy must keep execution_allowed false")
    return ReadinessThresholds(
        policy_version=str(raw.get("policy_version") or ""),
        decision_cadence_sessions=number("decision_cadence_sessions", integer=True, low=1),
        min_scoreable_stocks=number("min_scoreable_stocks", integer=True, low=1),
        min_scoreable_etfs=number("min_scoreable_etfs", integer=True, low=1),
        stock_count_asset_types=names("stock_count_asset_types"),
        etf_count_asset_types=names("etf_count_asset_types"),
        min_family_complete_share=number("min_family_complete_share", integer=False, low=0.0001, high=1.0),
        stock_like_asset_types=names("stock_like_asset_types"),
        etf_policy_asset_types=names("etf_policy_asset_types"),
        fresh_statuses=names("fresh_statuses"),
        min_price_coverage_share=number("min_price_coverage_share", integer=False, low=0.0001, high=1.0),
        max_stale_business_days=number("max_stale_business_days", integer=True, low=0),
        max_gate_wiring_failures=number("max_gate_wiring_failures", integer=True, low=0),
        gate_results_column=column.strip(),
        max_gap_ids_listed=number("max_gap_ids_listed", integer=True, low=0),
        min_index_member_coverage=number("min_index_member_coverage", integer=False, low=0.0001, high=1.0),
    )


@dataclass
class ReadinessInputs:
    """The stored inputs (read-only). ``unavailable`` maps an input name to why it could not be read."""

    history: pd.DataFrame = field(default_factory=pd.DataFrame)
    eligibility: pd.DataFrame = field(default_factory=pd.DataFrame)
    prices: pd.DataFrame = field(default_factory=pd.DataFrame)
    fx: pd.DataFrame = field(default_factory=pd.DataFrame)
    membership: ListingHistory | None = None
    unavailable: dict[str, str] = field(default_factory=dict)
    manifest: dict[str, object] = field(default_factory=dict)
    index_coverage: pd.DataFrame | None = None
    reconstructed_prices: bool = False


def load_inputs(root: Path, *, reconstructed_prices: bool = False) -> ReadinessInputs:
    """Read the existing stores under ``root`` through the existing loaders. Nothing is created or written."""

    return _load_inputs(Path(root), reconstructed_prices, None)


def load_session_inputs(root: Path, day: date) -> ReadinessInputs:
    """``load_inputs`` for ``evaluate_readiness(inputs, day, day, ...)`` alone (the nightly gate): the same report from a
    bounded price frame, read one month range of about ``_SESSION_CHUNK_ROWS`` rows at a time.

    Per instrument the frame keeps every row dated ``day`` - ``_SESSION_WINDOW_DAYS`` or later (the schedule of ``day``
    and the observed-trading window), the rows of its latest session, of its latest visible session on or before
    ``day`` (price check, index coverage, benchmark) and of its latest visible quoted session (FX check). Each kept
    row is a stored row; every check reads per instrument only these sessions or the window.
    """

    return _load_inputs(Path(root), False, day)


def _load_inputs(root: Path, reconstructed_prices: bool, day: date | None) -> ReadinessInputs:
    inputs = ReadinessInputs(reconstructed_prices=reconstructed_prices)

    def attempt(name: str, loader) -> Any:
        try:
            return loader()
        except Exception as exc:  # fail closed: the reason is reported, the input stays unavailable
            inputs.unavailable[name] = f"{type(exc).__name__}: {str(exc)[:160]}"
            return None

    history = attempt("history", lambda: load_backfill_score_history(root, STORE_PROVENANCES))
    inputs.history = history if history is not None else pd.DataFrame()
    eligibility = attempt("eligibility", lambda: load_backfill_eligibility(root, STORE_PROVENANCES))
    inputs.eligibility = eligibility if eligibility is not None else pd.DataFrame()
    inputs.manifest = attempt("manifest", lambda: load_backfill_manifest(root)) or {}
    def prices_input():
        path = root / PRICES_RELATIVE_PATH
        names = stored_price_columns(path)  # FileNotFoundError(path) when nothing is stored: nothing is created
        columns = [name for name in _PRICE_COLUMNS if name in names]
        return load_prices(path, columns=columns) if day is None else _session_prices(path, columns, inputs, day)

    prices = attempt("prices", prices_input)
    inputs.prices = prices if prices is not None else pd.DataFrame()
    fx_path = root / FX_RELATIVE_PATH
    fx = attempt("fx", lambda: load_fx_rates(fx_path) if fx_path.is_file() else pd.DataFrame())
    inputs.fx = fx if fx is not None else pd.DataFrame()
    def membership_input():
        # Not ``from_root``: its price read would be replaced by the frame already loaded.
        return ListingHistory._listing_records(root).with_observed_trading(inputs.prices, load_config(root / "configs"))

    inputs.membership = attempt("membership", membership_input)
    coverage_path = root / INDEX_COVERAGE_RELATIVE_PATH
    inputs.index_coverage = attempt("index_coverage", lambda: pd.read_parquet(coverage_path))
    return inputs


def _session_prices(path: Path, columns: list[str], inputs: ReadinessInputs, day: date) -> pd.DataFrame:
    """The price frame of ``load_session_inputs``, from month ranges read newest first."""

    manifest = read_price_manifest(path)
    months = {} if manifest is None else json.loads(manifest)["months"]
    context = _Context(inputs, None)  # the cutoff of ``day`` comes from the stored runs; no threshold is read
    cutoff, window = context.price_cutoff(day), day - timedelta(days=_SESSION_WINDOW_DAYS)
    found: dict[str, set[str]] = {}  # per instrument the kinds of session a newer range already gave: newer is final
    parts, newer, rows = [], None, 0
    for month in sorted(months, reverse=True):
        rows += int(months[month]["rows"])
        if rows < _SESSION_CHUNK_ROWS and month != min(months):
            continue
        start, rows = date.fromisoformat(f"{month}-01"), 0
        chunk = load_prices(path, columns=columns, start=start, end=newer)  # ``end`` is inclusive: drop its day
        chunk, newer = (chunk if newer is None else chunk.loc[chunk["date"] < newer]), start
        if chunk.empty:  # also a range of synthetic rows only, which the whole read drops as well
            continue
        cleaned = _clean_prices(chunk)
        sessions = set()
        for key, latest in cleaned.groupby("etf_id")["date"].max().items():
            sessions |= _first_session(found, key, "latest", [latest])
        column = _price_column(cleaned)
        context.price_rows = {} if column is None else _price_rows(cleaned, column, False)
        for key in context.price_rows:
            days, currencies = context.visible_prices(key, day, cutoff)
            sessions |= _first_session(found, key, "visible", days) | _first_session(found, key, "quoted", days[currencies != ""])
        keys = pd.MultiIndex.from_arrays([chunk["etf_id"].astype(str), chunk["date"]])
        parts.append(chunk.loc[chunk["date"].ge(window).to_numpy() | keys.isin(list(sessions))])
    if not parts:  # no month store, or no row: the whole read, as load_inputs
        return load_prices(path, columns=columns)
    return pd.concat(parts).sort_values(["etf_id", "date"], kind="stable").reset_index(drop=True)


def _first_session(found: dict[str, set[str]], key: str, kind: str, days) -> set[tuple[str, date]]:
    """``{(key, the last of days)}`` when no newer range gave ``kind`` for ``key``; ``days`` ascend."""

    if not len(days) or kind in found.setdefault(key, set()):
        return set()
    found[key].add(kind)
    last = days[-1]
    return {(key, last.astype(object) if isinstance(last, np.datetime64) else last)}


def load_benchmark_inputs(root: Path) -> ReadinessInputs:
    """Only the benchmark's ``etf_id`` and ``date`` rows, which is all the decision-session lookup reads.

    An unreadable store leaves ``prices`` empty with its reason, as ``load_inputs`` does.
    """

    inputs = ReadinessInputs()
    path = Path(root) / PRICES_RELATIVE_PATH
    try:
        if not price_store_exists(path):  # never the sample store that load_prices can create on the default path
            raise FileNotFoundError(path)
        inputs.prices = load_prices(path, columns=["etf_id", "date"], etf_ids=[CALENDAR_INSTRUMENT_ID])
    except Exception as exc:
        inputs.unavailable["prices"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    return inputs


@dataclass(frozen=True)
class CheckResult:
    passed: bool
    detail: str
    gaps: dict[str, tuple[str, ...]] = field(default_factory=dict)  # gap label -> instrument ids (capped) ; counts in ``counts``
    counts: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class DateReport:
    day: str
    checks: dict[str, CheckResult]

    @property
    def passed(self) -> bool:
        return all(result.passed for result in self.checks.values())


@dataclass(frozen=True)
class ReadinessReport:
    start: str
    end: str
    policy_version: str
    every: int
    dates: tuple[DateReport, ...]
    interval: dict[str, CheckResult]
    caveats: tuple[str, ...] = CAVEATS
    execution_allowed: bool = False

    @property
    def passed(self) -> bool:
        return bool(self.dates) and all(item.passed for item in self.dates) and all(item.passed for item in self.interval.values())

    def failed_dates(self) -> list[str]:
        return [item.day for item in self.dates if not item.passed]

    def summary(self) -> dict[str, object]:
        failed_by_check = {name: sum(1 for item in self.dates if not item.checks[name].passed) for name in CHECKS}
        family_gaps: dict[str, int] = {}
        for item in self.dates:
            for family, count in item.checks["family_completeness"].counts.items():
                if family.startswith("missing:"):
                    family_gaps[family[8:]] = family_gaps.get(family[8:], 0) + count
        return {
            "status": "PASS" if self.passed else "FAIL",
            "policy_version": self.policy_version,
            "start": self.start,
            "end": self.end,
            "every_sessions": self.every,
            "decision_dates": len(self.dates),
            "dates_passed": len(self.dates) - len(self.failed_dates()),
            "dates_failed": len(self.failed_dates()),
            "failed_by_check": failed_by_check,
            "interval_checks": {name: {"passed": result.passed, "detail": result.detail} for name, result in self.interval.items()},
            "family_gap_instrument_dates": dict(sorted(family_gaps.items())),
            "failed_dates": self.failed_dates(),
            "caveats": list(self.caveats),
            "execution_allowed": False,
        }

    def format_text(self) -> str:
        lines = [
            f"DATA READINESS {self.start}..{self.end} policy={self.policy_version} every={self.every} sessions "
            f"decision_dates={len(self.dates)} -> {'PASS' if self.passed else 'FAIL'}"
        ]
        for name, result in self.interval.items():
            lines.append(f"  interval {name}: {'ok' if result.passed else 'FAIL'} - {result.detail}")
        for item in self.dates:
            coverage = item.checks["index_coverage"]
            lines.append(f"{item.day} index_coverage: {'ok' if coverage.passed else 'FAIL'} - {coverage.detail}")
            if item.passed:
                lines.append(f"{item.day} PASS")
                continue
            if not item.checks["scored_run"].passed:  # every other check depends on it: one line, not seven
                lines.append(f"{item.day} FAIL scored_run: {item.checks['scored_run'].detail} (all other checks unavailable)")
                continue
            lines.append(f"{item.day} FAIL " + "; ".join(f"{name}: {result.detail}" for name, result in item.checks.items() if not result.passed))
            for name, result in item.checks.items():
                for label, ids in result.gaps.items():
                    if result.passed:
                        continue
                    shown = ", ".join(ids)
                    lines.append(f"    {name}/{label}: {result.counts.get(label, len(ids))}" + (f" [{shown}]" if shown else ""))
        lines.extend(f"note: {text}" for text in self.caveats)
        return "\n".join(lines)


def evaluate_readiness(
    inputs: ReadinessInputs,
    start: date,
    end: date,
    thresholds: ReadinessThresholds,
    *,
    every: int | None = None,
) -> ReadinessReport:
    """Check every decision date in ``[start, end]``. Decision dates are the benchmark-calendar sessions at the chosen cadence."""

    if end < start:
        raise ValueError("end must not be before start")
    cadence = thresholds.decision_cadence_sessions if every is None else int(every)
    if cadence < 1:
        raise ValueError("every must be at least 1 session")
    context = _Context(inputs, thresholds)
    days = context.schedule(start, end)[::cadence] if context.prices_usable else []
    dates = tuple(_evaluate_date(day, context) for day in days)
    interval = {
        "decision_dates": _decision_dates_check(days, context, start, end),
        "benchmark_sessions": _benchmark_sessions_check(context, start, end),
    }
    caveats = CAVEATS
    if inputs.reconstructed_prices:
        caveats += ("Price coverage uses reconstructed historical availability.",)
    return ReadinessReport(start.isoformat(), end.isoformat(), thresholds.policy_version, cadence, dates, interval, caveats)


def paper_bot_readiness_failure(
    root: Path | None, start: date, end: date, *, reconstructed_prices: bool = False,
) -> str | None:
    """Return the canonical readiness report when a paper-bot interval is blocked (one session: its bounded read)."""

    root = Path(root or ROOT)
    try:
        inputs = (load_session_inputs(root, start) if start == end and not reconstructed_prices
                  else load_inputs(root, reconstructed_prices=reconstructed_prices))
        report = evaluate_readiness(inputs, start, end, load_thresholds())
    except Exception as exc:
        return f"DATA READINESS {start.isoformat()}..{end.isoformat()} -> FAIL\n  gate unavailable: {type(exc).__name__}: {str(exc)[:160]}"
    if report.passed:
        return None
    failures = {
        name for name, result in report.interval.items() if not result.passed
    }
    families: set[str] = set()
    for item in report.dates:
        for name, result in item.checks.items():
            if not result.passed:
                failures.add(name)
            if name == "family_completeness":
                families.update(
                    label.removeprefix("missing:")
                    for label, count in result.counts.items()
                    if label.startswith("missing:") and count
                )
    labels = sorted(failures | families)
    return report.format_text() + "\nfailing checks/families: " + (", ".join(labels) or "unknown")


class _Context:
    """Per-run lookups built once (one pass over each store), shared by every date."""

    def __init__(self, inputs: ReadinessInputs, thresholds: ReadinessThresholds) -> None:
        self.inputs = inputs
        self.thresholds = thresholds
        self.prices = _clean_prices(inputs.prices)
        self.price_column = _price_column(self.prices)
        self.prices_usable = not self.prices.empty and self.price_column is not None
        self.history = _by_day(inputs.history)
        self.eligibility = _by_day(inputs.eligibility)
        self.price_rows: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        if self.prices_usable:
            self.price_rows = _price_rows(self.prices, self.price_column, inputs.reconstructed_prices)
        self.weighted: dict[str, tuple[str, ...]] = {}
        self.weight_error: str | None = None
        try:
            for policy in ("ETF", "STOCK"):
                self.weighted[policy] = tuple(sorted(key for key, value in headline_evidence_weights(policy).items() if value > 0))
        except Exception as exc:  # the score policy must be readable; never assume which families carry weight
            self.weight_error = f"headline weights unavailable ({type(exc).__name__})"

    def price_cutoff(self, day: date) -> np.datetime64:
        close = np.datetime64(day, "ns") + np.timedelta64(86399, "s")
        run = self.history.get(day.isoformat())
        if self.inputs.reconstructed_prices or run is None or "provenance" not in run:
            return close
        forward = run["provenance"].fillna("").eq("forward_nightly")
        if not forward.any():
            return close
        if forward.all() and "run_completed_at" in run:  # t_S of the forward run (daily_paper.py, step b)
            stamps = _aware_utc(run["run_completed_at"]).unique()
            if len(stamps) == 1 and pd.notna(stamps[0]) and stamps[0].to_datetime64() >= close:
                return stamps[0].to_datetime64()
        return np.datetime64("NaT", "ns")

    def visible_prices(self, key: str, day: date, cutoff: np.datetime64) -> tuple[np.ndarray, np.ndarray]:
        days, known, currencies = self.price_rows.get(key, _NO_PRICE_ROWS)
        end = days.searchsorted(np.datetime64(day, "D"), side="right")
        visible = known[:end] <= cutoff
        return days[:end][visible], currencies[:end][visible]

    def currency_at(self, key: str, day: date, cutoff: np.datetime64) -> str | None:
        days, currencies = self.visible_prices(key, day, cutoff)
        quoted = currencies != ""
        if not quoted.any():
            return None
        last_day = days[quoted][-1]
        latest = set(currencies[(days == last_day) & quoted])
        return next(iter(latest)) if len(latest) == 1 else None

    def benchmark_priced(self, day: date) -> bool:
        days, _ = self.visible_prices(CALENDAR_INSTRUMENT_ID, day, self.price_cutoff(day))
        return bool(len(days) and days[-1] == np.datetime64(day, "D"))

    def schedule(self, start: date, end: date) -> list[date]:
        """Expected sessions in ``[start, end]``, independent of benchmark rows: a date quoted by a strict majority of the
        instruments, or by the benchmark. A session whose benchmark row is missing therefore stays scheduled (and fails)."""

        window = self.prices.loc[(self.prices["date"] >= start) & (self.prices["date"] <= end)]
        if window.empty:
            return []
        total = window["etf_id"].nunique()
        per_day = window.groupby("date")["etf_id"].nunique()
        benchmark = set(window.loc[window["etf_id"].eq(CALENDAR_INSTRUMENT_ID), "date"])
        return sorted(day for day, count in per_day.items() if count * 2 > total or day in benchmark)

    def reason(self, name: str, default: str) -> str:
        reason = self.inputs.unavailable.get(name)
        return f"unavailable: {reason}" if reason else default


def _clean_prices(prices: pd.DataFrame) -> pd.DataFrame:
    if prices is None or prices.empty or not {"etf_id", "date"}.issubset(prices.columns):
        return pd.DataFrame()
    frame = prices
    if "source" in frame.columns:
        frame = frame.loc[~frame["source"].astype(str).isin(SYNTHETIC_PRICE_SOURCES)]
    frame = frame.assign(date=pd.to_datetime(frame["date"], errors="coerce").dt.date).dropna(subset=["date"])
    frame = frame.assign(etf_id=frame["etf_id"].astype(str))
    return frame.reset_index(drop=True)


_NO_PRICE_ROWS = (np.array([], dtype="datetime64[D]"), np.array([], dtype="datetime64[ns]"), np.array([], dtype=object))


def _price_rows(prices: pd.DataFrame, price_column: str, reconstructed: bool) -> dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]]:
    stamps = ["known_at", "available_at"]
    if reconstructed:
        prices = reconstructed_price_availability(prices.reindex(columns=prices.columns.union(stamps, sort=False)))
    elif not set(stamps).issubset(prices.columns):
        return {}
    elif "pit_basis" in prices:
        prices = prices.loc[~prices["pit_basis"].eq(RECONSTRUCTED_PIT).fillna(False)]

    known, available = (_aware_utc(prices[name]) for name in stamps)
    valid = known.notna() & available.notna() & _usable_prices(prices[price_column])
    if not valid.any():
        return {}
    currency = prices.get("currency", pd.Series("", index=prices.index)).fillna("").astype(str).str.strip()
    evidence = prices.loc[valid, ["etf_id", "date"]].assign(
        __seen=known.where(known.ge(available), available).loc[valid],
        __currency=currency.loc[valid],
    ).sort_values("date")
    return {
        key: (np.array(rows["date"].tolist(), dtype="datetime64[D]"),
              rows["__seen"].to_numpy(dtype="datetime64[ns]"), rows["__currency"].to_numpy())
        for key, rows in evidence.groupby("etf_id", sort=False)
    }


def _price_column(prices: pd.DataFrame) -> str | None:
    """The price the scores use: ``adjusted_close`` when stored, else ``close``; none stored means prices are unavailable."""

    for name in ("adjusted_close", "close"):
        if name in prices.columns:
            return name
    return None


def _usable_prices(values: pd.Series) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    return numeric.notna() & np.isfinite(numeric.fillna(0.0)) & numeric.gt(0)


def _by_day(frame: pd.DataFrame) -> dict[str, pd.DataFrame]:
    if frame is None or frame.empty or "as_of_date" not in frame.columns:
        return {}
    return {str(day): group for day, group in frame.groupby(frame["as_of_date"].astype(str), sort=False)}


def _result(passed: bool, detail: str, gaps: Mapping[str, Sequence[str]] | None = None, counts: Mapping[str, int] | None = None, *, cap: int = 10) -> CheckResult:
    shown = {label: tuple(sorted(map(str, ids)))[:cap] for label, ids in (gaps or {}).items()}
    sized = {label: len(tuple(ids)) for label, ids in (gaps or {}).items()}
    return CheckResult(passed, detail, shown, {**sized, **dict(counts or {})})


def _fail(detail: str) -> CheckResult:
    return CheckResult(False, detail)


def _evaluate_date(day: date, context: _Context) -> DateReport:
    iso = day.isoformat()
    run = context.history.get(iso)
    log = context.eligibility.get(iso)
    checks: dict[str, CheckResult] = {}
    coverage = _index_coverage_check(day, context)
    if run is None or run.empty:
        checks["scored_run"] = _fail(context.reason("history", "no stored score run for this decision date"))
    elif log is None or log.empty:
        checks["scored_run"] = _fail(context.reason("eligibility", "no eligibility log rows for this decision date"))
    else:
        checks["scored_run"] = CheckResult(True, f"{len(run)} scored rows")
    admitted: list[str] = []
    if log is not None and not log.empty and {"instrument_id", "eligible"}.issubset(log.columns):
        admitted = sorted(set(log.loc[log["eligible"].eq(True), "instrument_id"].astype(str)))
    if not checks["scored_run"].passed or not admitted:
        reason = checks["scored_run"].detail if not checks["scored_run"].passed else "no admitted instrument at this date"
        reason = reason.removeprefix("unavailable: ")
        for name in CHECKS[1:]:
            checks[name] = _fail(f"unavailable: {reason}")
        checks["index_coverage"] = coverage  # independent of admitted/scored rows
        return DateReport(iso, checks)
    cap = context.thresholds.max_gap_ids_listed
    checks["pit_membership"] = _membership_check(day, admitted, log, context, cap)
    checks["index_coverage"] = coverage
    checks["universe_counts"] = _counts_check(run, admitted, context.thresholds)
    checks["family_completeness"] = _family_check(run, admitted, context, cap)
    checks["prices"] = _price_check(day, admitted, context, cap)
    checks["fx"] = _fx_check(day, admitted, context, cap)
    checks["gate_results"] = _gate_check(run, context.thresholds, cap)
    return DateReport(iso, {name: checks[name] for name in CHECKS})


def _membership_check(day: date, admitted: list[str], log: pd.DataFrame, context: _Context, cap: int) -> CheckResult:
    membership = context.inputs.membership
    if membership is None:
        return _fail(context.reason("membership", "unavailable: no point-in-time listing history"))
    if "membership_status" not in log.columns:
        return _fail("unavailable: eligibility log has no membership_status")
    status = dict(zip(log["instrument_id"].astype(str), log["membership_status"].astype(str)))
    try:
        snapshot = membership.snapshot(day, admitted)
    except Exception as exc:
        return _fail(f"unavailable: listing membership cannot be evaluated ({type(exc).__name__})")
    observed = set(snapshot.observed_trading_ids)  # populated only from canonical ETF kinds
    logged = [key for key in admitted if status.get(key) != (OBSERVED_TRADING_STATUS if key in observed else "listed")]
    unverified = set(snapshot.unverified_ids) | set(snapshot.delisting_unverified_ids)
    recomputed = [key for key in admitted if key not in snapshot.eligible_ids or key in unverified]
    bad = sorted(set(logged) | set(recomputed))
    if bad:
        return _result(False, f"{len(bad)} of {len(admitted)} admitted instruments lack verified membership", {"unverified": bad}, cap=cap)
    return CheckResult(True, f"{len(admitted)} admitted instruments verified ({len(observed)} ETF observed-trading)")


def _index_coverage_check(day: date, context: _Context) -> CheckResult:
    """Count the source cohort, including members absent from the listing ledger.

    Coverage is a stored-price existence check, not a scoreability/staleness gate.
    Half-open dates and both knowledge times are applied independently.
    """
    membership = context.inputs.membership
    scopes = {str(row["scope"]) for row in (*membership.revisions, *membership.captures)
              if str(row["scope"]).startswith(INDEX_SCOPE_PREFIXES)} if membership is not None else set()
    frame = context.inputs.index_coverage
    if frame is None:
        if membership is None:
            return _fail("unavailable: listing scopes and index coverage sidecar are unavailable")
        if scopes:
            return _fail(context.reason("index_coverage", "unavailable: index coverage sidecar is missing"))
        return CheckResult(True, "no listing index scopes; members=0, covered=0, unbound=0, no_price=0",
                           counts={"members": 0, "covered": 0, "unbound": 0, "no_price": 0})
    required = {"scope", "source_ticker", "instrument_id", "valid_from", "valid_to", "member_known_at",
                "identity_known_at", "binding_status", "reason"}
    if not required.issubset(frame.columns):
        return _fail("unavailable: index coverage sidecar lacks " + ", ".join(sorted(required - set(frame.columns))))
    if not scopes.issubset(set(frame["scope"])):
        return _fail("unavailable: index coverage sidecar omits listing index scopes")
    cutoff = _timestamp(day)
    active = []
    try:
        for row in frame.to_dict("records"):
            if not isinstance(row["scope"], str) or not row["scope"].startswith("listing:"):
                raise ValueError("invalid scope")
            if not isinstance(row["source_ticker"], str) or not row["source_ticker"].strip():
                raise ValueError("missing source ticker")
            start = date.fromisoformat(row["valid_from"])
            end = None if pd.isna(row["valid_to"]) else date.fromisoformat(row["valid_to"])
            known = _timestamp(row["member_known_at"])
            identity = None if pd.isna(row["identity_known_at"]) else _timestamp(row["identity_known_at"])
            if pd.isna(known) or (identity is not None and pd.isna(identity)) or (end is not None and end <= start):
                raise ValueError("invalid dates")
            if row["binding_status"] not in {"bound", "unbound"}:
                raise ValueError("invalid binding status")
            if start <= day and (end is None or day < end) and known <= cutoff:
                active.append((row, identity))
    except (TypeError, ValueError):
        return _fail("unavailable: malformed index coverage sidecar")
    keys = [(row["scope"], row["source_ticker"]) for row, _ in active]
    if len(keys) != len(set(keys)):
        return _fail("unavailable: overlapping index coverage member rows")
    # A scope with its own capture known by the cutoff needs a visible census row on the day (SDD C3).
    captured = {str(row["scope"]) for row in membership.captures
                if str(row["scope"]).startswith(INDEX_SCOPE_PREFIXES) and str(row["snapshot_date"]) <= day.isoformat()
                and _timestamp(row["known_at"]) <= cutoff} if membership is not None else set()
    missing = sorted(captured - {row["scope"] for row, _ in active})
    if missing:
        return _fail(f"unavailable: no visible census for {', '.join(missing)} on {day}")
    members = len(active)
    covered = unbound = no_price = identity_unavailable = 0
    price_cutoff = context.price_cutoff(day)
    for row, identity in active:
        if row["binding_status"] != "bound":
            unbound += 1
        elif pd.isna(row["instrument_id"]) or identity is None or identity > cutoff:
            identity_unavailable += 1
        elif not len(context.visible_prices(row["instrument_id"], day, price_cutoff)[0]):
            no_price += 1
        else:
            covered += 1
    counts = {"members": members, "covered": covered, "unbound": unbound, "no_price": no_price,
              "identity_unavailable": identity_unavailable}
    # Empty known cohorts impose no coverage requirement; missing scopes above still fail closed.
    share = covered / members if members else 1.0
    detail = (f"members={members}, covered={covered}, unbound={unbound}, no_price={no_price}, "
              f"identity_unavailable={identity_unavailable}; coverage {share:.1%}, need {context.thresholds.min_index_member_coverage:.1%}")
    return CheckResult(share >= context.thresholds.min_index_member_coverage, detail, counts=counts)


def _counts_check(run: pd.DataFrame, admitted: list[str], thresholds: ReadinessThresholds) -> CheckResult:
    if not {"instrument_id", "asset_type", "final_combined_score_10"}.issubset(run.columns):
        return _fail("unavailable: score rows lack instrument_id, asset_type or final_combined_score_10")
    rows = run.loc[run["instrument_id"].astype(str).isin(admitted), ["instrument_id", "asset_type", "final_combined_score_10"]].copy()
    rows["instrument_id"] = rows["instrument_id"].astype(str)
    raw_score = rows["final_combined_score_10"]
    is_boolean = raw_score.map(lambda value: isinstance(value, (bool, np.bool_)))
    score = pd.to_numeric(raw_score, errors="coerce").astype(float)
    rows["score"] = score.where(score.between(0.0, 10.0) & ~is_boolean)
    rows["kind"] = rows["asset_type"].astype(str).str.strip().str.casefold()
    # One instrument is one row: exact duplicates collapse, conflicting duplicates are rejected (never counted).
    distinct = rows.groupby("instrument_id").agg(
        n_kind=("kind", "nunique"), n_score=("score", lambda s: s.dropna().nunique()), n_null=("score", lambda s: int(s.isna().sum())), n=("score", "size")
    )
    conflicting = distinct.index[(distinct["n_kind"] > 1) | (distinct["n_score"] > 1) | ((distinct["n_null"] > 0) & (distinct["n_null"] < distinct["n"]))]
    scoreable = rows.loc[rows["score"].notna() & ~rows["instrument_id"].isin(conflicting)].drop_duplicates("instrument_id")
    kind = scoreable["kind"]
    stocks = int(kind.isin(thresholds.stock_count_asset_types).sum())
    etfs = int(kind.isin(thresholds.etf_count_asset_types).sum())
    problems = []
    if stocks < thresholds.min_scoreable_stocks:
        problems.append(f"stocks {stocks}<{thresholds.min_scoreable_stocks}")
    if etfs < thresholds.min_scoreable_etfs:
        problems.append(f"etfs {etfs}<{thresholds.min_scoreable_etfs}")
    counts = {"scoreable_stocks": stocks, "scoreable_etfs": etfs}
    if len(conflicting):
        problems.append(f"{len(conflicting)} instruments with conflicting duplicate score rows")
    if problems:
        return CheckResult(False, "; ".join(problems), counts=counts)
    return CheckResult(True, f"stocks {stocks}, etfs {etfs}", counts=counts)


def _family_check(run: pd.DataFrame, admitted: list[str], context: _Context, cap: int) -> CheckResult:
    thresholds = context.thresholds
    if context.weight_error:
        return _fail(f"unavailable: {context.weight_error}")
    needed = {"instrument_id", "asset_type", "freshness_status", "pit_terms_unavailable", "missing_components"}
    if not needed.issubset(run.columns):
        return _fail(f"unavailable: score rows lack {', '.join(sorted(needed - set(run.columns)))}")
    metadata = sorted(needed - {"instrument_id"})
    rows = run[["instrument_id", *metadata]].copy()
    rows["instrument_id"] = rows["instrument_id"].astype(str)
    rows = rows.loc[rows["instrument_id"].isin(admitted)]
    for column in metadata:
        rows[column] = rows[column].map(lambda value: value if isinstance(value, str) else None)
    rows = rows.drop_duplicates().set_index("instrument_id")
    conflicting = set(rows.index[rows.index.duplicated(keep=False)])
    missing_by_family: dict[str, list[str]] = {}
    not_fresh: list[str] = []
    unclassified: list[str] = []
    not_scored: list[str] = []
    unavailable_metadata: list[str] = []
    complete = 0
    for key in admitted:
        if key in conflicting:
            continue
        if key not in rows.index:
            not_scored.append(key)
            continue
        row = rows.loc[key]
        kind = str(row["asset_type"]).strip().casefold()
        policy = "STOCK" if kind in thresholds.stock_like_asset_types else "ETF" if kind in thresholds.etf_policy_asset_types else None
        if policy is None:
            unclassified.append(key)
            continue
        fields = [row[column] for column in ("pit_terms_unavailable", "missing_components")]
        if not all(isinstance(value, str) for value in fields) or not isinstance(row["freshness_status"], str):
            unavailable_metadata.append(key)  # null or malformed availability metadata is unavailable, never apparent completeness
            continue
        absent = {part.strip() for value in fields for part in value.split("|") if part.strip()}
        missing = [family for family in context.weighted[policy] if family in absent]
        for family in missing:
            missing_by_family.setdefault(f"missing:{family}", []).append(key)
        fresh = str(row["freshness_status"]).strip().casefold() in thresholds.fresh_statuses
        if not fresh:
            not_fresh.append(key)
        if not missing and fresh:
            complete += 1
    share = complete / len(admitted)
    gaps: dict[str, list[str]] = dict(missing_by_family)
    if conflicting:
        gaps["metadata_conflict"] = sorted(conflicting)
    for label, ids in (("not_fresh", not_fresh), ("unclassified_asset_type", unclassified), ("not_scored", not_scored), ("metadata_unavailable", unavailable_metadata)):
        if ids:
            gaps[label] = ids
    detail = f"{complete}/{len(admitted)} admitted complete and fresh ({share:.1%}, need {thresholds.min_family_complete_share:.0%})"
    return _result(share >= thresholds.min_family_complete_share, detail, gaps, {"complete": complete, "admitted": len(admitted)}, cap=cap)


def _price_check(day: date, admitted: list[str], context: _Context, cap: int) -> CheckResult:
    if not context.prices_usable:
        return _fail(context.reason("prices", "unavailable: no stored prices"))
    target = np.datetime64(day, "D")
    stale = context.thresholds.max_stale_business_days
    lacking: list[str] = []
    cutoff = context.price_cutoff(day)
    for key in admitted:
        days, _ = context.visible_prices(key, day, cutoff)
        if not len(days) or int(np.busday_count(days[-1], target)) > stale:
            lacking.append(key)
    share = 1.0 - len(lacking) / len(admitted)
    detail = f"{len(admitted) - len(lacking)}/{len(admitted)} admitted instruments priced ({share:.1%}, need {context.thresholds.min_price_coverage_share:.0%})"
    return _result(share >= context.thresholds.min_price_coverage_share, detail, {"no_recent_price": lacking} if lacking else {}, cap=cap)


def _fx_check(day: date, admitted: list[str], context: _Context, cap: int) -> CheckResult:
    foreign: dict[str, list[str]] = {}
    unknown: list[str] = []
    cutoff = context.price_cutoff(day)
    for key in admitted:
        currency = context.currency_at(key, day, cutoff)
        major = major_currency(currency) if currency else None
        if major is None:
            unknown.append(key)
        elif major != "EUR":
            foreign.setdefault(major, []).append(key)
    gaps: dict[str, list[str]] = {}
    if unknown:
        gaps["currency_unknown"] = unknown
    if foreign:
        book = EurRateBook(context.inputs.fx if not context.inputs.fx.empty else None, known_by=datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=timezone.utc))
        for currency, members in sorted(foreign.items()):
            rate = book.series(currency, [day])
            value = rate.rates.iloc[0]
            if not (pd.notna(value) and float(value) > 0):
                reason = str(rate.reasons.iloc[0] or "rate unavailable")[:100]
                gaps[f"{currency}_to_EUR ({reason})"] = members
    if gaps:
        return _result(False, f"FX unavailable for {len([k for k in gaps if k != 'currency_unknown'])} currencies" + ("; currency unknown for some instruments" if unknown else ""), gaps, cap=cap)
    return CheckResult(True, f"{len(foreign)} foreign currencies available" if foreign else "no foreign currency needed")


def _gate_check(run: pd.DataFrame, thresholds: ReadinessThresholds, cap: int) -> CheckResult:
    column = thresholds.gate_results_column
    if column not in run.columns:
        return _fail(f"unavailable: score rows have no {column} column (per-gate results are not stored)")
    failing = [str(key) for key, value in zip(run["instrument_id"], run[column]) if not _gates_well_formed(value)]
    if len(failing) > thresholds.max_gate_wiring_failures:
        return _result(False, f"{len(failing)} of {len(run)} scored rows store no valid per-gate results", {"gate_wiring": failing}, cap=cap)
    return CheckResult(True, f"{len(run)} rows with per-gate results")


def _gates_well_formed(value: object) -> bool:
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return False
    if isinstance(parsed, np.ndarray):
        parsed = parsed.tolist()
    if not isinstance(parsed, list) or not parsed:
        return False
    return all(
        isinstance(item, Mapping) and str(item.get("gate_id") or "").strip() and isinstance(item.get("passed"), bool)
        and "severity" in item and "reason" in item
        for item in parsed
    )


def _decision_dates_check(days: list[date], context: _Context, start: date, end: date) -> CheckResult:
    if not days:
        reason = context.reason("prices", f"no {CALENDAR_INSTRUMENT_ID} benchmark session between {start} and {end}")
        return _fail(reason)
    if not context.prices_usable:
        return _fail(context.reason("prices", "unavailable: no stored prices"))
    missing = [day.isoformat() for day in days if not context.benchmark_priced(day)]
    if missing:
        return _fail(f"{len(missing)} scheduled decision dates have no usable {CALENDAR_INSTRUMENT_ID} price (e.g. {', '.join(missing[:3])})")
    return CheckResult(True, f"{len(days)} decision dates")


def _benchmark_sessions_check(context: _Context, start: date, end: date) -> CheckResult:
    if not context.prices_usable:
        return _fail(context.reason("prices", "unavailable: no stored prices"))
    sessions = set(context.schedule(start, end))
    benchmark = {day for day in sessions if context.benchmark_priced(day)}
    if not sessions:
        return _fail("unavailable: no price session in the interval")
    share = len(benchmark) / len(sessions)
    need = context.thresholds.min_price_coverage_share
    detail = f"{CALENDAR_INSTRUMENT_ID} priced on {len(benchmark)}/{len(sessions)} sessions ({share:.2%}, need {need:.0%})"
    return CheckResult(share >= need, detail, counts={"sessions": len(sessions), "benchmark_sessions": len(benchmark)})


__all__ = [
    "CAVEATS",
    "CHECKS",
    "CONFIG_PATH",
    "CheckResult",
    "DateReport",
    "ReadinessInputs",
    "ReadinessReport",
    "ReadinessThresholds",
    "evaluate_readiness",
    "load_benchmark_inputs",
    "load_inputs",
    "load_session_inputs",
    "load_thresholds",
    "paper_bot_readiness_failure",
]
