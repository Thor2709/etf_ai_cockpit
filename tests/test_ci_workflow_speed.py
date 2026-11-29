from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from scripts.supply_chain_scan import policy_locks

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "release-gate.yml"

STEPS_AFTER_PROFILE = [
    "Verify protected environment",
    "Run lint and typing gates",
    "Run protected release gate",
    "Publish failure digest",
    "Upload release evidence",
]


def _jobs() -> dict[str, Any]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]


def _names(job: dict[str, Any]) -> list[str]:
    return [step["name"] for step in job["steps"]]


def test_install_runs_before_isolated_profile_and_profile_keeps_pip_cache_dir() -> None:
    job = _jobs()["release-gate"]
    names = _names(job)
    install = names.index("Install pinned release environment")
    profile = names.index("Configure isolated user profile")
    assert install < profile
    assert "PIP_CACHE_DIR=" in job["steps"][profile]["run"]


def test_release_gate_needs_only_classifier() -> None:
    assert _jobs()["release-gate"]["needs"] == ["classifier"]


def test_validation_summary_still_requires_all_evidence_jobs() -> None:
    needs = _jobs()["validation-summary"]["needs"]
    for job in ("classifier", "preflight", "supply-chain", "release-gate"):
        assert job in needs


def test_release_gate_steps_after_profile_are_unchanged() -> None:
    names = _names(_jobs()["release-gate"])
    assert names[names.index("Configure isolated user profile") + 1 :] == STEPS_AFTER_PROFILE


def test_release_gate_has_no_defender_trial_step() -> None:
    # Real-time protection was off in 18 of 18 Windows jobs of two runs, so the trial never excluded anything.
    assert not [name for name in _names(_jobs()["release-gate"]) if "Defender" in name]


def test_workflow_never_adds_defender_exclusions() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "Get-MpComputerStatus" not in text
    assert "Add-MpPreference" not in text


def test_workflow_never_disables_defender_monitoring() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "DisableRealtimeMonitoring" not in text
    assert "Set-MpPreference" not in text


def test_no_other_job_touches_defender_preferences() -> None:
    for name, job in _jobs().items():
        if name != "release-gate":
            assert "MpPreference" not in str(job), name


def test_preflight_never_repeats_the_ci_test_run() -> None:
    steps = {step["name"]: step for step in _jobs()["preflight"]["steps"]}
    step = steps["Product and protected preflight"]
    run = step["run"]
    flag = "--tests-covered-by-release-gate"

    # The release-gate shards or the focused-tests job always run the tests (validation-summary
    # requires one of them), so preflight delegates its focused pytest run on every event.
    assert "env" not in step
    assert [line.strip() for line in run.splitlines() if "python scripts/validate_app.py" in line] == [
        f"python scripts/validate_app.py --root . --changed {flag}"
    ]


def test_supply_chain_jobs_install_and_cache_every_policy_lock() -> None:
    root = WORKFLOW.parents[2]
    policy = yaml.safe_load((root / "configs" / "supply_chain_policy.yaml").read_text(encoding="utf-8"))
    locks = policy_locks(policy)
    assert len(locks) > 1  # the scan reads the release lock and the parser lock
    for workflow in (WORKFLOW, WORKFLOW.with_name("supply-chain.yml")):
        job = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]["supply-chain"]
        steps = {step["name"]: step for step in job["steps"]}
        cached = steps["Set up pinned Python"]["with"]["cache-dependency-path"].split()
        installs = steps["Install release tools"]["run"]
        for lock in locks:
            assert lock in cached, (workflow.name, lock)
            assert f"--requirement {lock}" in installs, (workflow.name, lock)


def test_requirement_installs_use_pinned_uv_without_bytecode_compile() -> None:
    locks = "--requirement requirements-release.txt --requirement requirements-release-parsers.txt"
    extras = "--requirement requirements-quant.txt --requirement requirements-sec.txt"
    installs = {
        "preflight": ("Install validation environment", [locks]),
        "supply-chain": ("Install release tools", [locks]),
        "release-gate": ("Install pinned release environment", [locks, extras]),
        "focused-tests": ("Install pinned release environment", [locks, extras]),
    }
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "--compile-bytecode" not in text
    assert "UV_COMPILE_BYTECODE" not in text
    for name, (step_name, files) in installs.items():
        steps = {step["name"]: step for step in _jobs()[name]["steps"]}
        run = steps[step_name]["run"]
        lines = [line.strip() for line in run.splitlines()]
        assert [line for line in lines if line.startswith("python -m pip ")] == ["python -m pip install uv==0.13.5"], name
        uv = [line for line in lines if line.startswith("python -m uv ")]
        assert uv and all(line.startswith("python -m uv pip install --system ") for line in uv), name
        assert run.index("python -m pip install uv==0.13.5") < run.index("python -m uv pip install"), name
        for requirement in files:
            assert requirement in run, (name, requirement)
        # uv never reads pip's cache; only supply-chain keeps it, for the pip that pip-audit runs in the scan step.
        assert ("cache" in steps["Set up pinned Python"]["with"]) == (name == "supply-chain"), name
