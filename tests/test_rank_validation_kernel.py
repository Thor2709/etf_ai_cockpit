from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import json
import math

import numpy as np
import pandas as pd

from etf_cockpit.analysis.decision import rank_validation as rv
from etf_cockpit.analysis.decision.rank_validation import (
    RankReplayReport,
    _aware_timestamp,
    _date_value,
    _finite,
    _finite_or,
    _true_flag,
    evaluate_rank_validation,
    load_rank_validation_policy,
    rank_validation_metrics,
)
from etf_cockpit.validation.inference import mean_inference


def _oracle_forward_return(prices, instrument_id, cutoff, holding_period_sessions, *, target_session=None):
    """Independent point-in-time oracle for entries and stamped outcomes."""
    if target_session is None:
        all_sessions = sorted(
            value
            for value in (prices["_date"] if "_date" in prices else prices["date"].map(_date_value)).dropna().unique()
            if value > cutoff.date()
        )
        if len(all_sessions) >= holding_period_sessions:
            target_session = all_sessions[holding_period_sessions - 1]
    frame = prices.loc[prices["instrument_id"].astype(str).eq(instrument_id)].copy()
    frame["_known"] = frame["known_at"].map(_aware_timestamp)
    if "_date" not in frame:
        frame["_date"] = frame["date"].map(_date_value)
    frame["_close"] = pd.to_numeric(frame["adjusted_close"], errors="coerce")
    frame = frame.loc[frame["_date"].notna()]
    frame = frame.sort_values(["_date", "_known"], kind="stable")
    entry_rows = frame.loc[
        frame["_date"].map(lambda value: value <= cutoff.date())
        & frame["_known"].notna()
        & frame["_known"].le(cutoff)
    ]
    if entry_rows.empty:
        return None, "entry_price_unavailable_at_decision_time"
    entry_date = entry_rows["_date"].max()
    entry_candidates = entry_rows.loc[entry_rows["_date"].eq(entry_date)]
    latest = entry_candidates.loc[entry_candidates["_known"].eq(entry_candidates["_known"].max()), "_close"]
    if latest.nunique(dropna=False) != 1:
        return None, "entry_price_ambiguous"
    entry = float(latest.iloc[0])
    if not math.isfinite(entry) or entry <= 0:
        return None, "entry_price_unavailable_at_decision_time"
    if target_session is None:
        return None, "forward_price_window_not_matured"
    outcomes = frame.loc[frame["_date"].map(lambda value: cutoff.date() < value <= target_session) & frame["_known"].notna()]
    selected = []
    for _, day in outcomes.groupby("_date"):
        latest = day.loc[day["_known"].eq(day["_known"].max())]
        evidence = [column for column in ("_close", "delisted", "delisting_return") if column in latest]
        if len(latest[evidence].drop_duplicates()) != 1:
            return None, "forward_price_evidence_ambiguous"
        selected.append(latest.iloc[[-1]])
    future = pd.concat(selected) if selected else outcomes
    delisted = future.loc[future["delisted"].map(_true_flag)] if "delisted" in future.columns else future.iloc[0:0]
    if not delisted.empty:
        terminal_rows = delisted.loc[delisted["_date"].eq(delisted["_date"].min())]
        reported_return = (
            terminal_rows.iloc[-1]["delisting_return"] if "delisting_return" in terminal_rows and len(terminal_rows) else math.nan
        )
        # T-K16 (AUD-026.a, AUD-026.b): for every caller only a reported total loss (-1) is a verified payoff
        if pd.isna(reported_return):
            return None, "delisting_terminal_payoff_unverified"
        terminal_return = _finite_or(reported_return, math.nan)
        if not math.isfinite(terminal_return) or terminal_return < -1:
            return None, "delisting_terminal_return_invalid"
        if terminal_return != -1.0:
            return None, "delisting_return_holding_period_basis_unverified"
        return terminal_return, "available_delisting_return"
    target = future.loc[future["_date"].eq(target_session)]
    if len(target) != 1 or not _finite(target.iloc[0]["_close"]) or float(target.iloc[0]["_close"]) <= 0:
        return None, "target_price_unavailable"
    return float(target.iloc[0]["_close"]) / entry - 1.0, "available"


