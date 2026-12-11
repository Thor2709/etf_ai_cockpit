"""Remediation burst 2026-12-09, lane WP28: T-L11 (declare and pin scipy; name every workflow action by its commit)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
_USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)", re.MULTILINE)


def _pin(path: str, name: str) -> str | None:
    for line in (ROOT / path).read_text(encoding="utf-8").splitlines():
        match = re.match(rf"^{re.escape(name)}==([^\s;#]+)", line)
        if match:
            return match.group(1)
    return None


def test_L11_1_scipy_is_declared_and_pinned_to_the_quant_pin() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    names = [re.split(r"[<>=!~\[;\s]", dependency, maxsplit=1)[0].lower() for dependency in project["dependencies"]]
    assert "scipy" in names
    release = (ROOT / "requirements-release.txt").read_text(encoding="utf-8").splitlines()
    assert len([line for line in release if re.match(r"^scipy==", line)]) == 1
    quant_pin = _pin("requirements-quant.txt", "scipy")
    assert quant_pin is not None
    assert _pin("requirements-release.txt", "scipy") == quant_pin


def test_L11_2_every_workflow_action_is_named_by_its_commit() -> None:
    uses = [(path.name, ref) for path in WORKFLOWS for ref in _USES.findall(path.read_text(encoding="utf-8"))]
    assert len(uses) >= 17
    for name, ref in uses:
        assert not re.search(r"@v\d", ref), (name, ref)
        assert re.fullmatch(r"[^@\s]+@[0-9a-f]{40}", ref), (name, ref)


def test_L11_3_installer_pins_and_lint_steps_stay_as_they_are() -> None:
    # Policy pin of AUD-038.c and .d (H-41: no change).
    installs = []
    for path in WORKFLOWS:
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.search(r"pip install (uv|maturin)\b", line):
                installs.append((path.name, line.strip()))
    assert installs
    for name, line in installs:
        assert re.search(r"pip install (uv|maturin)==\d+(\.\d+)+\b", line), (name, line)
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "release-gate.yml").read_text(encoding="utf-8"))["jobs"]
    for tool in ("ruff check", "mypy"):
        with_tool = [
            name
            for name, job in jobs.items()
            if any(tool in str(step.get("run", "")) for step in job.get("steps", []))
        ]
        assert len(with_tool) == 2, (tool, with_tool)
