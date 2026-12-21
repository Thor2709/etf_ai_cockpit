"""A filer that moved to a new CIK (holding-company reorganisation) keeps its history from the predecessor CIK."""

from __future__ import annotations

from etf_cockpit.data import stock_fundamentals as store
from etf_cockpit.data.sec_edgar_provider import fetch_stock_fundamentals


def _fact(start: str, end: str, value: float, filed: str) -> dict[str, object]:
    return {"start": start, "end": end, "val": value, "filed": filed, "form": "10-Q"}


def _payload(*facts: dict[str, object]) -> dict[str, object]:
    return {"entityName": "T", "facts": {"us-gaap": {"Revenues": {"units": {"USD": list(facts)}}}, "dei": {}}}


OLD = _payload(_fact("2026-01-01", "2026-03-31", 100.0, "2026-05-01"))
NEW = _payload(_fact("2026-01-01", "2026-06-30", 210.0, "2026-08-03"), _fact("2026-04-01", "2026-06-30", 110.0, "2026-08-03"))


def test_successor_cik_reads_the_predecessor_history_before_parsing() -> None:
    config = store.load_stock_config()
    config = {**config, "sources": {**config["sources"], "sec_predecessor_ciks": {"0002115436": ["0000034088"]}}}
    urls: list[str] = []

    def fetch(url: str, agent: str) -> dict[str, object]:
        urls.append(url)
        return OLD if "CIK0000034088" in url else NEW

    result = fetch_stock_fundamentals("2115436", config, user_agent="test", fetch=fetch, sleep=lambda _s: None)
    quarters = {row["period_end"]: row.get("revenue") for row in result.rows if row.get("period_type") == "Q"}
    assert quarters == {"2026-03-31": 100.0, "2026-06-30": 110.0}
    assert len(urls) == 2
    assert all(str(row.get("source_ref", "")).startswith(("sec_edgar:CIK0002115436", "https://")) for row in result.rows)