def test_forward_return_uses_latest_known_entry_revision_and_stamped_exit() -> None:
    entry = date(2024, 1, 2)
    target = date(2024, 1, 4)
    first = pd.Timestamp("2024-01-02T22:00:00Z")
    revision = pd.Timestamp("2024-01-03T14:00:00Z")
    exit_stamp = pd.Timestamp("2024-01-04T22:00:00Z")
    rows = pd.DataFrame({
        "instrument_id": "A",
        "date": [entry, entry, target],
        "known_at": [first, revision, exit_stamp],
        "adjusted_close": [100.0, 110.0, 121.0],
    })
    cutoffs = [first, revision]
    assert rv._forward_returns(rows, cutoffs, [target, target]) == [
        (121.0 / 100.0 - 1.0, "available"), (121.0 / 110.0 - 1.0, "available"),
    ]
    revised = rows.copy()
    revised.loc[1, "adjusted_close"] = 0.0
    assert rv._forward_returns(revised, [revision], [target]) == [(None, "entry_price_unavailable_at_decision_time")]
    revised["adjusted_close"] = pd.array([100.0, pd.NA, 121.0], dtype="Float64")
    assert rv._forward_returns(revised, [revision], [target]) == [(None, "entry_price_unavailable_at_decision_time")]
    revised = rows.iloc[[0, 2]].copy()
    revised.loc[2, "known_at"] = pd.NaT
    assert rv._forward_returns(revised, [revision], [target]) == [(None, "target_price_unavailable")]
    assert rv._forward_return(rows, "A", revision, 1, target_session=target, outcome_known_by=revision) == (
        None, "target_price_unavailable",
    )


def test_forward_return_accepts_identical_ties_and_rejects_conflicting_ones() -> None:
    first = pd.Timestamp("2024-01-02T22:00:00Z")
    end = pd.Timestamp("2024-01-04T22:00:00Z")
    rows = pd.DataFrame({
        "instrument_id": "A", "date": [first.date(), end.date()],
        "known_at": [first, end], "adjusted_close": [100.0, 121.0],
    })
    duplicates = pd.concat([rows, rows], ignore_index=True)
    assert rv._forward_returns(duplicates, [first], [end.date()]) == [(121.0 / 100.0 - 1.0, "available")]
    duplicates.loc[2, "adjusted_close"] = 99.0
    assert rv._forward_returns(duplicates, [first], [end.date()]) == [(None, "entry_price_ambiguous")]
    duplicates.loc[2, "adjusted_close"] = 100.0
    duplicates.loc[3, "adjusted_close"] = 122.0
    assert rv._forward_returns(duplicates, [first], [end.date()]) == [(None, "forward_price_evidence_ambiguous")]


def test_eur_forward_returns_withhold_unqualified_delisting_payoffs() -> None:
    first = pd.Timestamp("2024-01-02T22:00:00Z")
    last = pd.Timestamp("2024-01-04T22:00:00Z")
    rows = pd.DataFrame({
        "instrument_id": "A", "date": [first.date(), last.date()], "known_at": [first, last],
        "currency": "EUR", "adjusted_close": [100.0, 50.0], "delisted": [False, True],
        "delisting_return": [math.nan, -0.2],
    })

    def outcomes(frame):
        return rv._forward_returns(frame, [first], [last.date()], price_multiplier=lambda *_: 1.0)

    for terminal_return, result in (
        (-0.2, (None, "delisting_return_holding_period_basis_unverified")),
        (math.nan, (None, "delisting_terminal_payoff_unverified")),
        (-1.0, (-1.0, "available_delisting_return")),
        (-1.2, (None, "delisting_terminal_return_invalid")),
    ):
        rows.loc[1, "delisting_return"] = terminal_return
        assert outcomes(rows) == [result]
        assert outcomes(pd.concat([rows, rows], ignore_index=True)) == [result]


def test_fundamental_replay_expires_each_score_from_its_own_reporting_date() -> None:
    prices = pd.DataFrame({
        "instrument_id": ["A", "A"], "known_at": ["2025-02-01T23:59:59Z", "2025-02-02T00:00:00Z"],
    })
    fundamentals = pd.DataFrame([{
        "instrument_id": "A", "effective_at": "2025-01-30", "known_at": "2025-01-31T00:00:00Z",
        "quality": 0.8, "quality_as_of": "2025-01-01", "value": 0.6,
    }])
    result = rv.attach_fundamental_evidence(prices, fundamentals, ("quality", "value"), max_age_days=31)
    assert result["quality"].iloc[0] == 0.8
    assert pd.isna(result["quality"].iloc[1])
    assert result["value"].tolist() == [0.6, 0.6]


