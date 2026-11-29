from __future__ import annotations

from pathlib import Path

import pytest

from etf_cockpit.core import atomic_io
from etf_cockpit.operations.recovery import recover_incomplete_transactions


def test_committed_group_cleanup_does_not_reflush_unchanged_destination_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "data" / "value.bin"
    destination.parent.mkdir(parents=True)
    flushed: list[Path] = []
    original_fsync_directory = atomic_io._fsync_directory

    def record_fsync(path: Path) -> None:
        flushed.append(Path(path).resolve())
        original_fsync_directory(path)

    monkeypatch.setattr(atomic_io, "_fsync_directory", record_fsync)
    atomic_io.atomic_write_group(
        (atomic_io.AtomicWriteRequest(destination, b"new", lambda candidate: candidate.read_bytes()),)
    )
    # Marker create, stage create, commit rename, marker unlink: one flush per entry change.
    # The staged file was renamed at commit, so its cleanup changes nothing and needs no flush.
    assert flushed.count(destination.parent.resolve()) == 4
    assert destination.read_bytes() == b"new"


def test_recovery_cleanup_still_flushes_directory_of_missing_staged_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "data" / "value.bin"
    destination.parent.mkdir(parents=True)

    def interrupt(state: str, _journal: Path) -> None:
        if state == "cleaned":
            raise atomic_io.AtomicWriteInterrupted(state)

    with pytest.raises(atomic_io.AtomicWriteInterrupted):
        atomic_io.atomic_write_group(
            (atomic_io.AtomicWriteRequest(destination, b"new", lambda candidate: candidate.read_bytes()),),
            lifecycle_hook=interrupt,
        )
    flushed: list[Path] = []
    original_fsync_directory = atomic_io._fsync_directory

    def record_fsync(path: Path) -> None:
        flushed.append(Path(path).resolve())
        original_fsync_directory(path)

    monkeypatch.setattr(atomic_io, "_fsync_directory", record_fsync)
    result = recover_incomplete_transactions(tmp_path, event_path=tmp_path / "events.json")[0]
    assert result.state == "committed"
    # A crash may have hit between a staged unlink and its flush: recovery re-flushes (staged path + marker).
    assert flushed.count(destination.parent.resolve()) == 2
