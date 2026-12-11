"""Stage B of the paper bots: next-session paper execution through ``PaperLedger``.

Stage A freezes the monthly targets (``paper_bots.py``). This module turns each frozen decision into paper orders
that fill at the open of the first session strictly after the decision date, with the ``costs.py`` basis points, the
flat commission and the lot policy, through the same guarded ``PaperLedger`` order path the owner's paper account
uses. B0 is the cash-flow-matched VWCE shadow account of the ledger. A fill that cannot happen (no session data,
zero volume, a refused order, no settled cash) is stored as a ``missed`` record and its cash stays in the account, so
it affects wealth; nothing is hidden. Nothing here can place a real order: ``execution_allowed`` is false.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Callable, Iterable, Mapping

import pandas as pd
import yaml

from etf_cockpit.core.config import load_config
from etf_cockpit.core.paths import CONFIG_DIR, ROOT
from etf_cockpit.data.duckdb_store import load_prices, price_store_exists
from etf_cockpit.data.fx_data import build_fx_rate_snapshot, fx_cross_rate, load_fx_rates
from etf_cockpit.data.import_pipeline import reconstructed_price_availability
from etf_cockpit.data.local_storage import (
    StorageRevisionConflict,
    StorageSchemaError,
    TransactionalStore,
    storage_layout,
)
from etf_cockpit.data.provenance import metadata_from_frame
from etf_cockpit.portfolio import paper_bots as bots
from etf_cockpit.portfolio.benchmark_reference import (
    VwceReferenceSeriesCheck,
    validate_vwce_reference_series,
)
from etf_cockpit.portfolio.costs import estimate_execution_cost
from etf_cockpit.portfolio.paper_trading import (
    SESSION_OPEN_OBSERVATION,
    PaperLedger,
    PaperLedgerError,
    ShadowCostPolicy,
)
from etf_cockpit.portfolio.proposal_policy import (
    REQUIRED_GATES,
    GateEvidence,
    ProposalRequest,
    build_proposal_decision,
    current_authority_policy_checksum,
)
from etf_cockpit.signals.friction_edge import FrictionGateResult, evaluate_friction_gate

EXECUTION_CONFIG_PATH = CONFIG_DIR / "paper_bots_execution_v1.yaml"
FORWARD_PLAN_TYPE = "paper_bot_execution_plan"
FORWARD_RECORD_TYPE = "paper_bot_execution"
REPLAY_DECISION_TYPE = "paper_bot_replay_decision"
REPLAY_PLAN_TYPE = "paper_bot_replay_plan"
REPLAY_RECORD_TYPE = "paper_bot_replay_execution"
PRICE_FILE_RELATIVE = Path("data") / "validated" / "prices" / "prices_daily.parquet"
SESSION_OPENS_RELATIVE = Path("data") / "validated" / "prices" / "session_opens.parquet"
EXECUTION_ALLOWED = False
NETWORK_ACCESS_ALLOWED = False
LEDGER_PRICE_BASIS = "as_traded_units_gross_cash_dividends"
_PENDING_SHADOW_MARKERS = ("No eligible benchmark session", "Benchmark execution close is unavailable")
_AVAILABLE_BUYING_POWER = re.compile(r"available buying power is ([0-9.]+)")
_MAX_WARNINGS = 12
# Owner spec 2026-10-22 concentration classes. Universe instrument types that name one issuer (stricter stock cap).
_STOCK_LIKE_TYPES = frozenset({"stock", "equity_certificate", "equity certificate", "certificate"})
# Universe sector labels that describe breadth or size, not an industry: they never count toward the sector cap.
_NON_SECTOR_LABELS = frozenset({"broad", "small cap"})
# Universe region labels that span many countries: they never count toward the country cap (an unrecognised label does).
_MULTI_COUNTRY_REGIONS = frozenset({
    "world", "global", "europe", "emerging markets", "developed markets", "eurozone", "asia", "asia pacific",
    "north america", "latin america", "africa", "middle east", "frontier markets",
})
_POSITION_LIMIT_WEIGHTS = (
    "narrow_etf_max_weight", "unknown_class_max_weight", "stock_entry_max_weight", "stock_trim_trigger_weight",
    "stock_trim_to_weight", "sector_max_weight", "country_max_weight",
)


@dataclass(frozen=True)
class Track:
    """Where one record stream lives. The replay track never shares a store, a ledger or an entity type with forward."""

    name: str
    label: str | None
    caveat: str | None
    store_root: Path
    ledger_root: Path
    decision_type: str
    plan_type: str
    record_type: str

    @property
    def failure_type(self) -> str:
        """Execution failures live beside, never inside, the order-record stream (a retry must not see them)."""
        return f"{self.record_type}_failure"


def forward_track(root: Path) -> Track:
    return Track(
        "forward", None, None, root, root / "data" / "paper_bots" / "ledger",
        bots.DECISION_ENTITY_TYPE, FORWARD_PLAN_TYPE, FORWARD_RECORD_TYPE,
    )


def replay_track(root: Path, config: Mapping[str, Any]) -> Track:
    base = root / "data" / "paper_bots_replay"
    replay = config["replay"]
    return Track(
        "replay", str(replay["label"]), str(replay["caveat"]), base, base / "ledger",
        REPLAY_DECISION_TYPE, REPLAY_PLAN_TYPE, REPLAY_RECORD_TYPE,
    )


@dataclass(frozen=True)
class ExecutionRunResult:
    status: str
    track: str
    as_of: str | None
    records: tuple[dict[str, Any], ...] = ()
    appended: int = 0
    reason: str | None = None
    warnings: tuple[str, ...] = ()
    label: str | None = None
    survivorship_unverified: bool = False
    pit_basis: str | None = None  # "reconstructed" when the replay book read bars under the reconstructed PIT rule


class _SplitNotKnown(PaperLedgerError):
    """A split in the order's span is not known at the sizing or fill time."""


