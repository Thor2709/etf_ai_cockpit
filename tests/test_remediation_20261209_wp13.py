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


# --------------------------------------------------------------------------------------
# T-G04: exclusive, journaled and restartable migration run; two-phase restore
# --------------------------------------------------------------------------------------

import os  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402

from etf_cockpit.core import atomic_io  # noqa: E402
from etf_cockpit.core.atomic_io import atomic_write_bytes  # noqa: E402


class _Crash(BaseException):
    """A process death: not an Exception, so no rollback code runs."""


def _no_validate(_path: Path) -> None:
    return None


class _Rig:
    """Two managed files A1, A2 (and an absent A3); migration 1 writes B1, B2; migration 2 is a hook."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.a1 = root / "managed" / "a1.txt"
        self.a2 = root / "managed" / "a2.txt"
        self.a3 = root / "managed" / "a3.txt"  # absent at the start
        self.a1.parent.mkdir(parents=True)
        self.a1.write_bytes(b"A1")
        self.a2.write_bytes(b"A2")
        self.context = MigrationContext(root, root / "backups", (self.a1, self.a2, self.a3))
        self.seen: list[dict[str, object]] = []
        self.hook_one = lambda: None
        self.hook_two = lambda: None
        monkeypatch.setattr(
            migrations,
            "MIGRATIONS",
            (Migration(1, "m1", self._m1), Migration(2, "m2", self._m2)),
        )

    def _m1(self, context: MigrationContext) -> None:
        self.seen.append(
            {
                "a1": self.a1.read_bytes(),
                "a2": self.a2.read_bytes(),
                "m1_marker": (context.metadata_root / "m1.json").exists(),
                "state": context.state_path.exists(),
            }
        )
        self.hook_one()
        atomic_write_bytes(self.a1, b"B1", _no_validate)
        atomic_write_bytes(self.a2, b"B2", _no_validate)
        migrations._write_schema_marker(context, 1, "m1")

    def _m2(self, context: MigrationContext) -> None:
        self.hook_two()
        migrations._write_schema_marker(context, 2, "m2")

    @property
    def markers(self) -> list[Path]:
        return sorted(self.root.rglob(".atomic-write-group.lock"))

    @property
    def journal(self) -> Path:
        return self.context.journal_path

    def stage_files(self) -> list[Path]:
        return sorted(self.root.rglob("*.group.tmp"))


def _fail_second() -> None:
    raise RuntimeError("boom")


def _swap_fault(monkeypatch: pytest.MonkeyPatch, target: Path, flag: dict[str, bool]) -> None:
    real = atomic_io._replace_single_destination_with_retry

    def fault(source: Path, destination: Path) -> None:
        if flag["on"] and Path(destination).resolve() == target.resolve():
            raise PermissionError("injected swap failure")
        real(source, destination)

    monkeypatch.setattr(atomic_io, "_replace_single_destination_with_retry", fault)


def test_g04_1_failed_second_swap_is_recorded_and_the_next_start_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = _Rig(tmp_path, monkeypatch)
    flag = {"on": False}
    _swap_fault(monkeypatch, rig.a2, flag)

    def second() -> None:
        flag["on"] = True
        raise RuntimeError("boom")

    rig.hook_two = second
    with pytest.raises(OSError, match="recovery also failed"):
        run_migrations(rig.context)
    assert json.loads(rig.journal.read_text(encoding="utf-8"))["state"] == "applying"
    assert rig.markers

    flag["on"] = False
    rig.hook_two = lambda: None
    report = run_migrations(rig.context)
    assert rig.seen[-1] == {"a1": b"A1", "a2": b"A2", "m1_marker": False, "state": False}
    assert report.applied_versions == (1, 2)
    assert not rig.journal.exists()
    assert not rig.markers


def test_g04_2_failure_in_prepare_changes_no_destination(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = _Rig(tmp_path, monkeypatch)
    real = atomic_io._stage_request
    state = {"on": False, "calls": 0}

    def fault(request, *, validate=True):  # type: ignore[no-untyped-def]
        if state["on"]:
            state["calls"] += 1
            if state["calls"] == 2:
                raise OSError("injected stage failure")
        return real(request, validate=validate)

    monkeypatch.setattr(atomic_io, "_stage_request", fault)

    def second() -> None:
        state["on"] = True
        raise RuntimeError("boom")

    rig.hook_two = second
    with pytest.raises(OSError, match="recovery also failed"):
        run_migrations(rig.context)
    assert (rig.a1.read_bytes(), rig.a2.read_bytes()) == (b"B1", b"B2")
    assert rig.stage_files() == []

    state["on"] = False
    rig.hook_two = lambda: None
    run_migrations(rig.context)
    assert rig.seen[-1]["a1"] == b"A1" and rig.seen[-1]["a2"] == b"A2"


def test_g04_3_crash_during_apply_is_recovered_at_the_next_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = _Rig(tmp_path, monkeypatch)

    def crash() -> None:
        raise _Crash()

    rig.hook_two = crash
    with pytest.raises(_Crash):
        run_migrations(rig.context)
    assert json.loads(rig.journal.read_text(encoding="utf-8"))["state"] == "applying"
    assert rig.markers
    assert (rig.context.metadata_root / "m1.json").is_file()

    rig.hook_two = lambda: None
    report = run_migrations(rig.context)
    assert rig.seen[-1] == {"a1": b"A1", "a2": b"A2", "m1_marker": False, "state": False}
    assert report.applied_versions == (1, 2)
    state = json.loads(rig.context.state_path.read_text(encoding="utf-8"))
    assert [item["version"] for item in state["applied"]] == [1, 2]
    assert not rig.journal.exists() and not rig.markers


def _clean_run_state(root: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    clean = _Rig(root, monkeypatch)
    run_migrations(clean.context)
    state = json.loads(clean.context.state_path.read_text(encoding="utf-8"))
    return {
        "schema_version": state["schema_version"],
        "applied": [(item["version"], item["name"]) for item in state["applied"]],
        "files": (clean.a1.read_bytes(), clean.a2.read_bytes()),
    }


def test_g04_4_crash_before_commit_rolls_back_and_applies_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = _Rig(tmp_path / "run", monkeypatch)
    real = migrations.atomic_write_json

    def crash_at_commit(path: Path, payload: object):  # type: ignore[no-untyped-def]
        if isinstance(payload, dict) and payload.get("state") == "committed":
            raise _Crash()
        return real(path, payload)

    monkeypatch.setattr(migrations, "atomic_write_json", crash_at_commit)
    with pytest.raises(_Crash):
        run_migrations(rig.context)
    assert rig.context.state_path.is_file()  # the state was written, the commit was not
    monkeypatch.setattr(migrations, "atomic_write_json", real)

    report = run_migrations(rig.context)
    assert rig.seen[-1] == {"a1": b"A1", "a2": b"A2", "m1_marker": False, "state": False}
    assert report.applied_versions == (1, 2)
    state = json.loads(rig.context.state_path.read_text(encoding="utf-8"))
    final = {
        "schema_version": state["schema_version"],
        "applied": [(item["version"], item["name"]) for item in state["applied"]],
        "files": (rig.a1.read_bytes(), rig.a2.read_bytes()),
    }
    assert final == _clean_run_state(tmp_path / "clean", monkeypatch)
    assert not rig.journal.exists() and not rig.markers


def test_g04_5_crash_after_commit_only_removes_markers_and_journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = _Rig(tmp_path, monkeypatch)
    real = migrations.atomic_write_json

    def crash_after_commit(path: Path, payload: object):  # type: ignore[no-untyped-def]
        result = real(path, payload)
        if isinstance(payload, dict) and payload.get("state") == "committed":
            raise _Crash()
        return result

    monkeypatch.setattr(migrations, "atomic_write_json", crash_after_commit)
    with pytest.raises(_Crash):
        run_migrations(rig.context)
    monkeypatch.setattr(migrations, "atomic_write_json", real)
    files = {p: p.read_bytes() for p in (rig.a1, rig.a2, rig.context.state_path)}
    calls = len(rig.seen)

    report = run_migrations(rig.context)
    assert (report.applied_versions, report.current_version, report.backup_manifest) == ((), 2, None)
    assert report.state_path == rig.context.state_path
    assert {p: p.read_bytes() for p in files} == files
    assert len(rig.seen) == calls
    assert not rig.journal.exists() and not rig.markers


_CHILD = """
import sys
from pathlib import Path
from etf_cockpit.core.atomic_io import AtomicWriteRequest, atomic_write_group, read_atomic_group

