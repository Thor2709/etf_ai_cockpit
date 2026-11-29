from __future__ import annotations

import shutil
from pathlib import Path

import pytest

import conftest


def test_seed_key_follows_the_snapshot_builder_import_closure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for directory in ("src", "configs"):  # a copy: the real files stay unchanged
        shutil.copytree(conftest.ROOT / directory, tmp_path / directory, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.setattr(conftest, "ROOT", tmp_path)
    monkeypatch.setattr(conftest, "_tracked_files", lambda _dirs: [])
    package = tmp_path / "src" / "etf_cockpit"

    def edit(relative: str) -> str:
        with (package / relative).open("a", encoding="utf-8") as handle:
            handle.write("\n# probe\n")
        return conftest._seed_key()

    key = conftest._seed_key()
    assert edit("application/rank_validation_service.py") == key  # outside the closure: the seed is kept
    assert edit("application/snapshot_builder.py") != key


def test_code_digest_ignores_crlf_checkouts(tmp_path: Path) -> None:
    from etf_cockpit.core.code_digest import code_digest

    sources = {"__init__.py": "", "a.py": "from etf_cockpit import b\n\nVALUE = b.VALUE\n", "b.py": "VALUE = 1\n"}
    digests = []
    for name, newline in (("lf", "\n"), ("crlf", "\r\n")):  # core.autocrlf=true checks the same tree out with CRLF
        package = tmp_path / name / "etf_cockpit"
        package.mkdir(parents=True)
        for file, text in sources.items():
            (package / file).write_bytes(text.replace("\n", newline).encode("utf-8"))
        digests.append(code_digest(package, "etf_cockpit.a"))
    assert digests[0] == digests[1]
