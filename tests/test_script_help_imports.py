from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_PROBE = """
import runpy, sys
script, heavy = sys.argv[1], sys.argv[2]
sys.argv = [script, "--help"]
try:
    runpy.run_path(script, run_name="__main__")
except SystemExit as exit_:
    assert exit_.code in (0, None), exit_.code
print(heavy in sys.modules)
"""


@pytest.mark.parametrize(
    ("script", "heavy"),
    [
        ("render_ui_pages.py", "etf_cockpit.app.router"),
        ("export_chatgpt_pack.py", "etf_cockpit.application.chatgpt_review"),
        ("import_chatgpt_audit.py", "etf_cockpit.application.chatgpt_review"),
    ],
)
def test_help_does_not_import_the_heavy_product_module(script: str, heavy: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, str(ROOT / "scripts" / script), heavy],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().splitlines()[-1] == "False"


_OFFLINE_HELP = """
import runpy, socket, sys, urllib.request

def _no_network(*_args, **_kwargs):
    raise OSError("network disabled in this test")

urllib.request.urlopen = _no_network
socket.create_connection = _no_network
script = sys.argv[1]
sys.argv = [script, "--help"]
try:
    runpy.run_path(script, run_name="__main__")
except SystemExit as exit_:
    sys.exit(exit_.code)
sys.exit(3)  # returned without exiting: --help ran the script body
"""


def test_capture_euronext_listing_help_exits_without_network_or_writes(tmp_path: Path) -> None:
    script = tmp_path / "scripts" / "capture_euronext_listing.py"  # a copy: PROJECT_ROOT is tmp_path, not the checkout
    script.parent.mkdir()
    script.write_bytes((ROOT / "scripts" / script.name).read_bytes())
    environment = {**os.environ, "ETF_COCKPIT_ROOT": str(tmp_path), "PYTHONPATH": str(ROOT / "src")}
    result = subprocess.run(
        [sys.executable, "-c", _OFFLINE_HELP, str(script)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, (result.stdout[-2000:], result.stderr[-2000:])
    assert "usage" in result.stdout.lower()
    assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")) == [
        "scripts",
        "scripts/capture_euronext_listing.py",
    ]
