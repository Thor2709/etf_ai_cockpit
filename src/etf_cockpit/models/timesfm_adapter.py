from __future__ import annotations

import json
from datetime import date
from importlib.util import find_spec
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from etf_cockpit.core.config import ModelRuntimeConfig
from etf_cockpit.core.paths import ROOT
from etf_cockpit.core.types import ForecastResult
from etf_cockpit.features.returns import daily_log_returns
from etf_cockpit.models.distribution_store import (
    QUANTILE_METHOD_DECILES,
    QUANTILE_METHOD_NORMAL,
    complete_return_quantiles,
    derived_quantile_columns,
    history_coverage_ratio,
)


WEIGHT_SUFFIXES = (".safetensors", ".bin", ".pt", ".pth", ".ckpt")


class TimesFMAdapter:
    model_name = "timesfm"
    model_version = "timesfm_2_5_optional"

    def __init__(self, config: ModelRuntimeConfig):
        self.config = config
        self._model: Any = None
        self._runtime_backend: str | None = None

    def is_available(self) -> bool:
        if not self.config.enabled or self.config.mode == "disabled":
            return False
        if self.config.mode == "mock":
            return True
        if self._checkpoint_reference() is None:
            return False
        return self._backend_available() is not None

    def load_model(self) -> None:
        if not self.is_available():
            raise RuntimeError("TimesFM unavailable - using baselines only.")
        if self.config.mode == "mock":
            self._model = "mock"
            self._runtime_backend = "mock"
            return
        backend = self._backend_available()
        checkpoint = self._checkpoint_reference()
        if backend is None or checkpoint is None:
            raise RuntimeError("TimesFM runtime package or checkpoint is missing.")
        if backend == "transformers":
            self._load_transformers_model(checkpoint)
        elif backend == "timesfm":
            self._load_timesfm_package_model(checkpoint)
        else:
            raise RuntimeError(f"Unsupported TimesFM backend: {backend}")

    def forecast_series(
        self,
        series: pd.Series,
        horizons: list[int],
        *,
        etf_id: str = "UNKNOWN",
        forecast_date: date | None = None,
        run_id: str = "manual",
    ) -> list[ForecastResult]:
        forecast_date = forecast_date or pd.to_datetime(series.index.max()).date()
        if not self.is_available():
            return self._status_results(
                horizons,
                etf_id=etf_id,
                forecast_date=forecast_date,
                run_id=run_id,
                status="unavailable",
                message="TimesFM disabled or compatible package/checkpoint missing.",
            )
        series = series.loc[pd.to_datetime(series.index).date <= forecast_date].sort_index()
        if self.config.mode == "mock":
            return self._mock_forecast(series, horizons, etf_id=etf_id, forecast_date=forecast_date, run_id=run_id)
        try:
            _trim_to_complete_patches(_clean_positive_series(series), self._patch_length())
            if self._model is None:
                self.load_model()
            if self._runtime_backend == "timesfm":
                return self._forecast_with_timesfm_package(series, horizons, etf_id=etf_id, forecast_date=forecast_date, run_id=run_id)
            return self._forecast_with_transformers(series, horizons, etf_id=etf_id, forecast_date=forecast_date, run_id=run_id)
        except Exception as exc:
            return self._status_results(
                horizons,
                etf_id=etf_id,
                forecast_date=forecast_date,
                run_id=run_id,
                status="unavailable" if isinstance(exc, ValueError) else "failed",
                message=f"TimesFM live forecast failed: {type(exc).__name__}: {exc}",
            )

    def unload_model(self) -> None:
        self._model = None
        self._runtime_backend = None

    def _backend_available(self) -> str | None:
        backend = self.config.backend.lower()
        if backend in {"auto", "transformers"}:
            try:
                module = __import__("transformers", fromlist=["TimesFm2_5ModelForPrediction"])
                if hasattr(module, "TimesFm2_5ModelForPrediction"):
                    return "transformers"
            except Exception:
                if backend == "transformers":
                    return None
        if backend in {"auto", "timesfm", "official"}:
            try:
                module = __import__("timesfm")
                if hasattr(module, "TimesFM_2p5_200M_torch"):
                    return "timesfm"
            except Exception:
                return None
        return None

    def _checkpoint_reference(self) -> str | None:
        local_path = self._local_model_path()
        if local_path is not None and _is_compatible_local_checkpoint(local_path, self.config.backend):
            return str(local_path)
        if self.config.allow_remote_download and not self.config.local_files_only and self.config.hf_repo_id:
            return self.config.hf_repo_id
        return None

    def _local_model_path(self) -> Path | None:
        if not self.config.model_path:
            return None
        path = Path(self.config.model_path)
        return path if path.is_absolute() else ROOT / path

    def _load_transformers_model(self, checkpoint: str) -> None:
        module = __import__("transformers", fromlist=["TimesFm2_5ModelForPrediction"])
        cls = module.TimesFm2_5ModelForPrediction
        kwargs: dict[str, Any] = {"local_files_only": self.config.local_files_only}
        device = self.config.device
        if device == "auto" or (device.startswith("cuda") and not _torch_cuda_available()):
            device = "cuda" if _torch_cuda_available() else "cpu"
        self._model = cls.from_pretrained(checkpoint, **kwargs).to(device).eval()
        self._runtime_backend = "transformers"

    def _load_timesfm_package_model(self, checkpoint: str) -> None:
        timesfm = __import__("timesfm")
        checkpoint_path = Path(checkpoint)
        if checkpoint_path.is_file():
            model = timesfm.TimesFM_2p5_200M_torch(torch_compile=self.config.torch_compile)
            model.load_checkpoint(str(checkpoint_path), torch_compile=self.config.torch_compile)
        else:
            model = timesfm.TimesFM_2p5_200M_torch.from_pretrained(checkpoint, torch_compile=self.config.torch_compile)
        model.compile(
            timesfm.ForecastConfig(
                max_context=self.config.context_length,
                max_horizon=256,
                normalize_inputs=True,
                use_continuous_quantile_head=self.config.use_quantiles,
                force_flip_invariance=True,
                infer_is_positive=True,
                fix_quantile_crossing=True,
            )
        )
        self._model = model
        self._runtime_backend = "timesfm"

    def _forecast_with_transformers(
        self,
        series: pd.Series,
        horizons: list[int],
        *,
        etf_id: str,
        forecast_date: date,
        run_id: str,
    ) -> list[ForecastResult]:
        cleaned = _clean_positive_series(series)
        values = _trim_to_complete_patches(cleaned.tail(self.config.context_length), self._patch_length())
        if values.isna().any():
            raise ValueError("TimesFM transformers backend has no documented NaN-context interpolation; session grid preserved, forecast unavailable.")
        torch = __import__("torch")
        device = getattr(self._model, "device", None)
        try:
            tensor = torch.tensor(values.to_numpy(dtype=float), dtype=torch.float32, device=device)
        except Exception:
            tensor = torch.tensor(values.to_numpy(dtype=float), dtype=torch.float32)
        with torch.no_grad():
            outputs = self._model(
                past_values=[tensor],
                forecast_context_len=min(self.config.context_length, len(values)),
                return_dict=True,
            )
        return timesfm_level_forecast_to_results(
            mean_predictions=_to_numpy(outputs.mean_predictions),
            quantile_predictions=_to_numpy(getattr(outputs, "full_predictions", None)),
            last_value=float(values.iloc[-1]),
            horizons=horizons,
            etf_id=etf_id,
            forecast_date=forecast_date,
            run_id=run_id,
            model_version="timesfm_2_5_transformers",
            observed_returns=int((cleaned.notna() & cleaned.shift().notna()).sum()),
        )

    def _forecast_with_timesfm_package(
        self,
        series: pd.Series,
        horizons: list[int],
        *,
        etf_id: str,
        forecast_date: date,
        run_id: str,
    ) -> list[ForecastResult]:
        cleaned = _clean_positive_series(series)
        values = _trim_to_complete_patches(cleaned.tail(self.config.context_length), self._patch_length())
        point, quantile = self._model.forecast(
            horizon=max(horizons),
            inputs=[values.to_numpy(dtype=float)],
        )
        return timesfm_level_forecast_to_results(
            mean_predictions=np.asarray(point),
            quantile_predictions=np.asarray(quantile) if self.config.use_quantiles else None,
            last_value=float(values.iloc[-1]),
            horizons=horizons,
            etf_id=etf_id,
            forecast_date=forecast_date,
            run_id=run_id,
            model_version="timesfm_2_5_pytorch",
            observed_returns=int((cleaned.notna() & cleaned.shift().notna()).sum()),
        )

    def _mock_forecast(
        self,
        series: pd.Series,
        horizons: list[int],
        *,
        etf_id: str,
        forecast_date: date,
        run_id: str,
    ) -> list[ForecastResult]:
        returns = daily_log_returns(series.astype(float)).dropna()
        coverage = history_coverage_ratio(len(returns))
        mean = float(returns.tail(120).mean() * 0.4) if not returns.empty else 0.0
        vol = float(returns.tail(60).std() * np.sqrt(252)) if len(returns) >= 60 else 0.0
        out: list[ForecastResult] = []
        for horizon in horizons:
            expected = mean * horizon
            horizon_vol = vol * np.sqrt(horizon / 252) if vol else 0.0
            q10 = expected - 1.2816 * horizon_vol
            q90 = expected + 1.2816 * horizon_vol
            out.append(
                ForecastResult(
                    run_id=run_id,
                    model_name=self.model_name,
                    model_version=self.model_version + "_mock",
                    etf_id=etf_id,
                    forecast_date=forecast_date,
                    horizon_days=horizon,
                    expected_return=expected,
                    expected_excess_return=expected,
                    q10_return=q10,
                    q50_return=expected,
                    q90_return=q90,
                    **derived_quantile_columns(complete_return_quantiles(q10, expected, q90), QUANTILE_METHOD_NORMAL),
                    coverage_ratio=coverage,
                    forecast_vol=horizon_vol,
                    heuristic_probability_positive=probability_positive_return(q10, expected, q90, complete_return_quantiles(q10, expected, q90)),
                    point_statistic="median",
                    distribution_status="available",
                    status="ok",
                    calibration_status="mock_not_for_live_scoring",
                )
            )
        return out

    def _patch_length(self) -> int:
        local_path = self._local_model_path()
        if local_path is not None:
            config_path = local_path / "config.json" if local_path.is_dir() else local_path.with_name("config.json")
            if config_path.exists():
                try:
                    raw = json.loads(config_path.read_text(encoding="utf-8"))
                    patch_length = int(raw.get("patch_length", raw.get("patch_size", 32)))
                    return patch_length if patch_length > 0 else 32
                except Exception:
                    return 32
        return 32

    def _status_results(
        self,
        horizons: list[int],
        *,
        etf_id: str,
        forecast_date: date,
        run_id: str,
        status: str,
        message: str,
    ) -> list[ForecastResult]:
        return [
            ForecastResult(
                run_id=run_id,
                model_name=self.model_name,
                model_version=self.model_version,
                etf_id=etf_id,
                forecast_date=forecast_date,
                horizon_days=horizon,
                expected_return=None,
                expected_excess_return=None,
                status=status,  # type: ignore[arg-type]
                error_message=message,
                model_allowed_in_score=False,
                is_fallback=False,
                fallback_model="baseline",
                reason_unavailable=message,
                calibration_status="unavailable" if status == "unavailable" else "failed",
                point_statistic="median",
                distribution_status="unavailable",
            )
            for horizon in horizons
        ]


