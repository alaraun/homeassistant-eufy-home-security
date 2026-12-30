# Contributing

## Setup

The integration is developed against the
[eufy-home-security](https://github.com/alaraun/python-eufy-home-security) library,
checked out beside this repository:

```
git clone https://github.com/alaraun/python-eufy-home-security \
    python-eufy_home_security
git clone https://github.com/alaraun/homeassistant-eufy-home-security \
    homeassistant-eufy_home_security
cd homeassistant-eufy_home_security
uv sync                  # the dev venv imports ../python-eufy_home_security, editable
```

Without the library checkout, `uv sync --no-sources` installs the library release the
manifest pins from PyPI.

## The loop

What CI runs, from the activated venv (`source .venv/bin/activate`):

```
pytest                                   # parallel by default (pyproject addopts)
ruff check && ruff format --check
mypy custom_components tests scripts
```

Tests run with the library's short test timeouts, since the fakes answer at once.
`@pytest.mark.real_library_waits` keeps the real ones. Use it for a test about their values (a
cap that must cover them), and for one that shows the integration's own limit ends a wait, or
that a command is not held up by one: the short library timeout could end it first. A test that
runs longer than 30 s fails.

CI splits pytest over four jobs; `TEST_SHARD=0/4 pytest` runs the first one's share. The
check `checks` passes when every job passed. After a merge the tests are skipped when the
pull request passed and its branch held all of `main`: the merged files are then the tested ones.

### HomeBase card geometry tests

CI does not run these. After a change to the HomeBase card's layout or pagination, run
its regression tests with Node.js's built-in test runner (tested on Node.js 24); no npm
dependencies or running Home Assistant instance are needed. From the repository root:

```
node --test tests/test_homebase_geometry.cjs
```

## A change that needs new library code

The integration's `main` branch may use library code that is merged on the library's
`main` branch but not released yet:

1. Change the library first; its pull request is merged to the library's `main`.
2. In the integration pull request, write the merged library commit (the full SHA, one
   line) into `.github/library-ref`. CI then installs the library from that commit
   instead of the PyPI pin, after checking that the commit is on the library's `main`
   and newer than the pinned release. The manifest keeps the PyPI pin.
3. Keep the library checkout at or after that commit: `tests/test_library_ref.py` fails
   when it is older. When the library's dependencies changed, run `uv lock` with the
   checkout there; CI fails when an installed dependency does not meet the library's.

Without the library checkout, install the ref's commit after `uv sync --no-sources`:
`uv pip install --no-deps "$(python scripts/library_ref.py requirement)"`.

While `.github/library-ref` exists, no integration release is tagged: do not merge the
release PR then. Once the library is released, one pull request bumps the pin (the
manifest requirement, the dev dependency group in `pyproject.toml`, `uv.lock` and the
pinned requirement in `tests/test_packaging.py`) and deletes the file; CI refuses a ref
that the pinned release already contains.

## Releases

release-please keeps a release pull request open; merging it starts a release. The release
workflow then waits until `checks`, `validate` and `validate-hacs` have passed on the merge
commit, and only then creates the tag and the GitHub release. If one of them fails, nothing is
released, however green later commits are, and the release run says what to do:

- a test that fails at random: *Re-run failed jobs* on the failed run of that commit, then on
  the release run once that one is green;
- a real fault: merge the fix, then revert the merge commit of the release pull request, and
  only then remove its `autorelease: pending` label. The next push to `main`, or a re-run of
  the newest release run, opens a new release pull request. Without the label and before the
  revert, release-please would propose a wrong version.
