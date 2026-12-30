"""The eufy-home-security build the integration runs against.

While the integration needs library code that is merged on the library's main branch
but not released, `.github/library-ref` holds that library commit (one full SHA). CI
then tests against the commit, and no release is tagged. Without the file, everything
uses the manifest's PyPI pin.

Usage (from the repository root):
    python scripts/library_ref.py requirement     print the requirement CI installs
    python scripts/library_ref.py check           the ref is on library main and newer
                                                   than the pinned release (GitHub API;
                                                   GH_TOKEN or GITHUB_TOKEN if set)
    python scripts/library_ref.py installed-check the installed library's dependencies,
                                                   with the manifest's extras, are met
    python scripts/library_ref.py local-check DIR a library checkout at DIR contains the ref
    python scripts/library_ref.py release-guard   waits for the required checks of the merged
                                                   release release-please would tag; writes
                                                   may_tag=true|false to $GITHUB_OUTPUT; fails
                                                   when that commit carries a ref or its checks
                                                   did not pass (gh CLI, GITHUB_REPOSITORY)
    python scripts/library_ref.py commit-checks SHA
                                                   waits for the required checks of one commit
                                                   and fails when they did not pass

check and local-check succeed without doing anything when no ref is set.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
REF_FILE = ".github/library-ref"
MANIFEST_FILE = "custom_components/eufy_home_security/manifest.json"
LIBRARY_REPO = "alaraun/python-eufy-home-security"
LIBRARY_NAME = "eufy-home-security"
# release-please tags every merged PR carrying this label, at the PR's merge commit.
PENDING_LABEL = "autorelease: pending"
# The checks the branch rules require of a pull request. A release PR gets none of them
# (GITHUB_TOKEN events trigger no runs); its merge commit gets them all.
REQUIRED_CHECKS = ("checks", "validate", "validate-hacs")
# Seconds to wait for them, and between two looks.
CHECKS_WAIT = 45 * 60
CHECKS_LOOK = 20

_SHA = re.compile(r"[0-9a-f]{40}")
_PIN = re.compile(
    r"(?P<name>[A-Za-z0-9._-]+)(?:\[(?P<extras>[A-Za-z0-9._,-]+)\])?==(?P<version>\S+)"
)

# GitHub compare statuses, base...head: "ahead" = head has commits base lacks and none
# the other way; "behind" = the reverse; "identical"; "diverged".
Compare = Callable[[str, str], str]


class RefError(Exception):
    """A ref, manifest or repository state the tooling refuses."""


def read_ref(root: Path = ROOT) -> str | None:
    """The library commit in `.github/library-ref`, or None when the file is absent."""
    path = root / REF_FILE
    if not path.exists():
        return None
    text = path.read_text()
    ref = text.strip()
    if not _SHA.fullmatch(ref) or text not in (ref, ref + "\n"):
        raise RefError(f"{REF_FILE} must hold one full lowercase commit SHA, got {text!r}")
    return ref


def pinned_requirement(root: Path = ROOT) -> tuple[str, tuple[str, ...], str]:
    """The manifest's library requirement: (entry, extras, version)."""
    manifest = json.loads((root / MANIFEST_FILE).read_text())
    requirements = manifest.get("requirements") or []
    entry = requirements[0] if requirements else ""
    match = _PIN.fullmatch(entry)
    if match is None or match["name"] != LIBRARY_NAME:
        raise RefError(f"{MANIFEST_FILE}: first requirement {entry!r} is not {LIBRARY_NAME}==<v>")
    extras = tuple(match["extras"].split(",")) if match["extras"] else ()
    return entry, extras, match["version"]


def install_requirement(root: Path = ROOT) -> str:
    """The requirement CI installs: the manifest pin, or the ref's commit from GitHub."""
    entry, extras, _version = pinned_requirement(root)
    ref = read_ref(root)
    if ref is None:
        return entry
    name = f"{LIBRARY_NAME}[{','.join(extras)}]" if extras else LIBRARY_NAME
    return f"{name} @ git+https://github.com/{LIBRARY_REPO}@{ref}"


def ref_violations(ref: str, pinned_version: str, compare: Compare) -> list[str]:
    """Why `ref` is not a usable library commit; empty when it is.

    Usable: on library main, and ahead of the release the manifest pins (a ref the
    pinned release already contains is stale and must be deleted).
    """
    violations = []
    on_main = compare(ref, "main")
    if on_main not in ("ahead", "identical"):
        violations.append(
            f"library commit {ref} is not on the library's main branch ({on_main}): "
            f"merge the library change first and point {REF_FILE} at the merged commit"
        )
    after_pin = compare(f"v{pinned_version}", ref)
    if after_pin in ("identical", "behind"):
        violations.append(
            f"the pinned release v{pinned_version} already contains {ref}: delete {REF_FILE}"
        )
    elif after_pin != "ahead":
        violations.append(
            f"library commit {ref} does not build on the pinned release v{pinned_version} "
            f"({after_pin})"
        )
    return violations