def _messy_prices(seed: int) -> pd.DataFrame:
    """Prices with revisions, unknown and late knowledge times, bad closes, delistings and missing sessions."""
    rng = np.random.default_rng(seed)
    sessions = pd.bdate_range("2024-01-01", periods=30).date
    rows = []
    for instrument in ("A", "B", "C", "D"):
        close = 100.0
        delist_at = int(rng.integers(5, 40)) if instrument in {"B", "C", "D"} else 99
        for position, day in enumerate(sessions):
            if rng.random() < 0.08:  # a missing session for this instrument
                continue
            close *= 1.0 + rng.normal(0.0, 0.02)
            known = datetime(day.year, day.month, day.day, 22, tzinfo=timezone.utc)
            value = close
            draw = rng.random()
            if draw < 0.04:
                value = math.nan
            elif draw < 0.06:
                value = -1.0 if rng.random() < 0.5 else 0.0
            elif draw < 0.08:
                known = None
            elif draw < 0.10:
                known = known + timedelta(days=3)  # first published late
            row = {"instrument_id": instrument, "date": day, "known_at": known, "adjusted_close": value,
                   "delisted": position >= delist_at, "delisting_return": math.nan}
            if position == delist_at:
                # T-K16 (AUD-026.a): B reports a total loss, the only verified payoff (was -0.4)
                row["delisting_return"] = {"B": -1.0, "C": math.nan, "D": -2.0}[instrument]
                if instrument == "C" and rng.random() < 0.5:
                    row["adjusted_close"] = math.nan
            rows.append(row)
            if rng.random() < 0.06:  # a revision of the same session, known later
                rows.append(dict(row, known_at=known + timedelta(days=2) if known else None,
                                 adjusted_close=value * 1.001 if _finite(value) else value))
            if rng.random() < 0.03:  # equivalent rows at the same stamp
                rows.append(dict(row))
    frame = pd.DataFrame(rows).sample(frac=1.0, random_state=seed).reset_index(drop=True)
    return frame


def test_forward_return_matches_the_per_row_oracle_on_messy_prices() -> None:
    checked = 0
    for seed in range(4):
        prices = _messy_prices(seed)
        sessions = sorted(prices["date"].unique())
        for day in sessions[::3]:
            for hour in (21, 23):
                cutoff = pd.Timestamp(datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc))
                for instrument in ("A", "B", "C", "D", "MISSING"):
                    for holding in (1, 3, 8):
                        expected = _oracle_forward_return(prices, instrument, cutoff, holding)
                        assert rv._forward_return(prices, instrument, cutoff, holding) == expected
                        checked += 1
    assert checked == 4 * 10 * 2 * 5 * 3


def test_replay_forward_outcomes_match_the_oracle_for_all_cutoffs_at_once() -> None:
    prices = _messy_prices(11)
    prices["_known_at"] = prices["known_at"].map(_aware_timestamp)
    prices["_date"] = prices["date"].map(_date_value)
    sessions = sorted(prices["_date"].unique())
    cutoffs = [pd.Timestamp(datetime(d.year, d.month, d.day, 23, tzinfo=timezone.utc)) for d in sessions]
    targets = [sessions[i + 2] if i + 2 < len(sessions) else None for i in range(len(sessions))]
    statuses = set()
    for instrument in ("A", "B", "C", "D"):
        frame = prices.loc[prices["instrument_id"].eq(instrument)]
        batch = rv._forward_returns(frame, cutoffs, targets)
        expected = [_oracle_forward_return(prices, instrument, c, 3, target_session=t) for c, t in zip(cutoffs, targets)]
        assert batch == expected
        statuses.update(status for _, status in expected)
    assert {"available", "entry_price_unavailable_at_decision_time", "forward_price_window_not_matured",
            "available_delisting_return", "delisting_terminal_payoff_unverified"} <= statuses  # T-K16: C reports nothing


