"""``.github/workflows/ci.yml``: no test is lost between its jobs, and no red one is hidden."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import shard_of

_JOBS: dict[str, Any] = yaml.safe_load(
    (Path(__file__).parents[1] / ".github" / "workflows" / "ci.yml").read_text()
)["jobs"]


def test_every_test_job_runs_its_own_share() -> None:
    """The share comes from the matrix itself, so adding a job cannot leave one out."""
    job = _JOBS["tests"]
    assert job["strategy"]["fail-fast"] is False
    pytest_step = job["steps"][-1]
    assert pytest_step["env"]["TEST_SHARD"] == (
        "${{ strategy.job-index }}/${{ strategy.job-total }}"
    )
    assert pytest_step["run"] == "pytest -q"


def test_the_shares_are_even_and_stay_the_same() -> None:
    counts = [0] * 4
    for number in range(4000):
        counts[shard_of(f"tests/test_x.py::test_{number}", 4)] += 1
    assert sum(counts) == 4000
    assert min(counts) > 900
    assert [shard_of(f"tests/test_x.py::test_{n}", 4) for n in range(6)] == [3, 0, 1, 1, 1, 0]


def test_the_required_check_waits_for_every_job_and_always_runs() -> None:
    """GitHub counts a skipped required check as passed."""
    job = _JOBS["checks"]
    assert set(job["needs"]) == set(_JOBS) - {"checks"}
    assert job["if"] == "${{ always() }}"


@pytest.mark.parametrize(
    ("lint", "tests", "same_tree", "passes"),
    [
        ("success", "success", "", True),
        ("success", "skipped", "true", True),
        ("success", "skipped", "", False),
        ("success", "failure", "", False),
        ("success", "failure", "true", False),
        ("success", "cancelled", "true", False),
        ("failure", "success", "", False),
        ("cancelled", "success", "", False),
        ("skipped", "success", "", False),
        ("failure", "skipped", "true", False),
    ],
)
def test_the_required_check_passes_only_on_green_or_already_tested(
    lint: str, tests: str, same_tree: str, passes: bool
) -> None:
    (step,) = _JOBS["checks"]["steps"]
    # GitHub runs a step with ``bash -e``.
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={"LINT": lint, "TESTS": tests, "SAME_TREE": same_tree},
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert (result.returncode == 0) is passes, result.stdout + result.stderr
