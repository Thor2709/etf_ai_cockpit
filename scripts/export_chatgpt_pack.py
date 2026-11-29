from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for candidate in (ROOT / "src", ROOT / "app" / "src"):
    if candidate.exists():
        sys.path.insert(0, str(candidate))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default="latest")
    parser.parse_args()
    from etf_cockpit.application.chatgpt_review import ChatGPTBridge  # after parse_args: --help stays fast
    from etf_cockpit.application.snapshot_builder import build_snapshot

    snapshot = build_snapshot()
    path = ChatGPTBridge(snapshot.config).export_review_pack(
        snapshot.data_report.as_of_date,
        snapshot.holdings,
        snapshot.features,
        snapshot.signals,
        snapshot.backtest,
    )
    print(path)


if __name__ == "__main__":
    main()