def _ic_rows(dates: int) -> pd.DataFrame:
    rng = np.random.default_rng(3)
    rows = []
    for position in range(dates):
        day = date(2024, 1, 1) + timedelta(days=position)
        decision_time = f"{day.isoformat()}T23:59:59Z"
        for index in range(6):
            sector = "A" if index < 3 else "B"
            rows.append({
                "decision_time": decision_time, "decision_date": day.isoformat(), "instrument_id": f"{sector}{index % 3}",
                "ranker": "QV", "score": float(index), "net_return": float(rng.normal(0.01 * index, 0.05)),
                "benchmark_net_return": 0.001, "cash_net_return": 0.0001, "round_trip_cost_bps": 10.0,
                "sector": sector, "size_bucket": sector, "forward_window_end": (day + timedelta(days=1)).isoformat(),
            })
    return pd.DataFrame(rows)


def test_rank_metrics_report_the_minimum_detectable_ic_and_an_interval_from_one_inference() -> None:
    # Non-overlapping labels: 12 decisions with a 1-session holding period (REAUDIT-008).
    # T-E08 (IT-015, IT-016): the t value, the MDE and the interval come from the one inference of rule E-0.
    policy = replace(load_rank_validation_policy(), minimum_universe_support=2, top_n=1, bottom_n=1, holding_period_sessions=1)
    metrics = rank_validation_metrics(_ic_rows(12), "QV", policy=policy)
    ic = [item["rank_ic"] for item in metrics["per_decision"]]
    inference = mean_inference(ic)
    assert metrics["rank_ic_mde"] == inference.minimum_detectable_effect(power=0.8, critical=policy.significance_t)
    interval = metrics["rank_ic_ci"]
    assert interval["status"] == "available" and interval["mean"] == inference.mean
    assert interval["lower_5"] == inference.lower(0.95) and interval["upper_95"] == inference.upper(0.95)
    assert interval["lower_5"] <= metrics["rank_ic_mean"] <= interval["upper_95"]


