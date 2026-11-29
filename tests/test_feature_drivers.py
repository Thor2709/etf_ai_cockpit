from __future__ import annotations

import pandas as pd

from etf_cockpit.signals.feature_drivers import build_feature_drivers


def test_feature_drivers_cover_positive_negative_missing_and_low_authority() -> None:
    scores = pd.DataFrame({"instrument_id": ["A", "A"], "component": ["momentum", "quality"], "normalised_score_10": [8.0, None], "authority": ["vendor", "low"], "why": ["positive", "missing"]})
    drivers = build_feature_drivers(scores)
    assert {"instrument_id", "component", "direction", "driver_text"} <= set(drivers.columns)
    assert set(drivers["direction"]) == {"positive", "missing"}


def test_feature_drivers_emit_required_schema_and_classify_stale_partial_rows() -> None:
    scores = pd.DataFrame(
        {
            "instrument_id": ["A", "A", "A"],
            "component": ["momentum", "quality", "forecast"],
            "raw_metric": [0.8, None, 0.1],
            "normalised_score_10": [8.0, None, 5.0],
            "authority": ["high", "low", "medium"],
            "source_id": ["yfinance:prices", "", "model:baseline"],
            "why": ["positive", "missing", "partial"],
            "freshness_status": ["ok", "stale_block", "partial"],
            "as_of_date": ["2026-07-10", "2026-06-01", ""],
        }
    )

    drivers = build_feature_drivers(scores)

    required = {
        "instrument", "component", "raw_metric", "normalised_score", "direction",
        "authority", "driver_text", "source_dataset", "as_of_date", "freshness_status",
    }
    assert required <= set(drivers.columns)
    assert set(drivers["direction"]) == {"positive", "missing", "mixed"}
    assert "low_authority" in set(drivers["authority_classification"])
    assert "stale" in set(drivers["freshness_classification"])
    assert drivers["execution_allowed"].eq(False).all()


def test_canonical_time_parses_checked_strings_with_a_fixed_format_and_same_values(monkeypatch) -> None:
    from pandas.core.tools import datetimes

    from etf_cockpit.signals.feature_drivers import _parse_canonical_time

    cases = [
        "2026-08-07", "0001-01-01", "2026-08-07T23:59:59Z", "2026-08-07T23:59Z",
        "2026-08-07T23:59:59.123456789+05:30", "2026-08-07T10:00-01:00", "2026-02-30T10:00Z",
        "2026-08-07T25:00Z", "9999-12-31T23:59:59Z", "2026-08-07T10:00+24:00",
    ]
    expected = {}
    for text in cases:
        reference = pd.to_datetime(text, errors="coerce", utc=True)
        expected[text] = None if pd.isna(reference) else reference
    guesses: list[object] = []
    real_guess = datetimes._guess_datetime_format_for_array
    monkeypatch.setattr(datetimes, "_guess_datetime_format_for_array", lambda *a, **k: guesses.append(a) or real_guess(*a, **k))

    for text in cases:
        parsed = _parse_canonical_time(text)
        assert (parsed is None) == (expected[text] is None), text
        if parsed is not None:
            assert parsed == expected[text] and str(parsed.tz) == "UTC" and parsed.unit == expected[text].unit, text
    assert _parse_canonical_time("2026-08-07", end_of_day=True) == pd.Timestamp("2026-08-07T23:59:59.999999999Z")
    assert guesses == []