mode, path = sys.argv[1], Path(sys.argv[2])
try:
    if mode == "write":
        atomic_write_group([AtomicWriteRequest(path, b"x", lambda _p: None)])
    else:
        read_atomic_group([path])
    print("OK")
except TimeoutError:
    print("TIMEOUT")
"""


def _child(mode: str, path: Path) -> str:
    src = Path(migrations.__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": str(src), "CUDA_VISIBLE_DEVICES": "-1"}
    done = subprocess.run(
        [sys.executable, "-c", _CHILD, mode, str(path)],
        env={k: v for k, v in env.items()},
        capture_output=True,
        text=True,
        timeout=120,
    )
    return done.stdout.strip() or done.stderr.strip()[-300:]


def test_g04_6_group_writer_cannot_publish_during_a_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = _Rig(tmp_path, monkeypatch)
    during: list[object] = []

    def second() -> None:
        during.append(_child("write", rig.a3))
        during.append(rig.a3.exists())
        raise RuntimeError("boom")

    rig.hook_two = second
    with pytest.raises(RuntimeError, match="boom"):
        run_migrations(rig.context)
    assert during == ["TIMEOUT", False]
    assert _child("write", rig.a3) == "OK"
    assert rig.a3.read_bytes() == b"x"


def test_g04_7_markers_of_a_crash_block_group_callers_until_one_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = _Rig(tmp_path, monkeypatch)

    def crash() -> None:
        raise _Crash()

    rig.hook_two = crash
    with pytest.raises(_Crash):
        run_migrations(rig.context)
    assert _child("write", rig.a3) == "TIMEOUT"
    assert _child("read", rig.a1) == "TIMEOUT"
    rig.hook_two = lambda: None
    run_migrations(rig.context)
    assert _child("write", rig.a3) == "OK"
    assert _child("read", rig.a1) == "OK"


def test_g04_8_nothing_pending_makes_no_journal_marker_guard_or_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = _Rig(tmp_path, monkeypatch)
    run_migrations(rig.context)

    def listing() -> set[str]:
        return {p.relative_to(tmp_path).as_posix() + ("/" if p.is_dir() else "") for p in tmp_path.rglob("*")}

    before = listing()
    contents = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    report = run_migrations(rig.context)
    assert report.applied_versions == ()
    assert listing() == before
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == contents


def test_g04_9_restore_alone_skips_equal_files_and_is_restartable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = [tmp_path / "d" / f"f{i}.txt" for i in (1, 2, 3)]
    files[0].parent.mkdir()
    for index, path in enumerate(files, start=1):
        path.write_bytes(f"old{index}".encode())
    manifest = backup_paths(files, tmp_path / "backups")

    files[0].write_bytes(b"new1")
    files[2].unlink()
    unchanged_mtime = files[1].stat().st_mtime_ns
    restore_backup_manifest(manifest)
    assert [p.read_bytes() for p in files] == [b"old1", b"old2", b"old3"]
    assert files[1].stat().st_mtime_ns == unchanged_mtime
    assert list(tmp_path.rglob("*.group.tmp")) == []

    files[0].write_bytes(b"new1")
    files[1].write_bytes(b"new2")
    flag = {"on": True}
    _swap_fault(monkeypatch, files[1], flag)
    with pytest.raises(PermissionError):
        restore_backup_manifest(manifest)
    assert files[0].read_bytes() == b"old1"
    assert files[1].read_bytes() == b"new2"
    assert list(tmp_path.rglob("*.group.tmp")) == []
    flag["on"] = False
    restore_backup_manifest(manifest)
    assert [p.read_bytes() for p in files] == [b"old1", b"old2", b"old3"]


# --------------------------------------------------------------------------------------
# T-G03: parity capture excludes one exact file and pins the exclusion list
# --------------------------------------------------------------------------------------

_TRACKED_COPY = "data/universe/universe_store.json"
_REPO_ROOT = Path(__file__).resolve().parents[1]


def _persisted_section(root: Path) -> dict[str, object]:
    from refactor_parity._capture import persisted_schema_section

    return persisted_schema_section(root)


def _universe_tree(root: Path) -> None:
    universe = root / "data" / "universe"
    (universe / "sub").mkdir(parents=True)
    (universe / "universe_store.json").write_text('{"schema_version": 3}', encoding="utf-8")
    (universe / "extra.json").write_text('{"a": 1}', encoding="utf-8")
    (universe / "membership_history.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (universe / "sub" / "x.json").write_text('{"x": 1}', encoding="utf-8")


def test_g03_1_only_the_exact_tracked_copy_is_excluded(tmp_path: Path) -> None:
    _universe_tree(tmp_path)
    files = set(_persisted_section(tmp_path)["files"])  # type: ignore[arg-type]
    assert files == {
        "data/universe/extra.json",
        "data/universe/membership_history.csv",
        "data/universe/sub/x.json",
    }


def test_g03_2_the_exclusion_is_a_path_not_a_name(tmp_path: Path) -> None:
    other = tmp_path / "data" / "other"
    other.mkdir(parents=True)
    (other / "universe_store.json").write_text('{"schema_version": 3}', encoding="utf-8")
    assert "data/other/universe_store.json" in _persisted_section(tmp_path)["files"]  # type: ignore[operator]


def test_g03_3_a_new_key_in_a_sibling_file_changes_the_section(tmp_path: Path) -> None:
    _universe_tree(tmp_path)
    before = _persisted_section(tmp_path)
    (tmp_path / "data" / "universe" / "extra.json").write_text('{"a": 1, "b": 2}', encoding="utf-8")
    assert _persisted_section(tmp_path) != before


def test_g03_4_the_committed_golden_pins_the_exclusion_list() -> None:
    golden = json.loads(
        (_REPO_ROOT / "tests" / "fixtures" / "refactor_parity" / "persisted_schema.json").read_text(encoding="utf-8")
    )
    assert golden["excluded_files"] == [_TRACKED_COPY]
    assert not [key for key in golden["files"] if key.startswith("data/universe/")]


def test_g03_5_the_tracked_copy_has_the_pinned_structure() -> None:
    payload = json.loads((_REPO_ROOT / _TRACKED_COPY).read_text(encoding="utf-8"))
    # T-G03 (root decision 2026-12-10): writer emits policy_profiles; SPEC count of 4 is wrong
    assert set(payload) == {
        "schema_version",
        "revision",
        "allow_cross_tier_duplicates",
        "records",
        "policy_profiles",
    }
    assert payload["schema_version"] == 3
    assert isinstance(payload["records"], list) and payload["records"]


# --------------------------------------------------------------------------------------
# T-J11a: free-space check before a group write
# --------------------------------------------------------------------------------------

_HEADROOM = 64 * 1024 * 1024


def _fake_free(monkeypatch: pytest.MonkeyPatch, free: int) -> None:
    import collections
    import shutil

    usage = collections.namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: usage(10**12, 0, free))


def _group_requests(paths: list[Path]) -> list:
    from etf_cockpit.core.atomic_io import AtomicWriteRequest

    return [AtomicWriteRequest(path, b"n" * 100, lambda _p: None) for path in paths]


def test_j11_1_group_write_checks_free_space_for_new_old_and_headroom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    from etf_cockpit.core.atomic_io import atomic_write_group

    paths = [tmp_path / "a.bin", tmp_path / "b.bin"]
    for path in paths:
        path.write_bytes(b"o" * 80)
    need = 2 * 100 + 2 * 80 + _HEADROOM
    assert need == 67_109_224
    _fake_free(monkeypatch, need - 1)
    with pytest.raises(OSError) as raised:
        atomic_write_group(_group_requests(paths))
    assert raised.value.errno == errno.ENOSPC
    assert str(need) in str(raised.value) and str(need - 1) in str(raised.value)
    assert [p.read_bytes() for p in paths] == [b"o" * 80, b"o" * 80]
    assert not (tmp_path / ".atomic-transactions").exists()
    # the group guard is a lock file that stays; nothing is staged
    assert sorted(p.name for p in tmp_path.iterdir() if p.name != ".atomic-write-group.guard") == ["a.bin", "b.bin"]
    _fake_free(monkeypatch, need)
    atomic_write_group(_group_requests(paths))
    assert [p.read_bytes() for p in paths] == [b"n" * 100, b"n" * 100]


def test_j11_2_a_new_destination_has_no_old_size_term(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    from etf_cockpit.core.atomic_io import atomic_write_group

    paths = [tmp_path / "a.bin", tmp_path / "b.bin"]
    need = 2 * 100 + _HEADROOM
    _fake_free(monkeypatch, need - 1)
    with pytest.raises(OSError) as raised:
        atomic_write_group(_group_requests(paths))
    assert raised.value.errno == errno.ENOSPC
    assert not (tmp_path / ".atomic-transactions").exists()
    assert not any(path.exists() for path in paths)
    _fake_free(monkeypatch, need)
    atomic_write_group(_group_requests(paths))
    assert all(path.read_bytes() == b"n" * 100 for path in paths)


# --------------------------------------------------------------------------------------
# T-L14: parity capture pins the exclusion of the migration markers
# --------------------------------------------------------------------------------------


def test_l14_1_schema_version_marker_folders_are_excluded(tmp_path: Path) -> None:
    # T-L14 (X-17): migration markers are run state, not schema; the exclusion is pinned.
    for relative in ("data/.schema_versions/a.json", "data/x/.schema_versions/b.json", "data/x/c.json"):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('{"k": 1}', encoding="utf-8")
    assert set(_persisted_section(tmp_path)["files"]) == {"data/x/c.json"}  # type: ignore[arg-type]
