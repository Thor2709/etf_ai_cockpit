"""Fail-closed boundaries shared by the local data pipeline commands."""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path


def require_cached_inputs(*paths: Path) -> None:
    """Require real cached inputs before a loader can initialise sample data (a file, or a price month store)."""
    from etf_cockpit.data.duckdb_store import price_store_digest

    for path in paths:
        if not (path.is_file() or price_store_digest(path) is not None):
            raise ValueError(f"Cached input unavailable: {path}. Import or refresh real data first.")


def run_cli(main: Callable[[], int], *, record_paper_bots: bool = False) -> int:
    """Reject invalid roots; with ``record_paper_bots`` record decisions after a successful full pipeline run."""
    try:
        explicit_root = os.getenv("ETF_COCKPIT_ROOT")
        recorder_root = None
        if explicit_root:
            recorder_root = Path(explicit_root).expanduser().resolve()
            if not (recorder_root / "configs" / "universe.yaml").is_file() or not (recorder_root / "data").is_dir():
                raise ValueError(
                    f"Invalid ETF_COCKPIT_ROOT: {recorder_root}. Expected an application root "
                    "containing configs/universe.yaml and data/."
                )
        if record_paper_bots:
            from etf_cockpit.application.data_readiness import paper_bot_readiness_failure

            today = datetime.now(timezone.utc).date()
            readiness_failure = paper_bot_readiness_failure(recorder_root, today, today)
            if readiness_failure is not None:
                print(f"Pipeline paper bots blocked:\n{readiness_failure}")
                return 1
        result = main()
        if result == 0 and record_paper_bots:
            try:
                from etf_cockpit.portfolio.paper_bots import run_paper_bots

                paper_result = run_paper_bots(datetime.now(timezone.utc), root=recorder_root)
                for warning in paper_result.warnings:
                    print(f"Paper bots warning: {warning}")
                if paper_result.status != "available":
                    print(
                        "Paper bots "
                        + paper_result.status
                        + ": "
                        + (paper_result.reason or "one or more decision records are unavailable.")
                    )
                    return 1
                from etf_cockpit.portfolio.paper_bots_execution import run_paper_bot_execution

                execution_result = run_paper_bot_execution(datetime.now(timezone.utc), root=recorder_root)
                for warning in execution_result.warnings:
                    print(f"Paper bot execution warning: {warning}")
                if execution_result.status != "available":
                    print(
                        "Paper bot execution "
                        + execution_result.status
                        + ": "
                        + (execution_result.reason or "one or more executions are unavailable.")
                    )
                    return 1
            except Exception as exc:
                print(f"Paper bots unavailable: {type(exc).__name__}.")
                return 1
        return result
    except (OSError, ValueError, KeyError) as exc:
        from etf_cockpit.core.session_log import redact_text

        print(f"Pipeline unavailable: {redact_text(str(exc))}")
        return 1