def test_rank_ic_interval_uses_only_non_overlapping_decisions_of_overlapping_returns() -> None:
    # T-E08 (IT-015, CONSOL-068): was a block bootstrap with blocks over the holding period; now one decision in
    # `stride` is used, so the interval is wider than the one on all overlapping decisions.
    frame = _ic_rows(150)
    day = pd.to_datetime(frame["decision_date"])
    regime = np.where(((day - day.min()).dt.days // 15) % 2 == 0, 1.0, -1.0)  # IC sign persists for 15 dates
    frame["net_return"] = regime * frame["score"] * 0.01 + frame["net_return"] * 0.1
    policy = replace(load_rank_validation_policy(), minimum_universe_support=2, top_n=1, bottom_n=1, holding_period_sessions=15)
    metrics = rank_validation_metrics(frame, "QV", policy=policy)
    interval = metrics["rank_ic_ci"]
    every = mean_inference([item["rank_ic"] for item in metrics["per_decision"]])
    assert metrics["t_stat_stride"] == policy.holding_period_sessions and metrics["overlap_basis"] == "calendar_approximation"
    assert interval["status"] == "available"
    assert interval["upper_95"] - interval["lower_5"] > every.upper(0.95) - every.lower(0.95)


def test_validation_is_underpowered_when_only_the_decision_count_is_short(monkeypatch) -> None:
    monkeypatch.setattr(rv, "_factor_attribution", lambda *args: {"status": "available", "factors": []})
    # T-E08 (IT-016): the MDE needs at least 9 values, so the holdout has 10 decisions (was 2) and the
    # 1-session holding period keeps every decision (stride 1).
    replay = RankReplayReport(
        rows=_ic_rows(30), status="complete", insufficient_decision_times=(), config_hashes={}, config_versions={},
        pit_availability={"complete": True, "coverage_fraction": 1.0},
    )
    base = replace(load_rank_validation_policy(), holding_period_sessions=1)
    holdout = [f"2024-01-{day}T23:59:59Z" for day in range(21, 31)]
    short = evaluate_rank_validation(replay, holdout_decision_times=holdout, prices=pd.DataFrame(),
                                     policy=replace(base, minimum_decision_dates=12, minimum_universe_support=2,
                                                       top_n=1, bottom_n=1, minimum_group_support=1))
    enough = evaluate_rank_validation(replay, holdout_decision_times=holdout, prices=pd.DataFrame(),
                                      policy=replace(base, minimum_decision_dates=10, minimum_universe_support=2,
                                                        top_n=1, bottom_n=1, minimum_group_support=1))
    assert enough.status == "available"
    assert short.status == "underpowered"
    assert short.holdout["QV"]["rank_ic_mde"] is not None


def _oracle_momentum_risk_evidence(prices, decision_times):
    """The per-cutoff pandas rule of main 4e325c34: the parity oracle of ``price_momentum_risk_evidence``."""
    from etf_cockpit.features.momentum import momentum
    from etf_cockpit.features.returns import daily_log_returns
    from etf_cockpit.features.volatility import realised_volatility

    columns = ["instrument_id", "effective_at", "known_at", "quality_score", "value_score",
               "v3_score", "momentum_score", "risk_score", "momentum_raw", "volatility_raw"]
    skipped = {}
    frame = prices.copy()
    frame["_date"] = frame["date"].map(_date_value)
    frame["_known"] = frame["known_at"].map(_aware_timestamp)
    frame["_close"] = pd.to_numeric(frame["adjusted_close"], errors="coerce")
    frame = frame.loc[frame["_date"].notna() & frame["_known"].notna()]
    needed = rv.lookback_sessions_required()
    records = []
    for cutoff in rv._decision_times(decision_times):
        text = cutoff.isoformat().replace("+00:00", "Z")
        known = frame.loc[frame["_known"].le(cutoff) & frame["_date"].map(lambda value: value <= cutoff.date())]
        cross, reasons = [], {}
        for instrument, group in known.groupby(known["instrument_id"].astype(str), sort=True):
            series = rv._latest_price_rows(group)
            if series is None:
                reasons[str(instrument)] = "conflicting_price_rows"
                continue
            if not series["_close"].gt(0).all():
                reasons[str(instrument)] = "invalid_price_rows"
                continue
            if len(series) < needed:
                reasons[str(instrument)] = "insufficient_price_history"
                continue
            if (cutoff.date() - series["_date"].iloc[-1]).days > rv._MAX_PRICE_STALENESS_DAYS:
                reasons[str(instrument)] = "stale_last_close"
                continue
            close = series.set_index("_date")["_close"].astype(float)
            moves = [float(momentum(close, horizon).iloc[-1]) for horizon in rv._MOMENTUM_HORIZONS]
            vol = float(realised_volatility(daily_log_returns(close), rv._RISK_WINDOW_SESSIONS).iloc[-1])
            if not all(math.isfinite(item) for item in (*moves, vol)):
                reasons[str(instrument)] = "non_finite_indicator"
                continue
            cross.append({"instrument_id": str(instrument),
                          "momentum_raw": math.fsum(w * m for w, m in zip(rv._MOMENTUM_WEIGHTS, moves)),
                          "volatility_raw": vol})
        if reasons:
            skipped[text] = reasons
        if not cross and not reasons:
            continue
        block = pd.DataFrame(cross, columns=["instrument_id", "momentum_raw", "volatility_raw"])
        block["momentum_score"] = block["momentum_raw"].rank(method="average", pct=True)
        block["risk_score"] = 1.0 - block["volatility_raw"].rank(method="average", pct=True) + 1.0 / max(len(block), 1)
        # T-X04 (X-04): an instrument with a reason at this cut-off gets a row without scores, after the scored rows
        for instrument in sorted(reasons):
            block.loc[len(block), "instrument_id"] = instrument
        block["effective_at"] = text
        block["known_at"] = text
        block["quality_score"] = float("nan")
        block["value_score"] = float("nan")
        block["v3_score"] = float("nan")
        records.extend(block.to_dict("records"))
    return pd.DataFrame.from_records(records, columns=columns), skipped


def _momentum_prices(seed: int) -> pd.DataFrame:
    """Session-close stamps (monotone) plus revisions, late stamps, gaps, bad closes, short and stale histories."""
    rng = np.random.default_rng(seed)
    sessions = pd.bdate_range("2023-01-02", periods=320).date
    rows = []
    for item in range(15):
        name = f"I{item:02d}"
        days = sessions[:150] if name == "I01" else sessions[:290] if name == "I02" else sessions
        close = 100.0 * np.exp(np.cumsum(rng.normal(0.0003, 0.012, size=len(days))))
        for position, day in enumerate(days):
            if name == "I03" and rng.random() < 0.1:  # gaps
                continue
            known = f"{day.isoformat()}T23:59:59{'.000000001' if name == 'I14' else ''}Z"  # I14: 1 ns after the cut-off
            value = float(close[position])
            if name == "I04" and position == 250:
                value = 0.0
            if name == "I05" and position == 200:
                value = math.nan
            if name == "I06" and position == 280:
                known = f"{sessions[position + 4].isoformat()}T23:59:59Z"  # published late: not a prefix
            if name == "I07" and position == 270:
                known = None
            rows.append({"instrument_id": name, "date": day, "known_at": known, "adjusted_close": value})
            if name == "I08" and position == 260:  # a revision known two sessions later
                rows.append({"instrument_id": name, "date": day, "known_at": f"{sessions[position + 2].isoformat()}T23:59:59Z",
                             "adjusted_close": value * 1.01})
            if name == "I09" and position == 240:  # an agreeing tied duplicate
                rows.append(dict(rows[-1]))
            if name == "I10" and position == 300:  # a conflicting tied duplicate
                rows.append(dict(rows[-1], adjusted_close=value * 1.02))
    rows.append({"instrument_id": "I11", "date": "not a date", "known_at": "2023-01-02T23:59:59Z", "adjusted_close": 1.0})
    rows.append({"instrument_id": "I12", "date": sessions[5], "known_at": "2023-01-02T23:59:59", "adjusted_close": 1.0})
    return pd.DataFrame(rows).sample(frac=1.0, random_state=seed).reset_index(drop=True)


def test_momentum_risk_evidence_matches_the_per_cutoff_oracle() -> None:
    sessions = pd.bdate_range("2023-01-02", periods=320).date
    times = [f"{day.isoformat()}T{hour}Z" for day in sessions[170::6] for hour in ("21:00:00", "23:59:59")]
    reasons = set()
    for seed in range(3):
        prices = _momentum_prices(seed)
        evidence, skipped = rv.price_momentum_risk_evidence(prices, times)
        expected, expected_skipped = _oracle_momentum_risk_evidence(prices, times)
        pd.testing.assert_frame_equal(evidence, expected, check_exact=True)
        assert json.dumps(skipped) == json.dumps(expected_skipped)  # same reasons in the same order
        reasons.update(reason for item in expected_skipped.values() for reason in item.values())
    assert reasons == {"insufficient_price_history", "stale_last_close", "invalid_price_rows", "conflicting_price_rows"}


def test_momentum_risk_kernel_statuses_and_entry_rows() -> None:
    import etf_kernels

    # ids: 0 monotone, 1 revision (two rows for day 3), 2 a bad close at day 2, 3 short and stale
    day = np.array([1, 2, 3, 4, 5, 1, 2, 3, 3, 1, 2, 3, 4, 1, 2], dtype=np.int64)
    known = np.array([10, 20, 30, 40, 50, 10, 20, 30, 45, 10, 20, 30, 40, 10, 20], dtype=np.int64)
    close = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 1.0, 2.0, 3.0, 3.5, 1.0, 0.0, 3.0, 4.0, 1.0, 2.0])
    offsets = np.array([0, 5, 9, 13, 15], dtype=np.int64)
    cut_day = np.array([0, 3, 5, 20], dtype=np.int64)
    cut_stamp = np.array([5, 35, 55, 200], dtype=np.int64)
    rows, status = etf_kernels.momentum_risk_at_cutoffs(day, known, close, offsets, cut_day, cut_stamp, 3, 7)
    # 0 ok, 1 no known row, 2 not a prefix (today's path), 3 invalid, 4 short, 5 stale
    assert status.tolist() == [[1, 0, 0, 5], [2, 2, 2, 2], [1, 3, 3, 3], [1, 4, 4, 4]]
    assert rows.tolist() == [[-1, 2, 4, -1], [-1, -1, -1, -1], [-1, -1, -1, -1], [-1, -1, -1, -1]]
