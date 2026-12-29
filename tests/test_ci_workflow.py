"""``.github/workflows/ci.yml``: no test is lost between its jobs, and no red one is hidden."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml
from conftest import pytest_collection_modifyitems, shard_of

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
    assert pytest_step["run"] == "pytest -q -n 8"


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


def test_the_shares_hold_every_test_once(monkeypatch: pytest.MonkeyPatch) -> None:
    items = [SimpleNamespace(nodeid=f"tests/test_x.py::test_{n}") for n in range(200)]
    ran: list[str] = []
    for index in range(4):
        monkeypatch.setenv("TEST_SHARD", f"{index}/4")
        kept: list[Any] = list(items)
        pytest_collection_modifyitems(MagicMock(), kept)
        ran += [item.nodeid for item in kept]
    assert sorted(ran) == sorted(item.nodeid for item in items)


def test_only_the_comparison_may_fail_without_a_red_run() -> None:
    """``continue-on-error`` on a job or step that tests would turn a red one green."""
    tolerant = [
        name
        for name, job in _JOBS.items()
        if any("continue-on-error" in part for part in (job, *job["steps"]))
    ]
    assert tolerant == ["tested"]
    assert _JOBS["tests"]["if"] == (
        "${{ !cancelled() && needs.tested.outputs.same_tree != 'true' }}"
    )


_FAKE_GH = """#!/bin/bash
# gh api <path> --jq <filter>
case "$2" in
  repos/o/r/commits/merged/pulls) file=pulls ;;
  "repos/o/r/commits/head/check-runs?check_name=checks&filter=latest") file=checks ;;
  repos/o/r/compare/main...head) file=compare ;;
  repos/o/r/git/commits/merged) file=merged ;;
  repos/o/r/git/commits/head) file=head ;;
  *) echo "unexpected path $2" >&2; exit 1 ;;
esac
[ -e "$ANSWERS/$file" ] || exit 1
jq -r "$4" "$ANSWERS/$file"
"""


def _check(conclusion: str | None, app: str = "github-actions") -> dict[str, Any]:
    return {"conclusion": conclusion, "app": {"slug": app}}


@pytest.mark.parametrize(
    ("change", "same"),
    [
        ({}, True),
        ({"pulls": []}, False),
        ({"pulls": [{"merge_commit_sha": "other", "head": {"sha": "head"}}]}, False),
        ({"checks": {"check_runs": []}}, False),
        ({"checks": {"check_runs": [_check("success"), _check("failure")]}}, False),
        ({"checks": {"check_runs": [_check(None)]}}, False),
        ({"checks": {"check_runs": [_check("skipped")]}}, False),
        ({"checks": {"check_runs": [_check("success", "other-app")]}}, False),
        ({"head": {"tree": {"sha": "t2"}}}, False),
        ({"compare": {"behind_by": 1}}, False),
        ({"compare": None}, False),
        ({"pulls": None}, False),
        ({"checks": None}, False),
        ({"merged": None}, False),
        ({"head": None}, False),
    ],
)
def test_the_tests_are_skipped_only_for_a_green_pull_request_with_the_same_files(
    tmp_path: Path, change: dict[str, Any], same: bool
) -> None:
    """``None``: that API call fails."""
    answers: dict[str, Any] = {
        "pulls": [{"merge_commit_sha": "merged", "head": {"sha": "head"}}],
        "checks": {"check_runs": [_check("success")]},
        "merged": {"tree": {"sha": "t1"}, "parents": [{"sha": "main"}]},
        "compare": {"behind_by": 0},
        "head": {"tree": {"sha": "t1"}},
    } | change
    for name, answer in answers.items():
        if answer is not None:
            (tmp_path / name).write_text(json.dumps(answer))
    gh = tmp_path / "gh"
    gh.write_text(_FAKE_GH)
    gh.chmod(0o755)
    output = tmp_path / "output"
    output.touch()
    (step,) = _JOBS["tested"]["steps"]
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "ANSWERS": str(tmp_path),
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_SHA": "merged",
            "GITHUB_OUTPUT": str(output),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert output.read_text() == ("same_tree=true\n" if same else ""), result.stderr
