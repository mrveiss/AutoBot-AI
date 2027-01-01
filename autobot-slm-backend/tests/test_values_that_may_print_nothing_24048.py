# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24048: nobody asks for the length or the text of a value whose template can print nothing.

A template of control blocks that prints nothing gives ``""`` with older ansible-core versions and ``None`` with
2.22, where ``| length`` then stops the play. ``| default('', true)`` before it settles both; without the ``true``
it keeps the None. Names are compared over the whole ansible tree, because a fact set in one file is used in others.

Not seen: a value that prints nothing through ``lookup`` or ``include``, and a use inside a ``.j2`` file.
"""

from __future__ import annotations

import re
import warnings
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, TemplateSyntaxError, nodes

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_JINJA = Environment(  # nosec B701  # templates are parsed here and never rendered
    trim_blocks=True,  # as Ansible has it: the line end after a block prints nothing
    extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"],
)
#: Written without braces: the whole string is an expression.
_BARE = frozenset({"when", "that", "until", "failed_when", "changed_when"})
#: Directories whose files hold variables at their top level.
_VARIABLE_DIRS = frozenset({"defaults", "vars", "group_vars", "host_vars"})
_SETS_NAMES = frozenset({"vars", "set_fact", "ansible.builtin.set_fact"})
_NEEDS_TEXT = frozenset(
    {"length", "count", "trim", "lower", "upper", "split", "splitlines", "replace", "regex_replace", "regex_search"}
)


class _Loader(yaml.SafeLoader):
    """Reads ``!vault`` and ``!unsafe`` as the plain value; what they hold is no template of ours."""


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


#: What Python reads as an escape after a backslash. Any other pair keeps the backslash, with a warning.
_ESCAPES = frozenset("\\\n'\"abfnrtv01234567xNuU")


def _parse(template: str) -> nodes.Template:
    """Parse *template*, writing a kept backslash twice: the same string value, and no jinja warning.

    The playbooks hold regular expressions such as ``'\\.'``, which are right as Ansible reads them.
    """
    doubled = re.sub(r"\\(.)", lambda m: m[0] if m[1] in _ESCAPES else "\\" + m[0], template, flags=re.DOTALL)
    return _JINJA.parse(doubled)


def _prints(body: list) -> bool:
    """Whether every way through *body* prints something, if only an empty text."""
    for node in body:
        if isinstance(node, nodes.Output) and node.nodes:
            return True
        if isinstance(node, nodes.With) and _prints(node.body):
            return True
        if isinstance(node, nodes.If):
            branches = [node.body, *(branch.body for branch in node.elif_), node.else_]
            if all(_prints(branch) for branch in branches):
                return True
        if isinstance(node, nodes.For) and _prints(node.body) and _prints(node.else_):
            return True
    return False


def _can_be_nothing(value: object) -> bool:
    return isinstance(value, str) and "{%" in value and not _prints(_parse(value).body)


def _mappings(data: object) -> Iterator[dict]:
    if isinstance(data, dict):
        yield data
    for child in data.values() if isinstance(data, dict) else data if isinstance(data, list) else ():
        yield from _mappings(child)


def _names_that_can_be_nothing(data: object) -> set[str]:
    return {
        name
        for mapping in _mappings(data)
        for key in _SETS_NAMES & mapping.keys()
        if isinstance(mapping[key], dict)
        for name, value in mapping[key].items()
        if _can_be_nothing(value)
    }


def _templates(data: object, bare: bool = False) -> Iterator[str]:
    """Every string of *data* as a template; one that is an expression by its place gets its braces."""
    if isinstance(data, str):
        yield f"{{{{ {data} }}}}" if bare and "{{" not in data and "{%" not in data else data
    elif isinstance(data, list):
        for child in data:
            yield from _templates(child, bare)
    elif isinstance(data, dict):
        for key, child in data.items():
            yield from _templates(child, key in _BARE)


def _filter_name(node: nodes.Filter) -> str:
    """``ansible.builtin.split`` is ``split``."""
    return node.name.removeprefix("ansible.builtin.")


def _replaces_none(default: nodes.Filter) -> bool:
    """Whether a ``default`` replaces a None: its second argument is true, and its first is no None itself."""
    named = {kwarg.key: kwarg.value for kwarg in default.kwargs}
    fallback, flag = [*default.args, *[None] * 2][:2]
    fallback, flag = named.get("default_value", fallback), named.get("boolean", flag)
    gives_none = isinstance(fallback, nodes.Const) and fallback.value is None
    return isinstance(flag, nodes.Const) and bool(flag.value) and not gives_none


def _behind_defaults(node: nodes.Node | None) -> nodes.Node | None:
    """What a filter gets: the value behind each ``default`` that would let a None through."""
    while isinstance(node, nodes.Filter) and _filter_name(node) in ("default", "d") and not _replaces_none(node):
        node = node.node
    return node


def _names_taken_as_text(data: object) -> set[str]:
    found = set()
    for template in _templates(data):
        if "{{" not in template and "{%" not in template:
            continue
        try:
            tree = _parse(template)
        except TemplateSyntaxError:  # braces of another language in a shell command, such as docker's --format
            continue
        asked = [node.node for node in tree.find_all(nodes.Filter) if _filter_name(node) in _NEEDS_TEXT]
        asked += [node.node.node for node in tree.find_all(nodes.Call) if isinstance(node.node, nodes.Getattr)]
        found |= {node.name for node in map(_behind_defaults, asked) if isinstance(node, nodes.Name)}
    return found


def _with_its_place(path: Path, document: object) -> object:
    """*document*, with the names of a variable file under ``vars``, where a play would have them."""
    return {"vars": document} if _VARIABLE_DIRS & set(path.parts[:-1]) else document


def _documents(path: Path) -> list[object]:
    text = path.read_text(encoding="utf-8")
    return list(yaml.load_all(text, Loader=_Loader))  # nosec B506  # a SafeLoader


def _tree() -> list[tuple[str, object]]:
    found = (path.relative_to(_ANSIBLE) for kind in ("*.yml", "*.yaml") for path in _ANSIBLE.rglob(kind))
    return [
        (path.as_posix(), _with_its_place(path, document))
        for path in sorted(path for path in found if "collections" not in path.parts)
        for document in _documents(_ANSIBLE / path)
    ]


@pytest.mark.parametrize(("written", "read"), [(r"\.", r"\."), (r"\\1", r"\1"), (r"\'", "'"), (r"a\nb", "a\nb")])
def test_a_template_string_keeps_its_value_and_warns_of_nothing(written: str, read: str) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # plain jinja warns about a kept backslash such as "\\."
        tree = _parse("{{ x | search('%s') }}" % written)

    assert [node.value for node in tree.find_all(nodes.Const)] == [read]


def test_no_value_that_can_be_nothing_is_taken_as_text() -> None:
    tree = _tree()
    assert len(tree) > 100, f"the walk read {len(tree)} documents"
    names = {name for _file, data in tree for name in _names_that_can_be_nothing(data)}
    offenders = [(file, sorted(used)) for file, data in tree if (used := names & _names_taken_as_text(data))]
    assert not offenders, f"add `| default('', true)` before the filter, or make the value a list: {offenders}"


_JOINED = "{%- for s in all_services -%}{%- if s in mine -%}{{ s }}{%- endif -%}{%- endfor -%}"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (_JOINED, True),
        ("{% if a %}one{% endif %}", True),
        ("{% if a %}one{% elif b %}two{% endif %}", True),
        ("{% set x = 1 %}", True),
        ("{% set x = 1 %}\n{% if a %}one{% endif %}", True),
        ("{% if a %}one{% elif b %}two{% else %}three{% endif %}", False),
        ("{% if a %}{% if b %}one{% endif %}{% else %}two{% endif %}", True),
        ("{% if a %}one{% endif %}{{ b }}", False),
        ("{% with x = 1 %}known{% endwith %}", False),
        ("{% with x = 1 %}{% if a %}one{% endif %}{% endwith %}", True),
        ("{{ a }}", False),
        ("plain", False),
    ],
)
def test_the_guard_knows_which_template_can_print_nothing(value: str, expected: bool) -> None:
    assert _can_be_nothing(value) is expected


@pytest.mark.parametrize(
    ("task", "expected"),
    [
        ({"when": "sid | length > 0"}, {"sid"}),
        ({"when": ["other", "sid | trim | length > 0"]}, {"sid"}),
        ({"debug": {"msg": "{{ sid.split(',') }}"}}, {"sid"}),
        ({"when": "sid | default('', true) | length > 0"}, set()),
        ({"when": "sid | default('', boolean=true) | length > 0"}, set()),
        ({"when": "sid | default('') | length > 0"}, {"sid"}),
        ({"when": "sid | default(none, true) | length > 0"}, {"sid"}),
        ({"when": "sid | d('', false) | trim | length > 0"}, {"sid"}),
        ({"when": "sid | ansible.builtin.split(',') | length > 0"}, {"sid"}),
        ({"when": "sid | ansible.builtin.default('') | length > 0"}, {"sid"}),
        ({"when": "sid | ansible.builtin.default('', true) | length > 0"}, set()),
        ({"debug": {"msg": "sid | length > 0"}}, set()),
        ({"when": "sid is defined"}, set()),
    ],
)
def test_the_guard_sees_a_value_taken_as_text(task: dict, expected: set) -> None:
    assert _names_taken_as_text([task]) == expected


def test_the_template_of_24048_is_found_in_a_fact_and_in_vars() -> None:
    assert _names_that_can_be_nothing([{"ansible.builtin.set_fact": {"sid": _JOINED}}]) == {"sid"}
    assert _names_that_can_be_nothing([{"block": [{"vars": {"sid": _JOINED}}]}]) == {"sid"}


@pytest.mark.parametrize(
    ("file", "expected"),
    [("roles/a/defaults/main.yml", {"sid"}), ("group_vars/all.yml", {"sid"}), ("playbooks/vars.yml", set())],
)
def test_the_names_of_a_variable_file_are_found(file: str, expected: set) -> None:
    assert _names_that_can_be_nothing(_with_its_place(Path(file), {"sid": _JOINED})) == expected
