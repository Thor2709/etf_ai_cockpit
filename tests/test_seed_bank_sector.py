"""The seed universe's bank stock keeps sector Banks: that label routes it to the bank capital gate (PR #1291)."""

from __future__ import annotations

from pathlib import Path

import yaml


def test_ucg_seed_sector_is_banks() -> None:
    seed = yaml.safe_load((Path(__file__).resolve().parents[1] / "configs" / "universe.yaml").read_text(encoding="utf-8"))
    assert {row["id"]: row.get("sector") for row in seed["etfs"]}["UCG"] == "Banks"
