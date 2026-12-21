from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from etf_cockpit.core.config import ModelRuntimeConfig
from etf_cockpit.core.paths import ROOT
from etf_cockpit.core.types import ForecastResult
from etf_cockpit.models.base import ModelInput
from etf_cockpit.models.distribution_store import (
    complete_return_quantiles,
    derived_quantile_columns,
    history_coverage_ratio,
)
from etf_cockpit.models.timesfm_adapter import _has_weight_files, _quantile_vol_proxy


QUANTILE_METHOD_TOTO_QUADRATURE_APPROX = "toto_daily_quadrature_approx"
QUANTILE_METHOD_TOTO_STEP_SIMULATION = "toto_daily_step_simulation_v1"
_TOTO_LEVELS = np.linspace(0.1, 0.9, 9)
POINT_STATISTIC_TOTO = "median_sum_of_daily_medians"  # mock rows only; real rows name their own statistic
# A multi-day median of summed draws that treat the daily marginals as independent: Toto gives no joint paths,
# so dependence across days (volatility clustering) is not modelled and the horizon tails are not calibrated.
POINT_STATISTIC_TOTO_SIMULATED = "median_of_sum_of_independent_daily_draws"


class TotoAdapter:
    model_name = "toto"
    model_version = "toto_2_0_optional"

    def __init__(self, config: ModelRuntimeConfig):
        self.config = config
        self._model: Any = None
        self._device: Any = None

    def is_available(self) -> bool:
        if not self.config.enabled or self.config.mode == "disabled":
            return False
        if self.config.mode == "mock":
            return True
        if self._checkpoint_reference() is None:
            return False
        try:
            module = __import__("toto2", fromlist=["Toto2Model"])
            return hasattr(module, "Toto2Model")
        except Exception:
            return False

    def _unavailable_reason(self) -> str:
        if not self.config.enabled or self.config.mode == "disabled":
            return "Toto is disabled."
        if self._checkpoint_reference() is None:
            return f"Toto 2 checkpoint missing or incomplete at {self.config.model_path}; config.json and safetensors weights are required."
        default = "Toto 2 runtime unavailable: toto2.Toto2Model is required (package toto-2)."
        try:
            module = __import__("toto.model.toto", fromlist=["Toto"])
            if hasattr(module, "Toto"):
                return ("Toto 2 checkpoint is incompatible with the installed toto-ts runtime "
                        "(Toto 1 architecture); the required toto2.Toto2Model runtime is absent. "
                        "Package changes require owner authority.")
        except Exception:
            pass
        return default

    def load_model(self) -> None:
        if not self.is_available():
            raise RuntimeError("Toto unavailable - using baselines only.")
        if self.config.mode == "mock":
            self._model = "mock"
            return
        checkpoint = self._checkpoint_reference()
        if checkpoint is None:
            raise RuntimeError("Toto checkpoint is missing.")
        torch = __import__("torch")
        module = __import__("toto2", fromlist=["Toto2Model"])
        kwargs = {"local_files_only": self.config.local_files_only, "map_location": _torch_device(torch, self.config.device)}
        model = module.Toto2Model.from_pretrained(checkpoint, **kwargs)
        self._device = _torch_device(torch, self.config.device)
        self._model = model.to(self._device).eval()

    def _return_history(self, as_of_date: date, prices: pd.DataFrame) -> pd.DataFrame:
        frame = prices.copy()
        frame["date"] = pd.to_datetime(frame["date"]).dt.date
        frame = frame[frame["date"] <= as_of_date]
        pivot = frame.pivot(index="date", columns="etf_id", values="adjusted_close").sort_index()
        pivot = pivot.where(np.isfinite(pivot) & (pivot > 0))
        # Compute on each instrument's own valid sessions before union-calendar
        # alignment. A closed session stays missing, not a synthetic zero return.
        returns = pivot.apply(lambda levels: np.log(levels.dropna() / levels.dropna().shift(1)))
        return returns.reindex(pivot.index).replace([np.inf, -np.inf], np.nan).dropna(how="all")

    def _context_series(self, returns: pd.DataFrame) -> pd.DataFrame:
        series = returns.reindex(columns=sorted(returns.columns)).tail(self.config.context_length)
        patch_size = self._patch_size()
        usable_rows = (len(series) // patch_size) * patch_size
        if usable_rows <= 0:
            raise ValueError(f"Toto requires at least one complete {patch_size}-step context patch.")
        return series.tail(usable_rows)

    def _target_input(self, etf_id: str, as_of_date: date, returns: pd.DataFrame, series: pd.DataFrame) -> ModelInput:
        if etf_id not in returns or returns[etf_id].dropna().empty:
            raise ValueError(f"{etf_id}: no finite adjusted log-return history at or before {as_of_date}.")
        observed_target = int(returns[etf_id].notna().sum())
        patch_size = self._patch_size()
        observed = int(series[etf_id].notna().sum())
        if observed < patch_size:
            raise ValueError(f"{etf_id}: Toto requires at least {patch_size} finite adjusted log-return observations in context; found {observed}.")
        return ModelInput(etf_id=etf_id, as_of_date=as_of_date, series=series, observed_returns=observed_target)

    def build_multivariate_input(self, etf_id: str, as_of_date: date, prices: pd.DataFrame) -> ModelInput:
        returns = self._return_history(as_of_date, prices)
        return self._target_input(etf_id, as_of_date, returns, self._context_series(returns))

    def forecast_universe(
        self, etf_ids: list[str], as_of_date: date, horizons: list[int],
        prices: pd.DataFrame, *, run_id: str = "manual",
    ) -> list[ForecastResult]:
        targets = list(dict.fromkeys(etf_ids))
        if not targets or not horizons:
            return []
        if not self.is_available() or self.config.mode == "mock":
            return [row for target in targets for row in self.forecast_etf(
                target, as_of_date, horizons, prices=prices, run_id=run_id,
            )]
        try:
            if self._model is None:
                self.load_model()
            return self._forecast_universe_live(targets, as_of_date, horizons, prices, run_id=run_id)
        except Exception as exc:
            return [row for target in targets for row in self._status_results(
                horizons, etf_id=target, as_of_date=as_of_date, run_id=run_id,
                status="unavailable" if isinstance(exc, ValueError) else "failed",
                message=f"Toto live forecast failed: {type(exc).__name__}: {exc}",
            )]

    def forecast_etf(
        self,
        etf_id: str,
        as_of_date: date,
        horizons: list[int],
        prices: pd.DataFrame | None = None,
        run_id: str = "manual",
    ) -> list[ForecastResult]:
        if not self.is_available():
            return self._status_results(
                horizons,
                etf_id=etf_id,
                as_of_date=as_of_date,
                run_id=run_id,
                status="unavailable",
                message=self._unavailable_reason(),
            )
        if prices is None:
            if self.config.mode == "mock":
                return self._mock_forecast_without_prices(etf_id, as_of_date, horizons, run_id=run_id)
            return self._status_results(
                horizons,
                etf_id=etf_id,
                as_of_date=as_of_date,
                run_id=run_id,
                status="failed",
                message="Toto live forecasting requires adjusted price history.",
            )
        try:
            if self.config.mode == "mock":
                return self._mock_forecast(etf_id, as_of_date, horizons, prices, run_id=run_id)
            if self._model is None:
                self.load_model()
            return self._forecast_live(etf_id, as_of_date, horizons, prices, run_id=run_id)
        except Exception as exc:
            return self._status_results(
                horizons,
                etf_id=etf_id,
                as_of_date=as_of_date,
                run_id=run_id,
                status="unavailable" if isinstance(exc, ValueError) else "failed",
                message=f"Toto live forecast failed: {type(exc).__name__}: {exc}",
            )

    def unload_model(self) -> None:
        self._model = None
        self._device = None

    def _checkpoint_reference(self) -> str | None:
        local_path = self._local_model_path()
        if local_path is not None and _is_compatible_toto2_checkpoint(local_path):
            return str(local_path)
        repo_id = self._repo_id()
        if self.config.allow_remote_download and not self.config.local_files_only and repo_id:
            return repo_id
        return None

    def _local_model_path(self) -> Path | None:
        if not self.config.model_path:
            return None
        path = Path(self.config.model_path)
        return path if path.is_absolute() else ROOT / path

    def _repo_id(self) -> str | None:
        if self.config.model_size and self.config.model_size.lower() in self.config.hf_repo_ids:
            return self.config.hf_repo_ids[self.config.model_size.lower()]
        return self.config.hf_repo_id

    def _patch_size(self) -> int:
        local_path = self._local_model_path()
        if local_path is not None and local_path.is_dir():
            config_path = local_path / "config.json"
            if config_path.exists():
                try:
                    raw = json.loads(config_path.read_text(encoding="utf-8"))
                    patch_size = int(raw.get("patch_size", 32))
                    return patch_size if patch_size > 0 else 32
                except Exception:
                    return 32
        return 32

    def _forecast_live(
        self,
        etf_id: str,
        as_of_date: date,
        horizons: list[int],
        prices: pd.DataFrame,
        *,
        run_id: str,
    ) -> list[ForecastResult]:
        return self._forecast_universe_live([etf_id], as_of_date, horizons, prices, run_id=run_id)

    def _forecast_universe_live(
        self, etf_ids: list[str], as_of_date: date, horizons: list[int],
        prices: pd.DataFrame, *, run_id: str,
    ) -> list[ForecastResult]:
        torch = __import__("torch")
        returns = self._return_history(as_of_date, prices)
        series = self._context_series(returns)
        inputs: dict[str, ModelInput] = {}
        results: dict[str, list[ForecastResult]] = {}
        for etf_id in etf_ids:
            try:
                inputs[etf_id] = self._target_input(etf_id, as_of_date, returns, series)
            except ValueError as exc:
                results[etf_id] = self._status_results(
                    horizons, etf_id=etf_id, as_of_date=as_of_date, run_id=run_id,
                    status="unavailable", message=str(exc),
                )
        if not inputs:
            return [row for etf_id in etf_ids for row in results[etf_id]]
        # Zero is only the tensor placeholder for missing observations; the
        # explicit mask keeps those values out of the model's observed history.
        values = series.fillna(0.0).to_numpy(dtype=float).T[None, :, :]
        mask = series.notna().to_numpy(dtype=bool).T[None, :, :]
        target = torch.tensor(values, dtype=torch.float32, device=self._device)
        target_mask = torch.tensor(mask, dtype=torch.bool, device=self._device)
        # Toto2 group-id equality enables cross-variate attention. Keep the
        # observation mask intact, including entirely unobserved peer variates.
        series_ids = torch.zeros((1, values.shape[1]), dtype=torch.long, device=self._device)
        with torch.no_grad():
            quantiles = self._model.forecast(
                {"target": target, "target_mask": target_mask, "series_ids": series_ids},
                horizon=max(horizons),
                decode_block_size=self.config.decode_block_size,
                has_missing_values=bool((~mask).any()),
            )
        output = _to_numpy(quantiles)
        if output.ndim != 4 or output.shape[:3] != (9, 1, len(series.columns)):
            raise ValueError("Toto output does not match the input variates; target mapping is unavailable.")
        for etf_id, model_input in inputs.items():
            index = series.columns.get_loc(etf_id)
            try:
                results[etf_id] = toto_quantiles_to_log_return_results(
                    quantiles=output[:, :, index:index + 1, :], horizons=horizons,
                    etf_id=etf_id, forecast_date=as_of_date, run_id=run_id,
                    model_version=f"toto_2_0_{self.config.model_size or 'live'}",
                    observed_returns=model_input.observed_returns,
                )
            except ValueError as exc:
                results[etf_id] = self._status_results(
                    horizons, etf_id=etf_id, as_of_date=as_of_date, run_id=run_id,
                    status="unavailable", message=str(exc),
                )
        return [row for etf_id in etf_ids for row in results[etf_id]]

    def _mock_forecast(
        self,
        etf_id: str,
        as_of_date: date,
        horizons: list[int],
        prices: pd.DataFrame,
        *,
        run_id: str,
    ) -> list[ForecastResult]:
        model_input = self.build_multivariate_input(etf_id, as_of_date, prices)
        target = model_input.series[etf_id].dropna()
        if target.empty:
            mean = 0.0
            vol = 0.0
        else:
            market = model_input.series.drop(columns=[etf_id], errors="ignore").mean(axis=1)
            peer_mean = market.tail(180).mean()
            # Without peer series the blend would be NaN; fall back to the target's own history.
            blended = 0.65 * target.tail(180).mean() + 0.35 * peer_mean if np.isfinite(peer_mean) else target.tail(180).mean()
            mean = float(blended * 0.45)
            vol = float(target.tail(60).std() * np.sqrt(252))
        coverage = history_coverage_ratio(model_input.observed_returns)
        out: list[ForecastResult] = []
        for horizon in horizons:
            expected = mean * horizon
            horizon_vol = vol * np.sqrt(horizon / 252) if vol else 0.0
            q10 = expected - 1.28 * horizon_vol
            q90 = expected + 1.28 * horizon_vol
            out.append(
                ForecastResult(
                    run_id=run_id,
                    model_name=self.model_name,
                    model_version=self.model_version + "_mock",
                    etf_id=etf_id,
                    forecast_date=as_of_date,
                    horizon_days=horizon,
                    expected_return=expected,
                    expected_excess_return=expected,
                    q10_return=q10,
                    q50_return=expected,
                    q90_return=q90,
                    **derived_quantile_columns(complete_return_quantiles(q10, expected, q90), QUANTILE_METHOD_TOTO_QUADRATURE_APPROX),
                    point_statistic=POINT_STATISTIC_TOTO,
                    distribution_status="available",
                    coverage_ratio=coverage,
                    forecast_vol=horizon_vol,
                    heuristic_probability_positive=float(1 / (1 + np.exp(-expected / max(horizon_vol, 1e-6)))),
                    status="ok",
                    calibration_status="mock_not_for_live_scoring",
                )
            )
        return out

    def _mock_forecast_without_prices(self, etf_id: str, as_of_date: date, horizons: list[int], *, run_id: str) -> list[ForecastResult]:
        return [
            ForecastResult(
                run_id=run_id,
                model_name=self.model_name,
                model_version=self.model_version + "_mock",
                etf_id=etf_id,
                forecast_date=as_of_date,
                horizon_days=horizon,
                expected_return=0.0,
                expected_excess_return=0.0,
                q10_return=0.0,
                q50_return=0.0,
                q90_return=0.0,
                quantile_method=QUANTILE_METHOD_TOTO_QUADRATURE_APPROX,
                point_statistic=POINT_STATISTIC_TOTO,
                distribution_status="available",
                forecast_vol=0.0,
                heuristic_probability_positive=0.5,
                status="ok",
                is_fallback=True,
                fallback_model="zero_return_mock",
                calibration_status="mock_not_for_live_scoring",
            )
            for horizon in horizons
        ]

    def _status_results(
        self,
        horizons: list[int],
        *,
        etf_id: str,
        as_of_date: date,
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
                forecast_date=as_of_date,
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
            )
            for horizon in horizons
        ]


