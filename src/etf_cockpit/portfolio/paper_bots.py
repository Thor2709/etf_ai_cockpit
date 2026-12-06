"""Forward-only, decision-only paper bot recorder.

This module freezes targets from the published scoreboard and its matching
score-history publication. It never creates proposals, orders, fills or marks.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from functools import partial
import hashlib
from io import BytesIO
import json
import math
from pathlib import Path
from typing import Any, Callable, Collection, Mapping, Sequence

import pandas as pd
import yaml

from etf_cockpit.core.paths import CONFIG_DIR, ROOT
from etf_cockpit.data.local_storage import (
    StorageRevisionConflict,
    StorageSchemaError,
    TransactionalStore,
)
from etf_cockpit.data.score_history import project_classification_score_frame
from etf_cockpit.data.score_history_backfill import STORE_PROVENANCES, load_backfill_score_history, run_content_hash
from etf_cockpit.data.trust_artifacts import SCORE_HISTORY_PATH
from etf_cockpit.portfolio import paper_bots_readiness as data_readiness
from etf_cockpit.portfolio.optimiser import OptimiserConstraints, PortfolioOptimiser, returns_from_adjusted_prices
from etf_cockpit.signals.canonical_scoring import load_score_policy


# DEFAULTS: the history location is the configured trust-artifact path, relocated under the recorder root.
_SCORE_HISTORY_RELATIVE_PATH = SCORE_HISTORY_PATH.resolve().relative_to(ROOT.resolve())
PAPER_BOTS_CONFIG_PATH = CONFIG_DIR / "paper_bots_v1.yaml"
# DEFAULTS: the frozen comparator is the score engine version currently published by the canonical score policy.
_SCORE_POLICY_VERSION_SOURCE = "score_engine_v3.formula_version"
DECISION_ENTITY_TYPE = "paper_bot_decision"
MONTH_SLOT_ENTITY_TYPE = "paper_bot_month_slot"
BASELINE_ENTITY_TYPE = "paper_bot_score_baseline"
PUBLICATION_BINDING_ENTITY_TYPE = "scoreboard_publication_binding"
EXECUTION_ALLOWED = False
NETWORK_ACCESS_ALLOWED = False
_UNAVAILABLE_TEXT = {"", "none", "null", "nan", "unavailable", "unknown"}
_ACCEPTED_FRESHNESS = {"ok", "fresh"}
# DEFAULTS: the scoreboard legacy action "add_candidate" is the sleeve action CANDIDATE_BUY.
_LEGACY_ACTION_TO_SLEEVE_ACTION = {"add_candidate": "CANDIDATE_BUY"}
_MAX_REPORTED_WARNINGS = 10
# Owner spec 2026-10-22: the bots that rebalance on a cadence, and the families the baseline lineage pins.
_CADENCE_FAMILIES = ("B1", "B2", "B3")
_REQUIRED_FAMILIES = frozenset({"B0", "B1", "B2", "B3"})
_MAX_REBALANCE_EVERY_MONTHS = 12
# ISSUE-0196: the opt-in optimiser challenger. It is B2's rule with the sleeve weights from a caller-supplied engine.
_OPTIMISER_CHALLENGER_FAMILY = "B2-o"
_OPTIMISER_ENGINE_NAME = "sk_min_cvar"
# DEFAULTS: engine weights must sum to the sleeve within the optimiser's own feasibility tolerance (1e-6).
_ENGINE_SUM_TOLERANCE = 1e-6
# The engine receives the chosen instrument IDs and the decision cut-off; None means unavailable.
SleeveWeightEngine = Callable[[Sequence[str], datetime], Mapping[str, float] | None]
# ISSUE-0197: the opt-in ranker challenger. It is B1's rule with the selection order from a caller-supplied
# ``{instrument: score}`` mapping under this key of ``challenger_engines``; the ordinal score selects and never sizes.
_RANKER_CHALLENGER_FAMILY = "B1-r"
_RANKER_SELECTOR = "gbdt_rank_63"
# A challenger input is a weight engine (B2-o) or a score mapping (B1-r); None means the input is unavailable.
ChallengerInput = SleeveWeightEngine | Mapping[str, float] | None
# DEFAULTS: a date-only as_of is rejected; no implicit time of day is assumed.
_DATE_ONLY_MESSAGE = "as_of must be a timezone-aware date and time; a date-only value is not accepted"


@dataclass(frozen=True)
class PaperBotRunResult:
    status: str
    as_of: str | None
    snapshot_hash: str | None
    records: tuple[dict[str, Any], ...]
    reason: str | None = None
    appended: int = 0
    warnings: tuple[str, ...] = ()
    # SDD C5: the snapshot of the stored forward run loaded and verified tonight; None when it could not be verified.
    candidate_snapshot: str | None = None


@dataclass(frozen=True)
class _PublishedGroup:
    run_id: str
    known_at: datetime
    score_completed_at: datetime
    snapshot_hash: str
    score_version: str
    lineage_hash: str
    lineage_material: dict[str, Any]
    rows: tuple[dict[str, Any], ...]
    non_canonical_ids: tuple[str, ...] = ()

    @property
    def lineage_version(self) -> str:
        return f"{self.score_version}@{self.lineage_hash}"


def run_paper_bots(
    as_of: datetime | date | str,
    *,
    root: Path | None = None,
    config_path: Path | None = None,
    now: datetime | None = None,
    challenger_engines: Mapping[str, ChallengerInput] | None = None,
    decision_session: date | None = None,
    snapshot_hash: str | None = None,
) -> PaperBotRunResult:
    """Record this month's first eligible published decision for each bot that is due this month.

    With ``decision_session`` S and ``snapshot_hash`` H (the nightly driver, SDD C5) the candidates and prices come from
    the stored forward score run of S with hash H, readiness is gated on S and the slot month is the month of S; the
    published scoreboard is not read. Without them the published scoreboard path below is used.

    A bot decides only in the months its cadence allows (``rebalance_every_months`` counted in calendar months from its
    first available decision month; B0 only in its first month); in any other month it records no target and no order.
    ``now`` injects the recorder clock (default: the real UTC clock) for deterministic replay and tests.
    ``challenger_engines`` opts in the B2-o optimiser challenger, and the B1-r ranker challenger when it has the
    ``gbdt_rank_63`` key (a ``{instrument: score}`` mapping, or None when the ranker is unavailable); without it the
    records are those of B0-B3 alone.
    """

    project_root = Path(root or ROOT).resolve()
    try:
        cutoff = _as_of_timestamp(as_of)
    except (TypeError, ValueError) as exc:
        return PaperBotRunResult("unavailable", None, None, (), f"Invalid as_of: {exc}")

    now = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    if cutoff.date() != now.date() or cutoff > now + timedelta(minutes=5):
        return PaperBotRunResult(
            "unavailable",
            _time_text(cutoff),
            None,
            (),
            "Forward recorder accepts only the current UTC calendar day; historical replay is not mixed into forward records.",
        )

    if (decision_session is None) != (snapshot_hash is None):
        raise ValueError("decision_session and snapshot_hash are given together (forward recording) or not at all")
    session = decision_session or cutoff.date()
    readiness_failure = data_readiness.paper_bot_readiness_failure(project_root, session, session)
    if readiness_failure is not None:
        return PaperBotRunResult(
            "unavailable", _time_text(cutoff), None, (), f"Paper bot data readiness blocked:\n{readiness_failure}"
        )

    selected_config_path = Path(
        config_path or (project_root / "configs" / "paper_bots_v1.yaml")
    )
    try:
        config_bytes, config = _load_config(selected_config_path)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        return PaperBotRunResult("unavailable", _time_text(cutoff), None, (), f"Bot specification unavailable: {type(exc).__name__}.")

    config_hash = hashlib.sha256(config_bytes).hexdigest()
    month = session.strftime("%Y-%m")  # SDD C5: the slot month is the month of S (= the UTC month on the legacy path)

    if snapshot_hash is not None:
        try:
            forward, group_error = _forward_run_group(project_root, session, snapshot_hash, cutoff)
        except (OSError, TypeError, ValueError, KeyError) as exc:
            forward, group_error = None, f"Stored forward score run unavailable: {type(exc).__name__}."
        if forward is None:
            return _persist_unavailable(project_root, cutoff, month, config, config_hash, str(group_error))
        groups = current_month_groups = (forward,)
        warnings: tuple[str, ...] = ()
        match_rows: Callable[[_PublishedGroup], dict[str, tuple[dict[str, Any], dict[str, Any]]] | None] = _run_rows
    else:
        scoreboard_path = project_root / "data" / "derived" / "scoreboard.parquet"
        scoreboard_digest = None
        try:
            scoreboard_bytes = scoreboard_path.read_bytes()
            scoreboard_digest = hashlib.sha256(scoreboard_bytes).hexdigest()
            scoreboard = project_classification_score_frame(
                pd.read_parquet(BytesIO(scoreboard_bytes)), root=project_root
            )
            if not isinstance(scoreboard, pd.DataFrame):
                scoreboard = pd.DataFrame()
        except Exception:
            scoreboard = pd.DataFrame()

        try:
            with TransactionalStore(project_root, read_only=True) as binding_store:
                bindings = tuple(record.payload for record in binding_store.list(PUBLICATION_BINDING_ENTITY_TYPE))
        except Exception:
            bindings = ()
        publications = _bound_publications(bindings, scoreboard_digest, cutoff)

        try:
            history = _load_published_score_history(project_root)
        except Exception as exc:
            return _persist_unavailable(
                project_root,
                cutoff,
                month,
                config,
                config_hash,
                f"Published score history unavailable: {type(exc).__name__}.",
            )

        try:
            groups, group_error, warnings = _published_groups(
                history, cutoff, {run_id for run_id, _snapshot_hash in publications}
            )
        except (TypeError, ValueError, KeyError) as exc:
            groups, group_error, warnings = (), f"Published score history is unverifiable: {type(exc).__name__}.", ()
        if group_error:
            return _persist_unavailable(project_root, cutoff, month, config, config_hash, group_error, warnings)

        groups = _bind_publication_groups(groups, publications)
        current_month_groups = [group for group in groups if group.known_at.strftime("%Y-%m") == month]
        if not current_month_groups:
            return _persist_unavailable(
                project_root,
                cutoff,
                month,
                config,
                config_hash,
                "No scoreboard publication with matching immutable bytes is known in the current UTC month.",
                warnings,
            )
        match_rows = partial(_matched_score_rows, scoreboard=scoreboard)

    try:
        with TransactionalStore(project_root) as store:
            baseline_id = _baseline_id(
                config_hash, None if config.get("baseline_score_version_source") else str(config["baseline_score_version"])
            )
            baseline_record = _stored_baseline(store, config, config_hash)
            stored_baseline = baseline_record.payload if baseline_record is not None else None
            if isinstance(stored_baseline, Mapping):
                # The live policy selects the first comparator only. A later policy is a challenger.
                config = {**config, "baseline_score_version": stored_baseline.get("baseline_score_version")}
            baseline_error = None
            stored_baseline_usable = False
            if isinstance(stored_baseline, Mapping):
                stored_known_at = _parse_timestamp(stored_baseline.get("known_at"))
                if stored_known_at is None:
                    baseline_error = "Pinned baseline known_at is unverifiable."
                elif stored_known_at > cutoff:
                    baseline_error = "Pinned baseline is newer than as_of."
                elif stored_known_at <= cutoff:
                    stored_baseline_usable = bool(
                        stored_baseline.get("config_hash") == config_hash
                        and stored_baseline.get("baseline_score_version") == str(config["baseline_score_version"])
                        and _is_sha256(_real_text(stored_baseline.get("lineage_hash")))
                        and _is_sha256(_real_text(stored_baseline.get("source_snapshot_hash")))
                        and stored_baseline.get("score_lineage_version")
                        == f"{stored_baseline.get('baseline_score_version')}@{stored_baseline.get('lineage_hash')}"
                        and stored_baseline.get("execution_allowed") is False
                    )
                    if not stored_baseline_usable:
                        baseline_error = "Pinned baseline evidence is malformed or conflicting."
            ordered_groups = sorted(
                current_month_groups,
                key=lambda item: (item.known_at, item.score_version, item.lineage_hash),
            )
            baseline_history = sorted(
                (
                    group for group in groups
                    if group.score_version == str(config["baseline_score_version"])
                ),
                key=lambda item: (item.known_at, item.lineage_hash),
            )
            baseline_source = None
            if stored_baseline_usable:
                baseline_lineage_hash = str(stored_baseline["lineage_hash"])
                baseline_source = next(
                    (group for group in groups if group.lineage_hash == baseline_lineage_hash),
                    None,
                )
            else:
                baseline_source = baseline_history[0] if baseline_history else None
                baseline_lineage_hash = baseline_source.lineage_hash if baseline_source is not None else None
            baseline_payload_to_store = (
                {
                    "baseline_score_version": baseline_source.score_version,
                    "score_lineage_version": baseline_source.lineage_version,
                    "lineage_hash": baseline_source.lineage_hash,
                    "lineage_material": baseline_source.lineage_material,
                    "source_snapshot_hash": baseline_source.snapshot_hash,
                    "known_at": _time_text(baseline_source.known_at),
                    "config_hash": config_hash,
                    "execution_allowed": False,
                }
                if baseline_source is not None
                else None
            )
            tasks: list[tuple[dict[str, Any], tuple[_PublishedGroup, ...], str | None, str]] = []

            benchmark_spec = next(item for item in config["bots"] if item["family_id"] == "B0")
            benchmark_id = _bot_identity(benchmark_spec, config_hash, None)
            tasks.append((benchmark_spec, tuple(ordered_groups), None, benchmark_id))

            baseline_groups = [
                group for group in ordered_groups
                if group.score_version == str(config["baseline_score_version"])
                and group.lineage_hash == baseline_lineage_hash
            ]
            for family in _CADENCE_FAMILIES:
                spec = next(item for item in config["bots"] if item["family_id"] == family)
                bot_id = _bot_identity(spec, config_hash, baseline_lineage_hash)
                tasks.append((spec, tuple(baseline_groups), baseline_lineage_hash, bot_id))
            if challenger_engines is not None:
                source_spec = next(item for item in config["bots"] if item["family_id"] == "B2")
                optimiser_spec = _optimiser_challenger_spec(source_spec)
                optimiser_id = _bot_identity(optimiser_spec, config_hash, baseline_lineage_hash)
                tasks.append((optimiser_spec, tuple(baseline_groups), baseline_lineage_hash, optimiser_id))
            if challenger_engines is not None and _RANKER_SELECTOR in challenger_engines:
                source_spec = next(item for item in config["bots"] if item["family_id"] == "B1")
                ranker_spec = _ranker_challenger_spec(source_spec)
                ranker_id = _bot_identity(ranker_spec, config_hash, baseline_lineage_hash)
                tasks.append((ranker_spec, tuple(baseline_groups), baseline_lineage_hash, ranker_id))

            challenger_groups: dict[str, list[_PublishedGroup]] = {}
            for group in ordered_groups:
                if group.lineage_hash == baseline_lineage_hash:
                    continue
                challenger_groups.setdefault(group.lineage_hash, []).append(group)
            for lineage_hash, candidates in sorted(
                challenger_groups.items(), key=lambda item: (item[1][0].known_at, item[0])
            ):
                first_candidate = candidates[0]
                for strategy_family in ("B1", "B2"):
                    source_spec = next(item for item in config["bots"] if item["family_id"] == strategy_family)
                    challenger_spec = _challenger_spec(source_spec, strategy_family, first_candidate.score_version)
                    bot_id = _bot_identity(challenger_spec, config_hash, lineage_hash)
                    tasks.append((challenger_spec, tuple(candidates), lineage_hash, bot_id))

            results: list[dict[str, Any]] = []
            appended = 0
            snapshot_hashes: set[str] = set()
            first_months = _first_decision_months(store)
            for spec, candidates, expected_lineage_hash, bot_id in tasks:
                slot_id = _month_slot_id(bot_id, month)
                existing_slot = store.get(MONTH_SLOT_ENTITY_TYPE, slot_id)
                if existing_slot is not None:
                    existing = store.get(DECISION_ENTITY_TYPE, str(existing_slot.payload.get("decision_id", "")))
                    slot_known_at = _parse_timestamp(existing_slot.payload.get("known_at"))
                    saved_as_of = _parse_timestamp(existing.payload.get("as_of")) if existing is not None else None
                    saved_known_at = _parse_timestamp(existing.payload.get("known_at")) if existing is not None else None
                    if (
                        existing is None
                        or slot_known_at is None
                        or saved_as_of is None
                        or saved_known_at is None
                        or slot_known_at > cutoff
                        or saved_as_of > cutoff
                        or saved_known_at > cutoff
                        or slot_known_at != saved_known_at
                        or existing.payload.get("bot_id") != bot_id
                        or existing.payload.get("decision_month") != month
                        or existing.payload.get("status") != "available"
                        or existing.payload.get("execution_allowed") is not False
                        or existing_slot.payload.get("decision_id") != existing.entity_id
                        or existing_slot.payload.get("snapshot_hash") != existing.payload.get("snapshot_hash")
                    ):
                        results.append(_unavailable_record(
                            spec, bot_id, config_hash, config, cutoff, month,
                            "Monthly decision slot is missing, malformed, or newer than as_of.",
                        ))
                    else:
                        results.append(dict(existing.payload))
                        if existing.payload.get("status") == "available":
                            snapshot_hashes.add(str(existing.payload.get("snapshot_hash") or ""))
                    continue

                if not _cadence_due(spec, month, first_months.get(bot_id)):
                    continue  # not a rebalance month for this bot: no new target and no orders

                decision = None
                group = None
                failure = baseline_error if spec.get("family_id") in {*_CADENCE_FAMILIES, _OPTIMISER_CHALLENGER_FAMILY, _RANKER_CHALLENGER_FAMILY} else None
                last_group = candidates[-1] if candidates else None
                if failure is None and not candidates:
                    failure = (
                        "Pinned baseline score lineage is not present in a published snapshot known at as_of."
                        if expected_lineage_hash is not None
                        else "No complete score snapshot is bound to the scoreboard known at as_of."
                    )
                if failure is None:
                    decision, group, failure = _first_successful_candidate(
                        spec, bot_id, config_hash, config, cutoff, month, candidates,
                        expected_lineage_hash, match_rows,
                        engines=challenger_engines,
                    )

                if decision is None or group is None:
                    decision = _unavailable_record(
                        spec, bot_id, config_hash, config, cutoff, month,
                        failure or "No eligible published snapshot is available.",
                        snapshot_hash=last_group.snapshot_hash if last_group else None,
                        known_at=_time_text(last_group.known_at) if last_group else None,
                        lineage_version=last_group.lineage_version if last_group else None,
                    )
                    _append_unavailable(store, decision)
                    results.append(decision)
                    continue

                decision_id = _decision_id(bot_id, month, group.snapshot_hash)
                decision["decision_id"] = decision_id
                slot = {
                    "bot_id": bot_id,
                    "decision_month": month,
                    "decision_id": decision_id,
                    "snapshot_hash": group.snapshot_hash,
                    "known_at": _time_text(group.known_at),
                    "execution_allowed": False,
                }
                writes: list[tuple[str, str, Mapping[str, Any]]] = [
                    (DECISION_ENTITY_TYPE, decision_id, decision),
                    (MONTH_SLOT_ENTITY_TYPE, slot_id, slot),
                ]
                if (
                    baseline_payload_to_store is not None
                    and group.lineage_hash == baseline_payload_to_store.get("lineage_hash")
                    and baseline_record is None
                ):
                    writes.append((BASELINE_ENTITY_TYPE, baseline_id, baseline_payload_to_store))
                try:
                    store.put_many(writes, immutable=True)
                    appended += 1
                    stored_decision = decision
                except StorageRevisionConflict:
                    current_slot = store.get(MONTH_SLOT_ENTITY_TYPE, slot_id)
                    if current_slot is None:
                        raise
                    current_decision = store.get(
                        DECISION_ENTITY_TYPE,
                        str(current_slot.payload.get("decision_id", "")),
                    )
                    if current_decision is None:
                        raise StorageRevisionConflict("monthly decision slot lost its immutable decision record")
                    winner_as_of = _parse_timestamp(current_decision.payload.get("as_of"))
                    winner_known_at = _parse_timestamp(current_decision.payload.get("known_at"))
                    if (
                        winner_as_of is None
                        or winner_known_at is None
                        or winner_as_of > cutoff
                        or winner_known_at > cutoff
                    ):
                        stored_decision = _unavailable_record(
                            spec, bot_id, config_hash, config, cutoff, month,
                            "Concurrent monthly decision was recorded after as_of.",
                        )
                    else:
                        stored_decision = dict(current_decision.payload)
                results.append(dict(stored_decision))
                snapshot_hashes.add(str(stored_decision.get("snapshot_hash") or ""))

            available_count = sum(item.get("status") == "available" for item in results)
            unavailable_count = sum(item.get("status") == "unavailable" for item in results)
            status = (
                "unavailable" if not available_count
                else "partial" if unavailable_count
                else "available"
            )
            result_snapshot = next(iter(snapshot_hashes)) if len(snapshot_hashes) == 1 else None
            reason = None if status == "available" else (
                "Some bot decisions are unavailable; inspect each immutable record reason."
                if status == "partial"
                else "No bot decision could be recorded from a verified published snapshot."
            )
            return PaperBotRunResult(
                status, _time_text(cutoff), result_snapshot, tuple(results), reason, appended, warnings,
                candidate_snapshot=snapshot_hash,
            )
    except (OSError, ValueError, KeyError, StorageSchemaError, StorageRevisionConflict) as exc:
        return PaperBotRunResult(
            "unavailable",
            _time_text(cutoff),
            None,
            (),
            f"Paper bot recorder unavailable: {type(exc).__name__}.",
            warnings=warnings,
        )


def _month_index(month: str) -> int:
    year, _, number = str(month).partition("-")
    return int(year) * 12 + int(number) - 1


def _first_decision_months(store: TransactionalStore, *, by: str = "bot_id") -> dict[str, str]:
    """The first calendar month (YYYY-MM) with an available decision per ``by`` key (bot ID or bot family).

    The cadence is counted from it. The family key serves the no-publication path, where the pinned lineage (and so the
    bot ID) is not known.
    """

    first: dict[str, str] = {}
    for record in store.list(DECISION_ENTITY_TYPE):
        payload = record.payload
        key, month = payload.get(by), payload.get("decision_month")
        if payload.get("status") != "available" or not isinstance(key, str) or not isinstance(month, str):
            continue
        if key not in first or month < first[key]:
            first[key] = month
    return first


def _cadence_due(spec: Mapping[str, Any], month: str, first_month: str | None) -> bool:
    """Whether ``month`` is a decision month of the bot: B0 only its first month, the others every N-th month.

    Without an available decision yet every month is due. An unverifiable cadence is never due (fail closed).
    """

    if first_month is None:
        return True
    try:
        offset = _month_index(month) - _month_index(first_month)
    except ValueError:
        return False
    if str(spec.get("strategy")) == "benchmark":
        return offset == 0
    every = _positive_int(spec.get("rebalance_every_months"))
    return every is not None and offset >= 0 and offset % every == 0


def _challenger_spec(source_spec: Mapping[str, Any], strategy_family: str, score_version: str) -> dict[str, Any]:
    """The B3.x challenger of a B1/B2 spec: same rule, pinned to a new score version (a new bot ID)."""

    spec = dict(source_spec)
    spec["family_id"] = f"B3-{strategy_family.lower()}"
    spec["name"] = f"Challenger {score_version}: {source_spec['name']}"
    return spec


def _optimiser_challenger_spec(source_spec: Mapping[str, Any]) -> dict[str, Any]:
    """B2-o: the B2 spec with a weight engine name. The name is part of the spec, so it is part of the bot ID."""

    spec = dict(source_spec)
    spec["family_id"] = _OPTIMISER_CHALLENGER_FAMILY
    spec["name"] = f"Optimiser challenger: {source_spec['name']}"
    spec["weight_engine"] = _OPTIMISER_ENGINE_NAME
    return spec


def _ranker_challenger_spec(source_spec: Mapping[str, Any]) -> dict[str, Any]:
    """B1-r: the B1 spec with a selector name. The name is part of the spec, so it is part of the bot ID."""

    spec = dict(source_spec)
    spec["family_id"] = _RANKER_CHALLENGER_FAMILY
    spec["name"] = f"Ranker challenger: {source_spec['name']}"
    spec["selector"] = _RANKER_SELECTOR
    return spec


def _load_config(path: Path) -> tuple[bytes, dict[str, Any]]:
    raw = path.read_bytes()
    payload = yaml.safe_load(raw.decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("schema_version") != "paper_bots.v1":
        raise ValueError("unsupported paper bot specification")
    bots = payload.get("bots")
    if not isinstance(bots, list) or {str(item.get("family_id")) for item in bots if isinstance(item, dict)} != _REQUIRED_FAMILIES:
        raise ValueError("paper bot specification must define B0, B1, B2 and B3 exactly once")
    if len({str(item["family_id"]) for item in bots}) != len(_REQUIRED_FAMILIES) or len(bots) != len(_REQUIRED_FAMILIES):
        raise ValueError("paper bot family IDs must be unique")
    for key in ("initial_virtual_cash_eur", "monthly_contribution_eur", "max_snapshot_age_hours"):
        number = _finite_number(payload.get(key))
        if number is None or number < 0 or (key == "initial_virtual_cash_eur" and number <= 0):
            raise ValueError(f"invalid paper bot setting: {key}")
        payload[key] = number
    if not isinstance(payload.get("benchmark"), dict):
        raise ValueError("paper bot benchmark is missing")
    source = payload.get("baseline_score_version_source")
    if source is not None:
        if payload.get("baseline_score_version") is not None or source != _SCORE_POLICY_VERSION_SOURCE:
            raise ValueError("baseline score version must come from exactly one supported source")
        try:
            payload["baseline_score_version"] = load_score_policy().formula_version
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise ValueError("baseline score version is unavailable from the score policy") from exc
    baseline_version = _real_text(payload.get("baseline_score_version"))
    if baseline_version is None:
        raise ValueError("baseline score version is unavailable")
    eligibility = payload.get("eligibility")
    if not isinstance(eligibility, dict) or eligibility.get("gate") != "research_promotion_allowed":
        raise ValueError("paper bot gate must use the published research_promotion_allowed status")
    if eligibility.get("required_analysis_status") != "complete":
        raise ValueError("paper bot analysis status must be complete")
    for item in bots:
        if not isinstance(item, dict) or item.get("strategy") not in {"benchmark", "top_n", "core_sleeve"}:
            raise ValueError("unsupported paper bot strategy")
        if item["strategy"] != "benchmark":
            every = _positive_int(item.get("rebalance_every_months"))
            if every is None or every > _MAX_REBALANCE_EVERY_MONTHS:
                raise ValueError("rebalancing bots need rebalance_every_months between 1 and 12")
            horizon = item.get("horizon_months")
            low, high = (_positive_int(value) for value in horizon[:2]) if isinstance(horizon, list) and len(horizon) == 2 else (None, None)
            if low is None or high is None or low > high:
                raise ValueError("rebalancing bots need horizon_months as a [low, high] pair of positive months")
        if item["strategy"] == "top_n" and _positive_int(item.get("top_n")) is None:
            raise ValueError("top_n strategy requires a positive integer top_n")
        if item["strategy"] == "top_n" or (item["strategy"] == "core_sleeve" and "asset_types" in item):
            asset_types = item.get("asset_types")
            if (
                not isinstance(asset_types, list)
                or not asset_types
                or any(_asset_type_key(value) not in {"ETF", "STOCK", "EQUITY CERTIFICATE"} for value in asset_types)
            ):
                raise ValueError(f"{item['strategy']} asset_types must be a non-empty ETF/STOCK/EQUITY_CERTIFICATE list")
        if item["strategy"] == "core_sleeve":
            core = _finite_number(item.get("core_weight"))
            sleeve = _finite_number(item.get("sleeve_weight"))
            sleeve_n = _positive_int(item.get("sleeve_top_n"))
            if (
                core is None or sleeve is None or sleeve_n is None
                or core < 0 or sleeve < 0
                or not math.isclose(core + sleeve, 1.0, rel_tol=0.0, abs_tol=1e-12)
            ):
                raise ValueError("core_sleeve weights must be finite, non-negative, sum to one, and use a positive sleeve_top_n")
            if _real_text(item.get("sleeve_action")) is None:
                raise ValueError("core_sleeve requires a known sleeve_action")
    return raw, payload


def _load_published_score_history(root: Path) -> pd.DataFrame:
    """Read the persisted publication without projecting later classifications onto it."""

    path = root / _SCORE_HISTORY_RELATIVE_PATH
    if not path.is_file():
        return pd.DataFrame()
    return pd.read_parquet(path)


def _forward_run_group(
    root: Path, session: date, snapshot_hash: str, cutoff: datetime,
) -> tuple[_PublishedGroup | None, str | None]:
    """The stored score run of ``session`` with hash H, verified against its own content (SDD C5), or the reason not."""

    history = load_backfill_score_history(root, STORE_PROVENANCES)
    if history.empty or not {"as_of_date", "snapshot_hash", "run_id"}.issubset(history.columns):
        return None, "No stored score run is available for the decision session."
    rows = history.loc[
        history["as_of_date"].astype(str).eq(session.isoformat()) & history["snapshot_hash"].astype(str).eq(snapshot_hash)
    ].reset_index(drop=True)
    if rows.empty:
        return None, f"No stored score run of session {session.isoformat()} has the readiness snapshot."
    # H is computed before config_fingerprint is added (score_backfill), and the hash itself drops only snapshot_hash.
    if run_content_hash(rows.drop(columns=["config_fingerprint"], errors="ignore")) != snapshot_hash:
        return None, "The stored score run does not match its content hash."
    run_ids = set(rows["run_id"].astype(str))
    if len(run_ids) != 1:
        return None, "The stored score run of the readiness snapshot has conflicting run identities."
    group, error = _validate_run(next(iter(run_ids)), rows.to_dict(orient="records"), cutoff)
    if group is None:
        return None, error or "The stored score run is newer than as_of."
    return group, None


def _run_rows(group: _PublishedGroup) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    """Pair each stored run row with the board fields the rules read, taken from the run itself (SDD C5 mapping)."""

    return {
        str(row["instrument_id"]): (dict(row), {
            "symbol": row.get("yahoo_ticker"),
            "instrument_currency": row.get("instrument_currency"),
            "current_price": row.get("current_price"),
            "latest_price_date": _date_text(row.get("price_as_of_date")),
            "research_promotion_allowed": row.get("research_promotion_allowed"),
            "analysis_status": row.get("analysis_status"),
            "legacy_action": row.get("legacy_action") if _real_text(row.get("legacy_action")) else row.get("final_action"),
        })
        for row in group.rows
    }


def _bound_publications(
    bindings: tuple[Mapping[str, Any], ...],
    scoreboard_digest: str | None,
    cutoff: datetime,
) -> dict[tuple[str, str], list[tuple[datetime, datetime]]]:
    """Index the immutable bindings that name the current scoreboard bytes."""

    by_publication: dict[tuple[str, str], list[tuple[datetime, datetime]]] = {}
    if scoreboard_digest is None:
        return by_publication
    for binding in bindings:
        if (
            binding.get("schema_version") != "scoreboard_publication_binding.v1"
            or binding.get("scoreboard_sha256") != scoreboard_digest
            or binding.get("execution_allowed") is not False
        ):
            continue
        run_id = _real_text(binding.get("run_id"))
        snapshot_hash = _real_text(binding.get("score_snapshot_hash"))
        published_at = _parse_timestamp(binding.get("known_at"))
        score_completed_at = _parse_timestamp(binding.get("score_completed_at"))
        if (
            run_id is None
            or not _is_sha256(snapshot_hash)
            or published_at is None
            or score_completed_at is None
            or published_at < score_completed_at
            or published_at > cutoff
        ):
            continue
        by_publication.setdefault((run_id, snapshot_hash), []).append((published_at, score_completed_at))
    return by_publication


def _bind_publication_groups(
    groups: tuple[_PublishedGroup, ...],
    by_publication: Mapping[tuple[str, str], list[tuple[datetime, datetime]]],
) -> tuple[_PublishedGroup, ...]:
    verified: list[_PublishedGroup] = []
    for group in groups:
        publication_times = [
            published_at
            for published_at, score_completed_at in by_publication.get((group.run_id, group.snapshot_hash), [])
            if score_completed_at == group.score_completed_at
        ]
        if not publication_times:
            continue
        verified.append(replace(group, known_at=min(publication_times)))
    return tuple(sorted(verified, key=lambda item: (item.known_at, item.run_id, item.score_version, item.lineage_hash)))


def _published_groups(
    history: pd.DataFrame,
    cutoff: datetime,
    bound_run_ids: Collection[str],
) -> tuple[tuple[_PublishedGroup, ...], str | None, tuple[str, ...]]:
    """Validate the score-history runs bound to the current scoreboard.

    A bound run that cannot be verified fails closed. Anomalies in any other run
    are reported as warnings and that run is skipped.
    """

    if not isinstance(history, pd.DataFrame) or history.empty or not bound_run_ids:
        return (), None, ()
    required = {"run_id", "run_completed_at", "snapshot_hash", "instrument_id", "formula_version", "formula_checksum"}
    if not required.issubset(set(history.columns)):
        return (), "Published score history is missing required snapshot lineage fields.", ()

    warnings: list[str] = []
    grouped: dict[str, list[dict[str, Any]]] = {}
    unidentified = 0
    history_rows = history.to_dict(orient="records")
    snapshot_run_ids = _snapshot_run_identities(history_rows, cutoff)
    for raw in history_rows:
        run_id = _real_text(raw.get("run_id"))
        if run_id is None:
            unidentified += 1
            continue
        grouped.setdefault(run_id, []).append(raw)
    if unidentified:
        warnings.append(f"Skipped {unidentified} score-history rows with no run identity.")

    output: list[_PublishedGroup] = []
    for run_id, run_rows in grouped.items():
        group, error = _validate_run(run_id, run_rows, cutoff, snapshot_run_ids=snapshot_run_ids)
        if run_id not in bound_run_ids:
            if error:
                warnings.append(f"Skipped unbound score-history run {run_id}: {error}")
            continue
        if error:
            return (), error, tuple(warnings)
        if group is not None:
            output.append(group)
    output.sort(key=lambda item: (item.known_at, item.run_id, item.score_version, item.lineage_hash))
    if len(warnings) > _MAX_REPORTED_WARNINGS:
        omitted = len(warnings) - _MAX_REPORTED_WARNINGS
        warnings = [*warnings[:_MAX_REPORTED_WARNINGS], f"{omitted} further score-history warnings omitted."]
    return tuple(output), None, tuple(warnings)


def _snapshot_run_identities(rows: list[dict[str, Any]], cutoff: datetime) -> dict[str, set[str | None]]:
    """Retain cross-run snapshot bindings from rows verifiably known by the cutoff.

    Rows later than the cutoff or with an unverifiable known_at are not
    evidence at the decision time, so future history cannot alter an earlier run.
    """

    owners: dict[str, set[str | None]] = {}
    for row in rows:
        known_at = _parse_timestamp(row.get("run_completed_at"))
        if known_at is None or known_at > cutoff:
            continue
        snapshot_hash = _real_text(row.get("snapshot_hash"))
        if snapshot_hash is not None:
            owners.setdefault(snapshot_hash, set()).add(_real_text(row.get("run_id")))
    return owners


def _validate_run(
    run_id: str, run_rows: list[dict[str, Any]], cutoff: datetime,
    *, snapshot_run_ids: Mapping[str, Collection[str | None]] | None = None,
) -> tuple[_PublishedGroup | None, str | None]:
    """Return (group, None), (None, None) when the run is later than the cutoff, or (None, error)."""

    if not run_rows or _real_text(run_id) is None:
        return None, "Published score run has no verifiable run identity or rows."
    prepared: list[dict[str, Any]] = []
    for raw in run_rows:
        if _real_text(raw.get("run_id")) != run_id:
            return None, f"Published score run {run_id} has conflicting run identities."
        known_at = _parse_timestamp(raw.get("run_completed_at"))
        if known_at is None:
            return None, f"Published score run {run_id} has a row with unverifiable known_at."
        row = dict(raw)
        row["_known_at"] = known_at
        prepared.append(row)
    instrument_ids = [_real_text(row.get("instrument_id")) for row in prepared]
    if None in instrument_ids or len(set(instrument_ids)) != len(instrument_ids):
        return None, f"Published score run {run_id} has missing or duplicate instrument identities."
    for row, instrument_id in zip(prepared, instrument_ids, strict=True):
        row["instrument_id"] = instrument_id
    known_times = {row["_known_at"] for row in prepared}
    hashes = {_real_text(row.get("snapshot_hash")) for row in prepared}
    if len(known_times) != 1 or len(hashes) != 1 or None in hashes:
        return None, f"Published score run {run_id} has conflicting time or snapshot hash."
    known_at = next(iter(known_times))
    if known_at > cutoff:
        return None, None
    snapshot_hash = next(iter(hashes))
    if not _is_sha256(snapshot_hash):
        return None, f"Published score run {run_id} has an invalid snapshot hash."
    if snapshot_run_ids is not None and set(snapshot_run_ids.get(snapshot_hash, ())) != {run_id}:
        return None, f"Published score run {run_id} has conflicting run identities for its snapshot hash."
    # Keep every row for snapshot/scoreboard binding, but derive bot lineage
    # solely from rows carrying complete canonical score evidence. Missing
    # evidence excludes the instrument, including certificates, without scoring it.
    canonical: list[dict[str, Any]] = []
    non_canonical_ids: list[str] = []
    for row in prepared:
        if _lineage_material([row]) is None:
            non_canonical_ids.append(str(row["instrument_id"]))
        else:
            canonical.append(row)
    if not canonical:
        return None, f"Published score run {run_id} has no canonical score lineage (no_canonical_score)."
    versions = {_real_text(row.get("formula_version")) for row in canonical}
    if len(versions) != 1:
        return None, f"Published score run {run_id} has conflicting formula versions."
    if len({_real_text(row.get("formula_checksum")) for row in canonical}) != 1:
        return None, f"Published score run {run_id} has conflicting formula checksums."
    lineage_material = _lineage_material(canonical)
    if lineage_material is None:
        return None, f"Published score run {run_id} has incomplete lineage evidence."
    return (
        _PublishedGroup(
            run_id=run_id,
            known_at=known_at,
            score_completed_at=known_at,
            snapshot_hash=snapshot_hash,
            score_version=next(iter(versions)),
            lineage_hash=_sha256_json(lineage_material),
            lineage_material=lineage_material,
            rows=tuple(prepared),
            non_canonical_ids=tuple(non_canonical_ids),
        ),
        None,
    )


def _lineage_material(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    required = ("formula_version", "formula_checksum", "score_schema_version", "gate_policy_version", "gate_policy_checksum")
    for row in rows:
        if any(_real_text(row.get(field)) is None for field in required):
            return None
        if any(not _is_sha256(_real_text(row.get(field))) for field in ("formula_checksum", "gate_policy_checksum")):
            return None
    formula_versions = sorted({_real_text(row.get("formula_version")) for row in rows} - {None})
    formula_checksums = sorted({_real_text(row.get("formula_checksum")) for row in rows} - {None})
    schema_versions = sorted({_real_text(row.get("score_schema_version")) for row in rows} - {None})
    gate_versions = sorted({_real_text(row.get("gate_policy_version")) for row in rows} - {None})
    gate_checksums = sorted({_real_text(row.get("gate_policy_checksum")) for row in rows} - {None})
    if any(not values for values in (formula_versions, formula_checksums, schema_versions, gate_versions, gate_checksums)):
        return None
    if any(any(value.casefold() in _UNAVAILABLE_TEXT for value in values) for values in (formula_versions, formula_checksums, schema_versions, gate_versions, gate_checksums)):
        return None
    if len(formula_versions) != 1:
        return None
    return {
        "formula_version": formula_versions[0],
        "formula_checksums": formula_checksums,
        "score_schema_versions": schema_versions,
        "gate_policy_versions": gate_versions,
        "gate_policy_checksums": gate_checksums,
    }


def _matched_score_rows(
    group: _PublishedGroup,
    scoreboard: pd.DataFrame,
) -> dict[str, tuple[dict[str, Any], dict[str, Any]]] | None:
    if scoreboard.empty or "instrument_id" not in scoreboard.columns:
        return None
    board_rows: dict[str, dict[str, Any]] = {}
    for row in scoreboard.to_dict(orient="records"):
        instrument_id = _real_text(row.get("instrument_id"))
        if instrument_id is None or instrument_id in board_rows:
            return None
        board_rows[instrument_id] = row

    matched: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    history_ids = {
        _real_text(history_row.get("instrument_id"))
        for history_row in group.rows
    }
    if None in history_ids or history_ids != set(board_rows):
        return None
    for history_row in group.rows:
        instrument_id = _real_text(history_row.get("instrument_id"))
        if instrument_id is None:
            return None
        board_row = board_rows.get(instrument_id)
        if board_row is None or not _history_row_matches_board(history_row, board_row):
            return None
        matched[instrument_id] = (history_row, board_row)
    return matched


def _history_row_matches_board(history_row: Mapping[str, Any], board_row: Mapping[str, Any]) -> bool:
    field_pairs = (
        ("asset_type", "asset_type"),
        ("price_as_of_date", "latest_price_date"),
        ("final_combined_score_10", "final_combined_score_10"),
        ("final_label", "final_label"),
        ("final_action", "legacy_action"),
        ("formula_version", "formula_version"),
        ("formula_checksum", "formula_checksum"),
        ("score_schema_version", "score_schema_version"),
        ("source_vintage_hash", "source_vintage_hash"),
        ("classification_version_id", "classification_version_id"),
        ("classification_invalidation_hash", "classification_invalidation_hash"),
        ("classification_dependency_status", "classification_dependency_status"),
        ("gate_policy_version", "gate_policy_version"),
        ("gate_policy_checksum", "gate_policy_checksum"),
        ("analysis_status", "analysis_status"),
        ("execution_allowed", "execution_allowed"),
    )
    for history_key, board_key in field_pairs:
        if board_key not in board_row or not _same_value(history_row.get(history_key), board_row.get(board_key)):
            return False
    if "rank" in board_row and not _same_value(history_row.get("rank"), board_row.get("rank")):
        return False
    return _same_value(board_row.get("execution_allowed"), False)


def _first_successful_candidate(
    spec: Mapping[str, Any], bot_id: str, config_hash: str, config: Mapping[str, Any],
    cutoff: datetime, month: str, candidates: Sequence[_PublishedGroup], expected_lineage_hash: str | None,
    match_rows: Callable[[_PublishedGroup], dict[str, tuple[dict[str, Any], dict[str, Any]]] | None],
    *, historical: bool = False,
    engines: Mapping[str, ChallengerInput] | None = None,
) -> tuple[dict[str, Any] | None, _PublishedGroup | None, str | None]:
    """Shared chronological, first-successful selection for one cadence-due month."""

    failure = "No eligible published snapshot is available."
    for candidate in sorted(candidates, key=lambda item: (item.known_at, item.run_id)):
        if candidate.known_at > cutoff:
            failure = "Published scoreboard is newer than as_of."
            continue
        decision_time = candidate.known_at if historical else cutoff
        age_limit = float(config["max_snapshot_age_hours"])
        if decision_time - candidate.known_at > timedelta(hours=age_limit):
            failure = f"Published score snapshot is stale for the configured {age_limit:g}-hour forward window."
            continue
        if expected_lineage_hash is not None and candidate.lineage_hash != expected_lineage_hash:
            failure = "Published score lineage conflicts with the bot's pinned lineage."
            continue
        matched = match_rows(candidate)
        if matched is None:
            failure = "Published scoreboard does not match the selected score-history snapshot."
            continue
        decision, error = _build_decision(
            spec, bot_id, config_hash, config, decision_time, month, candidate, matched, engines
        )
        if error:
            failure = error
            continue
        return decision, candidate, None
    return None, None, failure


def _build_decision(
    spec: Mapping[str, Any],
    bot_id: str,
    config_hash: str,
    config: Mapping[str, Any],
    cutoff: datetime,
    month: str,
    group: _PublishedGroup,
    matched: Mapping[str, tuple[dict[str, Any], dict[str, Any]]],
    engines: Mapping[str, ChallengerInput] | None = None,
) -> tuple[dict[str, Any], str | None]:
    def unavailable(reason: str) -> tuple[dict[str, Any], str]:
        return _unavailable_record(
            spec, bot_id, config_hash, config, cutoff, month, reason,
            snapshot_hash=group.snapshot_hash,
            known_at=_time_text(group.known_at),
            lineage_version=group.lineage_version,
        ), reason

    benchmark_spec = config["benchmark"]
    benchmark_row = next(
        (
            pair
            for _instrument_id, pair in matched.items()
            if str(pair[1].get("symbol") or "").strip() == str(benchmark_spec["yahoo_symbol"])
            and str(pair[0].get("instrument_id") or "").strip() == str(benchmark_spec["instrument_id"])
        ),
        None,
    )
    if benchmark_row is None:
        return unavailable("Verified VWCE.DE benchmark price is missing from the published snapshot.")

    benchmark_price, benchmark_reason = _price_evidence(benchmark_row[0], benchmark_row[1], cutoff, group.snapshot_hash)
    if benchmark_reason:
        return unavailable(f"VWCE.DE benchmark price unavailable: {benchmark_reason}.")
    if benchmark_price["currency"].upper() != "EUR":
        return unavailable("VWCE.DE benchmark price is not quoted in EUR.")

    skipped: list[dict[str, str]] = [
        {"instrument_id": instrument_id, "reason": "no_canonical_score"}
        for instrument_id in group.non_canonical_ids
    ]
    allocation_reason: str | None = None
    targets: dict[str, float] = {}
    selected_ids: list[str] = []
    strategy = str(spec.get("strategy"))
    # A comparator price is independent of score eligibility. Fixed benchmark
    # allocations still cannot target an instrument without a canonical score.
    if strategy in {"benchmark", "core_sleeve"} and str(benchmark_spec["instrument_id"]) in group.non_canonical_ids:
        return unavailable("VWCE.DE fixed allocation unavailable: no_canonical_score.")
    if strategy == "benchmark":
        targets[str(benchmark_spec["instrument_id"])] = 1.0
        selected_ids = [str(benchmark_spec["instrument_id"])]
    else:
        eligible: list[tuple[int, str, dict[str, Any], dict[str, Any]]] = []
        asset_types = set(_asset_type_key(item) for item in spec.get("asset_types", ("ETF", "STOCK")))
        for instrument_id, (history_row, board_row) in matched.items():
            if instrument_id in group.non_canonical_ids:
                continue
            asset_type_value = _real_text(history_row.get("asset_type"))
            if asset_type_value is None:
                return unavailable(f"Instrument {instrument_id} asset type is unverifiable.")
            if _asset_type_key(asset_type_value) not in asset_types:
                skipped.append({"instrument_id": instrument_id, "reason": "asset_type_not_in_strategy_universe"})
                continue
            gate = _strict_bool(board_row.get("research_promotion_allowed"))
            if gate is None:
                return unavailable(f"Instrument {instrument_id} research promotion gate is unverifiable.")
            if not gate:
                skipped.append({"instrument_id": instrument_id, "reason": "research_promotion_not_allowed"})
                continue
            analysis_status = _real_text(board_row.get("analysis_status"))
            if analysis_status is None:
                return unavailable(f"Instrument {instrument_id} analysis status is unverifiable.")
            if analysis_status.casefold() != str(config["eligibility"]["required_analysis_status"]).casefold():
                skipped.append({"instrument_id": instrument_id, "reason": "analysis_incomplete"})
                continue
            freshness = _real_text(history_row.get("freshness_status"))
            if freshness is None or freshness.casefold() not in _ACCEPTED_FRESHNESS:
                return unavailable(f"Instrument {instrument_id} freshness is stale or unverifiable.")
            rank = _positive_int(history_row.get("rank"))
            if rank is None:
                return unavailable(f"Instrument {instrument_id} canonical rank is unverifiable.")
            if strategy == "core_sleeve" and _sleeve_action(board_row) is None:
                return unavailable(f"Instrument {instrument_id} action is unverifiable for the candidate sleeve.")
            eligible.append((rank, instrument_id, history_row, board_row))

        eligible.sort(key=lambda item: (item[0], item[1]))
        ranks = [item[0] for item in eligible]
        if len(ranks) != len(set(ranks)):
            return unavailable("Canonical rank contains duplicate positions.")

        unscored_ids: set[str] = set()
        is_ranker = spec.get("family_id") == _RANKER_CHALLENGER_FAMILY
        if is_ranker and strategy != "top_n":
            return unavailable("NO_NEW_TRADE: ranker challenger needs a top_n strategy")
        if strategy == "top_n":
            selector = _real_text(spec.get("selector")) if is_ranker else None
            if selector is None:
                chosen = eligible[: int(spec["top_n"])]
            else:
                # B1-r: the score orders the eligible instruments; one without a finite score is not ranked, and with
                # no scored instrument the record is NO_NEW_TRADE (there is no fallback ranking).
                scores = _finite_scores((engines or {}).get(selector))
                scored = [item for item in eligible if item[1] in scores]
                if not scored:
                    return unavailable(f"NO_NEW_TRADE: ranker scores {selector} are not available")
                unscored_ids = {item[1] for item in eligible if item[1] not in scores}
                scored.sort(key=lambda item: (-scores[item[1]], item[0], item[1]))
                chosen = scored[: int(spec["top_n"])]
        elif strategy == "core_sleeve":
            engine_name = (
                _real_text(spec.get("weight_engine"))
                if spec.get("family_id") == _OPTIMISER_CHALLENGER_FAMILY
                else None
            )
            engine = (engines or {}).get(engine_name) if engine_name is not None else None
            if engine_name is not None and engine is None:
                return unavailable(f"NO_NEW_TRADE: weight engine {engine_name} is not available")
            chosen = [
                item for item in eligible
                if _sleeve_action(item[3]) == str(spec["sleeve_action"])
            ][: int(spec["sleeve_top_n"])]
            chosen_ids = {item[1] for item in chosen}
            for item in eligible:
                if item[1] in chosen_ids:
                    continue
                reason = (
                    "rank_below_sleeve_top_n"
                    if _sleeve_action(item[3]) == str(spec["sleeve_action"])
                    else "candidate_buy_not_present"
                )
                skipped.append({"instrument_id": item[1], "reason": reason})
            targets[str(benchmark_spec["instrument_id"])] = float(spec["core_weight"])
            if chosen:
                sleeve_weight = float(spec["sleeve_weight"])
                sleeve_weights = {item[1]: sleeve_weight / len(chosen) for item in chosen}
                if engine is not None:
                    engine_weights, engine_failure = _engine_sleeve_weights(
                        engine, [item[1] for item in chosen], cutoff, sleeve_weight
                    )
                    if engine_weights is None:
                        return unavailable(f"NO_NEW_TRADE: {engine_failure}")
                    sleeve_weights = engine_weights
                for instrument_id, weight in sleeve_weights.items():
                    targets[instrument_id] = targets.get(instrument_id, 0.0) + weight
                selected_ids = [str(benchmark_spec["instrument_id"]), *(item[1] for item in chosen)]
            else:
                # D4: without an active edge the sleeve follows the passive default.
                targets[str(benchmark_spec["instrument_id"])] += float(spec["sleeve_weight"])
                allocation_reason = "no_eligible_candidates: VWCE passive default"
                selected_ids = [str(benchmark_spec["instrument_id"])]
        else:
            return unavailable("Unsupported strategy in bot specification.")

        if strategy == "top_n":
            if chosen:
                per_instrument = 1.0 / len(chosen)
                targets = {item[1]: per_instrument for item in chosen}
                selected_ids = [item[1] for item in chosen]
                if len(chosen) < int(spec["top_n"]):
                    # DEFAULTS: fewer eligible than top_n means equal weight among the eligible.
                    allocation_reason = (
                        f"fewer_than_top_n_eligible: {len(chosen)} of {int(spec['top_n'])}; "
                        "equal weight among the eligible instruments"
                    )
            else:
                targets = {str(benchmark_spec["instrument_id"]): 1.0}
                selected_ids = [str(benchmark_spec["instrument_id"])]
                allocation_reason = "no_eligible_candidates: VWCE passive default"
            chosen_ids = {item[1] for item in chosen}
            for item in eligible:
                if item[1] not in chosen_ids:
                    reason = "no_ranker_score" if item[1] in unscored_ids else "rank_below_top_n"
                    skipped.append({"instrument_id": item[1], "reason": reason})

    prices_used: dict[str, dict[str, Any]] = {
        str(benchmark_spec["instrument_id"]): benchmark_price
    }
    for instrument_id in selected_ids:
        if instrument_id == str(benchmark_spec["instrument_id"]):
            continue
        pair = matched.get(instrument_id)
        if pair is None:
            return unavailable(f"Selected instrument {instrument_id} is absent from the matched scoreboard.")
        price, reason = _price_evidence(pair[0], pair[1], cutoff, group.snapshot_hash)
        if reason:
            return unavailable(f"Selected instrument {instrument_id} price unavailable: {reason}.")
        prices_used[instrument_id] = price

    # The wrapper type of every selected instrument as the published score row states it; the execution stage reads it
    # (with the universe) to place the instrument in a concentration-cap class. A missing type stays absent.
    asset_types: dict[str, str] = {}
    for instrument_id in selected_ids:
        pair = matched.get(instrument_id)
        asset_type = _real_text(pair[0].get("asset_type")) if pair is not None else None
        if asset_type is not None:
            asset_types[instrument_id] = asset_type.upper()

    record = {
        "schema_version": "paper_bot_decision.v1",
        "decision_id": "",
        "bot_id": bot_id,
        "bot_family": str(spec["family_id"]),
        "bot_name": str(spec["name"]),
        "strategy": strategy,
        "status": "available",
        "reason": allocation_reason,
        "spec_hash": _sha256_json({"config_hash": config_hash, "spec": dict(spec)}),
        "config_hash": config_hash,
        "score_lineage_version": group.lineage_version if strategy != "benchmark" else "not_applicable:benchmark_independent",
        "score_lineage_hash": group.lineage_hash if strategy != "benchmark" else None,
        "score_version": group.score_version if strategy != "benchmark" else None,
        "source_snapshot_hash": group.snapshot_hash,
        "snapshot_hash": group.snapshot_hash,
        "known_at": _time_text(group.known_at),
        "as_of": _time_text(cutoff),
        "decision_month": month,
        "initial_virtual_cash_eur": float(config["initial_virtual_cash_eur"]),
        "monthly_contribution_eur": float(config["monthly_contribution_eur"]),
        "currency": "EUR",
        "targets": targets,
        "instrument_asset_types": asset_types,
        "rebalance_every_months": _positive_int(spec.get("rebalance_every_months")),
        "prices_used": prices_used,
        "skipped_instruments": sorted(skipped, key=lambda item: (item["instrument_id"], item["reason"])),
        "authority_stage": "paper",
        "strategy_authority": "strategy:paper_portfolio",
        "execution_allowed": False,
    }
    return record, None


def _finite_scores(raw: object) -> dict[str, float]:
    """The finite scores of a ``{instrument: score}`` mapping; NaN, other non-finite values and non-mappings are missing."""

    if not isinstance(raw, Mapping):
        return {}
    scores = {str(key): _finite_number(value) for key, value in raw.items()}
    return {key: value for key, value in scores.items() if value is not None}


def _engine_sleeve_weights(
    engine: SleeveWeightEngine, ids: Sequence[str], cutoff: datetime, sleeve_weight: float
) -> tuple[dict[str, float] | None, str | None]:
    """Validated engine weights, or the reason they are unavailable. Nothing is substituted for a bad answer.

    The weights must cover exactly the chosen instruments, be finite and non-negative, and sum to the sleeve within the
    solver tolerance; they are then scaled onto the sleeve exactly so the targets sum to one.
    """

    try:
        raw = engine(list(ids), cutoff)
    except Exception as exc:  # the engine is caller code around an optional solver: any failure is unavailable
        return None, f"weight engine failed: {type(exc).__name__}"
    if not isinstance(raw, Mapping) or set(raw) != set(ids):
        return None, "weight engine returned no weights for the chosen instruments"
    values = {instrument_id: _finite_number(raw[instrument_id]) for instrument_id in ids}
    weights = {instrument_id: value for instrument_id, value in values.items() if value is not None and value >= 0}
    if len(weights) != len(values):
        return None, "weight engine returned a negative or non-finite weight"
    total = sum(weights.values())
    if not math.isclose(total, sleeve_weight, rel_tol=0.0, abs_tol=_ENGINE_SUM_TOLERANCE):
        return None, f"weight engine weights sum to {total:.6f}, not the sleeve {sleeve_weight:g}"
    return {instrument_id: weight * sleeve_weight / total for instrument_id, weight in weights.items()}, None


def optimiser_challenger_engine(
    prices: pd.DataFrame, *, sleeve_weight: float = 0.2, max_weight: float | None = None, window: int = 252
) -> SleeveWeightEngine:
    """The B2-o weight engine: minimum-CVaR sleeve weights (skfolio ``sk_min_cvar``) from point-in-time adjusted prices.

    ``prices`` carries ``date``, ``adjusted_close``, ``known_at`` and ``instrument_id`` (or ``etf_id``) per bar. Only bars
    dated and known at or before the cut-off are used. Invested weights sum to ``sleeve_weight`` (cash is the rest of
    the portfolio) with each weight at most ``max_weight`` (default: the sleeve). Missing columns, a missing instrument,
    too little history or an unavailable solver give ``None``; nothing is substituted.
    """

    def engine(ids: Sequence[str], cutoff: datetime) -> Mapping[str, float] | None:
        id_column = next((name for name in ("instrument_id", "etf_id") if name in prices.columns), None)
        if id_column is None or not {"date", "adjusted_close", "known_at"}.issubset(prices.columns):
            return None
        cut = cutoff.astimezone(timezone.utc)
        wanted = {str(item).strip().upper(): item for item in ids}
        frame = pd.DataFrame({
            "date": pd.to_datetime(prices["date"], errors="coerce", utc=True).dt.tz_localize(None),
            "etf_id": prices[id_column].astype(str).str.strip().str.upper(),
            "adjusted_close": prices["adjusted_close"],
            "known": prices["known_at"].map(_parse_timestamp),
        })
        frame = frame[frame["etf_id"].isin(wanted) & frame["known"].notna()]
        frame = frame[(frame["known"] <= cut) & (frame["date"].dt.date <= cut.date())]
        returns = returns_from_adjusted_prices(frame, window=window)
        if returns.empty or set(returns.columns) != set(wanted):
            return None
        solution = PortfolioOptimiser(returns).solve(
            _OPTIMISER_ENGINE_NAME,
            constraints=OptimiserConstraints(
                cash_weight=1.0 - sleeve_weight, max_weight=sleeve_weight if max_weight is None else max_weight
            ),
        )
        if solution.status != "success" or not solution.feasible:
            return None
        return {wanted[column]: max(0.0, float(value)) for column, value in solution.weights.items()}

    return engine


def _sleeve_action(board_row: Mapping[str, Any]) -> str | None:
    action = _real_text(board_row.get("legacy_action"))
    if action is None:
        return None
    return _LEGACY_ACTION_TO_SLEEVE_ACTION.get(action.casefold(), action)


def _price_evidence(
    history_row: Mapping[str, Any],
    board_row: Mapping[str, Any],
    cutoff: datetime,
    snapshot_hash: str,
) -> tuple[dict[str, Any] | None, str | None]:
    symbol = _real_text(board_row.get("symbol"))
    currency = _real_text(board_row.get("instrument_currency"))
    price = _finite_number(board_row.get("current_price"))
    price_date = _date_text(board_row.get("latest_price_date"))
    freshness = _real_text(history_row.get("freshness_status"))
    if symbol is None or currency is None or price is None or price <= 0:
        return None, "price, symbol, or currency is missing"
    if price_date is None:
        return None, "price date is missing"
    if price_date > cutoff.date().isoformat():
        return None, "price date is later than as_of"
    if freshness is None or freshness.casefold() not in _ACCEPTED_FRESHNESS:
        return None, "price freshness is stale or unverifiable"
    material = {
        "instrument_id": str(history_row.get("instrument_id")),
        "symbol": symbol,
        "price": price,
        "currency": currency,
        "price_as_of": price_date,
        "source_snapshot_hash": snapshot_hash,
    }
    return {
        "symbol": symbol,
        "price": price,
        "currency": currency,
        "price_as_of": price_date,
        "source_snapshot_hash": snapshot_hash,
        "price_evidence_hash": _sha256_json(material),
    }, None


def _persist_unavailable(
    root: Path,
    cutoff: datetime,
    month: str,
    config: Mapping[str, Any],
    config_hash: str,
    reason: str,
    warnings: tuple[str, ...] = (),
) -> PaperBotRunResult:
    records: list[dict[str, Any]] = []
    try:
        with TransactionalStore(root) as store:
            first_months = _first_decision_months(store, by="bot_family")
            baseline = _stored_baseline(store, config, config_hash)
            pinned = baseline.payload if baseline is not None else {}
            pinned_known = _parse_timestamp(pinned.get("known_at"))
            if pinned and (pinned_known is None or pinned_known > cutoff
                           or not _is_sha256(_real_text(pinned.get("lineage_hash")))
                           or pinned.get("execution_allowed") is not False):
                raise ValueError("Pinned baseline is unavailable at as_of.")
            for spec in config["bots"]:
                lineage = pinned.get("lineage_hash") if spec["family_id"] in _CADENCE_FAMILIES else None
                bot_id = _bot_identity(spec, config_hash, lineage)
                if store.get(MONTH_SLOT_ENTITY_TYPE, _month_slot_id(bot_id, month)) is not None:
                    continue
                if not _cadence_due(spec, month, first_months.get(str(spec["family_id"]))):
                    continue
                record = _unavailable_record(spec, bot_id, config_hash, config, cutoff, month, reason)
                _append_unavailable(store, record)
                records.append(record)
    except (OSError, ValueError, StorageSchemaError, StorageRevisionConflict):
        return PaperBotRunResult("unavailable", _time_text(cutoff), None, (), reason, warnings=warnings)
    return PaperBotRunResult(
        "unavailable", _time_text(cutoff), None, tuple(records), reason, len(records), warnings
    )


def _unavailable_record(
    spec: Mapping[str, Any],
    bot_id: str,
    config_hash: str,
    config: Mapping[str, Any],
    cutoff: datetime,
    month: str,
    reason: str,
    *,
    snapshot_hash: str | None = None,
    known_at: str | None = None,
    lineage_version: str | None = None,
) -> dict[str, Any]:
    record = {
        "schema_version": "paper_bot_decision.v1",
        "bot_id": bot_id,
        "bot_family": str(spec["family_id"]),
        "bot_name": str(spec["name"]),
        "strategy": str(spec["strategy"]),
        "status": "unavailable",
        "reason": reason,
        "spec_hash": _sha256_json({"config_hash": config_hash, "spec": dict(spec)}),
        "config_hash": config_hash,
        "score_lineage_version": lineage_version or "unavailable",
        "score_lineage_hash": None,
        "score_version": None,
        "source_snapshot_hash": snapshot_hash,
        "snapshot_hash": snapshot_hash,
        "known_at": known_at or _time_text(cutoff),
        "as_of": _time_text(cutoff),
        "decision_month": month,
        "initial_virtual_cash_eur": float(config["initial_virtual_cash_eur"]),
        "monthly_contribution_eur": float(config["monthly_contribution_eur"]),
        "currency": "EUR",
        "targets": {},
        "prices_used": {},
        "skipped_instruments": [],
        "authority_stage": "paper",
        "strategy_authority": "strategy:paper_portfolio",
        "execution_allowed": False,
    }
    record["decision_id"] = _unavailable_id(bot_id, _time_text(cutoff), snapshot_hash, reason)
    return record


def _append_unavailable(store: TransactionalStore, record: Mapping[str, Any]) -> None:
    store.put_many(
        [(DECISION_ENTITY_TYPE, str(record["decision_id"]), record)],
        immutable=True,
    )


def _stored_baseline(store: TransactionalStore, config: Mapping[str, Any], config_hash: str) -> Any:
    if not config.get("baseline_score_version_source"):
        return store.get(BASELINE_ENTITY_TYPE, _baseline_id(config_hash, str(config["baseline_score_version"])))
    # Also recognise the former version-keyed records without rewriting immutable history.
    matches = [record for record in store.list(BASELINE_ENTITY_TYPE) if record.payload.get("config_hash") == config_hash]
    if len(matches) > 1:
        raise ValueError("Conflicting pinned score baselines for this bot configuration.")
    return matches[0] if matches else None


def _baseline_id(config_hash: str, score_version: str | None) -> str:
    material = {"config_hash": config_hash}
    if score_version is not None:
        material["baseline_score_version"] = score_version
    return _sha256_json(material)


def _bot_identity(spec: Mapping[str, Any], config_hash: str, lineage_hash: str | None) -> str:
    identity = _sha256_json(
        {
            "config_hash": config_hash,
            "spec": dict(spec),
            "lineage_hash": lineage_hash,
        }
    )
    return f"{spec['family_id']}-{identity}"


def _month_slot_id(bot_id: str, month: str) -> str:
    return _sha256_json({"bot_id": bot_id, "decision_month": month})


def _decision_id(bot_id: str, month: str, snapshot_hash: str) -> str:
    return _sha256_json({"bot_id": bot_id, "decision_month": month, "snapshot_hash": snapshot_hash})


def _unavailable_id(bot_id: str, as_of: str, snapshot_hash: str | None, reason: str) -> str:
    return _sha256_json(
        {"bot_id": bot_id, "as_of": as_of, "snapshot_hash": snapshot_hash, "reason": reason}
    )


def _as_of_timestamp(value: datetime | date | str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        raise ValueError(_DATE_ONLY_MESSAGE)
    else:
        raw = str(value).strip()
        if not raw:
            raise ValueError("as_of is empty")
        if len(raw) == 10:
            raise ValueError(_DATE_ONLY_MESSAGE)
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("as_of must include a timezone")
    return parsed.astimezone(timezone.utc)


def _parse_timestamp(value: object) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = _real_text(value)
        if text is None:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed = pd.Timestamp(text).to_pydatetime()
            except (TypeError, ValueError, OverflowError):
                return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _time_text(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _date_text(value: object) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = _real_text(value)
    if text is None:
        return None
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        parsed = _parse_timestamp(text)
        return parsed.date().isoformat() if parsed is not None else None


def _asset_type_key(value: object) -> str:
    """One spelling per asset type: score rows say ``Equity certificate``, the universe and config ``equity_certificate``."""

    return str(value).strip().upper().replace("_", " ")


def _real_text(value: object) -> str | None:
    if value is None:
        return None
    try:
        if bool(pd.isna(value)):
            return None
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    return None if text.casefold() in _UNAVAILABLE_TEXT else text


def _finite_number(value: object) -> float | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _strict_bool(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) or value is None:
        return None
    number = _finite_number(value)
    if number in (0.0, 1.0):
        return bool(number)
    return None


def _positive_int(value: object) -> int | None:
    if pd.api.types.is_bool(value):
        return None
    number = _finite_number(value)
    if number is None or number <= 0 or not number.is_integer():
        return None
    return int(number)


def _same_value(left: object, right: object) -> bool:
    if left is None or right is None:
        return _real_text(left) is None and _real_text(right) is None
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, (bool, int)) and isinstance(right, (bool, int)) and bool(left) == bool(right)
    left_number = _finite_number(left)
    right_number = _finite_number(right)
    if left_number is not None and right_number is not None:
        return math.isclose(left_number, right_number, rel_tol=0.0, abs_tol=1e-10)
    return _real_text(left) == _real_text(right)


def _is_sha256(value: str | None) -> bool:
    return value is not None and len(value) == 64 and all(character in "0123456789abcdef" for character in value.casefold())


def _sha256_json(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


__all__ = ["PaperBotRunResult", "run_paper_bots"]
