"""Remediation 2026-12-09, WP05: FX (T-B12, T-B13, T-B15, T-K04a)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from etf_cockpit.application import data_service
from etf_cockpit.core.config import load_config
from etf_cockpit.core.atomic_io import parquet_payload
from etf_cockpit.data.ecb_fx import commit_ecb_fx, parse_ecb_fx_csv
from etf_cockpit.data.fx_data import (
    EurRateBook,
    build_fx_rate_snapshot,
    commit_fx_import,
    eur_rate_book,
    fx_run_memo,
    load_fx_rates,
    prefer_ecb_rates,
    stamp_fx_availability,
    validate_fx_rates,
)
from etf_cockpit.data.providers import ProviderResult

_UTC = timezone.utc
_LIVE_TEXT = "FX rates with a live_ingestion basis need available_at equal to ingested_at."


def _row(day: date, pair: str, rate: float, **extra: object) -> dict[str, object]:
    return {"as_of_date": day, "pair": pair, "base_currency": pair[:3], "quote_currency": pair[4:], "rate": rate,
            "source": "yfinance", **extra}


# ---------------------------------------------------------------- T-B12


def _live(day: date, available: str, ingested: str) -> pd.DataFrame:
    return pd.DataFrame([_row(day, "USD/EUR", 0.9, ingested_at=pd.Timestamp(ingested), available_at=pd.Timestamp(available),
                              availability_basis="live_ingestion")])


def test_b12_1_a_live_row_cannot_claim_knowledge_before_it_was_fetched() -> None:
    frame = _live(date(2025, 12, 1), "2025-12-01T12:00Z", "2025-12-06T12:00Z")

    validation = validate_fx_rates(frame)
    book = EurRateBook(frame, known_by=datetime(2025, 12, 8, tzinfo=_UTC))

    assert not validation.ok and _LIVE_TEXT in validation.errors
    assert book.unavailable_reason == _LIVE_TEXT


def test_b12_2_a_live_row_with_equal_stamps_is_valid() -> None:
    frame = _live(date(2025, 12, 6), "2025-12-06T12:00Z", "2025-12-06T12:00Z")

    validation = validate_fx_rates(frame)
    book = EurRateBook(frame, known_by=datetime(2025, 12, 8, tzinfo=_UTC))

    assert validation.ok, validation.errors
    assert book.unavailable_reason is None


def test_b12_3_the_ecb_rate_replaces_a_live_row_and_the_replay_follows_the_publish_time(tmp_path: Path) -> None:
    day, previous = date(2026, 11, 6), date(2026, 11, 5)
    fetched = datetime(2026, 11, 8, 10, 0, tzinfo=_UTC)
    csv_header = "KEY,FREQ,CURRENCY,CURRENCY_DENOM,EXR_TYPE,EXR_SUFFIX,TIME_PERIOD,OBS_VALUE,OBS_STATUS\n"
    line = "EXR.D.USD.EUR.SP00.A,D,USD,EUR,SP00,A,{day},{value},A\n"
    ecb_previous = parse_ecb_fx_csv((csv_header + line.format(day=previous, value="1.2500")).encode(), fetched_at=fetched)
    yahoo = stamp_fx_availability(pd.DataFrame([_row(day, "USD/EUR", 0.80)]), ingested_at=datetime(2026, 11, 6, 12, 0, tzinfo=_UTC))
    path = tmp_path / "fx.parquet"
    pd.concat([ecb_previous, yahoo], ignore_index=True, sort=False).to_parquet(path, index=False)

    commit = commit_ecb_fx(
        parse_ecb_fx_csv((csv_header + line.format(day=day, value="1.2000")).encode(), fetched_at=fetched),
        clean_path=path, raw_dir=tmp_path / "raw", snapshots_dir=tmp_path / "snapshots",
    )
    store = load_fx_rates(path)

    def usd(when: datetime) -> float:
        return float(EurRateBook(store, known_by=when).series("USD", [day]).rates.iloc[0])

    assert usd(datetime(2026, 11, 6, 13, 0, tzinfo=_UTC)) == pytest.approx(1 / 1.25)
    assert usd(datetime(2026, 11, 6, 23, 59, 59, tzinfo=_UTC)) == pytest.approx(1 / 1.20)
    assert "yfinance" not in set(store["source"])
    assert "yfinance" in set(pd.read_parquet(commit.previous_snapshot_path)["source"])


def test_b12_4_an_ecb_row_stamped_before_its_publish_time_is_rejected() -> None:
    fetched = datetime(2026, 11, 8, 10, 0, tzinfo=_UTC)
    frame = pd.DataFrame([_row(date(2026, 11, 6), "EUR/USD", 1.2, source="ecb", ingested_at=pd.Timestamp(fetched),
                               available_at=pd.Timestamp("2026-11-06T14:00Z"), availability_basis="ecb_publication")])

    validation = validate_fx_rates(frame)

    assert not validation.ok
    assert any("before the ECB publish time" in error for error in validation.errors)


# ---------------------------------------------------------------- T-B13


def _stored(path: Path, rows: list[dict[str, object]]) -> None:
    stamp_fx_availability(pd.DataFrame(rows), ingested_at=datetime(2026, 11, 8, 10, 0, tzinfo=_UTC)).to_parquet(path, index=False)


def _import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, file_rows: list[dict[str, object]]) -> Path:
    clean = tmp_path / "clean" / "fx.parquet"

    def commit(result: ProviderResult):
        return commit_fx_import(result, clean_path=clean, raw_dir=tmp_path / "raw", snapshots_dir=tmp_path / "snapshots")

    monkeypatch.setattr(data_service, "load_fx_rates", lambda: load_fx_rates(clean))
    monkeypatch.setattr(data_service, "commit_fx_import", commit)
    source = tmp_path / "import.csv"
    pd.DataFrame(file_rows).drop(columns=["base_currency", "quote_currency"], errors="ignore").to_csv(source, index=False)
    data_service.DataService(load_config()).import_local_file(source, "fx", commit=True)
    return clean


def _two_months(tmp_path: Path) -> Path:
    clean = tmp_path / "clean" / "fx.parquet"
    clean.parent.mkdir(parents=True)
    _stored(clean, [_row(date(2026, 1, 15), "USD/EUR", 0.90), _row(date(2026, 2, 16), "USD/EUR", 0.91)])
    return clean


def _days(path: Path) -> list[tuple[str, float]]:
    stored = load_fx_rates(path)
    return sorted((str(pd.Timestamp(day).date()), round(float(rate), 6)) for day, rate in zip(stored["as_of_date"], stored["rate"]))


def test_b13_1_a_file_with_one_month_keeps_the_stored_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clean = _two_months(tmp_path)
    _import(tmp_path, monkeypatch, [{"as_of_date": "2026-03-16", "pair": "USD/EUR", "rate": 0.92, "source": "manual_import"}])

    assert [day for day, _ in _days(clean)] == ["2026-01-15", "2026-02-16", "2026-03-16"]
    assert list((tmp_path / "snapshots").glob("*.parquet"))


def test_b13_2_a_changed_row_in_the_file_replaces_the_stored_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clean = _two_months(tmp_path)
    _import(tmp_path, monkeypatch, [{"as_of_date": "2026-02-16", "pair": "USD/EUR", "rate": 0.95, "source": "manual_import"}])

    assert _days(clean) == [("2026-01-15", 0.90), ("2026-02-16", 0.95)]


def test_b13_3_a_file_that_contradicts_a_stored_inverse_pair_fails_and_the_store_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean = _two_months(tmp_path)
    before = clean.read_bytes()

    with pytest.raises(ValueError):
        _import(tmp_path, monkeypatch, [{"as_of_date": "2026-01-15", "pair": "EUR/USD", "rate": 2.0, "source": "manual_import"}])

    assert clean.read_bytes() == before


def _present_commit_ecb_fx(rows: pd.DataFrame, *, clean_path: Path, raw_dir: Path, snapshots_dir: Path):
    """The implementation of ``commit_ecb_fx`` before T-B13 (inline merge)."""

    stored = load_fx_rates(clean_path)
    if not stored.empty:
        new_keys = set(zip(rows["as_of_date"].astype(str), rows["pair"]))
        stored_keys = zip(pd.to_datetime(stored["as_of_date"]).dt.date.astype(str), stored["pair"])
        stored = stored.loc[[key not in new_keys for key in stored_keys]]
    merged = prefer_ecb_rates(pd.concat([stored, rows], ignore_index=True, sort=False))
    result = ProviderResult("ecb", "fx", "ok", f"Merged {len(rows)} ECB reference rates.", merged)
    return commit_fx_import(result, clean_path=clean_path, raw_dir=raw_dir, snapshots_dir=snapshots_dir)


def test_b13_4_commit_ecb_fx_output_is_unchanged(tmp_path: Path) -> None:
    fetched = datetime(2026, 11, 8, 10, 0, tzinfo=_UTC)
    content = (
        b"KEY,FREQ,CURRENCY,CURRENCY_DENOM,EXR_TYPE,EXR_SUFFIX,TIME_PERIOD,OBS_VALUE,OBS_STATUS\n"
        b"EXR.D.USD.EUR.SP00.A,D,USD,EUR,SP00,A,2026-01-05,1.1700,A\n"
        b"EXR.D.USD.EUR.SP00.A,D,USD,EUR,SP00,A,2026-11-06,1.1600,A\n"
    )
    outputs = []
    for name, commit in (("old", _present_commit_ecb_fx), ("new", commit_ecb_fx)):
        path = tmp_path / name / "fx.parquet"
        path.parent.mkdir()
        _stored(path, [_row(date(2026, 11, 5), "USD/EUR", 0.86), _row(date(2026, 11, 6), "USD/EUR", 0.87),
                       _row(date(2026, 11, 6), "CLP/EUR", 0.00098)])
        commit(parse_ecb_fx_csv(content, fetched_at=fetched), clean_path=path, raw_dir=tmp_path / name / "raw",
               snapshots_dir=tmp_path / name / "snapshots")
        outputs.append(path.read_bytes())

    assert outputs[0] == outputs[1]
    assert parquet_payload(load_fx_rates(tmp_path / "new" / "fx.parquet"))  # the stored file reads back


# ---------------------------------------------------------------- T-B15

_MON, _TUE, _FRI = date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 6)
_KNOWN = datetime(2026, 11, 20, tzinfo=_UTC)
_LONG_AGO = pd.Timestamp("2026-10-01T00:00Z")


def _quotes(rows: list[tuple[date, str, float]]) -> pd.DataFrame:
    return pd.DataFrame([_row(day, pair, rate, ingested_at=_LONG_AGO) for day, pair, rate in rows])


_B15_1 = [(_MON, "USD/EUR", 0.90), (_MON, "GBP/EUR", 1.15), (_TUE, "GBP/EUR", 1.16)]


def _read(rows: list[tuple[date, str, float]], currency: str, session: date) -> tuple[float, str | None]:
    series = EurRateBook(_quotes(rows), known_by=_KNOWN).series(currency, [session])
    return float(series.rates.iloc[0]), series.reasons.iloc[0]


def test_b15_1_a_currency_without_a_quote_today_reads_its_own_latest_day() -> None:
    assert _read(_B15_1, "USD", _TUE) == (0.90, None)
    assert _read(_B15_1, "GBP", _TUE) == (1.16, None)


def test_b15_2_a_quote_older_than_the_staleness_limit_is_unavailable() -> None:
    rate, reason = _read([(_MON, "USD/EUR", 0.90), (_FRI, "GBP/EUR", 1.16)], "USD", _FRI)

    assert pd.isna(rate)
    assert "latest USD FX quote 2026-11-02 is 4 business days older than 2026-11-06" in (reason or "")


def test_b15_3_contradictory_quotes_of_the_day_are_unavailable() -> None:
    rate, reason = _read([(_MON, "USD/EUR", 0.90), (_TUE, "USD/EUR", 0.90), (_TUE, "EUR/USD", 1.0)], "USD", _TUE)

    assert pd.isna(rate)
    assert "contradictory" in (reason or "")


def test_b15_4_a_cross_rate_uses_the_legs_of_one_day() -> None:
    rate, reason = _read([(_MON, "USD/EUR", 0.90), (_TUE, "USD/GBP", 0.78), (_TUE, "GBP/EUR", 1.16)], "USD", _TUE)

    assert reason is None and rate == pytest.approx(0.78 * 1.16, rel=1e-12)


def test_b15_5_the_run_memo_and_a_fresh_book_give_equal_rates() -> None:
    frame = _quotes(_B15_1)
    close = datetime(2026, 11, 3, 23, 59, 59, tzinfo=_UTC)
    fresh = EurRateBook(frame, known_by=close)
    with fx_run_memo(frame, known_by=close):
        memo = eur_rate_book(frame, known_by=close)
        for currency in ("USD", "GBP"):
            expected = fresh.series(currency, [_MON, _TUE])
            actual = memo.series(currency, [_MON, _TUE])
            assert actual.rates.equals(expected.rates)
            assert actual.reasons.equals(expected.reasons)
            assert actual.rates.notna().all()


# ---------------------------------------------------------------- T-K04a


def test_k04_1_the_snapshot_day_is_the_day_of_the_requested_currency() -> None:
    day, previous = date(2026, 11, 4), date(2026, 11, 3)
    frame = _quotes([(day, "USD/EUR", 0.90), (previous, "USD/EUR", 0.89), (previous, "NOK/EUR", 0.085)])
    frame["ingested_at"] = pd.Timestamp("2026-11-04T23:00Z")  # not before the quote day

    today = build_fx_rate_snapshot(frame, decision_time=date(2026, 11, 5))
    nok = build_fx_rate_snapshot(frame, decision_time=date(2026, 11, 5), currency="NOK")

    assert today.as_of_date == day and today.age_business_days == 1
    assert {rate.base_currency for rate in today.rates} == {"USD"}
    assert nok.available and nok.as_of_date == previous and nok.age_business_days == 2
    assert {(rate.base_currency, rate.rate) for rate in nok.rates} == {("USD", 0.89), ("NOK", 0.085)}
