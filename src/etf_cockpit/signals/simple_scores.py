from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
import hashlib
import json
from functools import lru_cache
from math import exp, isfinite, log, tanh
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Iterable, Literal

import numpy as np
import pandas as pd
import yaml

from etf_cockpit.data.trust_artifacts import _strict_nullable_revision_array
from etf_cockpit.core.pandas_values import bool_like_or_none as _bool_like, stripped_text_or_none as _noneable_str
from etf_cockpit.portfolio.benchmark_reference import (
    adjusted_price_binding_for_reference,
    validate_benchmark_reference,
)
from etf_cockpit.analysis.cyclical_sector_adapters import (
    CyclicalAdapterError,
    cyclical_adapter_definitions,
    cyclical_source_digest,
    cyclical_family_from_labels,
    verify_cyclical_projection,
)
from etf_cockpit.analysis.stock_evidence import StockEvidence, band_is_label_stable, label_boundaries_from, linear_score
from etf_cockpit.analysis.stock_universe import (
    financial_route_reason,
    financial_route_why,
    get_universe_evidence,
    live_decision_time,
    records_from_config,
    with_as_traded_factors,
)
from etf_cockpit.data.stock_fundamentals import load_stock_config
from etf_cockpit.core.atomic_io import AtomicWriteRequest, atomic_write_group, parquet_payload, validate_parquet_file
from etf_cockpit.core.config import AppConfig
from etf_cockpit.core.paths import BACKTESTS_DIR, DERIVED_DIR, FORECASTS_DIR, RAW_DIR, REPORTS_DIR, ROOT
from etf_cockpit.core.types import SignalResult, latest_signal
from etf_cockpit.data.classification import classification_score_state, classification_store_scope
from etf_cockpit.data.fx_data import (
    MINOR_UNIT_MAJOR_CURRENCY,
    FxRateSnapshot,
    fx_cross_rate,
    fx_rate_snapshot,
    fx_rates_for_prices,
    load_fx_rates,
)
from etf_cockpit.data.trade_candidate_analysis import load_candidate_price_binding
from etf_cockpit.data.macro_warehouse import MacroWarehouse, load_risk_free_proxy_mappings
from etf_cockpit.data.score_history import latest_sparebank_scores, project_classification_score_frame
from etf_cockpit.governance.gate_policy import resolve_authority
from etf_cockpit.data.parsed_disclosures import read_priips_kid_records
from etf_cockpit.data.reference_data import load_reference_dataset
from etf_cockpit.data.news_context import NEWS_CLEAN_PATH, load_news_items
from etf_cockpit.data.universe_store import support_decision
from etf_cockpit.data.yfinance_provider import yfinance_symbol_map_from_config
from etf_cockpit.data.universe_store import load_universe
from etf_cockpit.features.crowding import ClusterReport, CorrelationMatrix, build_correlation_clusters, correlation_matrix
from etf_cockpit.features.cash_comparison import (
    adjusted_endpoint_available_at,
    validate_cash_comparison_result,
    validated_adjusted_price_frame,
)
from etf_cockpit.features.regime import build_benchmark_attribution_lookup, build_market_regime, build_portfolio_fit_lookup
from etf_cockpit.models.calibration import calibration_lookup, evaluate_forecast_calibration, load_forecast_history, log_to_simple_return
from etf_cockpit.models.forecast_scores import (
    configured_forecast_request_identity,
    filter_forecasts_for_universe,
    forecast_component_maps,
    forecast_return_distributions,
    forecast_score_details,
    load_latest_forecasts,
)
from etf_cockpit.models.uncertainty import _freshness_age_days as _forecast_age_days
from etf_cockpit.portfolio.costs import estimate_execution_cost
from etf_cockpit.portfolio.benchmark_reference_contract import (
    BenchmarkReferenceError,
    CanonicalBenchmarkRegistry,
)
from etf_cockpit.core.research_states import (
    ALLOWED_EVIDENCE_SOURCE_IDS,
    AnalysisStatus,
    AuthorityDecision,
    GateResult,
    InternalSignalIntent,
    PortfolioReviewState,
    ResearchState,
    internal_intent_for_legacy_action,
    normalise_analysis_status,
    public_authority_payload,
    research_state_for_legacy_action,
)
from etf_cockpit.signals.strategy_templates import strategy_template_frame, strategy_template_labels, template_description
from etf_cockpit.signals.friction_edge import estimate_friction_adjusted_return, estimate_friction_edge
from etf_cockpit.signals.gates import NON_MATERIAL_SIGNAL_WARNINGS
from etf_cockpit.signals.canonical_scoring import (
    FORMULA_PATH,
    CanonicalScore,
    canonical_score_from_simple_components,
    headline_evidence_weights,
    headline_weights_for_components,
    is_certificate_without_fundamentals,
    policy_snapshot,
)


SCORE_LEGEND = (
    "8-10: strong positive evidence",
    "6-7.9: positive/watchlist evidence",
    "4-5.9: mixed/hold evidence",
    "0-3.9: weak or negative evidence",
)

PRIMARY_TIER_LABEL = "Primary tier"
SECONDARY_TIER_LABEL = "Secondary tier"
SPAREBANKEN_TIER_LABEL = "Sparebanken"
PRIMARY_ETF_GROUP_LABEL = "Primary tier - ETFs"
PRIMARY_STOCK_GROUP_LABEL = "Primary tier - stocks/equity certificates"
SECONDARY_ETF_GROUP_LABEL = "Secondary tier - ETFs"
SECONDARY_STOCK_GROUP_LABEL = "Secondary tier - stocks/equity certificates"
SPAREBANKEN_GROUP_LABEL = "Sparebanken - Norwegian savings-bank equity-certificate issuers"
PENDING_WORKFLOW_REASON = "Run Refresh yfinance data, then Run algorithms, then Run forecasting models."
CASH_MACRO_ROOT = ROOT
_CASH_COMPARISON_RETURN_WINDOW = 120


def _policy_key(asset_type: str) -> str:
    return "STOCK" if _is_stock_like_asset_type(asset_type) else "ETF"


def headline_weights(asset_type: str) -> dict[str, float]:
    """Headline evidence-composite weights for an instrument type, read from ``configs/score_engine_v3.yaml``.

    The versioned yaml (``asset_policies.<ETF|STOCK>.headline_evidence``) is the only weight source; owner rule F5
    keeps the forecast components at weight 0 there.
    """

    return headline_evidence_weights(_policy_key(asset_type))


COMPONENT_LABELS = {
    "data_quality": "Data quality",
    "momentum": "Momentum algorithm",
    "trend": "Trend algorithm",
    "risk": "Risk/volatility algorithm",
    "relative_strength": "Relative strength algorithm",
    "liquidity_cost": "Liquidity/cost algorithm",
    "etf_exposure": "ETF concentration (risk term)",
    "etf_product_quality": "ETF product quality",
    "stock_value": "Stock value algorithm",
    "stock_quality": "Stock quality algorithm",
    "analyst_revision": "Analyst/revision evidence",
    "baseline": "Baseline forecast",
    "timesfm": "TimesFM forecast",
    "toto": "Toto forecast",
}

COMPONENT_EXPLANATIONS = {
    "data_quality": "Checks yfinance freshness, adjusted-price availability, history length and obvious data gaps.",
    "momentum": "Measures recent 1-9 month price strength from yfinance adjusted prices.",
    "trend": "Checks whether price behaviour is above or below its medium and long moving averages.",
    "risk": "Scores volatility and drawdown. Smoother prices and smaller drawdowns score higher.",
    "relative_strength": "Compares the instrument with its peer set. A high score means it is leading nearby alternatives.",
    "liquidity_cost": "Estimates whether the instrument is liquid enough that spread, slippage and commission do not overwhelm the edge.",
    "etf_exposure": "Concentration risk term, not exposure attractiveness: uses available Yahoo fund holdings to assess concentration and diversification. Missing fund data stays N/A.",
    "etf_product_quality": "Scores cost (TER or KID ongoing cost), tracking difference, premium/discount and structure against peers with the same exposure/benchmark. Missing product data stays N/A, never neutral.",
    "stock_value": "Scores valuation from filings (SEC EDGAR/ESEF) or yfinance fundamentals: earnings, FCF and EBIT yields, P/E versus own history and peers. Inputs that are missing stay out and are named.",
    "stock_quality": "Scores ROE, ROIC, margin, leverage, cash conversion and growth from filings or yfinance fundamentals. Inputs that are missing stay out and are named.",
    "analyst_revision": "Adds low-authority analyst estimate/revision context (EPS estimate change and revision direction) when Yahoo exposes usable data.",
    "baseline": "Uses a simple statistical forecast from recent adjusted-price history.",
    "timesfm": "Uses the local TimesFM time-series model when a valid forecast row exists.",
    "toto": "Uses the local Toto probabilistic model when a valid forecast row exists.",
}

GOOD_SCORE_TEXT = {
    "data_quality": "Good score: fresh adjusted yfinance data with enough history and no blocking gaps.",
    "momentum": "Good score: price momentum is positive across several months.",
    "trend": "Good score: price is above medium/long trend filters.",
    "risk": "Good score: recent volatility and drawdown are controlled.",
    "relative_strength": "Good score: it is outperforming the configured or candidate peer set.",
    "liquidity_cost": "Good score: average traded value is healthy and estimated costs are small relative to the signal.",
    "etf_exposure": "Good score: holdings are available and no single holding/top-10 group dominates the ETF (low concentration risk).",
    "etf_product_quality": "Good score: the product is cheaper, tracks tighter and trades closer to NAV than its same-exposure peers.",
    "stock_value": "Good score: valuation is attractive relative to available stock evidence.",
    "stock_quality": "Good score: profitability is strong, leverage is acceptable and cash conversion is healthy.",
    "analyst_revision": "Good score: analyst revisions or estimates are improving. This is always low-authority.",
    "baseline": "Good score: the baseline forecast expects a positive risk-adjusted return.",
    "timesfm": "Good score: TimesFM generated a valid positive forecast.",
    "toto": "Good score: Toto generated a valid favourable forecast distribution.",
}

COMPONENT_SOURCE_IDS = {
    "data_quality": "yfinance:prices",
    "momentum": "yfinance:prices",
    "trend": "yfinance:prices",
    "risk": "yfinance:prices",
    "relative_strength": "yfinance:prices",
    "liquidity_cost": "yfinance:prices",
    "etf_exposure": "yfinance:holdings",
    "etf_product_quality": "issuer_document:etf_product_quality",
    "stock_value": "yfinance:fundamentals",
    "stock_quality": "yfinance:fundamentals",
    "analyst_revision": "yfinance:analyst_estimates",
    "baseline": "model:baseline",
    "timesfm": "model:timesfm",
    "toto": "model:toto",
}
CYCLICAL_SCORE_SOURCE_IDS = frozenset(item.adapter_id for item in cyclical_adapter_definitions())
KNOWN_SCORE_SOURCE_IDS = frozenset((*COMPONENT_SOURCE_IDS.values(), *CYCLICAL_SCORE_SOURCE_IDS))
# A PRIIPs KID is identified by its document hash: ``priips_kid:<64-hex>``. ``priips_kid:unavailable`` is never evidence.
_PRIIPS_KID_SOURCE_ID = re.compile(r"priips_kid:[0-9a-f]{64}", re.IGNORECASE)


def is_priips_kid_source_id(source_id: object) -> bool:
    return _PRIIPS_KID_SOURCE_ID.fullmatch(str(source_id or "").strip()) is not None


def is_known_score_source_id(source_id: object) -> bool:
    text = str(source_id or "").strip()
    return text in KNOWN_SCORE_SOURCE_IDS or is_priips_kid_source_id(text)


@dataclass(frozen=True)
class SimpleScoreComponent:
    key: str
    label: str
    score_10: float | None
    raw_score: float | None
    status: str
    explanation: str
    good_score: str
    why: str
    authority: str = "medium"
    score_role: str = "evidence"
    source_id: str | None = None
    source_authority: str | None = None
    as_of_date: str | None = None
    freshness_status: str | None = None
    conflict_id: str | None = None
    evidence_quality: float | str | None = None
    # Evidence ids this component actually holds (critical-evidence gates, #939); empty when unknown.
    inputs_used: tuple[str, ...] = ()
    inputs_configured: tuple[str, ...] = ()
    inputs_not_applicable: tuple[str, ...] = ()
    # Informational uncertainty band of score_10 (never raises a score, never bypasses a gate); None = not assessed.
    band_low: float | None = None
    band_high: float | None = None
    label_stable: bool | None = None
    # Metric dates may differ from the peer-scored component's reporting date.
    input_as_of_dates: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.source_id is None:
            object.__setattr__(self, "source_id", COMPONENT_SOURCE_IDS.get(self.key))
        if self.source_authority is None:
            dataset = str(self.source_id or "").split(":", 1)[0].casefold()
            authority = {
                "sec_edgar": "official_regulator",
                "esef": "official_filing",
                "issuer_document": "issuer_document",
                "priips_kid": "issuer_document",
                "index_methodology": "issuer_document",
                "etf_disclosures": "issuer_document",
                "yfinance": "vendor_unofficial",
                "fmp": "vendor_unofficial",
                "eodhd": "vendor_unofficial",
                "model": "model_advisory",
                "community": "manual_context",
                "news": "manual_context",
                "rss": "manual_context",
                "candle": "manual_context",
            }.get(dataset, "unknown" if not dataset else "vendor_unofficial")
            object.__setattr__(self, "source_authority", authority)

    @property
    def score_eligible(self) -> bool:
        return _component_is_score_eligible(self)

    @property
    def provenance(self) -> dict[str, object]:
        return {
            "source_id": self.source_id or "",
            "source_authority": self.source_authority or "unknown",
            "as_of_date": self.as_of_date,
            "freshness_status": self.freshness_status or "unknown",
            "conflict_id": self.conflict_id,
            "evidence_quality": self.evidence_quality,
            "score_eligible": self.score_eligible,
            "executable_authority": False,
        }


@dataclass(frozen=True)
class SimpleInstrumentScore:
    instrument_key: str
    display_id: str
    source_group: str
    asset_type: str
    name: str
    yahoo_symbol: str
    latest_date: str
    latest_price: float | None
    final_score_10: float | None
    decision: str
    one_line_reason: str
    components: list[SimpleScoreComponent]
    warnings: list[str]
    instrument_currency: str | None = None
    isin: str | None = None
    analysis_tier: str = ""
    data_policy: str = ""
    evidence_score_10: float | None = None
    evidence_quality_10: float | None = None
    risk_friction_10: float | None = None
    final_label: str = "manual_review"
    final_action: str = "manual_review"
    model_authority_label: str = "Model evidence unavailable"
    backtest_trust_label: str = "Backtest trust not yet evaluated"
    backtest_trust_score_10: float | None = None
    model_calibration_label: str = "Calibration pending"
    model_calibration_score_10: float | None = None
    market_regime_label: str = "Regime unavailable"
    market_regime_score_10: float | None = None
    portfolio_fit_label: str = "Portfolio fit not evaluated"
    portfolio_fit_score_10: float | None = None
    strategy_templates: list[str] | None = None
    strategy_template_label: str = "no_template"
    strategy_template_descriptions: str = "No template matched. Treat the row as a general evidence review."
    evidence_sample_days: int | None = None
    evidence_maturity_state: str = "unknown"
    evidence_maturity_label: str = "Evidence maturity unknown"
    too_good_to_be_true_warning: str = "No sanity warning"
    evidence_sanity_warnings: list[str] | None = None
    evidence_warning_count: int = 0
    benchmark_id: str | None = None
    benchmark_period_days: int | None = None
    benchmark_return: float | None = None
    instrument_period_return: float | None = None
    benchmark_beta: float | None = None
    benchmark_correlation: float | None = None
    alpha_proxy: float | None = None
    alpha_t_stat: float | None = None
    benchmark_attribution_label: str = "Benchmark attribution pending"
    cash_instrument_return: float | None = None
    cash_return: float | None = None
    excess_over_cash: float | None = None
    cash_instrument_id: str | None = None
    cash_currency: str | None = None
    cash_unit: str | None = None
    cash_dataset_kind: str | None = None
    cash_start_date: str | None = None
    cash_end_date: str | None = None
    cash_horizon_years: float | None = None
    cash_rate: float | None = None
    cash_vintage: str | None = None
    cash_comparison_status: str = "unavailable"
    cash_comparison_reason: str | None = "Cash comparison unavailable; no caller-provided mapping result."
    cash_source_id: str | None = None
    cash_source_authority: str | None = None
    cash_source_checksum: str | None = None
    cash_source_terms: str | None = None
    cash_methodology: str | None = None
    cash_mapping_methodology: str | None = None
    cash_day_count: str | None = None
    cash_compounding: str | None = None
    cash_reinvestment: str | None = None
    cash_effective_at: str | None = None
    cash_published_at: str | None = None
    cash_available_at: str | None = None
    cash_curve_id: str | None = None
    cash_curve_version: str | None = None
    cash_curve_revision: int | None = None
    cash_curve_type: str | None = None
    cash_extrapolation_allowed: bool | None = None
    cash_fallback: bool | None = None
    cash_fallback_from: str | None = None
    cash_interpolation: str | None = None
    cash_freshness: str | None = None
    cash_freshness_status: str | None = None
    cash_decision_time: str | None = None
    cash_knowledge_cutoff: str | None = None
    inflation_context: object = None
    sector_theme_warning: str = "Sector/theme exposure not evaluated"
    backtest_validity: str = "not_evaluated"
    model_contamination_risk: str = "not_evaluated"
    model_authority_reason: str = "Model authority not evaluated"
    calibration_required: bool = True
    rank: int | None = None
    score_rank: int | None = None
    model_versions_used: dict[str, str] | None = None
    forecast_status: str = "unavailable"
    news_inventory: int | None = None
    gross_expected_edge_bps: float | None = None
    estimated_total_cost_bps: float | None = None
    net_expected_edge_bps: float | None = None
    edge_to_cost_ratio: float | None = None
    cost_stress_scenario: str = "not_evaluated"
    crowding_cluster_id: str | None = None
    crowding_cluster_label: str = "Correlation clustering unavailable"
    crowding_warning: str = "correlation_clustering_unavailable"
    crowding_average_peer_correlation: float | None = None
    crowding_sample_size: int | None = None
    crowding_as_of: str | None = None
    crowding_source_dataset: str = "adjusted_price_returns"
    crowding_pair_sample_size: int | None = None
    crowding_cluster_weight: float | None = None
    crowding_cluster_risk_contribution: float | None = None
    crowding_ranking_coverage: float | None = None
    crowding_top_ranked_concentration: float | None = None
    crowding_top_ranked_theme_concentration: float | None = None
    crowding_top_ranked_theme_warning: str = "no_theme_concentration_warning"
    sector_return: float | None = None
    sector_relative_return: float | None = None
    sector_beta: float | None = None
    sector_correlation: float | None = None
    sector_alpha_proxy: float | None = None
    sector_attribution_status: str = "N/A"
    attribution_sample_size: int | None = None
    attribution_as_of: str | None = None
    attribution_source_dataset: str = "adjusted_price_returns"
    theme_return: float | None = None
    theme_relative_return: float | None = None
    theme_beta: float | None = None
    theme_correlation: float | None = None
    theme_alpha_proxy: float | None = None
    theme_attribution_status: str = "N/A"
    theme_sample_size: int | None = None
    friction_status: str = "unavailable"
    friction_reason: str = "Friction-adjusted edge unavailable."
    gross_expected_return: float | None = None
    q10_expected_return: float | None = None
    q50_expected_return: float | None = None
    q90_expected_return: float | None = None
    expected_return_horizon_days: int | None = None
    net_q10_expected_return: float | None = None
    net_expected_return: float | None = None
    net_q90_expected_return: float | None = None
    expected_return_order_value_eur: float | None = None
    expected_return_cost_bps: float | None = None
    expected_return_cost_eur: float | None = None
    expected_return_cost_ratio: float | None = None
    expected_return_distribution_version: str = "expected-return-distribution.v1"
    expected_return_source_dataset: str = "forecast_return_distribution"
    # v2 public authority fields.  ``final_action`` is retained solely as an
    # internal compatibility seam and is omitted by ``to_v2_dict``.
    research_state: ResearchState = ResearchState.MANUAL_REVIEW
    portfolio_review_state: PortfolioReviewState = PortfolioReviewState.NOT_APPLICABLE
    analysis_status: AnalysisStatus = "unavailable"
    research_promotion_allowed: bool = False
    portfolio_review_allowed: bool = False
    execution_allowed: Literal[False] = False
    legacy_action: str | None = None
    internal_intent: InternalSignalIntent = InternalSignalIntent.NONE
    migration_version: str = "2.0"
    gate_policy_version: str = "unavailable"
    gate_policy_checksum: str = "unavailable"
    schema_version: str = "2.0"
    authority_decision: AuthorityDecision | None = None
    canonical_score: CanonicalScore | None = None
    # Informational headline uncertainty band (p10/p90 equivalent); None = not assessed. Never raises the score.
    score_band_low: float | None = None
    score_band_high: float | None = None
    label_stable: bool | None = None
    score_band_basis: str | None = None
    classification_version_id: str = "unavailable"
    classification_invalidation_hash: str = "unavailable"
    classification_dependency_status: str = "legacy_unbound"
    identity_conflict_reason: str | None = None
    # Gate-class hint from the instrument's sector (``bank``); not an input to any score, only selects the gate set (#939).
    business_model: str | None = None

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "research_state", ResearchState(str(self.research_state)))
        except ValueError:
            object.__setattr__(self, "research_state", ResearchState.MANUAL_REVIEW)
        try:
            object.__setattr__(self, "portfolio_review_state", PortfolioReviewState(str(self.portfolio_review_state)))
        except ValueError:
            object.__setattr__(self, "portfolio_review_state", PortfolioReviewState.NOT_APPLICABLE)
        if self.legacy_action is None:
            object.__setattr__(self, "legacy_action", str(self.final_action).strip() or None)
        if self.research_state is ResearchState.MANUAL_REVIEW:
            object.__setattr__(self, "research_state", research_state_for_legacy_action(self.final_action))
        if self.internal_intent is InternalSignalIntent.NONE:
            object.__setattr__(self, "internal_intent", internal_intent_for_legacy_action(self.final_action))
        raw_analysis_status = str(self.analysis_status or "").strip().casefold()
        valid_analysis_status = raw_analysis_status in {"complete", "partial", "unavailable"}
        object.__setattr__(self, "analysis_status", normalise_analysis_status(raw_analysis_status))
        if self.authority_decision is not None:
            decision = self.authority_decision
            object.__setattr__(self, "research_state", decision.research_state)
            object.__setattr__(self, "portfolio_review_state", decision.portfolio_review_state)
            object.__setattr__(self, "analysis_status", decision.analysis_status)
            object.__setattr__(self, "research_promotion_allowed", decision.research_promotion_allowed)
            object.__setattr__(self, "portfolio_review_allowed", decision.portfolio_review_allowed)
            object.__setattr__(self, "gate_policy_version", decision.gate_policy_version)
            object.__setattr__(self, "gate_policy_checksum", decision.gate_policy_checksum)
        else:
            # Direct compatibility construction remains fail-closed.
            object.__setattr__(self, "research_promotion_allowed", False)
            object.__setattr__(self, "portfolio_review_allowed", False)
        # A typed authority decision is final: its unavailable status is never re-derived into a better one.
        if valid_analysis_status and self.analysis_status == "unavailable" and self.authority_decision is None:
            if self.final_score_10 is None:
                derived: AnalysisStatus = "unavailable"
            elif self.warnings:
                derived = "partial"
            else:
                derived = "complete"
            object.__setattr__(self, "analysis_status", derived)
        cash_fields = tuple(
            field_name
            for field_name in self.__dataclass_fields__
            if field_name.startswith("cash_")
        ) + ("excess_over_cash",)
        cash_payload = {
            (
                "cash_return"
                if field_name == "cash_return"
                else field_name[5:] if field_name.startswith("cash_") else field_name
            ): getattr(self, field_name)
            for field_name in cash_fields
        }
        cash_payload["status"] = cash_payload.pop(
            "comparison_status", self.cash_comparison_status
        )
        cash_payload["reason"] = cash_payload.pop(
            "comparison_reason", self.cash_comparison_reason
        )
        cash_payload["execution_allowed"] = False
        status_value = cash_payload["status"]
        raw_status = status_value if isinstance(status_value, str) else "unavailable"
        expected_currency = (
            self.instrument_currency.strip().upper()
            if isinstance(self.instrument_currency, str)
            else ""
        )
        if raw_status == "available" and (
            len(expected_currency) != 3 or not expected_currency.isalpha()
        ):
            expected_currency = "__invalid_instrument_currency__"
        validated_cash = validate_cash_comparison_result(
            cash_payload,
            expected_currency=expected_currency if raw_status == "available" else None,
            expected_instrument_id=self.display_id if raw_status == "available" else None,
        )
        if validated_cash.status != "available":
            for field_name in cash_fields:
                if field_name == "cash_comparison_status":
                    object.__setattr__(self, field_name, "unavailable")
                elif field_name == "cash_comparison_reason":
                    object.__setattr__(
                        self,
                        field_name,
                        validated_cash.reason
                        or "Cash comparison unavailable; invalid direct score evidence.",
                    )
                else:
                    object.__setattr__(self, field_name, None)
            object.__setattr__(self, "inflation_context", None)
        object.__setattr__(self, "execution_allowed", False)

    def to_v2_dict(self) -> dict[str, object]:
        payload = public_authority_payload(
            research_state=self.research_state,
            portfolio_review_state=self.portfolio_review_state,
            analysis_status=self.analysis_status,
            research_promotion_allowed=self.research_promotion_allowed,
            portfolio_review_allowed=self.portfolio_review_allowed,
            legacy_action=self.legacy_action,
            migration_version=self.migration_version,
            gate_policy_version=self.gate_policy_version,
            gate_policy_checksum=self.gate_policy_checksum,
            authority_decision=self.authority_decision,
        )
        if self.canonical_score is not None:
            payload["canonical_score"] = self.canonical_score.as_dict()
        return payload

    def to_public_dict(self) -> dict[str, object]:
        return self.to_v2_dict()

    @property
    def model_readiness(self) -> dict[str, object]:
        """Advisory availability only; never an input to deterministic labels."""
        return _model_readiness(self.components)

    @property
    def valid_component_count(self) -> int:
        return sum(1 for component in self.components if component.score_eligible)

    @property
    def total_component_count(self) -> int:
        return len(self.components)

    @property
    def evidence_component_counts(self) -> tuple[int, int]:
        """(usable, configured) weighted evidence components: the one pair every page shows as "N of M"."""

        return _evidence_component_counts(self.asset_type, self.components)

    @property
    def score_coverage(self) -> float:
        weights = _headline_weights_for_components(_policy_key(self.asset_type), self.asset_type, self.components)
        configured_weight = sum(weights.values())
        active_weight = sum(
            float(weights.get(component.key, 0.0))
            for component in self.components
            if component.score_eligible and float(weights.get(component.key, 0.0)) > 0
        )
        return round(active_weight / configured_weight, 6) if configured_weight > 0 else 0.0

    @property
    def missing_components(self) -> tuple[str, ...]:
        weights = _headline_weights_for_components(_policy_key(self.asset_type), self.asset_type, self.components)
        eligible_keys = {component.key for component in self.components if component.score_eligible}
        return tuple(key for key, weight in weights.items() if weight > 0 and key not in eligible_keys)

    @property
    def unavailable_risk_terms(self) -> tuple[str, ...]:
        """Risk-role terms (e.g. FPQ etf_exposure) with no usable value.

        They carry no headline weight, so they never lower headline coverage; this keeps the gap explicit.
        """

        return tuple(
            component.key for component in self.components if component.score_role == "risk_friction" and not component.score_eligible
        )

    @property
    def unavailable_risk_terms_reason(self) -> str:
        return " | ".join(
            f"{component.key}: {component.why}"
            for component in self.components
            if component.score_role == "risk_friction" and not component.score_eligible
        )


@dataclass(frozen=True)
class SimpleScoreGroup:
    key: str
    label: str
    scores: list[SimpleInstrumentScore]


SCORE_GROUP_ORDER = (
    "primary_etf",
    "primary_stock",
    "secondary_etf",
    "secondary_stock",
    "sparebanken",
)

SCORE_GROUP_LABELS = {
    "primary_etf": PRIMARY_ETF_GROUP_LABEL,
    "primary_stock": PRIMARY_STOCK_GROUP_LABEL,
    "secondary_etf": SECONDARY_ETF_GROUP_LABEL,
    "secondary_stock": SECONDARY_STOCK_GROUP_LABEL,
    "sparebanken": SPAREBANKEN_GROUP_LABEL,
}


def source_group_for_analysis_tier(analysis_tier: object) -> str:
    tier = str(analysis_tier or "").strip().lower()
    if tier == "sparebanken":
        return SPAREBANKEN_TIER_LABEL
    if tier == "primary":
        return PRIMARY_TIER_LABEL
    return SECONDARY_TIER_LABEL


