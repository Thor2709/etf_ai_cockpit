"""Next-bar-only candle template simulation with OHLC ambiguity reporting."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math

from etf_cockpit.analysis.candles.features import calculate_candle_features, prepare_adjusted_ohlcv
from etf_cockpit.analysis.candles.templates import detect_candle_templates


_BULLISH = frozenset({"gap_up", "bullish_rejection"})
_BEARISH = frozenset({"gap_down", "bearish_rejection"})


def backtest_candle_templates(
    candles: Sequence[Mapping[str, object]],
    *,
    stop_pct: float = 0.02,
    target_pct: float = 0.04,
) -> dict[str, object]:
    """Simulate template observations entering at the immediately following open.

    The function is a descriptive simulation only. A bar that reaches both its
    stop and target is marked ambiguous and receives no assumed exit fill.
    """

    if not math.isfinite(float(stop_pct)) or not math.isfinite(float(target_pct)) or stop_pct <= 0 or stop_pct >= 1 or target_pct <= 0:
        raise ValueError("stop_pct must be in (0, 1) and target_pct a finite positive number")

    prepared = [prepare_adjusted_ohlcv(candle) for candle in candles]
    rows: list[dict[str, object]] = []
    for decision_index in range(max(0, len(prepared) - 1)):
        decision_candle = candles[decision_index]
        prior = candles[decision_index - 1] if decision_index > 0 else None
        templates = detect_candle_templates(decision_candle, prior)
        patterns = tuple(templates.get("patterns", ()))
        if not patterns:
            continue

        bullish = any(pattern in _BULLISH for pattern in patterns)
        bearish = any(pattern in _BEARISH for pattern in patterns)
        signal_date = decision_candle.get("date", decision_candle.get("as_of_date"))
        entry_index = decision_index + 1
        execution_candle = prepared[entry_index]
        execution_date = candles[entry_index].get("date", candles[entry_index].get("as_of_date"))
        if bullish and bearish:
            rows.append({
                "status": "ambiguous_signal",
                "signal_date": signal_date,
                "execution_date": execution_date,
                "patterns": patterns,
                "entry_price": None,
                "exit_price": None,
                "fill_assumed": False,
                "ambiguity_reason": "conflicting_pattern_directions",
            })
            continue
        if execution_candle.get("status") != "available":
            rows.append({
                "status": "unavailable",
                "signal_date": signal_date,
                "execution_date": execution_date,
                "patterns": patterns,
                "entry_price": None,
                "exit_price": None,
                "fill_assumed": False,
                "reason": execution_candle.get("reason", "next_bar_ohlcv_unavailable"),
            })
            continue

        entry_features = calculate_candle_features(execution_candle)
        if entry_features.get("status") != "available":
            rows.append({
                "status": "unavailable",
                "signal_date": signal_date,
                "execution_date": execution_date,
                "patterns": patterns,
                "entry_price": None,
                "exit_price": None,
                "fill_assumed": False,
                "reason": entry_features.get("reason", "next_bar_ohlcv_unavailable"),
            })
            continue

        entry = float(entry_features["open"])
        side = "long" if bullish else "short"
        stop = entry * (1.0 - stop_pct if side == "long" else 1.0 + stop_pct)
        target = entry * (1.0 + target_pct if side == "long" else 1.0 - target_pct)
        outcome: dict[str, object] = {
            "status": "open_no_exit",
            "signal_date": signal_date,
            "execution_date": execution_date,
            "patterns": patterns,
            "side": side,
            "entry_price": entry,
            "exit_price": None,
            "stop_price": stop,
            "target_price": target,
            "fill_assumed": True,
            "ambiguous": False,
            "execution_basis": "next_bar_open",
        }
        for holding_index in range(entry_index, len(prepared)):
            holding_candle = prepared[holding_index]
            holding_features = calculate_candle_features(holding_candle)
            if holding_features.get("status") != "available":
                outcome.update({
                    "status": "unavailable",
                    "fill_assumed": False,
                    "reason": holding_features.get("reason", "holding_bar_ohlcv_unavailable"),
                    "holding_bars": holding_index - entry_index + 1,
                })
                break

            high = float(holding_features["high"])
            low = float(holding_features["low"])
            open_price = float(holding_features["open"])
            holding_date = candles[holding_index].get("date", candles[holding_index].get("as_of_date"))
            # A bar that opens through the stop or target is filled at its open,
            # the first reachable price; the stop/target level itself never
            # traded in that bar (D9). The open precedes any intrabar move, so
            # this is not an ambiguous bar. Stop and target are on opposite
            # sides of the entry, so both cannot be breached at the open.
            gap_stop = open_price <= stop if side == "long" else open_price >= stop
            gap_target = open_price >= target if side == "long" else open_price <= target
            if gap_stop or gap_target:
                outcome.update({
                    "status": "closed",
                    "exit_date": holding_date,
                    "holding_bars": holding_index - entry_index + 1,
                    "exit_price": open_price,
                    "exit_reason": "stop" if gap_stop else "target",
                    "gap_fill": True,
                })
                break
            stop_hit = low <= stop if side == "long" else high >= stop
            target_hit = high >= target if side == "long" else low <= target
            if stop_hit and target_hit:
                outcome.update({
                    "status": "ambiguous",
                    "ambiguity_date": holding_date,
                    "holding_bars": holding_index - entry_index + 1,
                    "fill_assumed": False,
                    "ambiguous": True,
                    "ambiguity_reason": "stop_and_target_inside_same_bar",
                })
                break
            if stop_hit or target_hit:
                outcome.update({
                    "status": "closed",
                    "exit_date": holding_date,
                    "holding_bars": holding_index - entry_index + 1,
                    "exit_price": stop if stop_hit else target,
                    "exit_reason": "stop" if stop_hit else "target",
                })
                break
        else:
            outcome["holding_bars"] = len(prepared) - entry_index
        rows.append(outcome)

    ambiguous = sum(bool(row.get("ambiguous")) for row in rows)
    valid_candles = sum(calculate_candle_features(candle).get("status") == "available" for candle in candles)
    backtest_available = len(prepared) >= 2 and valid_candles >= 2
    for row in rows:
        row.setdefault("execution_basis", "next_bar_open")
        row["action"] = "none"
        row["execution_allowed"] = False
        row["action_authority"] = False
        row["simulation_only"] = True
    return {
        "status": "available" if backtest_available else "unavailable",
        "reason": None if backtest_available else "at_least_two_valid_ohlcv_observations_required",
        "execution_basis": "next_bar_open",
        "rows": rows,
        "backtest_count": len(rows),
        "ambiguity_count": ambiguous,
        "ambiguity_warning": (
            f"{ambiguous} same-bar stop/target ambiguity(ies); no ambiguous exit fill assumed."
            if ambiguous
            else "No same-bar stop/target ambiguity reported."
        ) if backtest_available else "Backtest unavailable; at least two valid OHLCV observations are required.",
        "simulation_only": True,
        "action_authority": False,
        "execution_allowed": False,
    }
