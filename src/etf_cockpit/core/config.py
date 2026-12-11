from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
from functools import lru_cache
import itertools
import json
import os
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from etf_cockpit.core.constants import ALLOWED_ROLES
from etf_cockpit.core.exceptions import ConfigError
from etf_cockpit.core.paths import CONFIG_DIR
from etf_cockpit.data.universe_store import import_legacy_universe, load_universe, support_decision


class ETFConfig(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    name: str
    isin: str | None = None
    ticker: str
    provider_symbol: str | None = None
    exchange: str | None = None
    tradegate_ticker: str | None = None
    currency: str = "EUR"
    asset_class: str = "equity"
    region: str | None = None
    sector: str | None = None
    theme: str | None = None
    role: str
    accumulating: bool | None = None
    ucits: bool | None = None
    ter: float | None = None
    max_weight: float = 1.0
    min_history_days: int = 252
    enabled: bool = True
    instrument_type: str = "etf"
    analysis_tier: str = "primary"
    data_policy: str = "daily"
    source_group: str = ""
    isin_status: str = "verified"
    notes: str = ""
    lifecycle: str = ""  # "", "delisted" or "merged": history is kept, no new data is fetched
    # Compatibility defaults keep older YAML and persisted stores loadable.
    leveraged: bool = False
    inverse: bool = False

    @field_validator("role")
    @classmethod
    def validate_role(cls, value: str) -> str:
        if value not in ALLOWED_ROLES:
            raise ValueError(f"role must be one of {ALLOWED_ROLES}")
        return value

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        global _ETF_EDIT
        _ETF_EDIT = next(_ETF_EDITS)  # an edited instrument invalidates every universe index


_ETF_EDITS = itertools.count(1)
_ETF_EDIT = 0


class _UniverseIndex:
    """``by_id`` and ``enabled_ids`` of one state of ``UniverseConfig.etfs``."""

    def __init__(self, etfs: list[ETFConfig]) -> None:
        self.edit = _ETF_EDIT
        self.items = tuple(etfs)  # holds the items, so their ids stay unique while the index lives
        self.ids = tuple(map(id, self.items))
        self.by_id = {etf.id: etf for etf in self.items}
        # The enabled universe is the scoring/provider boundary.  Research-
        # only, unsupported-frequency and high-risk records remain visible in
        # configuration but cannot silently enter normal workflows.
        self.enabled_ids = [
            etf.id
            for etf in self.items
            if etf.enabled
            and support_decision(etf.instrument_type, etf.data_policy, etf.leveraged, etf.inverse).score_eligible
        ]


class UniverseConfig(BaseModel):
    etfs: list[ETFConfig]
    allow_cross_tier_duplicates: bool = False

    @model_validator(mode="after")
    def validate_unique_ids(self) -> "UniverseConfig":
        ids: set[str] = set()
        for etf in self.etfs:
            key = etf.id.casefold()
            if key in ids:
                raise ValueError(f"ETF ids must be globally unique: {etf.id}")
            ids.add(key)
        return self

    def _index(self) -> _UniverseIndex:
        # Built once per state: a new or reordered list, an added or removed item, or an edited item rebuilds it.
        # Kept in __dict__ outside the model fields, so equality and serialisation do not see it.
        index = self.__dict__.get("_universe_index")
        if index is None or index.edit != _ETF_EDIT or index.ids != tuple(map(id, self.etfs)):
            index = self.__dict__["_universe_index"] = _UniverseIndex(self.etfs)
        return index

    @property
    def enabled_ids(self) -> list[str]:
        return list(self._index().enabled_ids)

    @property
    def configured_enabled_ids(self) -> list[str]:
        """Return enabled IDs including research/manual-review records."""
        return [etf.id for etf in self.etfs if etf.enabled]

    def by_id(self) -> dict[str, ETFConfig]:
        return dict(self._index().by_id)

    def find(self, instrument_id: str) -> ETFConfig | None:
        """The configured instrument with this id, without copying the ``by_id`` dict."""
        return self._index().by_id.get(instrument_id)


class TargetPosition(BaseModel):
    target_weight: float = Field(ge=0, le=1)
    soft_band: float = Field(default=0.03, ge=0, le=1)
    hard_band: float = Field(default=0.06, ge=0, le=1)


class PortfolioTargets(BaseModel):
    base_currency: str = "EUR"
    cash_min_weight: float = Field(default=0.02, ge=0, le=1)
    cash_target_weight: float = Field(default=0.05, ge=0, le=1)
    portfolio: dict[str, float] = Field(default_factory=dict)
    positions: dict[str, TargetPosition] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_total_target(self) -> "PortfolioTargets":
        total = sum(position.target_weight for position in self.positions.values()) + self.cash_target_weight
        if total > 1.05:
            raise ValueError(f"target weights plus cash exceed 105%: {total:.2%}")
        return self


class PortfolioLimits(BaseModel):
    max_single_etf_weight: float = 0.35
    max_sector_weight: float = 0.35
    max_region_weight: float = 0.70
    max_theme_weight: float = 0.25
    max_monthly_turnover: float = 0.25
    max_trade_fraction_of_portfolio: float = 0.15
    min_trade_value_eur: float = 100
    max_expected_drawdown_60d: float = 0.12
    min_edge_to_cost_ratio: float = 2.5
    cash_min_weight: float = 0.02


class SignalLimits(BaseModel):
    min_confidence_for_buy: float = 0.60
    min_confidence_for_trim: float = 0.55
    default_action: str = "no_trade"
    require_two_week_confirmation: bool = True
    no_trade_lower: float = -0.30
    no_trade_upper: float = 0.50
    add_threshold: float = 0.50
    strong_add_threshold: float = 0.75
    trim_threshold: float = -0.30
    sell_threshold: float = -0.75


class RiskLimits(BaseModel):
    portfolio_limits: PortfolioLimits = Field(default_factory=PortfolioLimits)
    signal_limits: SignalLimits = Field(default_factory=SignalLimits)


class CostModel(BaseModel):
    default_commission_eur: float = 1.0
    default_spread_bps: float = 8.0
    default_slippage_bps: float = 5.0
    fx_conversion_bps: float = 0.0
    min_edge_multiplier: float = 2.5
    impact_coefficient_bps: float = 25.0
    max_participation_rate: float = 0.10
    uncertainty_multiplier: float = 1.25
    gap_stress_bps: float = 0.0
    # Display-only operational warning for |next open / decision close - 1|;
    # it never gates, reprices or grants execution authority.
    open_gap_warning_threshold: float = Field(default=0.02, gt=0.0, le=1.0)
    commission_stress_multiplier: float = 1.0
    model_version: str = "execution-cost-v1"


class CostConfig(BaseModel):
    base_currency: str = "EUR"
    broker: str = "local"
    cost_model: CostModel = Field(default_factory=CostModel)
    per_etf: dict[str, dict[str, float]] = Field(default_factory=dict)


class ModelRuntimeConfig(BaseModel):
    enabled: bool = False
    mode: Literal["disabled", "mock", "live"] = "disabled"
    backend: str = "auto"
    model_path: str | None = None
    hf_repo_id: str | None = None
    hf_repo_ids: dict[str, str] = Field(default_factory=dict)
    local_files_only: bool = True
    allow_remote_download: bool = False
    context_length: int = 2048
    use_quantiles: bool = True
    device: str = "auto"
    timeout_seconds: int = 60
    model_size: str | None = None
    decode_block_size: int = 768
    torch_compile: bool = False


class ForecastUncertaintySettings(BaseModel):
    """Conservative defaults retained when a saved model settings file omits them."""

    high_disagreement_threshold: float = Field(default=0.05, gt=0)
    confidence_haircut: float = Field(default=0.50, ge=0, le=1)
    minimum_confidence: float = Field(default=0.35, ge=0, le=1)
    maximum_forecast_age_days: int = Field(default=5, gt=0)
    clone_return_tolerance: float = Field(default=0.000001, ge=0)
    scenario_seed: int = Field(default=109, ge=0)
    scenario_count: int = Field(default=256, gt=0)


class ForecastCalibrationSettings(BaseModel):
    """Use 30 matured rows and a five-point tolerance for an 80% band.

    The sample floor limits small-sample authority; the tolerance is applied
    to a 95% Wilson interval around empirical q10–q90 coverage.
    """

    # At 80% coverage the finite-sample conformal rank ceil((n+1)*0.8) needs n >= 4.
    minimum_matured_samples: int = Field(default=30, ge=4)
    coverage_tolerance: float = Field(default=0.05, ge=0, le=0.2)


class ModelMonitoringSettings(BaseModel):
    minimum_observations: int = Field(default=4, ge=2)
    alert_threshold: float = Field(default=1.0, gt=0)


PROMOTION_MINIMUM_MATURED_FORECASTS = 100
PROMOTION_MINIMUM_FORECAST_ORIGINS = 5


class ModelPromotionSettings(BaseModel):
    """Evidence an optional model needs before its forecasts count in scores.

    100 matured pairs across 5 forecast dates is conservative: pairs from one
    date share the market move, so the date count limits that clustering.
    These are hard floors: configuration may raise them, never lower them, and a
    lower value is rejected at load.
    ``enabled=false`` returns every optional model to diagnostic-only output.
    """

    enabled: bool = True
    minimum_matured_forecasts: int = Field(default=PROMOTION_MINIMUM_MATURED_FORECASTS, ge=PROMOTION_MINIMUM_MATURED_FORECASTS)
    minimum_forecast_origins: int = Field(default=PROMOTION_MINIMUM_FORECAST_ORIGINS, ge=PROMOTION_MINIMUM_FORECAST_ORIGINS)
    evidence_horizon_days: int = Field(default=60, ge=1)


class ModelSettings(BaseModel):
    # Owner opt-in runs optional models in the refresh workflow; promotion decides whether they count.
    shadow_optional_models: bool = False
    forecast_horizons_trading_days: list[int] = Field(default_factory=lambda: [5, 20, 60, 120, 180])
    models: dict[str, Any] = Field(default_factory=dict)
    ensemble: dict[str, Any] = Field(default_factory=dict)
    forecast_uncertainty: ForecastUncertaintySettings = Field(default_factory=ForecastUncertaintySettings)
    calibration: ForecastCalibrationSettings = Field(default_factory=ForecastCalibrationSettings)
    monitoring: ModelMonitoringSettings = Field(default_factory=ModelMonitoringSettings)
    promotion: ModelPromotionSettings = Field(default_factory=ModelPromotionSettings)

    def runtime(self, name: str) -> ModelRuntimeConfig:
        raw = self.models.get(name, {})
        return ModelRuntimeConfig(**raw)


class UISettings(BaseModel):
    theme_mode: str = "dark"
    window_width: int = 1400
    window_height: int = 900
    window_min_width: int = 1100
    window_min_height: int = 720
    default_page: str = "/"
    default_etf: str = "VWCE"


class ProviderSection(BaseModel):
    active_provider: str = "none"
    api_key: str = Field(default="", repr=False)
    base_url: str = ""
    symbols_map: dict[str, str] = Field(default_factory=dict)

    @property
    def is_configured(self) -> bool:
        return self.active_provider not in {"", "none"} and bool(self.base_url or self.symbols_map or self.api_key)

    def redacted(self) -> dict[str, Any]:
        data = self.model_dump()
        if data.get("api_key"):
            data["api_key"] = "***redacted***"
        return data


class DataProvidersConfig(BaseModel):
    providers: dict[str, ProviderSection] = Field(default_factory=dict)

    def section(self, name: str) -> ProviderSection:
        return self.providers.get(name, ProviderSection())

    def redacted(self) -> dict[str, Any]:
        return {"providers": {name: section.redacted() for name, section in self.providers.items()}}


class SettlementConfig(BaseModel):
    """Configured T+N lag by exact venue label and instrument type."""

    settlement_lags: dict[str, dict[str, int]] = Field(default_factory=dict)

    @field_validator("settlement_lags")
    @classmethod
    def validate_settlement_lags(cls, value: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
        for venue, instrument_lags in value.items():
            if not venue.strip():
                raise ValueError("settlement venue labels must be non-empty")
            for instrument_type, lag in instrument_lags.items():
                if not instrument_type.strip() or isinstance(lag, bool) or not 0 <= lag <= 10:
                    raise ValueError("settlement instrument types need integer lags from 0 to 10")
        return value

    def settlement_date(self, venue: str | None, instrument_type: str | None, trade_date: date) -> date | None:
        """Return T+N using weekdays; unknown venue/type remains unsettled indefinitely.

        Holiday data is not part of this config, so cash release uses configured
        weekday settlement dates. Callers must retain a manual reconciliation
        path for exceptional market closures or a corrected settlement date.
        """

        if not venue or not instrument_type:
            return None
        venue_rules = next(
            (rules for name, rules in self.settlement_lags.items() if name.casefold() == venue.strip().casefold()),
            None,
        )
        if venue_rules is None:
            return None
        lag = next(
            (days for name, days in venue_rules.items() if name.casefold() == instrument_type.strip().casefold()),
            None,
        )
        if lag is None:
            return None
        settlement = trade_date
        remaining = lag
        while remaining:
            settlement += timedelta(days=1)
            if settlement.weekday() < 5:
                remaining -= 1
        return settlement


class DataSettings(BaseModel):
    allow_synthetic_sample_data: bool = False
    # Thin tier of the incremental price refresh: a thin instrument gets one history call per 4 sessions instead of
    # one per session. Off until the owner switches it on.
    thin_tier_refresh: bool = False
    thin_threshold_eur: float = 100_000.0


class AppConfig(BaseModel):
    universe: UniverseConfig
    targets: PortfolioTargets
    risks: RiskLimits
    costs: CostConfig
    models: ModelSettings
    ui: UISettings
    chatgpt_schema: dict[str, Any]
    data_providers: DataProvidersConfig = Field(default_factory=DataProvidersConfig)
    settlement: SettlementConfig = Field(default_factory=SettlementConfig)
    data: DataSettings = Field(default_factory=DataSettings)

    @property
    def forecast_uncertainty(self) -> ForecastUncertaintySettings:
        """Compatibility accessor for callers of the prior top-level setting."""

        return self.models.forecast_uncertainty


@lru_cache(maxsize=64)
def _parse_yaml_text(text: str) -> object:
    """Parse one exact config text once; callers receive private copies."""

    return yaml.safe_load(text)


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        return deepcopy(_parse_yaml_text(path.read_text(encoding="utf-8"))) or {}
    except Exception as exc:
        raise ConfigError(f"Could not read YAML config {path}: {exc}") from exc


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ConfigError(f"Could not read JSON config {path}: {exc}") from exc


def load_settlement_config(config_dir: Path = CONFIG_DIR) -> SettlementConfig:
    """Load settlement rules additively; absent rules fail closed at lookup time."""

    path = config_dir / "settlement_v1.yaml"
    if not path.exists():
        return SettlementConfig()
    try:
        return SettlementConfig(**_read_yaml(path))
    except ConfigError:
        raise
    except Exception as exc:
        raise ConfigError(f"Settlement config validation failed: {exc}") from exc


def _inject_action_composite_weights(model_settings: dict[str, Any], config_dir: Path) -> dict[str, Any]:
    """Set ``ensemble.weights`` from ``score_engine_v3.yaml`` (``action_composite.weights``), the one weight source.

    ``model_settings.yaml`` must not carry weights (a second source is refused). A config directory without the
    score-engine file keeps no weights, and the scoring entry points then fail closed.
    """

    ensemble = dict(model_settings.get("ensemble") or {})
    if "weights" in ensemble:
        raise ConfigError(
            "model_settings.yaml ensemble.weights moved to score_engine_v3.yaml action_composite.weights; remove it here."
        )
    formula_path = config_dir / "score_engine_v3.yaml"
    if not formula_path.exists():
        return model_settings
    composite = (_read_yaml(formula_path).get("action_composite") or {}).get("weights")
    if not isinstance(composite, dict) or not composite:
        raise ConfigError("score_engine_v3.yaml has no action_composite.weights.")
    weights: dict[str, float] = {}
    for key, value in composite.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 <= float(value) < float("inf"):
            raise ConfigError(f"score_engine_v3.yaml action_composite weight is not a finite non-negative number: {key}")
        weights[str(key)] = float(value)
    return {**model_settings, "ensemble": {**ensemble, "weights": weights}}


def load_config(config_dir: Path = CONFIG_DIR) -> AppConfig:
    try:
        provider_path = config_dir / "data_providers.yaml"
        model_settings = _read_yaml(config_dir / "model_settings.yaml") if (config_dir / "model_settings.yaml").exists() else {}
        model_settings = _inject_action_composite_weights(model_settings, config_dir)
        data_providers = DataProvidersConfig(**(_read_yaml(provider_path) if provider_path.exists() else {}))
        data_providers = _apply_provider_env(data_providers, config_dir)
        return AppConfig(
            universe=_load_universe_config(config_dir),
            targets=PortfolioTargets(**(_read_yaml(config_dir / "portfolio_targets.yaml") if (config_dir / "portfolio_targets.yaml").exists() else {})),
            risks=RiskLimits(**(_read_yaml(config_dir / "risk_limits.yaml") if (config_dir / "risk_limits.yaml").exists() else {})),
            costs=CostConfig(**(_read_yaml(config_dir / "costs.yaml") if (config_dir / "costs.yaml").exists() else {})),
            models=ModelSettings(**model_settings),
            ui=UISettings(**(_read_yaml(config_dir / "ui_settings.yaml") if (config_dir / "ui_settings.yaml").exists() else {})),
            chatgpt_schema=_read_json(config_dir / "chatgpt_schema.json") if (config_dir / "chatgpt_schema.json").exists() else {},
            data_providers=data_providers,
            settlement=load_settlement_config(config_dir),
            data=DataSettings(**(_read_yaml(config_dir / "settings.yaml").get("data", {}) if (config_dir / "settings.yaml").exists() else {})),
        )
    except ConfigError:
        raise
    except Exception as exc:
        raise ConfigError(f"Config validation failed: {exc}") from exc


def resolve_provider_api_key(
    provider_name: str,
    *,
    config_dir: Path = CONFIG_DIR,
    vault: Any | None = None,
    configured_value: str | None = None,
) -> str | None:
    """Resolve a provider credential from the Windows vault, then the existing environment overlay."""

    provider_key = str(provider_name).strip()
    if not provider_key:
        raise ConfigError("Provider name cannot be empty.")
    try:
        if vault is None:
            from etf_cockpit.security.credentials import CredentialVault

            vault = CredentialVault()
        credential = vault.get(provider_key)
    except Exception:
        raise ConfigError("Provider credential could not be read from the local vault.") from None
    if credential and str(credential).strip():
        return str(credential).strip()
    try:
        env_file_values = {
            key: value
            for key, value in dotenv_values(Path(config_dir).parent / ".env").items()
            if value is not None
        }
    except Exception:
        raise ConfigError("Provider credential fallback could not be read safely.") from None
    environment_value = _env_value(_provider_env_key(provider_key, "API_KEY"), env_file_values)
    return environment_value if environment_value is not None else configured_value


def _universe_config_from_records(
    records: Any,
    *,
    allow_cross_tier_duplicates: bool = False,
    listing_metadata: dict[str, dict[str, str]] | None = None,
) -> UniverseConfig:
    listing_metadata = listing_metadata or {}
    return UniverseConfig(
        etfs=[
            ETFConfig(
                id=row.instrument_id,
                name=row.name,
                isin=row.isin if row.isin_status == "verified" else None,
                ticker=row.ticker,
                provider_symbol=row.ticker,
                exchange=(
                    getattr(row, "exchange", None)
                    or listing_metadata.get(str(row.instrument_id).casefold(), {}).get("exchange")
                    or None
                ),
                currency=row.currency,
                asset_class="equity",
                region=row.region or None,
                sector=(row.sector or listing_metadata.get(str(row.instrument_id).casefold(), {}).get("sector") or None),
                theme=(
                    row.theme
                    or listing_metadata.get(str(row.instrument_id).casefold(), {}).get("theme")
                    or None
                ),
                role="core" if row.tier == "primary" else "watchlist",
                enabled=row.enabled,
                instrument_type=row.asset_type,
                analysis_tier=row.tier,
                data_policy=row.data_policy,
                source_group=row.group,
                isin_status=row.isin_status,
                notes=row.notes,
                lifecycle=getattr(row, "lifecycle", ""),
                leveraged=row.leveraged,
                inverse=row.inverse,
            )
            for row in records
        ],
        allow_cross_tier_duplicates=allow_cross_tier_duplicates,
    )


def _load_universe_config(config_dir: Path) -> UniverseConfig:
    persisted = config_dir / "universe_store.json"
    listing_metadata: dict[str, dict[str, str]] = {}
    primary_path = config_dir / "universe.yaml"
    if primary_path.exists():
        raw = _read_yaml(primary_path)
        rows = raw.get("etfs", ()) if isinstance(raw, dict) else ()
        for item in rows if isinstance(rows, list) else ():
            if not isinstance(item, dict):
                continue
            identifier = str(item.get("id") or "").strip().casefold()
            if not identifier:
                continue
            listing_metadata[identifier] = {
                key: str(item.get(key)).strip()
                for key in ("exchange", "theme", "sector")
                if item.get(key) is not None and str(item.get(key)).strip()
            }
    if not persisted.exists():
        if not primary_path.exists():
            return UniverseConfig(etfs=[])
        candidate_dir = config_dir.parent / "data" / "raw" / "trade_candidates"
        candidates = sorted(candidate_dir.glob("yahoo_trade_candidates_*.csv")) if candidate_dir.exists() else []
        imported = import_legacy_universe(primary_path, candidates[-1] if candidates else None)
        return _universe_config_from_records(imported.records, listing_metadata=listing_metadata)
    try:
        snapshot = load_universe(config_dir.parent)
        if snapshot.integrity_errors:
            raise ValueError("persisted universe integrity failed: " + "; ".join(snapshot.integrity_errors))
        if snapshot.schema_version != 3:
            raise ValueError("legacy universe must be migrated before active use")
        return _universe_config_from_records(
            snapshot.records,
            allow_cross_tier_duplicates=snapshot.allow_cross_tier_duplicates,
            listing_metadata=listing_metadata,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ConfigError(f"Could not read persisted universe {persisted}: {exc}") from exc


def _save_provider_through_settings_revision(
    provider_key: str, active_provider: str, base_url: str, config_dir: Path
) -> bool:
    """Route the write through the revisioned settings save when a saved bundle exists.

    A direct ``data_providers.yaml`` write would leave ``settings.yaml`` pointing at a
    stale revision, so every later settings load would fail closed.  Returns False
    for installs without a saved (version >= 1) settings bundle, which keep the
    plain write because the loader re-binds their shipped default.
    """

    from etf_cockpit.core.settings_bundle import SettingsError, load_settings_bundle, save_settings

    if not (config_dir / "settings.yaml").is_file():
        return False
    root = config_dir.parent
    try:
        bundle = load_settings_bundle(root)
        if bundle.settings_version == 0:
            return False
        providers = {key: dict(value) if isinstance(value, dict) else value for key, value in bundle.providers.items()}
        section = providers.setdefault("providers", {})
        current = dict(section.get(provider_key) or {})
        current["active_provider"] = active_provider.strip() or "none"
        current["base_url"] = base_url.strip()
        current.setdefault("symbols_map", {})
        section[provider_key] = current
        save_settings(bundle.model_copy(update={"providers": providers}), expected_revision=bundle.revision, root=root)
    except SettingsError as exc:
        raise ConfigError(f"Could not save provider settings through the settings revision: {exc}") from exc
    return True


def save_provider_settings(
    provider_name: str,
    *,
    active_provider: str,
    base_url: str,
    api_key: str = "",
    config_dir: Path = CONFIG_DIR,
) -> None:
    provider_key = provider_name.strip()
    if not provider_key:
        raise ConfigError("Provider name cannot be empty.")
    provider_path = config_dir / "data_providers.yaml"
    if not _save_provider_through_settings_revision(provider_key, active_provider, base_url, config_dir):
        raw = _read_yaml(provider_path) if provider_path.exists() else {"providers": {}}
        providers = raw.setdefault("providers", {})
        current = providers.get(provider_key, {}) or {}
        current["active_provider"] = active_provider.strip() or "none"
        current["base_url"] = base_url.strip()
        current["api_key"] = ""
        current.setdefault("symbols_map", {})
        providers[provider_key] = current
        provider_path.parent.mkdir(parents=True, exist_ok=True)
        provider_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    if api_key.strip():
        _write_env_value(config_dir.parent / ".env", _provider_env_key(provider_key, "API_KEY"), api_key.strip())


def _apply_provider_env(config: DataProvidersConfig, config_dir: Path) -> DataProvidersConfig:
    env_file_values = {key: value for key, value in dotenv_values(config_dir.parent / ".env").items() if value is not None}
    provider_names = set(config.providers) | {"prices", "fx", "etf_metadata", "etf_holdings"}
    providers = {name: section.model_copy(deep=True) for name, section in config.providers.items()}
    for name in provider_names:
        section = providers.get(name, ProviderSection())
        updates: dict[str, Any] = {}
        active_provider = _env_value(_provider_env_key(name, "PROVIDER"), env_file_values)
        base_url = _env_value(_provider_env_key(name, "BASE_URL"), env_file_values)
        api_key = _env_value(_provider_env_key(name, "API_KEY"), env_file_values)
        if active_provider is not None:
            updates["active_provider"] = active_provider
        if base_url is not None:
            updates["base_url"] = base_url
        if api_key is not None:
            updates["api_key"] = api_key
        if updates:
            providers[name] = section.model_copy(update=updates)
    return DataProvidersConfig(providers=providers)


def _provider_env_key(provider_name: str, suffix: str) -> str:
    prefix = provider_name.strip().upper().replace("-", "_").replace(" ", "_")
    return f"ETF_COCKPIT_{prefix}_{suffix}"


def _env_value(key: str, env_file_values: dict[str, str]) -> str | None:
    value = os.getenv(key)
    if value is not None:
        return value
    return env_file_values.get(key)


def _write_env_value(env_path: Path, key: str, value: str) -> None:
    env_path.parent.mkdir(parents=True, exist_ok=True)
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    new_line = f'{key}="{_escape_env_value(value)}"'
    replaced = False
    for index, line in enumerate(lines):
        if line.strip().startswith(f"{key}="):
            lines[index] = new_line
            replaced = True
            break
    if not replaced:
        lines.append(new_line)
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _escape_env_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", "")