def score_group_key(score: SimpleInstrumentScore) -> str:
    tier = str(score.analysis_tier or "").strip().lower()
    source_group = str(score.source_group or "").strip().lower()
    if tier == "sparebanken" or source_group == SPAREBANKEN_TIER_LABEL.lower():
        return "sparebanken"
    asset_bucket = "etf" if score.asset_type == "ETF" else "stock"
    tier_bucket = "primary" if tier == "primary" or source_group == PRIMARY_TIER_LABEL.lower() else "secondary"
    return f"{tier_bucket}_{asset_bucket}"


def group_simple_scores(scores: list[SimpleInstrumentScore]) -> list[SimpleScoreGroup]:
    grouped: dict[str, list[SimpleInstrumentScore]] = {key: [] for key in SCORE_GROUP_ORDER}
    for score in scores:
        grouped.setdefault(score_group_key(score), []).append(score)
    return [SimpleScoreGroup(key=key, label=SCORE_GROUP_LABELS[key], scores=grouped.get(key, [])) for key in SCORE_GROUP_ORDER]


def raw_to_score_10(raw_score: float | int | None) -> float | None:
    if raw_score is None:
        return None
    try:
        value = float(raw_score)
    except Exception:
        return None
    if not isfinite(value):
        return None
    return round((_clamp(value) + 1.0) * 5.0, 1)


def decision_from_score(score_10: float | None) -> str:
    if score_10 is None:
        return "Manual Review"
    if score_10 >= 8.0:
        return "Strong Evidence Candidate"
    if score_10 >= 6.5:
        return "Positive Evidence Candidate"
    if score_10 >= 5.0:
        return "Watchlist"
    if score_10 >= 4.0:
        return "Hold Context"
    return "Weak Evidence Review"


def combine_component_scores(
    components: Iterable[SimpleScoreComponent],
    weights: dict[str, float] | None = None,
) -> tuple[float | None, float | None]:
    weight_map = weights or headline_weights("ETF")
    weighted = 0.0
    total_weight = 0.0
    for component in components:
        if not _component_is_score_eligible(component):
            continue
        weight = float(weight_map.get(component.key, 0.0))
        if weight <= 0:
            continue
        weighted += _clamp(component.raw_score) * weight
        total_weight += weight
    if total_weight <= 0:
        return None, None
    raw = weighted / total_weight
    return round(raw, 4), raw_to_score_10(raw)


def _component_is_score_eligible(component: SimpleScoreComponent) -> bool:
    source_id = str(component.source_id or "").strip()
    status = str(component.status or "").strip().lower()
    source_dataset = source_id.split(":", 1)[0].lower() if source_id else ""
    as_of_date = str(component.as_of_date or "").strip()
    freshness_status = str(component.freshness_status or "").strip().lower()
    authority = str(component.source_authority or "").strip().lower()
    allowed_datasets = {
        "yfinance",
        "sec_edgar",
        "esef",
        "issuer_document",
        "priips_kid",
        "index_methodology",
        "etf_disclosures",
        "fmp",
        "eodhd",
        "alphavantage",
        "stooq",
        "sector",
    }
    return (
        component.raw_score is not None
        and component.score_10 is not None
        and bool(source_id)
        and (is_known_score_source_id(source_id) or source_dataset in allowed_datasets)
        and source_id.casefold() != "priips_kid:unavailable"
        and status == "ok"
        and source_dataset not in {"model", "community", "news", "rss", "candle"}
        and authority not in {"model_advisory", "manual_context", "community", "model"}
        and bool(as_of_date)
        and bool(freshness_status)
        and freshness_status not in {"stale", "stale_block", "unavailable", "missing", "missing_or_pending", "not_checked", "unknown"}
        and not component.conflict_id
    )


def _generate_missing_price_signals(
    config: AppConfig,
    signals: list[SignalResult],
    prices: pd.DataFrame,
) -> tuple[list[SignalResult], dict[str, str]]:
    enabled_ids = set(config.universe.enabled_ids)
    signal_ids = {str(signal.etf_id) for signal in signals}
    missing_ids = enabled_ids - signal_ids
    if not missing_ids or prices.empty or not {"etf_id", "date"}.issubset(prices.columns):
        return signals, {}
    from etf_cockpit.features.feature_pipeline import RELATIVE_STRENGTH_FALLBACK_ANCHOR

    anchor = RELATIVE_STRENGTH_FALLBACK_ANCHOR if prices["etf_id"].astype(str).eq(RELATIVE_STRENGTH_FALLBACK_ANCHOR).any() else None
    frame = prices.loc[prices["etf_id"].astype(str).isin(missing_ids | ({anchor} if anchor else set()))].copy()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.date
    frame = frame.loc[frame["date"].notna()]
    if frame.empty:
        return signals, {}
    decision_date = max(frame["date"])
    signal_dates = [parsed for signal in signals if (parsed := _parse_date(signal.signal_date)) is not None]
    if signal_dates:
        decision_date = min(decision_date, max(signal_dates))
    frame = frame.loc[frame["date"] <= decision_date]
    failures: dict[str, str] = {}
    for instrument_id in missing_ids:
        rows = frame.loc[frame["etf_id"].astype(str).eq(instrument_id)]
        if rows.empty:
            continue
        failures[instrument_id] = (
            f"Signal processing could not produce a score for {instrument_id}: "
            "price-derived signal calculation failed."
        )
    try:
        from etf_cockpit.data.validation import validate_prices
        from etf_cockpit.features.feature_pipeline import (
            attach_eur_basis,
            compute_features,
            eur_basis_prices,
            latest_features,
        )
        from etf_cockpit.signals.signal_pipeline import generate_signals

        # Same EUR total-return basis as the main feature path; a session without FX stays unavailable.
        try:
            fx_rates = fx_rates_for_prices(frame)
        except Exception:
            fx_rates = pd.DataFrame()
        eur_basis = eur_basis_prices(
            frame,
            fx_rates,
            configured_currency={etf.id: etf.currency for etf in config.universe.etfs},
            known_by=f"{decision_date.isoformat()}T23:59:59+00:00",
        )
        features = attach_eur_basis(compute_features(eur_basis.frame, benchmark_etf_id=anchor), eur_basis)
        latest = latest_features(features, decision_date)
        latest = latest.loc[latest["etf_id"].astype(str).isin(missing_ids)]
        if latest.empty:
            return signals, failures
        # Relative strength is measured against the broad-market anchor; without its prices
        # it stays unavailable (the instrument's own series is not a benchmark).
        if anchor is None:
            for column in ("relative_strength_60d", "relative_strength_120d"):
                if column in latest.columns:
                    latest[column] = pd.NA
        holdings = pd.DataFrame(columns=["etf_id", "current_weight", "market_value_eur"])
        data_report = validate_prices(frame, as_of_date=decision_date)
        generated = generate_signals(
            config,
            latest,
            holdings,
            data_report,
            as_of_date=decision_date,
            publish=False,
        )
    except Exception as exc:
        reason = f"Signal processing failed: {type(exc).__name__}: {exc}"
        return signals, {instrument_id: reason for instrument_id in failures}
    generated_by_id = {str(signal.etf_id): signal for signal in generated}
    additions = [generated_by_id[instrument_id] for instrument_id in sorted(missing_ids) if instrument_id in generated_by_id]
    for instrument_id in missing_ids:
        if instrument_id in generated_by_id:
            failures.pop(instrument_id, None)
        elif instrument_id in failures:
            failures[instrument_id] = (
                f"Signal processing returned no result for {instrument_id} despite local price history."
            )
    return [*signals, *additions], failures


@policy_snapshot()  # one read of each score policy per live build: universe, candidates and ranking (SP-4)
def build_simple_instrument_scores(
    config: AppConfig,
    signals: list[SignalResult],
    forecasts: pd.DataFrame,
    prices: pd.DataFrame,
    *,
    universe_revision: str | None = None,
    cash_comparison_lookup: Mapping[str, Mapping[str, object]] | None = None,
    benchmark_data_id: str | None = None,
    benchmark_reference: Mapping[str, object] | None = None,
    benchmark_registry: CanonicalBenchmarkRegistry | None = None,
    reference_identity: Mapping[str, object] | None = None,
    peer_member_ids: tuple[str, ...] | None = None,
    cash_observation_time: object | None = None,
    cyclical_projections: Mapping[str, object] | None = None,
) -> list[SimpleInstrumentScore]:
    signals, missing_signal_reasons = _generate_missing_price_signals(config, signals, prices)
    if universe_revision is None:
        universe_revision = load_universe().revision
    price_binding = adjusted_price_binding_for_reference(prices, reference_identity)
    request_identity = configured_forecast_request_identity(config)
    if reference_identity is None:
        # Relative score consumers must not accept a legacy forecast frame.
        forecasts = forecasts.iloc[0:0].copy()
    else:
        forecasts = filter_forecasts_for_universe(
            forecasts,
            universe_revision,
            reference_identity=reference_identity,
            price_binding=price_binding,
            forecast_request_identity=request_identity,
        )
    candidate_report, _candidate_report_path = load_latest_candidate_report()
    candidate_price_binding = load_candidate_price_binding()
    candidate_forecasts = (
        load_latest_forecasts(
            "yfinance_candidate_forecasts_*.csv",
            FORECASTS_DIR,
            universe_revision=universe_revision,
            reference_identity=reference_identity,
            price_binding=candidate_price_binding,
            forecast_request_identity=request_identity,
        )
        if reference_identity is not None and price_binding is not None and candidate_price_binding is not None
        else pd.DataFrame()
    )
    forecast_history = load_forecast_history()
    analysis_reference = (benchmark_reference or {}).get("analysis")
    reference_decision_time = analysis_reference.get("decision_time") if isinstance(analysis_reference, Mapping) else None
    newest_signal = latest_signal(signals)
    decision_as_of = newest_signal.signal_date if newest_signal is not None else _parse_date(reference_decision_time)
    calibration = evaluate_forecast_calibration(forecast_history, prices)
    calibration_by_id = calibration_lookup(calibration)
    regime = build_market_regime(
        prices,
        candidate_report,
        benchmark_id=benchmark_data_id,
        benchmark_reference=benchmark_reference,
        benchmark_registry=benchmark_registry,
        peer_member_ids=peer_member_ids,
    )
    portfolio_fit = build_portfolio_fit_lookup(
        prices,
        benchmark_id=benchmark_data_id,
        benchmark_reference=benchmark_reference,
        benchmark_registry=benchmark_registry,
        peer_member_ids=peer_member_ids,
    )
    enabled = set(config.universe.enabled_ids)
    metadata: dict[str, object] = {
        etf.id: {"sector": etf.sector, "theme": etf.theme}
        for etf in config.universe.etfs
        if etf.id in enabled
    }
    benchmark_attribution = build_benchmark_attribution_lookup(
        prices,
        benchmark_id=benchmark_data_id,
        metadata=metadata,
        benchmark_reference=benchmark_reference,
        benchmark_registry=benchmark_registry,
        peer_member_ids=peer_member_ids,
    )
    # The ordinary score path resolves the official local curve evidence once;
    # callers may still inject a previously resolved lookup for replay/tests.
    if cash_comparison_lookup is None:
        cash_request = _canonical_cash_request(
            benchmark_reference,
            reference_identity,
            benchmark_registry=benchmark_registry,
        )
        if cash_request is None:
            cash_comparison_lookup = _unavailable_cash_lookup(
                config,
                "Canonical cash reference is unavailable for the declared calculation window.",
            )
        else:
            cash_comparison_lookup = _build_local_cash_comparison_lookup(
                config,
                prices,
                as_of=cash_observation_time,
                canonical_cash_request=cash_request,
            )
    else:
        cash_comparison_lookup = dict(cash_comparison_lookup)
    # One correlation matrix for both cluster builds (same prices, window and as_of).
    correlations = correlation_matrix(prices)
    crowding = build_correlation_clusters(prices, metadata, matrix=correlations)
    backtest_trust = _backtest_trust_lookup(universe_revision=universe_revision)
    universe_scores = build_universe_simple_scores(
        config,
        signals,
        forecasts,
        prices,
        calibration_by_id=calibration_by_id,
        regime=regime,
        portfolio_fit=portfolio_fit,
        benchmark_attribution=benchmark_attribution,
        cash_comparison_lookup=cash_comparison_lookup,
        crowding=crowding,
        backtest_trust=backtest_trust,
        missing_signal_reasons=missing_signal_reasons,
        cyclical_projections=cyclical_projections,
        decision_time=_analysis_decision_time(reference_decision_time, decision_as_of),
    )
    candidate_scores = build_candidate_simple_scores(
        candidate_report,
        candidate_forecasts,
        calibration_by_id=calibration_by_id,
        regime=regime,
        include_latest_input=True,
        decision_date=decision_as_of,
        excluded_instrument_ids=config.universe.by_id(),
        cyclical_projections=cyclical_projections,
        decision_time=_analysis_decision_time(reference_decision_time, decision_as_of),
    )
    return rank_and_finalize_scores([*universe_scores, *candidate_scores], prices, metadata, correlations=correlations)


def rank_and_finalize_scores(
    scores: list[SimpleInstrumentScore],
    prices: pd.DataFrame,
    metadata: Mapping[str, object],
    *,
    news_inventory: Mapping[str, int] | None = None,
    correlations: CorrelationMatrix | ClusterReport | None = None,
) -> list[SimpleInstrumentScore]:
    """Order, rank and attach crowding, identity, classification, evidence, authority and canonical score (one path).

    ``news_inventory`` None reads the stored news counts (live); a historical caller passes ``{}`` because the stored
    news inventory carries no point-in-time view. ``correlations`` is the session's ``correlation_matrix(prices)``.
    """

    identity_conflicts = _identity_conflict_reasons(score.display_id for score in scores)
    with classification_store_scope(ROOT):  # one classification store open for all scores, not one per score
        scores = [
            _with_critical_evidence(
                _with_classification_dependency(_with_identity_conflict(score, identity_conflicts.get(score.display_id)))
            )
            for score in scores
        ]
    scores = sorted(
        scores,
        key=lambda item: (
            item.final_score_10 is None,
            -item.final_score_10 if item.final_score_10 is not None else 1.0,
            _is_sparebank_ec_asset_type(item.asset_type),
            item.display_id,
        ),
    )
    # Concentration evidence is intentionally scoped to an explicit top-ranked
    # cohort. Including every scored row with equal weight would turn the
    # crowding summary into a universe average unrelated to the ranked ideas.
    ranked_instruments = [
        score.display_id
        for score in scores
        if score.final_score_10 is not None and not _is_sparebank_ec_asset_type(score.asset_type)
    ][:10]
    ranked_crowding = build_correlation_clusters(
        prices,
        metadata,
        ranked_instruments=ranked_instruments,
        weights={instrument_id: 1.0 for instrument_id in ranked_instruments},
        matrix=correlations,
    )
    ranked_crowding_lookup = {row.instrument_id: row for row in ranked_crowding.rows}
    news_lookup = _news_inventory_lookup() if news_inventory is None else news_inventory
    ordinary_ranks = {score.display_id: index for index, score in enumerate(
        (score for score in scores if score.final_score_10 is not None and not _is_sparebank_ec_asset_type(score.asset_type)), start=1
    )}
    ranked = [
        replace(
            score,
            rank=ordinary_ranks.get(score.display_id),
            score_rank=ordinary_ranks.get(score.display_id),
            news_inventory=news_lookup.get(score.display_id),
            forecast_status=_forecast_status_for_components(score.components),
            **_crowding_fields_for_score(ranked_crowding_lookup.get(score.display_id)),
        )
        for score in scores
    ]
    return [_attach_authority(score) for score in ranked]


def _identity_projection_conflict_reason(projection: Mapping[str, object]) -> str | None:
    conflicts = projection.get("identity_conflicts", ())
    if isinstance(conflicts, (list, tuple)):
        manual_conflicts = [
            item
            for item in conflicts
            if isinstance(item, Mapping) and bool(item.get("requires_manual_review"))
        ]
        if manual_conflicts:
            reasons = [
                str(item.get("reason") or "Identity conflict requires manual review.").strip()
                for item in manual_conflicts
            ]
            return " ".join(dict.fromkeys(reason for reason in reasons if reason))
    if str(projection.get("identity_resolution_state") or "").casefold() == "quarantined":
        return "Identity resolution is quarantined and requires manual review."
    return None


def _identity_conflict_reasons(instrument_ids: Iterable[str]) -> dict[str, str]:
    """Read explicit unresolved identity conflicts without making classification a score gate."""

    ids = tuple(dict.fromkeys(str(value) for value in instrument_ids if str(value).strip()))
    if not ids:
        return {}
    try:
        from etf_cockpit.data.identity_master import IdentityMasterSchemaError, IdentityMasterStore, identity_master_exists

        if not identity_master_exists(ROOT):
            return {}
        with IdentityMasterStore(ROOT, read_only=True) as store:
            result: dict[str, str] = {}
            for instrument_id in ids:
                try:
                    projection = store.projection(instrument_id)
                except (KeyError, ValueError):
                    continue
                reason = _identity_projection_conflict_reason(projection)
                if reason:
                    result[instrument_id] = reason
            return result
    except (IdentityMasterSchemaError, OSError, ValueError):
        return {}


def _with_identity_conflict(
    score: SimpleInstrumentScore,
    reason: str | None,
) -> SimpleInstrumentScore:
    reason = reason or score.identity_conflict_reason
    if not reason or _is_sparebank_ec_asset_type(score.asset_type):
        return score
    return replace(
        score,
        final_score_10=None,
        evidence_score_10=None,
        evidence_quality_10=None,
        risk_friction_10=None,
        rank=None,
        score_rank=None,
        decision="Manual Review",
        one_line_reason=reason,
        final_label="manual_review",
        final_action="manual_review",
        canonical_score=None,
        score_band_low=None,
        score_band_high=None,
        label_stable=None,
        score_band_basis=None,
        legacy_action="manual_review",
        research_state=ResearchState.MANUAL_REVIEW,
        internal_intent=InternalSignalIntent.NONE,
        authority_decision=None,
        warnings=list(dict.fromkeys([*score.warnings, reason])),
        identity_conflict_reason=reason,
    )


def _with_classification_dependency(score: SimpleInstrumentScore) -> SimpleInstrumentScore:
    if _is_sparebank_ec_asset_type(score.asset_type):
        return score
    state = classification_score_state(ROOT, score.display_id)
    if str(state.get("status")) == "unavailable":
        reason = "Classification context is unavailable; available score components remain included."
        return replace(
            score,
            warnings=list(dict.fromkeys([*score.warnings, "classification_unavailable"])),
            one_line_reason=f"{score.one_line_reason} {reason}".strip(),
            classification_version_id=str(state.get("version_id") or "unavailable"),
            classification_invalidation_hash=str(state.get("invalidation_token") or "unavailable"),
            classification_dependency_status="classification_unavailable",
        )
    return replace(
        score,
        classification_version_id=str(state.get("version_id") or "unavailable"),
        classification_invalidation_hash=str(state.get("invalidation_token") or "unavailable"),
        classification_dependency_status="current",
    )


_BANK_SECTORS = frozenset({"bank", "banks", "savings bank", "savings banks", "savings_banks", "savings_bank"})


def _business_model_for_sector(sector: object) -> str | None:
    """``bank`` for the configured bank sectors (the same labels stock fundamentals exclude), else ``None``."""

    return "bank" if str(sector or "").strip().casefold() in _BANK_SECTORS else None


def _sparebank_evidence_ids(display_id: str, *, decision_time: object) -> dict[str, str | None]:
    """Capital and owner-claim evidence ids (with the native row's as-of date) a Sparebank EC holds.

    A fully covered axis is the only proof: the owner-claim axis is partial until the eierbrøk is resolved, and the
    capital axis is partial until its CET1 inputs exist. No stored native row means no evidence (fails closed).
    """

    row = latest_sparebank_scores(decision_time=decision_time).get(str(display_id))
    if row is None or row.get("final_combined_score_10") is None:
        return {}
    missing = {part for part in str(row.get("missing_components") or "").split("|") if part}
    as_of = _noneable_str(row.get("data_as_of_date"))
    held: dict[str, str | None] = {}
    if "owner_claim_integrity" not in missing:
        held.update({"eierbrok": as_of, "equity_certificates": as_of})
    if "capital_liquidity_resilience" not in missing:
        held["cet1_ratio"] = as_of
    return held


def _critical_evidence_dated(score: SimpleInstrumentScore) -> dict[str, str | None]:
    """Evidence ids the score holds with their as-of date: eligible component keys, inputs used, identity.

    Each id carries the date of the component that holds it; identity is static metadata (no date).
    """

    held: dict[str, str | None] = {}

    def add(item: str, as_of: str | None) -> None:
        if as_of is not None or item not in held:
            held[item] = as_of

    for component in score.components:
        if not component.score_eligible:
            continue
        add(component.key, component.as_of_date)
        for item in component.inputs_used:
            add(item, dict(component.input_as_of_dates).get(item, component.as_of_date))
        for item, as_of in component.input_as_of_dates:
            add(item, as_of)
    if str(score.isin or "").strip() or str(score.yahoo_symbol or "").strip():
        add("identity", None)
    if _is_sparebank_ec_asset_type(score.asset_type):
        for item, as_of in _sparebank_evidence_ids(score.display_id, decision_time=score.latest_date).items():
            add(item, as_of)
    return held


def _critical_evidence_ids_of(score: SimpleInstrumentScore) -> set[str]:
    """Evidence ids the score holds (without dates)."""

    return set(_critical_evidence_dated(score))


def _with_critical_evidence(score: SimpleInstrumentScore) -> SimpleInstrumentScore:
    """The score gate for labels: a failed gate or an unavailable score turns a Buy-type label into Insufficient evidence.

    The canonical score is built here (through the same gate function) and attached, so the label and the v3 values can
    never disagree; the descriptive scores stay visible. Banks (sector ``Banks``) use the BANK gate set (capital plus
    owner claim) and Sparebank ECs, including the generic score shown while the native scorecard is pending, need a
    confirmed eierbrøk and capital evidence from the stored native row.
    """

    if score.identity_conflict_reason is not None:
        return score
    from etf_cockpit.analysis.decision import gates

    score = _with_canonical_score(score)
    canonical = score.canonical_score
    if not gates.is_buy_label(score.final_label):
        return score
    if canonical is not None:
        failed = gates.failed_gates(canonical.critical_gates)
        unavailable = canonical.unavailable_reason
    else:  # Sparebank EC: no canonical score exists; the same gate function without a coverage check
        decision = gates.evaluate_score_gate(
            gates.critical_asset_class(score.asset_type, score.business_model),
            _critical_evidence_dated(score),
            decision_time=score.latest_date,
        )
        failed = gates.failed_gates(decision.gates)
        unavailable = decision.unavailable_reason
    if not failed and unavailable is None:
        return score
    names = ", ".join(result.gate_id for result in failed) or str(unavailable)
    return replace(
        score,
        final_label=gates.INSUFFICIENT_LABEL,
        final_action="manual_review",
        legacy_action="manual_review",
        decision="Insufficient evidence",
        research_state=ResearchState.MANUAL_REVIEW,
        internal_intent=InternalSignalIntent.NONE,
        one_line_reason=(
            f"Insufficient evidence: critical evidence is missing, stale or too thin ({names}); the descriptive scores "
            f"stay visible but no Buy-type label is issued. {score.one_line_reason or ''}"
        ).strip(),
        warnings=[*score.warnings, "critical_evidence_insufficient"],
    )


def _with_canonical_score(score: SimpleInstrumentScore) -> SimpleInstrumentScore:
    if (
        score.identity_conflict_reason is not None
        or _is_sparebank_ec_asset_type(score.asset_type)
    ):
        return score
    canonical = canonical_score_from_simple_components(
        score.display_id,
        score.asset_type,
        score.latest_date,
        score.components,
        critical_evidence=_critical_evidence_dated(score),
        business_model=score.business_model,
    )
    source_vintage_hash = hashlib.sha256(
        (
            f"{canonical.source_vintage_hash}|classification:"
            f"{score.classification_invalidation_hash}"
        ).encode("utf-8")
    ).hexdigest()
    return replace(
        score,
        canonical_score=replace(canonical, source_vintage_hash=source_vintage_hash),
    )


def _crowding_fields_for_score(row: object | None) -> dict[str, object]:
    if row is None:
        return {
            "crowding_cluster_id": None,
            "crowding_cluster_label": "Correlation clustering unavailable",
            "crowding_warning": "correlation_clustering_unavailable",
            "crowding_average_peer_correlation": None,
            "crowding_sample_size": None,
            "crowding_as_of": None,
            "crowding_source_dataset": "adjusted_price_returns",
            "crowding_pair_sample_size": None,
            "crowding_cluster_weight": None,
            "crowding_cluster_risk_contribution": None,
            "crowding_ranking_coverage": None,
            "crowding_top_ranked_concentration": None,
            "crowding_top_ranked_theme_concentration": None,
            "crowding_top_ranked_theme_warning": "no_theme_concentration_warning",
        }
    return {
        "crowding_cluster_id": getattr(row, "cluster_id", None),
        "crowding_cluster_label": getattr(row, "cluster_label", "Correlation cluster"),
        "crowding_warning": getattr(row, "crowding_warning", "no_cluster_warning"),
        "crowding_average_peer_correlation": getattr(row, "average_peer_correlation", None),
        "crowding_sample_size": getattr(row, "sample_size", None),
        "crowding_as_of": getattr(row, "as_of", None),
        "crowding_source_dataset": getattr(row, "source_dataset", "adjusted_price_returns"),
        "crowding_pair_sample_size": getattr(row, "pair_sample_size", None),
        "crowding_cluster_weight": getattr(row, "cluster_weight", None),
        "crowding_cluster_risk_contribution": getattr(row, "cluster_risk_contribution", None),
        "crowding_ranking_coverage": getattr(row, "ranking_coverage", None),
        "crowding_top_ranked_concentration": getattr(row, "top_ranked_concentration", None),
        "crowding_top_ranked_theme_concentration": getattr(row, "top_ranked_theme_concentration", None),
        "crowding_top_ranked_theme_warning": getattr(row, "top_ranked_theme_warning", "no_theme_concentration_warning"),
    }


def _news_inventory_lookup() -> dict[str, int]:
    """Count canonical local news rows without inventing missing inventory."""

    if not NEWS_CLEAN_PATH.exists():
        return {}
    try:
        frame = load_news_items(NEWS_CLEAN_PATH)
    except Exception:
        return {}
    if frame.empty or "instrument_id" not in frame.columns:
        return {}
    scoped = frame.loc[frame["instrument_id"].notna()].copy()
    if scoped.empty:
        return {}
    return {str(instrument_id): int(rows) for instrument_id, rows in scoped.groupby("instrument_id", sort=True).size().items()}


def _forecast_versions_for_instrument(forecasts: pd.DataFrame, instrument_id: str) -> dict[str, str]:
    if forecasts.empty or "etf_id" not in forecasts.columns or "model_name" not in forecasts.columns:
        return {}
    rows = forecasts.loc[forecasts["etf_id"].astype(str).eq(str(instrument_id))]
    if rows.empty:
        return {}
    version_column = next((column for column in ("model_version", "version", "model_id") if column in rows.columns), None)
    if version_column is None:
        return {}
    versions: dict[str, str] = {}
    for _, row in rows.iterrows():
        model_name = str(row.get("model_name") or "").strip().casefold()
        version = str(row.get(version_column) or "").strip()
        if model_name and version and version.casefold() not in {"nan", "none", "unavailable"}:
            versions[model_name] = version
    return dict(sorted(versions.items()))


def _forecast_status_for_components(components: Iterable[SimpleScoreComponent]) -> str:
    rows = [component for component in components if component.key in {"baseline", "timesfm", "toto"}]
    if not rows:
        return "unavailable"
    valid = sum(component.score_10 is not None for component in rows)
    if valid == len(rows):
        return "available"
    return "partial" if valid else "unavailable"