def timesfm_level_forecast_to_results(
    *,
    mean_predictions: Any,
    quantile_predictions: Any,
    last_value: float,
    horizons: list[int],
    etf_id: str,
    forecast_date: date,
    run_id: str,
    model_version: str,
    model_name: str = "timesfm",
    observed_returns: int | None = None,
) -> list[ForecastResult]:
    mean = _first_series(np.asarray(mean_predictions, dtype=float))
    quantiles = _first_quantile_matrix(quantile_predictions)
    coverage = history_coverage_ratio(observed_returns)
    results: list[ForecastResult] = []
    for horizon in horizons:
        index = horizon - 1
        if index < 0 or index >= len(mean):
            message = f"TimesFM returned {len(mean)} forecast steps; requested horizon {horizon}."
            results.append(
                ForecastResult(
                    run_id=run_id,
                    model_name=model_name,
                    model_version=model_version,
                    etf_id=etf_id,
                    forecast_date=forecast_date,
                    horizon_days=horizon,
                    expected_return=None,
                    expected_excess_return=None,
                    status="skipped",
                    error_message=message,
                    model_allowed_in_score=False,
                    reason_unavailable=message,
                    calibration_status="unsupported_horizon",
                    point_statistic="median",
                    distribution_status="unavailable",
                )
            )
            continue
        expected = _level_to_log_return(mean[index], last_value)
        native_levels = None if quantiles is None or index >= len(quantiles) else quantiles[index]
        if expected is None or (native_levels is not None and (
            not np.isfinite(native_levels).all() or (native_levels <= 0).any()
        )):
            message = f"TimesFM invalid predicted level at horizon {horizon}: finite positive point and native quantile levels required."
            results.append(ForecastResult(
                run_id=run_id, model_name=model_name, model_version=model_version,
                etf_id=etf_id, forecast_date=forecast_date, horizon_days=horizon,
                expected_return=None, expected_excess_return=None, status="unavailable",
                error_message=message, reason_unavailable=message,
                calibration_status="unavailable", model_allowed_in_score=False,
                point_statistic="median", distribution_status="unavailable",
            ))
            continue
        q10 = _level_to_log_return(_quantile_at(quantiles, index, "q10"), last_value)
        q50 = _level_to_log_return(_quantile_at(quantiles, index, "q50"), last_value)
        q90 = _level_to_log_return(_quantile_at(quantiles, index, "q90"), last_value)
        # The head returns deciles; q25/q75 are the midpoints of its own q20/q30 and q70/q80.
        q25 = _midpoint(_level_to_log_return(_quantile_at(quantiles, index, "q20"), last_value),
                        _level_to_log_return(_quantile_at(quantiles, index, "q30"), last_value))
        q75 = _midpoint(_level_to_log_return(_quantile_at(quantiles, index, "q70"), last_value),
                        _level_to_log_return(_quantile_at(quantiles, index, "q80"), last_value))
        q50_value = q50 if q50 is not None else expected
        # The decile head is the only source of this distribution: a missing native
        # median or interior decile leaves the vector missing instead of derived.
        completed = (
            complete_return_quantiles(q10, q50, q90, q25=q25, q75=q75)
            if q50 is not None and q25 is not None and q75 is not None
            else None
        )
        results.append(
            ForecastResult(
                run_id=run_id,
                model_name=model_name,
                model_version=model_version,
                etf_id=etf_id,
                forecast_date=forecast_date,
                horizon_days=horizon,
                expected_return=q50_value,
                expected_excess_return=None,  # no benchmark in this model
                q10_return=q10,
                q50_return=q50_value,
                q90_return=q90,
                **derived_quantile_columns(completed, QUANTILE_METHOD_DECILES),
                coverage_ratio=coverage,
                forecast_vol=_quantile_vol_proxy(q10, q90, horizon),
                heuristic_probability_positive=probability_positive_return(q10, q50, q90, completed),
                point_statistic="median" if q50 is not None else "log_of_mean_level",
                distribution_status="available" if completed is not None else "unavailable",
                status="ok",
                calibration_status="not_evaluated",
            )
        )
    return results