class PriceBook:
    """Point-in-time daily bars of every instrument; the benchmark calendar defines the sessions.

    ``observations`` are the session-opens rows (SDD C7). When they are given, a forward fill takes its open only from
    them; ``None`` keeps the daily-bar open (the replay track and explicit in-memory books).

    ``instrument_rows`` (``from_root``): ``frame`` holds the benchmark only; the rows of a list of instruments are read
    in one call by ``preload``, or for one instrument the first time a bar, a last bar or its action bars are asked for.
    """

    def __init__(
        self, frame: pd.DataFrame | None, *, known_at: datetime | None, benchmark_id: str = "VWCE", error: str | None = None,
        observations: pd.DataFrame | None = None, instrument_rows: Callable[[list[str]], pd.DataFrame] | None = None,
    ) -> None:
        self.known_at = known_at.astimezone(timezone.utc) if isinstance(known_at, datetime) and known_at.tzinfo else None
        self.benchmark_id = benchmark_id
        self.error = error
        self.observations: dict[tuple[str, date], list[dict[str, Any]]] | None = None
        if observations is not None:
            self.observations = {}
            try:
                if not observations.empty:
                    sessions = pd.to_datetime(observations["session_date"], errors="coerce")
                    for row, session in zip(observations.to_dict("records"), sessions, strict=True):
                        row["_known_at"] = bots._parse_timestamp(row.get("known_at"))
                        if not pd.isna(session) and row["_known_at"] is not None:
                            key = (str(row["instrument_id"]).strip().upper(), session.date())
                            self.observations.setdefault(key, []).append(row)
            except (KeyError, TypeError, ValueError):
                self.error = "Session open observations are malformed."
        self._bars: dict[str, dict[date, dict[str, Any]]] = {}
        self._dates: dict[str, list[date]] = {}
        self._frame = pd.DataFrame()
        self._rows_of: Callable[[list[str]], pd.DataFrame] | None = None
        self._per_bar_knowledge = isinstance(frame, pd.DataFrame) and "known_at" in frame.columns
        basis = frame["pit_basis"].dropna().unique() if isinstance(frame, pd.DataFrame) and "pit_basis" in frame.columns else ()
        self.pit_basis: str | None = str(basis[0]) if len(basis) == 1 else None
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            if instrument_rows is None:
                self.error = self.error or "Price history is empty."
            else:
                self._rows_of = instrument_rows  # no benchmark rows: the book is unusable, other instruments still read
            return
        data, problem = self._prepared(frame)
        if data is None:
            self.error = problem
            return
        self._frame = data
        self._index(data)
        self._rows_of = instrument_rows

    def _prepared(self, frame: pd.DataFrame) -> tuple[pd.DataFrame | None, str | None]:
        """The sorted, normalised copy of ``frame`` with ``_instrument`` (and ``_known_at``), or the reason it is unusable."""

        data = frame.copy()
        id_column = next((name for name in ("instrument_id", "etf_id") if name in data.columns), None)
        if id_column is None or not {"date", "close"}.issubset(data.columns):
            return None, "Price history lacks the date, close or instrument columns."
        data["_instrument"] = data[id_column].astype(str).str.strip().str.upper()
        data["date"] = pd.to_datetime(data["date"], errors="coerce")
        if getattr(data["date"].dt, "tz", None) is not None:
            data["date"] = data["date"].dt.tz_convert("UTC").dt.tz_localize(None)
        data["date"] = data["date"].dt.normalize()
        if self._per_bar_knowledge:
            # Missing, naive or malformed row timestamps stay unavailable.
            data["_known_at"] = data["known_at"].map(bots._parse_timestamp)
        data = data.dropna(subset=["date"]).sort_values(["_instrument", "date"], kind="stable")
        if data.duplicated(["_instrument", "date"]).any():
            return None, "Price history has duplicate instrument sessions."
        return data.reset_index(drop=True), None

    def _index(self, data: pd.DataFrame) -> None:
        for instrument, group in data.groupby("_instrument", sort=False):
            rows = {item["date"].date(): item for item in group.to_dict("records")}
            self._bars[str(instrument)] = rows
            self._dates[str(instrument)] = sorted(rows)

    def _load(self, instrument: str) -> None:
        """Index ``instrument`` on its first use; an instrument nobody asks for is never read."""

        problem = self.preload([instrument])
        if problem is not None:
            raise ValueError(f"{instrument}: {problem}")

    def preload(self, instruments: Iterable[str]) -> str | None:
        """Index the ``instruments`` not indexed yet with one store read; a caller that knows its set calls it first.

        Unusable rows (a duplicate session) set ``error`` as the whole-store book did and are returned; those instruments
        stay unindexed, so a later use reads and fails again (the caller must check ``error`` after it)."""

        wanted = sorted({str(item).upper() for item in instruments} - set(self._dates))
        if self._rows_of is None or not wanted:
            return None
        rows = self._rows_of(wanted)
        data, problem = (None, None) if rows.empty else self._prepared(rows)
        if problem is not None:
            self.error = self.error or problem
            return problem
        for instrument in wanted:
            self._bars[instrument], self._dates[instrument] = {}, []
        if data is not None:
            self._index(data)
        return None

    @classmethod
    def from_root(
        cls, root: Path, *, benchmark_id: str = "VWCE", with_observations: bool = False, reconstructed: bool = False,
        eager: bool = False,
    ) -> "PriceBook":
        """The stored price book: the benchmark is read now, every other instrument when it is first asked for.

        ``reconstructed`` (replay readers only): bars are read under the reconstructed PIT rule (OD-1 = b).
        ``eager`` reads and indexes the whole store, as ``first_price_dates`` needs.
        """

        path = Path(root) / PRICE_FILE_RELATIVE
        opens = Path(root) / SESSION_OPENS_RELATIVE
        try:
            if not price_store_exists(path):  # never the sample store that load_prices can create on the default path
                raise FileNotFoundError(path)
            frame = load_prices(path, etf_ids=None if eager else [benchmark_id.upper()])
            observations = (pd.read_parquet(opens) if opens.is_file() else pd.DataFrame()) if with_observations else None
        except (OSError, ValueError) as exc:
            return cls(None, known_at=None, benchmark_id=benchmark_id, error=f"Price history unavailable: {type(exc).__name__}.")
        if "known_at" not in frame.columns:
            return cls(None, known_at=None, benchmark_id=benchmark_id, error="Per-bar price known_at is unavailable.")
        stamp = reconstructed_price_availability if reconstructed else (lambda rows: rows)
        return cls(
            stamp(frame), known_at=None, benchmark_id=benchmark_id, observations=observations,
            instrument_rows=None if eager else (lambda instruments: stamp(load_prices(path, etf_ids=instruments))),
        )

    @property
    def sessions(self) -> list[date]:
        return self._dates.get(self.benchmark_id.upper(), [])

    @property
    def usable(self) -> bool:
        return self.error is None and bool(self.sessions)

    def sessions_after(self, day: date) -> list[date]:
        sessions = self.sessions
        return sessions[bisect_right(sessions, day):]

    def first_session_on_or_after(self, day: date) -> date | None:
        sessions = self.sessions
        index = bisect_right(sessions, day - timedelta(days=1))
        return sessions[index] if index < len(sessions) else None

    def bar(self, instrument_id: str, day: date, *, known_by: datetime | None = None) -> dict[str, Any] | None:
        key = str(instrument_id).upper()
        self._load(key)
        bar = self._bars.get(key, {}).get(day)
        if bar is not None and self._per_bar_knowledge:
            known = bar.get("_known_at")
            if not isinstance(known, datetime) or pd.isna(known) or (known_by is not None and known > known_by):
                return None
        return bar

    def observed_open(self, instrument_id: str, session: date, *, known_by: datetime) -> dict[str, Any] | None:
        """Return the latest unambiguous observation visible at the requested cutoff."""

        rows = [row for row in (self.observations or {}).get((str(instrument_id).upper(), session), ()) if row["_known_at"] <= known_by]
        if not rows:
            return None
        newest = max(rows, key=lambda row: row["_known_at"])
        fields = ("open", "close", "volume", "currency", "dividends", "stock_splits", "actions_evidenced",
                  "provider_symbol", "source", "provider")
        for row in rows:
            if row["_known_at"] == newest["_known_at"] and any(repr(row.get(field)) != repr(newest.get(field)) for field in fields):
                return None
        return newest

    def last_bar(self, instrument_id: str, day: date, *, known_by: datetime | None = None) -> dict[str, Any] | None:
        key = str(instrument_id).upper()
        self._load(key)
        dates = self._dates.get(key, [])
        index = bisect_right(dates, day)
        for candidate in reversed(dates[:index]):
            bar = self.bar(instrument_id, candidate, known_by=known_by)
            if bar is not None:
                return bar
        return None

    def first_price_dates(self) -> dict[str, date]:
        """The first available price session of every instrument (known on that day, never earlier)."""

        if self._rows_of is not None:
            raise ValueError("first_price_dates needs the whole store: build the book with PriceBook.from_root(..., eager=True).")
        return {instrument: dates[0] for instrument, dates in self._dates.items() if dates}

    def action_available_at(self, bar: Mapping[str, Any]) -> datetime | None:
        # available_at is action authority; a later ingestion time must not replace it.
        return bots._parse_timestamp(bar.get("available_at", bar.get("known_at"))) or (
            self.known_at if "available_at" not in bar and "known_at" not in bar else None
        )

    def action_bars(self, instrument: str) -> list[dict[str, Any]]:
        key = instrument.upper()
        self._load(key)
        return list(self._bars.get(key, {}).values())

    @staticmethod
    def require_actions(bar: Mapping[str, Any], instrument: str) -> None:
        evidenced = bar.get("actions_evidenced")
        if type(evidenced).__name__ not in {"bool", "bool_"} or not bool(evidenced):
            raise PaperLedgerError(f"corporate_actions_unaccounted: {instrument}: actions_evidenced is not true")
        for column in ("dividends", "stock_splits"):
            value = bots._finite_number(bar.get(column))
            if value is None or value < 0:
                raise PaperLedgerError(f"corporate_actions_unaccounted: {instrument}: invalid {column}")

    def split_scale(self, instrument: str, day: date) -> Decimal:
        """Undo the provider's *subsequent* split adjustments, including reverse splits.

        This is a unit conversion of the stored snapshot, never future cash or an
        action signal. Without it a 10:1 split already embedded in old OHLC would
        be counted twice when the ledger multiplies the old units by ten.
        """
        scale = Decimal(1)
        for bar in self.action_bars(instrument):
            if bar["date"].date() > day:
                self.require_actions(bar, instrument)
                ratio = Decimal(str(bar["stock_splits"]))
                if ratio:
                    scale *= ratio
        return scale

    def split_ratio_between(self, instrument: str, start: date, end: date, *, known_by: datetime | None = None) -> Decimal:
        ratio = Decimal(1)
        for bar in self.action_bars(instrument):
            if start < bar["date"].date() <= end:
                self.require_actions(bar, instrument)
                value = Decimal(str(bar["stock_splits"]))
                if value:
                    available = self.action_available_at(bar)
                    if available is None or (known_by is not None and available > known_by):
                        raise _SplitNotKnown(f"corporate_actions_unaccounted: {instrument}: split not known at sizing/fill time")
                    ratio *= value
        return ratio

    def ledger_bar(self, instrument: str, day: date, *, known_by: datetime | None = None) -> dict[str, Any] | None:
        """OHLC and cash distributions in actual units on the bar date.

        Provider OHLC/dividends are split-adjusted, adjusted_close additionally
        assumes reinvestment. The ledger uses nominal units and gross cash only;
        adjusted_close must never be used as a position mark as well.
        """
        bar = self.bar(instrument, day, known_by=known_by)
        if bar is None:
            return None
        self.require_actions(bar, instrument)
        scale = self.split_scale(instrument, day)
        result = dict(bar)
        for column in ("open", "high", "low", "close", "dividends"):
            value = bots._finite_number(bar.get(column))
            if value is not None:
                result[column] = float(Decimal(str(value)) * scale)
        return result

    def benchmark_frame(self) -> pd.DataFrame:
        rows = self._frame.loc[self._frame["_instrument"] == self.benchmark_id.upper()] if not self._frame.empty else self._frame
        return rows.drop(columns=["_instrument"]).reset_index(drop=True)

    def benchmark_check(self, cutoff: datetime) -> tuple[pd.DataFrame, VwceReferenceSeriesCheck]:
        """The benchmark series as it was known at ``cutoff``: sessions from the cutoff day on are never used."""

        frame = self.benchmark_frame()
        if not frame.empty:
            frame = frame.loc[frame["date"].dt.date < cutoff.date()].reset_index(drop=True)
        if self._per_bar_knowledge and not frame.empty:
            frame = frame.loc[frame["_known_at"].notna() & (frame["_known_at"] <= cutoff)].reset_index(drop=True)
            known_at = frame["_known_at"].max() if not frame.empty else None
        else:
            # Explicit in-memory books retain the caller's legacy snapshot attestation.
            known_at = None if self.known_at is None else min(self.known_at, cutoff)
        if self.error is not None or frame.empty or known_at is None:
            reason = self.error or "price_known_at_unavailable_or_no_session_before_the_cutoff"
            return frame, VwceReferenceSeriesCheck("unavailable", (reason,), None, None, len(frame), None, None)
        metadata = replace(
            metadata_from_frame(
                frame, source_name="yfinance", source_type="prices",
                as_of_date=frame["date"].max().date(), currency="EUR",
            ),
            ingested_at=known_at,
        )
        return frame, validate_vwce_reference_series(frame, known_at=known_at.isoformat(), provider_metadata=metadata)


