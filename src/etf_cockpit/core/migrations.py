from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path

from etf_cockpit.core.atomic_io import (
    BackupEntry,
    BackupManifest,
    MigrationLease,
    _fsync_directory,
    _retry_unlink,
    _stage_prefix,
    atomic_write_json,
    backup_paths,
    exclusive_group_lease,
    restore_backup_manifest,
    sha256_file,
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

    @property
    def journal_path(self) -> Path:
        return self.root / "data" / ".migration_journal.json"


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


_JOURNAL_SCHEMA_VERSION = 1


def _read_journal(context: MigrationContext) -> dict[str, object] | None:
    if not context.journal_path.is_file():
        return None
    payload = _read_json_object(context.journal_path)
    if payload is None or payload.get("schema_version") != _JOURNAL_SCHEMA_VERSION:
        raise ValueError(f"migration journal is malformed: {context.journal_path}")
    return payload


def _protected_paths(context: MigrationContext, migrations: tuple[Migration, ...]) -> tuple[Path, ...]:
    migration_paths = tuple(context.metadata_root / f"{migration.name}.json" for migration in migrations)
    return tuple(dict.fromkeys((*context.managed_paths, context.state_path, *migration_paths)))


def _guarded_folders(context: MigrationContext) -> tuple[Path, ...]:
    """The parents of every path a run can change: the same set for every run and for its recovery."""
    return tuple(dict.fromkeys(path.parent for path in _protected_paths(context, MIGRATIONS)))


def _finish_journal(context: MigrationContext, lease: MigrationLease) -> None:
    """Step 9b: remove the markers and the journal, then flush the folder."""
    lease.remove_markers()
    _retry_unlink(context.journal_path)
    _fsync_directory(context.journal_path.parent)


def _rollback(
    context: MigrationContext,
    lease: MigrationLease,
    journal: dict[str, object],
    backup: BackupManifest,
    absent_paths: tuple[Path, ...],
) -> None:
    """Step 10: put the managed files back to the backup, verify, then finish the journal."""
    for entry in backup.entries:
        folder = entry.source_path.parent
        if folder.is_dir():
            for stage in folder.glob(_stage_prefix(entry.source_path) + "*.group.tmp"):
                _retry_unlink(stage)
    restore_backup_manifest(backup)
    for path in absent_paths:
        if path.exists():
            _retry_unlink(path)
    for entry in backup.entries:
        if not entry.source_path.is_file() or sha256_file(entry.source_path) != entry.sha256:
            raise OSError(f"rollback verification failed: {entry.source_path}")
    for path in absent_paths:
        if path.exists():
            raise OSError(f"rollback verification failed, path should be absent: {path}")
    atomic_write_json(context.journal_path, {**journal, "state": "rolled_back"})
    _finish_journal(context, lease)


def _manifest_from_journal(journal: dict[str, object]) -> tuple[BackupManifest, tuple[Path, ...]]:
    entries = tuple(
        BackupEntry(
            source_path=Path(item["source_path"]),
            backup_path=Path(item["backup_path"]),
            sha256=item["sha256"],
            bytes_copied=item["bytes_copied"],
        )
        for item in journal["entries"]  # type: ignore[union-attr]
    )
    manifest_path = Path(str(journal["manifest_path"]))
    backup = BackupManifest(
        datetime.fromisoformat(str(journal["created_at"])), manifest_path.parent, entries, manifest_path
    )
    return backup, tuple(Path(item) for item in journal["absent_paths"])  # type: ignore[union-attr]


def _recover_journal(context: MigrationContext, lease: MigrationLease, journal: dict[str, object]) -> None:
    """Step 4: the journal belongs to a run that ended. A committed or rolled back run only needs step 9b."""
    if journal.get("state") in {"committed", "rolled_back"}:
        _finish_journal(context, lease)
        return
    try:
        backup, absent_paths = _manifest_from_journal(journal)
        _rollback(context, lease, journal, backup, absent_paths)
    except Exception as recovery_error:
        raise OSError(f"migration recovery of an interrupted run failed: {recovery_error}") from recovery_error


def run_migrations(context: MigrationContext) -> MigrationReport:
    """Apply the pending migrations in one exclusive, journaled and restartable run.

    Group writers and readers of the guarded folders wait on the lease and get TimeoutError; a process that
    reads or writes a protected path without the group protocol is not excluded. A crashed run leaves its journal
    and markers; the next call completes the recovery before it migrates.
    """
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
    if not context.journal_path.is_file():
        state, current_version = _validated_state(context)
        if not tuple(migration for migration in MIGRATIONS if migration.version > current_version):
            return MigrationReport((), current_version, None, context.state_path)
    with exclusive_group_lease(_guarded_folders(context), journal_path=context.journal_path) as lease:
        journal = _read_journal(context)
        if journal is not None:
            _recover_journal(context, lease, journal)
        state, current_version = _validated_state(context)
        pending = tuple(migration for migration in MIGRATIONS if migration.version > current_version)
        if not pending:
            return MigrationReport((), current_version, None, context.state_path)
        return _run_pending(context, lease, state, pending)


def _run_pending(
    context: MigrationContext,
    lease: MigrationLease,
    state: dict[str, object],
    pending: tuple[Migration, ...],
) -> MigrationReport:
    protected_paths = _protected_paths(context, pending)
    existing_paths = tuple(path for path in protected_paths if path.is_file())
    absent_paths = tuple(path for path in protected_paths if not path.exists())
    backup = backup_paths(existing_paths, context.backup_root)
    journal: dict[str, object] = {
        "schema_version": _JOURNAL_SCHEMA_VERSION,
        "state": "applying",
        "owner_pid": os.getpid(),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "created_at": backup.created_at.isoformat(),
        "manifest_path": str(backup.manifest_path),
        "entries": [
            {
                "source_path": str(entry.source_path),
                "backup_path": str(entry.backup_path),
                "sha256": entry.sha256,
                "bytes_copied": entry.bytes_copied,
            }
            for entry in backup.entries
        ],
        "absent_paths": [str(path) for path in absent_paths],
        "markers": dict(lease.tokens),
    }
    applied = list(state["applied"])  # type: ignore[call-overload]
    applied_versions: list[int] = []
    try:
        atomic_write_json(context.journal_path, journal)
        lease.publish_markers()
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
        atomic_write_json(context.journal_path, {**journal, "state": "committed"})
    except Exception as original_error:
        try:
            _rollback(context, lease, journal, backup, absent_paths)
        except Exception as recovery_error:
            raise OSError(
                f"migration failed ({original_error}); recovery also failed: {recovery_error}"
            ) from original_error
        raise
    _finish_journal(context, lease)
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
