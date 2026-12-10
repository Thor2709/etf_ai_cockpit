from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path

from etf_cockpit.core.atomic_io import (
    BackupManifest,
    atomic_write_json,
    backup_paths,
    restore_backup_manifest,
)
from etf_cockpit.core.paths import ROOT


@dataclass(frozen=True)
class MigrationContext:
    root: Path
    backup_root: Path
    managed_paths: tuple[Path, ...] = ()

    @property
    def state_path(self) -> Path:
        return self.root / "data" / ".migration_state.json"

    @property
    def metadata_root(self) -> Path:
        return self.root / "data" / ".schema_versions"


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    apply: Callable[[MigrationContext], None]


@dataclass(frozen=True)
class MigrationReport:
    applied_versions: tuple[int, ...]
    current_version: int
    backup_manifest: BackupManifest | None
    state_path: Path


def _write_schema_marker(context: MigrationContext, version: int, name: str) -> None:
    atomic_write_json(
        context.metadata_root / f"{name}.json",
        {
            "schema_version": version,
            "name": name,
            "migration_policy": "preserve existing values; absent values remain unavailable",
        },
    )


def migrate_provider_identity(context: MigrationContext) -> None:
    _write_schema_marker(context, 1, "provider_identity_evidence_v1")


def migrate_official_documents(context: MigrationContext) -> None:
    _write_schema_marker(context, 2, "official_documents_v1")


def migrate_universe(context: MigrationContext) -> None:
    _write_schema_marker(context, 3, "universe_watchlists_v1")


def migrate_history(context: MigrationContext) -> None:
    _write_schema_marker(context, 4, "history_changes_v1")


MIGRATIONS = (
    Migration(1, "provider_identity_evidence_v1", migrate_provider_identity),
    Migration(2, "official_documents_v1", migrate_official_documents),
    Migration(3, "universe_watchlists_v1", migrate_universe),
    Migration(4, "history_changes_v1", migrate_history),
)


def _load_state(path: Path) -> dict[str, object]:
    if not path.is_file():
        return {"schema_version": 0, "applied": []}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("migration state must be a JSON object")
    if not isinstance(payload.get("applied"), list):
        raise ValueError("migration state applied field must be a list")
    return payload


_RECOVERY_TEXT = (
    "restore data/.migration_state.json and data/.schema_versions from the last folder under "
    "backups/schema_migrations, or remove both to run all migrations again"
)


def _read_json_object(path: Path) -> dict[str, object] | None:
    """Return the JSON object in `path`; None when the file is absent or malformed."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _validated_state(context: MigrationContext) -> tuple[dict[str, object], int]:
    """Read the state and check it against the registry and the schema markers. Never writes."""
    versions = [migration.version for migration in MIGRATIONS]
    if versions != sorted(set(versions)):
        raise ValueError("migration registry versions must be unique and ascending")
    state = _load_state(context.state_path)
    raw_version = state.get("schema_version", 0)
    latest_version = max(versions)
    if isinstance(raw_version, bool) or not isinstance(raw_version, int) or not 0 <= raw_version <= latest_version:
        raise ValueError(
            f"unsupported migration state schema_version {raw_version!r}; this build supports 0..{latest_version}"
        )
    current_version = raw_version
    expected = [(m.version, m.name) for m in MIGRATIONS if m.version <= current_version]
    recorded = [
        (item.get("version"), item.get("name")) if isinstance(item, dict) else None for item in state["applied"]
    ]
    if recorded != expected or any(type(item[0]) is not int for item in recorded):
        raise ValueError(
            f"migration state history does not match schema_version {current_version}; {_RECOVERY_TEXT}"
        )
    for version, name in expected:
        marker = _read_json_object(context.metadata_root / f"{name}.json")
        if marker is None or marker.get("schema_version") != version or marker.get("name") != name:
            raise ValueError(f"schema marker {name}.json is missing or does not match; {_RECOVERY_TEXT}")
    return state, current_version


def run_migrations(context: MigrationContext) -> MigrationReport:
    from etf_cockpit.operations.recovery import recover_incomplete_transactions

    recovery_results = recover_incomplete_transactions(
        context.root,
        event_path=context.root / "logs" / "session.jsonl",
    )
    blocked = [
        result for result in recovery_results if result.state in {"recovery_required", "quarantined"}
    ]
    if blocked:
        reasons = "; ".join(result.reason for result in blocked)
        raise OSError(f"migration blocked by incomplete atomic transaction: {reasons}")
    state, current_version = _validated_state(context)
    pending = tuple(migration for migration in MIGRATIONS if migration.version > current_version)
    if not pending:
        return MigrationReport((), current_version, None, context.state_path)

    migration_paths = tuple(context.metadata_root / f"{migration.name}.json" for migration in pending)
    protected_paths = tuple(dict.fromkeys((*context.managed_paths, context.state_path, *migration_paths)))
    existing_paths = tuple(path for path in protected_paths if path.is_file())
    absent_paths = tuple(path for path in protected_paths if not path.exists())
    backup = backup_paths(existing_paths, context.backup_root)
    applied = list(state["applied"])
    applied_versions: list[int] = []
    try:
        for migration in pending:
            migration.apply(context)
            applied.append(
                {
                    "version": migration.version,
                    "name": migration.name,
                    "applied_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            applied_versions.append(migration.version)
        atomic_write_json(
            context.state_path,
            {
                "schema_version": applied_versions[-1],
                "applied": applied,
                "backup_manifest": str(backup.manifest_path),
            },
        )
    except Exception as original_error:
        recovery_errors: list[str] = []
        try:
            restore_backup_manifest(backup)
        except Exception as recovery_error:
            recovery_errors.append(f"backup restore: {recovery_error}")
        for path in absent_paths:
            try:
                path.unlink(missing_ok=True)
            except OSError as recovery_error:
                recovery_errors.append(f"partial file cleanup {path}: {recovery_error}")
        if recovery_errors:
            raise OSError(
                f"migration failed ({original_error}); recovery also failed: {'; '.join(recovery_errors)}"
            ) from original_error
        raise
    return MigrationReport(
        tuple(applied_versions),
        applied_versions[-1],
        backup,
        context.state_path,
    )


def default_migration_context(root: Path = ROOT) -> MigrationContext:
    dual_store_stems = (
        root / "data" / "clean" / "instrument_identity",
        root / "data" / "clean" / "source_conflicts",
        root / "data" / "clean" / "statement_facts",
        root / "data" / "clean" / "filings_statements",
        root / "data" / "clean" / "etf_disclosures",
        root / "data" / "clean" / "news_context",
        root / "data" / "derived" / "evidence_ledger",
        root / "data" / "derived" / "score_history",
        root / "data" / "derived" / "score_metric_history",
        root / "data" / "derived" / "score_components",
        root / "data" / "derived" / "feature_drivers",
    )
    return MigrationContext(
        root=root,
        backup_root=root / "backups" / "schema_migrations",
        managed_paths=tuple(
            [
            root / "configs" / "universe.yaml",
            root / "configs" / "data_providers.yaml",
            ]
            + [stem.with_suffix(suffix) for stem in dual_store_stems for suffix in (".parquet", ".csv")]
        ),
    )


def run_startup_migrations() -> MigrationReport:
    return run_migrations(default_migration_context())