def load_execution_config(path: Path | None = None) -> tuple[bytes, dict[str, Any]]:
    raw = Path(path or EXECUTION_CONFIG_PATH).read_bytes()
    payload = yaml.safe_load(raw.decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("schema_version") != "paper_bots_execution.v1":
        raise ValueError("unsupported paper bot execution specification")
    if payload.get("base_currency") != "EUR" or payload.get("fill_rule") != "next_session_open":
        raise ValueError("paper bots execute in EUR at the next session open only")
    split_sessions = payload.get("max_order_split_sessions", 5)
    if isinstance(split_sessions, bool) or not isinstance(split_sessions, int) or split_sessions < 1:
        raise ValueError("invalid paper bot execution setting: max_order_split_sessions")
    payload["max_order_split_sessions"] = split_sessions
    for key in ("lot_size", "rebalance_tolerance_weight", "min_trade_value_eur", "max_buy_retry_sessions",
                "missed_fill_grace_calendar_days", "sizing_price_max_age_days", "max_stale_mark_sessions",
                "proposal_validity_days"):
        number = bots._finite_number(payload.get(key))
        if number is None or number < 0 or (key in {"lot_size", "proposal_validity_days"} and number <= 0):
            raise ValueError(f"invalid paper bot execution setting: {key}")
        payload[key] = number
    for key in ("rule_expected_benefit_bps", "rule_uncertainty_bps"):
        number = bots._finite_number(payload.get(key))  # an absent benefit stays None: every order then fails closed
        if payload.get(key) is not None and (number is None or number < 0):
            raise ValueError(f"invalid paper bot execution setting: {key}")
        payload[key] = number
    hour, _, minute = str(payload.get("fill_time_utc", "")).partition(":")
    payload["_fill_time"] = time(int(hour), int(minute))
    for key in ("cost_model", "uncertainty", "replay", "position_limits"):
        if not isinstance(payload.get(key), dict):
            raise ValueError(f"paper bot execution section is missing: {key}")
    payload["position_limits"] = _validated_position_limits(payload["position_limits"])
    if not isinstance(payload.get("paper_approvals"), list) or not payload["paper_approvals"]:
        raise ValueError("paper bot execution needs its paper approvals")
    return raw, payload


def _validated_position_limits(raw: Mapping[str, Any]) -> dict[str, float]:
    """The percent-of-NAV caps; every share is a finite fraction in (0, 1] and the stock trim levels are consistent."""

    limits: dict[str, float] = {}
    for key in _POSITION_LIMIT_WEIGHTS:
        number = bots._finite_number(raw.get(key))
        if number is None or not 0 < number <= 1:
            raise ValueError(f"invalid paper bot position limit: {key}")
        limits[key] = number
    if limits["stock_entry_max_weight"] > limits["stock_trim_trigger_weight"] or limits["stock_trim_to_weight"] > limits["stock_trim_trigger_weight"]:
        raise ValueError("invalid paper bot position limit: stock entry and trim-to weights must not exceed the trim trigger")
    ceiling = bots._finite_number(raw.get("ledger_absolute_exposure_ceiling_eur"))
    if ceiling is None or ceiling <= 0:
        raise ValueError("invalid paper bot position limit: ledger_absolute_exposure_ceiling_eur")
    limits["ledger_absolute_exposure_ceiling_eur"] = ceiling
    return limits


def _cost_policy(root: Path, config: Mapping[str, Any]) -> tuple[ShadowCostPolicy, dict[str, Any], tuple[str, ...], Any]:
    """Derive the account-wide commission and adverse basis points from ``configs/costs.yaml`` (costs.py model)."""

    config_dir = root / "configs" if (root / "configs" / "costs.yaml").is_file() else CONFIG_DIR
    app_config = load_config(config_dir)
    model = config["cost_model"]
    order_value = float(model["reference_order_value_eur"])
    base = estimate_execution_cost(app_config, str(model["reference_instrument"]), order_value, session="continuous")
    session = estimate_execution_cost(app_config, str(model["reference_instrument"]), order_value, session=str(model["session"]))
    fixed_bps = base.commission_eur / order_value * 10_000.0
    base_variable = base.total_cost_bps - fixed_bps
    session_variable = session.total_cost_bps - session.commission_eur / order_value * 10_000.0
    multiplier = session_variable / base_variable if base_variable > 0 else 1.0
    adverse = (base.spread_bps + base.slippage_bps + base.fx_bps + base.gap_bps) * multiplier
    policy = ShadowCostPolicy(
        commission=Decimal(str(round(base.commission_eur, 8))),
        adverse_bps=Decimal(str(round(adverse, 8))),
        lot_size=Decimal(str(config["lot_size"])),
    )
    evidence = {
        "model_id": base.model_id,
        "cost_policy": policy.to_payload(),
        "cost_policy_digest": policy.digest(),
        "spread_bps": base.spread_bps,
        "slippage_bps": base.slippage_bps,
        "fx_bps": base.fx_bps,
        "gap_bps": base.gap_bps,
        "session_multiplier": round(multiplier, 8),
        "market_impact_excluded": "no order-size or volume input exists for a paper bot; a retail-size order has none",
    }
    return policy, evidence, tuple(sorted(app_config.universe.by_id())), app_config


def _ensure_limits(track: Track, root: Path, universe_ids: tuple[str, ...], *, exposure_ceiling: float | None = None) -> None:
    """Give the bot ledger root its own pre-trade limits: the owner's numeric limits, the configured universe allowlist.

    ``exposure_ceiling`` replaces the absolute ``max_position_exposure`` of this ledger root only (the owner's live
    ``pre_trade_limits_v1.yaml`` is never changed): the paper bots are held to the percent-of-NAV position limits instead.

    A digest of the universe and the source limits sits beside the file: when either changes (an instrument was added to
    the universe, the owner edited a limit) the file is rewritten, so the allowlist never freezes at first creation. A file
    without a digest (written before it existed) is adopted as it is and refreshed on the next change.
    """

    target = track.ledger_root / "configs" / "pre_trade_limits_v1.yaml"
    marker = target.with_name("pre_trade_limits_v1.source-digest")
    local = root / "configs" / "pre_trade_limits_v1.yaml"
    source = local if local.is_file() else CONFIG_DIR / "pre_trade_limits_v1.yaml"
    source_bytes = source.read_bytes()
    digest = hashlib.sha256(
        json.dumps({
            "universe": sorted(item.upper() for item in universe_ids), "limits": hashlib.sha256(source_bytes).hexdigest(),
            "exposure_ceiling": exposure_ceiling,
        }).encode("utf-8")
    ).hexdigest()
    if target.is_file():
        if not marker.is_file():
            if exposure_ceiling is not None:  # adopt the legacy file, but never keep its absolute exposure check
                adopted = yaml.safe_load(target.read_text(encoding="utf-8"))
                if isinstance(adopted, dict) and adopted.get("max_position_exposure") != exposure_ceiling:
                    adopted["max_position_exposure"] = exposure_ceiling
                    target.write_text(yaml.safe_dump(adopted, sort_keys=True), encoding="utf-8")
            marker.write_text(digest, encoding="utf-8")
            return
        if marker.read_text(encoding="utf-8").strip() == digest:
            return
    limits = yaml.safe_load(source_bytes.decode("utf-8"))
    if not isinstance(limits, dict) or limits.get("schema_version") != "pre_trade_limits.v1":
        raise ValueError("pre-trade limits are unavailable for the paper bots")
    limits["allowed_instruments"] = sorted({*(item.upper() for item in universe_ids), "VWCE"})
    if exposure_ceiling is not None:
        limits["max_position_exposure"] = exposure_ceiling
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump(limits, sort_keys=True), encoding="utf-8")
    marker.write_text(digest, encoding="utf-8")


def run_paper_bot_execution(
    as_of: datetime | date | str,
    *,
    root: Path | None = None,
    config_path: Path | None = None,
    execution_config_path: Path | None = None,
    price_book: PriceBook | None = None,
    now: datetime | None = None,
) -> ExecutionRunResult:
    """Execute every forward decision known at ``as_of`` whose next session has completed."""

    project_root = Path(root or ROOT).resolve()
    try:
        cutoff = bots._as_of_timestamp(as_of)
    except (TypeError, ValueError) as exc:
        return ExecutionRunResult("unavailable", "forward", None, reason=f"Invalid as_of: {exc}")
    clock = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    if cutoff > clock + timedelta(minutes=5):
        return ExecutionRunResult("unavailable", "forward", bots._time_text(cutoff), reason="as_of is in the future.")
    return _run(forward_track(project_root), project_root, cutoff, config_path, execution_config_path, price_book, None)


def _run(
    track: Track,
    root: Path,
    cutoff: datetime,
    config_path: Path | None,
    execution_config_path: Path | None,
    price_book: PriceBook | None,
    prepare: Callable[[TransactionalStore, Mapping[str, Any], str, PriceBook, list[str]], None] | None,
) -> ExecutionRunResult:
    as_of_text = bots._time_text(cutoff)
    try:
        bots_bytes, bots_config = bots._load_config(Path(config_path or _config_file(root, "paper_bots_v1.yaml", bots.PAPER_BOTS_CONFIG_PATH)))
        exec_bytes, config = load_execution_config(
            execution_config_path or _config_file(root, "paper_bots_execution_v1.yaml", EXECUTION_CONFIG_PATH)
        )
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return ExecutionRunResult("unavailable", track.name, as_of_text, reason=f"Bot specification unavailable: {type(exc).__name__}.", label=track.label)
    config_hash = hashlib.sha256(bots_bytes).hexdigest()
    exec_hash = hashlib.sha256(exec_bytes).hexdigest()
    book = price_book if price_book is not None else PriceBook.from_root(
        root, benchmark_id=str(bots_config["benchmark"]["instrument_id"]), with_observations=track.name == "forward",
    )
    if track.name == "replay" and getattr(book, "membership_fingerprint", None):
        config_hash = hashlib.sha256((config_hash + book.membership_fingerprint).encode()).hexdigest()
        exec_hash = hashlib.sha256((exec_hash + book.membership_fingerprint).encode()).hexdigest()
    if not book.usable:
        return ExecutionRunResult("unavailable", track.name, as_of_text, reason=book.error or "No benchmark sessions are available.", label=track.label)
    try:
        policy, policy_evidence, universe_ids, app_config = _cost_policy(root, config)
        _ensure_limits(track, root, universe_ids, exposure_ceiling=config["position_limits"]["ledger_absolute_exposure_ceiling_eur"])
    except Exception as exc:  # fail closed: costs, universe or limits unreadable
        return ExecutionRunResult("unavailable", track.name, as_of_text, reason=f"Cost model unavailable: {type(exc).__name__}.", label=track.label)

    warnings: list[str] = []
    records: list[dict[str, Any]] = []
    appended = 0
    try:
        with TransactionalStore(track.store_root) as store:
            if prepare is not None:
                prepare(store, bots_config, config_hash, book, warnings)
            decisions = _load_decisions(store, track, cutoff, warnings)
            book.preload(_priced_instruments(track, decisions))  # one store read instead of one per instrument
            if book.error is not None:  # unusable rows of a priced instrument: as the whole-store book, before any plan
                return ExecutionRunResult("unavailable", track.name, as_of_text, reason=book.error, label=track.label)
            frame, check = book.benchmark_check(cutoff)
            context = _Context(
                track, root, cutoff, config, bots_config, config_hash, exec_hash, book, policy, policy_evidence, store, frame, check, warnings,
                app_config,
            )
            for bot_id, items in sorted(decisions.items()):
                try:
                    new_records = _execute_bot(context, bot_id, items)
                except (PaperLedgerError, OSError, ValueError, KeyError) as exc:
                    reason = f"Bot {bot_id[:12]} execution stopped: {type(exc).__name__}: {str(exc)[:160]}"
                    warnings.append(reason)
                    decision = items[-1]
                    intent = {"intent_id": _record_id(bot_id, decision["decision_id"], as_of_text, "execution_failure"),
                              "instrument_id": None, "side": "none", "planned_quantity": "0", "target_weight": "0",
                              "reason": "bot execution failure"}
                    failure = _record(context, decision, intent, None, "failed", reason)
                    if store.get(track.failure_type, failure["record_id"]) is None:
                        store.put_many([(track.failure_type, failure["record_id"], failure)], immutable=True)
                        new_records = [failure]
                    else:
                        new_records = []
                appended += len(new_records)
                records.extend(new_records)
            for bot_id in sorted(decisions):
                _sync_shadow(context, bot_id)
    except (OSError, ValueError, KeyError, StorageSchemaError, StorageRevisionConflict) as exc:
        return ExecutionRunResult("unavailable", track.name, as_of_text, reason=f"Paper bot execution unavailable: {type(exc).__name__}.", warnings=tuple(warnings), label=track.label)
    if len(warnings) > _MAX_WARNINGS:
        warnings = [*warnings[:_MAX_WARNINGS], f"{len(warnings) - _MAX_WARNINGS} further warnings omitted."]
    status = "available" if decisions and not warnings else "partial" if decisions else "unavailable"
    reason = None if status == "available" else (
        "No decision is known at as_of." if not decisions else "Some bot executions reported warnings."
    )
    return ExecutionRunResult(status, track.name, as_of_text, tuple(records), appended, reason, tuple(warnings), track.label)


def _config_file(root: Path, name: str, packaged: Path) -> Path:
    local = root / "configs" / name
    return local if local.is_file() else packaged


@dataclass
class _Context:
    track: Track
    root: Path
    cutoff: datetime
    config: Mapping[str, Any]
    bots_config: Mapping[str, Any]
    config_hash: str
    exec_hash: str
    book: PriceBook
    policy: ShadowCostPolicy
    policy_evidence: Mapping[str, Any]
    store: TransactionalStore
    benchmark_frame: pd.DataFrame
    benchmark_check: VwceReferenceSeriesCheck
    warnings: list[str]
    app_config: Any
    by_intent: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    fx_cache: dict[Any, float | None] = field(default_factory=dict)
    universe_index: dict[str, Any] = field(default_factory=dict)


def _load_decisions(
    store: TransactionalStore, track: Track, cutoff: datetime, warnings: list[str]
) -> dict[str, list[dict[str, Any]]]:
    """Stage A decisions known at ``cutoff``; anything malformed or newer is ignored (never executed)."""

    grouped: dict[str, list[dict[str, Any]]] = {}
    skipped = 0
    for record in store.list(track.decision_type):
        payload = dict(record.payload)
        if payload.get("status") != "available":
            continue
        known_at = bots._parse_timestamp(payload.get("known_at"))
        decided_at = bots._parse_timestamp(payload.get("as_of"))
        if known_at is None or decided_at is None or known_at > cutoff or decided_at > cutoff:
            continue
        targets = payload.get("targets")
        weights = [bots._finite_number(value) for value in targets.values()] if isinstance(targets, Mapping) else []
        if (
            payload.get("schema_version") != "paper_bot_decision.v1"
            or payload.get("execution_allowed") is not False
            or payload.get("authority_stage") != "paper"
            or not isinstance(payload.get("bot_id"), str)
            or not isinstance(payload.get("decision_id"), str)
            or not weights
            or any(value is None or value < 0 for value in weights)
            or not math.isclose(sum(value for value in weights if value is not None), 1.0, abs_tol=1e-9)
            or not isinstance(payload.get("prices_used"), Mapping)
        ):
            skipped += 1
            continue
        payload["_decided_at"] = decided_at
        payload["_known_at"] = known_at
        grouped.setdefault(str(payload["bot_id"]), []).append(payload)
    if skipped:
        warnings.append(f"Ignored {skipped} malformed stage A decision records.")
    for items in grouped.values():
        items.sort(key=lambda item: (item["_decided_at"], item["decision_id"]))
    return grouped