def _attach_authority(score: SimpleInstrumentScore) -> SimpleInstrumentScore:
    """Publish the same typed authority envelope on scoreboard release rows."""

    # The evidence gate needs a component that is itself score-eligible (dated, fresh, unconflicted, non-model) and
    # from an allowed source; a stale, undated or conflicted component from an allowed source is not evidence.
    evidence_present = any(
        str(component.status or "").strip().lower() == "ok"
        and component.score_10 is not None
        and (component.source_id in ALLOWED_EVIDENCE_SOURCE_IDS or is_priips_kid_source_id(component.source_id))
        and _component_is_score_eligible(component)
        for component in score.components
    )
    warning_text = " ".join(score.warnings).casefold()
    # Deterministic family: no optional model (TimesFM/Toto) contributes a score, so there is no model claim to backtest.
    deterministic = not any(
        component.key in {"timesfm", "toto"} and component.score_10 is not None for component in score.components
    )
    # Fail closed: every warning is material unless it is a listed informational price notice.
    material_warnings = [warning for warning in score.warnings if warning not in NON_MATERIAL_SIGNAL_WARNINGS]
    gates = [
        GateResult(gate_id="identity", passed=bool(score.display_id.strip()) and score.identity_conflict_reason is None, message="Instrument identity is present and unconflicted"),
        GateResult(
            gate_id="data_quality",
            passed=not any(token in warning_text for token in ("data", "stale", "missing", "insufficient_12m_history")),
            message="Score data has no blocking warning",
        ),
        GateResult(
            gate_id="evidence",
            passed=evidence_present,
            message="Source-linked score evidence is available" if evidence_present else "Source-linked score evidence is unavailable",
        ),
        GateResult(
            gate_id="model_validity",
            passed=score.final_score_10 is not None and (
                score.backtest_validity == "usable_low_authority"
                or (deterministic and score.backtest_validity == "unverified_backtest")
            ),
            message=(
                "Deterministic score family: no model claim, backtest validity not applicable"
                if deterministic and score.backtest_validity == "unverified_backtest"
                else "Score and backtest validity are explicit"
            ),
        ),
        GateResult(
            gate_id="risk",
            passed=not any(token in warning_text for token in ("risk", "drawdown", "concentration", "volatility")),
            message="No blocking risk warning",
        ),
        GateResult(
            gate_id="valuation",
            passed=score.asset_type.casefold() == "etf" or is_certificate_without_fundamentals(score.asset_type, score.components) or any(
                component.key in {"stock_value", "etf_product_quality"} and component.score_eligible
                for component in score.components
            ),
            message="Valuation context is available or not applicable (ETF/plain certificate)",
        ),
        GateResult(
            gate_id="signal",
            passed=not material_warnings,
            message="No material score warnings" if not material_warnings else f"Material score warnings: {', '.join(material_warnings)}",
        ),
        # Research promotion is per instrument; portfolio fit is enforced later by the portfolio/bot caps, so an
        # unevaluated fit stays visible in the label but does not fail the research gate.
        GateResult(
            gate_id="portfolio_fit",
            passed=True,
            message=(
                "Portfolio fit is evaluated"
                if _safe_float(score.portfolio_fit_score_10) is not None
                else "Portfolio fit not evaluated: not applicable at research promotion; portfolio caps apply at review"
            ),
        ),
        GateResult(
            gate_id="cost",
            passed=(
                (edge := _safe_float(score.net_expected_edge_bps)) is not None and edge > 0.0
                and (ratio := _safe_float(score.edge_to_cost_ratio)) is not None and ratio >= 1.0
            ),
            message="Edge-to-cost context is available",
        ),
    ]
    decision = resolve_authority(research_state_for_legacy_action(score.final_action), gates, None)
    return replace(score, authority_decision=decision)


def simple_scoreboard_frame(
    scores: list[SimpleInstrumentScore],
    *,
    include_legacy: bool = False,
) -> pd.DataFrame:
    """Build the v2 scoreboard frame.

    Legacy ``final_action`` can be requested by diagnostic/compatibility
    callers, but is not part of the release-facing default frame.
    """

    rows: list[dict[str, object]] = []
    revision_values: list[object] = []
    for score in scores:
        revision_values.append(score.cash_curve_revision)
        row: dict[str, object] = {
            "instrument_id": score.display_id,
            "symbol": score.yahoo_symbol,
            "name": score.name,
            "instrument_currency": score.instrument_currency,
            "isin": score.isin,
            "isin_status": _isin_status(score.isin),
            "asset_type": score.asset_type,
            "analysis_tier": score.analysis_tier,
            "data_policy": score.data_policy,
            "source_group": score.source_group,
            "current_price": score.latest_price,
            "latest_price_date": score.latest_date,
            "evidence_score_10": score.evidence_score_10,
            "evidence_quality_10": score.evidence_quality_10,
            "risk_friction_10": score.risk_friction_10,
            "final_label": score.final_label,
            "research_state": score.research_state.value,
            "portfolio_review_state": score.portfolio_review_state.value,
            "analysis_status": score.analysis_status,
            "research_promotion_allowed": score.research_promotion_allowed,
            "portfolio_review_allowed": score.portfolio_review_allowed,
            "execution_allowed": False,
            "legacy_action": score.legacy_action,
            "migration_version": score.migration_version,
            "gate_policy_version": score.gate_policy_version,
            "gate_policy_checksum": score.gate_policy_checksum,
            "schema_version": "2.0",
            "decision": score.decision,
            "blocked_by": ", ".join(score.warnings),
            "reason_short": score.one_line_reason,
            "final_combined_score_10": score.final_score_10,
            "coverage": score.score_coverage,
            "missing_components": "|".join(score.missing_components),
            "risk_terms_unavailable": "|".join(score.unavailable_risk_terms),
            "risk_terms_unavailable_reason": score.unavailable_risk_terms_reason,
            "identity_conflict_reason": score.identity_conflict_reason,
            "model_authority_label": score.model_authority_label,
            "model_readiness": score.model_readiness,
            "backtest_trust_label": score.backtest_trust_label,
            "backtest_trust_score_10": score.backtest_trust_score_10,
            "model_calibration_label": score.model_calibration_label,
            "model_calibration_score_10": score.model_calibration_score_10,
            "market_regime_label": score.market_regime_label,
            "market_regime_score_10": score.market_regime_score_10,
            "portfolio_fit_label": score.portfolio_fit_label,
            "portfolio_fit_score_10": score.portfolio_fit_score_10,
            "strategy_template_label": score.strategy_template_label,
            "strategy_template_descriptions": score.strategy_template_descriptions,
            "evidence_sample_days": score.evidence_sample_days,
            "evidence_maturity_state": score.evidence_maturity_state,
            "evidence_maturity_label": score.evidence_maturity_label,
            "too_good_to_be_true_warning": score.too_good_to_be_true_warning,
            "evidence_sanity_warnings": " | ".join(score.evidence_sanity_warnings or []),
            "evidence_warning_count": score.evidence_warning_count,
            "benchmark_id": score.benchmark_id,
            "benchmark_period_days": score.benchmark_period_days,
            "benchmark_return": score.benchmark_return,
            "instrument_period_return": score.instrument_period_return,
            "benchmark_beta": score.benchmark_beta,
            "benchmark_correlation": score.benchmark_correlation,
            "alpha_proxy": score.alpha_proxy,
            "alpha_t_stat": score.alpha_t_stat,
            "benchmark_attribution_label": score.benchmark_attribution_label,
            "cash_instrument_return": score.cash_instrument_return,
            "cash_return": score.cash_return,
            "excess_over_cash": score.excess_over_cash,
            "cash_instrument_id": score.cash_instrument_id,
            "cash_currency": score.cash_currency,
            "cash_unit": score.cash_unit,
            "cash_dataset_kind": score.cash_dataset_kind,
            "cash_start_date": score.cash_start_date,
            "cash_end_date": score.cash_end_date,
            "cash_horizon_years": score.cash_horizon_years,
            "cash_rate": score.cash_rate,
            "cash_vintage": score.cash_vintage,
            "cash_comparison_status": score.cash_comparison_status,
            "cash_comparison_reason": score.cash_comparison_reason,
            "cash_source_id": score.cash_source_id,
            "cash_source_authority": score.cash_source_authority,
            "cash_source_checksum": score.cash_source_checksum,
            "cash_source_terms": score.cash_source_terms,
            "cash_methodology": score.cash_methodology,
            "cash_mapping_methodology": score.cash_mapping_methodology,
            "cash_day_count": score.cash_day_count,
            "cash_compounding": score.cash_compounding,
            "cash_reinvestment": score.cash_reinvestment,
            "cash_effective_at": score.cash_effective_at,
            "cash_published_at": score.cash_published_at,
            "cash_available_at": score.cash_available_at,
            "cash_curve_id": score.cash_curve_id,
            "cash_curve_version": score.cash_curve_version,
            "cash_curve_revision": score.cash_curve_revision,
            "cash_curve_type": score.cash_curve_type,
            "cash_extrapolation_allowed": score.cash_extrapolation_allowed,
            "cash_fallback": score.cash_fallback,
            "cash_fallback_from": score.cash_fallback_from,
            "cash_interpolation": score.cash_interpolation,
            "cash_freshness": score.cash_freshness,
            "cash_freshness_status": score.cash_freshness_status,
            "cash_decision_time": score.cash_decision_time,
            "cash_knowledge_cutoff": score.cash_knowledge_cutoff,
            "inflation_context": score.inflation_context,
            "sector_theme_warning": score.sector_theme_warning,
            "backtest_validity": score.backtest_validity,
            "model_contamination_risk": score.model_contamination_risk,
            "model_authority_reason": score.model_authority_reason,
            "calibration_required": score.calibration_required,
            "gross_expected_edge_bps": score.gross_expected_edge_bps,
            "estimated_total_cost_bps": score.estimated_total_cost_bps,
            "net_expected_edge_bps": score.net_expected_edge_bps,
            "edge_to_cost_ratio": score.edge_to_cost_ratio,
            "cost_stress_scenario": score.cost_stress_scenario,
            "gross_expected_return": score.gross_expected_return,
            "q10_expected_return": score.q10_expected_return,
            "q50_expected_return": score.q50_expected_return,
            "q90_expected_return": score.q90_expected_return,
            "expected_return_horizon_days": score.expected_return_horizon_days,
            "net_q10_expected_return": score.net_q10_expected_return,
            "net_expected_return": score.net_expected_return,
            "net_q90_expected_return": score.net_q90_expected_return,
            "expected_return_order_value_eur": score.expected_return_order_value_eur,
            "expected_return_cost_bps": score.expected_return_cost_bps,
            "expected_return_cost_eur": score.expected_return_cost_eur,
            "expected_return_cost_ratio": score.expected_return_cost_ratio,
            "expected_return_distribution_version": score.expected_return_distribution_version,
            "expected_return_source_dataset": score.expected_return_source_dataset,
            "crowding_cluster_id": score.crowding_cluster_id,
            "crowding_cluster_label": score.crowding_cluster_label,
            "crowding_warning": score.crowding_warning,
            "crowding_average_peer_correlation": score.crowding_average_peer_correlation,
            "crowding_sample_size": score.crowding_sample_size,
            "crowding_as_of": score.crowding_as_of,
            "crowding_source_dataset": score.crowding_source_dataset,
            "crowding_pair_sample_size": score.crowding_pair_sample_size,
            "crowding_cluster_weight": score.crowding_cluster_weight,
            "crowding_cluster_risk_contribution": score.crowding_cluster_risk_contribution,
            "crowding_ranking_coverage": score.crowding_ranking_coverage,
            "crowding_top_ranked_concentration": score.crowding_top_ranked_concentration,
            "crowding_top_ranked_theme_concentration": score.crowding_top_ranked_theme_concentration,
            "crowding_top_ranked_theme_warning": score.crowding_top_ranked_theme_warning,
            "sector_return": score.sector_return,
            "sector_relative_return": score.sector_relative_return,
            "sector_beta": score.sector_beta,
            "sector_correlation": score.sector_correlation,
            "sector_alpha_proxy": score.sector_alpha_proxy,
            "sector_attribution_status": score.sector_attribution_status,
            "attribution_sample_size": score.attribution_sample_size,
            "attribution_as_of": score.attribution_as_of,
            "attribution_source_dataset": score.attribution_source_dataset,
            "theme_return": score.theme_return,
            "theme_relative_return": score.theme_relative_return,
            "theme_beta": score.theme_beta,
            "theme_correlation": score.theme_correlation,
            "theme_alpha_proxy": score.theme_alpha_proxy,
            "theme_attribution_status": score.theme_attribution_status,
            "theme_sample_size": score.theme_sample_size,
            "friction_status": score.friction_status,
            "friction_reason": score.friction_reason,
            "formula_version": score.canonical_score.formula_version if score.canonical_score else "unavailable",
            "formula_checksum": score.canonical_score.formula_checksum if score.canonical_score else "unavailable",
            "source_vintage_hash": score.canonical_score.source_vintage_hash if score.canonical_score else "unavailable",
            "classification_version_id": score.classification_version_id,
            "classification_invalidation_hash": score.classification_invalidation_hash,
            "classification_dependency_status": score.classification_dependency_status,
            "canonical_attractiveness_10": score.canonical_score.attractiveness_10 if score.canonical_score else None,
            "canonical_expected_return_10": score.canonical_score.expected_return_10 if score.canonical_score else None,
            "canonical_risk_implementation_10": score.canonical_score.risk_implementation_10 if score.canonical_score else None,
            "canonical_evidence_confidence_10": score.canonical_score.evidence_confidence_10 if score.canonical_score else None,
            "canonical_coverage": score.canonical_score.coverage if score.canonical_score else 0.0,
            "canonical_warnings": " | ".join(score.canonical_score.warnings) if score.canonical_score else "canonical_score_unavailable",
            "score_band_low": score.score_band_low,
            "score_band_high": score.score_band_high,
            "label_stable": score.label_stable,
            "valid_components": score.valid_component_count,
            "total_components": score.total_component_count,
            "source_quality": "research_grade_yfinance",
        }
        if include_legacy:
            row["final_action"] = score.final_action
        for component in score.components:
            row[f"{component.key}_score_10"] = component.score_10
            row[f"{component.key}_status"] = component.status
            row[f"{component.key}_authority"] = component.authority
            row[f"{component.key}_band_low"] = component.band_low
            row[f"{component.key}_band_high"] = component.band_high
            row[f"{component.key}_label_stable"] = component.label_stable
        rows.append(row)
    frame = pd.DataFrame(rows)
    frame["cash_curve_revision"] = _strict_nullable_revision_array(revision_values)
    return frame


def write_simple_scoreboard(scores: list[SimpleInstrumentScore], path: Path | None = None) -> Path:
    output_path = path or DERIVED_DIR / "scoreboard.parquet"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    frame = simple_scoreboard_frame(scores)
    requests = (
        AtomicWriteRequest(output_path, parquet_payload(frame), validate_parquet_file),
        AtomicWriteRequest(output_path.with_suffix(".csv"), frame.to_csv(index=False).encode("utf-8"), lambda item: pd.read_csv(item)),
        AtomicWriteRequest(output_path.with_suffix(".json"), frame.to_json(orient="records", indent=2).encode("utf-8"), lambda item: pd.read_json(item)),
        AtomicWriteRequest(
            output_path.parent / "strategy_templates.csv",
            strategy_template_frame(frame).to_csv(index=False).encode("utf-8"),
            lambda item: pd.read_csv(item),
        ),
    )
    atomic_write_group(requests)
    return output_path


def load_simple_scoreboard(path: Path | None = None, *, root: Path | None = None) -> pd.DataFrame:
    """Load the canonical fail-closed projection of the persisted scoreboard."""

    output_path = path or DERIVED_DIR / "scoreboard.parquet"
    if not output_path.exists():
        return pd.DataFrame()
    frame = pd.read_parquet(output_path)
    return project_classification_score_frame(frame, root=root)


@dataclass(frozen=True)
class AsOfScoreSources:
    """Historical as-of scoring: the decision time and the reference sources withheld because they carry no known-at.

    A score computed for a past date (score backfill) may only read evidence that was known then. Stock fundamentals are
    read with their own known-at gate at ``decision_time``. Explicit holdings are gated on both vintage and known-at;
    absent holdings, PRIIPS KIDs and configured product-quality metadata are withheld, never read as of today.
    """

    decision_time: datetime
    # Recomputed as-of distributions feed only friction/cost inputs, never model score admission.
    expected_return_distributions: Mapping[str, dict[str, object]] | None = None
    reference_order_value_eur: float | None = None
    etf_holdings: pd.DataFrame | None = None


def build_universe_simple_scores(
    config: AppConfig,
    signals: list[SignalResult],
    forecasts: pd.DataFrame,
    prices: pd.DataFrame,
    *,
    as_of_sources: AsOfScoreSources | None = None,
    calibration_by_id: dict[str, dict[str, object]] | None = None,
    regime: dict[str, object] | None = None,
    portfolio_fit: dict[str, dict[str, object]] | None = None,
    benchmark_attribution: dict[str, dict[str, object]] | None = None,
    cash_comparison_lookup: Mapping[str, Mapping[str, object]] | None = None,
    backtest_trust: dict[str, dict[str, object]] | None = None,
    crowding: ClusterReport | None = None,
    missing_signal_reasons: Mapping[str, str] | None = None,
    cyclical_projections: Mapping[str, object] | None = None,
    fx_rates: pd.DataFrame | None = None,
    decision_time: datetime | None = None,
) -> list[SimpleInstrumentScore]:
    raw_forecast_scores = forecast_component_maps(forecasts)
    return_distributions = forecast_return_distributions(forecasts)
    if as_of_sources is not None and as_of_sources.expected_return_distributions is not None:
        return_distributions = as_of_sources.expected_return_distributions
    forecast_details = forecast_score_details(forecasts)
    stock_decision_time = decision_time if as_of_sources is None else as_of_sources.decision_time
    # Each instrument's price lookups share its own signal cutoff. The explicit
    # historical decision time is an additional upper bound, including intraday.
    if not prices.empty and "date" in prices and "etf_id" in prices:
        signal_cutoffs: dict[str, date | None] = {}
        for signal in signals:
            signal_cutoffs.setdefault(str(signal.etf_id), _parse_date(signal.signal_date))
        default_cutoff = max((day for day in signal_cutoffs.values() if day is not None), default=None)
        dates = pd.to_datetime(prices["date"], errors="coerce", utc=True)
        # Each row's UTC date against its id's cutoff as datetime64[D]: one lookup per id, no date object per row.
        codes, ids = pd.factorize(prices["etf_id"].astype(str))
        limits = np.array([signal_cutoffs.get(key, default_cutoff) or np.datetime64("NaT") for key in ids], dtype="datetime64[D]")[codes]
        days = dates.dt.tz_convert(None).to_numpy(dtype="datetime64[D]")
        if (np.isnat(days) & ~np.isnat(limits)).any():  # as the per-row comparison of NaT with a date failed
            raise TypeError("Cannot compare NaT with datetime.date object")
        known = dates.notna() & pd.Series(np.isnat(limits) | (days <= limits), index=prices.index)
        if stock_decision_time is not None:
            known &= dates <= pd.to_datetime(stock_decision_time, utc=True)
        prices = with_as_traded_factors(prices).take(known.to_numpy().nonzero()[0])  # .loc[known].copy() without its second copy
    latest_prices = _latest_price_lookup(prices)
    price_quality = _price_quality_lookup(prices)
    liquidity = _price_liquidity_lookup(
        prices,
        currency_by_id={str(key): str(value.currency) for key, value in config.universe.by_id().items()},
        fx_rates=fx_rates,
    )
    etf_exposure = (
        (_etf_exposure_lookup(as_of_sources.decision_time, holdings=as_of_sources.etf_holdings)
         if as_of_sources.etf_holdings is not None else {})
        if as_of_sources is not None else _etf_exposure_lookup()
    )
    kid_records = {} if as_of_sources is not None else _kid_record_lookup()
    product_lookups: dict[date | None, tuple[dict[str, dict[str, object]], dict[str, dict[str, list[float]]]]] = {}
    stock_industries: dict[str, str] = {}
    stock_evidence, stock_evidence_error = _stock_evidence_lookup(
        config, signals, prices, decision_time=stock_decision_time, industries=stock_industries
    )
    symbol_map = yfinance_symbol_map_from_config(config)
    etf_lookup = config.universe.by_id()
    calibration_by_id = calibration_by_id or {}
    regime = regime or {}
    portfolio_fit = portfolio_fit or {}
    benchmark_attribution = benchmark_attribution or {}
    cash_comparison_lookup = cash_comparison_lookup or {}
    backtest_trust = backtest_trust or {}
    crowding_lookup = {row.instrument_id: row for row in (crowding.rows if crowding else ())}
    output: list[SimpleInstrumentScore] = []
    score_now = datetime.now(timezone.utc)

    def _full_decision_time(signal: SignalResult) -> datetime | None:
        # The full cutoff timestamp (never the date-only signal date): as-of runs use their own decision time, live runs
        # follow the stock-evidence rule (now, or the end of an older price date) so a projection built at that cutoff matches.
        if stock_decision_time is not None:
            return stock_decision_time
        evidence_time = getattr(stock_evidence.get(signal.etf_id), "decision_time", None)
        if evidence_time is not None:
            return evidence_time
        parsed = _parse_date(signal.signal_date)
        return None if parsed is None else live_decision_time(parsed, score_now)

    def _product_lookup_for(signal_date: object) -> tuple[dict[str, dict[str, object]], dict[str, dict[str, list[float]]]]:
        # peers are filtered to each signal's own decision date: a later-dated peer vintage never ranks an earlier decision
        decision = _parse_date(signal_date)
        if decision not in product_lookups:
            product_lookups[decision] = (
                ({}, {}) if as_of_sources is not None else _etf_product_quality_lookup(config, decision, kids=kid_records)
            )
        return product_lookups[decision]

    enabled_ids = set(config.universe.enabled_ids)
    seen_ids: set[str] = set()
    pending_sparebank: set[str] = set()

    for signal in signals:
        identity = etf_lookup.get(signal.etf_id)
        if signal.etf_id not in enabled_ids or identity is None or signal.etf_id in seen_ids:
            continue
        seen_ids.add(signal.etf_id)
        friction_order_value = (
            as_of_sources.reference_order_value_eur
            if as_of_sources is not None and as_of_sources.reference_order_value_eur is not None
            else (getattr(signal, "supporting_metrics", None) or {}).get("trade_value_eur")
        )
        asset_type = _display_asset_type(identity)
        if _is_sparebank_ec_asset_type(asset_type):
            native = _sparebank_scorecard_status(
                instrument_key=f"configured:{identity.id}",
                display_id=identity.id,
                name=identity.name,
                yahoo_symbol=symbol_map.get(identity.id, identity.ticker),
                asset_type=asset_type,
                instrument_currency=identity.currency,
                isin=identity.isin or "needs_verification",
                data_policy=str(_config_extra(identity, "data_policy", "yfinance_now_multi_provider_later")),
                latest=latest_prices.get(identity.id),
                decision_time=signal.signal_date,
            )
            if native.final_score_10 is not None:
                output.append(native)
                continue
            # Owner 2026-10-09 (binding, 2026-10-20): every instrument gets a score; below the scorecard evidence
            # floor the canonical generic 0-10 stock score is shown, labelled as pending the Sparebank scorecard.
            pending_sparebank.add(identity.id)
        price_info = latest_prices.get(signal.etf_id, {})
        quality_info = price_quality.get(signal.etf_id, {})
        liquidity_info = liquidity.get(signal.etf_id, {})
        exposure_info = etf_exposure.get(signal.etf_id)
        stock_like = _is_stock_like_asset_type(asset_type)
        as_of_date = _noneable_str(price_info.get("date")) or _noneable_str(signal.signal_date)
        components = _attach_component_provenance(
            [
            _data_quality_component(quality_info, [*signal.blocked_by, *signal.warnings], signal.signal_date),
            _component(
                "momentum",
                signal.components.momentum,
                _momentum_why(signal.supporting_metrics),
                authority="high",
            ),
            _component(
                "trend",
                signal.components.trend,
                _trend_why(signal.supporting_metrics),
                authority="high",
            ),
            _component(
                "risk",
                signal.components.risk,
                _risk_why(signal.supporting_metrics),
                authority="high",
                role="risk_friction",
            ),
            _component(
                "relative_strength",
                signal.components.relative_strength,
                _relative_strength_why(signal.components.relative_strength),
                authority="high",
            ),
            _liquidity_component(liquidity_info),
            *(
                _stock_fundamental_components(
                    stock_evidence.get(signal.etf_id),
                    stock_evidence_error,
                    cyclical_projection=(cyclical_projections or {}).get(signal.etf_id),
                    instrument_id=signal.etf_id,
                    decision_time=_full_decision_time(signal),
                    sector=identity.sector,
                    industry=stock_industries.get(signal.etf_id),
                )
                if stock_like
                else [
                    _etf_exposure_component(exposure_info, signal.signal_date),
                    _etf_product_quality_component(
                        _product_lookup_for(signal.signal_date)[0].get(signal.etf_id),
                        _product_lookup_for(signal.signal_date)[1].get(signal.etf_id),
                        _parse_date(signal.signal_date),
                    ),
                ]
            ),
            *(
                _forecast_component(
                    signal.etf_id, model_name, raw_forecast_scores, forecast_details, forecasts,
                    decision_date=signal.signal_date,
                    maximum_age_days=config.models.forecast_uncertainty.maximum_forecast_age_days,
                )
                for model_name in ("baseline", "timesfm", "toto")
            ),
            ],
            as_of_date,
            signal.signal_date,
        )
        _raw_final, evidence_score = combine_component_scores(
            components, _headline_weights_for_components("STOCK" if stock_like else "ETF", asset_type, components)
        )
        quality_score = _evidence_quality_score(
            components,
            warnings=[*signal.blocked_by, *signal.warnings],
            asset_type=asset_type if stock_like else "ETF",
        )
        risk_friction = _risk_friction_score(components, warnings=[*signal.blocked_by, *signal.warnings])
        final_label, final_action, decision = final_label_from_scores(
            evidence_score,
            quality_score,
            risk_friction,
            warnings=[*signal.blocked_by, *signal.warnings],
        )
        calibration_info = _calibration_info(calibration_by_id, signal.etf_id)
        fit_info = _portfolio_fit_info(portfolio_fit, signal.etf_id)
        attribution_info = _benchmark_attribution_info(benchmark_attribution, signal.etf_id)
        cash_info = _cash_comparison_info(
            cash_comparison_lookup,
            signal.etf_id,
            expected_currency=identity.currency,
        )
        crowding_info = _crowding_info(crowding_lookup, signal.etf_id)
        trust_info = _backtest_trust_info(backtest_trust, signal.etf_id, candidate=False)
        maturity = _evidence_maturity(
            rows=quality_info.get("rows"),
            final_score=evidence_score,
            evidence_quality=quality_score,
            risk_friction=risk_friction,
            metrics=signal.supporting_metrics,
            existing_warnings=[*signal.blocked_by, *signal.warnings],
        )
        validity = _model_backtest_validity(
            components,
            calibration_score=_safe_float(calibration_info.get("score")),
            backtest_score=_safe_float(trust_info.get("score")),
            candidate=False,
        )
        template_labels = strategy_template_labels(
            asset_type=asset_type if stock_like else "ETF",
            evidence_score=evidence_score,
            risk_friction_score=risk_friction,
            component_scores=_component_score_map(components),
            regime_label=str(regime.get("regime_label") or ""),
        )
        output.append(
            SimpleInstrumentScore(
                instrument_key=f"configured:{signal.etf_id}",
                display_id=signal.etf_id,
                source_group=PRIMARY_TIER_LABEL,
                asset_type=_display_asset_type(identity),
                name=identity.name,
                yahoo_symbol=symbol_map.get(signal.etf_id, identity.ticker),
                instrument_currency=identity.currency,
                latest_date=str(price_info.get("date", signal.signal_date)),
                latest_price=_safe_float(price_info.get("price")),
                isin=identity.isin,
                analysis_tier=str(_config_extra(identity, "analysis_tier", "primary")),
                data_policy=str(_config_extra(identity, "data_policy", "yfinance_now_multi_provider_later")),
                **_shared_score_fields(
                    components=components,
                    evidence_score=evidence_score,
                    quality_score=quality_score,
                    risk_friction=risk_friction,
                    decision=decision,
                    final_label=final_label,
                    final_action=final_action,
                    trust_info=trust_info,
                    calibration_info=calibration_info,
                    regime=regime,
                    maturity=maturity,
                    validity=validity,
                    template_labels=template_labels,
                ),
                one_line_reason=_summary_reason(decision, evidence_score, components, asset_type=_display_asset_type(identity), quality_score=quality_score, risk_friction_score=risk_friction),
                warnings=[*signal.blocked_by, *signal.warnings],
                model_versions_used=dict(getattr(signal, "model_versions_used", {}) or {}),
                portfolio_fit_label=str(fit_info["label"]),
                portfolio_fit_score_10=_safe_float(fit_info.get("score")),
                benchmark_id=_noneable_str(attribution_info.get("benchmark_id")),
                benchmark_period_days=_safe_int(attribution_info.get("period_days")),
                benchmark_return=_safe_float(attribution_info.get("benchmark_return")),
                instrument_period_return=_safe_float(attribution_info.get("instrument_return")),
                benchmark_beta=_safe_float(attribution_info.get("beta_to_benchmark")),
                benchmark_correlation=_safe_float(attribution_info.get("correlation_to_benchmark")),
                alpha_proxy=_safe_float(attribution_info.get("alpha_proxy")),
                alpha_t_stat=_safe_float(attribution_info.get("alpha_t_stat")),
                benchmark_attribution_label=str(attribution_info["label"]),
                **cash_info,
                crowding_cluster_id=crowding_info["cluster_id"],
                crowding_cluster_label=crowding_info["cluster_label"],
                crowding_warning=crowding_info["crowding_warning"],
                crowding_average_peer_correlation=crowding_info["average_peer_correlation"],
                crowding_sample_size=crowding_info["sample_size"],
                crowding_as_of=crowding_info["as_of"],
                crowding_source_dataset=crowding_info["source_dataset"],
                crowding_pair_sample_size=crowding_info["pair_sample_size"],
                crowding_cluster_weight=crowding_info["cluster_weight"],
                crowding_cluster_risk_contribution=crowding_info["cluster_risk_contribution"],
                crowding_ranking_coverage=crowding_info["ranking_coverage"],
                crowding_top_ranked_concentration=crowding_info["top_ranked_concentration"],
                crowding_top_ranked_theme_concentration=crowding_info["top_ranked_theme_concentration"],
                crowding_top_ranked_theme_warning=crowding_info["top_ranked_theme_warning"],
                sector_return=_safe_float(attribution_info.get("sector_return")),
                sector_relative_return=_safe_float(attribution_info.get("sector_relative_return")),
                sector_beta=_safe_float(attribution_info.get("sector_beta")),
                sector_correlation=_safe_float(attribution_info.get("sector_correlation")),
                sector_alpha_proxy=_safe_float(attribution_info.get("sector_alpha_proxy")),
                sector_attribution_status=str(attribution_info.get("sector_attribution_status", "N/A")),
                attribution_sample_size=_safe_int(attribution_info.get("sample_size")),
                attribution_as_of=_noneable_str(attribution_info.get("as_of")),
                attribution_source_dataset=str(attribution_info.get("source_dataset") or "adjusted_price_returns"),
                theme_return=_safe_float(attribution_info.get("theme_return")),
                theme_relative_return=_safe_float(attribution_info.get("theme_relative_return")),
                theme_beta=_safe_float(attribution_info.get("theme_beta")),
                theme_correlation=_safe_float(attribution_info.get("theme_correlation")),
                theme_alpha_proxy=_safe_float(attribution_info.get("theme_alpha_proxy")),
                theme_attribution_status=str(attribution_info.get("theme_attribution_status", "N/A")),
                theme_sample_size=_safe_int(attribution_info.get("theme_sample_size")),
                sector_theme_warning=_sector_theme_warning(identity),
                business_model=_business_model_for_sector(identity.sector) if stock_like else None,
                **_friction_edge_fields(
                    evidence_score,
                    components,
                    volatility=_safe_float(signal.supporting_metrics.get("vol_60d_ann")),
                    costs=_configured_friction_costs(config, signal.etf_id),
                    expected_return_distribution=return_distributions.get(signal.etf_id) or {},
                    order_value_eur=_positive_order_value(friction_order_value),
                    cost_estimate=_order_size_cost_estimate(
                        config,
                        signal.etf_id,
                        friction_order_value,
                    ),
                ),
            )
        )
    for etf_id in config.universe.enabled_ids:
        if etf_id in seen_ids:
            continue
        identity = etf_lookup.get(etf_id)
        if identity is None:
            continue
        asset_type = _display_asset_type(identity)
        if _is_sparebank_ec_asset_type(asset_type):
            output.append(
                _sparebank_scorecard_status(
                    instrument_key=f"configured:{identity.id}",
                    display_id=identity.id,
                    name=identity.name,
                    yahoo_symbol=symbol_map.get(etf_id, identity.ticker),
                    asset_type=asset_type,
                    instrument_currency=identity.currency,
                    isin=identity.isin or "needs_verification",
                    data_policy=str(_config_extra(identity, "data_policy", "yfinance_now_multi_provider_later")),
                    latest=latest_prices.get(identity.id),
                    decision_time=latest_prices.get(identity.id, {}).get("date"),
                )
            )
        else:
            rows = prices.loc[prices.get("etf_id", pd.Series(dtype=str)).astype(str).eq(str(etf_id))] if "etf_id" in prices.columns else pd.DataFrame()
            reason = (missing_signal_reasons or {}).get(etf_id)
            if reason is None:
                reason = (
                    f"No local price history is available for {etf_id}."
                    if rows.empty
                    else f"Signal processing returned no result for {etf_id} despite local price history."
                )
            output.append(_pending_configured_score(identity, symbol_map.get(etf_id, identity.ticker), reason=reason))
    output = [_as_sparebank_pending(score) if score.display_id in pending_sparebank else score for score in output]
    return [_with_score_band(_with_canonical_score(_with_critical_evidence(score))) for score in output]


