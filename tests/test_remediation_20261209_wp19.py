from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from etf_cockpit.application import daily_paper


def _allocate_too_much() -> None:
    raise MemoryError("x")


def test_j11_3_failed_stage_keeps_its_traceback(monkeypatch, tmp_path: Path) -> None:
    with pytest.raises(daily_paper._StageFailure) as caught:
        daily_paper._call("rescore", _allocate_too_much)
    failure = caught.value
    assert failure.reason == "MemoryError: x"  # the status line stays one line
    assert "Traceback (most recent call last)" in failure.traceback_text
    assert "_allocate_too_much" in failure.traceback_text

    monkeypatch.setattr(daily_paper, "_paper_stages", lambda *_args: "complete")
    monkeypatch.setattr(daily_paper, "_refresh", lambda _root: (SimpleNamespace(), "refreshed"))
    monkeypatch.setattr(daily_paper, "_rescore", lambda _session: _allocate_too_much())
    result = daily_paper.run_daily_paper(tmp_path)
    assert result.stage == "rescore" and result.details["error"] == "MemoryError: x"
    assert "Traceback (most recent call last)" in result.details["traceback"]
    assert "_allocate_too_much" in result.details["traceback"]
