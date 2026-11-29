"""Session fixtures: the sample pipeline is built once per pytest run in a clock-frozen subprocess."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import conftest
import pytest

from refactor_parity._harness import CAPTURE_TIMEOUT_SECONDS, build_capture_root, remove_capture_root, run_capture


def _claim(claim: Path) -> bool:
    try:
        descriptor = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    os.write(descriptor, str(os.getpid()).encode("ascii"))
    os.close(descriptor)
    return True


def _publish(result: Path | None, payload: dict[str, object]) -> None:
    if result is not None:
        partial = result.with_suffix(".partial")
        partial.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(partial, result)


def _build(base: Path, now_offset_days: int, result: Path | None) -> dict[str, object]:
    """Run one capture in a private root and publish it (or its error) to ``result``; the root is removed."""

    work = Path(tempfile.mkdtemp(prefix="run_", dir=base))
    root = work / "root"
    try:
        build_capture_root(root)
        payload = run_capture(root, work / "capture.json", now_offset_days=now_offset_days)
    except BaseException as exc:
        _publish(result, {"capture_error": f"{type(exc).__name__}: {exc}"})
        raise
    finally:
        remove_capture_root(root)  # unlinks the junctions first: never follows a link into the checkout
        shutil.rmtree(work, ignore_errors=True)
    _publish(result, payload)
    return payload


def _capture(now_offset_days: int, other_needed: bool) -> Iterator[dict[str, object]]:
    # The root holds junctions/symlinks back into the checkout, so it lives in the REAL system temp (captured by
    # tests/conftest.py before it redirects TEMP into the checkout), never inside the checkout.
    base = Path(os.environ.get("ETF_COCKPIT_TEST_SYSTEM_TEMP") or tempfile.gettempdir()) / "etf_ai_cockpit_parity"
    base.mkdir(parents=True, exist_ok=True)
    result = None
    other = None
    run_uid = os.environ.get("PYTEST_XDIST_TESTRUNUID")
    if run_uid:
        # xdist gives every worker its own session fixtures. The workers of one run share one capture: the worker
        # that creates the claim file builds it, the others wait for the result file.
        shared = base / f"shared_{run_uid}"
        shared.mkdir(exist_ok=True)
        result = shared / f"capture_{now_offset_days}.json"
        claim = shared / f"capture_{now_offset_days}.claim"
        if not _claim(claim):
            deadline = time.monotonic() + CAPTURE_TIMEOUT_SECONDS + 300
            while not result.exists():
                builder = claim.read_text(encoding="ascii")  # empty until the builder has written its pid
                if time.monotonic() > deadline or (builder and not conftest._pid_alive(int(builder)) and not result.exists()):
                    raise AssertionError(f"shared capture {result} was not built: the building worker timed out or died") from None
                time.sleep(1)
            payload = json.loads(result.read_text(encoding="utf-8"))
            if "capture_error" in payload:
                raise AssertionError(f"shared capture failed in another worker: {payload['capture_error']}")
            yield payload
            return
        for stale in base.glob("shared_*"):  # left by runs of earlier days
            with contextlib.suppress(OSError):
                if time.time() - stale.stat().st_mtime > 86400:
                    shutil.rmtree(stale, ignore_errors=True)
        offset = _OTHER_OFFSET[now_offset_days]
        if other_needed and _claim(shared / f"capture_{offset}.claim"):
            # One worker runs the parity files: build the other capture at the same time; its fixture waits for it.
            def build_other() -> None:
                with contextlib.suppress(Exception):  # _build published the error for the waiting fixture
                    _build(base, offset, shared / f"capture_{offset}.json")

            other = threading.Thread(target=build_other)
            other.start()

    try:
        yield _build(base, now_offset_days, result)
    finally:
        if other is not None:
            other.join()  # its root is removed before the session ends


_OTHER_OFFSET = {0: 400, 400: 0}


def _needed(request: pytest.FixtureRequest, fixture: str) -> bool:
    return any(fixture in getattr(item, "fixturenames", ()) for item in request.session.items)


@pytest.fixture(scope="session")
def pipeline_capture(request: pytest.FixtureRequest) -> Iterator[dict[str, object]]:
    """Sections captured with the frozen clock (today 2026-09-30, now 2026-09-30T12:00Z)."""

    yield from _capture(0, _needed(request, "shifted_pipeline_capture"))


@pytest.fixture(scope="session")
def shifted_pipeline_capture(request: pytest.FixtureRequest) -> Iterator[dict[str, object]]:
    """Same pipeline with the frozen ``now`` moved +400 days and +7 hours (wall-clock independence check)."""

    yield from _capture(400, _needed(request, "pipeline_capture"))
