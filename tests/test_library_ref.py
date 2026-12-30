"""`scripts/library_ref.py`: the library build CI tests against, and the release guard.

`.github/library-ref` pins a library main commit while the integration needs unreleased
library code. These tests pin how the ref is read, what CI installs, when GitHub's
answers refuse a ref, the dependency check of the installed library, and that a release
PR is tagged only when its merge commit carries no ref and passed the required checks.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Iterator
from email.message import Message
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from packaging.requirements import Requirement

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "library_ref.py"
SHA = "0123456789abcdef0123456789abcdef01234567"
MANIFEST = {"requirements": ["eufy-home-security[mqtt,rtc]==0.4.26", "aioice>=0.15.1,<0.16"]}
REPO = "owner/integration"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("library_ref", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["library_ref"] = module
    saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    return module


lr = _load()


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """No inherited git repository, GitHub Actions or token variables."""
    for name in list(os.environ):
        if name.startswith(("GIT_", "GITHUB_")) or name in ("GH_TOKEN", "GH_REPO"):
            monkeypatch.delenv(name)


def _tree(root: Path, *, ref: str | None = None, manifest: dict[str, Any] = MANIFEST) -> Path:
    (root / "custom_components" / "eufy_home_security").mkdir(parents=True, exist_ok=True)
    (root / lr.MANIFEST_FILE).write_text(json.dumps(manifest))
    (root / ".github").mkdir(exist_ok=True)
    if ref is not None:
        (root / lr.REF_FILE).write_text(ref)
    return root


# ---------------------------------------------------------------------------
# Reading the ref and the requirement CI installs
# ---------------------------------------------------------------------------


def test_no_ref_file_means_the_manifest_pin() -> None:
    assert lr.read_ref(REPO_ROOT / "absent") is None


@pytest.mark.parametrize("text", [SHA, SHA + "\n"])
def test_a_full_sha_is_the_ref(tmp_path: Path, text: str) -> None:
    assert lr.read_ref(_tree(tmp_path, ref=text)) == SHA


@pytest.mark.parametrize(
    "text",
    ["", "\n", SHA[:12], SHA.upper(), f"{SHA}\n{SHA}\n", f" {SHA}", f"{SHA}\n\n", "main"],
)
def test_anything_but_one_full_sha_is_refused(tmp_path: Path, text: str) -> None:
    with pytest.raises(lr.RefError, match="one full lowercase commit SHA"):
        lr.read_ref(_tree(tmp_path, ref=text))


def test_the_tracked_ref_file_is_valid_when_present() -> None:
    lr.read_ref(REPO_ROOT)  # raises on a malformed file


def test_the_real_manifest_pins_the_library_first() -> None:
    entry, extras, version = lr.pinned_requirement(REPO_ROOT)
    manifest = json.loads((REPO_ROOT / lr.MANIFEST_FILE).read_text())
    assert entry == manifest["requirements"][0]
    assert Requirement(entry) == Requirement(f"eufy-home-security[{','.join(extras)}]=={version}")


@pytest.mark.parametrize(
    "requirements",
    [[], ["aioice>=0.15.1,<0.16"], ["eufy-home-security>=0.4"], ["eufy_home_security==0.4.26"]],
)
def test_a_manifest_without_an_exact_library_pin_first_is_refused(
    tmp_path: Path, requirements: list[str]
) -> None:
    with pytest.raises(lr.RefError, match="is not eufy-home-security"):
        lr.pinned_requirement(_tree(tmp_path, manifest={"requirements": requirements}))


def test_without_a_ref_ci_installs_the_manifest_pin(tmp_path: Path) -> None:
    assert lr.install_requirement(_tree(tmp_path)) == MANIFEST["requirements"][0]


def test_with_a_ref_ci_installs_that_library_commit_with_the_manifest_extras(
    tmp_path: Path,
) -> None:
    requirement = lr.install_requirement(_tree(tmp_path, ref=SHA))
    parsed = Requirement(requirement)
    assert parsed.name == "eufy-home-security"
    assert parsed.extras == {"mqtt", "rtc"}
    assert parsed.url == f"git+https://github.com/alaraun/python-eufy-home-security@{SHA}"


def test_a_pin_without_extras_installs_the_commit_without_extras(tmp_path: Path) -> None:
    root = _tree(tmp_path, ref=SHA, manifest={"requirements": ["eufy-home-security==0.4.26"]})
    parsed = Requirement(lr.install_requirement(root))
    assert (parsed.name, parsed.extras) == ("eufy-home-security", set())


def test_the_requirement_subcommand_prints_what_ci_installs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, ref=SHA)
    assert lr.main(["library_ref.py", "requirement"], root) == 0
    assert capsys.readouterr().out.strip() == lr.install_requirement(root)


def test_an_unknown_subcommand_prints_the_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert lr.main(["library_ref.py", "requirements"]) == 2
    assert "Usage" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# The ref against the library repository (GitHub compare)
# ---------------------------------------------------------------------------


def _compare(on_main: str, after_pin: str) -> Any:
    def compare(base: str, head: str) -> str:
        if (base, head) == (SHA, "main"):
            return on_main
        if (base, head) == ("v0.4.26", SHA):
            return after_pin
        raise AssertionError(f"unexpected compare {base}...{head}")

    return compare


@pytest.mark.parametrize("on_main", ["ahead", "identical"])
def test_a_ref_on_main_ahead_of_the_pinned_release_is_usable(on_main: str) -> None:
    assert lr.ref_violations(SHA, "0.4.26", _compare(on_main, "ahead")) == []


@pytest.mark.parametrize("on_main", ["behind", "diverged"])
def test_a_ref_off_library_main_is_refused(on_main: str) -> None:
    (violation,) = lr.ref_violations(SHA, "0.4.26", _compare(on_main, "ahead"))
    assert "not on the library's main branch" in violation


@pytest.mark.parametrize("after_pin", ["identical", "behind"])
def test_a_ref_the_pinned_release_contains_is_stale(after_pin: str) -> None:
    (violation,) = lr.ref_violations(SHA, "0.4.26", _compare("ahead", after_pin))
    assert "already contains" in violation
    assert f"delete {lr.REF_FILE}" in violation


def test_a_ref_beside_the_pinned_release_is_refused() -> None:
    (violation,) = lr.ref_violations(SHA, "0.4.26", _compare("ahead", "diverged"))
    assert "does not build on the pinned release" in violation


def test_both_violations_are_reported_together() -> None:
    assert len(lr.ref_violations(SHA, "0.4.26", _compare("diverged", "behind"))) == 2


class _Opener:
    def __init__(
        self, status: str | None = None, error: int | None = None, raises: Exception | None = None
    ) -> None:
        self.status, self.error, self.raises = status, error, raises
        self.requests: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request, timeout: float) -> Any:
        self.requests.append(request)
        if self.raises is not None:
            raise self.raises
        if self.error is not None:
            headers = Message()
            headers["X-RateLimit-Remaining"] = "0"
            raise urllib.error.HTTPError(request.full_url, self.error, "x", headers, None)
        return contextlib.nullcontext(io.BytesIO(json.dumps({"status": self.status}).encode()))


def test_github_compare_asks_the_library_repository_with_the_token() -> None:
    opener = _Opener("ahead")
    assert lr.github_compare("v0.4.26", SHA, token="t0k", urlopen=opener) == "ahead"
    (request,) = opener.requests
    assert request.full_url == (
        "https://api.github.com/repos/alaraun/python-eufy-home-security/compare/"
        f"v0.4.26...{SHA}?per_page=1"
    )
    assert request.get_header("Authorization") == "Bearer t0k"


def test_github_compare_without_a_token_sends_no_authorization() -> None:
    opener = _Opener("identical")
    lr.github_compare(SHA, "main", urlopen=opener)
    assert opener.requests[0].get_header("Authorization") is None


def test_an_unknown_commit_or_tag_is_a_ref_error() -> None:
    with pytest.raises(lr.RefError, match="has no"):
        lr.github_compare("v9.9.9", SHA, urlopen=_Opener(error=404))


@pytest.mark.parametrize("code", [403, 500])
def test_other_http_errors_name_the_status_and_the_rate_limit(code: int) -> None:
    with pytest.raises(lr.RefError, match=rf"HTTP {code} \(rate limit remaining: 0\)"):
        lr.github_compare("v0.4.26", SHA, urlopen=_Opener(error=code))


@pytest.mark.parametrize("error", [urllib.error.URLError("no route"), TimeoutError("slow")])
def test_a_network_failure_is_a_ref_error(error: Exception) -> None:
    with pytest.raises(lr.RefError, match="failed"):
        lr.github_compare("v0.4.26", SHA, urlopen=_Opener(raises=error))


def test_an_answer_without_a_status_is_a_ref_error() -> None:
    with pytest.raises(lr.RefError, match="no status"):
        lr.github_compare("v0.4.26", SHA, urlopen=_Opener(None))


def test_check_without_a_ref_asks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(lr, "github_compare", _no_network)
    assert lr.main(["library_ref.py", "check"], _tree(tmp_path)) == 0
    assert "manifest pin is tested" in capsys.readouterr().out


@pytest.mark.parametrize(("after_pin", "rc"), [("ahead", 0), ("behind", 1)])
def test_check_fails_exactly_when_github_refuses_the_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after_pin: str, rc: int
) -> None:
    monkeypatch.setenv("GH_TOKEN", "t0k")
    seen: list[str | None] = []

    def compare(base: str, head: str, *, token: str | None = None) -> str:
        seen.append(token)
        return _compare("ahead", after_pin)(base, head)

    monkeypatch.setattr(lr, "github_compare", compare)
    assert lr.main(["library_ref.py", "check"], _tree(tmp_path, ref=SHA)) == rc
    assert seen == ["t0k", "t0k"]


def test_check_turns_a_failed_request_into_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def compare(base: str, head: str, *, token: str | None = None) -> str:
        raise lr.RefError("GitHub compare failed: HTTP 502")

    monkeypatch.setattr(lr, "github_compare", compare)
    assert lr.main(["library_ref.py", "check"], _tree(tmp_path, ref=SHA)) == 1
    assert "HTTP 502" in capsys.readouterr().err


def _no_network(*_args: Any, **_kwargs: Any) -> str:
    raise AssertionError("no GitHub call expected")


# ---------------------------------------------------------------------------
# The installed library's dependencies, extras included
# ---------------------------------------------------------------------------

REQUIRES = [
    "aiohttp>=3.11",
    'paho-mqtt>=2; extra == "mqtt"',
    'aioice<0.16,>=0.15.1; extra == "rtc"',
    'tomli>=2; python_version < "3.11"',
]


def _versions(**installed: str) -> Any:
    return lambda name: installed.get(name.replace("-", "_"))


def test_met_dependencies_of_the_base_and_the_extras_pass() -> None:
    installed = _versions(aiohttp="3.14.3", paho_mqtt="2.1.0", aioice="0.15.2")
    assert lr.unmet_dependencies(REQUIRES, ("mqtt", "rtc"), installed) == []


def test_an_extra_dependency_that_is_missing_is_unmet() -> None:
    installed = _versions(aiohttp="3.14.3", paho_mqtt="2.1.0")
    assert lr.unmet_dependencies(REQUIRES, ("mqtt", "rtc"), installed) == [
        'aioice<0.16,>=0.15.1; extra == "rtc" (not installed)'
    ]


def test_an_extra_the_manifest_does_not_ask_for_is_not_checked() -> None:
    installed = _versions(aiohttp="3.14.3", paho_mqtt="2.1.0")
    assert lr.unmet_dependencies(REQUIRES, ("mqtt",), installed) == []


def test_a_base_dependency_outside_its_range_is_unmet() -> None:
    installed = _versions(aiohttp="3.10.0", paho_mqtt="2.1.0", aioice="0.15.2")
    assert lr.unmet_dependencies(REQUIRES, ("mqtt", "rtc"), installed) == [
        "aiohttp>=3.11 (installed 3.10.0)"
    ]


def test_installed_check_reads_the_installed_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[str] = []

    def requires(name: str) -> list[str]:
        asked.append(name)
        return REQUIRES

    monkeypatch.setattr(lr.importlib.metadata, "requires", requires)
    monkeypatch.setattr(lr, "_installed_version", _versions(aiohttp="3.14.3", paho_mqtt="2"))
    assert lr.main(["library_ref.py", "installed-check"], _tree(tmp_path)) == 1
    assert asked == ["eufy-home-security"]
    assert "aioice" in capsys.readouterr().err


def test_installed_check_passes_on_this_venv() -> None:
    assert lr.main(["library_ref.py", "installed-check"], REPO_ROOT) == 0


# ---------------------------------------------------------------------------
# Git: a library checkout, and the release PRs release-please would tag
# ---------------------------------------------------------------------------


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "tag.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(root: Path, message: str) -> str:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--allow-empty", "-m", message)
    return _git(root, "rev-parse", "HEAD")


def test_a_checkout_contains_its_ancestors_only(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    first = _commit(tmp_path, "first")
    second = _commit(tmp_path, "second")
    _git(tmp_path, "checkout", "-q", first)
    assert lr.checkout_contains(tmp_path, first)
    assert not lr.checkout_contains(tmp_path, second)
    with pytest.raises(lr.RefError, match="does not know commit"):
        lr.checkout_contains(tmp_path, SHA)


def test_local_check_names_the_checkout_that_lacks_the_ref(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = tmp_path / "lib"
    checkout.mkdir()
    _git(checkout, "init", "-q")
    first = _commit(checkout, "first")
    second = _commit(checkout, "second")
    root = _tree(tmp_path / "int", ref=second)
    assert lr.main(["library_ref.py", "local-check", str(checkout)], root) == 0
    _git(checkout, "checkout", "-q", first)
    assert lr.main(["library_ref.py", "local-check", str(checkout)], root) == 1
    assert f"does not contain library commit {second}" in capsys.readouterr().err
    assert lr.main(["library_ref.py", "local-check", str(checkout)], _tree(tmp_path / "x")) == 0


def test_the_sibling_library_checkout_contains_the_ref() -> None:
    """With a ref set, the dev venv's editable library checkout must contain it."""
    ref = lr.read_ref(REPO_ROOT)
    checkout = REPO_ROOT.parent / "python-eufy_home_security"
    if ref is None:
        pytest.skip(f"no {lr.REF_FILE}: the dev venv tests the checkout as it is")
    if not (checkout / ".git").exists():
        pytest.skip(f"no library checkout at {checkout}")
    assert lr.checkout_contains(checkout, ref), (
        f"{checkout} does not contain library commit {ref} ({lr.REF_FILE}): the tests "
        f"run against older library code than CI. Remedy: git -C {checkout} pull"
    )