def github_compare(
    base: str,
    head: str,
    *,
    token: str | None = None,
    urlopen: Callable[..., Any] = urllib.request.urlopen,
) -> str:
    """The GitHub compare status of `base...head` in the library repository."""
    url = f"https://api.github.com/repos/{LIBRARY_REPO}/compare/{base}...{head}?per_page=1"
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urlopen(request, timeout=30) as response:
            status = json.load(response).get("status")
    except urllib.error.HTTPError as err:
        if err.code == 404:
            raise RefError(f"{LIBRARY_REPO} has no {base!r} or {head!r}") from err
        remaining = err.headers.get("X-RateLimit-Remaining") if err.headers else None
        raise RefError(
            f"GitHub compare {base}...{head} failed: HTTP {err.code} "
            f"(rate limit remaining: {remaining})"
        ) from err
    except (urllib.error.URLError, TimeoutError) as err:
        raise RefError(f"GitHub compare {base}...{head} failed: {err}") from err
    if not isinstance(status, str):
        raise RefError(f"GitHub compare {base}...{head} returned no status")
    return status


def unmet_dependencies(
    requires: Iterable[str],
    extras: Iterable[str],
    installed_version: Callable[[str], str | None],
) -> list[str]:
    """The library's requirements (base and `extras`) the installed packages do not meet."""
    from packaging.requirements import Requirement

    active = ("", *extras)
    unmet = []
    for line in requires:
        requirement = Requirement(line)
        marker = requirement.marker
        if marker is not None and not any(marker.evaluate({"extra": e}) for e in active):
            continue
        version = installed_version(requirement.name)
        if version is None:
            unmet.append(f"{requirement} (not installed)")
        elif not requirement.specifier.contains(version, prereleases=True):
            unmet.append(f"{requirement} (installed {version})")
    return unmet


def _installed_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=False
    )


def checkout_contains(checkout: Path, ref: str) -> bool:
    """Whether the library checkout's HEAD contains `ref`."""
    result = _git(checkout, "merge-base", "--is-ancestor", ref, "HEAD")
    if result.returncode > 1:
        raise RefError(
            f"{checkout} does not know commit {ref}: fetch the library "
            f"(git -C {checkout} fetch origin) ({result.stderr.strip()})"
        )
    return result.returncode == 0


_PENDING_QUERY = """
query($owner: String!, $name: String!, $label: String!) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: MERGED, labels: [$label], baseRefName: "main", first: 100,
                 orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes { number mergeCommit { oid } }
    }
  }
}
"""


def pending_release_prs(repo: str) -> list[tuple[int, str]]:
    """Merged release PRs release-please still tags: (number, merge commit).

    Reads the pull request list release-please reads (GraphQL), not the search API,
    which lags behind a merge or a label change.
    """
    owner, _, name = repo.partition("/")
    command = ["gh", "api", "graphql", "-f", f"query={_PENDING_QUERY}"]
    command += ["-f", f"owner={owner}", "-f", f"name={name}", "-f", f"label={PENDING_LABEL}"]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RefError(f"gh api graphql failed: {result.stderr.strip()}")
    nodes = json.loads(result.stdout)["data"]["repository"]["pullRequests"]["nodes"]
    prs = []
    for node in nodes:
        if not node.get("mergeCommit"):
            raise RefError(f"release PR #{node['number']} has no merge commit")
        prs.append((node["number"], node["mergeCommit"]["oid"]))
    return prs