def _as_sparebank_pending(score: SimpleInstrumentScore) -> SimpleInstrumentScore:
    """Canonical generic 0-10 stock score for a Sparebank EC whose native scorecard is below its evidence floor.

    A value outside the canonical 0-10 range (a raw legacy score) is never shown.
    """

    value = score.final_score_10
    canonical = value if value is not None and isfinite(float(value)) and 0 <= float(value) <= 10 else None
    return replace(
        score,
        source_group=SPAREBANKEN_TIER_LABEL,
        analysis_tier="sparebanken",
        final_score_10=canonical,
        decision="Sparebank scorecard pending",
        one_line_reason=(
            "Generic stock score shown: the Sparebank scorecard is pending (not enough filing evidence for a "
            f"composite yet). {score.one_line_reason}"
        ).strip(),
    )


def build_candidate_simple_scores(
    candidate_report: pd.DataFrame | None,
    candidate_forecasts: pd.DataFrame | None,
    *,
    calibration_by_id: dict[str, dict[str, object]] | None = None,
    regime: dict[str, object] | None = None,
    include_latest_input: bool = False,
    decision_date: date | None = None,
    excluded_instrument_ids: Iterable[str] = (),
    cyclical_projections: Mapping[str, object] | None = None,
    decision_time: datetime | None = None,
) -> list[SimpleInstrumentScore]:
    report = candidate_report.copy() if candidate_report is not None else pd.DataFrame()
    forecasts = candidate_forecasts.copy() if candidate_forecasts is not None else pd.DataFrame()
    candidate_input = _latest_candidate_input_frame() if include_latest_input else pd.DataFrame()
    if not candidate_input.empty:
        input_ids = set(candidate_input["instrument_id"].dropna().astype(str))
        if "instrument_id" in report:
            report = report[report["instrument_id"].astype(str).isin(input_ids)].copy()
        else:
            report = pd.DataFrame()
        existing_ids = set(report["instrument_id"].dropna().astype(str)) if "instrument_id" in report else set()
        missing_rows = candidate_input[~candidate_input["instrument_id"].astype(str).isin(existing_ids)].copy()
        if not missing_rows.empty:
            report = pd.concat([report, missing_rows], ignore_index=True, sort=False)
    if report.empty and forecasts.empty:
        return []

    raw_forecast_scores = forecast_component_maps(forecasts)
    return_distributions = forecast_return_distributions(forecasts)
    forecast_details = forecast_score_details(forecasts)
    source = _candidate_source_frame(report, forecasts)
    # Configured identities own their score and registry metadata. Retained
    # pre-upgrade candidate files must not create a second, stale identity.
    excluded_ids = {str(value).strip().casefold() for value in excluded_instrument_ids}
    if not source.empty:
        id_column = "instrument_id" if "instrument_id" in source else "etf_id"
        source = (
            source.loc[~source[id_column].astype(str).str.strip().str.casefold().isin(excluded_ids)]
            if id_column in source
            else source.iloc[:0]
        )
    relative_reference = _candidate_relative_reference(source, decision_date)
    volatility_reference = _candidate_volatility_reference(source, decision_date)
    # Preserve a supplied intraday cutoff. Date-only callers retain the conservative
    # start-of-day UTC cutoff used by the adapter's existing contract.
    _cyclical_decision_time = (
        decision_time if decision_time is not None
        else (None if decision_date is None else datetime.combine(decision_date, datetime.min.time(), timezone.utc))
    )
    etf_exposure = _etf_exposure_lookup()
    calibration_by_id = calibration_by_id or {}
    regime = regime or {}
    output: list[SimpleInstrumentScore] = []
    seen_ids: set[str] = set()

    for _, row in source.iterrows():
        instrument_id = str(row.get("instrument_id") or row.get("etf_id") or "").strip()
        if not instrument_id or instrument_id.casefold() in seen_ids:
            continue
        seen_ids.add(instrument_id.casefold())
        asset_type = _infer_candidate_asset_type(row)
        if _is_sparebank_ec_asset_type(asset_type):
            output.append(
                _sparebank_scorecard_status(
                    instrument_key=f"candidate:{instrument_id}",
                    display_id=instrument_id,
                    name=_noneable_str(row.get("name")) or instrument_id,
                    yahoo_symbol=_noneable_str(row.get("yahoo_symbol")) or instrument_id,
                    asset_type=asset_type,
                    instrument_currency=_noneable_str(row.get("currency")),
                    isin=_noneable_str(row.get("isin")),
                    data_policy=_noneable_str(row.get("data_policy")) or "yfinance_only",
                    latest={"date": _noneable_str(row.get("latest_date")), "price": row.get("latest_price")},
                    decision_time=decision_date or _noneable_str(row.get("latest_date")),
                )
            )
            continue
        decision = support_decision(
            str(row.get("instrument_type") or row.get("asset_type") or asset_type).strip().lower(),
            str(row.get("data_policy") or "yfinance_only").strip().lower(),
            _as_bool(row.get("leveraged", False)),
            _as_bool(row.get("inverse", False)),
        )
        if not decision.score_eligible:
            # Keep unsupported/research-only/high-risk candidates out of the
            # normal scoring output. They remain available in the source
            # report for explicit manual research.
            continue
        if _candidate_row_is_pending(row):
            output.append(_pending_candidate_score(row, asset_type))
            continue
        blocked = _split_flags(row.get("blocked_by"))
        as_of_date = _noneable_str(row.get("latest_date"))
        component_rows = [
            _candidate_data_quality_component(row, blocked, decision_date),
            _component("momentum", _candidate_momentum_raw(row), _candidate_momentum_why(row), authority="high"),
            _component("trend", _candidate_trend_raw(row), _candidate_trend_why(row), authority="high"),
            _component("risk", _candidate_risk_raw(row, volatility_reference), _candidate_risk_why(row), authority="high", role="risk_friction"),
            _component(
                "relative_strength",
                _candidate_relative_strength_raw(row, relative_reference),
                _candidate_relative_strength_why(row, relative_reference),
                authority="high",
            ),
            _candidate_liquidity_component(row),
        ]
        if asset_type == "ETF":
            component_rows.append(_etf_exposure_component(etf_exposure.get(instrument_id), decision_date))
            component_rows.append(_etf_product_quality_component(None, None, decision_date))
        elif (route_reason := financial_route_reason(row.get("sector"), row.get("industry"))) is not None:
            component_rows.extend(
                [
                    _sector_route_missing_component("stock_value", route_reason),
                    _sector_route_missing_component("stock_quality", route_reason),
                    _optional_score_component(
                        "analyst_revision",
                        row.get("analyst_revision_score_10"),
                        _candidate_revision_why(row),
                        authority="low",
                    ),
                ]
            )
        else:
            cyclical_components = _cyclical_stock_components(
                (cyclical_projections or {}).get(instrument_id),
                instrument_id=instrument_id,
                decision_time=_cyclical_decision_time,
                sector=row.get("sector"),
            )
            if cyclical_components is not None and all(row.status == "OK" for row in cyclical_components):
                # Same solvency / owner-claim / capital evidence as the generic branch below.
                held = _candidate_critical_inputs(row)
                component_rows.extend(
                    replace(item, inputs_used=held) if item.key == "stock_quality" else item
                    for item in cyclical_components
                )
                component_rows.append(
                    _optional_score_component(
                        "analyst_revision",
                        row.get("analyst_revision_score_10"),
                        _candidate_revision_why(row),
                        authority="low",
                    )
                )
            else:
                component_rows.extend(
                    [
                        replace(
                            _optional_score_component(
                                "stock_value",
                                row.get("value_score_10"),
                                _candidate_value_why(row),
                                authority="medium",
                            ),
                            inputs_used=tuple(item for item in _candidate_critical_inputs(row) if item == "market_cap"),
                        ),
                        replace(
                            _optional_score_component(
                                "stock_quality",
                                row.get("quality_score_10"),
                                _candidate_quality_why(row),
                                authority="medium",
                            ),
                            inputs_used=tuple(item for item in _candidate_critical_inputs(row) if item != "market_cap"),
                        ),
                        _optional_score_component(
                            "analyst_revision",
                            row.get("analyst_revision_score_10"),
                            _candidate_revision_why(row),
                            authority="low",
                        ),
                    ]
                )
        component_rows.extend(
            [
                _forecast_component(instrument_id, "baseline", raw_forecast_scores, forecast_details, forecasts),
                _forecast_component(instrument_id, "timesfm", raw_forecast_scores, forecast_details, forecasts),
                _forecast_component(instrument_id, "toto", raw_forecast_scores, forecast_details, forecasts),
            ]
        )
        components = _attach_component_provenance(component_rows, as_of_date, decision_date)
        weight_map = _headline_weights_for_components("ETF" if asset_type == "ETF" else "STOCK", asset_type, components)
        _raw_final, evidence_score = combine_component_scores(components, weight_map)
        quality_score = _evidence_quality_score(components, warnings=blocked, asset_type=asset_type)
        risk_friction = _risk_friction_score(components, warnings=blocked)
        final_label, final_action, decision = final_label_from_scores(evidence_score, quality_score, risk_friction, warnings=blocked)
        calibration_info = _calibration_info(calibration_by_id, instrument_id)
        trust_info = _backtest_trust_info({}, instrument_id, candidate=True)
        maturity = _evidence_maturity(
            rows=row.get("rows"),
            final_score=evidence_score,
            evidence_quality=quality_score,
            risk_friction=risk_friction,
            metrics=row.to_dict(),
            existing_warnings=blocked,
        )
        validity = _model_backtest_validity(
            components,
            calibration_score=_safe_float(calibration_info.get("score")),
            backtest_score=_safe_float(trust_info.get("score")),
            candidate=True,
        )
        template_labels = strategy_template_labels(
            asset_type=asset_type,
            evidence_score=evidence_score,
            risk_friction_score=risk_friction,
            component_scores=_component_score_map(components),
            regime_label=str(regime.get("regime_label") or ""),
        )
        output.append(
            SimpleInstrumentScore(
                instrument_key=f"candidate:{instrument_id}",
                display_id=instrument_id,
                source_group=source_group_for_analysis_tier(row.get("analysis_tier") or "secondary"),
                asset_type=asset_type,
                name=str(row.get("name") or instrument_id),
                yahoo_symbol=str(row.get("yahoo_symbol") or instrument_id),
                latest_date=str(row.get("latest_date") or "unknown"),
                latest_price=_safe_float(row.get("latest_price")),
                isin=_noneable_str(row.get("isin")),
                analysis_tier=str(row.get("analysis_tier") or "secondary"),
                data_policy=str(row.get("data_policy") or "yfinance_only"),
                **_shared_score_fields(
                    components=components,
                    evidence_score=evidence_score,
                    quality_score=quality_score,
                    risk_friction=risk_friction,
                    decision=decision,
                    final_label=final_label,
                    final_action=final_action,
                    trust_info=trust_info,
                    calibration_info=calibration_info,
                    regime=regime,
                    maturity=maturity,
                    validity=validity,
                    template_labels=template_labels,
                ),
                one_line_reason=_summary_reason(decision, evidence_score, components, asset_type=asset_type, flags=blocked, quality_score=quality_score, risk_friction_score=risk_friction),
                warnings=blocked,
                model_versions_used=_forecast_versions_for_instrument(forecasts, instrument_id),
                portfolio_fit_label="Candidate portfolio fit pending: not in clean portfolio price panel.",
                business_model=_business_model_for_sector(row.get("sector")) if asset_type != "ETF" else None,
                portfolio_fit_score_10=None,
                benchmark_attribution_label="Benchmark attribution pending: candidate price history is not yet in the clean yfinance price panel.",
                sector_theme_warning="Sector/theme concentration pending: candidate metadata is not yet normalised into the configured universe.",
                **_friction_edge_fields(
                    evidence_score,
                    components,
                    volatility=_safe_float(row.get("volatility_60d_ann")),
                    expected_return_distribution=return_distributions.get(instrument_id) or {},
                    order_value_eur=None,
                    cost_estimate=None,
                ),
            )
        )
    return [_with_score_band(_with_canonical_score(_with_critical_evidence(score))) for score in output]


def headline_score_band(
    components: Iterable[SimpleScoreComponent],
    weights: Mapping[str, float],
    headline: float | None,
    boundaries: Iterable[float],
) -> tuple[float, float, bool, str] | None:
    """Weighted band of the headline from the eligible components' bands; components without a band are held at their point.

    Informational only: the band never changes ``headline`` and never feeds a gate. None when no eligible component carries a band.
    """

    headline_value = _safe_float(headline)
    if headline_value is None or not 0.0 <= headline_value <= 10.0:
        return None
    lows = highs = total = 0.0
    banded = eligible = 0
    for component in components:
        weight_value = _safe_float(weights.get(component.key, 0.0))
        if weight_value is None or weight_value < 0:
            return None
        if weight_value == 0 or not _component_is_score_eligible(component) or component.score_10 is None:
            continue
        weight = weight_value
        point = float(component.score_10)
        has_low, has_high = component.band_low is not None, component.band_high is not None
        if has_low != has_high:
            return None
        has_band = has_low and has_high
        if has_band:
            low, high = _safe_float(component.band_low), _safe_float(component.band_high)
            if low is None or high is None or not 0.0 <= low <= high <= 10.0:
                return None
            lows += min(low, point) * weight
            highs += max(high, point) * weight
        else:
            lows += point * weight
            highs += point * weight
        total += weight
        eligible += 1
        banded += int(has_band)
    if banded == 0 or total <= 0:
        return None
    low, high = round(min(lows / total, headline_value), 2), round(max(highs / total, headline_value), 2)
    basis = f"weighted component bands ({banded} of {eligible} eligible components carry a band; the others are held at their point score)"
    return low, high, band_is_label_stable(low, high, tuple(boundaries)), basis


def _with_score_band(score: SimpleInstrumentScore) -> SimpleInstrumentScore:
    """Attach the informational headline uncertainty band; failures to derive it leave the band absent (never a guess)."""

    if score.final_score_10 is None or score.identity_conflict_reason is not None:
        return score
    try:
        weights = _headline_weights_for_components(
            "ETF" if score.asset_type == "ETF" else "STOCK", score.asset_type, score.components
        )
        boundaries = label_boundaries_from(load_stock_config().get("scoring", {}).get("uncertainty", {}))
    except Exception:  # noqa: BLE001 - the band is informational; no weights or config means no band
        return score
    band = headline_score_band(score.components, weights, score.final_score_10, boundaries)
    if band is None:
        return score
    return replace(score, score_band_low=band[0], score_band_high=band[1], label_stable=band[2], score_band_basis=band[3])


def _candidate_critical_inputs(row: pd.Series) -> tuple[str, ...]:
    """Solvency, owner-claim and capital evidence ids a candidate row holds (finite values only)."""

    held = []
    if _safe_float(row.get("market_cap")):
        held.append("market_cap")
    for name in ("debt_to_equity", "net_debt_to_ebitda", "interest_coverage", "cet1_ratio", "total_capital_ratio"):
        if _safe_float(row.get(name)) is not None:
            held.append(name)
    return tuple(held)