def toto_quantiles_to_log_return_results(
    *,
    quantiles: Any,
    horizons: list[int],
    etf_id: str,
    forecast_date: date,
    run_id: str,
    model_version: str,
    observed_returns: int | None = None,
) -> list[ForecastResult]:
    values = np.asarray(quantiles, dtype=float)
    if values.ndim != 4 or values.shape[0] != 9 or values.shape[1] < 1 or values.shape[2] < 1:
        raise ValueError("Expected Toto quantiles with shape (9, batch, n_variates, horizon).")
    target = values[:, 0, 0, :]
    if not np.isfinite(target).all():
        raise ValueError("Toto returned nonfinite target quantiles; no return can be reported.")
    if np.any(np.diff(target, axis=0) < 0.0):  # equal neighbouring deciles are valid
        raise ValueError("Toto returned decreasing target quantiles; no return can be reported.")
    coverage = history_coverage_ratio(observed_returns)
    results: list[ForecastResult] = []
    for horizon in horizons:
        if horizon < 1 or horizon > target.shape[1]:
            message = f"Toto returned {target.shape[1]} forecast steps; requested horizon {horizon}."
            results.append(
                ForecastResult(
                    run_id=run_id,
                    model_name="toto",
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
                )
            )
            continue
        # Toto returns per-step marginal quantiles of daily log returns. The horizon return is the sum of
        # the daily returns, so its quantiles come from summing independent seeded draws of each day's
        # quantile function (linear between the deciles, linear tails); the median of a sum is not the
        # sum of the medians.
        steps = target[:, :horizon]
        if horizon == 1:  # one day: the daily deciles are the horizon quantiles (q25/q75 between q20/q30, q70/q80)
            q10, q50, q90 = float(steps[0, 0]), float(steps[4, 0]), float(steps[8, 0])
            q25, q75 = float(steps[1, 0] + steps[2, 0]) / 2.0, float(steps[6, 0] + steps[7, 0]) / 2.0
        else:
            uniform = np.random.default_rng(0).random((20_000, horizon))
            draws = np.empty_like(uniform)
            for day in range(horizon):
                draws[:, day] = np.interp(uniform[:, day], _TOTO_LEVELS, steps[:, day])
            draws = np.where(uniform < 0.1, steps[0] + (uniform - 0.1) * (steps[1] - steps[0]) / 0.1, draws)
            draws = np.where(uniform > 0.9, steps[8] + (uniform - 0.9) * (steps[8] - steps[7]) / 0.1, draws)
            q10, q25, q50, q75, q90 = (float(value) for value in np.quantile(draws.sum(axis=1), (0.1, 0.25, 0.5, 0.75, 0.9)))
        completed = complete_return_quantiles(q10, q50, q90, q25=q25, q75=q75)
        results.append(
            ForecastResult(
                run_id=run_id,
                model_name="toto",
                model_version=model_version,
                etf_id=etf_id,
                forecast_date=forecast_date,
                horizon_days=horizon,
                expected_return=q50,
                expected_excess_return=None,  # no benchmark in this model
                q10_return=q10,
                q50_return=q50,
                q90_return=q90,
                **derived_quantile_columns(completed, QUANTILE_METHOD_TOTO_STEP_SIMULATION),
                point_statistic="median" if horizon == 1 else POINT_STATISTIC_TOTO_SIMULATED,
                distribution_status="available",
                coverage_ratio=coverage,
                forecast_vol=_quantile_vol_proxy(q10, q90, horizon),
                heuristic_probability_positive=__import__(
                    "etf_cockpit.models.timesfm_adapter", fromlist=["probability_positive_return"]
                ).probability_positive_return(q10, q50, q90, completed),
                status="ok",
                calibration_status="not_evaluated",
            )
        )
    return results


def _torch_device(torch: Any, configured_device: str) -> Any:
    if configured_device == "auto":
        return torch.device("cuda" if torch.cuda.is_available() else "cpu")
    return torch.device(configured_device)


def _is_compatible_toto2_checkpoint(path: Path) -> bool:
    if not path.exists() or not path.is_dir():
        return False
    has_config = (path / "config.json").exists()
    has_single_weight = (path / "model.safetensors").exists()
    has_sharded_weights = (path / "model.safetensors.index.json").exists() and _has_weight_files(path)
    return has_config and (has_single_weight or has_sharded_weights)


def _to_numpy(value: Any) -> np.ndarray:
    if hasattr(value, "detach"):
        value = value.detach()
    if hasattr(value, "cpu"):
        value = value.cpu()
    if hasattr(value, "numpy"):
        return value.numpy()
    return np.asarray(value)
