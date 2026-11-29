from __future__ import annotations

from pathlib import Path

import pytest

from etf_cockpit.core import atomic_io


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