def _has_weight_files(path: Path) -> bool:
    if path.is_file():
        return _is_runtime_weight_file(path)
    if not path.exists() or not path.is_dir():
        return False
    return any(child.is_file() and _is_runtime_weight_file(child) for child in path.rglob("*"))


def _is_runtime_weight_file(path: Path) -> bool:
    lower_name = path.name.lower()
    if not lower_name.endswith(WEIGHT_SUFFIXES):
        return False
    return ".original" not in lower_name and ".backup" not in lower_name


def _package_available(name: str) -> bool:
    return find_spec(name) is not None


def _torch_cuda_available() -> bool:
    try:
        torch = __import__("torch")
        return bool(torch.cuda.is_available())
    except Exception:
        return False


def _is_compatible_local_checkpoint(path: Path, backend: str) -> bool:
    if not path.exists():
        return False
    normalized_backend = backend.lower()
    if normalized_backend == "transformers":
        return path.is_dir() and (path / "config.json").exists() and _has_weight_files(path)
    if normalized_backend in {"timesfm", "official"}:
        if path.is_file():
            return path.name.lower().endswith(WEIGHT_SUFFIXES)
        return path.is_dir() and (path / "model.safetensors").exists()
    return _has_weight_files(path)


def _clean_positive_series(series: pd.Series) -> pd.Series:
    # NaNs retain their session positions for the official forecaster's interpolation.
    values = pd.to_numeric(series, errors="coerce").astype(float)
    if ((values.notna() & ~np.isfinite(values)) | (values <= 0)).any():
        raise ValueError("TimesFM context contains non-finite or non-positive observed prices.")
    if values.notna().sum() < 2:
        raise ValueError("TimesFM requires at least two positive price observations.")
    if pd.isna(values.iloc[-1]):
        raise ValueError("TimesFM last session price is missing; log-return anchor unavailable.")
    return values


