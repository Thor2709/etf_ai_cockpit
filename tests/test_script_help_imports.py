from __future__ import annotations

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