def _priced_instruments(track: Track, decisions: Mapping[str, list[dict[str, Any]]]) -> set[str]:
    """The instruments a run prices: every decision target and every instrument of each bot ledger's fills (which
    include the held positions); the benchmark is read with the book."""

    ids: set[str] = set()
    for bot_id, items in decisions.items():
        ids.update(key for item in items for key in item["targets"] if key != "cash_weight")
        ledger = PaperLedger(track.ledger_root, account_id=account_id_for(bot_id))
        if ledger.path.is_file():
            ids.update(str(event["payload"]["instrument_id"]) for event in ledger._read_events()
                       if event["event_type"] == "fill_recorded")
    return ids


def account_id_for(bot_id: str) -> str:
    family, _, digest = str(bot_id).rpartition("-")
    return f"{family}-{digest[:20]}"


def shadow_id_for(bot_id: str) -> str:
    return f"{account_id_for(bot_id)}-vwce"


def _record_id(*parts: str) -> str:
    return bots._sha256_json({"parts": list(parts)})


def _fill_datetime(config: Mapping[str, Any], session: date) -> datetime:
    return datetime.combine(session, config["_fill_time"], tzinfo=timezone.utc)


def _floor_lot(quantity: Decimal, lot: Decimal) -> Decimal:
    return (quantity / lot).to_integral_value(rounding=ROUND_FLOOR) * lot


def _eur_per_unit(context: _Context, currency: str, when: datetime, price_day: date | None = None) -> float | None:
    """EUR per unit of ``currency`` known at ``when`` through the canonical FX path; ``None`` when no rate is available.

    With ``price_day`` the rate is the one dated at or before that day (end of the day) and still known at ``when``:
    a delisting liquidation prices at an old close, so it converts at the rate of that day, not of the discovery.
    """

    code = currency.upper()
    if code == "EUR":
        return 1.0
    key = (code, when.isoformat(), None if price_day is None else price_day.isoformat())
    if key not in context.fx_cache:
        rate = None
        decision_time = when if price_day is None else datetime.combine(price_day, time.max, tzinfo=timezone.utc)
        try:
            if "frame" not in context.fx_cache:
                context.fx_cache["frame"] = load_fx_rates(context.root / "data" / "clean" / "fx.parquet")
            cross = fx_cross_rate(build_fx_rate_snapshot(context.fx_cache["frame"], decision_time=decision_time, known_at=when, currency=code), code, "EUR")
            if cross is not None and math.isfinite(cross.rate) and cross.rate > 0:
                rate = float(cross.rate)
        except (OSError, ValueError, KeyError):
            rate = None
        context.fx_cache[key] = rate
    return context.fx_cache[key]


def _quote_currency(context: _Context, decision: Mapping[str, Any], instrument_id: str, price_date: str | None) -> str | None:
    """The currency the decision captured for the instrument, else its sizing bar's; never assumed."""

    captured = decision["prices_used"].get(instrument_id)
    text = bots._real_text(captured.get("currency")) if isinstance(captured, Mapping) else None
    if text is None and price_date is not None:
        bar = context.book.bar(instrument_id, date.fromisoformat(price_date))
        text = bots._real_text(bar.get("currency")) if bar else None
    return None if text is None else text.upper()