@pytest.fixture
def history(tmp_path: Path) -> Iterator[dict[str, str]]:
    """Commits of an integration main: before, with and after a library ref."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / ".github").mkdir()
    commits = {"clean": _commit(root, "first")}
    (root / lr.REF_FILE).write_text(SHA + "\n")
    commits["with_ref"] = _commit(root, "build: library ref")
    (root / lr.REF_FILE).unlink()
    commits["cleared"] = _commit(root, "build: pin the library release")
    commits["root"] = str(root)
    yield commits


def test_no_pending_release_pr_has_nothing_to_refuse(history: dict[str, str]) -> None:
    assert lr.release_violations(Path(history["root"]), []) == []


@pytest.mark.parametrize("commit", ["clean", "cleared"])
def test_a_release_pr_merged_without_a_ref_may_be_tagged(
    history: dict[str, str], commit: str
) -> None:
    assert lr.release_violations(Path(history["root"]), [(7, history[commit])]) == []


def test_a_release_pr_merged_with_a_ref_is_refused_however_main_moved_on(
    history: dict[str, str],
) -> None:
    # HEAD no longer carries the ref; the merge commit release-please would tag does.
    commit = history["with_ref"]
    (violation,) = lr.release_violations(
        Path(history["root"]), [(7, history["clean"]), (8, commit)]
    )
    assert f"release PR #8 was merged at {commit}" in violation
    assert "must not be tagged" in violation
    assert violation.index(f"Revert {commit}") < violation.index("label from #8")


def test_a_merge_commit_missing_from_the_clone_fails_closed(history: dict[str, str]) -> None:
    (violation,) = lr.release_violations(Path(history["root"]), [(9, SHA)])
    assert f"merge commit {SHA} is not in this clone" in violation


def _fake_gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdout: str, rc: int = 0) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    args = tmp_path / "gh_args"
    gh = bin_dir / "gh"
    gh.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{args}"\nprintf %s \'{stdout}\'\nexit {rc}\n')
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return args


def _graphql(*nodes: dict[str, Any]) -> str:
    return json.dumps({"data": {"repository": {"pullRequests": {"nodes": list(nodes)}}}})


def test_pending_release_prs_reads_merged_prs_with_the_pending_label_into_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _fake_gh(tmp_path, monkeypatch, _graphql({"number": 12, "mergeCommit": {"oid": SHA}}))
    assert lr.pending_release_prs(REPO) == [(12, SHA)]
    sent = args.read_text()
    assert sent.startswith("api\ngraphql\n")
    assert "owner=owner\n" in sent and "name=integration\n" in sent
    assert "label=autorelease: pending\n" in sent
    assert "states: MERGED" in sent and 'baseRefName: "main"' in sent


def test_a_merged_pr_without_a_merge_commit_is_a_ref_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_gh(tmp_path, monkeypatch, _graphql({"number": 7, "mergeCommit": None}))
    with pytest.raises(lr.RefError, match="#7 has no merge commit"):
        lr.pending_release_prs(REPO)


def test_a_failing_gh_is_a_ref_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_gh(tmp_path, monkeypatch, "", rc=4)
    with pytest.raises(lr.RefError, match="gh api graphql failed"):
        lr.pending_release_prs(REPO)


class _Checks:
    """GitHub's answers for a commit's checks, one per look (the last one repeats)."""

    def __init__(self, *answers: dict[str, str | None] | Exception) -> None:
        self.answers = list(answers)
        self.asked: list[tuple[str, str]] = []
        self.now = 0.0

    def __call__(self, repo: str, commit: str) -> dict[str, str | None]:
        self.asked.append((repo, commit))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def problem(self) -> str | None:
        found: str | None = lr.checks_problem(
            REPO, SHA, results=self, sleep=self.sleep, clock=lambda: self.now
        )
        return found


GREEN: dict[str, str | None] = dict.fromkeys(lr.REQUIRED_CHECKS, "success")


def test_the_required_checks_are_those_of_a_pull_request() -> None:
    """Their job ids in the workflows that run on a push to main."""
    workflows = REPO_ROOT / ".github" / "workflows"
    text = "".join((workflows / f"{n}.yml").read_text() for n in ("ci", "hacs", "hassfest"))
    assert lr.REQUIRED_CHECKS == ("checks", "validate", "validate-hacs")
    for name in lr.REQUIRED_CHECKS:
        assert f"\n  {name}:\n" in text


def test_a_commit_whose_checks_passed_has_no_problem() -> None:
    checks = _Checks(GREEN)
    assert checks.problem() is None
    assert checks.asked == [(REPO, SHA)]


@pytest.mark.parametrize("name", lr.REQUIRED_CHECKS)
def test_running_and_missing_checks_are_waited_for(name: str) -> None:
    missing = {n: c for n, c in GREEN.items() if n != name}
    checks = _Checks(missing, {**GREEN, name: None}, GREEN)
    assert checks.problem() is None
    assert len(checks.asked) == 3


@pytest.mark.parametrize("name", lr.REQUIRED_CHECKS)
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", "timed_out"])
def test_a_check_that_did_not_pass_is_the_problem_at_once(name: str, conclusion: str) -> None:
    checks = _Checks({**dict.fromkeys(GREEN), name: conclusion})
    assert checks.problem() == f"{name} ended with {conclusion}"
    assert len(checks.asked) == 1


def test_checks_that_never_end_are_the_problem_after_the_wait() -> None:
    checks = _Checks({**GREEN, "checks": None})
    assert checks.problem() == "no result of checks after 45 minutes"
    assert checks.now == lr.CHECKS_WAIT


def test_a_failed_look_is_repeated_until_the_wait_ends() -> None:
    checks = _Checks(lr.RefError("HTTP 502"), GREEN)
    assert checks.problem() is None
    checks = _Checks(lr.RefError("HTTP 502"))
    problem = checks.problem()
    assert problem is not None and "HTTP 502" in problem
    assert checks.now == lr.CHECKS_WAIT


def _run(name: str, conclusion: str | None, started: int, app: str = "github-actions") -> Any:
    status = "completed" if conclusion else "in_progress"
    return {
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "started_at": f"2001-02-03T04:05:{started:02d}Z",
        "app": {"slug": app},
    }


def test_check_results_reads_the_newest_run_of_each_required_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = [
        _run("checks", None, 9),
        _run("checks", "success", 1),
        _run("validate", "failure", 1),
        _run("validate", "success", 5),
        _run("validate-hacs", "success", 1),
        _run("validate-hacs", "failure", 7, app="another-app"),
        _run("lint", "failure", 8),
    ]
    args = _fake_gh(tmp_path, monkeypatch, json.dumps({"check_runs": runs}))
    assert lr.check_results(REPO, SHA) == {
        "checks": None,
        "validate": "success",
        "validate-hacs": "success",
    }
    assert args.read_text().splitlines() == [
        "api",
        f"repos/{REPO}/commits/{SHA}/check-runs?filter=latest&per_page=100",
    ]


def test_check_results_that_cannot_be_read_are_a_ref_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_gh(tmp_path, monkeypatch, "", rc=1)
    with pytest.raises(lr.RefError, match="check runs"):
        lr.check_results(REPO, SHA)


@pytest.mark.parametrize("answer", ["", "[]", "{}", '{"check_runs": [{"name": "checks"}]}'])
def test_an_answer_of_another_shape_is_a_ref_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    """So the wait looks again instead of ending in a traceback."""
    _fake_gh(tmp_path, monkeypatch, answer)
    with pytest.raises(lr.RefError, match="check runs"):
        lr.check_results(REPO, SHA)


def _guard(
    root: Path,
    prs: list[tuple[int, str]],
    problems: dict[str, str | None],
    asked: list[str] | None = None,
) -> int:
    """``release-guard`` with these pending release PRs and this problem per commit."""

    def problem(repo: str, commit: str) -> str | None:
        assert repo == REPO
        if asked is not None:
            asked.append(commit)
        return problems[commit]

    rc: int = lr.main(
        ["library_ref.py", "release-guard"], root, pending=lambda _repo: prs, problem=problem
    )
    return rc


@pytest.fixture
def output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(path))
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    return path


def test_release_guard_lets_a_release_whose_checks_passed_be_tagged(
    output: Path, history: dict[str, str]
) -> None:
    commit = history["cleared"]
    assert _guard(_tree(Path(history["root"])), [(7, commit)], {commit: None}) == 0
    assert output.read_text() == "may_tag=true\n"


def test_release_guard_refuses_a_red_release_commit_however_main_moved_on(
    output: Path, history: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    """release-please tags the release PR's merge commit, not the newest one."""
    red = history["clean"]
    problems: dict[str, str | None] = {red: "checks ended with failure"}
    assert _guard(_tree(Path(history["root"])), [(7, red)], problems) == 1
    assert output.read_text() == "may_tag=false\n"
    error = capsys.readouterr().err
    assert f"release PR #7, merged at {red}: checks ended with failure" in error
    assert "Re-run failed jobs" in error
    # The label goes last: without it, an unreverted version has no tag to count from.
    assert error.index(f"revert {red}") < error.index("label from #7")