def _read_latest_csv(directory: Path, pattern: str) -> tuple[pd.DataFrame, Path | None]:
    try:
        files = sorted(
            directory.glob(pattern),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return pd.DataFrame(), None
    if not files:
        return pd.DataFrame(), None
    path = files[0]
    try:
        return pd.read_csv(path), path
    except (
        OSError,
        UnicodeError,
        ValueError,
        pd.errors.EmptyDataError,
        pd.errors.ParserError,
    ):
        return pd.DataFrame(), None


def load_latest_candidate_report(directory: Path | None = None) -> tuple[pd.DataFrame, Path | None]:
    directory = REPORTS_DIR if directory is None else directory
    return _read_latest_csv(directory, "yfinance_trade_candidate_analysis_*.csv")


def _latest_candidate_input_frame(directory: Path | None = None) -> pd.DataFrame:
    directory = RAW_DIR / "trade_candidates" if directory is None else directory
    frame, _path = _read_latest_csv(directory, "yahoo_trade_candidates_*.csv")
    if "instrument_id" not in frame or "yahoo_symbol" not in frame:
        return pd.DataFrame()
    return frame


def _pending_configured_score(
    identity,
    yahoo_symbol: str,
    *,
    reason: str = PENDING_WORKFLOW_REASON,
) -> SimpleInstrumentScore:
    asset_type = _display_asset_type(identity)
    analysis_tier = str(_config_extra(identity, "analysis_tier", "primary"))
    return SimpleInstrumentScore(
        instrument_key=f"configured:{identity.id}",
        display_id=identity.id,
        source_group=source_group_for_analysis_tier(analysis_tier),
        asset_type=asset_type,
        name=identity.name,
        yahoo_symbol=yahoo_symbol,
        instrument_currency=identity.currency,
        latest_date="pending refresh",
        latest_price=None,
        isin=identity.isin or "needs_verification",
        analysis_tier=analysis_tier,
        data_policy=str(_config_extra(identity, "data_policy", "yfinance_now_multi_provider_later")),
        final_score_10=None,
        decision="Pending Refresh",
        one_line_reason=reason,
        components=_pending_components(asset_type, reason=reason),
        warnings=["pending_refresh"],
        evidence_score_10=None,
        evidence_quality_10=None,
        risk_friction_10=None,
        final_label="pending_refresh",
        final_action="manual_review",
        model_authority_label="Model evidence pending",
        backtest_trust_label="Backtest pending",
        model_calibration_label="Calibration pending",
        market_regime_label="Regime unavailable until refreshed",
        portfolio_fit_label=_pending_candidate_portfolio_label(source_group_for_analysis_tier(analysis_tier)),
        strategy_template_label="pending_refresh",
        strategy_template_descriptions="Run the workflow buttons to calculate algorithms and optional model confirmation.",
        evidence_maturity_state="pending_refresh",
        evidence_maturity_label="No refreshed local yfinance evidence exists for this instrument yet.",
        too_good_to_be_true_warning="No evidence yet",
        evidence_sanity_warnings=["pending_refresh"],
        evidence_warning_count=1,
        benchmark_attribution_label="Benchmark attribution pending until yfinance prices are refreshed.",
        sector_theme_warning="Sector/theme context is metadata-only until refreshed.",
        backtest_validity="not_evaluated",
        model_contamination_risk="not_evaluated",
        model_authority_reason="No model row exists yet; models cannot affect the score.",
        calibration_required=True,
    )


def _native_sparebank_score(display_id: str, *, decision_time: object = None) -> tuple[float | None, str]:
    """Read the stored native scorecard result (computed by the Sparebank refresh), never recompute here."""

    row = latest_sparebank_scores(decision_time=decision_time).get(str(display_id))
    value = None if row is None else row.get("final_combined_score_10")
    try:
        score = float(value) if value is not None and isfinite(float(value)) else None
    except (TypeError, ValueError):
        score = None
    if score is None or not 0 <= score <= 10:
        return None, "Underwriting is determined by the Sparebank scorecard (pending: not enough filing evidence for a composite yet); tactical evidence is presented separately."
    coverage = row.get("coverage")
    try:
        coverage_text = f"{float(coverage):.0%} of axis evidence"
    except (TypeError, ValueError):
        coverage_text = "coverage unknown"
    as_of = _noneable_str(row.get("data_as_of_date")) or "unknown date"
    return round(score, 2), f"Sparebank scorecard {score:.1f}/10 from {coverage_text} (as of {as_of})."


def _sparebank_scorecard_status(
    *,
    instrument_key: str,
    display_id: str,
    name: str,
    yahoo_symbol: str,
    asset_type: str,
    instrument_currency: str | None,
    isin: str | None,
    data_policy: str,
    latest: dict[str, object] | None = None,
    decision_time: object = None,
) -> SimpleInstrumentScore:
    native_score, native_reason = _native_sparebank_score(display_id, decision_time=decision_time)
    latest = latest or {}
    return SimpleInstrumentScore(
        instrument_key=instrument_key,
        display_id=display_id,
        source_group=SPAREBANKEN_TIER_LABEL,
        asset_type=asset_type,
        name=name,
        yahoo_symbol=yahoo_symbol,
        instrument_currency=instrument_currency,
        latest_date=str(latest.get("date") or "unavailable"),
        latest_price=_safe_float(latest.get("price")),
        isin=isin,
        analysis_tier="sparebanken",
        data_policy=data_policy,
        final_score_10=native_score,
        decision="Sparebank scorecard" if native_score is not None else "Sparebank scorecard required",
        one_line_reason=native_reason,
        components=[],
        warnings=[],
        evidence_score_10=None,
        evidence_quality_10=None,
        risk_friction_10=None,
        final_label="scorecard_owned",
        final_action="manual_review",
        model_authority_label="Underwriting from the Sparebank scorecard",
        strategy_template_label="scorecard_owned",
        strategy_template_descriptions=(
            "The native Sparebank scorecard owns underwriting; tactical evidence remains separate."
        ),
        evidence_maturity_state="scorecard_owned",
        evidence_maturity_label="Underwriting status is provided by the Sparebank scorecard.",
    )


def _pending_candidate_score(row: pd.Series, asset_type: str) -> SimpleInstrumentScore:
    instrument_id = str(row.get("instrument_id") or "").strip()
    source_group = source_group_for_analysis_tier(row.get("analysis_tier") or "secondary")
    return SimpleInstrumentScore(
        instrument_key=f"candidate:{instrument_id}",
        display_id=instrument_id,
        source_group=source_group,
        asset_type=asset_type,
        name=str(row.get("name") or instrument_id),
        yahoo_symbol=str(row.get("yahoo_symbol") or instrument_id),
        latest_date="pending refresh",
        latest_price=None,
        isin=_noneable_str(row.get("isin")),
        analysis_tier=str(row.get("analysis_tier") or "secondary"),
        data_policy=str(row.get("data_policy") or "yfinance_only"),
        final_score_10=None,
        decision="Pending Refresh",
        one_line_reason=PENDING_WORKFLOW_REASON,
        components=_pending_components(asset_type),
        warnings=["pending_refresh"],
        evidence_score_10=None,
        evidence_quality_10=None,
        risk_friction_10=None,
        final_label="pending_refresh",
        final_action="manual_review",
        model_authority_label="Model evidence pending",
        backtest_trust_label="Backtest pending",
        model_calibration_label="Calibration pending",
        market_regime_label="Regime unavailable until refreshed",
        portfolio_fit_label=_pending_candidate_portfolio_label(source_group),
        strategy_template_label="pending_refresh",
        strategy_template_descriptions="Run the workflow buttons to calculate algorithms and optional model confirmation.",
        evidence_maturity_state="pending_refresh",
        evidence_maturity_label="No refreshed local yfinance evidence exists for this instrument yet.",
        too_good_to_be_true_warning="No evidence yet",
        evidence_sanity_warnings=["pending_refresh"],
        evidence_warning_count=1,
        benchmark_attribution_label="Benchmark attribution pending until yfinance prices are refreshed.",
        sector_theme_warning="Sector/theme context is metadata-only until refreshed.",
        backtest_validity="not_evaluated",
        model_contamination_risk="not_evaluated",
        model_authority_reason="No model row exists yet; models cannot affect the score.",
        calibration_required=True,
    )


def _pending_components(asset_type: str, *, reason: str = PENDING_WORKFLOW_REASON) -> list[SimpleScoreComponent]:
    keys = ["data_quality", "momentum", "trend", "risk", "relative_strength", "liquidity_cost"]
    if asset_type == "ETF":
        keys.append("etf_exposure")
    elif _is_stock_like_asset_type(asset_type):
        keys.extend(["stock_value", "stock_quality", "analyst_revision"])
    keys.extend(["baseline", "timesfm", "toto"])
    return [_pending_component(key, reason=reason) for key in keys]


def _pending_component(key: str, *, reason: str = PENDING_WORKFLOW_REASON) -> SimpleScoreComponent:
    role = (
        "model_confirmation"
        if key in {"baseline", "timesfm", "toto"}
        else "risk_friction"
        if key in {"risk", "etf_exposure"}
        else "evidence"
    )
    authority = "low" if role == "model_confirmation" else "hard" if key == "data_quality" else "medium"
    return SimpleScoreComponent(
        key=key,
        label=COMPONENT_LABELS[key],
        score_10=None,
        raw_score=None,
        status="N/A",
        explanation=COMPONENT_EXPLANATIONS[key],
        good_score=GOOD_SCORE_TEXT[key],
        why=reason,
        authority=authority,
        score_role=role,
    )


def _display_asset_type(identity) -> str:
    value = str(_config_extra(identity, "instrument_type", identity.asset_class) or identity.asset_class or "").strip().lower()
    if value == "etf":
        return "ETF"
    if value == "certificate":
        return "Certificate"
    if value == "stock":
        return "Stock"
    if value in {"equity_certificate", "equity certificate"}:
        return "Equity certificate"
    return "ETF" if "etf" in value else "Stock" if value == "equity" else value.title() or "Instrument"


def _config_extra(identity, key: str, default: object = None) -> object:
    extra = getattr(identity, "model_extra", None) or {}
    if key in extra:
        return extra[key]
    return getattr(identity, key, default)


def _candidate_row_is_pending(row: pd.Series) -> bool:
    latest_date = _noneable_str(row.get("latest_date"))
    latest_price = _safe_float(row.get("latest_price"))
    rows = _safe_float(row.get("rows"))
    score = _safe_float(row.get("final_score_10"))
    has_report_marker = any(_noneable_str(row.get(column)) for column in ("blocked_by", "decision", "final_label"))
    return latest_date is None and latest_price is None and rows is None and score is None and not has_report_marker


def _component(
    key: str,
    raw_score: float | int | None,
    why: str,
    *,
    authority: str = "medium",
    role: str = "evidence",
) -> SimpleScoreComponent:
    score = raw_to_score_10(raw_score)
    return SimpleScoreComponent(
        key=key,
        label=COMPONENT_LABELS[key],
        score_10=score,
        raw_score=None if score is None else _clamp(float(raw_score)),
        status="OK" if score is not None else "N/A",
        explanation=COMPONENT_EXPLANATIONS[key],
        good_score=GOOD_SCORE_TEXT[key],
        why=why,
        authority=authority,
        score_role=role,
    )


def _component_freshness_status(as_of_date: str | None, decision_date: date | None) -> str:
    parsed = _parse_date(as_of_date)
    if parsed is None or decision_date is None:
        return "unknown"
    if parsed > decision_date:
        return "unavailable"
    return "stale" if _business_days_between(parsed, decision_date) > 10 else "ok"


def _attach_component_provenance(
    components: list[SimpleScoreComponent],
    as_of_date: str | None,
    decision_date: date | None,
) -> list[SimpleScoreComponent]:
    clean_date = _noneable_str(as_of_date)
    freshness = _component_freshness_status(clean_date, decision_date)
    price_keys = {"data_quality", "momentum", "trend", "risk", "relative_strength", "liquidity_cost"}

    def component_freshness(component: SimpleScoreComponent) -> str:
        # Evidence carrying its own date must itself be known at the decision
        # date; neither the shared price date nor a preset status can vouch for
        # evidence dated later.
        own_date = _parse_date(component.as_of_date)
        if own_date is not None and decision_date is not None and own_date > decision_date:
            return "unavailable"
        if component.freshness_status:
            return component.freshness_status
        return freshness if component.key in price_keys else "unknown"

    return [
        replace(
            component,
            as_of_date=component.as_of_date or (clean_date if component.key in price_keys else None),
            freshness_status=component_freshness(component),
        )
        for component in components
    ]


def _forecast_component(
    instrument_id: str,
    model_name: str,
    raw_forecast_scores: dict[str, dict[str, float]],
    forecast_details: pd.DataFrame,
    forecasts: pd.DataFrame,
    *,
    decision_date: date | None = None,
    maximum_age_days: int | None = None,
) -> SimpleScoreComponent:
    raw = raw_forecast_scores.get(model_name, {}).get(instrument_id)
    if raw is not None:
        selected = _forecast_detail_row(forecast_details, model_name, instrument_id)
        why = "Valid forecast row is available and included in the weighted final score."
        # The forecast's own date ages it by the uncertainty gate's rule and setting (calendar days to the decision
        # date, stale above maximum_forecast_age_days). Undated, or without a decision date or age limit, its
        # freshness stays "unknown" and it never counts as evidence.
        forecast_date = None if selected is None else selected.get("forecast_date")
        as_of = _parse_date(forecast_date)
        freshness = None
        if as_of is not None and decision_date is not None and maximum_age_days is not None:
            age = _forecast_age_days({"decision_time": decision_date}, [{"forecast_date": forecast_date}])
            freshness = "unavailable" if age is None else "ok" if age <= maximum_age_days else "stale"
        if selected is not None:
            why = (
                f"Selected {int(selected['horizon_days'])} trading-day forecast expects "
                f"{_fmt_pct(log_to_simple_return(selected['expected_return']))} (simple return, exp(y) - 1); this maps to {raw_to_score_10(raw)}/10."
            )
        return replace(
            _component(model_name, raw, why, authority="low", role="model_confirmation"),
            as_of_date=None if as_of is None else as_of.isoformat(),
            freshness_status=freshness,
        )

    reason = _missing_forecast_reason(forecasts, model_name, instrument_id)
    return SimpleScoreComponent(
        key=model_name,
        label=COMPONENT_LABELS[model_name],
        score_10=None,
        raw_score=None,
        status="N/A",
        explanation=COMPONENT_EXPLANATIONS[model_name],
        good_score=GOOD_SCORE_TEXT[model_name],
        why=reason,
        authority="low",
        score_role="model_confirmation",
    )


def _forecast_detail_row(forecast_details: pd.DataFrame, model_name: str, instrument_id: str) -> pd.Series | None:
    if forecast_details.empty:
        return None
    frame = forecast_details[
        (forecast_details["model_name"].astype(str).str.lower() == model_name)
        & (forecast_details["etf_id"].astype(str) == instrument_id)
    ]
    if frame.empty:
        return None
    return frame.iloc[-1]


def _missing_forecast_reason(forecasts: pd.DataFrame, model_name: str, instrument_id: str) -> str:
    if forecasts.empty or not {"etf_id", "model_name"}.issubset(forecasts.columns):
        return f"No {COMPONENT_LABELS[model_name].lower()} file is loaded, so it is excluded from the final score."
    rows = forecasts[
        (forecasts["etf_id"].astype(str) == instrument_id)
        & (forecasts["model_name"].astype(str).str.lower() == model_name)
    ]
    if rows.empty:
        return f"No {COMPONENT_LABELS[model_name].lower()} row exists for this instrument."
    statuses = ", ".join(sorted({str(value) for value in rows.get("status", pd.Series(dtype=str)).dropna().unique()}))
    reason_values = []
    for column in ("reason_unavailable", "error_message"):
        if column in rows:
            reason_values.extend(str(value).strip() for value in rows[column].dropna().unique() if str(value).strip())
    suffix = f" Reason: {reason_values[0]}" if reason_values else ""
    return f"{COMPONENT_LABELS[model_name]} rows are present but not valid/allowed for scoring. Status: {statuses or 'unknown'}.{suffix}"


def _candidate_source_frame(report: pd.DataFrame, forecasts: pd.DataFrame) -> pd.DataFrame:
    if not report.empty:
        return report.copy()
    if forecasts.empty or "etf_id" not in forecasts:
        return pd.DataFrame()
    ids = sorted({str(value) for value in forecasts["etf_id"].dropna().unique()})
    return pd.DataFrame({"instrument_id": ids, "name": ids, "yahoo_symbol": ids})


def _candidate_known_peers(frame: pd.DataFrame, decision_date: date | None = None) -> pd.DataFrame:
    if decision_date is not None and "latest_date" in frame:
        # Peers observed after the decision date (or undated) are not known
        # evidence and must not move a historical peer reference.
        known = frame["latest_date"].map(
            lambda value: (parsed := _parse_date(value)) is not None and parsed <= decision_date
        )
        frame = frame.loc[known.astype(bool)]
    return frame


def _candidate_volatility_reference(frame: pd.DataFrame, decision_date: date | None = None) -> float | None:
    if "volatility_60d_ann" not in frame:
        return None
    values = pd.to_numeric(_candidate_known_peers(frame, decision_date)["volatility_60d_ann"], errors="coerce")
    values = values[values > 0].dropna()
    return float(values.median()) if not values.empty else None


def _candidate_relative_reference(frame: pd.DataFrame, decision_date: date | None = None) -> tuple[str, float] | None:
    frame = _candidate_known_peers(frame, decision_date)
    for column in ("return_6m", "return_12m", "return_3m"):
        if column not in frame:
            continue
        values = pd.to_numeric(frame[column], errors="coerce").dropna()
        if not values.empty:
            return column, float(values.median())
    return None


def _data_quality_component(info: dict[str, object], warnings: list[str], decision_date: date) -> SimpleScoreComponent:
    raw, why = _data_quality_raw_and_reason(
        latest_date=str(info.get("date") or ""),
        rows=_safe_float(info.get("rows")),
        missing_adjusted=_safe_float(info.get("missing_adjusted_close")),
        non_adjusted_count=_safe_float(info.get("non_adjusted_count")),
        warnings=warnings,
        decision_date=decision_date,
    )
    return _component("data_quality", raw, why, authority="hard", role="evidence_quality")


def _candidate_data_quality_component(row: pd.Series, warnings: list[str], decision_date: date | None) -> SimpleScoreComponent:
    raw, why = _data_quality_raw_and_reason(
        latest_date=str(row.get("latest_date") or ""),
        rows=_safe_float(row.get("rows")),
        missing_adjusted=_safe_float(row.get("missing_adjusted_close")),
        non_adjusted_count=_safe_float(row.get("non_adjusted_count")),
        warnings=warnings,
        decision_date=decision_date,
    )
    return _component("data_quality", raw, why, authority="hard", role="evidence_quality")


def _data_quality_raw_and_reason(
    *,
    latest_date: str,
    rows: float | None,
    missing_adjusted: float | None,
    non_adjusted_count: float | None,
    warnings: list[str],
    decision_date: date | None,
) -> tuple[float | None, str]:
    score = 9.0
    reason: list[str] = ["Source is yfinance, so evidence is labelled research-grade rather than institutional."]
    latest = _parse_date(latest_date)
    if latest is None:
        return -1.0, "No valid latest price date is available; this is a hard data-quality review item."
    if decision_date is None:
        return None, "Data quality freshness is unavailable because the decision as-of date is missing."
    if latest > decision_date:
        return None, "Latest price evidence is after the decision as-of date and is excluded."
    age_days = _business_days_between(latest, decision_date)
    reason.append(f"Latest price date is {latest.isoformat()} ({age_days} business days old).")
    if age_days > 10:
        score = min(score, 2.0)
        reason.append("Price data is more than 10 business days old, so evidence should be manually reviewed.")
    elif age_days > 3:
        score -= 1.5
        reason.append("Price data is outside the preferred freshness window.")
    if rows is None or rows < 120:
        score = min(score, 2.0)
        reason.append("Less than 120 valid price rows are available.")
    elif rows < 252:
        score -= 2.0
        reason.append("Less than one trading year of price history is available.")
    if missing_adjusted is None or non_adjusted_count is None or missing_adjusted > 0 or non_adjusted_count > 0:
        score = min(score, 2.0)
        reason.append("Adjusted close is missing or not marked adjusted for at least one row.")
    hard_warning_tokens = {"missing_price_data", "missing_latest_price", "insufficient_12m_history", "stale_price"}
    if hard_warning_tokens & set(warnings):
        score = min(score, 3.0)
        reason.append("Blocking warning flags are present: " + ", ".join(sorted(hard_warning_tokens & set(warnings))) + ".")
    return _score_10_to_raw(score), " ".join(reason)


def _relative_strength_why(raw: float | None) -> str:
    score = raw_to_score_10(raw)
    if score is None:
        return (
            "Relative strength is unavailable: it compares 60/120-day returns with the canonical benchmark reference, "
            "and no benchmark reference is bound to this snapshot (benchmark record missing or stale)."
        )
    return f"Relative strength input is {score}/10 after comparing with the canonical benchmark reference."


def _liquidity_component(info: dict[str, object]) -> SimpleScoreComponent:
    avg_turnover = _safe_float(info.get("avg_turnover_20"))
    spread_proxy = _safe_float(info.get("spread_proxy_20"))
    fx_unavailable = _noneable_str(info.get("fx_unavailable_reason"))
    if fx_unavailable is not None:
        return _component("liquidity_cost", None, fx_unavailable, authority="high", role="risk_friction")
    raw, why = _liquidity_raw_and_reason(
        avg_turnover,
        spread_proxy,
        conversion_note=_noneable_str(info.get("fx_note")),
        corwin_schultz=_safe_float(info.get("corwin_schultz_20")),
    )
    return _component("liquidity_cost", raw, why, authority="high", role="risk_friction")


_COST_PERCENT = re.compile(r"(?<![A-Za-z])(\d+(?:[.,]\d+)?)\s*%")
_PRODUCT_QUALITY_DEFAULT_WEIGHTS = {"cost": 0.50, "tracking_difference": 0.25, "premium_discount": 0.15, "structure": 0.10}
_PRODUCT_QUALITY_DEFAULT_STRUCTURE = {"physical_full": 9.0, "physical_sampled": 7.0, "synthetic": 4.5}
_PRODUCT_QUALITY_MAX_AGE_DAYS = 400


def _kid_ongoing_cost_pct(record: object) -> float | None:
    """Explicit ongoing-cost percentage of a KID record (percent units), else None."""

    cost_fields = getattr(record, "cost_fields", {})
    ongoing_text = cost_fields.get("ongoing_costs") if isinstance(cost_fields, dict) else None
    match = _COST_PERCENT.search(str(ongoing_text or ""))
    return None if match is None else _safe_float(match.group(1).replace(",", "."))


def _product_quality_policy() -> dict[str, object]:
    section = _score_engine_section("etf_product_quality")
    min_peers = _safe_float(section.get("min_peers"))
    weights = section.get("weights")
    structure = section.get("structure_scores")
    max_age = _safe_float(section.get("max_evidence_age_days"))
    return {
        "min_peers": int(min_peers) if min_peers is not None and min_peers >= 1 else 2,
        "max_age_days": int(max_age) if max_age is not None and max_age >= 1 else _PRODUCT_QUALITY_MAX_AGE_DAYS,
        "weights": (
            {key: float(weights[key]) for key in _PRODUCT_QUALITY_DEFAULT_WEIGHTS if _safe_float(weights.get(key)) is not None and float(weights[key]) > 0}
            if isinstance(weights, Mapping) and any(_safe_float(weights.get(key)) for key in _PRODUCT_QUALITY_DEFAULT_WEIGHTS)
            else dict(_PRODUCT_QUALITY_DEFAULT_WEIGHTS)
        ),
        "structure": (
            {key: float(structure[key]) for key in _PRODUCT_QUALITY_DEFAULT_STRUCTURE if _safe_float(structure.get(key)) is not None and 0.0 <= float(structure[key]) <= 10.0}
            if isinstance(structure, Mapping)
            else dict(_PRODUCT_QUALITY_DEFAULT_STRUCTURE)
        ),
    }


def _peer_relative_score_10(value: float | None, peer_values: Iterable[object] | None, *, min_peers: int) -> float | None:
    """1-10 rank of ``value`` against the OTHER peers where a LOWER value is better (cost, tracking error, premium gap).

    Strictly cheaper than every peer scores 10, dearer than every peer 1; ties count half. Fewer than ``min_peers``
    finite peer values means no peer tier exists, so the score is unavailable (never a neutral value).
    """

    if value is None or not isfinite(value):
        return None
    others = [number for number in (_safe_float(item) for item in (peer_values or ())) if number is not None and isfinite(number)]
    if len(others) < max(1, min_peers):
        return None
    worse = sum(1 for number in others if number > value)
    equal = sum(1 for number in others if number == value)
    return round(1.0 + 9.0 * (worse + 0.5 * equal) / len(others), 2)


def _evidence_age_status(as_of_date: object, decision_date: date | None, max_age_days: int) -> str:
    parsed = _parse_date(as_of_date)
    if parsed is None or decision_date is None:
        return "unknown"
    if parsed > decision_date:
        return "unavailable"
    return "stale" if (decision_date - parsed).days > max_age_days else "ok"


def build_priips_kid_cost_evidence(
    record: object,
    *,
    as_of_date: date | None = None,
    peer_costs_pct: Iterable[object] | None = None,
    max_age_days: int | None = None,
) -> SimpleScoreComponent:
    """Score the issuer KID ongoing cost of an ETF against the cost tier of its same-exposure peers.

    A lower disclosed cost is better *relative to the peers*: ``peer_costs_pct`` are the other funds' ongoing costs in
    percent. Without a peer tier (fewer than the configured minimum of peers) there is no honest scale, so the component
    is unavailable; no absolute cost ceiling is invented. The PRIIPs SRI is a risk indicator: it is never mapped to the
    ``risk`` component or to cost. Incomplete, conflicted or stale records remain observable but score-ineligible.
    ``max_age_days`` (default: the 10-business-day rule of the price components) bounds the document age.
    """

    document_date = _noneable_str(getattr(record, "document_date", None))
    source_sha = _noneable_str(getattr(record, "source_sha256", None))
    source_id = f"priips_kid:{source_sha}" if source_sha else ""
    freshness = (
        _component_freshness_status(document_date, as_of_date)
        if max_age_days is None
        else _evidence_age_status(document_date, as_of_date, max_age_days)
    )
    warnings = tuple(str(item).strip() for item in (getattr(record, "warnings", ()) or ()) if str(item).strip())
    conflict_id = "methodology_holdings_conflict" if "methodology_holdings_conflict" in warnings else None
    cost_fields = getattr(record, "cost_fields", {})
    cost_text = " ".join(str(value) for value in cost_fields.values()) if isinstance(cost_fields, dict) else ""
    malformed_cost = bool(re.search(r"What are the costs|cost_table_malformed", cost_text, re.IGNORECASE)) or "cost_table_malformed" in warnings
    explicit_value = _kid_ongoing_cost_pct(record)
    sri = _safe_int(getattr(record, "sri", None))
    key = "etf_product_quality"
    min_peers = int(_product_quality_policy()["min_peers"])
    score_10 = (
        None
        if explicit_value is None
        else _peer_relative_score_10(explicit_value, peer_costs_pct, min_peers=min_peers)
    )
    raw_score = _score_10_to_raw(score_10)
    if explicit_value is None:
        value_reason = "No explicit numeric KID cost percentage is available."
        if sri is not None:
            value_reason += f" The KID summary risk indicator {sri} is a risk measure: it is never mapped to cost or to the risk component."
    elif score_10 is None:
        value_reason = (
            f"Issuer KID reports an explicit cost percentage of {explicit_value:g}%, but fewer than {min_peers} "
            "same-exposure peers have a cost, so there is no peer cost tier to rank it against."
        )
    else:
        value_reason = (
            f"Issuer KID reports an explicit cost percentage of {explicit_value:g}%, ranked {score_10}/10 against the "
            "cost tier of its same-exposure peers (lower cost is better); no proxy cost was invented."
        )
    eligible_record = bool(
        getattr(record, "score_eligible", False)
        and not bool(getattr(record, "manual_review", False))
        and not warnings
        and bool(source_id)
        and explicit_value is not None
        and not malformed_cost
        and freshness == "ok"
    )
    if not eligible_record:
        raw_score = None
        score_10 = None
    status = "OK" if score_10 is not None else "N/A"
    if warnings:
        value_reason += " Manual review is required: " + ", ".join(warnings) + "."
    elif freshness in {"stale", "stale_block", "missing", "missing_or_pending", "unknown"}:
        value_reason += f" KID freshness is {freshness or 'unknown'} and is excluded."
    return SimpleScoreComponent(
        key=key,
        label=COMPONENT_LABELS[key],
        score_10=score_10,
        raw_score=raw_score,
        status=status,
        explanation=COMPONENT_EXPLANATIONS[key],
        good_score=GOOD_SCORE_TEXT[key],
        why=value_reason if score_10 is not None else "KID evidence is unavailable or excluded from scoring. " + value_reason,
        authority="medium",
        score_role="product_quality",
        source_id=source_id or "priips_kid:unavailable",
        source_authority="issuer_document",
        as_of_date=document_date,
        freshness_status=freshness,
        conflict_id=conflict_id,
        evidence_quality=1.0 if eligible_record else "manual_review",
    )


def _product_quality_unavailable(why: str, **changes: object) -> SimpleScoreComponent:
    return replace(
        _optional_score_component("etf_product_quality", None, why, authority="medium"),
        score_role="product_quality",
        **changes,
    )


def _etf_product_quality_component(
    inputs: Mapping[str, object] | None,
    peers: Mapping[str, object] | None,
    decision_date: date | None,
) -> SimpleScoreComponent:
    """ETF product-quality block, separate from exposure: cost, tracking difference, premium/discount, structure.

    Every metric is ranked against the other funds of the same exposure/benchmark group (lower is better), never
    against a fixed scale. The cost (a decimal TER, else a scorable KID component) is required: a missing cost makes the
    whole block unavailable, never neutral. The other metrics are scored when present and the reason names each one that
    is not scored; the configured weights are renormalised over the scored metrics only in that visible way.
    """

    label = COMPONENT_LABELS["etf_product_quality"]
    if not inputs:
        return _product_quality_unavailable(f"{label}: no product data (TER, tracking difference, premium/discount, structure) is available for this ETF.")
    policy = _product_quality_policy()
    min_peers = int(policy["min_peers"])
    peers = peers or {}
    notes: list[str] = []
    scores: dict[str, float] = {}
    ter = _safe_float(inputs.get("ter"))
    kid_record = inputs.get("kid_record")
    as_of = _noneable_str(inputs.get("as_of_date"))
    source_id = _noneable_str(inputs.get("source_id")) or COMPONENT_SOURCE_IDS["etf_product_quality"]
    # KID cost has its own date; it cannot vouch for the configured product metrics.
    metrics_present = (
        any(_safe_float(inputs.get(key)) is not None for key in ("ter", "tracking_difference", "premium_discount_bps"))
        or _structure_bucket(inputs.get("structure")) is not None
    )
    metric_freshness = _evidence_age_status(as_of, decision_date, int(policy["max_age_days"]))
    if metrics_present and metric_freshness != "ok":
        return _product_quality_unavailable(
            f"{label}: product metric vintage is {metric_freshness}; every scored metric must be fresh at the decision date.",
            as_of_date=as_of, freshness_status=metric_freshness,
        )
    if ter is not None and not 0.0 <= ter <= 0.10:
        notes.append(f"TER {ter} is outside 0-10% as a decimal fraction and is treated as missing")
        ter = None
    if ter is not None:
        cost_score = _peer_relative_score_10(ter, peers.get("ter"), min_peers=min_peers)
        if cost_score is None:
            return _product_quality_unavailable(
                f"{label}: TER {ter:.2%} has fewer than {min_peers} same-exposure peers with a TER, so there is no peer tier to rank it against."
            )
        scores["cost"] = cost_score
        notes.append(f"TER {ter:.2%} ranks {cost_score}/10 against its peers")
    else:
        kid = (
            None
            if kid_record is None
            else build_priips_kid_cost_evidence(
                kid_record,
                as_of_date=decision_date,
                peer_costs_pct=[value * 100.0 for value in (peers.get("ter") or ()) if isinstance(value, (int, float))],
                max_age_days=int(policy["max_age_days"]),
            )
        )
        if kid is None or kid.score_10 is None or not kid.score_eligible:
            return _product_quality_unavailable(
                f"{label}: TER and a scorable KID ongoing cost are both missing; product quality is never assumed."
            )
        scores["cost"] = float(kid.score_10)
        as_of, source_id = kid.as_of_date, str(kid.source_id or source_id)
        notes.append(f"KID ongoing cost ranks {kid.score_10}/10 against its peers")
    if _parse_date(as_of) is None:
        return _product_quality_unavailable(f"{label}: the vintage (as-of date) of the cost evidence is missing, so it cannot be tied to the decision date.")
    for metric, name, unit in (("tracking_difference", "tracking difference", ""), ("premium_discount_bps", "premium/discount", " bps")):
        raw = _safe_float(inputs.get(metric))
        key = "premium_discount" if metric == "premium_discount_bps" else metric
        if raw is None:
            notes.append(f"{name} not scored (missing)")
            continue
        score = _peer_relative_score_10(abs(raw), peers.get(metric), min_peers=min_peers)
        if score is None:
            notes.append(f"{name} not scored (fewer than {min_peers} peers)")
            continue
        scores[key] = score
        notes.append(f"|{name}| {abs(raw):.4g}{unit} ranks {score}/10")
    structure = _noneable_str(inputs.get("structure"))
    structure_key = _structure_bucket(structure)
    if structure_key is not None and structure_key in policy["structure"]:
        scores["structure"] = float(policy["structure"][structure_key])
        notes.append(f"structure {structure} scores {scores['structure']}/10")
    else:
        notes.append("structure not scored (missing or unrecognised)")
    weights = policy["weights"]
    used = {key: float(weights[key]) for key in scores if key in weights}
    total = sum(used.values())
    if total <= 0:
        return _product_quality_unavailable(f"{label}: no weighted metric could be scored.")
    score_10 = round(_clamp_score_10(sum(scores[key] * weight for key, weight in used.items()) / total), 1)
    freshness = _evidence_age_status(as_of, decision_date, int(policy["max_age_days"]))
    if freshness != "ok":
        return _product_quality_unavailable(f"{label}: cost evidence is {freshness}.", as_of_date=as_of, freshness_status=freshness)
    component = _optional_score_component("etf_product_quality", score_10, f"{label}: " + "; ".join(notes) + ".", authority="medium")
    if component.score_10 is None:
        return _product_quality_unavailable(component.why)
    return replace(
        component,
        score_role="product_quality",
        source_id=source_id,
        source_authority="issuer_document",
        as_of_date=as_of,
        freshness_status=freshness,
        evidence_quality=1.0,
    )


def _structure_bucket(value: object) -> str | None:
    text = str(value or "").strip().casefold().replace("-", "_").replace(" ", "_")
    if not text:
        return None
    if "synthetic" in text or "swap" in text:
        return "synthetic"
    if "sampl" in text or "optimi" in text:
        return "physical_sampled"
    if "physical" in text or "full" in text or "replicat" in text:
        return "physical_full"
    return None


def _etf_peer_group(identity: object) -> str | None:
    """Exposure/benchmark peer group of a configured ETF: its universe theme (never a guess when blank)."""

    theme = _noneable_str(getattr(identity, "theme", None))
    return theme.casefold() if theme else None


def _json_value(value: object, default: object) -> object:
    try:
        return json.loads(value) if isinstance(value, str) else default
    except ValueError:
        return default


def _kid_record_lookup() -> dict[str, object]:
    """Latest successful KID per instrument id (and ISIN) as score-seam records; empty when the store is unreadable."""

    try:
        frame = read_priips_kid_records()
    except Exception:  # noqa: BLE001 - optional evidence: an unreadable store means no KID, never a guess
        return {}
    if frame is None or frame.empty or not {"instrument_id", "document_date"}.issubset(frame.columns):
        return {}
    output: dict[str, object] = {}
    for _, row in frame.sort_values("document_date", na_position="first", kind="stable").iterrows():
        if row.get("success") is not True and str(row.get("success")).casefold() != "true":
            continue

        warnings = _json_value(row.get("warnings"), [])
        cost_fields = _json_value(row.get("cost_fields"), {})
        record = SimpleNamespace(
            document_date=_noneable_str(row.get("document_date")),
            source_sha256=_noneable_str(row.get("source_sha256")),
            warnings=tuple(warnings) if isinstance(warnings, list) else ("warnings_unreadable",),
            cost_fields=cost_fields if isinstance(cost_fields, dict) else {},
            sri=_safe_int(row.get("sri")),
            score_eligible=_as_bool(row.get("score_eligible", False)),
            manual_review=_as_bool(row.get("manual_review", False)),
        )
        for identifier in (_noneable_str(row.get("instrument_id")), _noneable_str(row.get("isin"))):
            if identifier:
                output[identifier] = record
    return output


def _etf_product_quality_lookup(
    config: AppConfig,
    decision_date: date | None = None,
    *,
    kids: Mapping[str, object] | None = None,
) -> tuple[dict[str, dict[str, object]], dict[str, dict[str, list[float]]]]:
    """Per configured ETF: product-quality inputs and the metric values of its same-exposure peers (excluding itself).

    Peer values are point-in-time: a peer counts only when its own vintage (the KID ``document_date`` or the configured
    ``product_quality_as_of``) is known, not after ``decision_date`` and within the policy max evidence age. Without a
    decision date no vintage can be verified, so the peer tier is empty (fail closed).
    """

    identities = [item for item in config.universe.by_id().values() if _display_asset_type(item) == "ETF"]
    kids = _kid_record_lookup() if kids is None else kids
    max_age_days = int(_product_quality_policy()["max_age_days"])
    own: dict[str, dict[str, object]] = {}
    for identity in identities:
        extra = {name: _config_extra(identity, name) for name in ("tracking_difference", "premium_discount_bps", "replication", "structure", "product_quality_as_of")}
        kid_record = kids.get(identity.id) or (kids.get(str(identity.isin)) if identity.isin else None)
        own[identity.id] = {
            "ter": _safe_float(identity.ter),
            "tracking_difference": _safe_float(extra["tracking_difference"]),
            "premium_discount_bps": _safe_float(extra["premium_discount_bps"]),
            "structure": _noneable_str(extra["structure"]) or _noneable_str(extra["replication"]),
            "as_of_date": _noneable_str(extra["product_quality_as_of"]),
            "kid_record": kid_record,
        }
    groups: dict[str, list[str]] = {}
    for identity in identities:
        group = _etf_peer_group(identity)
        if group is not None:
            groups.setdefault(group, []).append(identity.id)

    def vintage_ok(as_of: object) -> bool:
        return _evidence_age_status(as_of, decision_date, max_age_days) == "ok"

    def cost_pct(instrument_id: str) -> float | None:
        values = own[instrument_id]
        ter = _safe_float(values["ter"])
        if ter is not None and 0.0 <= ter <= 0.10:
            return ter * 100.0 if vintage_ok(values["as_of_date"]) else None
        record = values["kid_record"]
        if record is None or not getattr(record, "score_eligible", False) or not vintage_ok(getattr(record, "document_date", None)):
            return None
        return _kid_ongoing_cost_pct(record)

    def metric_pct(instrument_id: str, metric: str) -> float | None:
        values = own[instrument_id]
        return _safe_float(values[metric]) if vintage_ok(values["as_of_date"]) else None

    inputs: dict[str, dict[str, object]] = {}
    peers: dict[str, dict[str, list[float]]] = {}
    for identity in identities:
        values = own[identity.id]
        members = [item for item in groups.get(_etf_peer_group(identity) or "", []) if item != identity.id]
        cost_peers = [value for value in (cost_pct(item) for item in members) if value is not None]
        peers[identity.id] = {
            "ter": [value / 100.0 for value in cost_peers],
            "tracking_difference": [abs(v) for v in (metric_pct(item, "tracking_difference") for item in members) if v is not None],
            "premium_discount_bps": [abs(v) for v in (metric_pct(item, "premium_discount_bps") for item in members) if v is not None],
        }
        inputs[identity.id] = dict(values)
    return inputs, peers


def _candidate_liquidity_component(row: pd.Series) -> SimpleScoreComponent:
    avg_turnover = _safe_float(row.get("median_turnover_60d_eur"))
    spread_proxy = _safe_float(row.get("high_low_spread_proxy_20"))
    raw, why = _liquidity_raw_and_reason(avg_turnover, spread_proxy)
    return _component("liquidity_cost", raw, why, authority="high", role="risk_friction")


def _liquidity_raw_and_reason(
    avg_turnover_eur: float | None,
    spread_proxy: float | None,
    *,
    conversion_note: str | None = None,
    corwin_schultz: float | None = None,
    order_size_eur: float | None = None,
) -> tuple[float | None, str]:
    """Liquidity score: order size / ADV participation, then a spread-cost adjustment.

    ``spread_proxy`` is the mean daily high-low range as a fraction of the close (``range_proxy_bps``): a volatility
    measure, not a spread. ``corwin_schultz`` is the Corwin-Schultz estimated proportional spread when OHLC exists and
    takes precedence over the range proxy.
    """

    if avg_turnover_eur is None or avg_turnover_eur <= 0:
        return None, "No usable yfinance volume/turnover data is available for a liquidity-cost estimate."
    policy = _liquidity_policy()
    order = order_size_eur if order_size_eur is not None and order_size_eur > 0 else policy["order_size"]
    participation = order / avg_turnover_eur
    score = policy["floor"]
    for max_participation, ladder_score in policy["ladder"]:
        if participation <= max_participation:
            score = ladder_score
            break
    if corwin_schultz is not None and corwin_schultz > 0:
        cs_bps = corwin_schultz * 10_000.0
        spread_text = f"Corwin-Schultz spread estimate is about {cs_bps:.0f} bps"
        penalty = policy["cs_penalty"]
        if cs_bps > penalty["severe"]:
            score -= 2.0
        elif cs_bps > penalty["moderate"]:
            score -= 1.0
    elif spread_proxy is not None and spread_proxy > 0:
        range_bps = spread_proxy * 10_000.0
        spread_text = f"range_proxy_bps is about {range_bps:.0f} (daily high-low range: a volatility proxy, not a quoted spread)"
        if range_bps > 350:
            score -= 2.0
        elif range_bps > 200:
            score -= 1.0
        elif range_bps < 80:
            score += 0.5
    else:
        spread_text = "spread estimate unavailable (no OHLC range)"
    score = _clamp_score_10(score)
    why = (
        f"Order size EUR {order:,.0f} is {participation:.2%} of the average daily traded value (ADV) "
        f"of EUR {avg_turnover_eur:,.0f} (order/ADV); {spread_text}. Costs are estimated conservatively from yfinance OHLCV."
    )
    if conversion_note:
        why = f"{why} {conversion_note}"
    return _score_10_to_raw(score), why


_LIQUIDITY_DEFAULTS: dict[str, object] = {
    "order_size": 10_000.0,
    "ladder": ((0.001, 9.5), (0.005, 8.0), (0.02, 6.5), (0.10, 5.0), (0.40, 3.5)),
    "floor": 2.0,
    "cs_min_pairs": 5,
    "cs_penalty": {"severe": 100.0, "moderate": 50.0, "tight": 15.0},
}


def _score_engine_section(name: str) -> Mapping[str, object]:
    """One top-level mapping of score_engine_v3.yaml (empty when absent or unreadable: callers use documented defaults)."""

    try:
        stat = FORMULA_PATH.stat()
        loaded = _score_engine_yaml(str(FORMULA_PATH), stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    section = loaded.get(name) if isinstance(loaded, Mapping) else None
    return section if isinstance(section, Mapping) else {}


@lru_cache(maxsize=4)
def _score_engine_yaml(path: str, mtime_ns: int, size: int) -> object:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def _liquidity_policy() -> dict[str, object]:
    """Configured order size, participation ladder and Corwin-Schultz thresholds (documented defaults on any gap)."""

    section = _score_engine_section("liquidity")
    policy = dict(_LIQUIDITY_DEFAULTS)
    order = _safe_float(section.get("default_order_size_eur"))
    if order is not None and order > 0:
        policy["order_size"] = order
    floor = _safe_float(section.get("floor_score_10"))
    if floor is not None and 0.0 <= floor <= 10.0:
        policy["floor"] = floor
    ladder = section.get("participation_ladder")
    if isinstance(ladder, (list, tuple)) and ladder:
        steps = [
            (_safe_float(step.get("max_participation")), _safe_float(step.get("score_10")))
            for step in ladder
            if isinstance(step, Mapping)
        ]
        if steps and len(steps) == len(ladder) and all(a is not None and b is not None and a > 0 and 0.0 <= b <= 10.0 for a, b in steps):
            policy["ladder"] = tuple(sorted((float(a), float(b)) for a, b in steps if a is not None and b is not None))
    pairs = _safe_float(section.get("corwin_schultz_min_pairs"))
    if pairs is not None and pairs >= 1:
        policy["cs_min_pairs"] = int(pairs)
    penalty = section.get("corwin_schultz_penalty_bps")
    if isinstance(penalty, Mapping):
        values = {key: _safe_float(penalty.get(key)) for key in ("severe", "moderate", "tight")}
        severe, moderate, tight = values["severe"], values["moderate"], values["tight"]
        if severe is not None and moderate is not None and tight is not None and severe > moderate > tight > 0:
            policy["cs_penalty"] = {"severe": severe, "moderate": moderate, "tight": tight}
    return policy


def _corwin_schultz_spread(high: pd.Series, low: pd.Series, *, min_pairs: int) -> float | None:
    """Mean Corwin-Schultz (2012) proportional spread over consecutive-row high/low pairs; None below ``min_pairs`` valid pairs.

    Negative pair estimates are floored at zero (the published convention); a non-positive or inverted high/low pair is skipped.
    A mean of zero (every pair floored: a flat or non-noisy window) is an unidentified estimate, not a zero spread: None.
    There is no overnight adjustment: close-to-open gaps between the two days stay in the high/low ranges (AUD-020.e).
    """

    root2 = 2.0 ** 0.5
    denominator = 3.0 - 2.0 * root2
    estimates: list[float] = []
    highs, lows = high.astype(float).tolist(), low.astype(float).tolist()
    for index in range(len(highs) - 1):
        h0, h1, l0, l1 = highs[index], highs[index + 1], lows[index], lows[index + 1]
        if not all(isfinite(value) and value > 0 for value in (h0, h1, l0, l1)) or h0 < l0 or h1 < l1:
            continue
        beta = log(h0 / l0) ** 2 + log(h1 / l1) ** 2
        gamma = log(max(h0, h1) / min(l0, l1)) ** 2
        alpha = (root2 * beta ** 0.5 - beta ** 0.5) / denominator - (gamma / denominator) ** 0.5
        spread = 2.0 * (exp(alpha) - 1.0) / (1.0 + exp(alpha))
        estimates.append(max(spread, 0.0))
    if len(estimates) < min_pairs:
        return None
    mean = sum(estimates) / len(estimates)
    return mean if mean > 0.0 else None


def _etf_exposure_unavailable(why: str) -> SimpleScoreComponent:
    return SimpleScoreComponent(
        key="etf_exposure",
        label=COMPONENT_LABELS["etf_exposure"],
        score_10=None,
        raw_score=None,
        status="N/A",
        explanation=COMPONENT_EXPLANATIONS["etf_exposure"],
        good_score=GOOD_SCORE_TEXT["etf_exposure"],
        why=why,
        authority="medium",
        score_role="risk_friction",
    )


def _etf_exposure_component(
    info: dict[str, object] | None,
    decision_date: date | None = None,
) -> SimpleScoreComponent:
    if not info:
        return _etf_exposure_unavailable(
            "Yahoo fund holdings are unavailable for this ETF, so exposure is not included in the evidence score and quality is reduced slightly."
        )
    vintage = _noneable_str(info.get("as_of_date"))
    # Quarterly holdings receive a conservative 120-calendar-day validity window.
    freshness = _evidence_age_status(vintage, decision_date, 120)
    if decision_date is not None:
        vintage_date = _parse_date(vintage)
        if vintage_date is None or vintage_date > decision_date:
            return _etf_exposure_unavailable(
                f"ETF holdings vintage ({vintage or 'undated'}) is not known at the decision date "
                f"{decision_date.isoformat()}, so exposure is excluded from the evidence score."
            )
    top_weight = _safe_float(info.get("top_weight_sum"))
    largest = _safe_float(info.get("largest_weight"))
    if top_weight is None or largest is None:
        return _component(
            "etf_exposure",
            None,
            "ETF exposure is unavailable because top-weight concentration evidence is incomplete.",
            authority="medium",
            role="risk_friction",
        )
    count = int(_safe_float(info.get("holding_count")) or 0)
    top10_penalty = min(top_weight / 0.60, 1.0) * 4.0
    largest_penalty = min(largest / 0.15, 1.0) * 3.0
    total_weight = _safe_float(info.get("total_weight_sum"))
    partial_penalty = 1.0 if total_weight is None or total_weight < 0.50 else 0.0
    score = _clamp_score_10(10.0 - top10_penalty - largest_penalty - partial_penalty)
    why = (
        f"Yahoo exposes {count} top-holding rows. Top available holdings sum to {top_weight:.1%}; "
        f"largest holding is {largest:.1%}. Holdings may be partial."
    )
    return replace(
        _component("etf_exposure", _score_10_to_raw(score), why, authority="medium", role="risk_friction"),
        as_of_date=vintage,
        freshness_status=freshness,
    )


def _stock_evidence_lookup(
    config: AppConfig,
    signals: list[SignalResult],
    prices: pd.DataFrame,
    *,
    decision_time: datetime | None = None,
    industries: dict[str, str] | None = None,
) -> tuple[dict[str, StockEvidence], str | None]:
    """Evidence of every normal stock from the canonical fundamentals store (one build per decision day).

    ``industries``, when given, receives the stored industry of each stock (the financials route reads it).
    """

    try:
        newest = latest_signal(signals)
        as_of = _parse_date(newest.signal_date) if newest is not None else None
        records = records_from_config(config)
        if not records:
            return {}, None
        universe = get_universe_evidence(records, prices, live_decision_time(as_of) if decision_time is None else decision_time)
        if industries is not None:
            industries.update({iid: profile.industry for iid, profile in universe.profiles.items()})
        return universe.evidence, None
    except Exception as exc:  # a broken store must not stop scoring: the reason is shown on each component
        return {}, f"stock fundamentals could not be evaluated ({type(exc).__name__}: {str(exc)[:100]})"


def _stock_fundamental_components(
    evidence: StockEvidence | None,
    error: str | None = None,
    *,
    cyclical_projection: object | None = None,
    instrument_id: str | None = None,
    decision_time: object | None = None,
    sector: object | None = None,
    industry: object | None = None,
) -> list[SimpleScoreComponent]:
    """Value, quality and analyst-revision components of one stock; a missing one states why.

    Financials are routed by their stored industry: fee-based ones use the generic set; banks, insurers and other
    lenders (and a financial with no industry) get value and quality ``unavailable`` with reason ``sector_route_missing``
    (analyst revisions are sector-neutral and stay as they are).
    """

    route_reason = financial_route_reason(sector, industry)
    route_missing = route_reason is not None
    cyclical = None if route_missing else _cyclical_stock_components(
        cyclical_projection,
        instrument_id=instrument_id,
        decision_time=decision_time,
        sector=sector,
    )
    # Unavailable adapter diagnostics do not replace the generic evidence or
    # its actionable missing-input explanation and provenance.
    if cyclical is not None and all(row.status == "OK" for row in cyclical):
        revision = (
            _optional_score_component(
                "analyst_revision",
                evidence.components["analyst_revision"].score_10,
                evidence.components["analyst_revision"].why,
                authority="low",
            )
            if evidence is not None
            else _optional_score_component(
                "analyst_revision",
                None,
                error or "analyst revision evidence is unavailable",
                authority="low",
            )
        )
        if evidence is not None:
            revision = replace(
                revision,
                source_id=evidence.components["analyst_revision"].source_id,
                source_authority=None,
                as_of_date=evidence.components["analyst_revision"].as_of,
                freshness_status=evidence.components["analyst_revision"].freshness,
            )
            # The cyclical adapter scores through-cycle margin only; solvency and owner-claim evidence still come
            # from the generic fundamentals, and the 6-input quality detail does not apply (completeness stays partial).
            held = _critical_evidence_ids(evidence)
            cyclical = [
                replace(row, inputs_used=held, input_as_of_dates=_metric_evidence_dates(evidence, _DATED_FUNDAMENTAL_IDS))
                if row.key == "stock_quality" else row for row in cyclical
            ]
        return [*cyclical, revision]

    output = []
    for key, authority in (("stock_value", "medium"), ("stock_quality", "medium"), ("analyst_revision", "low")):
        if route_missing and key in {"stock_value", "stock_quality"}:
            output.append(_sector_route_missing_component(key, route_reason))
            continue
        if evidence is None:
            reason = error or "no fundamentals evidence was built for this instrument (it is not in the stock universe)"
            output.append(_optional_score_component(key, None, f"{COMPONENT_LABELS[key]}: {reason}", authority=authority))
            continue
        part = evidence.components[key]
        base = _optional_score_component(key, part.score_10, part.why, authority=authority)
        inputs = {}
        if key in {"stock_value", "stock_quality"}:
            dated = _metric_evidence_dates(evidence, _DATED_FUNDAMENTAL_IDS)
            used = tuple(
                item for item in _used_input_keys(part)
                if item not in _DATED_FUNDAMENTAL_IDS or item in dict(dated)
            )
            inputs = {
                "inputs_used": (
                    tuple(dict.fromkeys(used + _owner_claim_ids(evidence) + _capital_ids(evidence)))
                    if key == "stock_value" else used
                ),
                "input_as_of_dates": tuple(
                    (name, as_of) for name, as_of in dated
                    if name in used or name in (
                        {"market_cap", "cet1_ratio", "total_capital_ratio"} if key == "stock_value" else _LEVERAGE_METRIC_IDS
                    )
                ),
                "inputs_configured": (
                    tuple(str(getattr(item, "key", "")) for item in (getattr(part, "inputs", ()) or ()))
                    if key == "stock_quality"
                    else ()
                ),
            }
        bands = {}
        if base.score_10 is not None and part.band_low is not None and part.band_high is not None:
            # The publication component score is rounded to one decimal; keep it inside the published band.
            band_low = min(part.band_low, base.score_10)
            band_high = max(part.band_high, base.score_10)
            uncertainty = load_stock_config().get("scoring", {}).get("uncertainty", {})
            bands = {
                "band_low": band_low,
                "band_high": band_high,
                "label_stable": band_is_label_stable(band_low, band_high, label_boundaries_from(uncertainty)),
            }
        output.append(replace(base, source_id=part.source_id, source_authority=None, as_of_date=part.as_of, freshness_status=part.freshness, **inputs, **bands))
    return output


def _sector_route_missing_component(key: str, reason: str) -> SimpleScoreComponent:
    return replace(
        _optional_score_component(key, None, financial_route_why(COMPONENT_LABELS[key], reason), authority="medium"),
        freshness_status="unavailable",
    )


def _headline_weights_for_components(
    policy_key: str,
    asset_type: str,
    components: Iterable[SimpleScoreComponent],
) -> dict[str, float]:
    """Headline weights; the certificate rule lives once in ``canonical_scoring.headline_weights_for_components``."""

    return headline_weights_for_components(policy_key, asset_type, components)


def _owner_claim_ids(evidence: object) -> tuple[str, ...]:
    return tuple(key for key, _ in _metric_evidence_dates(evidence, ("market_cap",)))


def _capital_ids(evidence: object) -> tuple[str, ...]:
    """Bank capital ratios (CET1 / total capital) when the stock evidence reports them as available."""

    return tuple(key for key, _ in _metric_evidence_dates(evidence, ("cet1_ratio", "total_capital_ratio")))


def _used_input_keys(part: object) -> tuple[str, ...]:
    return tuple(str(getattr(item, "key", "")) for item in (getattr(part, "used", ()) or ()))


def _critical_evidence_ids(evidence: object) -> tuple[str, ...]:
    """Solvency/leverage and owner-claim evidence ids the generic fundamentals actually hold."""

    quality = getattr(evidence, "components", {}).get("stock_quality")
    used = tuple(key for key in _used_input_keys(quality) if key not in _DATED_FUNDAMENTAL_IDS)
    leverage = tuple(key for key, _ in _leverage_evidence_dates(evidence))
    return tuple(dict.fromkeys(used + leverage + _owner_claim_ids(evidence) + _capital_ids(evidence)))


_LEVERAGE_METRIC_IDS = ("debt_to_equity", "interest_coverage", "net_debt_to_ebitda")
_DATED_FUNDAMENTAL_IDS = (*_LEVERAGE_METRIC_IDS, "market_cap", "cet1_ratio", "total_capital_ratio")


def _leverage_evidence_dates(evidence: object) -> tuple[tuple[str, str], ...]:
    """Solvency does not need a peer score; its own dated metric must still be fresh."""

    return _metric_evidence_dates(evidence, _LEVERAGE_METRIC_IDS)


def _metric_evidence_dates(evidence: object, keys: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    """Critical fundamentals retain their own vintage; the existing 456-day annual limit applies."""

    metrics = getattr(evidence, "metrics", None)
    if not isinstance(metrics, Mapping):
        return ()
    decision = _parse_date(getattr(evidence, "decision_time", None))
    return tuple(
        (key, str(metric.as_of))
        for key in keys
        if (metric := metrics.get(key)) is not None
        and getattr(metric, "available", False) is True
        and _evidence_age_status(getattr(metric, "as_of", None), decision, 456) == "ok"
    )


def _cyclical_stock_components(
    projection: object | None,
    *,
    instrument_id: str | None,
    decision_time: object | None,
    sector: object | None = None,
) -> list[SimpleScoreComponent] | None:
    sector = _noneable_str(sector)
    if sector is not None and sector.casefold() in {"unknown", "unresolved", "unavailable", "n/a"}:
        sector = None
    family = cyclical_family_from_labels((sector,))
    # A confirmed non-cyclical target retains its generic fundamentals even
    # when a caller supplies a valid projection for a different classification.
    if sector is not None and family is None:
        return None
    if projection is None:
        source_id = f"sector:{family}"
        if family is not None and source_id in CYCLICAL_SCORE_SOURCE_IDS:
            return [
                _cyclical_component(
                    key, None,
                    "Through-cycle evidence and sufficient cycle history are unavailable",
                    source_id, None,
                )
                for key in ("stock_value", "stock_quality")
            ]
        return None
    adapter_id = _simple_projection_member(projection, "adapter_id")
    source_id = adapter_id if adapter_id in CYCLICAL_SCORE_SOURCE_IDS else "unavailable"
    authority = "unavailable"
    try:
        source_payload = _simple_projection_member(projection, "source_payload")
        if not isinstance(source_payload, Mapping):
            raise CyclicalAdapterError("cyclical source payload is unavailable")
        payload = verify_cyclical_projection(
            projection,
            expected_source_digest=cyclical_source_digest(source_payload),
        )
        if payload.get("instrument_id") != instrument_id:
            raise CyclicalAdapterError("cyclical projection instrument does not match the score target")
        projected_time = _simple_projection_member(_simple_projection_member(projection, "lineage"), "decision_time")
        # Full timezone-aware cutoffs are compared. A date-only caller means the
        # start of that day in UTC, so a projection built later that day is rejected.
        if isinstance(decision_time, datetime) or (
            isinstance(decision_time, str) and len(decision_time.strip()) > 10
        ):
            target_cutoff = pd.Timestamp(decision_time)
        else:
            target_day = _parse_date(decision_time)
            if target_day is None:
                raise CyclicalAdapterError("cyclical projection decision cutoff does not match the score time")
            target_cutoff = pd.Timestamp(target_day, tz="UTC")
        projection_cutoff = pd.Timestamp(projected_time)
        if (target_cutoff.tzinfo is None or projection_cutoff.tzinfo is None
                or target_cutoff != projection_cutoff):
            raise CyclicalAdapterError("cyclical projection decision cutoff does not match the score time")
        source_id = str(payload["adapter_id"])
        if source_id not in CYCLICAL_SCORE_SOURCE_IDS:
            raise CyclicalAdapterError("cyclical adapter identity is unsupported")
        if family is None or source_id != f"sector:{family}":
            raise CyclicalAdapterError("cyclical projection family does not match the target sector classification")
        if payload.get("execution_allowed") is not False or payload.get("cycle_history_adequate") is not True:
            raise CyclicalAdapterError("insufficient distinct-cycle history is unavailable")
        rows = payload.get("metrics", ())
        metrics = {
            str(_simple_projection_member(item, "metric")): item
            for item in rows
            if _simple_projection_member(item, "metric") is not None
        } if isinstance(rows, (list, tuple)) else {}
        margin = metrics.get("normalised_margin")
        multiple = metrics.get("cycle_adjusted_ev_to_earnings")
        if _simple_projection_member(margin, "status") != "available":
            raise CyclicalAdapterError("through-cycle normalised margin is unavailable")
        if _simple_projection_member(multiple, "status") != "available":
            reason = _simple_projection_member(multiple, "limitations", ())
            reason_text = ", ".join(str(item) for item in reason) if isinstance(reason, (list, tuple)) else ""
            raise CyclicalAdapterError(reason_text or "cycle-adjusted valuation is unavailable")
        margin_value = _safe_float(_simple_projection_member(margin, "value"))
        multiple_value = _safe_float(_simple_projection_member(multiple, "value"))
        if margin_value is None or margin_value <= 0 or multiple_value is None or multiple_value <= 0:
            raise CyclicalAdapterError("through-cycle valuation inputs are invalid")
        scoring = load_stock_config().get("scoring", {})
        cyclical_scoring = scoring.get("cyclical", {}) if isinstance(scoring, Mapping) else {}
        value_cfg = cyclical_scoring.get("value_ev_earnings_yield", {}) if isinstance(cyclical_scoring, Mapping) else {}
        quality_cfg = cyclical_scoring.get("quality_normalised_margin", {}) if isinstance(cyclical_scoring, Mapping) else {}
        if not isinstance(value_cfg, Mapping) or not isinstance(quality_cfg, Mapping):
            raise CyclicalAdapterError("cyclical score calibration is unavailable")
        value_score = linear_score(1.0 / multiple_value, float(value_cfg["low"]), float(value_cfg["high"]))
        quality_score = linear_score(margin_value, float(quality_cfg["low"]), float(quality_cfg["high"]))
        projected_date = _simple_score_date(projected_time)
        cycle_ids = _simple_projection_member(margin, "normalisation_cycle_ids", ())
        cycle_basis = ", ".join(str(item) for item in cycle_ids) if isinstance(cycle_ids, (list, tuple)) else ""
        value_why = (
            f"Cycle-adjusted EV / normalised operating earnings is {multiple_value:.2f}x; "
            f"basis: {_simple_projection_member(multiple, 'basis')}; cycles: {cycle_basis}."
        )
        quality_why = (
            f"Through-cycle normalised margin is {margin_value:.1%}; "
            f"basis: {_simple_projection_member(margin, 'basis') or 'linked completed cycles'}; cycles: {cycle_basis}."
        )
        return [
            _cyclical_component("stock_value", value_score, value_why, source_id, projected_date),
            _cyclical_component("stock_quality", quality_score, quality_why, source_id, projected_date),
        ]
    except (CyclicalAdapterError, KeyError, TypeError, ValueError, OverflowError) as exc:
        reason = str(exc) or "cyclical projection is unavailable"
        unavailable = [
            _optional_score_component(key, None, f"{COMPONENT_LABELS[key]}: cyclical adapter unavailable ({reason})", authority="medium")
            for key in ("stock_value", "stock_quality")
        ]
        return [
            replace(row, source_id=source_id, source_authority=authority, freshness_status="unavailable")
            for row in unavailable
        ]


def _cyclical_component(key: str, score: float | None, why: str, source_id: str, as_of: str | None) -> SimpleScoreComponent:
    component = _optional_score_component(key, score, why, authority="medium")
    return replace(
        component,
        source_id=source_id,
        source_authority="issuer_document" if component.score_10 is not None else "unavailable",
        as_of_date=as_of,
        freshness_status="ok" if score is not None else "unavailable",
    )


def _simple_projection_member(value: object, key: str, default: object = None) -> object:
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _simple_score_date(value: object) -> str | None:
    text = str(value or "")
    if not text:
        return None
    parsed = _parse_date(text)
    return parsed.isoformat() if parsed is not None else None


def _optional_score_component(key: str, score_10: object, why: str, *, authority: str) -> SimpleScoreComponent:
    score = _safe_float(score_10)
    if score is not None and not 0.0 <= score <= 10.0:
        # An out-of-range candidate value is corrupt input: unavailable, never silently clamped into range.
        score = None
        why = f"{why} (value outside the 0-10 range; treated as unavailable)"
    if score is None:
        return SimpleScoreComponent(
            key=key,
            label=COMPONENT_LABELS[key],
            score_10=None,
            raw_score=None,
            status="N/A",
            explanation=COMPONENT_EXPLANATIONS[key],
            good_score=GOOD_SCORE_TEXT[key],
            why=why,
            authority=authority,
            score_role="evidence",
        )
    raw = _score_10_to_raw(score)
    return SimpleScoreComponent(
        key=key,
        label=COMPONENT_LABELS[key],
        score_10=round(score, 1),
        raw_score=raw,
        status="OK",
        explanation=COMPONENT_EXPLANATIONS[key],
        good_score=GOOD_SCORE_TEXT[key],
        why=why,
        authority=authority,
        score_role="evidence",
    )


def _infer_candidate_asset_type(row: pd.Series) -> str:
    explicit = str(row.get("instrument_type") or "").strip().lower()
    if explicit == "etf":
        return "ETF"
    if explicit == "stock":
        return "Stock"
    if explicit == "certificate":
        return "Certificate"
    if explicit in {"equity_certificate", "equity certificate", "egenkapitalbevis"}:
        return "Equity certificate"
    text = " ".join(str(row.get(column) or "") for column in ("name", "notes", "instrument_id", "yahoo_symbol")).lower()
    return "ETF" if "etf" in text or "ucits" in text else "Stock"


def _evidence_quality_score(
    components: list[SimpleScoreComponent],
    *,
    warnings: list[str],
    asset_type: str,
) -> float | None:
    def usable(component: SimpleScoreComponent) -> bool:
        value = _safe_float(component.score_10)
        raw = _safe_float(component.raw_score)
        return (
            component.score_eligible
            and value is not None and 0.0 <= value <= 10.0
            and raw is not None and -1.0 <= raw <= 1.0
            and str(component.freshness_status).strip().casefold() in {"ok", "fresh"}
            and _parse_date(component.as_of_date) is not None
        )

    quality_components = [component for component in components if component.key == "data_quality"]
    if len(quality_components) != 1 or not usable(quality_components[0]):
        return None
    data_quality = quality_components[0].score_10
    certificate_plain = is_certificate_without_fundamentals(asset_type, components)
    expected = [
        component
        for component in components
        if component.score_role in {"evidence", "risk_friction"}
        and not (certificate_plain and component.key in {"stock_value", "stock_quality", "analyst_revision"})
    ]
    valid = [component for component in expected if usable(component)]
    if not valid or len({component.key for component in expected}) != len(expected):
        return None
    completeness = len(valid) / len(expected)
    warning_penalty = min(2.0, 0.4 * len(warnings))
    missing_penalty = 0.0
    valid_keys = {component.key for component in valid}
    if asset_type == "ETF" and "etf_exposure" not in valid_keys:
        missing_penalty += 1.0
    if _is_stock_like_asset_type(asset_type) and not certificate_plain:
        if "stock_value" not in valid_keys:
            missing_penalty += 0.8
        if "stock_quality" not in valid_keys:
            missing_penalty += 0.8
    # F5: remove optional confirmation without redistributing its weight.
    quality = (0.50 * data_quality) + (0.25 * completeness * 10.0) + 1.0
    return round(_clamp_score_10(quality - warning_penalty - missing_penalty), 1)


def _risk_friction_score(components: list[SimpleScoreComponent], *, warnings: list[str]) -> float | None:
    risk = next((component.score_10 for component in components if component.key == "risk" and component.score_eligible), None)
    liquidity = next(
        (component.score_10 for component in components if component.key == "liquidity_cost" and component.score_eligible),
        None,
    )
    if risk is None or liquidity is None:
        return None
    # FPQ: ETF concentration is a risk term. A scored etf_exposure (low score = concentrated) joins the friction mix; without it
    # the former 0.60/0.40 mix is unchanged (missing holdings are never zero-filled, the data_quality missing penalty still applies).
    exposure = next((c.score_10 for c in components if c.key == "etf_exposure" and c.score_eligible), None)
    values = [(risk, 0.50), (liquidity, 0.30), (exposure, 0.20)] if exposure is not None else [(risk, 0.60), (liquidity, 0.40)]
    weighted = _weighted_score_10(values)
    if weighted is None:
        return None
    if {"deep_current_drawdown", "high_60d_volatility"} & set(warnings):
        weighted -= 1.0
    return round(_clamp_score_10(weighted), 1)


def final_label_from_scores(
    evidence_score: float | None,
    evidence_quality: float | None,
    risk_friction: float | None,
    *,
    warnings: list[str],
    current_holding: bool = False,
) -> tuple[str, str, str]:
    hard_flags = {"missing_price_data", "missing_latest_price", "insufficient_12m_history", "stale_price"}
    if hard_flags & set(warnings):
        return "blocked_data_quality", "manual_review", "Manual Review"
    if any(value is None or not 0.0 <= value <= 10.0
           for value in (_safe_float(evidence_score), _safe_float(evidence_quality), _safe_float(risk_friction))):
        return "manual_review", "manual_review", "Manual Review"
    if evidence_quality < 4.0:
        return "low_quality_manual_review", "manual_review", "Manual Review"
    if evidence_score >= 8.0 and evidence_quality >= 7.0 and risk_friction >= 6.0:
        return "strong_evidence_candidate", "add_candidate", "Strong Evidence Candidate"
    if evidence_score >= 6.5 and evidence_quality >= 6.0 and risk_friction >= 5.0:
        return "positive_evidence_candidate", "add_candidate", "Positive Evidence Candidate"
    if current_holding and evidence_score >= 4.0:
        return "hold_context", "hold", "Hold Context"
    if evidence_score >= 5.0:
        return "watchlist", "no_trade", "Watchlist"
    if evidence_score >= 4.0:
        return "mixed_evidence_review", "no_trade", "Hold Context"
    return "weak_evidence_review", "manual_review", "Weak Evidence Review"


def _model_readiness(components: list[SimpleScoreComponent]) -> dict[str, object]:
    """Use existing component provenance; unverifiable forecasts stay unavailable."""
    models = [component for component in components if component.score_role == "model_confirmation"]
    available = []
    for component in models:
        value = _safe_float(component.score_10)
        raw = _safe_float(component.raw_score)
        if (
            sum(other.key == component.key for other in models) == 1
            and component.key in {"baseline", "timesfm", "toto"}
            and component.source_id == COMPONENT_SOURCE_IDS[component.key]
            and str(component.status).casefold() == "ok"
            and str(component.freshness_status).casefold() == "ok"
            and _parse_date(component.as_of_date) is not None
            and not component.conflict_id
            and value is not None and 0.0 <= value <= 10.0
            and raw is not None and -1.0 <= raw <= 1.0
        ):
            available.append(component.key)
    status = "unavailable" if not available else "available" if len(available) == len(models) else "partial"
    usable_models = [component for component in models if component.key in available]
    reason = _model_authority_label(usable_models)
    if len(available) != len(models) or not models:
        reason += "; missing or unverifiable model evidence remains unavailable."
    return {"status": status, "available_models": available, "reason": reason}


def _model_authority_label(components: list[SimpleScoreComponent]) -> str:
    valid = {component.key for component in components if component.score_role == "model_confirmation" and component.score_10 is not None}
    if {"timesfm", "toto"} <= valid:
        return "Independent AI confirmation available"
    if {"timesfm", "toto"} & valid:
        return "Partial AI forecast evidence"
    if "baseline" in valid:
        return "Model evidence: baseline only"
    return "Model evidence unavailable"


def _model_backtest_validity(
    components: list[SimpleScoreComponent],
    *,
    calibration_score: float | None,
    backtest_score: float | None,
    candidate: bool,
) -> dict[str, object]:
    optional_models = [
        component
        for component in components
        if component.key in {"timesfm", "toto"} and component.score_10 is not None
    ]
    baseline_available = _score_by_key(components, "baseline") is not None
    calibration_required = bool(optional_models)
    if candidate:
        backtest_validity = "not_backtested_candidate"
    elif backtest_score is None:
        backtest_validity = "unverified_backtest"
    elif backtest_score >= 6.0:
        backtest_validity = "usable_low_authority"
    else:
        backtest_validity = "weak_or_low_quality"

    if optional_models and calibration_score is None:
        contamination_risk = "unverified_model_history_overlap"
        authority_reason = "TimesFM/Toto evidence is present but local OOS calibration is pending, so it remains low-authority and cannot override deterministic evidence."
        if backtest_validity == "usable_low_authority":
            backtest_validity = "model_claim_unverified"
    elif optional_models and calibration_score is not None:
        contamination_risk = "reduced_by_local_calibration"
        authority_reason = "Optional model evidence has local calibration evidence, but it remains confirmation only."
    elif baseline_available:
        contamination_risk = "baseline_only_low"
        authority_reason = "Only deterministic baseline model evidence is available; it is low-authority confirmation."
    else:
        contamination_risk = "no_model_evidence"
        authority_reason = "No valid model evidence is available, so final scoring relies on deterministic yfinance evidence."

    return {
        "backtest_validity": backtest_validity,
        "model_contamination_risk": contamination_risk,
        "model_authority_reason": authority_reason,
        "calibration_required": calibration_required,
    }


def _component_score_map(components: list[SimpleScoreComponent]) -> dict[str, float | None]:
    return {component.key: component.score_10 for component in components}


def _shared_score_fields(
    *,
    components: list[SimpleScoreComponent],
    evidence_score: float | None,
    quality_score: float | None,
    risk_friction: float | None,
    decision: str,
    final_label: str,
    final_action: str,
    trust_info: dict[str, object],
    calibration_info: dict[str, object],
    regime: dict[str, object],
    maturity: dict[str, object],
    validity: dict[str, object],
    template_labels: list[str],
) -> dict[str, object]:
    return {
        "final_score_10": evidence_score,
        "decision": decision,
        "components": components,
        "evidence_score_10": evidence_score,
        "evidence_quality_10": quality_score,
        "risk_friction_10": risk_friction,
        "final_label": final_label,
        "final_action": final_action,
        "model_authority_label": _model_authority_label(components),
        "backtest_trust_label": str(trust_info["label"]),
        "backtest_trust_score_10": _safe_float(trust_info.get("score")),
        "model_calibration_label": str(calibration_info["label"]),
        "model_calibration_score_10": _safe_float(calibration_info.get("score")),
        "market_regime_label": str(regime.get("regime_label") or "Regime unavailable"),
        "market_regime_score_10": _safe_float(regime.get("regime_score_10")),
        "strategy_templates": template_labels,
        "strategy_template_label": ", ".join(template_labels),
        "strategy_template_descriptions": template_description(template_labels),
        "evidence_sample_days": maturity["sample_days"],
        "evidence_maturity_state": str(maturity["state"]),
        "evidence_maturity_label": str(maturity["label"]),
        "too_good_to_be_true_warning": str(maturity["too_good_to_be_true_warning"]),
        "evidence_sanity_warnings": list(maturity["warnings"]),
        "evidence_warning_count": int(maturity["warning_count"]),
        "backtest_validity": str(validity["backtest_validity"]),
        "model_contamination_risk": str(validity["model_contamination_risk"]),
        "model_authority_reason": str(validity["model_authority_reason"]),
        "calibration_required": bool(validity["calibration_required"]),
        "forecast_status": _forecast_status_for_components(components),
    }


def _friction_edge_fields(
    evidence_score: float | None,
    components: list[SimpleScoreComponent],
    *,
    volatility: float | None = None,
    costs: dict[str, float] | None = None,
    scenario: str = "base",
    expected_return_distribution: dict[str, object] | None = None,
    order_value_eur: float | None = None,
    cost_estimate: dict[str, object] | None = None,
) -> dict[str, object]:
    # Production callers supply the distribution and order-size estimate.  A
    # missing distribution therefore stays unavailable and never falls back
    # to the ordinal score proxy.  The old branch remains for direct migration
    # callers until their readers move to the v1 distribution fields.
    if expected_return_distribution is not None or order_value_eur is not None or cost_estimate is not None:
        result = estimate_friction_adjusted_return(
            expected_return_distribution,
            order_value_eur=order_value_eur,
            cost_estimate=cost_estimate,
        )
        if not isinstance(result.status, str) or result.status != "available":
            return _unavailable_friction_fields(result.reason)
        gross_bps = None if result.q50_return is None else result.q50_return * 10_000.0
        net_bps = None if result.net_expected_return is None else result.net_expected_return * 10_000.0
        return {
            "gross_expected_edge_bps": gross_bps,
            "estimated_total_cost_bps": result.cost_bps,
            "net_expected_edge_bps": net_bps,
            "edge_to_cost_ratio": result.return_to_cost_ratio,
            "cost_stress_scenario": "base_order_size",
            "friction_status": result.status,
            "friction_reason": result.reason,
            "gross_expected_return": result.q50_return,
            "q10_expected_return": result.q10_return,
            "q50_expected_return": result.q50_return,
            "q90_expected_return": result.q90_return,
            "expected_return_horizon_days": result.horizon_days,
            "net_q10_expected_return": result.net_q10_return,
            "net_expected_return": result.net_expected_return,
            "net_q90_expected_return": result.net_q90_return,
            "expected_return_order_value_eur": result.order_value_eur,
            "expected_return_cost_bps": result.cost_bps,
            "expected_return_cost_eur": result.cost_eur,
            "expected_return_cost_ratio": result.return_to_cost_ratio,
            "expected_return_distribution_version": result.distribution_version,
            "expected_return_source_dataset": result.source_dataset,
        }
    selected_scenario = str(scenario or "base").strip().lower()
    if evidence_score is None:
        return _unavailable_friction_fields("Friction-adjusted edge unavailable because the evidence score is missing.")
    result = estimate_friction_edge(evidence_score, volatility, costs, selected_scenario)
    return {
        "gross_expected_edge_bps": result.gross_bps,
        "estimated_total_cost_bps": result.cost_bps,
        "net_expected_edge_bps": result.net_bps,
        "edge_to_cost_ratio": result.edge_to_cost_ratio,
        "cost_stress_scenario": result.scenario,
        "friction_status": result.status,
        "friction_reason": result.reason,
        "gross_expected_return": None,
        "q10_expected_return": None,
        "q50_expected_return": None,
        "q90_expected_return": None,
        "expected_return_horizon_days": None,
        "net_q10_expected_return": None,
        "net_expected_return": None,
        "net_q90_expected_return": None,
        "expected_return_order_value_eur": None,
        "expected_return_cost_bps": None,
        "expected_return_cost_eur": None,
        "expected_return_cost_ratio": None,
        "expected_return_distribution_version": "migration-legacy-v0",
        "expected_return_source_dataset": "score_to_edge_proxy_legacy",
    }


def _unavailable_friction_fields(reason: str) -> dict[str, object]:
    return {
        "gross_expected_edge_bps": None,
        "estimated_total_cost_bps": None,
        "net_expected_edge_bps": None,
        "edge_to_cost_ratio": None,
        "cost_stress_scenario": "unavailable",
        "friction_status": "unavailable",
        "friction_reason": reason,
        "gross_expected_return": None,
        "q10_expected_return": None,
        "q50_expected_return": None,
        "q90_expected_return": None,
        "expected_return_horizon_days": None,
        "net_q10_expected_return": None,
        "net_expected_return": None,
        "net_q90_expected_return": None,
        "expected_return_order_value_eur": None,
        "expected_return_cost_bps": None,
        "expected_return_cost_eur": None,
        "expected_return_cost_ratio": None,
        "expected_return_distribution_version": "expected-return-distribution.v1",
        "expected_return_source_dataset": "forecast_return_distribution",
    }


def _configured_friction_costs(config: AppConfig, instrument_id: str) -> dict[str, float] | None:
    try:
        base = estimate_execution_cost(config, instrument_id, 0.0).total_cost_bps
    except Exception:
        return None
    return {"low": base * 0.75, "base": base, "high": base * 1.5}


def _positive_order_value(value: object) -> float | None:
    parsed = _safe_float(value)
    return abs(parsed) if parsed is not None and parsed != 0.0 else None


def _order_size_cost_estimate(config: AppConfig, instrument_id: str, value: object) -> dict[str, object] | None:
    order_value = _positive_order_value(value)
    if order_value is None:
        return None
    try:
        return estimate_execution_cost(config, instrument_id, order_value).as_dict()
    except Exception:
        return None


def _calibration_info(lookup: dict[str, dict[str, object]], instrument_id: str) -> dict[str, object]:
    info = lookup.get(str(instrument_id))
    if not info:
        return {
            "score": None,
            "label": "Calibration pending: no matured local forecast rows",
        }
    return info


def _portfolio_fit_info(lookup: dict[str, dict[str, object]], instrument_id: str) -> dict[str, object]:
    info = lookup.get(str(instrument_id))
    if not info:
        return {
            "score": None,
            "label": "Portfolio fit pending: not enough yfinance overlap with the benchmark.",
        }
    return info


def _sector_theme_warning(identity: object | None) -> str:
    if identity is None:
        return "Sector/theme concentration not evaluated: instrument is missing from configured universe metadata."
    role = str(getattr(identity, "role", "") or "").lower()
    sector = str(getattr(identity, "sector", "") or "").strip()
    theme = str(getattr(identity, "theme", "") or "").strip()
    if role in {"sector", "theme"} or sector or theme:
        labels = []
        if sector:
            labels.append(f"sector {sector}")
        if theme:
            labels.append(f"theme {theme}")
        descriptor = ", ".join(labels) if labels else f"role {role}"
        return f"Sector/theme warning: {descriptor}. Benchmark attribution may reflect concentrated exposure or regime effects."
    return "No specific sector/theme tag in configured metadata; benchmark attribution is still descriptive, not causal."


def _benchmark_attribution_info(lookup: dict[str, dict[str, object]], instrument_id: str) -> dict[str, object]:
    info = lookup.get(str(instrument_id))
    if not info:
        return {
            "benchmark_id": None,
            "period_days": None,
            "label": "Benchmark attribution pending: not enough clean yfinance price overlap.",
            "instrument_return": None,
            "benchmark_return": None,
            "beta_to_benchmark": None,
            "correlation_to_benchmark": None,
            "alpha_proxy": None,
            "alpha_t_stat": None,
            "sector_return": None,
            "sector_relative_return": None,
            "sector_beta": None,
            "sector_correlation": None,
            "sector_alpha_proxy": None,
            "sector_attribution_status": "N/A",
            "theme_return": None,
            "theme_relative_return": None,
            "theme_beta": None,
            "theme_correlation": None,
            "theme_alpha_proxy": None,
            "theme_attribution_status": "N/A",
            "theme_sample_size": None,
            "sample_size": None,
            "as_of": None,
            "source_dataset": "adjusted_price_returns",
        }
    return info


def _cash_comparison_info(
    lookup: Mapping[str, Mapping[str, object]],
    instrument_id: str,
    *,
    expected_currency: str,
) -> dict[str, object]:
    validated = validate_cash_comparison_result(
        lookup.get(str(instrument_id)),
        expected_currency=expected_currency,
        expected_instrument_id=instrument_id,
    )
    value = validated.as_dict()
    return {
        "cash_instrument_return": value.get("instrument_return"),
        "cash_return": value.get("cash_return"),
        "excess_over_cash": value.get("excess_over_cash"),
        "cash_instrument_id": value.get("instrument_id"),
        "cash_currency": value.get("currency"),
        "cash_unit": value.get("unit"),
        "cash_dataset_kind": value.get("dataset_kind"),
        "cash_start_date": value.get("start_date"),
        "cash_end_date": value.get("end_date"),
        "cash_horizon_years": value.get("horizon_years"),
        "cash_rate": value.get("rate"),
        "cash_vintage": value.get("vintage"),
        "cash_comparison_status": value["status"],
        "cash_comparison_reason": value.get("reason"),
        "cash_source_id": value.get("source_id"),
        "cash_source_authority": value.get("source_authority"),
        "cash_source_checksum": value.get("source_checksum"),
        "cash_source_terms": value.get("source_terms"),
        "cash_methodology": value.get("methodology"),
        "cash_mapping_methodology": value.get("mapping_methodology"),
        "cash_day_count": value.get("day_count"),
        "cash_compounding": value.get("compounding"),
        "cash_reinvestment": value.get("reinvestment"),
        "cash_effective_at": value.get("effective_at"),
        "cash_published_at": value.get("published_at"),
        "cash_available_at": value.get("available_at"),
        "cash_curve_id": value.get("curve_id"),
        "cash_curve_version": value.get("curve_version"),
        "cash_curve_revision": value.get("curve_revision"),
        "cash_curve_type": value.get("curve_type"),
        "cash_extrapolation_allowed": value.get("extrapolation_allowed"),
        "cash_fallback": value.get("fallback"),
        "cash_fallback_from": value.get("fallback_from"),
        "cash_interpolation": value.get("interpolation"),
        "cash_freshness": value.get("freshness"),
        "cash_freshness_status": value.get("freshness_status"),
        "cash_decision_time": value.get("decision_time"),
        "cash_knowledge_cutoff": value.get("knowledge_cutoff"),
        "inflation_context": value.get("inflation_context"),
    }


def _build_local_cash_comparison_lookup(
    config: AppConfig,
    prices: pd.DataFrame,
    *,
    as_of: object | None = None,
    canonical_cash_request: Mapping[str, object] | None = None,
) -> dict[str, Mapping[str, object]]:
    mappings = load_risk_free_proxy_mappings()
    if not mappings:
        return {
            instrument_id: {
                "status": "unavailable",
                "reason": "No valid local risk-free proxy mapping is configured.",
                "execution_allowed": False,
            }
            for instrument_id in config.universe.enabled_ids
        }
    if prices.empty or not {
        "etf_id",
        "date",
        "adjusted_close",
    }.issubset(prices.columns):
        return {}
    warehouse = MacroWarehouse()
    output: dict[str, Mapping[str, object]] = {}
    frame = prices.loc[:, ["etf_id", "date", "adjusted_close"]].copy()
    canonical_start = canonical_cash_request.get("start_date") if canonical_cash_request is not None else None
    canonical_end = canonical_cash_request.get("end_date") if canonical_cash_request is not None else None
    canonical_decision = canonical_cash_request.get("decision_time") if canonical_cash_request is not None else None
    canonical_cash_id = canonical_cash_request.get("cash_id") if canonical_cash_request is not None else None
    try:
        observation = (
            pd.Timestamp.now(tz="UTC")
            if as_of is None
            else pd.Timestamp(as_of, tz="UTC")
            if isinstance(as_of, date) and not isinstance(as_of, datetime)
            else pd.Timestamp(as_of)
        )
        decision = (
            pd.Timestamp(canonical_decision)
            if canonical_decision is not None
            else observation
        )
    except (TypeError, ValueError, OverflowError):
        return {}
    if (
        pd.isna(observation)
        or observation.tzinfo is None
        or pd.isna(decision)
        or decision.tzinfo is None
    ):
        return {}
    observation = observation.tz_convert("UTC")
    decision = decision.tz_convert("UTC")
    if canonical_decision is not None and decision > observation:
        return {}
    canonical_start_date: date | None = None
    canonical_end_date: date | None = None
    if canonical_start is not None or canonical_end is not None:
        if not isinstance(canonical_start, str) or not isinstance(canonical_end, str):
            return {}
        try:
            canonical_start_date = date.fromisoformat(canonical_start)
            canonical_end_date = date.fromisoformat(canonical_end)
        except ValueError:
            return {}
        if (
            canonical_start != canonical_start_date.isoformat()
            or canonical_end != canonical_end_date.isoformat()
            or canonical_start_date >= canonical_end_date
        ):
            return {}
    identities = config.universe.by_id()
    for instrument_id in config.universe.enabled_ids:
        identity = identities.get(instrument_id)
        raw_rows = frame.loc[frame["etf_id"].astype(str) == instrument_id]
        if raw_rows.empty:
            continue
        try:
            rows = validated_adjusted_price_frame(
                raw_rows.loc[:, ["date", "adjusted_close"]]
            ).rename(columns={"value": "adjusted_close"})
        except (TypeError, ValueError) as exc:
            output[instrument_id] = {
                "status": "unavailable",
                "reason": f"adjusted price evidence is malformed: {exc}",
                "execution_allowed": False,
            }
            continue
        rows["date"] = pd.to_datetime(rows["date"], utc=True)
        rows = rows.sort_values("date")
        rows = rows.loc[
            rows["date"].dt.normalize() + pd.Timedelta(days=1) <= decision
        ]
        if identity is None or len(rows) < 2:
            continue
        if canonical_start_date is not None and canonical_end_date is not None:
            comparison_rows = rows.loc[
                rows["date"].dt.date.between(
                    canonical_start_date,
                    canonical_end_date,
                )
            ]
        else:
            comparison_rows = rows.tail(_CASH_COMPARISON_RETURN_WINDOW + 1)
        if len(comparison_rows) < 2:
            output[instrument_id] = {
                "status": "unavailable",
                "reason": "Canonical cash comparison price endpoints are unavailable.",
                "instrument_id": instrument_id,
                "execution_allowed": False,
            }
            continue
        start_date = str(canonical_start or comparison_rows.iloc[0]["date"].date().isoformat())
        end_date = str(canonical_end or comparison_rows.iloc[-1]["date"].date().isoformat())
        adjusted_prices = comparison_rows.loc[:, ["date", "adjusted_close"]]
        result = warehouse.cash_comparison(
            root=CASH_MACRO_ROOT,
            mappings=mappings,
            instrument_id=instrument_id,
            currency=identity.currency,
            start_date=start_date,
            end_date=end_date,
            decision_time=str(canonical_decision or adjusted_endpoint_available_at(end_date)),
            adjusted_prices=adjusted_prices,
        )
        if canonical_cash_request is not None and (
            result.get("status") != "available"
            or result.get("curve_id") != canonical_cash_id
            or result.get("start_date") != canonical_start
            or result.get("end_date") != canonical_end
            or result.get("decision_time") != canonical_decision
            or result.get("currency") != canonical_cash_request.get("currency")
        ):
            result = {
                "status": "unavailable",
                "reason": "Local cash evidence does not match the canonical cash identity and window.",
                "instrument_id": instrument_id,
                "execution_allowed": False,
            }
        output[instrument_id] = result
    return output


def _canonical_cash_request(
    benchmark_reference: Mapping[str, object] | None,
    reference_identity: Mapping[str, object] | None,
    *,
    benchmark_registry: CanonicalBenchmarkRegistry | None = None,
) -> dict[str, object] | None:
    if not isinstance(benchmark_reference, Mapping) or not isinstance(reference_identity, Mapping):
        return None
    cash = benchmark_reference.get("cash")
    projection_records = benchmark_reference.get("selected_records")
    identity_records = reference_identity.get("selected_records")
    analysis = reference_identity.get("analysis")
    if not all(isinstance(value, Mapping) for value in (cash, projection_records, identity_records, analysis)):
        return None
    if not isinstance(benchmark_registry, CanonicalBenchmarkRegistry):
        return None
    benchmark_data_id = benchmark_reference.get("benchmark_data_id")
    reference_status = benchmark_reference.get("status")
    cash_scoped_reference = dict(benchmark_reference)
    if reference_status == "unavailable":
        blockers = benchmark_reference.get("blockers")
        if (
            not isinstance(blockers, list)
            or not blockers
            or any(
                not isinstance(blocker, str)
                or not blocker.startswith("reference:unavailable:")
                or not blocker.removeprefix("reference:unavailable:").strip()
                or blocker.removeprefix("reference:unavailable:")
                != blocker.removeprefix("reference:unavailable:").strip()
                for blocker in blockers
            )
        ):
            return None
        cash_scoped_reference["status"] = "available"
    elif reference_status != "available":
        return None
    if (
        not isinstance(benchmark_data_id, str)
        or validate_benchmark_reference(
            cash_scoped_reference,
            benchmark_data_id,
            registry=benchmark_registry,
        ) is None
        or benchmark_reference.get("analysis") != analysis
    ):
        return None
    try:
        registry_hash = benchmark_registry.as_payload()["registry_hash"]
    except (BenchmarkReferenceError, KeyError, RecursionError, TypeError, ValueError):
        return None
    if (
        benchmark_reference.get("registry_hash") != registry_hash
        or reference_identity.get("registry_hash") != registry_hash
    ):
        return None
    cash_id = cash.get("id")
    cash_hash = cash.get("content_hash")
    if (
        cash.get("status") != "available"
        or not isinstance(cash_id, str)
        or not cash_id.strip()
        or not isinstance(cash_hash, str)
        or not cash_hash
        or projection_records.get("cash") != cash_hash
        or identity_records.get("cash") != cash_hash
    ):
        return None
    matches = [
        item
        for item in benchmark_registry.cash_proxies
        if item.proxy_id == cash.get("id")
        and item.version == cash.get("version")
        and item.digest() == cash_hash
        and item.status == "available"
    ]
    if len(matches) != 1:
        return None
    cash_record = matches[0]
    required = ("currency", "start_date", "end_date", "decision_time")
    if not all(isinstance(analysis.get(key), str) and analysis.get(key) for key in required):
        return None
    start_raw = str(analysis["start_date"])
    end_raw = str(analysis["end_date"])
    decision_raw = str(analysis["decision_time"])
    try:
        start = date.fromisoformat(start_raw)
        end = date.fromisoformat(end_raw)
        decision = pd.Timestamp(decision_raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if (
        start_raw != start.isoformat()
        or end_raw != end.isoformat()
        or start >= end
        or pd.isna(decision)
        or decision.tzinfo is None
        or analysis.get("currency") != cash_record.currency
    ):
        return None
    decision = decision.tz_convert("UTC")
    if decision < pd.Timestamp(adjusted_endpoint_available_at(end)):
        return None
    return {
        "cash_id": cash_record.proxy_id,
        "currency": cash_record.currency,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "decision_time": decision.isoformat(),
    }


def _unavailable_cash_lookup(config: AppConfig, reason: str) -> dict[str, Mapping[str, object]]:
    return {
        instrument_id: {
            "status": "unavailable",
            "reason": reason,
            "instrument_id": instrument_id,
            "execution_allowed": False,
        }
        for instrument_id in config.universe.enabled_ids
    }


def _crowding_info(lookup: dict[str, object], instrument_id: str) -> dict[str, object]:
    row = lookup.get(str(instrument_id))
    if row is None:
        return {
            "cluster_id": None,
            "cluster_label": "Correlation clustering unavailable",
            "crowding_warning": "correlation_clustering_unavailable",
            "average_peer_correlation": None,
            "sample_size": None,
            "pair_sample_size": None,
            "cluster_weight": None,
            "cluster_risk_contribution": None,
            "ranking_coverage": None,
            "top_ranked_concentration": None,
            "top_ranked_theme_concentration": None,
            "top_ranked_theme_warning": "no_theme_concentration_warning",
            "as_of": None,
            "source_dataset": "adjusted_price_returns",
        }
    return {
        "cluster_id": getattr(row, "cluster_id", None),
        "cluster_label": getattr(row, "cluster_label", "Correlation cluster"),
        "crowding_warning": getattr(row, "crowding_warning", "no_cluster_warning"),
        "average_peer_correlation": getattr(row, "average_peer_correlation", None),
        "sample_size": getattr(row, "sample_size", None),
        "pair_sample_size": getattr(row, "pair_sample_size", None),
        "cluster_weight": getattr(row, "cluster_weight", None),
        "cluster_risk_contribution": getattr(row, "cluster_risk_contribution", None),
        "ranking_coverage": getattr(row, "ranking_coverage", None),
        "top_ranked_concentration": getattr(row, "top_ranked_concentration", None),
        "top_ranked_theme_concentration": getattr(row, "top_ranked_theme_concentration", None),
        "top_ranked_theme_warning": getattr(row, "top_ranked_theme_warning", "no_theme_concentration_warning"),
        "as_of": getattr(row, "as_of", None),
        "source_dataset": getattr(row, "source_dataset", "adjusted_price_returns"),
    }


def _cache_revision_matches(path: Path, universe_revision: str) -> bool:
    metadata_path = Path(f"{path}.meta.json")
    if not metadata_path.exists():
        return False
    try:
        payload = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return False
    return isinstance(payload, dict) and str(payload.get("universe_revision") or "") == universe_revision


def _backtest_trust_lookup(
    directory: Path = BACKTESTS_DIR,
    *,
    universe_revision: str | None = None,
) -> dict[str, dict[str, object]]:
    if universe_revision is None:
        universe_revision = load_universe().revision
    results_path = directory / "backtest_results.csv"
    signal_path = directory / "signal_log.csv"
    if not results_path.exists():
        return {}
    if not _cache_revision_matches(results_path, universe_revision):
        return {}
    try:
        results = pd.read_csv(results_path)
    except Exception:
        return {}
    if results.empty or "strategy_name" not in results:
        return {}
    signal_row = results[results["strategy_name"].astype(str) == "signal_strategy"]
    if signal_row.empty:
        return {}
    row = signal_row.iloc[-1]
    quality = str(row.get("backtest_quality") or "low")
    wf_periods = int(_safe_float(row.get("n_walk_forward_periods")) or 0)
    pbo = _safe_float(row.get("pbo_probability_backtest_overfitting"))
    # T-E03b (IT-052): a results file written before the rename has the old column (the same quantity)
    sensitivity = str(row.get("subperiod_cost_stability_status") or row.get("parameter_sensitivity_status") or "unknown")
    base_score = _backtest_quality_score(quality, wf_periods, pbo, sensitivity)
    signal_counts: dict[str, int] = {}
    if signal_path.exists() and _cache_revision_matches(signal_path, universe_revision):
        try:
            signal_log = pd.read_csv(signal_path)
            if "etf_id" in signal_log:
                signal_counts = {str(key): int(value) for key, value in signal_log["etf_id"].astype(str).value_counts().items()}
        except Exception:
            signal_counts = {}
    output: dict[str, dict[str, object]] = {"__strategy__": {"score": base_score, "quality": quality, "wf": wf_periods, "pbo": pbo, "sensitivity": sensitivity}}
    for instrument_id, count in signal_counts.items():
        coverage_bonus = min(count / max(wf_periods, 1), 1.0) if wf_periods else 0.0
        score = _clamp_score_10(base_score - 1.0 + coverage_bonus)
        output[instrument_id] = {
            "score": round(score, 1),
            "label": _backtest_label(score, quality, wf_periods, pbo, sensitivity, count),
        }
    return output


def _backtest_trust_info(lookup: dict[str, dict[str, object]], instrument_id: str, *, candidate: bool) -> dict[str, object]:
    if candidate:
        return {"score": None, "label": "Candidate not backtested: no local walk-forward history for this ad-hoc row."}
    info = lookup.get(str(instrument_id))
    if info:
        return info
    strategy = lookup.get("__strategy__")
    if not strategy:
        return {"score": None, "label": "Backtest trust pending: run the backtest to evaluate this method."}
    score = _safe_float(strategy.get("score"))
    if score is None:
        return {"score": None, "label": "Backtest trust unavailable: no finite strategy score."}
    score = round(_clamp_score_10(score - 1.0), 1)
    label = _backtest_label(
        score or 0.0,
        str(strategy.get("quality") or "low"),
        int(_safe_float(strategy.get("wf")) or 0),
        _safe_float(strategy.get("pbo")),
        str(strategy.get("sensitivity") or "unknown"),
        0,
    )
    return {"score": score, "label": label}


def _backtest_quality_score(quality: str, wf_periods: int, pbo: float | None, sensitivity: str) -> float:
    score = 4.0
    if quality == "medium":
        score += 2.0
    if wf_periods >= 20:
        score += 1.0
    elif wf_periods >= 5:
        score += 0.5
    if pbo is not None:
        if pbo <= 0.33:
            score += 1.0
        elif pbo > 0.66:
            score -= 1.0
    if sensitivity == "stable":
        score += 1.0
    elif sensitivity == "fragile":
        score -= 1.0
    return round(_clamp_score_10(score), 1)


def _backtest_label(score: float, quality: str, wf_periods: int, pbo: float | None, sensitivity: str, signal_count: int) -> str:
    level = "Medium trust" if score >= 6.0 else "Low trust"
    pbo_text = "n/a" if pbo is None else f"{pbo:.2f}"
    return (
        f"{level}: {quality} backtest, {wf_periods} walk-forward periods, "
        f"PBO {pbo_text}, sensitivity {sensitivity}, instrument signals {signal_count}."
    )


def _candidate_momentum_raw(row: pd.Series) -> float | None:
    weighted = _weighted_values(
        [
            (_safe_float(row.get("return_3m")), 0.40),
            (_safe_float(row.get("return_6m")), 0.35),
            (_safe_float(row.get("return_12m")), 0.25),
        ]
    )
    return None if weighted is None else _clamp(tanh(weighted / 0.20))


def _candidate_trend_raw(row: pd.Series) -> float | None:
    parts: list[tuple[float, float]] = []
    for column, weight in (("sma50_signal", 0.40), ("sma200_signal", 0.60)):
        value = _bool_like(row.get(column))
        if value is not None:
            parts.append((1.0 if value else -1.0, weight))
    return _weighted_values(parts)


def _candidate_risk_raw(row: pd.Series, volatility_reference: float | None) -> float | None:
    # Centred, volatility-only (B-08): a candidate at the peer-median volatility scores raw 0 (= 5/10) and drawdown is
    # not a second term (it tracks volatility, rho ~ -0.79 in the #927 audit). No peer reference -> unavailable.
    vol = _safe_float(row.get("volatility_60d_ann"))
    if vol is None or vol <= 0 or volatility_reference is None or volatility_reference <= 0:
        return None
    return _clamp((volatility_reference - vol) / volatility_reference)


def _candidate_relative_strength_raw(row: pd.Series, reference: tuple[str, float] | None) -> float | None:
    if reference is None:
        return None
    column, median = reference
    value = _safe_float(row.get(column))
    if value is None:
        return None
    return _clamp(tanh((value - median) / 0.15))


def _candidate_momentum_why(row: pd.Series) -> str:
    return (
        f"Medium-term yfinance returns: 3m {_fmt_pct(row.get('return_3m'))}, "
        f"6m {_fmt_pct(row.get('return_6m'))}, 12m {_fmt_pct(row.get('return_12m'))}."
    )


def _candidate_trend_why(row: pd.Series) -> str:
    return f"SMA50 is {_fmt_bool(row.get('sma50_signal'))}; SMA200 is {_fmt_bool(row.get('sma200_signal'))}."


def _candidate_risk_why(row: pd.Series) -> str:
    vol = _safe_float(row.get("volatility_60d_ann"))
    if vol is None or vol <= 0:
        return "Unavailable: 60-day annualised volatility must be positive and finite."
    return f"Current drawdown {_fmt_pct(row.get('current_drawdown'))}; 60-day annualised volatility {_fmt_pct(row.get('volatility_60d_ann'))}."


def _candidate_relative_strength_why(row: pd.Series, reference: tuple[str, float] | None) -> str:
    if reference is None:
        return "No candidate peer return reference is available."
    column, median = reference
    if _safe_float(row.get(column)) is None:
        return f"Candidate {column} is unavailable; the peer reference uses that same horizon."
    return f"Compares this candidate's {column} with the candidate-list median of {_fmt_pct(median)}."


def _candidate_value_why(row: pd.Series) -> str:
    if _safe_float(row.get("value_score_10")) is None:
        return "No usable yfinance valuation fields are present in the latest candidate report, so stock value is excluded."
    return (
        f"Value score uses available yfinance valuation fields. "
        f"Earnings yield {_fmt_pct(row.get('earnings_yield'))}; FCF yield {_fmt_pct(row.get('fcf_yield'))}."
    )


def _candidate_quality_why(row: pd.Series) -> str:
    if _safe_float(row.get("quality_score_10")) is None:
        return "No usable yfinance profitability/leverage fields are present in the latest candidate report, so stock quality is excluded."
    return (
        f"Quality score uses available yfinance profitability and safety fields. "
        f"ROE {_fmt_pct(row.get('roe'))}; operating margin {_fmt_pct(row.get('operating_margin'))}; debt/equity {_fmt_number(row.get('debt_to_equity'))}."
    )


def _candidate_revision_why(row: pd.Series) -> str:
    return "No usable yfinance analyst revision data is present in the latest candidate report, so this low-authority component is excluded."


def _latest_price_lookup(prices: pd.DataFrame) -> dict[str, dict[str, object]]:
    if prices.empty or not {"etf_id", "date"}.issubset(prices.columns):
        return {}
    price_column = "adjusted_close" if "adjusted_close" in prices else "close"
    frame = prices[[name for name in ("etf_id", "date", price_column) if name in prices.columns]].copy()  # the columns read below
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    rows = (
        frame.dropna(subset=["date"])
        .sort_values(["etf_id", "date"])
        .groupby("etf_id", sort=False)
        .tail(1)
    )
    return {
        str(row["etf_id"]): {
            "date": row["date"].date().isoformat(),
            "price": _safe_float(row.get(price_column)),
        }
        for _, row in rows.iterrows()
    }


def _price_quality_lookup(prices: pd.DataFrame) -> dict[str, dict[str, object]]:
    if prices.empty or not {"etf_id", "date"}.issubset(prices.columns):
        return {}
    frame = prices[[name for name in ("etf_id", "date", "adjusted_close", "is_adjusted") if name in prices.columns]].copy()  # the columns read below
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    if "adjusted_close" not in frame:
        frame["adjusted_close"] = pd.NA
    if "is_adjusted" not in frame:
        frame["is_adjusted"] = pd.NA
    output: dict[str, dict[str, object]] = {}
    for etf_id, group in frame.groupby("etf_id", sort=False):
        output[str(etf_id)] = {
            "date": group["date"].max().date().isoformat() if group["date"].notna().any() else "",
            "rows": int(group["adjusted_close"].notna().sum()),
            "missing_adjusted_close": int(group["adjusted_close"].isna().sum()),
            "non_adjusted_count": int(group["is_adjusted"].map(lambda value: _bool_like(value) is not True).sum()),
        }
    return output


# Stored OHLCV is already in major units (the provider scales pence once), so a minor-unit label
# only names the major currency and must never trigger a second /100.
_MINOR_UNIT_MAJOR_CURRENCY = MINOR_UNIT_MAJOR_CURRENCY
_LIQUIDITY_END_OF_DAY = pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)


def _liquidity_major_currency(value: object) -> str | None:
    text = _noneable_str(value)
    if text is None:
        return None
    text = _MINOR_UNIT_MAJOR_CURRENCY.get(text, text).upper()
    return text if re.fullmatch(r"[A-Z]{3}", text) else None


def _price_liquidity_lookup(
    prices: pd.DataFrame,
    *,
    currency_by_id: Mapping[str, str] | None = None,
    fx_rates: pd.DataFrame | None = None,
) -> dict[str, dict[str, object]]:
    """Average 20-day traded value in EUR plus a spread proxy, per instrument.

    Each row's close x volume is in the instrument's quote currency and is converted to EUR with
    the dated FX rate quoted on or before that row's UTC date (and ingested before that row's
    UTC day ends) *before* averaging. Missing, stale, conflicting or unverifiable FX makes the
    instrument's turnover unavailable (``fx_unavailable_reason``); 1:1 is never assumed.
    """

    if prices.empty or not {"etf_id", "date", "close", "volume"}.issubset(prices.columns):
        return {}
    frame = prices[[name for name in ("etf_id", "date", "close", "high", "low", "volume", "currency") if name in prices.columns]].copy()  # the columns read below
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    for column in ("close", "high", "low", "volume"):
        if column not in frame:
            frame[column] = pd.NA
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    currency_by_id = currency_by_id or {}
    fx_state: dict[str, object] = {"frame": fx_rates, "snapshots": {}}
    output: dict[str, dict[str, object]] = {}
    for etf_id, group in frame.sort_values("date").groupby("etf_id", sort=False):
        tail = group.tail(20).reset_index(drop=True)
        if (tail["volume"] < 0).any() or (tail["volume"].abs() == float("inf")).any():
            output[str(etf_id)] = {
                "avg_turnover_20": None,
                "spread_proxy_20": None,
                "fx_note": None,
                "fx_unavailable_reason": f"Liquidity is unavailable: {etf_id} has negative or non-finite volume in the turnover window.",
            }
            continue
        turnover = (tail["close"] * tail["volume"]).replace([float("inf"), float("-inf")], pd.NA).dropna()
        spread = ((tail["high"] - tail["low"]) / tail["close"]).replace([float("inf"), float("-inf")], pd.NA).dropna()
        avg_turnover: float | None = None
        fx_note: str | None = None
        unavailable: str | None = None
        if not turnover.empty:
            avg_turnover, fx_note, unavailable = _turnover_eur_average(
                str(etf_id), tail, turnover, currency_by_id.get(str(etf_id)), fx_state
            )
        output[str(etf_id)] = {
            "avg_turnover_20": avg_turnover,
            "spread_proxy_20": float(spread.mean()) if not spread.empty else None,
            "corwin_schultz_20": _corwin_schultz_spread(
                tail["high"], tail["low"], min_pairs=int(_liquidity_policy()["cs_min_pairs"])
            ),
            "fx_note": fx_note,
            "fx_unavailable_reason": unavailable,
        }
    return output


def _turnover_eur_average(
    etf_id: str,
    tail: pd.DataFrame,
    turnover: pd.Series,
    configured_currency: str | None,
    fx_state: dict[str, object],
) -> tuple[float | None, str | None, str | None]:
    currency = _liquidity_major_currency(configured_currency)
    if "currency" in tail.columns:
        resolved_currencies = [
            _liquidity_major_currency(value) for value in tail.loc[turnover.index, "currency"]
        ]
        if currency is None and any(resolved is None for resolved in resolved_currencies):
            return None, None, (
                f"Liquidity is unavailable: included turnover rows for {etf_id} have an unknown quote currency "
                "and no authoritative configured currency, so turnover cannot be converted to EUR."
            )
        row_currencies = {resolved for resolved in resolved_currencies if resolved is not None}
        if len(row_currencies) > 1 or (currency is not None and row_currencies and row_currencies != {currency}):
            return None, None, (
                f"Liquidity is unavailable: price rows for {etf_id} carry a quote currency "
                f"({', '.join(sorted(row_currencies))}) that conflicts with the configured {currency or 'unknown'}; "
                "turnover cannot be converted to EUR."
            )
        if currency is None and len(row_currencies) == 1:
            currency = next(iter(row_currencies))
    if currency is None:
        return None, None, f"Liquidity is unavailable: the quote currency of {etf_id} is unknown, so turnover cannot be converted to EUR."
    if currency == "EUR":
        return float(turnover.mean()), None, None

    converted: list[float] = []
    fx_dates: list[date] = []
    for index, value in turnover.items():
        if value == 0:
            converted.append(0.0)
            continue
        row_time = pd.Timestamp(tail.at[index, "date"])
        row_time = row_time.tz_localize("UTC") if row_time.tzinfo is None else row_time.tz_convert("UTC")
        row_day = row_time.date()
        known_at = (row_time.normalize() + _LIQUIDITY_END_OF_DAY).to_pydatetime()
        snapshot = _liquidity_fx_snapshot(fx_state, row_day, known_at)
        cross = fx_cross_rate(snapshot, currency, "EUR") if snapshot.available else None
        if cross is None or not cross.rate > 0:
            detail = snapshot.reason or f"no unambiguous dated {currency}/EUR rate"
            return None, None, (
                f"Liquidity is unavailable: {currency} turnover cannot be converted to EUR for {row_day.isoformat()} "
                f"({detail}); 1:1 is never assumed."
            )
        converted.append(float(value) * cross.rate)
        if cross.as_of_date is not None:
            fx_dates.append(cross.as_of_date)
    if fx_dates:
        first, last = min(fx_dates), max(fx_dates)
        span = first.isoformat() if first == last else f"{first.isoformat()} to {last.isoformat()}"
    else:
        span = "not needed: no non-zero turnover rows"
    note = f"Daily {currency} turnover was converted to EUR with the dated {currency}/EUR FX rate known for each day (FX date {span}) before averaging."
    return sum(converted) / len(converted), note, None


def _liquidity_fx_snapshot(fx_state: dict[str, object], row_day: date, known_at: datetime) -> FxRateSnapshot:
    snapshots = fx_state["snapshots"]
    if not isinstance(snapshots, dict):
        raise TypeError("liquidity FX snapshot cache must be a dict")
    cache_key = (row_day, known_at)
    if cache_key not in snapshots:
        frame = fx_state["frame"]
        if frame is None:
            try:
                frame = load_fx_rates()
            except Exception:
                frame = pd.DataFrame()
            fx_state["frame"] = frame
        if not isinstance(frame, pd.DataFrame):
            frame = pd.DataFrame()
        snapshots[cache_key] = fx_rate_snapshot(frame, decision_time=row_day, known_at=known_at)  # run memo in a backfill
    return snapshots[cache_key]


def _etf_exposure_lookup(
    decision_date: date | datetime | None = None, holdings: pd.DataFrame | None = None,
) -> dict[str, dict[str, object]]:
    if holdings is None:
        if decision_date is not None:
            return {}  # Historical callers must supply their PIT source explicitly.
        try:
            holdings = load_reference_dataset("etf_holdings")
        except Exception:
            return {}
    if holdings.empty or not {"etf_id", "weight"}.issubset(holdings.columns):
        return {}
    frame = holdings.copy()
    if decision_date is not None:
        if not {"as_of_date", "known_at"}.issubset(frame.columns):
            return {}
        # A date-only cutoff conservatively means the start of that day in UTC.
        cutoff = pd.Timestamp(decision_date)
        cutoff = cutoff.tz_localize("UTC") if cutoff.tzinfo is None else cutoff.tz_convert("UTC")
        vintages = pd.to_datetime(frame["as_of_date"], errors="coerce", utc=True)
        known = pd.to_datetime(frame["known_at"], errors="coerce", utc=True)
        frame = frame.loc[(vintages.dt.normalize() <= cutoff.normalize()) & (known <= cutoff)].copy()
    frame["weight"] = pd.to_numeric(frame["weight"], errors="coerce")
    has_vintage = "as_of_date" in frame.columns
    if has_vintage:
        frame["_vintage"] = pd.to_datetime(frame["as_of_date"], errors="coerce")
    output: dict[str, dict[str, object]] = {}
    for etf_id, group in frame.dropna(subset=["weight"]).groupby("etf_id", sort=False):
        # One holdings vintage per ETF (the latest dated one): mixing vintages
        # would double-count constituents, and the vintage date must travel
        # with the exposure so callers can reject evidence from after the
        # decision date.
        vintage: str | None = None
        if has_vintage:
            dated = group.dropna(subset=["_vintage"])
            if not dated.empty:
                latest = dated["_vintage"].max()
                group = dated[dated["_vintage"] == latest]
                vintage = latest.date().isoformat()
        weights = group["weight"].sort_values(ascending=False)
        output[str(etf_id)] = {
            "holding_count": int(len(weights)),
            "top_weight_sum": float(weights.head(10).sum()),
            "total_weight_sum": float(weights.sum()),
            "largest_weight": float(weights.iloc[0]) if not weights.empty else None,
            "as_of_date": vintage,
        }
    return output


def _evidence_maturity(
    *,
    rows: object,
    final_score: float | None,
    evidence_quality: float | None,
    risk_friction: float | None,
    metrics: dict[str, object],
    existing_warnings: list[str],
) -> dict[str, object]:
    rows_number = _safe_float(rows)
    sample_days = None if rows_number is None else max(0, int(rows_number))
    warnings: list[str] = []

    if sample_days is None:
        state = "unknown"
        label = "Evidence maturity unknown: no valid price-row count is available."
        warnings.append("Sample length is unknown, so maturity cannot be trusted.")
    elif sample_days < 120:
        state = "young_noisy"
        label = f"Young/noisy evidence: only {sample_days} valid price rows."
        warnings.append("Less than 120 valid price rows are available.")
    elif sample_days < 252:
        state = "young"
        label = f"Young evidence: {sample_days} valid price rows, less than one trading year."
        warnings.append("Less than one trading year of valid price rows is available.")
    elif sample_days < 504:
        state = "developing"
        label = f"Developing evidence: {sample_days} valid price rows."
    else:
        state = "mature_price_history"
        label = f"Mature price-history proxy: {sample_days} valid price rows."

    if final_score is not None:
        if sample_days is not None and sample_days < 252 and final_score >= 7.5:
            warnings.append("High score is based on less than one trading year of price history.")
        if evidence_quality is None and final_score >= 7.5:
            warnings.append("High score has unknown evidence quality.")
        elif evidence_quality is not None and final_score >= 8.0 and evidence_quality < 7.0:
            warnings.append("High score conflicts with weaker evidence quality.")
        if risk_friction is None and final_score >= 7.5:
            warnings.append("High score has unknown risk/friction support.")
        elif risk_friction is not None and final_score >= 8.0 and risk_friction < 6.0:
            warnings.append("High score conflicts with weaker risk/friction support.")

    drawdown = _first_metric(metrics, ("current_drawdown", "drawdown_current"))
    return_3m = _first_metric(metrics, ("return_3m", "momentum_60d"))
    return_6m = _first_metric(metrics, ("return_6m", "momentum_120d"))
    return_12m = _first_metric(metrics, ("return_12m", "momentum_180d"))
    if drawdown is not None:
        if return_3m is not None and return_3m >= 0.20 and drawdown > -0.05:
            warnings.append("Large 3-month return with very small current drawdown should be treated as a sanity-check item.")
        if return_6m is not None and return_6m >= 0.35 and drawdown > -0.08:
            warnings.append("Large 6-month return with limited current drawdown needs benchmark and slippage review.")
        if return_12m is not None and return_12m >= 0.60 and drawdown > -0.10:
            warnings.append("Large 12-month return with limited current drawdown may be regime-driven or overfit.")

    warnings = _unique_strings(warnings)
    too_good = next(
        (warning for warning in warnings if "High score" in warning or "Large " in warning),
        "No sanity warning",
    )
    return {
        "sample_days": sample_days,
        "state": state,
        "label": label,
        "warnings": warnings,
        "too_good_to_be_true_warning": too_good,
        "warning_count": len(_unique_strings([*existing_warnings, *warnings])),
    }


def _first_metric(metrics: dict[str, object], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        value = _safe_float(metrics.get(key))
        if value is not None:
            return value
    return None


def _unique_strings(values: Iterable[str]) -> list[str]:
    output: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        output.append(text)
    return output


def _evidence_component_counts(asset_type: str, components: Iterable[SimpleScoreComponent]) -> tuple[int, int]:
    items = list(components)
    weights = _headline_weights_for_components(_policy_key(asset_type), asset_type, items)
    configured = [key for key, weight in weights.items() if weight > 0]
    eligible = {component.key for component in items if component.score_eligible}
    return sum(key in eligible for key in configured), len(configured)


def _summary_reason(
    decision: str,
    final_score: float | None,
    components: list[SimpleScoreComponent],
    *,
    asset_type: str = "ETF",
    flags: list[str] | None = None,
    quality_score: float | None = None,
    risk_friction_score: float | None = None,
) -> str:
    if final_score is None:
        return "Manual Review: no valid yfinance algorithm or model components were available."
    valid = [component for component in components if component.score_10 is not None]
    best = max(valid, key=lambda component: component.score_10, default=None)
    weakest = min(valid, key=lambda component: component.score_10, default=None)
    flag_text = f" Flags: {', '.join(flags)}." if flags else ""
    quality_text = "" if quality_score is None else f" Quality {quality_score:.1f}/10."
    friction_text = "" if risk_friction_score is None else f" Risk/friction {risk_friction_score:.1f}/10."
    if best and weakest:
        return (
            f"{decision}: final {final_score:.1f}/10 from {_evidence_component_counts(asset_type, components)[0]} of {_evidence_component_counts(asset_type, components)[1]} evidence components. "
            f"Strongest: {best.label} {best.score_10:.1f}/10; weakest: {weakest.label} {weakest.score_10:.1f}/10."
            f"{quality_text}{friction_text}{flag_text}"
        )
    return f"{decision}: final {final_score:.1f}/10 from available yfinance evidence.{quality_text}{friction_text}{flag_text}"


def _momentum_why(metrics: dict[str, object]) -> str:
    return f"Momentum from yfinance adjusted prices: 60d {_fmt_pct(metrics.get('momentum_60d'))}, 120d {_fmt_pct(metrics.get('momentum_120d'))}."


def _trend_why(metrics: dict[str, object]) -> str:
    trend = _safe_float(metrics.get("trend_200"))
    if trend is None:
        return "Long-trend value is unavailable."
    return "Price is above its 200-day trend filter." if trend > 0 else "Price is below its 200-day trend filter."


def _risk_why(metrics: dict[str, object]) -> str:
    return f"Current drawdown {_fmt_pct(metrics.get('drawdown_current'))}; 60-day annualised volatility {_fmt_pct(metrics.get('vol_60d_ann'))}."


def _weighted_values(values: Iterable[tuple[float | None, float]]) -> float | None:
    weighted = 0.0
    total_weight = 0.0
    for value, weight in values:
        if value is None or weight <= 0:
            continue
        weighted += float(value) * weight
        total_weight += weight
    if total_weight <= 0:
        return None
    return _clamp(weighted / total_weight)


def _weighted_score_10(values: Iterable[tuple[float | None, float]]) -> float | None:
    weighted = 0.0
    total_weight = 0.0
    for value, weight in values:
        if value is None or weight <= 0:
            continue
        weighted += float(value) * weight
        total_weight += weight
    if total_weight <= 0:
        return None
    return weighted / total_weight


def _score_by_key(components: list[SimpleScoreComponent], key: str) -> float | None:
    for component in components:
        if component.key == key:
            return component.score_10
    return None


def _safe_float(value: object) -> float | None:
    try:
        if value is None or pd.isna(value):
            return None
        number = float(value)
    except Exception:
        return None
    return number if isfinite(number) else None


def _as_bool(value: object) -> bool:
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return False
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "enabled"}
    return bool(value)


def _safe_int(value: object) -> int | None:
    number = _safe_float(value)
    return None if number is None else int(number)


def _clamp(value: float) -> float:
    return max(-1.0, min(1.0, float(value)))


def _clamp_score_10(value: float) -> float:
    return max(0.0, min(10.0, float(value)))


def _score_10_to_raw(score_10: float | None) -> float | None:
    if score_10 is None:
        return None
    return _clamp((float(score_10) / 5.0) - 1.0)


def _analysis_decision_time(value: object, decision_date: date | None) -> datetime | None:
    """The analysis run's full timezone-aware cutoff, only when it belongs to the scored decision date."""

    try:
        parsed = pd.Timestamp(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if pd.isna(parsed) or parsed.tzinfo is None:
        return None
    if decision_date is not None and parsed.tz_convert("UTC").date() != decision_date:
        return None
    return parsed.to_pydatetime()


_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _parse_date(value: object) -> date | None:
    # Fast path, same result as pandas: an ISO date string or a plain date inside the pandas Timestamp years.
    if type(value) is str and _ISO_DATE.fullmatch(value) and 1678 <= int(value[:4]) <= 2261:
        try:
            return date.fromisoformat(value)
        except ValueError:  # pandas coerces an impossible date to NaT
            return None
    if type(value) is date and 1678 <= value.year <= 2261:
        return value
    try:
        parsed = pd.to_datetime(value, errors="coerce")
    except (TypeError, ValueError, OverflowError):
        return None
    if pd.isna(parsed):
        return None
    return parsed.date()


def _business_days_between(start: date, end: date) -> int:
    if start >= end:
        return 0
    days = pd.bdate_range(start=start, end=end, inclusive="right")
    return int(len(days))


def _fmt_pct(value: object) -> str:
    number = _safe_float(value)
    return "n/a" if number is None else f"{number:+.1%}"


def _fmt_bool(value: object) -> str:
    bool_value = _bool_like(value)
    if bool_value is None:
        return "n/a"
    return "positive" if bool_value else "negative"


def _fmt_number(value: object) -> str:
    number = _safe_float(value)
    return "n/a" if number is None else f"{number:.2f}"


def _split_flags(value: object) -> list[str]:
    if value is None or pd.isna(value):
        return []
    text = str(value).strip()
    if not text:
        return []
    return [part.strip() for part in text.replace("|", ",").split(",") if part.strip()]


def _pending_candidate_portfolio_label(source_group: str) -> str:
    if source_group == SPAREBANKEN_TIER_LABEL:
        return "Sparebanken portfolio context is yfinance-only and pending until refreshed."
    return "Secondary tier portfolio context is yfinance-only and pending until refreshed."


def _is_stock_like_asset_type(asset_type: str) -> bool:
    return asset_type in {"Stock", "Certificate", "Equity certificate"}


def _is_sparebank_ec_asset_type(asset_type: object) -> bool:
    normalized = str(asset_type or "").strip().casefold().replace("-", "_").replace(" ", "_")
    # A plain "certificate" (e.g. Rabobank Certificaten) is not a Norwegian savings-bank EC.
    return normalized in {"ec", "equity_certificate", "egenkapitalbevis"}


def _isin_status(isin: object) -> str:
    value = str(isin or "").strip()
    if not value:
        return "missing"
    if value.lower() == "needs_verification":
        return "needs_verification"
    return "verified"
