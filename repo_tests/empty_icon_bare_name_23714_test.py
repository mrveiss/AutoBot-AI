# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No empty ``<i>`` takes a bare icon name as its class (#23714).

**The defect.** ``<i :class="loading ? 'fas fa-spinner fa-spin' : 'sync-alt'"></i>`` draws nothing
when idle: Font Awesome needs ``fas fa-sync-alt`` and no rule exists for the bare name. The names
are those of the ``Icon`` component, so ``<Icon :name="..." />`` is what was meant.

**The boundary.** Every empty ``<i>`` in the template of a ``.vue`` file in both frontends. A class
value fails when the static ``class`` together with one literal of the ``:class`` (a string or an
object key) holds a name from ``BaseIcon.vue``'s registry and no Font Awesome class. Comments are skipped, and
a string that is only compared with (``x === 'lock'``) is not a class.

**The blind spot.** A name the script computes (``:class="iconFor(x)"``) is not read. There are no
exceptions, and there is no pin to add one to.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from repo_tests._hardcoded_colour_detect import REACH_CLASS_FORM_FILES
from repo_tests._paths import repo_root

from tools.lint._comment_syntax import strip_html_comments

_ICON_COMPONENT = "libs/autobot-ui/src/components/BaseIcon.vue"
_REGISTRY = re.compile(r"export const ICONS = \{(.*?)\n\}", re.S)
_REGISTRY_KEY = re.compile(r"^\s*'?([a-z][\w-]*)'?\s*:", re.M)
_TEMPLATE = re.compile(r"<template>(.*)</template>", re.S)
_EMPTY_I = re.compile(r"""<i(\s(?:[^>"']|"[^"]*"|'[^']*')*?)(?:/>|>\s*</i>)""")
_CLASS = re.compile(r"""(?<![\w-])(:|v-bind:)?class="([^"]*)\"""")
_COMPARED = re.compile(r"[=!]==?\s*(['`])[^'`]*\1")
_STRING = re.compile(r"(['`])([^'`]*)\1")
_BARE_KEY = re.compile(r"[{,]\s*([A-Za-z]\w*)\s*:")
_FONT_AWESOME = re.compile(r"^fa(?:[srlbd]|-.+)?$")


def icon_names(root: Path) -> frozenset[str]:
    """The names ``Icon`` can draw, read from its registry."""
    registry = _REGISTRY.search((root / _ICON_COMPONENT).read_text(encoding="utf-8"))
    return frozenset(_REGISTRY_KEY.findall(registry.group(1))) if registry else frozenset()


def _class_states(attributes: str) -> list[str]:
    """The static class joined with each literal of the bound one, or the static class alone."""
    static: list[str] = []
    literals: list[str] = []
    for bound, value in _CLASS.findall(attributes):
        if not bound:
            static.append(value)
            continue
        expression = _COMPARED.sub("", value)
        literals += [text for _, text in _STRING.findall(expression)]
        literals += _BARE_KEY.findall(_STRING.sub("''", expression))
    return [" ".join([*static, literal]) for literal in literals or [""]]


def bare_icon_names(source: str, names: frozenset[str]) -> list[str]:
    """Each bare icon name an empty ``<i>`` in *source*'s template uses as a class."""
    template = _TEMPLATE.search(source)
    if template is None:
        return []
    found: list[str] = []
    for attributes in _EMPTY_I.findall(strip_html_comments(template.group(1))):
        for state in _class_states(attributes):
            tokens = state.split()
            if not any(_FONT_AWESOME.match(token) for token in tokens):
                found += [token for token in tokens if token in names]
    return found


_NAMES = frozenset({"sync-alt", "check", "lock", "spinner"})


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        ("<i :class=\"busy ? 'fas fa-spinner fa-spin' : 'sync-alt'\"></i>", ["sync-alt"]),
        ('<i class="sync-alt"></i>', ["sync-alt"]),
        ('<i class="big check" />', ["check"]),
        ("<i :class=\"{ 'fas fa-spinner': busy, check: done }\"></i>", ["check"]),
        ('<i :class="{ \'lock\': locked }"\n  aria-hidden="true">\n</i>', ["lock"]),
        ('<i v-if="a > b" :class="[\'lock\']"></i>', ["lock"]),
        ('<i class="fas fa-lock"></i>', []),
        ("<i class=\"lock\" :class=\"open ? 'fas fa-unlock' : 'fas fa-lock'\"></i>", []),
        ("<i class=\"lock\" :class=\"open ? 'fas fa-unlock' : ''\"></i>", ["lock"]),
        ("<i :class=\"['fas', busy ? 'fa-spinner' : 'fa-check']\"></i>", []),
        ("<i :class=\"mode === 'lock' ? 'fas fa-lock' : 'fas fa-check'\"></i>", []),
        ('<i class="check">text</i>', []),
        ('<!-- <i class="check"></i> --><Icon name="check" />', []),
        ('<img class="check" />', []),
    ],
)
def test_planted_samples(markup: str, expected: list[str]) -> None:
    assert bare_icon_names(f"<template>{markup}</template>", _NAMES) == expected


def test_no_empty_i_uses_a_bare_icon_name() -> None:
    root = repo_root()
    names = icon_names(root)
    assert {"sync-alt", "chevron-down", "spinner"} <= names, f"the ICONS registry was not read from {_ICON_COMPONENT}"
    files = [rel for rel in REACH_CLASS_FORM_FILES.examined(root) if rel.endswith(".vue")]
    found = {rel: hits for rel in files if (hits := bare_icon_names((root / rel).read_text(encoding="utf-8"), names))}
    assert not found, (
        f"an empty <i> with a bare icon name draws nothing (#23714): {found}. "
        'Render <Icon :name="..." :spin="..." /> instead; do not add an `fas fa-` prefix.'
    )
