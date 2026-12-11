"""Read-only performance report of the paper bots (forward record or labelled historical replay).

Every number comes from the paper ledgers and the canonical valuation, TWR, XIRR and relative-wealth functions; this
module only assembles them. The comparison for every bot is its own cash-flow-matched VWCE shadow account, so an
unmatched or unverifiable pair gives ``unavailable`` with a reason, never an approximation. B0 is the shadow account.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import math
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from etf_cockpit.core.paths import ROOT
from etf_cockpit.data.fx_data import EurRateBook, load_fx_rates
from etf_cockpit.data.local_storage import StorageSchemaError, TransactionalStore
from etf_cockpit.portfolio import paper_bots as bots
from etf_cockpit.portfolio import paper_bots_execution as execution
from etf_cockpit.portfolio.benchmark_relative_diagnostics import build_relative_performance
from etf_cockpit.portfolio.paper_trading import PaperLedger, PaperLedgerError
from etf_cockpit.portfolio.performance_series import build_portfolio_performance_series
from etf_cockpit.portfolio.valuation import PortfolioValuationError, build_daily_portfolio_snapshots, expected_session_dates
from etf_cockpit.validation.inference import MINIMUM_OBSERVATIONS, mean_inference

UNCONFIRMED_LABEL = "Unconfirmed advantage"
REPLAY_LABEL = "conditional historical simulation"
EXPECTATIONS = (
    "3-6 months of forward paper trading shows whether the bots behave sensibly (orders, costs, missed fills).",
    "Separating skill from luck takes years: Part 4 R15 puts a 2% edge with 8% tracking error at about 60 years.",
    "A relative result is shown as an advantage only when its date-clustered interval excludes 0.",
)
_T_95 = (
    12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131,
    2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042,
)


def build_paper_bots_overview(
    root: Path | None = None,
    *,
    as_of: datetime | None = None,
    price_book: execution.PriceBook | None = None,
    config_path: Path | None = None,
    execution_config_path: Path | None = None,
) -> dict[str, Any]:
    """Forward record and (when present) the separately stored replay, each built from its own records."""

    project_root = Path(root or ROOT).resolve()
    clock = (as_of or datetime.now(timezone.utc)).astimezone(timezone.utc)
    reports: dict[str, dict[str, Any]] = {}
    try:
        config_file = Path(config_path or execution._config_file(project_root, "paper_bots_execution_v1.yaml", execution.EXECUTION_CONFIG_PATH))
        _exec_bytes, config = execution.load_execution_config(execution_config_path or config_file)
    except (OSError, TypeError, ValueError) as exc:
        unavailable = _unavailable("forward", None, f"Execution specification unavailable: {type(exc).__name__}.")
        return {"forward": unavailable, "replay": None, "expectations": list(EXPECTATIONS), "execution_allowed": False}
    for track in (execution.forward_track(project_root), execution.replay_track(project_root, config)):
        reports[track.name] = build_track_report(
            project_root, track, config, clock, price_book=price_book, config_path=config_path,
        )
    replay = reports["replay"]
    return {
        "forward": reports["forward"],
        "replay": None if replay["status"] == "unavailable" and not replay["bots"] else replay,
        "expectations": list(EXPECTATIONS),
        "execution_allowed": False,
    }


def _unavailable(track: str, label: str | None, reason: str) -> dict[str, Any]:
    return {"status": "unavailable", "track": track, "label": label, "caveat": None, "as_of": None, "reason": reason,
            "bots": [], "execution_allowed": False}


class _CutoffLedger(PaperLedger):
    """Reuse ledger projections over verified events visible to this report only."""

    def __init__(self, root: Path, *, account_id: str, cutoff: datetime, recorded_fills: Mapping[str, datetime]) -> None:
        super().__init__(root, account_id=account_id)
        self._report_cutoff = cutoff
        # fill_id -> time the execution record of that fill was stored; a fill without that evidence is never visible.
        self._recorded_fills = recorded_fills

    def _read_events(self) -> list[dict[str, Any]]:
        # A session fill is known only once its session is complete: the execution run itself never fills the cutoff day.
        return [event for event in super()._read_events()
                if (stamp := bots._parse_timestamp(event.get("occurred_at"))) is not None and stamp <= self._report_cutoff
                and (event.get("event_type") != "corporate_action" or (
                    (available := bots._parse_timestamp(event["payload"].get("available_at", event["occurred_at"]))) is not None
                    and available <= self._report_cutoff))
                and (event.get("event_type") != "fill_recorded" or (
                    stamp.date() < self._report_cutoff.date()
                    and isinstance(event.get("payload"), Mapping)
                    and (recorded := self._recorded_fills.get(str(event["payload"].get("fill_id")))) is not None
                    and recorded <= self._report_cutoff))]


def build_track_report(
    root: Path,
    track: execution.Track,
    config: Mapping[str, Any],
    cutoff: datetime,
    *,
    price_book: execution.PriceBook | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    base = _unavailable(track.name, track.label, "No paper bot decision is recorded yet.")
    base["caveat"] = track.caveat
    base["survivorship_unverified"] = False
    base["delisting_liquidations"], base["delisting_liquidation_value_eur"] = 0, 0.0
    base["as_of"] = bots._time_text(cutoff)
    book = price_book if price_book is not None else execution.PriceBook.from_root(
        root, with_observations=track.name == "forward", reconstructed=track.name == "replay",
    )
    try:
        with TransactionalStore(track.store_root, read_only=True) as store:
            decisions = [dict(item.payload) for item in store.list(track.decision_type)]
            records = [dict(item.payload) for item in store.list(track.record_type)]
            records += [dict(item.payload) for item in store.list(track.failure_type)]
    except (OSError, ValueError, StorageSchemaError):
        return base
    decisions = [item for item in decisions
                 if (known := bots._parse_timestamp(item.get("known_at"))) is not None and known <= cutoff
                 and (decided := bots._parse_timestamp(item.get("as_of"))) is not None and decided <= cutoff]
    decision_ids = {item.get("decision_id") for item in decisions}
    recorded_fills: dict[str, datetime] = {}
    for item in records:  # immutable storage time of every fill, taken before any cutoff filtering
        stamp = bots._parse_timestamp(item.get("recorded_at"))
        if item.get("fill_id") is not None and stamp is not None:
            key = str(item["fill_id"])
            recorded_fills[key] = min(stamp, recorded_fills.get(key, stamp))
    stored = records
    records = [item for item in records if item.get("decision_id") in decision_ids
               and (stamp := bots._parse_timestamp(item.get("occurred_at") or item.get("recorded_at"))) is not None
               and stamp <= cutoff
               and ((recorded := bots._parse_timestamp(item.get("recorded_at"))) is None or recorded <= cutoff)]
    # K15 (AUD-025.a): the size of the "last close before the delisting" assumption, one liquidation per bot and instrument.
    # A liquidation is its own decision (its decision_id is the closure id), so it is read from the stored records.
    bot_ids = {item.get("bot_id") for item in decisions}
    sales = [item for item in stored if item.get("status") == "filled" and item.get("price_basis") == "last_pre_delisting_close"
             and item.get("bot_id") in bot_ids and (stamp := bots._parse_timestamp(item.get("occurred_at") or item.get("recorded_at"))) is not None
             and stamp <= cutoff and ((recorded := bots._parse_timestamp(item.get("recorded_at"))) is None or recorded <= cutoff)]
    base["delisting_liquidations"] = len({(item["bot_id"], item["instrument_id"], item.get("delisting_date")) for item in sales})
    base["delisting_liquidation_value_eur"] = float(sum(Decimal(str(item["traded_notional_eur"])) for item in sales if item.get("traded_notional_eur") is not None))
    if not decisions:
        return base
    if not book.usable:
        base["reason"] = book.error or "No benchmark sessions are available."
        return base
    book.preload(str(item["instrument_id"]) for item in records if item.get("instrument_id"))  # the instruments it prices
    if book.error is not None:  # unusable rows of a priced instrument: as the whole-store book
        base["reason"] = book.error
        return base
    frame, check = book.benchmark_check(cutoff)
    through = max((day for day in book.sessions if day < cutoff.date()), default=None)
    by_bot: dict[str, list[dict[str, Any]]] = {}
    for item in decisions:
        by_bot.setdefault(str(item.get("bot_id")), []).append(item)
    reports = [
        _bot_report(root, track, config, cutoff, book, frame, check, through, bot_id, items, [r for r in records if r.get("bot_id") == bot_id], recorded_fills)
        for bot_id, items in sorted(by_bot.items(), key=lambda pair: (_family_order(pair[1][0]), pair[0]))
    ]
    statuses = {item["status"] for item in reports}
    flagged = [item for item in decisions if item.get("survivorship_unverified") is True]
    if flagged:  # replay admitted instruments whose delisting history is unverified: carry the label to every consumer
        base.update(
            survivorship_unverified=True,
            survivorship_unverified_ids=sorted({str(key) for item in flagged for key in item.get("survivorship_unverified_ids") or ()}),
            survivorship_banner=str(flagged[0].get("survivorship_banner") or "SURVIVORSHIP UNVERIFIED"),
        )
    base.update(
        status="available" if statuses == {"available"} else "partial" if "available" in statuses or "partial" in statuses else "unavailable",
        reason=None, bots=reports,
    )
    if base["status"] == "unavailable":
        base["reason"] = "No bot has a verified performance series yet."
    return base


def _family_order(decision: Mapping[str, Any]) -> tuple[int, str]:
    family = str(decision.get("bot_family"))
    return ({"B0": 0, "B1": 1, "B2": 2, "B3": 3}.get(family, 4), family)


def _bot_report(
    root: Path, track: execution.Track, config: Mapping[str, Any], cutoff: datetime, book: execution.PriceBook,
    frame: pd.DataFrame, check: Any, through: date | None, bot_id: str, decisions: list[dict[str, Any]],
    records: list[dict[str, Any]], recorded_fills: Mapping[str, datetime],
) -> dict[str, Any]:
    available = sorted((item for item in decisions if item.get("status") == "available"), key=lambda item: str(item.get("as_of")))
    head = available[-1] if available else sorted(decisions, key=lambda item: str(item.get("as_of")))[-1]
    report: dict[str, Any] = {
        "bot_id": bot_id, "family": head.get("bot_family"), "name": head.get("bot_name"),
        "score_lineage_version": head.get("score_lineage_version"), "spec_hash": head.get("spec_hash"),
        "decisions": len(available), "unavailable_decisions": len(decisions) - len(available),
        "latest_targets": dict(head.get("targets") or {}) if head.get("status") == "available" else {},
        "latest_decision_reason": head.get("reason"), "status": "unavailable", "reason": None,
        "wealth": [], "benchmark_wealth": [], "dates": [], "relative_wealth": [], "drawdown": [],
        "metrics": {}, "uncertainty": _uncertainty(None, None, config), "trade_log": [], "missed_fills": 0,
        "execution_allowed": False,
        "ledger_price_basis": execution.LEDGER_PRICE_BASIS,
        "dividend_policy": (
            "gross cash; no withholding or automatic reinvestment; "
            "may differ from reinvested adjusted-close returns"
        ),
    }
    ledger = _CutoffLedger(track.ledger_root, account_id=execution.account_id_for(bot_id), cutoff=cutoff, recorded_fills=recorded_fills)
    shadow = _CutoffLedger(track.ledger_root, account_id=execution.shadow_id_for(bot_id), cutoff=cutoff, recorded_fills=recorded_fills)
    report["trade_log"] = _trade_log(records, shadow, head)
    report["missed_fills"] = sum(1 for item in records if item.get("status") == "missed")
    failures = [item for item in records if item.get("status") == "failed"]
    report["execution_failures"] = len(failures)
    report["execution_failure_reasons"] = [item.get("reason") for item in failures]
    if through is None or check.status != "available":
        report["reason"] = "VWCE reference series unavailable: " + ", ".join(getattr(check, "reasons", ()) or ("no completed session",))
        return report
    through = _matched_through(ledger, shadow, book, through)
    if through is None:
        report["reason"] = "Awaiting the first VWCE shadow execution close after the first funding flow."
        return report
    report["valued_through"] = through.isoformat()

    def observed_open(session: date) -> object | None:  # the same stored observation the shadow flow traded at (SDD C7.4)
        row = book.observed_open(book.benchmark_id, session, known_by=execution._fill_datetime(config, session))
        return None if row is None else row["open"]

    try:
        benchmark = shadow.shadow_daily_snapshots(
            frame, series_check=check, through=through, decision_time=cutoff,
            max_stale_sessions=int(config["max_stale_mark_sessions"]),
            observed_open=observed_open if getattr(book, "observations", None) is not None else None,
        )
    except PaperLedgerError as exc:
        report["reason"] = f"Benchmark shadow account unavailable: {str(exc)[:160]}"
        return report
    if head.get("strategy") == "benchmark":
        try:
            for bar in book.action_bars(book.benchmark_id):
                if bar["date"].date() <= through:
                    book.require_actions(bar, book.benchmark_id)
        except PaperLedgerError as exc:
            report["reason"] = str(exc)
            return report
        strategy = benchmark
    else:
        try:
            strategy = _ledger_snapshots(ledger, book, config, cutoff, [day for day in book.sessions if day <= through], check, root=root)
        except (PortfolioValuationError, PaperLedgerError, ValueError, KeyError) as exc:
            report["reason"] = f"Bot valuation unavailable: {str(exc)[:160]}"
            return report
    relative = build_relative_performance(strategy, benchmark)
    report.update(_series_fields(strategy, benchmark))
    carried = list(benchmark.attrs.get("carried_forward_sessions") or ())
    if carried:  # label the bounded carry-forward marks used for VWCE data gaps
        report["benchmark_carried_forward_sessions"] = carried
        report["benchmark_carry_label"] = f"VWCE mark carried forward on {len(carried)} session(s) without a bar: {', '.join(carried)}"
    report["metrics"] = _metrics(strategy, benchmark, relative, records, shadow, config, ledger=ledger)
    report["uncertainty"] = _uncertainty(strategy, benchmark, config)
    report["status"] = "available" if relative.status == "available" and not relative.reasons and not failures else "partial"
    report["reason"] = "; ".join(str(item.get("reason")) for item in failures) if failures else (
        None if report["status"] == "available" else "; ".join(relative.reasons) or "Relative measures are partly unavailable."
    )
    return report


def _matched_through(ledger: PaperLedger, shadow: PaperLedger, book: execution.PriceBook, through: date) -> date | None:
    """Last session through which the shadow account mirrors every funding flow, so both series carry the same flows."""

    flows = ledger.external_flows()
    mirrored = {str(flow["flow_id"]) for flow in _shadow_flows(shadow)}
    pending = [flow for flow in flows if str(flow["flow_id"]) not in mirrored]
    if not pending:
        return through
    entries = [book.first_session_on_or_after(datetime.fromisoformat(str(flow["flow_at"])).date()) for flow in pending]
    if any(entry is None for entry in entries):
        return None
    first_pending = min(entry for entry in entries if entry is not None)
    earlier = [day for day in book.sessions if day < first_pending and day <= through]
    return earlier[-1] if earlier else None


def _ledger_snapshots(
    ledger: PaperLedger, book: execution.PriceBook, config: Mapping[str, Any], cutoff: datetime, sessions: list[date], check: Any,
    *, root: Path = ROOT,
) -> pd.DataFrame:
    """Daily canonical snapshots of a bot account: ledger cash and fills valued with the point-in-time price book."""

    events = [event for event in ledger._read_events() if pd.Timestamp(event["occurred_at"]) <= pd.Timestamp(cutoff)]
    flows = [event for event in events if event["event_type"] == "external_flow_recorded"]
    fills = [event for event in events if event["event_type"] == "fill_recorded"]
    if not flows:
        raise PaperLedgerError("The bot account has no funding flow yet.")
    start = min(pd.Timestamp(event["payload"]["effective_at"]).date() for event in flows)
    days = [day for day in sessions if day >= start]
    if not days:
        raise PaperLedgerError("No completed session exists since the first funding flow.")
    # An exchange session without a price bar (a data gap) still needs its daily snapshot: it is valued with the bounded
    # carried-forward mark below, or stays unavailable when the stale limit is exceeded.
    known_days = set(days)
    days = sorted(known_days | {day.date() for day in expected_session_dates(days[0], days[-1], "XETR")})
    traded = sorted({str(event["payload"]["instrument_id"]) for event in fills})
    recorded_actions = {event["payload"]["action_id"] for event in events if event["event_type"] == "corporate_action"}
    for event in fills:
        instrument = str(event["payload"]["instrument_id"])
        fill_day = pd.Timestamp(event["occurred_at"]).date()
        if book.ledger_bar(instrument, fill_day, known_by=cutoff) is None:
            raise PaperLedgerError(f"No reference bar for a fill of {instrument}.")
    for instrument in traded:
        first_day = min(pd.Timestamp(event["occurred_at"]).date() for event in fills
                        if event["payload"]["instrument_id"] == instrument)
        for bar in book.action_bars(instrument):
            day = bar["date"].date()
            if first_day <= day <= days[-1]:
                book.require_actions(bar, instrument)
                available = book.action_available_at(bar)
                if available is None or available > cutoff:
                    raise PaperLedgerError(f"corporate_actions_unaccounted: {instrument}: action availability unverified")
                if float(bar["dividends"]) or float(bar["stock_splits"]) not in (0, 1):
                    action_id = "botaction_" + execution._record_id(instrument, day.isoformat())[:24]
                    if action_id not in recorded_actions:
                        raise PaperLedgerError(f"corporate_actions_unaccounted: {instrument}: ex-date {day} not recorded")
    stale_limit = int(config["max_stale_mark_sessions"])
    known_text = (cutoff if book.known_at is None else min(book.known_at, cutoff)).isoformat()
    holdings, prices, cash_rows, movements = [], [], [], []
    try:
        fx_rates = load_fx_rates(root / "data" / "clean" / "fx.parquet")
    except (OSError, ValueError, KeyError):
        fx_rates = pd.DataFrame()
    for day in days:
        daily_events = [event for event in events if pd.Timestamp(event["occurred_at"]).date() <= day
                        and (event["event_type"] != "external_flow_recorded"
                             or pd.Timestamp(event["payload"]["effective_at"]).date() <= day)]
        state = ledger._replay(daily_events)
        day_end = (pd.Timestamp(day, tz="UTC") + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)).to_pydatetime()
        rates = EurRateBook(fx_rates, known_by=min(day_end, cutoff))
        cash_rows.append({"date": day, "cash_value": float(state["cash"])})
        for instrument in traded:
            position = state["positions"].get(instrument, {})
            quantity = float(position.get("quantity", 0))
            holdings.append({"date": day, "instrument_id": instrument, "quantity": quantity})
            if quantity == 0:
                prices.append({"date": day, "instrument_id": instrument, "price": 0.0})
                continue
            mark = _mark(book, instrument, day, None, stale_limit, known_by=cutoff)
            fx = rates.series(str(position.get("currency", "")), [day]).rates.iloc[0]
            if mark is not None and pd.notna(fx):
                prices.append({"date": day, "instrument_id": instrument, "price": mark * float(fx)})
    for event in flows:
        payload = event["payload"]
        movements.append({"date": pd.Timestamp(payload["effective_at"]).date(), "event_type": payload["flow_kind"], "amount": float(payload["amount"])})
    for event in fills:
        if Decimal(event["payload"]["fee"]) > 0:
            movements.append({"date": pd.Timestamp(event["occurred_at"]).date(), "event_type": "fee", "amount": float(event["payload"]["fee"])})
    frames = [
        pd.DataFrame(holdings, columns=["date", "instrument_id", "quantity"]),
        pd.DataFrame(prices, columns=["date", "instrument_id", "price"]),
        pd.DataFrame(cash_rows, columns=["date", "cash_value"]),
        pd.DataFrame(movements, columns=["date", "event_type", "amount"]),
    ]
    for item in frames:
        item["available_at"] = known_text
    result = build_daily_portfolio_snapshots(*frames, decision_time=cutoff, calendar="XETR")
    result.attrs.update(account_id=ledger.account_id, calendar="XETR")
    return result


def _mark(
    book: execution.PriceBook, instrument: str, day: date, scale: float | None, stale_limit: int, *, known_by: datetime | None = None,
) -> float | None:
    """Nominal close only: recorded gross dividends already live in ledger cash."""

    bar = book.bar(instrument, day, known_by=known_by)
    if bar is None:
        last = book.last_bar(instrument, day, known_by=known_by)
        if last is None:
            return None
        gap = max(
            len([session for session in book.sessions if last["date"].date() < session <= day]),
            len(expected_session_dates(last["date"], day, "XETR")) - 1,  # exchange sessions absent from the book count as stale too
        )
        if gap > stale_limit:
            return None
        bar = last
    bar = book.ledger_bar(instrument, bar["date"].date(), known_by=known_by)
    value = bots._finite_number(bar.get("close"))
    return value if value is not None and value > 0 else None


def _series_fields(strategy: pd.DataFrame, benchmark: pd.DataFrame) -> dict[str, Any]:
    left = strategy.copy()
    right = benchmark.copy()
    for frame in (left, right):
        frame["date"] = pd.to_datetime(frame["date"]).dt.normalize()
    dates = [item.date().isoformat() for item in left["date"]]
    aligned = (
        len(left) == len(right) and bool((left["date"].values == right["date"].values).all())
        and bool((pd.to_numeric(left["external_flow"], errors="coerce").fillna(0.0).values
                  == pd.to_numeric(right["external_flow"], errors="coerce").fillna(0.0).values).all())
    )
    wealth = [_number(value) for value in left["total_value"]]
    bench = (
        [] if right["date"].duplicated().any()
        else [_number(value) for value in right.set_index("date")["total_value"].reindex(left["date"])]
    )
    relative = (
        [None if b is None or w is None or b <= 0 else w / b - 1.0 for w, b in zip(wealth, bench, strict=True)]
        if aligned else []
    )
    drawdown: list[float | None] = []
    series = build_portfolio_performance_series(strategy, metric="drawdown", aggregation="day")
    if series.status != "unavailable":
        by_end = {point.period_end.isoformat(): point.value for point in series.points}
        drawdown = [by_end.get(day) for day in dates]
    return {"dates": dates, "wealth": wealth, "benchmark_wealth": bench, "relative_wealth": relative, "drawdown": drawdown}


def _number(value: object) -> float | None:
    number = bots._finite_number(value)
    return number


def _metrics(
    strategy: pd.DataFrame, benchmark: pd.DataFrame, relative: Any, records: list[dict[str, Any]], shadow: PaperLedger,
    config: Mapping[str, Any],
    *, ledger: PaperLedger | None = None,
) -> dict[str, Any]:
    flows = pd.to_numeric(strategy["external_flow"], errors="coerce").fillna(0.0)
    final = _number(strategy["total_value"].iloc[-1])
    filled = [item for item in records if item.get("status") == "filled"]
    evidence = filled
    if ledger is not None and filled:
        state = ledger._replay(ledger._read_events())
        fills_by_id = {item["fill_id"]: item for item in state["fills"]}
        evidence = [execution._fill_evidence_fields(fills_by_id[item["fill_id"]], state["cost_policy"])
                    if item.get("fill_id") in fills_by_id else {} for item in filled]
    notionals = [_number(item.get("traded_notional_eur")) for item in evidence]
    traded = sum(notionals) if all(value is not None for value in notionals) else None
    fees = sum(float(item["fee"]) for item in filled)
    spread_costs = [_number(item.get("spread_slippage_cost")) for item in evidence]
    spread = sum(spread_costs) if all(value is not None for value in spread_costs) else None
    shadow_trades = [flow for flow in _shadow_flows(shadow) if flow["side"] != "none"]
    if not filled and shadow_trades and strategy is benchmark:
        traded = sum(float(Decimal(flow["quantity"]) * Decimal(flow["price"])) for flow in shadow_trades)
        fees = sum(float(flow["fee"]) for flow in shadow_trades)
        spread = sum(float(Decimal(flow["quantity"]) * abs(Decimal(flow["price"]) - Decimal(flow["executed_close"]))) for flow in shadow_trades)
    average = float(pd.to_numeric(strategy["total_value"], errors="coerce").mean())
    drawdowns = [value for value in _series_fields(strategy, benchmark)["drawdown"] if value is not None]
    return {
        "final_value_eur": final, "net_contributions_eur": float(flows.sum()),
        "pnl_eur": None if final is None else final - float(flows.sum()),
        "twr": relative.strategy_twr, "benchmark_twr": relative.benchmark_twr,
        "money_weighted_return": relative.strategy_mwr,
        "period_excess_return": relative.period_excess_return, "period_excess_label": relative.period_excess_return_label,
        "compounded_relative_wealth": relative.compounded_relative_wealth,
        "compounded_relative_wealth_label": relative.compounded_relative_wealth_label,
        "max_drawdown": min(drawdowns) if drawdowns else None,
        "turnover": None if traded is None or not average or average <= 0 else traded / average,
        "traded_notional_eur": traded, "fees_eur": fees, "spread_slippage_eur": spread, "costs_eur": None if spread is None else fees + spread,
        "filled_orders": len(filled), "missed_orders": sum(1 for item in records if item.get("status") == "missed"),
        "relative_status": relative.status, "relative_reasons": list(relative.reasons),
    }


def _shadow_flows(shadow: PaperLedger) -> list[dict[str, Any]]:
    try:
        state = shadow._replay(shadow._read_events())
    except PaperLedgerError:
        return []
    return [dict(item) for item in state["shadow_flows"].values()]


def _trade_log(records: list[dict[str, Any]], shadow: PaperLedger, head: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = [
        {
            "session": item.get("session"), "instrument_id": item.get("instrument_id"), "side": item.get("side"),
            "status": item.get("status"), "quantity": item.get("quantity"), "planned_quantity": item.get("planned_quantity"),
            "reference_open": item.get("reference_open"), "fill_price": item.get("fill_price"), "fee": item.get("fee"),
            "reason": item.get("trade_reason"), "outcome_reason": item.get("reason"), "decision_month": item.get("decision_month"),
        }
        for item in records
    ]
    if head.get("strategy") == "benchmark":
        for flow in _shadow_flows(shadow):
            rows.append({
                "session": flow["executed_session"], "instrument_id": flow["instrument_id"], "side": flow["side"],
                "status": "filled" if flow["side"] != "none" else "no_trade", "quantity": flow["quantity"],
                "planned_quantity": flow["quantity"], "reference_open": flow["executed_close"], "fill_price": flow["price"],
                "fee": flow["fee"], "reason": f"benchmark {flow['flow_kind']} {flow['amount']} EUR (flow {flow['flow_id'].rsplit(':', 1)[-1]})",
                "outcome_reason": "shadow account fills at the close of the first session after the flow date",
                "decision_month": None,
            })
    return sorted(rows, key=lambda row: (str(row["session"]), str(row["instrument_id"]), str(row["side"])))


def _t_value(degrees: int, confidence: float) -> float:
    if math.isclose(confidence, 0.95) and degrees <= len(_T_95):
        return _T_95[degrees - 1]
    from scipy.stats import t  # lazy: only untabulated confidence levels need it

    return float(t.ppf(0.5 + confidence / 2.0, degrees))


def _monthly_returns(snapshots: pd.DataFrame) -> pd.Series:
    frame = snapshots.copy()
    frame["date"] = pd.to_datetime(frame["date"])
    returns = pd.to_numeric(frame["period_return"], errors="coerce")
    monthly = (1.0 + returns).groupby(frame["date"].dt.to_period("M")).prod(min_count=1) - 1.0
    # A month with any missing daily return, or without a row for an exchange session between its first and last
    # row, is not a complete observation.
    month = frame["date"].dt.to_period("M")
    complete = returns.notna().groupby(month).all()
    sessions = frame.groupby(month)["date"].apply(
        lambda days: expected_session_dates(days.min(), days.max(), "XETR").difference(pd.DatetimeIndex(days).normalize()).empty
    )
    return monthly[complete & sessions]


def _uncertainty(strategy: pd.DataFrame | None, benchmark: pd.DataFrame | None, config: Mapping[str, Any]) -> dict[str, Any]:
    """Calendar-month (date-clustered) interval of the paired relative return; an unconfirmed advantage unless it excludes 0."""

    settings = config["uncertainty"]
    minimum = int(settings["minimum_months"])
    confidence = float(settings["confidence"])
    result: dict[str, Any] = {
        "status": "unavailable", "verdict": UNCONFIRMED_LABEL, "months": 0, "minimum_months": minimum, "confidence": confidence,
        "mean_monthly_relative_return": None, "standard_error": None, "lower": None, "upper": None, "bands": [],
        "interval": "two_sided",
        "standard_error_basis": "ar1_adjusted_student_t",
        "bands_basis": "retrospective_pointwise_full_sample_volatility_independent_months_not_a_forecast",
        "method": "calendar-month clusters of the paired relative return (bot / VWCE shadow - 1), AR(1)-adjusted Student t interval; "
                  "partial first and current months excluded",
        "reason": "No paired monthly returns yet.",
    }
    if strategy is None or benchmark is None:
        return result
    left, right = _monthly_returns(strategy), _monthly_returns(benchmark)
    months = sorted(set(left.index) & set(right.index))
    if len(strategy) and len(months) >= 1:
        first = pd.to_datetime(strategy["date"]).min().to_period("M")
        last = pd.to_datetime(strategy["date"]).max().to_period("M")
        months = [month for month in months if first < month < last]
    result["months"] = len(months)
    if (right.loc[months] <= -1.0).any():
        result["reason"] = "Benchmark wealth is non-positive in a complete month. Relative returns are undefined."
        return result
    if (left.loc[months] <= -1.0).any():
        result["reason"] = "Strategy wealth is non-positive in a complete month. The log interval is undefined."
        return result
    paired = pd.Series([(1.0 + left[m]) / (1.0 + right[m]) - 1.0 for m in months], index=months, dtype=float)
    if len(paired) < max(2, minimum):
        result["reason"] = f"Only {len(paired)} complete calendar months; at least {max(2, minimum)} are needed."
        return result
    inference = mean_inference(paired.to_numpy(float))
    if inference.status != "available":
        result["reason"] = (
            f"Only {len(paired)} complete calendar months; at least {max(MINIMUM_OBSERVATIONS, minimum)} are needed."
            if len(paired) < MINIMUM_OBSERVATIONS else f"The interval is unavailable: {inference.reason}."
        )
        return result
    level = 0.5 + confidence / 2.0
    mean, error, lower, upper = inference.mean, inference.standard_error, inference.lower(level), inference.upper(level)
    logs = paired.map(lambda value: math.log1p(value))
    critical = _t_value(len(paired) - 1, confidence)  # the bands keep the independent-months formula
    log_deviation = float(logs.std(ddof=1))
    cumulative = 0.0
    bands = []
    for index, month in enumerate(paired.index, start=1):
        cumulative += float(logs.iloc[index - 1])
        half = critical * log_deviation * math.sqrt(index)
        bands.append({"month": str(month), "relative_wealth": math.expm1(cumulative),
                      "lower": math.expm1(cumulative - half), "upper": math.expm1(cumulative + half)})
    verdict = (
        "Advantage confirmed at the interval level (not proof of skill)" if lower > 0
        else "Underperformance confirmed at the interval level" if upper < 0
        else UNCONFIRMED_LABEL
    )
    result.update(
        status="available", verdict=verdict, mean_monthly_relative_return=mean, standard_error=error, lower=lower, upper=upper,
        bands=bands, reason=None,
    )
    return result


__all__ = ["EXPECTATIONS", "UNCONFIRMED_LABEL", "build_paper_bots_overview", "build_track_report"]
