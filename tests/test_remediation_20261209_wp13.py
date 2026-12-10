"""Remediation 2026-12-09, work package WP13: tasks T-G05, T-G06, T-G04, T-G03."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path

import pytest

from etf_cockpit.core import migrations
from etf_cockpit.core.atomic_io import (
    BackupManifest,
    backup_paths,
    restore_backup_manifest,
    verify_backup_manifest,
)
from etf_cockpit.core.migrations import Migration, MigrationContext, run_migrations

# --------------------------------------------------------------------------------------
# T-G05: backup manifest verification returns False for every malformed manifest
# --------------------------------------------------------------------------------------


def _one_file_manifest(tmp_path: Path, payload: bytes = b"original") -> tuple[Path, BackupManifest]:
    source = tmp_path / "data" / "file.json"
    source.parent.mkdir(parents=True)
    source.write_bytes(payload)
    return source, backup_paths((source,), tmp_path / "backups")


def _manifest_with(manifest: BackupManifest, content: object) -> None:
    manifest.manifest_path.write_text(json.dumps(content), encoding="utf-8")


def _valid_payload(manifest: BackupManifest) -> dict[str, object]:
    return json.loads(manifest.manifest_path.read_text(encoding="utf-8"))


_MALFORMED_JSON_VALUES: list[object] = [
    [],
    None,
    42,
    "x",
    {},
    {"entries": None},
    {"entries": 42},
    {"entries": {}},
    {"schema_version": 1, "entries": [None]},
    {"schema_version": 1, "entries": None},
    {"schema_version": 1, "entries": 42},
    {"schema_version": 1, "entries": {}},
]


@pytest.mark.parametrize("content", _MALFORMED_JSON_VALUES, ids=lambda v: repr(v)[:40])
def test_g05_1_malformed_json_value_returns_false(tmp_path: Path, content: object) -> None:
    _, manifest = _one_file_manifest(tmp_path)
    _manifest_with(manifest, content)
    assert verify_backup_manifest(manifest) is False


@pytest.mark.parametrize("version", [2, True, "1", None, 1.0])
def test_g05_1_wrong_schema_version_returns_false(tmp_path: Path, version: object) -> None:
    _, manifest = _one_file_manifest(tmp_path)
    payload = _valid_payload(manifest)
    payload["schema_version"] = version
    _manifest_with(manifest, payload)
    assert verify_backup_manifest(manifest) is False


def test_g05_1_missing_schema_version_returns_false(tmp_path: Path) -> None:
    _, manifest = _one_file_manifest(tmp_path)
    payload = _valid_payload(manifest)
    del payload["schema_version"]
    _manifest_with(manifest, payload)
    assert verify_backup_manifest(manifest) is False


_MALFORMED_BYTES: list[bytes] = [
    b"\xff",
    b"",
    json.dumps({"schema_version": 1, "entries": []}).encode("utf-16"),
    b"[" * 100_000,
]


@pytest.mark.parametrize("raw", _MALFORMED_BYTES, ids=["invalid_utf8", "empty", "utf16", "deep_nesting"])
def test_g05_2_malformed_bytes_return_false(tmp_path: Path, raw: bytes) -> None:
    _, manifest = _one_file_manifest(tmp_path)
    manifest.manifest_path.write_bytes(raw)
    assert verify_backup_manifest(manifest) is False


def test_g05_3_valid_manifest_is_true_and_each_tamper_is_false(tmp_path: Path) -> None:
    source, manifest = _one_file_manifest(tmp_path, payload=b"1")
    assert verify_backup_manifest(manifest) is True
    original_manifest_bytes = manifest.manifest_path.read_bytes()
    entry = manifest.entries[0]

    # bytes_copied: true equals 1 in Python; the type is checked too
    payload = _valid_payload(manifest)
    payload["entries"][0]["bytes_copied"] = True  # type: ignore[index]
    _manifest_with(manifest, payload)
    assert verify_backup_manifest(manifest) is False
    manifest.manifest_path.write_bytes(original_manifest_bytes)
    assert verify_backup_manifest(manifest) is True

    # one entry more or one less than the manifest on disk
    extra = dataclasses.replace(manifest, entries=(entry, entry))
    assert verify_backup_manifest(extra) is False
    fewer = dataclasses.replace(manifest, entries=())
    assert verify_backup_manifest(fewer) is False

    # one flipped byte in the backup file
    entry.backup_path.write_bytes(b"2")
    assert verify_backup_manifest(manifest) is False
    entry.backup_path.write_bytes(b"1")
    assert verify_backup_manifest(manifest) is True

    # a deleted backup file
    entry.backup_path.unlink()
    assert verify_backup_manifest(manifest) is False
    entry.backup_path.write_bytes(b"1")

    # a deleted manifest
    manifest.manifest_path.unlink()
    assert verify_backup_manifest(manifest) is False
    assert source.read_bytes() == b"1"


@pytest.mark.parametrize(
    "content", _MALFORMED_JSON_VALUES + [{"schema_version": 2, "entries": []}], ids=lambda v: repr(v)[:40]
)
def test_g05_4_restore_of_malformed_manifest_raises_and_changes_nothing(
    tmp_path: Path, content: object
) -> None:
    source, manifest = _one_file_manifest(tmp_path)
    source.write_bytes(b"changed after the backup")
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    _manifest_with(manifest, content)
    with pytest.raises(OSError, match="invalid backup manifest"):
        restore_backup_manifest(manifest)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("raw", _MALFORMED_BYTES, ids=["invalid_utf8", "empty", "utf16", "deep_nesting"])
def test_g05_4_restore_of_malformed_bytes_raises_and_changes_nothing(tmp_path: Path, raw: bytes) -> None:
    source, manifest = _one_file_manifest(tmp_path)
    source.write_bytes(b"changed after the backup")
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    manifest.manifest_path.write_bytes(raw)
    with pytest.raises(OSError, match="invalid backup manifest"):
        restore_backup_manifest(manifest)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


# --------------------------------------------------------------------------------------
# T-G06: migration state must agree with the registry and the schema markers
# --------------------------------------------------------------------------------------

_NAMES = {
    1: "provider_identity_evidence_v1",
    2: "official_documents_v1",
    3: "universe_watchlists_v1",
    4: "history_changes_v1",
}


def _full_state_context(tmp_path: Path) -> MigrationContext:
    context = MigrationContext(root=tmp_path, backup_root=tmp_path / "backups")
    assert run_migrations(context).applied_versions == (1, 2, 3, 4)
    return context


def _write_state(context: MigrationContext, schema_version: int, applied: list[object]) -> bytes:
    payload = json.dumps({"schema_version": schema_version, "applied": applied}).encode("utf-8")
    context.state_path.write_bytes(payload)
    return payload


def _entry(version: int, name: str | None = None, **extra: object) -> dict[str, object]:
    return {"version": version, "name": name or _NAMES[version], **extra}


def _snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_g06_1_empty_history_at_schema_4_is_rejected(tmp_path: Path) -> None:
    context = MigrationContext(root=tmp_path, backup_root=tmp_path / "backups")
    context.state_path.parent.mkdir(parents=True)
    raw = _write_state(context, 4, [])
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError, match="history does not match"):
        run_migrations(context)
    assert context.state_path.read_bytes() == raw
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "schema_version, applied",
    [
        (3, [_entry(1), _entry(1), _entry(2)]),
        (3, [_entry(1), _entry(3), _entry(3)]),
        (3, [_entry(1), _entry(3)]),
        (2, [_entry(2), _entry(1)]),
        (2, [_entry(1), _entry(2, "wrong_name")]),
        (2, [_entry(1), "official_documents_v1"]),
        (2, [_entry(1), {"version": True, "name": _NAMES[2]}]),
        (2, [_entry(1), _entry(2), _entry(3)]),
        (1, [_entry(1), _entry(2)]),
    ],
    ids=["twice", "twice_late", "v2_absent", "order", "wrong_name", "string_entry", "bool_version", "one_more", "one_more_b"],
)
def test_g06_2_mismatched_history_raises(tmp_path: Path, schema_version: int, applied: list[object]) -> None:
    context = _full_state_context(tmp_path)
    raw = _write_state(context, schema_version, applied)
    with pytest.raises(ValueError, match="history does not match"):
        run_migrations(context)
    assert context.state_path.read_bytes() == raw


def test_g06_3_marker_deleted_mismatched_or_not_json_raises(tmp_path: Path) -> None:
    context = _full_state_context(tmp_path)
    marker = context.metadata_root / f"{_NAMES[2]}.json"
    original = marker.read_bytes()
    state_bytes = context.state_path.read_bytes()

    marker.unlink()
    with pytest.raises(ValueError, match="schema marker"):
        run_migrations(context)

    marker.write_text(json.dumps({"schema_version": 9, "name": _NAMES[2]}), encoding="utf-8")
    with pytest.raises(ValueError, match="schema marker"):
        run_migrations(context)

    marker.write_text(json.dumps({"schema_version": 2, "name": "other"}), encoding="utf-8")
    with pytest.raises(ValueError, match="schema marker"):
        run_migrations(context)

    marker.write_text("not json", encoding="utf-8")
    with pytest.raises(ValueError, match="schema marker"):
        run_migrations(context)

    assert context.state_path.read_bytes() == state_bytes
    marker.write_bytes(original)
    assert run_migrations(context).applied_versions == ()


def test_g06_4_valid_states_pass(tmp_path: Path) -> None:
    context = _full_state_context(tmp_path)
    report = run_migrations(context)
    assert (report.applied_versions, report.current_version, report.backup_manifest) == ((), 4, None)

    # extra keys of an entry are free
    state = json.loads(context.state_path.read_text(encoding="utf-8"))
    assert "applied_at" in state["applied"][0]

    # schema 2 with two entries and two markers: versions 3 and 4 are applied
    for version in (3, 4):
        (context.metadata_root / f"{_NAMES[version]}.json").unlink()
    _write_state(context, 2, [_entry(1, applied_at="x"), _entry(2)])
    assert run_migrations(context).applied_versions == (3, 4)

    # no state file: all four are applied
    context.state_path.unlink()
    assert run_migrations(context).applied_versions == (1, 2, 3, 4)


@pytest.mark.parametrize("versions", [(1, 1), (2, 1)])
def test_g06_5_registry_must_be_unique_and_ascending(tmp_path: Path, monkeypatch, versions: tuple[int, int]) -> None:
    context = MigrationContext(root=tmp_path, backup_root=tmp_path / "backups")
    monkeypatch.setattr(
        migrations,
        "MIGRATIONS",
        tuple(Migration(v, f"m{i}", lambda _ctx: None) for i, v in enumerate(versions)),
    )
    with pytest.raises(ValueError, match="registry"):
        run_migrations(context)