def release_violations(root: Path, prs: Iterable[tuple[int, str]]) -> list[str]:
    """Why release-please must not tag these merge commits; empty when it may."""
    violations = []
    for number, commit in prs:
        if _git(root, "cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
            violations.append(f"release PR #{number}: merge commit {commit} is not in this clone")
        elif _git(root, "cat-file", "-e", f"{commit}:{REF_FILE}").returncode == 0:
            violations.append(
                f"release PR #{number} was merged at {commit}, which carries {REF_FILE}: its "
                f"code needs a library commit that is not released, so it must not be "
                f"tagged. Revert {commit}, and only then remove the '{PENDING_LABEL}' label "
                f"from #{number}; the next push opens a new release PR"
            )
    return violations


def check_results(repo: str, commit: str) -> dict[str, str | None]:
    """The conclusion of the newest run of each required check on `commit`, None while it
    runs; a check without a run is left out."""
    path = f"repos/{repo}/commits/{commit}/check-runs?filter=latest&per_page=100"
    result = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RefError(f"the check runs of {commit} could not be read: {result.stderr.strip()}")
    try:
        runs = [
            run
            for run in json.loads(result.stdout)["check_runs"]
            if run["name"] in REQUIRED_CHECKS and run["app"]["slug"] == "github-actions"
        ]
        return {
            run["name"]: run["conclusion"] if run["status"] == "completed" else None
            for run in sorted(runs, key=lambda run: run["started_at"] or "")
        }
    except (ValueError, KeyError, TypeError) as err:
        raise RefError(f"the check runs of {commit} have an unknown form: {err!r}") from err


def checks_problem(
    repo: str,
    commit: str,
    *,
    results: Callable[[str, str], dict[str, str | None]] = check_results,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str | None:
    """Wait for the required checks of `commit`: why it must not be released, or None."""
    end = clock() + CHECKS_WAIT
    while True:
        try:
            found = results(repo, commit)
        except RefError as err:
            waiting = str(err)
        else:
            for name in REQUIRED_CHECKS:
                if found.get(name) not in (None, "success"):
                    return f"{name} ended with {found[name]}"
            missing = [name for name in REQUIRED_CHECKS if found.get(name) is None]
            if not missing:
                return None
            waiting = f"no result of {', '.join(missing)}"
        if clock() >= end:
            return f"{waiting} after {CHECKS_WAIT // 60} minutes"
        print(f"{commit}: {waiting} yet", flush=True)
        sleep(CHECKS_LOOK)


def unchecked_releases(
    prs: Iterable[tuple[int, str]], problem: Callable[[str], str | None]
) -> list[str]:
    """The merged release PRs whose merge commit did not pass the checks."""
    return [
        f"release PR #{number}, merged at {commit}: {found}. Nothing is tagged. After a test "
        f"that fails at random: 'Re-run failed jobs' on the failed run of that commit, then on "
        f"this run once that one is green. For a real fault: merge the fix, revert {commit}, "
        f"and only then remove the '{PENDING_LABEL}' label from #{number}; the next push, or "
        f"a re-run of the newest release run, opens a new release PR"
        for number, commit in prs
        if (found := problem(commit)) is not None
    ]


def _write_output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            raise RefError("GITHUB_OUTPUT is not set")
        return
    with open(path, "a", encoding="utf-8") as output:
        output.write(f"{name}={value}\n")


def _repository() -> str:
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not repo:
        raise RefError("GITHUB_REPOSITORY is not set")
    return repo


def main(
    argv: list[str],
    root: Path = ROOT,
    *,
    pending: Callable[[str], list[tuple[int, str]]] = pending_release_prs,
    problem: Callable[[str, str], str | None] = checks_problem,
) -> int:
    command = argv[1] if len(argv) > 1 else ""
    try:
        if command == "requirement" and len(argv) == 2:
            print(install_requirement(root))
            return 0
        if command == "check" and len(argv) == 2:
            ref = read_ref(root)
            if ref is None:
                print(f"no {REF_FILE}: the manifest pin is tested")
                return 0
            _entry, _extras, version = pinned_requirement(root)
            token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
            violations = ref_violations(
                ref, version, lambda base, head: github_compare(base, head, token=token)
            )
            for violation in violations:
                print(f"error: {violation}", file=sys.stderr)
            if not violations:
                print(f"library ref {ref}: on library main, ahead of v{version}")
            return 1 if violations else 0
        if command == "installed-check" and len(argv) == 2:
            _entry, extras, _version = pinned_requirement(root)
            requires = importlib.metadata.requires(LIBRARY_NAME) or []
            unmet = unmet_dependencies(requires, extras, _installed_version)
            for line in unmet:
                print(f"error: {LIBRARY_NAME} needs {line}: refresh uv.lock", file=sys.stderr)
            return 1 if unmet else 0
        if command == "local-check" and len(argv) == 3:
            ref = read_ref(root)
            if ref is None:
                return 0
            checkout = Path(argv[2])
            if checkout_contains(checkout, ref):
                return 0
            print(
                f"error: {checkout} does not contain library commit {ref} ({REF_FILE}): "
                f"update it (git -C {checkout} pull)",
                file=sys.stderr,
            )
            return 1
        if command == "release-guard" and len(argv) == 2:
            ref_set = read_ref(root) is not None
            if ref_set:
                print(f"{REF_FILE} is set: release-please tags nothing on this run")
            repo = _repository()
            prs = pending(repo)
            if not prs:
                print("no merged release PR awaits its tag: nothing is tagged on this run")
            refusals = release_violations(root, prs)
            if not refusals and not ref_set:
                refusals = unchecked_releases(prs, lambda commit: problem(repo, commit))
            for refusal in refusals:
                print(f"error: {refusal}", file=sys.stderr)
            # Without a pending release too: one merged from here on is left to its own run.
            may_tag = bool(prs) and not ref_set and not refusals
            _write_output("may_tag", "true" if may_tag else "false")
            return 1 if refusals else 0
        if command == "commit-checks" and len(argv) == 3:
            found = problem(_repository(), argv[2])
            if found is not None:
                print(f"error: {argv[2]}: {found}", file=sys.stderr)
            return 1 if found is not None else 0
    except RefError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