def _execute_bot(context: _Context, bot_id: str, decisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ledger = PaperLedger(context.track.ledger_root, account_id=account_id_for(bot_id))
    written: list[dict[str, Any]] = []
    for decision_index, decision in enumerate(decisions):
        existing = context.store.get(context.track.plan_type, str(decision["decision_id"]))
        if existing is not None and existing.payload.get("terminal") is True:
            continue
        written.extend(_liquidate_delistings(context, ledger, decision, decision["_known_at"]))
        decision_date = decision["_decided_at"].date()
        usable = [day for day in context.book.sessions_after(decision_date) if day < context.cutoff.date()]
        entry = context.book.first_session_on_or_after(decision_date)
        if not usable or entry is None:
            outage = (context.cutoff.date() - decision_date).days > int(context.config["missed_fill_grace_calendar_days"])
            if outage and decision.get("strategy") != "benchmark":
                written.extend(_miss_unplanned(context, ledger, decision, "provider_outage_no_session_data_after_grace"))
            break
        _fund(context, ledger, decision, entry, initial=decision is decisions[0])
        if decision.get("strategy") == "benchmark":
            continue  # B0 trades through its cash-flow-matched shadow account
        _sync_corporate_actions(context, ledger, decision["_known_at"])
        plan = _plan(context, ledger, decision, decision_date)
        following = decisions[decision_index + 1:decision_index + 2]
        # Stage A targets are complete portfolios: omission of an instrument means a zero target.
        superseded_at = max(following[0]["_decided_at"], following[0]["_known_at"]) if following else None
        written.extend(_run_intents(context, ledger, decision, plan, usable, superseded_at=superseded_at))
    if decisions:
        through = datetime.combine(context.cutoff.date(), time.min, tzinfo=timezone.utc) - timedelta(microseconds=1)
        written.extend(_liquidate_delistings(context, ledger, decisions[-1], through))
        _sync_corporate_actions(context, ledger, context.cutoff)
    return written


def _sync_corporate_actions(context: _Context, ledger: PaperLedger, through: datetime) -> None:
    """Record actions once, at ex-date midnight, entitled to prior-close inventory.

    A bar's available_at gates knowledge independently of its effective date. No
    tax/withholding policy exists in PaperLedger: distributions are gross cash.
    Sold instruments remain in scope, including actions reported after the sale.
    """
    events = ledger._read_events()
    first_fills: dict[str, date] = {}
    for event in events:
        if event["event_type"] == "fill_recorded":
            instrument = str(event["payload"]["instrument_id"])
            day = datetime.fromisoformat(event["occurred_at"]).date()
            first_fills[instrument] = min(first_fills.get(instrument, day), day)
    actions = []
    for instrument, first_day in first_fills.items():
        if not context.book.action_bars(instrument):
            raise PaperLedgerError(f"corporate_actions_unaccounted: {instrument}: action history missing")
        for bar in context.book.action_bars(instrument):
            day = bar["date"].date()
            if not first_day <= day < min(through.date() + timedelta(days=1), context.cutoff.date()):
                continue
            context.book.require_actions(bar, instrument)
            available = context.book.action_available_at(bar)
            if available is None:
                raise PaperLedgerError(f"corporate_actions_unaccounted: {instrument}: action availability missing")
            ratio = float(bar["stock_splits"]) or 1.0
            dividend = float(bar["dividends"])
            if available > min(through, context.cutoff):
                if through >= context.cutoff:
                    raise PaperLedgerError(f"corporate_actions_unaccounted: {instrument}: action evidence not yet available")
                continue
            if ratio != 1 or dividend:
                actions.append((day, instrument, bar, available, ratio))
    for day, instrument, bar, available, ratio in sorted(actions, key=lambda item: (item[0], item[1])):
        if ratio != 1:
            # Old replay ledgers may already have bought split-adjusted units.
            # Never multiply those units again. Forward fills made before a new
            # split instead match the restored nominal opening quote.
            state = ledger._replay(events)
            policy = state.get("cost_policy")
            adverse = float(policy["adverse_bps"]) / 10000 if policy else 0.0
            for event in events:
                fill = event["payload"]
                fill_day = datetime.fromisoformat(event["occurred_at"]).date()
                if (event["event_type"] != "fill_recorded" or fill["instrument_id"] != instrument
                        or fill["side"] != "buy" or fill_day >= day or fill.get("price_source") == SESSION_OPEN_OBSERVATION):
                    continue  # an observed open is a nominal quote of its session: no legacy unit basis to verify
                nominal_fill = context.book.ledger_bar(instrument, fill_day)
                reference = float(fill["price"]) / (1 + adverse)
                if nominal_fill is None or not math.isclose(reference, float(nominal_fill["open"]), rel_tol=1e-8):
                    raise PaperLedgerError(f"corporate_actions_unaccounted: {instrument}: legacy fill price basis unverified")
        nominal = context.book.ledger_bar(instrument, day)
        # Provider distributions on a split day are per post-split unit, whereas
        # the ledger credits the prior-close quantity before multiplying units.
        dividend = float(nominal["dividends"]) * ratio
        when = datetime.combine(day, time.min, tzinfo=timezone.utc)
        currency = bots._real_text(bar.get("currency"))
        # Freeze conversion at the effective boundary, using the last evidenced
        # rate then available, so a later provider refresh cannot change the cash.
        fx_time = when
        fx = 1.0 if not dividend else None if currency is None else _eur_per_unit(context, currency, fx_time)
        if fx is None:
            raise PaperLedgerError(f"corporate_actions_unaccounted: {instrument}: dividend FX unavailable")
        terms = {"instrument": instrument, "ex_date": day.isoformat(), "split_ratio": ratio,
                 "gross_dividend": dividend, "fx_rate": fx,
                 "price_basis": LEDGER_PRICE_BASIS}
        ledger.apply_corporate_action(
            instrument, action_id="botaction_" + _record_id(instrument, day.isoformat())[:24],
            split_ratio=ratio, cash_dividend_per_unit=dividend, fx_rate=fx,
            source_authority="paper_bot_provider_actions_gross", source_checksum=bots._sha256_json(terms),
            occurred_at=when, available_at=available,
        )


def _liquidate_delistings(context: _Context, ledger: PaperLedger, decision: Mapping[str, Any], through: datetime) -> list[dict[str, Any]]:
    """Sell closures chronologically through the ordinary guarded paper order path."""
    if context.track.name != "replay" or not hasattr(context.book, "delistings"):
        return []
    written = []
    for when, instrument, delisting_day in context.book.delistings(through):
        if when < decision["_decided_at"] and not ledger.external_flows():
            continue
        _sync_corporate_actions(context, ledger, when)
        event_id = _record_id(ledger.account_id, instrument, delisting_day.isoformat(), when.isoformat(), "delisting")
        if context.store.get(context.track.record_type, event_id) is not None:
            continue
        bar = context.book.liquidation_bar(instrument, delisting_day)
        close = None if bar is None else bots._finite_number(bar.get("close"))
        # The closure is its own decision, with a fresh expiry and actual knowledge
        # time. It does not borrow an expired monthly proposal or future cash.
        closure = {**decision, "decision_id": event_id, "_decided_at": when, "_known_at": when}
        index = 0
        while True:
            held = next((Decimal(str(p.quantity)) for p in ledger.snapshot().positions if p.instrument_id == instrument), Decimal(0))
            intent_id = _record_id(event_id, str(index))
            fills = _intent_records(context, intent_id)
            if fills and fills[0]["status"] == "filled":
                index += 1
                continue
            fill_id = "botfill_" + _record_id(intent_id, when.date().isoformat())[:20]
            recovered = next((row for row in ledger.trade_rows() if row["paper_trade_id"] == fill_id), None)
            if held <= 0 and recovered is None:
                marker = _record(context, closure, {
                    "intent_id": event_id, "instrument_id": instrument, "side": "sell", "planned_quantity": "0",
                    "target_weight": "0", "reason": "delisting liquidation complete",
                }, when.date(), "completed", "delisting_liquidation_complete")
                marker["record_id"] = event_id
                _store_record(context, marker)
                written.append(marker)
                break
            intent = {
                "intent_id": intent_id, "instrument_id": instrument, "side": "sell",
                "planned_quantity": str(held if recovered is None else recovered["quantity"]), "target_weight": "0",
                "sizing_price": None if close is None or close <= 0 else str(close),
                "sizing_price_date": None if bar is None else bar["date"].date().isoformat(),
                "currency": None if bar is None else bar.get("currency"), "reason": "delisting liquidation",
                "unavailable_reason": "delisting_last_price_unavailable", "delisting_day": delisting_day,
                "liquidation_at": when,
            }
            record = fills[0] if fills else _attempt(context, ledger, closure, intent, when.date(), final_session=True, awaits_settlement=False)
            record.update(delisting_date=delisting_day.isoformat(), price_as_of_date=intent["sizing_price_date"], liquidation_at=when.isoformat())
            if not fills:
                _store_record(context, record)
                written.append(record)
            if record["status"] != "filled":
                context.warnings.append(f"Delisting liquidation failed for {instrument} on {delisting_day}: {record['reason']}; position retained.")
                break
            index += 1  # owner order-value limits may require multiple guarded sales
    return written


def _fund(context: _Context, ledger: PaperLedger, decision: Mapping[str, Any], entry: date, *, initial: bool) -> None:
    amount = float(decision["initial_virtual_cash_eur"] if initial else decision["monthly_contribution_eur"])
    # Funding becomes available with the decision, never at an earlier midnight.
    flow_at = max(decision["_decided_at"], decision["_known_at"])
    ledger.open_account(initial_cash=0, cost_policy=context.policy, occurred_at=flow_at)
    if amount <= 0:
        return
    flow_id = f"{ledger.account_id}:{'initial' if initial else decision['decision_month']}"
    ledger.record_external_flow(
        flow_id=flow_id, kind="contribution", amount=Decimal(str(amount)), flow_at=flow_at,
        source_authority="paper_bots_config", source_checksum=context.config_hash,
    )


def _sizing_price(context: _Context, decision: Mapping[str, Any], instrument_id: str, decision_date: date) -> tuple[Decimal, str] | None:
    """Last close known at the decision's ``known_at``: the captured price or a bar dated strictly before the decision day.

    The decision day's own close is not known when the decision is made, so the fallback never uses it.
    """

    captured = decision["prices_used"].get(instrument_id)
    if isinstance(captured, Mapping):
        price = bots._finite_number(captured.get("price"))
        day_text = bots._date_text(captured.get("price_as_of"))
        if price is None or price <= 0 or day_text is None:
            return None
        day = date.fromisoformat(day_text)
        if not 0 <= (decision_date - day).days <= int(context.config["sizing_price_max_age_days"]):
            return None
        scale = context.book.split_scale(instrument_id, day)
        if scale != 1:
            nominal = context.book.ledger_bar(instrument_id, day)
            if nominal is None:
                return None
            # A forward decision captured before a fresh split already has nominal
            # units; a backfill built from this snapshot has adjusted units.
            nominal_close = float(nominal["close"])
            if math.isclose(price, nominal_close / float(scale), rel_tol=1e-8):
                price *= float(scale)
            elif not math.isclose(price, nominal_close, rel_tol=1e-8):
                return None
        unit_scale = context.book.split_ratio_between(instrument_id, day, decision_date, known_by=decision.get("_known_at"))
        return Decimal(str(price)) / unit_scale, day_text
    default_cutoff = datetime.combine(decision_date, time.max, tzinfo=timezone.utc)
    known_by = min(decision.get("_known_at", default_cutoff), decision.get("_decided_at", default_cutoff))
    bar = context.book.last_bar(instrument_id, decision_date - timedelta(days=1), known_by=known_by)
    if bar is None:
        return None
    day = bar["date"].date()
    if (decision_date - day).days > int(context.config["sizing_price_max_age_days"]):
        return None
    close = bots._finite_number(bar.get("close"))
    if close is not None:
        close *= float(context.book.split_scale(instrument_id, day))
        close /= float(context.book.split_ratio_between(instrument_id, day, decision_date, known_by=known_by))
    return (Decimal(str(close)), day.isoformat()) if close and close > 0 else None


def _plan(context: _Context, ledger: PaperLedger, decision: Mapping[str, Any], decision_date: date) -> dict[str, Any]:
    plan_id = str(decision["decision_id"])
    existing = context.store.get(context.track.plan_type, plan_id)
    if existing is not None:
        return dict(existing.payload)
    policy = context.policy
    adverse = policy.adverse_bps / Decimal(10000)
    snapshot = ledger.snapshot()
    held = {item.instrument_id: Decimal(str(item.quantity)) for item in snapshot.positions if item.quantity > 0}
    cash = ledger.cash_balance(account_id=ledger.account_id, currency="EUR", as_of=context.cutoff)
    targets = {key: Decimal(str(value)) for key, value in decision["targets"].items() if key != "cash_weight"}
    prices: dict[str, tuple[Decimal, str] | None] = {
        instrument: _sizing_price(context, decision, instrument, decision_date) for instrument in {*held, *targets}
    }
    unusable: dict[str, str] = {}  # priced instruments whose currency or EUR rate is unknown: never sized on a guess
    quoted: dict[str, tuple[str, float]] = {}
    for instrument, entry in prices.items():
        if entry is None:
            continue
        currency = _quote_currency(context, decision, instrument, entry[1])
        rate = None if currency is None else _eur_per_unit(context, currency, decision["_known_at"])
        if currency is None or rate is None:
            unusable[instrument] = "currency_unavailable" if currency is None else "fx_unavailable"
        else:
            quoted[instrument] = (currency, rate)
    unpriced_held = sorted(instrument for instrument in held if prices[instrument] is None or instrument in unusable)
    reasons = {item["instrument_id"]: item["reason"] for item in decision.get("skipped_instruments", [])}
    plan: dict[str, Any] = {
        "schema_version": "paper_bot_execution_plan.v1", "plan_id": plan_id, "bot_id": decision["bot_id"],
        "decision_id": plan_id, "snapshot_hash": decision.get("snapshot_hash"), "decision_known_at": decision["known_at"],
        "decision_date": decision_date.isoformat(), "exec_config_hash": context.exec_hash,
        "cost": dict(context.policy_evidence), "cash_before": str(cash), "held_before": {k: str(v) for k, v in held.items()},
        "status": "planned", "intents": [], "within_tolerance": [], "execution_allowed": False,
    }
    if unpriced_held:
        plan["status"] = "unavailable"
        plan["reason"] = "No decision-time price for held instruments: " + ", ".join(unpriced_held)
        context.store.put_many([(context.track.plan_type, plan_id, plan)], immutable=True)
        return plan
    eur_prices = {
        instrument: entry[0] if quoted[instrument][0] == "EUR" else entry[0] * Decimal(str(quoted[instrument][1]))
        for instrument, entry in prices.items() if entry is not None and instrument in quoted
    }
    value = cash + sum((held[i] * eur_prices[i] for i in held), Decimal("0"))
    threshold = max(Decimal(str(context.config["min_trade_value_eur"])), Decimal(str(context.config["rebalance_tolerance_weight"])) * value)
    lot = policy.lot_size
    limits = context.config["position_limits"]
    info = {instrument: _classify(context, decision, instrument) for instrument in sorted({*held, *targets})}
    plan["classification"] = {instrument: dict(item) for instrument, item in info.items()}
    plan["position_limits"] = dict(limits)
    buys: list[dict[str, Any]] = []
    sells: list[dict[str, Any]] = []
    rows: dict[str, dict[str, Any]] = {}
    for instrument in sorted({*held, *targets}):
        weight = targets.get(instrument, Decimal("0"))
        price_entry = prices[instrument]
        have = held.get(instrument, Decimal("0"))
        if price_entry is None:
            buys.append(_intent(decision, instrument, "buy", Decimal("0"), weight, None, None, "no_decision_time_price"))
            continue
        if instrument in unusable:
            buys.append(_intent(decision, instrument, "buy", Decimal("0"), weight, None, None, unusable[instrument]))
            continue
        price = eur_prices[instrument]
        currency, rate = quoted[instrument]
        cost_price = price * (1 + adverse)
        raw_quantity = _floor_lot(weight * value / cost_price, lot) if weight > 0 else Decimal("0")
        target_quantity, cap_weight, cap_note = _apply_position_cap(info[instrument], limits, raw_quantity, have, price, cost_price, value, lot)
        rows[instrument] = {
            "weight": weight, "price_entry": price_entry, "have": have, "price": price, "currency": currency, "rate": rate,
            "target": target_quantity, "ordered": target_quantity, "cap_weight": cap_weight, "notes": [cap_note] if cap_note else [],
            "refusal": None,
        }
    _apply_group_caps(rows, info, targets, limits, value, lot)
    for instrument in sorted(rows):
        row = rows[instrument]
        weight, price, have, price_entry = row["weight"], row["price"], row["have"], row["price_entry"]
        currency, rate = row["currency"], row["rate"]
        delta = row["target"] - have
        if row["refusal"] is not None and (row["ordered"] - have) * price >= threshold:
            buys.append(_intent(decision, instrument, "buy", Decimal("0"), weight, None, None, row["refusal"]))
            continue
        if delta == 0:
            continue
        exits = instrument not in targets
        if abs(delta) * price < threshold and not (exits and delta < 0):
            plan["within_tolerance"].append({"instrument_id": instrument, "delta_quantity": str(delta), "reason": "within_rebalance_tolerance"})
            continue
        suffix = "".join(f"; {note}" for note in row["notes"])
        max_after = None if row["cap_weight"] is None else row["cap_weight"] * value
        if delta > 0:
            reason = (
                f"enter target weight {float(weight):.1%}" if have == 0 else f"increase to target weight {float(weight):.1%}"
            ) + suffix + f" ({decision['bot_family']}, decision {str(decision['snapshot_hash'])[:8]})"
            buys.append(_intent(decision, instrument, "buy", delta, weight, price_entry, currency, reason, rate, max_after_value=max_after))
        else:
            skipped_reason = reasons.get(instrument)
            reason = (
                f"exit: not in the target set ({skipped_reason})" if exits and skipped_reason
                else "exit: not in the target set" if exits
                else f"trim to target weight {float(weight):.1%}"
            ) + suffix + f" ({decision['bot_family']}, decision {str(decision['snapshot_hash'])[:8]})"
            sells.append(_intent(decision, instrument, "sell", -delta, weight, price_entry, currency, reason, rate))
    buys.sort(key=lambda item: (-float(item["target_weight"]), item["instrument_id"]))
    plan["intents"] = [*sells, *buys]
    plan["portfolio_value_before"] = str(value)
    context.store.put_many([(context.track.plan_type, plan_id, plan)], immutable=True)
    return plan


def _ceil_lot(quantity: Decimal, lot: Decimal) -> Decimal:
    return (quantity / lot).to_integral_value(rounding=ROUND_CEILING) * lot


def _clean_label(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return None if text.casefold() in {"", "none", "null", "nan", "unavailable", "unknown"} else text


def _classify(context: _Context, decision: Mapping[str, Any], instrument_id: str) -> dict[str, Any]:
    """Concentration class of an instrument from the existing universe fields (instrument_type, sector, region).

    ``broad_etf`` is an ETF whose universe sector is ``Broad``; any other ETF with a universe sector is ``narrow_etf``;
    ``stock`` is a single-issuer instrument (universe type, or the wrapper type the decision froze from the score row).
    Everything else, including an ETF the universe does not describe, is ``unknown`` and takes the narrow-ETF cap.
    """

    if not context.universe_index:
        context.universe_index = {str(key).upper(): item for key, item in context.app_config.universe.by_id().items()}
    entry = context.universe_index.get(str(instrument_id).upper())
    frozen = decision.get("instrument_asset_types")
    frozen_type = frozen.get(instrument_id) if isinstance(frozen, Mapping) else None
    types = {
        text.casefold() for text in (_clean_label(getattr(entry, "instrument_type", None)), _clean_label(frozen_type)) if text
    }
    sector = _clean_label(getattr(entry, "sector", None))
    region = _clean_label(getattr(entry, "region", None))
    if types & _STOCK_LIKE_TYPES:
        kind = "stock"
    elif "etf" in types and sector is not None and sector.casefold() == "broad":
        kind = "broad_etf"
    elif "etf" in types and entry is not None and sector is not None:
        kind = "narrow_etf"
    else:
        kind = "unknown"
    return {
        "kind": kind,
        "sector": sector if kind != "broad_etf" and sector is not None and sector.casefold() not in _NON_SECTOR_LABELS else None,
        "country": region if region is not None and region.casefold() not in _MULTI_COUNTRY_REGIONS else None,
        "basis": "universe" if entry is not None else "decision_asset_type" if frozen_type else "unclassified",
    }


def _apply_position_cap(
    info: Mapping[str, Any], limits: Mapping[str, float], raw_quantity: Decimal, have: Decimal, price: Decimal,
    cost_price: Decimal, value: Decimal, lot: Decimal,
) -> tuple[Decimal, Decimal | None, str | None]:
    """The per-instrument percent-of-NAV rule: (target quantity, cap weight a buy is held to, a note).

    Broad diversified ETF: no cap. Narrow/sector ETF and unknown class: at most the narrow cap. Stock: a buy is reduced to
    the entry cap; a position grown above the trim trigger is sold back to the trim-to weight; between the two it is held.
    """

    def quantity_at(weight: Decimal) -> Decimal:
        return _floor_lot(weight * value / cost_price, lot)

    kind = str(info["kind"])
    if kind == "broad_etf":
        return raw_quantity, None, None
    if kind == "stock":
        entry_weight = Decimal(str(limits["stock_entry_max_weight"]))
        trigger_weight = Decimal(str(limits["stock_trim_trigger_weight"]))
        trim_weight = Decimal(str(limits["stock_trim_to_weight"]))
        if have > 0 and have * price > trigger_weight * value:
            target = min(raw_quantity, quantity_at(trim_weight))
            return target, entry_weight, f"trim to {float(trim_weight):.0%} of the portfolio (position above the {float(trigger_weight):.0%} trim trigger)"
        entry_quantity = quantity_at(entry_weight)
        if raw_quantity <= entry_quantity:
            return raw_quantity, entry_weight, None
        return max(entry_quantity, have), entry_weight, f"capped at the {float(entry_weight):.0%} single-stock entry limit"
    cap_weight = Decimal(str(limits["narrow_etf_max_weight" if kind == "narrow_etf" else "unknown_class_max_weight"]))
    cap_quantity = quantity_at(cap_weight)
    if raw_quantity > cap_quantity:
        label = "narrow or sector ETF" if kind == "narrow_etf" else "unclassified instrument"
        return cap_quantity, cap_weight, f"capped at the {float(cap_weight):.0%} {label} limit"
    return raw_quantity, cap_weight, None


def _apply_group_caps(
    rows: dict[str, dict[str, Any]], info: Mapping[str, Mapping[str, Any]], targets: Mapping[str, Decimal],
    limits: Mapping[str, float], value: Decimal, lot: Decimal,
) -> None:
    """Hold every sector and every country to its percent-of-NAV cap by cutting buys, lowest target weight first.

    A buy cut to nothing is marked refused with a named reason. Positions already held are never sold for a group cap.
    """

    for dimension in ("sector", "country"):
        cap_weight = Decimal(str(limits[f"{dimension}_max_weight"]))
        members: dict[str, list[str]] = {}
        labels: dict[str, str] = {}
        for instrument in rows:
            label = info[instrument].get(dimension)
            if label:
                members.setdefault(label.casefold(), []).append(instrument)
                labels.setdefault(label.casefold(), label)
        for key, names in sorted(members.items()):
            excess = sum((rows[name]["target"] * rows[name]["price"] for name in names), Decimal("0")) - cap_weight * value
            buyers = sorted((name for name in names if rows[name]["target"] > rows[name]["have"]), key=lambda name: (-rows[name]["weight"], name), reverse=True)
            for name in buyers:
                if excess <= 0:
                    break
                row = rows[name]
                cut = min(row["target"] - row["have"], _ceil_lot(excess / row["price"], lot))
                row["target"] -= cut
                excess -= cut * row["price"]
                row["notes"].append(f"reduced to the {float(cap_weight):.0%} {dimension} limit ({labels[key]})")
                if row["target"] <= row["have"]:
                    row["refusal"] = f"{dimension}_cap_reached: {labels[key]} would exceed {float(cap_weight):.0%} of the portfolio value"


def _cap_room(max_after_value: Decimal, unit: Decimal, held: Decimal, lot: Decimal) -> Decimal:
    """Whole lots a buy may still add before the position passes its percent-of-NAV value limit."""

    return _floor_lot(max_after_value / unit, lot) - held


def _intent(
    decision: Mapping[str, Any], instrument: str, side: str, quantity: Decimal, weight: Decimal,
    price: tuple[Decimal, str] | None, currency: str | None, reason: str, fx_rate: float | None = None,
    *, max_after_value: Decimal | None = None,
) -> dict[str, Any]:
    return {
        "intent_id": _record_id(str(decision["decision_id"]), instrument, side),
        "instrument_id": instrument, "side": side, "planned_quantity": str(quantity), "target_weight": str(weight),
        "quantity_basis_date": decision["_decided_at"].date().isoformat(),
        "sizing_price": None if price is None else str(price[0]), "sizing_price_date": None if price is None else price[1],
        "currency": currency, "sizing_fx_rate": fx_rate, "reason": reason,
        "unavailable_reason": reason if price is None else None,
        "max_after_position_value_eur": None if max_after_value is None else str(max_after_value),
    }


def _intent_records(context: _Context, intent_id: str) -> list[dict[str, Any]]:
    if not context.by_intent:
        for item in context.store.list(context.track.record_type):
            context.by_intent.setdefault(str(item.payload.get("intent_id")), []).append(dict(item.payload))
        context.by_intent.setdefault("", [])  # marks the index as loaded
    return context.by_intent.get(intent_id, [])


def _store_record(context: _Context, record: dict[str, Any]) -> None:
    _intent_records(context, str(record["intent_id"]))
    context.store.put_many([(context.track.record_type, record["record_id"], record)], immutable=True)
    context.by_intent.setdefault(str(record["intent_id"]), []).append(record)


def _run_intents(
    context: _Context, ledger: PaperLedger, decision: Mapping[str, Any], plan: Mapping[str, Any], usable: list[date],
    *, superseded_at: datetime | None = None,
) -> list[dict[str, Any]]:
    if plan.get("status") != "planned":
        return _miss_unplanned(context, ledger, decision, str(plan.get("reason") or "plan_unavailable"))
    retries = int(context.config["max_buy_retry_sessions"])
    split_sessions = int(context.config["max_order_split_sessions"])
    state: dict[str, dict[str, Any]] = {}
    for intent in plan["intents"]:
        history = _intent_records(context, intent["intent_id"])
        terminal = any(item.get("session") is None and item.get("status") == "missed" for item in history)
        state[intent["intent_id"]] = {"intent": intent, "final": terminal, "split": False, "history": history}
    written: list[dict[str, Any]] = []

    def save(record: dict[str, Any], entry: dict[str, Any]) -> None:
        if any(item["record_id"] == record["record_id"] for item in entry["history"]):
            return
        _store_record(context, record)
        written.append(record)

    for index, session in enumerate(usable[: max(retries + 1, split_sessions)]):
        action_cutoff = _fill_datetime(context.config, session)
        _sync_corporate_actions(context, ledger, min(action_cutoff, superseded_at) if superseded_at else action_cutoff)
        # Closures after the next decision belong to its plan; the loop still records the superseded buys as missed.
        if superseded_at is None or _fill_datetime(context.config, session) < superseded_at:
            written.extend(_liquidate_delistings(context, ledger, decision, _fill_datetime(context.config, session)))
        for entry in state.values():
            intent = entry["intent"]
            if entry["final"]:
                continue
            if intent["side"] == "sell" and index > 0 and not entry["split"]:
                continue
            if not entry["split"] and index > retries:
                continue
            history = [item for item in entry["history"] if item["session"] == session.isoformat()]
            record = next((item for item in history if item["status"] == "filled"), None)
            if record is None:
                record = next(iter(history), None)
            if record is None:
                if (intent["side"] == "buy" or entry["split"]) and superseded_at is not None and _fill_datetime(context.config, session) >= superseded_at:
                    record = _record(context, decision, intent, session, "missed", "superseded_by_new_decision")
                else:
                    record = _attempt(
                        context, ledger, decision, intent, session,
                        final_session=index >= (split_sessions - 1 if entry["split"] else min(retries, split_sessions - 1)),
                        awaits_settlement=_awaits_settlement(ledger, _fill_datetime(context.config, session)),
                    )
                save(record, entry)
            remainder = Decimal(str(record.get("remaining_quantity", "0")))
            if record["status"] == "filled" and remainder > 0:
                entry["split"] = True
                entry["intent"] = {**intent, "planned_quantity": str(remainder), "parent_intent_id": intent["intent_id"],
                                   "quantity_basis_date": session.isoformat()}
                if index + 1 >= split_sessions:
                    save(_record(context, decision, entry["intent"], session, "missed", "max_order_split_sessions_exhausted"), entry)
                    entry["final"] = True
            elif record["status"] == "deferred":
                continue
            else:
                entry["final"] = True
    return written


def _awaits_settlement(ledger: PaperLedger, when: datetime) -> bool:
    """Wait only for proceeds of actual sales that have not reached settlement."""
    state = ledger._replay(ledger._events_through(when))
    sales = [fill for fill in state["fills"] if fill["side"] == "sell"
             and Decimal(str(fill["quantity"])) * Decimal(str(fill["price"])) * Decimal(str(fill["fx_rate"]))
             > Decimal(str(fill["fee"]))]
    if not sales:
        return False
    lifecycle = ledger._order_lifecycle()
    return any((settlement := lifecycle.get_intent(fill["order_id"]).settlement_date) is None
               or settlement > when.date() for fill in sales)


def _miss_unplanned(context: _Context, ledger: PaperLedger, decision: Mapping[str, Any], reason: str) -> list[dict[str, Any]]:
    """Log every target of a decision as missed when it cannot even be planned (outage, no sizing price)."""

    plan_id = str(decision["decision_id"])
    if context.store.get(context.track.plan_type, plan_id) is None:
        context.store.put_many([(context.track.plan_type, plan_id, {
            "schema_version": "paper_bot_execution_plan.v1", "plan_id": plan_id, "bot_id": decision["bot_id"],
            "decision_id": plan_id, "status": "unavailable", "terminal": True, "reason": reason,
            "intents": [], "execution_allowed": False,
        })], immutable=True)
    written = []
    for instrument, weight in sorted(decision["targets"].items()):
        if instrument == "cash_weight":
            continue
        intent_id = _record_id(str(decision["decision_id"]), instrument, "buy")
        if _intent_records(context, intent_id):
            continue
        intent = {"intent_id": intent_id, "instrument_id": instrument, "side": "buy", "planned_quantity": "0",
                  "target_weight": str(weight), "sizing_price": None, "sizing_price_date": None,
                  "currency": _quote_currency(context, decision, instrument, None),
                  "reason": f"target weight {float(weight):.1%} ({decision['bot_family']})"}
        record = _record(context, decision, intent, None, "missed", reason)
        _store_record(context, record)
        written.append(record)
    return written


def _record(
    context: _Context, decision: Mapping[str, Any], intent: Mapping[str, Any], session: date | None, status: str, reason: str | None,
    **fields: Any,
) -> dict[str, Any]:
    record = {
        "schema_version": "paper_bot_execution.v1",
        "record_id": _record_id(str(intent["intent_id"]), session.isoformat() if session else "none", status),
        "intent_id": intent["intent_id"], "track": context.track.name, "label": context.track.label,
        "bot_id": decision["bot_id"], "bot_family": decision["bot_family"], "decision_id": decision["decision_id"],
        "decision_month": decision["decision_month"], "snapshot_hash": decision.get("snapshot_hash"),
        "instrument_id": intent["instrument_id"], "side": intent["side"], "planned_quantity": intent["planned_quantity"],
        "target_weight": intent["target_weight"], "trade_reason": intent["reason"],
        "session": None if session is None else session.isoformat(), "status": status, "reason": reason,
        "quantity": "0", "reference_open": None, "fill_price": None, "fee": "0", "spread_slippage_cost": "0",
        "fill_id": None, "order_id": None, "exec_config_hash": context.exec_hash, "execution_allowed": False,
        "recorded_at": bots._time_text(context.cutoff),
        "ledger_price_basis": LEDGER_PRICE_BASIS,
        "occurred_at": bots._time_text(intent.get("liquidation_at") or _fill_datetime(context.config, session)) if session else bots._time_text(context.cutoff),
    }
    record.update(fields)
    if intent.get("parent_intent_id"):
        record["parent_intent_id"] = intent["parent_intent_id"]
    return record


def _rule_friction_gate(context: _Context, instrument_id: str, order_value_eur: Decimal) -> FrictionGateResult:
    """The friction gate of a frozen-rule order: the modelled cost of this order against the rule's expected benefit.

    The benefit is the explicit ``rule_expected_benefit_bps`` assumption of the execution config; without it the gate
    fails closed (``benefit_unavailable``) and no paper order is placed. The cost is ``costs.py`` at the order's size.
    """

    def unavailable(reason: str) -> FrictionGateResult:
        return FrictionGateResult("unavailable", False, None, None, None, None, None, None, reason)

    benefit = context.config.get("rule_expected_benefit_bps")
    if benefit is None:
        return unavailable("benefit_unavailable: the execution config states no expected benefit for the frozen rule.")
    order_value = float(order_value_eur)
    model = context.config["cost_model"]
    try:
        estimate = estimate_execution_cost(context.app_config, instrument_id, order_value, session=str(model["session"]))
    except Exception as exc:  # fail closed: no cost estimate, no gate
        return unavailable(f"cost_estimate_unavailable: {type(exc).__name__}")
    return evaluate_friction_gate(
        float(benefit), order_value_eur=order_value,
        cost_estimate={"order_value_eur": estimate.order_value_eur, "total_cost_bps": estimate.total_cost_bps, "spread_bps": estimate.spread_bps},
        uncertainty_bps=context.config.get("rule_uncertainty_bps") or 0.0,
    )


def _proposal(
    context: _Context, ledger: PaperLedger, decision: Mapping[str, Any], intent: Mapping[str, Any],
    held: Decimal, quantity: Decimal, session: date, *, friction: FrictionGateResult, bar: Mapping[str, Any], unit_price: Decimal,
    max_after_value: Decimal | None = None,
) -> dict[str, object]:
    config = context.config
    decided_at: datetime = decision["_decided_at"]
    sign = 1 if intent["side"] == "buy" else -1
    note = f"{intent['reason']}; session {session.isoformat()}"
    fill_time = intent.get("liquidation_at") or _fill_datetime(config, session)
    reference_field = "close" if intent.get("delisting_day") else "open"
    volume, opening = bots._finite_number(bar.get("volume")), bots._finite_number(bar.get(reference_field))
    after = held + sign * quantity
    exposure = after * unit_price
    policy = context.policy
    checks: dict[str, tuple[bool, str]] = {
        "optimizer_output": (
            decision.get("status") == "available" and decision.get("execution_allowed") is False and bool(decision.get("decision_id")),
            f"Frozen stage A decision {decision['decision_id'][:12]}.",
        ),
        "portfolio_state": (
            held >= 0 and after >= 0, f"Paper ledger {ledger.account_id} replayed before the order: holds {held}, holds {after} after it.",
        ),
        "data_freshness": (
            bool(decision.get("snapshot_hash")) and decision["_known_at"] <= fill_time and (
                bar["date"].date() < intent["delisting_day"] <= fill_time.date()
                if intent.get("delisting_day") else session > decided_at.date()
            ),
            f"Published snapshot {str(decision.get('snapshot_hash'))[:12]} was known before the fill session {session.isoformat()}.",
        ),
        "model_confidence": (
            decision.get("strategy") == "benchmark" or bool(decision.get("score_lineage_hash")),
            "Deterministic rule pinned to its score lineage; no model forecast is used.",
        ),
        "liquidity": (
            volume is not None and volume > 0 and opening is not None and opening > 0,
            f"Session {session.isoformat()} traded a positive volume with a finite open.",
        ),
        "cost": (
            friction.required_bps is not None and math.isfinite(friction.required_bps) and policy.commission >= 0 and policy.adverse_bps >= 0,
            f"Commission and adverse basis points follow {context.policy_evidence['model_id']} ({policy.digest()[:12]}); "
            f"modelled order cost {friction.required_bps} bps.",
        ),
        "concentration": (
            max_after_value is None or exposure <= max_after_value,
            f"Position after the order is {exposure:.2f} EUR against the percent-of-NAV limit "
            + ("(none: broad diversified ETF or a sale)." if max_after_value is None else f"{max_after_value:.2f} EUR."),
        ),
        "account_authority": (
            EXECUTION_ALLOWED is False and decision.get("authority_stage") == "paper" and bool(config["paper_approvals"]),
            "Local paper simulation under strategy:paper_portfolio; execution_allowed=false.",
        ),
    }
    request = ProposalRequest(
        instrument_id=str(intent["instrument_id"]), current_quantity=float(held), target_quantity=float(held + sign * quantity),
        strategy_id=str(config["strategy_id"]), strategy_stage="paper", model_id=str(config["model_id"]), model_stage="paper",
        account_id=str(config["account_capability"]), account_stage="paper",
        optimiser_output_id=str(decision["decision_id"]), portfolio_revision=f"{ledger.account_id}:{intent['intent_id']}:{session.isoformat()}",
        data_revision=str(decision.get("snapshot_hash")), as_of=fill_time if intent.get("parent_intent_id") else decided_at,
        expires_at=decided_at + timedelta(days=float(config["proposal_validity_days"])),
        authority_policy_checksum=current_authority_policy_checksum(),
        gate_evidence=tuple(GateEvidence(gate, bool(checks[gate][0]), checks[gate][1]) for gate in REQUIRED_GATES),
        rationale=note, approvals=tuple(str(item) for item in config["paper_approvals"]),
        event_calendar_path=context.root / "data" / "clean" / "event_calendar.parquet",
        friction_gate=friction,
    )
    return build_proposal_decision(request).to_payload()


def _attempt(
    context: _Context, ledger: PaperLedger, decision: Mapping[str, Any], intent: Mapping[str, Any], session: date, *,
    final_session: bool, awaits_settlement: bool,
) -> dict[str, Any]:
    """One session's try at one planned order: a fill, a retryable deferral, or a final miss.

    The ledger and the record store are separate systems: the ledger fill is the source of truth, so a fill that
    exists without its record is rebuilt into the record and never ordered again.
    """

    def miss(reason: str) -> dict[str, Any]:
        return _record(context, decision, intent, session, "missed", reason)

    instrument = str(intent["instrument_id"])
    # One fill per intent and session: the ID is deterministic so a rerun after a lost store write finds the fill.
    fill_id = "botfill_" + _record_id(str(intent["intent_id"]), session.isoformat())[:20]
    recorded = next((row for row in ledger.trade_rows() if row["paper_trade_id"] == fill_id), None)
    if recorded is not None:
        return _recovered_fill(context, ledger, decision, intent, session, recorded)
    if intent["sizing_price"] is None:
        return miss(intent.get("unavailable_reason") or "no_decision_time_price")
    currency = bots._real_text(intent.get("currency"))
    if currency is None:
        return miss("currency_unavailable")
    currency = currency.upper()
    fill_time = intent.get("liquidation_at") or _fill_datetime(context.config, session)
    if intent.get("parent_intent_id") and fill_time >= decision["_decided_at"] + timedelta(days=float(context.config["proposal_validity_days"])):
        return miss("proposal_expired: split child is outside the original decision validity")
    price_day = date.fromisoformat(intent["sizing_price_date"]) if intent.get("delisting_day") and intent.get("sizing_price_date") else None
    fx = _eur_per_unit(context, currency, fill_time, price_day)  # K15: a delisting sale converts at the rate of its price day
    if fx is None:
        return miss(f"fx_unavailable: no {currency}/EUR rate known at {fill_time.isoformat()}")
    ledger_fx = None if currency == "EUR" else fx  # EUR keeps the ledger's implicit unit rate
    to_eur = Decimal(1) if currency == "EUR" else Decimal(str(fx))
    observed = getattr(context.book, "observations", None) is not None
    if observed:
        # SDD C7: the one canonical open of a forward fill is the latest observation known at the fill time.
        bar = context.book.observed_open(instrument, session, known_by=fill_time)
        if bar is None:
            return miss("price_not_known_at_fill_time")
        try:
            context.book.require_actions(bar, instrument)
        except PaperLedgerError as exc:
            context.warnings.append(str(exc))
            return miss(str(exc))
        if bots._finite_number(bar.get("stock_splits")):
            return miss("split_on_fill_session")
    else:
        bar = (context.book.liquidation_bar(instrument, intent["delisting_day"])
               if intent.get("delisting_day") else context.book.bar(instrument, session))
        if bar is None:
            return miss(f"no_session_data: provider outage, halt or missing bar on {session.isoformat()}")
        try:
            context.book.require_actions(bar, instrument)
            nominal = context.book.ledger_bar(instrument, bar["date"].date())
            if nominal is None:
                return miss("corporate_actions_unaccounted: nominal price unavailable")
            bar = nominal
        except PaperLedgerError as exc:
            context.warnings.append(str(exc))
            return miss(str(exc))
        if "known_at" in bar:
            bar_known = bots._parse_timestamp(bar.get("known_at"))
            if bar_known is None or bar_known > fill_time:
                return miss("price_not_known_at_fill_time")
    volume = bots._finite_number(bar.get("volume"))
    if volume is None or volume <= 0:
        return miss(f"zero_volume_session on {session.isoformat()}")
    opening = bots._finite_number(bar.get("close" if intent.get("delisting_day") else "open"))
    if opening is None or opening <= 0:
        return miss(f"invalid_open_price on {session.isoformat()}")
    bar_currency = bots._real_text(bar.get("currency"))
    if bar_currency is not None and bar_currency.upper() != currency:
        return miss(f"currency_mismatch: the session bar is quoted in {bar_currency}, the order in {currency}")

    basis_day = date.fromisoformat(intent.get("quantity_basis_date", session.isoformat()))
    try:
        quantity_scale = context.book.split_ratio_between(instrument, basis_day, session, known_by=fill_time)
    except _SplitNotKnown:
        return miss("split_on_fill_session")
    if quantity_scale != 1:
        intent = {**intent, "planned_quantity": str(Decimal(str(intent["planned_quantity"])) * quantity_scale)}

    policy = context.policy
    adverse = policy.adverse_bps / Decimal(10000)
    reference = Decimal(str(opening))
    side = str(intent["side"])
    price = reference * (1 + adverse if side == "buy" else 1 - adverse)
    held = next((Decimal(str(item.quantity)) for item in ledger.snapshot().positions if item.instrument_id == instrument), Decimal("0"))
    quantity = Decimal(str(intent["planned_quantity"]))
    if side == "sell":
        quantity = min(quantity, held)
        if quantity < policy.lot_size:
            return miss("position_not_held")
    unit = price * to_eur  # EUR per unit
    max_after_text = intent.get("max_after_position_value_eur")
    max_after_value = Decimal(str(max_after_text)) if side == "buy" and max_after_text is not None else None
    room: Decimal | None = None
    if max_after_value is not None:  # percent-of-NAV position limit: trade what fits, never breach it
        room = _cap_room(max_after_value, unit, held, policy.lot_size)
        if room < policy.lot_size:
            return miss(f"position_cap_reached: the position already fills its {max_after_value:.2f} EUR percent-of-NAV limit")
        if quantity > room:
            quantity = room
    capped = False
    order_limit = _limit(context, "max_order_value")
    if order_limit is not None and quantity * unit > order_limit:  # the owner's hard limit: trade what fits, never breach it
        quantity = _floor_lot(order_limit / unit, policy.lot_size)
        capped = True
        if quantity < policy.lot_size:
            return miss("order_value_limit_below_one_lot")
    for tries in range(2):
        friction = _rule_friction_gate(context, instrument, quantity * unit)
        if not friction.propose:
            return miss(friction.reason if friction.status == "unavailable" else f"friction_gate_blocked: {friction.reason}")
        proposal = _proposal(
            context, ledger, decision, intent, held, quantity, session, friction=friction, bar=bar, unit_price=unit,
            max_after_value=max_after_value,
        )
        if proposal.get("proposal_allowed") is not True:
            return miss(f"proposal_policy_refused: {str(proposal.get('rationale'))[:200]}")
        order_id = None
        try:
            order = ledger.auto_paper_proposal(
                proposal, execution_price=price, fee=policy.commission, occurred_at=fill_time,
                quote_currency=currency, fx_rate=ledger_fx, expiry_reference=fill_time,
                price_source=SESSION_OPEN_OBSERVATION if observed else None,
            )
            order_id = str(order["order_id"])
            ledger.record_fill(
                order_id, fill_id=fill_id, quantity=quantity, price=price, fee=policy.commission,
                reference_price=reference, fx_rate=ledger_fx, occurred_at=fill_time,
            )
        except PaperLedgerError as exc:
            message = str(exc)
            if order_id is not None:
                try:
                    ledger.cancel_paper_order(order_id, reason="paper bot fill failed", occurred_at=fill_time)
                except PaperLedgerError:
                    pass
            shortfall = _AVAILABLE_BUYING_POWER.search(message)
            if side == "buy" and shortfall is not None:
                if awaits_settlement and not final_session:
                    return _record(context, decision, intent, session, "deferred", "waiting for settled cash: " + message[:160])
                affordable = _floor_lot((Decimal(shortfall.group(1)) - policy.commission) / unit, policy.lot_size)
                if tries == 0 and affordable >= policy.lot_size and affordable < quantity:
                    if affordable * unit < Decimal(str(context.config["min_trade_value_eur"])):
                        return miss("below_min_trade_value_after_cash_reduction")
                    quantity = affordable
                    continue
                return miss("insufficient_settled_cash after the retry sessions")
            return miss("ledger_refused: " + message[:200])
        # Project the immutable fill and the account's frozen cost policy, exactly
        # as recovery does after a lost record-store write.
        state = ledger._replay(ledger._read_events())
        fill = next(item for item in state["fills"] if item["fill_id"] == fill_id)
        return _record(
            context, decision, intent, session, "filled", intent["reason"] if quantity == Decimal(str(intent["planned_quantity"]))
            else f"{intent['reason']}; reduced to the percent-of-NAV position limit" if room is not None and quantity == room
            else f"{intent['reason']}; reduced to the order-value limit" if capped and quantity == _floor_lot(order_limit / unit, policy.lot_size)
            else f"{intent['reason']}; reduced to settled cash",
            **_fill_evidence_fields(fill, state["cost_policy"]), fill_id=fill_id, order_id=order_id,
            planned_quantity=str(intent["planned_quantity"]),
            remaining_quantity=str(_split_remainder(context, intent, quantity, unit, held)),
            price_basis="last_pre_delisting_close" if intent.get("delisting_day") else "session_open",
        )
    return miss("insufficient_settled_cash after the retry sessions")


def _split_remainder(
    context: _Context, intent: Mapping[str, Any], quantity: Decimal, unit: Decimal, held: Decimal,
) -> Decimal:
    """Carry only a hard-order-limit reduction; cash and concentration reductions stay final."""
    limit = _limit(context, "max_order_value")
    if limit is None or quantity != _floor_lot(limit / unit, context.policy.lot_size):
        return Decimal("0")
    requested = Decimal(str(intent["planned_quantity"]))
    if intent["side"] == "sell":
        return max(Decimal("0"), min(requested, held) - quantity)
    cap = intent.get("max_after_position_value_eur")
    if cap is not None:
        requested = min(requested, _cap_room(Decimal(str(cap)), unit, held, context.policy.lot_size))
    return max(Decimal("0"), requested - quantity)


def _fill_evidence_fields(fill: Mapping[str, Any], cost_policy: Mapping[str, Any] | None) -> dict[str, Any]:
    """EUR amounts and adverse cost from durable fill terms and frozen policy only."""

    quantity, price, fee = (Decimal(str(fill[key])) for key in ("quantity", "price", "fee"))
    rate = bots._finite_number(fill.get("fx_rate"))
    fx = Decimal(str(fill["fx_rate"])) if rate is not None and rate > 0 else None
    reference = None
    if cost_policy is not None:
        adverse = Decimal(str(cost_policy["adverse_bps"])) / Decimal(10000)
        factor = Decimal(1) + adverse * (1 if fill["side"] == "buy" else -1)
        if factor > 0:
            reference = price / factor
    return {
        "quantity": str(quantity), "fill_price": str(price), "fee": str(fee),
        "currency": fill.get("currency"), "fx_rate": None if fx is None else str(fx),
        "traded_notional_eur": None if fx is None else str(quantity * price * fx),
        "reference_open": None if reference is None else str(reference),
        "spread_slippage_cost": None if reference is None or fx is None else str(quantity * abs(price - reference) * fx),
    }


def _recovered_fill(
    context: _Context, ledger: PaperLedger, decision: Mapping[str, Any], intent: Mapping[str, Any], session: date, row: Mapping[str, Any],
) -> dict[str, Any]:
    """The ``filled`` record of a fill the ledger already holds (its record write was lost)."""

    state = ledger._replay(ledger._read_events())
    fill = next(item for item in state["fills"] if item["fill_id"] == row["paper_trade_id"])
    quantity, price, fill_fx = (Decimal(str(fill[key])) for key in ("quantity", "price", "fx_rate"))
    order = state["orders"][fill["order_id"]]
    return _record(
        context, decision, intent, session, "filled", f"{intent['reason']}; recovered from the paper ledger fill",
        **_fill_evidence_fields(fill, state["cost_policy"]),
        fill_id=str(row["paper_trade_id"]), order_id=str(row["order_id"]), planned_quantity=str(intent["planned_quantity"]),
        remaining_quantity=str(_split_remainder(
            context, intent, quantity, price * fill_fx,
            Decimal(str(order["proposal_snapshot"]["input_material"]["current_quantity"])),
        )),
    )


def _limit(context: _Context, key: str) -> Decimal | None:
    """One numeric hard limit of the bot ledger root (the owner's pre-trade limits), ``None`` if unreadable."""

    path = context.track.ledger_root / "configs" / "pre_trade_limits_v1.yaml"
    try:
        limits = yaml.safe_load(path.read_text(encoding="utf-8"))
        value = Decimal(str(limits[key]))
    except (OSError, yaml.YAMLError, KeyError, TypeError, ArithmeticError, ValueError):
        return None
    return value if value > 0 else None


def _sync_shadow(context: _Context, bot_id: str) -> None:
    """Mirror the bot's external flows into its VWCE shadow account once their execution close has passed."""

    active = PaperLedger(context.track.ledger_root, account_id=account_id_for(bot_id))
    flows = active.external_flows()
    if not flows:
        return
    if context.benchmark_check.status != "available":
        context.warnings.append("VWCE reference series unavailable: " + ", ".join(context.benchmark_check.reasons))
        return
    try:
        for bar in context.book.action_bars(context.book.benchmark_id):
            if bar["date"].date() < context.cutoff.date():
                context.book.require_actions(bar, context.book.benchmark_id)
    except PaperLedgerError as exc:
        context.warnings.append(str(exc))
        return
    shadow = PaperLedger(context.track.ledger_root, account_id=shadow_id_for(bot_id))

    def observed_open(session: date) -> object | None:
        row = context.book.observed_open(context.book.benchmark_id, session, known_by=_fill_datetime(context.config, session))
        return None if row is None else row["open"]

    try:
        shadow.open_benchmark_shadow_account(cost_policy=context.policy, active_account=active, occurred_at=context.cutoff)
        for flow in flows:
            try:
                shadow.record_shadow_flow(
                    flow_id=str(flow["flow_id"]), kind=str(flow["flow_kind"]), amount=Decimal(str(flow["amount"])),
                    flow_at=datetime.fromisoformat(str(flow["flow_at"])), prices=context.benchmark_frame,
                    series_check=context.benchmark_check, cost_policy=context.policy,
                    decision_time=context.cutoff, occurred_at=context.cutoff,
                    observed_open=observed_open if getattr(context.book, "observations", None) is not None else None,
                )
            except PaperLedgerError as exc:
                if not any(marker in str(exc) for marker in _PENDING_SHADOW_MARKERS):
                    raise
    except PaperLedgerError as exc:
        context.warnings.append(f"Shadow account of {bot_id[:12]} not synchronised: {str(exc)[:160]}")


def pending_fill_instruments(root: Path, cutoff: datetime) -> list[str]:
    """Ids whose session open a forward fill can need (read only): the targets of each bot's latest non-terminal
    decision known at ``cutoff``, and the positions each bot account holds. A newer decision supersedes older buys."""

    track = forward_track(Path(root))
    if not storage_layout(track.store_root).transactional_path.is_file():
        return []
    ids: set[str] = set()
    # The normal WAL connection, as the nightly execution opens it: it reads while the app or a job holds the store
    # open. The detached read-only snapshot refuses a store with an active WAL file. This function only reads.
    with TransactionalStore(track.store_root) as store:
        for bot_id, items in _load_decisions(store, track, cutoff, []).items():
            latest = items[-1]
            plan = store.get(track.plan_type, str(latest["decision_id"]))
            if plan is None or plan.payload.get("terminal") is not True:
                ids.update(key for key in latest["targets"] if key != "cash_weight")
            ledger = PaperLedger(track.ledger_root, account_id=account_id_for(bot_id))
            if ledger.path.is_file():
                ids.update(item.instrument_id for item in ledger.snapshot().positions if item.quantity > 0)
    return sorted(ids)


__all__ = [
    "EXECUTION_CONFIG_PATH",
    "ExecutionRunResult",
    "PriceBook",
    "SESSION_OPENS_RELATIVE",
    "Track",
    "account_id_for",
    "forward_track",
    "load_execution_config",
    "pending_fill_instruments",
    "replay_track",
    "run_paper_bot_execution",
    "shadow_id_for",
]
