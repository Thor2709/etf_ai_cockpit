"""Refresh normal-stock fundamentals from free sources (SEC EDGAR when configured, then yfinance).

Usage: python scripts/refresh_stock_fundamentals.py [--root PATH] [--ids A,B]
Read-only fetches; writes data/clean/stock_*.parquet under the chosen root. The SEC evidence refresh (Form 4,
8-K, 10-K) is parked (OD-8: only the UI stock page reads it, so it shows "not refreshed"); SEC companyfacts still
refresh in the fundamentals step.
A full run (no --ids, no --sources) then refreshes the ETF reference data; its errors never change the exit code.
Exit code 1 when too many fetches of one source failed: the rows are stored, but the weekly job does not mark the week done.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=os.environ.get("ETF_COCKPIT_ROOT"), help="data root (defaults to ETF_COCKPIT_ROOT)")
    parser.add_argument("--ids", default="", help="comma separated instrument ids (default: all normal stocks)")
    parser.add_argument(
        "--sources",
        default="",
        help="comma separated subset of the configured source chain, e.g. sec_edgar (default: the whole chain). "
        "A point-in-time history backfill uses sec_edgar only: yfinance statements are restated and dated at fetch time.",
    )
    args = parser.parse_args()
    if args.root:
        os.environ["ETF_COCKPIT_ROOT"] = str(Path(args.root).resolve())
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from etf_cockpit.application.stock_service import refresh_universe_stock_fundamentals
    from etf_cockpit.core.config import load_config

    config = load_config()
    only = {item.strip() for item in args.ids.split(",") if item.strip()} or None
    chain = [item.strip() for item in args.sources.split(",") if item.strip()] or None
    try:  # each CIK's companyfacts is downloaded once per run
        from etf_cockpit.application.sec_evidence_refresh import sec_provider

        provider = sec_provider(reuse_companyfacts=True)
    except Exception:  # no valid SEC User-Agent (or the SEC module fails): the stock refresh keeps its own path and reason
        provider = None
    report = refresh_universe_stock_fundamentals(config, only_ids=only, progress=print, chain=chain, sec_provider=provider)
    print(f"rows added: {report.rows_added}; instruments without data: {len(report.failures)}")
    for key, reason in report.failures.items():
        print(f"  {key}: {reason}")
    if report.statements_rule:
        print(report.statements_rule)
    if report.heavy_failure:
        print(f"refresh not complete, run it again: {report.heavy_failure}")
    if provider is not None and (chain is None or "sec_edgar" in chain):
        try:  # fix 5: the balance-sheet face of each new 10-K / 10-Q, read once (its errors never change the exit code)
            from datetime import date, timedelta

            from etf_cockpit.data.sec_balance_face import cik_targets, refresh_balance_faces

            added = refresh_balance_faces(provider, cik_targets(only_ids=only), since=date.today() - timedelta(days=400), progress=print)
            print(f"balance-sheet face rows added: {added}")
            from etf_cockpit.data.sec_balance_face import refresh_cover_shares
            from etf_cockpit.data.stock_fundamentals import load_stock_config

            terms = (load_stock_config().get("sources", {}) or {}).get("share_class_terms") or {}
            added = refresh_cover_shares(provider, cik_targets(only_ids=only), terms, since=date.today() - timedelta(days=400))
            print(f"per-class cover share rows added: {added}")
        except Exception as exc:
            print(f"balance-sheet faces not refreshed: {type(exc).__name__}: {str(exc)[:160]}")
    if only is None and chain is None:
        try:
            from etf_cockpit.application.data_service import DataService

            for message in DataService(config).refresh_reference_data():
                print(message)
        except Exception as exc:  # the stock refresh above already ran: keep its exit code
            print(f"ETF reference data refresh unavailable: {type(exc).__name__}: {exc}")
    return 1 if report.heavy_failure else 0


if __name__ == "__main__":
    raise SystemExit(main())
