"""Remediation 2026-12-09, work package WP13: tasks T-G05, T-G06, T-G04, T-G03."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path

import pytest

from etf_cockpit.core.atomic_io import (
    BackupManifest,
    backup_paths,
    restore_backup_manifest,
    verify_backup_manifest,
)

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