def _trim_to_complete_patches(series: pd.Series, patch_length: int) -> pd.Series:
    if patch_length <= 0:
        return series
    usable_rows = (len(series) // patch_length) * patch_length
    if usable_rows <= 0:
        raise ValueError(f"TimesFM requires at least one complete {patch_length}-step context patch.")
    return series.tail(usable_rows)


def _to_numpy(value: Any) -> np.ndarray | None:
    if value is None:
        return None
    if hasattr(value, "detach"):
        value = value.detach()
    if hasattr(value, "cpu"):
        value = value.cpu()
    if hasattr(value, "numpy"):
        return value.numpy()
    return np.asarray(value)


def _first_series(values: np.ndarray) -> np.ndarray:
    array = np.asarray(values, dtype=float)
    if array.ndim == 0:
        return array.reshape(1)
    if array.ndim == 1:
        return array
    return np.asarray(array[0], dtype=float).reshape(-1)


def _first_quantile_matrix(values: Any) -> np.ndarray | None:
    if values is None:
        return None
    array = np.asarray(values, dtype=float)
    if array.ndim == 3:
        return array[0]
    if array.ndim == 2:
        return array
    return None


def _quantile_at(matrix: np.ndarray | None, horizon_index: int, label: str) -> float | None:
    if matrix is None or horizon_index >= matrix.shape[0]:
        return None
    width = matrix.shape[1]
    if width >= 10:
        indices = {"q10": 1, "q20": 2, "q30": 3, "q50": 5, "q70": 7, "q80": 8, "q90": 9}
    elif width >= 9:
        indices = {"q10": 0, "q20": 1, "q30": 2, "q50": 4, "q70": 6, "q80": 7, "q90": 8}
    else:
        return None
    index = indices[label]
    if index >= width:
        return None
    return float(matrix[horizon_index, index])


def _midpoint(left: float | None, right: float | None) -> float | None:
    return None if left is None or right is None else (left + right) / 2.0


def _level_to_log_return(level: float | None, last_value: float) -> float | None:
    if level is None or not np.isfinite(level) or not np.isfinite(last_value) or level <= 0 or last_value <= 0:
        return None
    return float(np.log(level) - np.log(last_value))


def _quantile_vol_proxy(q10: float | None, q90: float | None, horizon: int) -> float | None:
    """Normal-equivalent scale of the q10-q90 width in log-return units (the standard deviation only for a
    normal distribution); never annualised."""
    if q10 is None or q90 is None or horizon <= 0 or not np.isfinite([q10, q90]).all() or q90 < q10:
        return None
    sigma = (q90 / 2 - q10 / 2) / 1.2816
    return float(sigma) if np.isfinite(sigma) else None


def probability_positive_return(
    q10: float | None, q50: float | None, q90: float | None,
    quantiles: dict[str, float] | None = None,
) -> float | None:
    """Interpolate this row's log-return CDF at zero and return P(return > 0).

    The value is a heuristic score: adapters store it as ``heuristic_probability_positive`` and it
    becomes a probability only after the service admits calibration for that model, target and horizon.

    Use the row's full quantile vector when available, otherwise its q10/q50/q90.
    Clamp the CDF to the outermost supplied probabilities (no tail extrapolation).
    Missing, non-finite or crossing quantiles are unavailable. Equal quantiles use
    the rightmost CDF probability at the tied value, including at zero.
    """
    if q10 is None or q50 is None or q90 is None:
        return None
    pairs = (
        [(int(field[1:3]) / 100, value) for field, value in quantiles.items()]
        if quantiles is not None else [(0.1, q10), (0.5, q50), (0.9, q90)]
    )
    pairs.sort()
    if not pairs:
        return None
    probabilities, values = np.asarray(pairs, dtype=float).T
    if not np.isfinite(values).all() or (np.diff(values) < 0).any():
        return None
    return float(1 - np.interp(0.0, values, probabilities))
