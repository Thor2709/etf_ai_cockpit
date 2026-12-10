"""Remediation 2026-12-09, work package WP08: statistical validity of the validation protocol.

Expected values come from the Rust oracles of the audit (``oracles/E/e_exact.rs``, ids OE-..), not
from the code under test. Task ids: T-E01a (E01-*, E07-2), T-E03a (E03-*), T-E04 (E04-*), T-E05a (E05-*, E07-3).
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from etf_cockpit.validation.protocol import ValidationSpec

SERIES_A = [0.021, -0.013, 0.034, 0.008, -0.027, 0.015, 0.042, -0.006, 0.019, -0.031, 0.027, 0.011]
SERIES_B = [0.030, 0.012, 0.025, 0.018, 0.004, 0.022, 0.035, 0.009, 0.027, 0.001, 0.031, 0.016]
SERIES_B2 = [value - 0.004 for value in SERIES_B]
SERIES_D = [0.004, -0.006, 0.009, 0.001, -0.008, 0.005, 0.007, -0.003, 0.002, -0.007, 0.006, 0.002]
SERIES_G = [0.010, 0.022, 0.004, 0.018, 0.027, 0.013, -0.004, 0.006, -0.009, 0.011, 0.019, 0.003]
SERIES_W = [0.01 * math.sin(0.55 * i) + 0.004 * (((7 * i) % 5) - 2) / 2 for i in range(24)]


def _spec(**changes: object) -> ValidationSpec:
    options: dict[str, object] = {"n_splits": 3, "test_size": 10, "final_test_size": 10, "horizon": 1}
    options.update(changes)
    return ValidationSpec(**options)  # type: ignore[arg-type]


# ----- T-E01a: one inference of a mean ------------------------------------------------------------

def test_e01_1_canonical_inference_matches_the_oracle() -> None:
    from etf_cockpit.validation.inference import mean_inference

    g = mean_inference(SERIES_G)
    assert g.status == "available" and g.observations == 12
    assert g.mean == pytest.approx(0.010000000000, abs=1e-9)
    assert g.autocorrelation == pytest.approx(0.167602996255, abs=1e-9)
    assert g.variance_factor == pytest.approx(1.402699662542, abs=1e-9)
    assert g.standard_error == pytest.approx(0.003638768293, abs=1e-9)
    assert g.degrees_of_freedom == pytest.approx(7.554931836, abs=1e-9)
    assert g.lower(0.95) == pytest.approx(0.003181495231, abs=1e-9)
    assert g.upper(0.95) == pytest.approx(0.016818504769, abs=1e-9)
    assert g.p_value() == pytest.approx(0.013267787561, abs=1e-8)
    a = mean_inference(SERIES_A)
    assert a.variance_factor == pytest.approx(1.0, abs=1e-12)
    assert a.degrees_of_freedom == pytest.approx(11.0, abs=1e-9)
    assert a.lower(0.95) == pytest.approx(-0.003696238200, abs=1e-9)


def test_e01_2_availability() -> None:
    from etf_cockpit.validation.inference import mean_inference

    short = mean_inference([0.01, 0.02, -0.01, 0.0, 0.03, 0.01, 0.02, -0.02])
    assert (short.status, short.reason) == ("unavailable", "at_least_9_observations_required")
    nan = mean_inference([0.01, 0.02, -0.01, 0.0, 0.03, 0.01, 0.02, -0.02, float("nan")])
    assert (nan.status, nan.reason) == ("unavailable", "non_finite_value")
    flat = mean_inference([0.01] * 9)
    assert (flat.status, flat.reason) == ("unavailable", "zero_variance")
    empty = mean_inference([])
    assert (empty.status, empty.reason) == ("unavailable", "at_least_9_observations_required")


def test_e01_3_paired_mean_inference_uses_non_overlapping_labels() -> None:
    from etf_cockpit.validation.inference import mean_inference
    from etf_cockpit.validation.protocol import _paired_mean_inference

    rng = np.random.default_rng(3)
    spec = _spec(horizon=20)
    short = _paired_mean_inference(rng.normal(0.001, 0.01, 120), spec, paired_with="baseline")
    assert short["status"] == "unavailable" and short["independent_observations"] == 6
    assert "lower_5" not in short and "p_value" not in short
    values = rng.normal(0.001, 0.01, 180)
    result = _paired_mean_inference(values, spec, paired_with="baseline")
    expected = mean_inference(values[::20])
    assert result["status"] == "available"
    assert result["observations"] == 180 and result["independent_observations"] == 9
    assert result["paired_with"] == "baseline"
    assert result["mean"] == pytest.approx(expected.mean)
    assert result["standard_error"] == pytest.approx(expected.standard_error)
    assert result["degrees_of_freedom"] == pytest.approx(expected.degrees_of_freedom)
    assert result["variance_factor"] == pytest.approx(expected.variance_factor)
    assert result["lower_5"] == pytest.approx(expected.lower(0.95))
    assert result["upper_95"] == pytest.approx(expected.upper(0.95))
    assert result["p_value"] == pytest.approx(expected.p_value())
    assert "repetitions" not in result and "block_size" not in result and "seed" not in result


def test_e01_4_autocorrelation_is_capped() -> None:
    from etf_cockpit.validation.inference import mean_inference

    w = mean_inference(SERIES_W)
    assert w.observations == 24
    assert w.autocorrelation == pytest.approx(0.7, abs=1e-12)
    assert w.variance_factor == pytest.approx(5.666666666667, abs=1e-9)
    assert w.degrees_of_freedom == pytest.approx(3.235294118, abs=1e-8)
    assert w.standard_error == pytest.approx(0.003746361832, abs=1e-8)
    assert w.lower(0.95) == pytest.approx(-0.008624540440, abs=1e-8)


def test_e01_5_calibration_on_short_ar1_series() -> None:
    from etf_cockpit.validation.inference import mean_inference

    rng = np.random.default_rng(20261209)
    sets, rows, warm = 4000, 27, 100
    noise = rng.standard_normal((sets, warm + rows))
    series = np.empty_like(noise)
    series[:, 0] = noise[:, 0]
    for column in range(1, warm + rows):
        series[:, column] = 0.3 * series[:, column - 1] + noise[:, column]
    rejections = sum(mean_inference(row).lower(0.95) > 0 for row in series[:, warm:])
    assert rejections / sets <= 0.075


def test_e01_6_overlapping_labels_calibration() -> None:
    from etf_cockpit.validation.protocol import _paired_mean_inference

    rng = np.random.default_rng(20261209)
    spec = _spec(horizon=20)
    sets = 2000
    rows = rng.standard_normal((sets, 519))
    sums = np.cumsum(rows, axis=1)
    padded = np.concatenate([np.zeros((sets, 1)), sums], axis=1)
    labels = padded[:, 20:] - padded[:, :-20]  # 500 labels, each the sum of 20 rows
    assert labels.shape == (sets, 500)
    rejections = 0
    for row in labels:
        result = _paired_mean_inference(row, spec, paired_with="baseline")
        rejections += result["status"] == "available" and result["lower_5"] > 0
    assert rejections / sets <= 0.065


def test_e07_2_the_interval_is_labelled_one_sided() -> None:
    from etf_cockpit.validation.protocol import _paired_mean_inference

    values = np.random.default_rng(5).normal(0.002, 0.01, 40)
    result = _paired_mean_inference(values, _spec(horizon=1), paired_with="baseline")
    assert result["status"] == "available"
    assert result["confidence_level"] == 0.95 and result["sidedness"] == "one_sided"
    assert result["upper_95"] - result["mean"] == pytest.approx(result["mean"] - result["lower_5"], abs=1e-12)


def test_e07_2_training_centre_text_names_the_one_sided_bound() -> None:
    import pandas as pd

    from etf_cockpit.app.pages import training_centre

    dates = pd.date_range("2025-01-01", periods=400)
    prices = pd.DataFrame({"date": dates, "etf_id": "AAA", "adjusted_close": [100 + index * 0.2 for index in range(400)]})
    panel = training_centre._validation_panel(None, prices)

    def texts(control: object):
        value = getattr(control, "value", None)
        if isinstance(value, str):
            yield value
        content = getattr(control, "content", None)
        if content is not None:
            yield from texts(content)
        for child in getattr(control, "controls", ()) or ():
            yield from texts(child)

    joined = "\n".join(texts(panel))
    assert "one-sided 95 % lower bound" in joined
    assert " CI " not in joined


def test_e01_protocol_version_is_v2() -> None:
    from etf_cockpit.validation.protocol import VALIDATION_PROTOCOL_VERSION

    assert VALIDATION_PROTOCOL_VERSION == "validation-protocol.v2"