def test_release_guard_asks_each_pending_release(output: Path, history: dict[str, str]) -> None:
    good, red = history["clean"], history["cleared"]
    problems: dict[str, str | None] = {good: None, red: "validate ended with failure"}
    assert _guard(_tree(Path(history["root"])), [(7, good), (8, red)], problems) == 1
    assert output.read_text() == "may_tag=false\n"


def test_release_guard_without_a_pending_release_tags_nothing(
    output: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A release PR merged after the look is left to the run of its own merge."""
    assert _guard(_tree(tmp_path), [], {}) == 0
    assert "no merged release PR awaits its tag" in capsys.readouterr().out
    assert output.read_text() == "may_tag=false\n"


def test_release_guard_waits_for_no_checks_while_a_ref_is_set(
    output: Path, history: dict[str, str]
) -> None:
    asked: list[str] = []
    root = _tree(Path(history["root"]), ref=SHA)
    assert _guard(root, [(7, history["clean"])], {}, asked) == 0
    assert output.read_text() == "may_tag=false\n"
    assert asked == []


def test_release_guard_fails_on_a_release_pr_merged_with_a_ref(
    output: Path, history: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[str] = []
    root = Path(history["root"])  # HEAD without a ref
    assert _guard(root, [(8, history["with_ref"])], {}, asked) == 1
    assert output.read_text() == "may_tag=false\n"
    assert "must not be tagged" in capsys.readouterr().err
    assert asked == []


@pytest.mark.parametrize(("problem", "rc"), [(None, 0), ("checks ended with failure", 1)])
def test_commit_checks_fails_exactly_when_the_commit_has_a_problem(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    problem: str | None,
    rc: int,
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    argv = ["library_ref.py", "commit-checks", SHA]
    assert lr.main(argv, problem=lambda repo, commit: problem) == rc
    assert (problem or "") in capsys.readouterr().err


def test_release_guard_needs_the_repository_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "github_output"))
    assert lr.main(["library_ref.py", "release-guard"], _tree(tmp_path), pending=_no_prs) == 1
    assert "GITHUB_REPOSITORY is not set" in capsys.readouterr().err


def test_release_guard_in_actions_without_an_output_file_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    assert lr.main(["library_ref.py", "release-guard"], _tree(tmp_path), pending=_no_prs) == 1
    assert "GITHUB_OUTPUT is not set" in capsys.readouterr().err


def test_release_guard_outside_actions_needs_no_output_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    assert lr.main(["library_ref.py", "release-guard"], _tree(tmp_path), pending=_no_prs) == 0


def _no_prs(_repo: str) -> list[tuple[int, str]]:
    return []


# ---------------------------------------------------------------------------
# The workflows run the script
# ---------------------------------------------------------------------------


def test_ci_checks_the_ref_and_installs_what_the_script_names() -> None:
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text()
    check = ci.index("run: python3 scripts/library_ref.py check\n")
    install = ci.index("requirement=$(python scripts/library_ref.py requirement)\n")
    assert check < install
    assert "GH_TOKEN" not in ci[install:], "the token stays with the check step"
    assert 'uv pip install --no-deps "$requirement"\n' in ci
    assert ci.index("uv pip check\n") < ci.index("python scripts/library_ref.py installed-check\n")
    assert "mypy custom_components tests scripts\n" in ci


def _release_job(name: str) -> str:
    release = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text()
    return release.split(f"\n  {name}:\n", 1)[1].split("\n\n  ", 1)[0]


def test_release_please_tags_only_what_the_guard_allows() -> None:
    job = _release_job("release-please")
    guard = job.index("run: python3 scripts/library_ref.py release-guard\n")
    please = job.index("uses: googleapis/release-please-action@")
    assert guard < please
    assert "GH_TOKEN: ${{ github.token }}" in job[:guard]
    assert "checks: read" in job[:guard]
    # Anything but an explicit "true" skips tagging: a missing output fails closed.
    assert "skip-github-release: ${{ steps.guard.outputs.may_tag != 'true' }}" in job
    assert "fetch-depth: 0" in job[:please]


def test_a_push_to_main_cancels_no_waiting_tag_run() -> None:
    """GitHub drops the waiting run of a concurrency group when another one queues up."""
    release = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text()
    assert "\n  group: release-${{ github.ref }}\n  cancel-in-progress: false\n" in release


def test_a_tag_pushed_by_hand_gets_no_release_before_the_checks_passed() -> None:
    job = _release_job("github-release")
    checks = job.index(
        'run: python3 scripts/library_ref.py commit-checks "$(git rev-parse HEAD)"\n'
    )
    assert "if [ -e .github/library-ref ]; then" in job
    assert "checks: read" in job[:checks]
    assert checks < job.index("gh release create")


@pytest.mark.parametrize("name", ["release-please", "github-release"])
def test_the_release_jobs_outlast_the_wait_for_the_checks(name: str) -> None:
    minutes = re.search(r"^    timeout-minutes: (\d+) ", _release_job(name), re.MULTILINE)
    assert minutes is not None
    assert int(minutes[1]) * 60 > lr.CHECKS_WAIT + lr.CHECKS_LOOK
