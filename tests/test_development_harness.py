"""The standard packaged test collection must exercise the offline V2/AGY harness."""
import os
from pathlib import Path
import subprocess
import sys


def test_packaged_collection_includes_offline_harness() -> None:
    root = Path(__file__).resolve().parents[1]
    # agy_delegate refuses GIT_* overrides except GIT_PAGER; agent shells may set GIT_EDITOR.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_") or key == "GIT_PAGER"}
    result = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "docs/codex-config", "-p", "test_*.py", "-v"],
        cwd=root, env=env, capture_output=True, text=True, timeout=180, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
