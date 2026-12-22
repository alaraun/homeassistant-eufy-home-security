"""Every repair links its documentation: static checks over the code, strings and docs.

Each issue's ``learn_more_url`` points at its row of the repairs table in
docs/troubleshooting.md (an ``<a id>`` anchor), and each fix form carries the same link
in its text, since Home Assistant's fix dialog shows the description, not the link.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any

from custom_components.eufy_home_security import const, errors

REPO_ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_ROOT = REPO_ROOT / "custom_components" / "eufy_home_security"
DOCS_ROOT = REPO_ROOT / "docs"
TROUBLESHOOTING = DOCS_ROOT / "troubleshooting.md"
STRINGS = INTEGRATION_ROOT / "strings.json"
DOCS_LINK = "[Troubleshooting]({docs_url})"


def _issues() -> dict[str, Any]:
    issues: dict[str, Any] = json.loads(STRINGS.read_text())["issues"]
    return issues


def _anchors(path: Path) -> list[str]:
    """The ``id`` anchors and GitHub heading slugs of a docs page."""
    text = path.read_text()
    ids = re.findall(r'<a id="([^"]+)"></a>', text)
    slugs = [
        re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")
        for heading in re.findall(r"^#{1,6} (.+)$", text, flags=re.MULTILINE)
    ]
    return ids + slugs


def _repair_section() -> str:
    text = TROUBLESHOOTING.read_text()
    start = text.index("## Repair issues\n")
    return text[start : text.index("\n## ", start + 1)]


def _docs_target(url: str) -> tuple[Path, str]:
    assert url.startswith(const.DOCS_URL), url
    page, _, anchor = url.removeprefix(const.DOCS_URL).partition("#")
    return DOCS_ROOT / page, anchor


def test_every_issue_key_maps_to_a_row_anchor_and_no_other_key_does() -> None:
    """The mapping covers exactly the issue keys of strings.json."""
    assert set(errors.REPAIR_DOCS_ANCHORS) == set(_issues())


def test_every_mapped_anchor_is_a_row_of_the_repairs_table() -> None:
    """Each anchor sits once in the repairs section, at the start of a table row."""
    section = _repair_section()
    for anchor in set(errors.REPAIR_DOCS_ANCHORS.values()):
        assert section.count(f'id="{anchor}"') == 1, anchor
        assert f'\n| <a id="{anchor}"></a>' in section, anchor
    assert TROUBLESHOOTING.read_text().count('id="repair-') == len(
        set(errors.REPAIR_DOCS_ANCHORS.values())
    )


def test_every_repair_row_has_one_anchor_named_after_an_issue_key() -> None:
    """No row of the table goes without an anchor; each is ``repair-`` plus a key."""
    rows = [
        line
        for line in _repair_section().splitlines()
        if line.startswith("| ") and "---" not in line
    ][1:]
    assert rows
    keys = {key.replace("_", "-") for key in _issues()}
    for row in rows:
        found = re.findall(r'<a id="repair-([a-z0-9-]+)"></a>', row)
        assert len(found) == 1, row
        assert found[0] in keys, row


def test_every_learn_more_url_of_the_docs_resolves_to_a_page_and_anchor() -> None:
    """Each issue's URL and each docs URL constant name a docs page with that anchor."""
    urls = [errors.issue_docs_url(key) for key in _issues()]
    urls += [
        value
        for name, value in vars(const).items()
        if name.endswith("_DOCS_URL") and value.startswith(const.DOCS_URL)
    ]
    assert const.FIREWALL_DOCS_URL in urls
    for url in urls:
        page, anchor = _docs_target(url)
        assert page.is_file(), url
        assert anchor in _anchors(page), url


def _create_issue_calls() -> list[tuple[Path, ast.Call]]:
    calls = []
    for path in sorted(INTEGRATION_ROOT.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "async_create_issue"
            ):
                calls.append((path, node))
    return calls


def test_every_created_issue_passes_its_own_learn_more_url() -> None:
    """Each call links its translation key's row, or a named docs URL constant."""
    calls = _create_issue_calls()
    assert len(calls) >= 19
    for path, call in calls:
        where = f"{path.name}:{call.lineno}"
        keywords = {kw.arg: kw.value for kw in call.keywords}
        assert "learn_more_url" in keywords, where
        url = keywords["learn_more_url"]
        if isinstance(url, ast.Name):
            assert url.id.endswith("_DOCS_URL"), where
            continue
        assert isinstance(url, ast.Call), where
        assert isinstance(url.func, ast.Name), where
        assert url.func.id == "issue_docs_url", where
        assert ast.dump(url.args[0]) == ast.dump(keywords["translation_key"]), where


def _fix_flow_keys() -> dict[str, str]:
    """Fix-flow class name -> its issue key, from ``async_create_fix_flow``."""
    tree = ast.parse((INTEGRATION_ROOT / "repairs.py").read_text())
    names = {name: value for name, value in vars(const).items() if name.startswith("ISSUE_")}
    flows = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and isinstance(node.body[0], ast.Return):
            returned = node.body[0].value
            prefix = next(
                (
                    sub.id
                    for sub in ast.walk(node.test)
                    if isinstance(sub, ast.Name) and sub.id.startswith("ISSUE_")
                ),
                None,
            )
            if prefix and isinstance(returned, ast.Call) and isinstance(returned.func, ast.Name):
                flows[returned.func.id] = names[prefix]
    return flows


def test_every_fix_form_passes_its_issue_docs_url() -> None:
    """Each form and menu of a fix flow passes ``docs_url`` for the issue it fixes."""
    flows = _fix_flow_keys()
    assert set(flows.values()) == {key for key, text in _issues().items() if "fix_flow" in text}
    tree = ast.parse((INTEGRATION_ROOT / "repairs.py").read_text())
    for cls in (node for node in tree.body if isinstance(node, ast.ClassDef)):
        if cls.name not in flows:
            continue
        forms = [
            node
            for node in ast.walk(cls)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("async_show_form", "async_show_menu")
        ]
        assert forms, cls.name
        for form in forms:
            placeholders = next(
                kw.value for kw in form.keywords if kw.arg == "description_placeholders"
            )
            assert isinstance(placeholders, ast.Dict), cls.name
            values = {
                key.id: value
                for key, value in zip(placeholders.keys, placeholders.values, strict=True)
                if isinstance(key, ast.Name)
            }
            assert "_DOCS_URL" in values, f"{cls.name}:{form.lineno}"
            value = values["_DOCS_URL"]
            assert isinstance(value, ast.Call), cls.name
            assert isinstance(value.func, ast.Attribute), cls.name
            assert value.func.attr == "issue_docs_url", cls.name
            arg = value.args[0]
            assert isinstance(arg, ast.Name), cls.name
            assert getattr(const, arg.id) == flows[cls.name], f"{cls.name}:{form.lineno}"


def test_every_fix_form_text_links_its_troubleshooting_row() -> None:
    """Each fix step's description holds the link, in strings.json and en.json alike."""
    translations = json.loads((INTEGRATION_ROOT / "translations" / "en.json").read_text())
    for strings in (_issues(), translations["issues"]):
        fixable = {key: text for key, text in strings.items() if "fix_flow" in text}
        assert fixable
        for key, text in fixable.items():
            steps = text["fix_flow"]["step"]
            for step_id, step in steps.items():
                assert DOCS_LINK in step["description"], f"{key}.{step_id}"
