# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every colour utility a user-app template uses is one that some CSS produces (#23138).

**The defect.** ``text-tertiary`` and ``bg-bg-secondary`` look like Tailwind utilities, but no rule and no
``@theme`` entry defines them. Tailwind emits nothing for an unknown name, so the element silently keeps
the colour it inherits. About 120 such classes sat in the user app's templates.

**The boundary.** Class tokens in the templates of ``autobot-frontend/src`` that start with a colour
prefix (``bg-``, ``text-``, ``border-`` and the rest of ``_PREFIX``): the whole static ``class``, and
the strings and quoted object keys of a ``:class``. A token is defined when it is

- a class in a tracked CSS file, in an unscoped ``<style>``, or in the file's own ``<style>``;
- an ``@utility``, or an ``@theme`` entry of a namespace its prefix reads (``_NAMESPACES``): ``bg-card``
  comes from ``--background-color-card``, and ``--color-<name>`` serves every prefix;
- one of Tailwind's own colours, or one of its non-colour utilities with the same prefix.

**The blind spots.** Arbitrary values (``bg-[...]``), names built from ``${...}``, and class strings
kept in script code are not judged; nor are utilities without a colour prefix. There are no exceptions.
"""

from __future__ import annotations

import re

import pytest
from repo_tests._hardcoded_colour_detect import REACH_CLASS_FORM_FILES
from repo_tests._paths import repo_root

from tools.lint._comment_syntax import strip_block_comments, strip_html_comments

_APP = "autobot-frontend/src/"

_TEMPLATE = re.compile(r"<template>(.*)</template>", re.S)
_STYLE = re.compile(r"<style([^>]*)>(.*?)</style>", re.S)
_CSS_CLASS = re.compile(r"\.(-?[A-Za-z_][\w-]*)")
_UTILITY = re.compile(r"@utility\s+([\w-]+)")
_THEME = re.compile(r"@theme[^{]*\{(.*?)\n\}", re.S)
_THEME_NAME = re.compile(
    r"--(background-color|border-color|divide-color|text-color|text-decoration-color|ring-offset-color|ring-color"
    r"|outline-color|accent-color|caret-color|placeholder-color|fill|stroke|color|text)-([\w-]+)\s*:"
)
#: The ``@theme`` namespaces a prefix reads besides ``--color-*``, as Tailwind 4 resolves them.
#: ``border`` serves every side (``border-b-...``).
_NAMESPACES = {
    "bg": ("background-color",),
    "from": ("background-color",),
    "via": ("background-color",),
    "to": ("background-color",),
    "text": ("text-color", "text"),
    "border": ("border-color",),
    "divide": ("divide-color", "border-color"),
    "ring": ("ring-color",),
    "ring-offset": ("ring-offset-color",),
    "outline": ("outline-color",),
    "fill": ("fill",),
    "stroke": ("stroke",),
    "accent": ("accent-color",),
    "caret": ("caret-color",),
    "placeholder": ("placeholder-color",),
    "decoration": ("text-decoration-color",),
}

_CLASS = re.compile(r"""(:|v-bind:)?(?<![\w])[\w-]*class="([^"]*)\"""")
_COMPARED = re.compile(r"[=!]==?\s*(['`])[^'`]*\1")
_STRING = re.compile(r"(['`])([^'`]*)\1")
_INTERPOLATION = re.compile(r"\$\{[^}]*\}")

_PREFIX = re.compile(
    r"^(bg|text|border-[trblxyse]|border|ring-offset|ring|divide|outline|fill|stroke|from|via|to|accent|caret"
    r"|placeholder|decoration)-(\w[\w-]*)$"
)
#: A width (`border-2`, `ring-offset-2`) or one of Tailwind's own colours.
_WIDTH_OR_TAILWIND_COLOUR = re.compile(
    r"^(?:\d+|transparent|current|inherit|white|black|none"
    r"|(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet"
    r"|purple|fuchsia|pink|rose)-(?:50|[1-9]00|950))$"
)
#: Tailwind's utilities that share a colour prefix but set something else.
_NOT_A_COLOUR = {
    "bg": r"auto|cover|contain|fixed|local|scroll|center|top|bottom|left|right|repeat(?:-.+)?|no-repeat"
    r"|(?:gradient|linear)-to-[trbl]{1,2}|radial|conic|clip-.+|origin-.+|blend-.+",
    "text": r"xs|sm|base|lg|[2-9]?xl|left|center|right|justify|start|end|wrap|nowrap|balance|pretty|ellipsis|clip",
    "border": r"[trblxyse]|solid|dashed|dotted|double|hidden|collapse|separate|spacing-.+",
    "ring": r"inset",
    "divide": r"[xy]|[xy]-(?:\d+|reverse)|solid|dashed|dotted|double",
    "outline": r"offset-\d+|hidden|solid|dashed|dotted|double",
    "decoration": r"solid|dashed|dotted|double|wavy|auto|from-font|clone|slice",
}


def css_names(css: str) -> set[str]:
    """Every class *css* produces: its rules, its ``@utility`` blocks, and its theme entries."""
    css = strip_block_comments(css)
    names = set(_CSS_CLASS.findall(css)) | set(_UTILITY.findall(css))
    for block in _THEME.findall(css):
        # Keyed as `<namespace>:<name>`, which no class can be called.
        names |= {f"{kind}:{name}" for kind, name in _THEME_NAME.findall(block)}
    return names


def template_classes(source: str) -> list[str]:
    """The class tokens written in *source*'s template."""
    template = _TEMPLATE.search(source)
    if template is None:
        return []
    literals: list[str] = []
    for bound, value in _CLASS.findall(strip_html_comments(template.group(1))):
        literals += [text for _, text in _STRING.findall(_COMPARED.sub("", value))] if bound else [value]
    return [token for text in literals for token in _INTERPOLATION.sub("${}", text).split()]


def is_undefined(token: str, defined: set[str]) -> bool:
    """True when *token* is written as a colour utility and nothing in *defined* or Tailwind makes it one."""
    if any(mark in token for mark in "[($"):
        return False
    name = token.rsplit(":", 1)[-1].strip("!").split("/")[0]
    match = _PREFIX.match(name)
    if name in defined or match is None:
        return False
    prefix, value = match.groups()
    if _WIDTH_OR_TAILWIND_COLOUR.match(value):
        return False
    family = "border" if prefix.startswith("border-") else prefix
    if any(f"{space}:{value}" in defined for space in ("color", *_NAMESPACES[family])):
        return False
    other = _NOT_A_COLOUR.get(prefix)
    return other is None or re.fullmatch(other, value) is None


def undefined_in(source: str, shared: set[str]) -> list[str]:
    own = css_names("\n".join(body for _, body in _STYLE.findall(source)))
    defined = shared | own
    return sorted({token for token in template_classes(source) if is_undefined(token, defined)})


def _shared_names(sources: dict[str, str]) -> set[str]:
    sheets = [text for rel, text in sources.items() if rel.endswith(".css")]
    for rel, text in sources.items():
        if rel.endswith(".vue"):
            sheets += [body for attributes, body in _STYLE.findall(text) if "scoped" not in attributes]
    return css_names("\n".join(sheets))


_CSS = """
@theme {
  --color-autobot-bg-elevated: var(--bg-elevated);
  --text-2xs: 0.6rem;
  --background-color-card: var(--card-bg);
  --text-color-muted: var(--text-muted);
  --border-color-default: var(--border-default);
  --ring-offset-color-page: var(--bg-primary);
  --text-decoration-color-link: var(--color-info);
}
@utility btn-primary { color: red; }
.text-code { font-family: monospace; }
/* .bg-commented { color: red; } */
"""


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        ('<div class="bg-panel border border-missing" />', ["bg-panel", "border-missing"]),
        ("<div :class=\"on ? 'bg-panel/50' : 'bg-white'\" />", ["bg-panel/50"]),
        ('<div class="bg-card/50 from-card hover:text-muted border-default border-b-default divide-default" />', []),
        ('<div class="text-card bg-default ring-muted" />', ["bg-default", "ring-muted", "text-card"]),
        ('<div class="ring-offset-page decoration-link ring-page text-link!" />', ["ring-page", "text-link!"]),
        ("<div :class=\"{ 'hover:text-primary': on }\" />", ["hover:text-primary"]),
        ('<div class="focus:border-color-primary bg-commented" />', ["bg-commented", "focus:border-color-primary"]),
        ('<div class="border-b-missing" />', ["border-b-missing"]),
        ('<div class="text-color-muted" />', ["text-color-muted"]),
        ('<div class="bg-autobot-bg-elevated hover:bg-autobot-bg-elevated/50 text-2xs text-code" />', []),
        ('<div class="border-b-2 ring-offset-2 outline-offset-1 border-dashed text-sm text-center" />', []),
        ('<div class="bg-red-500 text-white to-transparent" />', []),
        ('<div class="border-s-[3px] bg-[var(--surface)] text-own" />', []),
        ("<div :class=\"mode === 'text-only' ? 'btn-primary' : `bg-${tone}`\" />", []),
        ('<!-- <div class="bg-panel" /> --><div />', []),
    ],
)
def test_planted_samples(markup: str, expected: list[str]) -> None:
    source = f"<template>{markup}</template>\n<style scoped>\n.text-own {{ color: red; }}\n</style>\n"
    assert undefined_in(source, css_names(_CSS)) == expected


def test_a_scoped_rule_does_not_define_the_class_for_another_file() -> None:
    sources = {
        "A.vue": "<style scoped>.bg-mine { color: red; }</style>",
        "B.vue": "<style>.bg-shared { color: red; }</style>",
    }
    names = _shared_names(sources)
    assert "bg-shared" in names
    assert "bg-mine" not in names


def test_every_colour_utility_in_the_user_app_is_defined() -> None:
    root = repo_root()
    files = [rel for rel in REACH_CLASS_FORM_FILES.examined(root) if rel.startswith(_APP)]
    sources = {rel: (root / rel).read_text(encoding="utf-8") for rel in files if rel.endswith((".vue", ".css"))}
    shared = _shared_names(sources)
    read = {"color:autobot-bg-elevated", "background-color:card", "text-color:primary", "border-color:default"}
    assert read <= shared, f"the @theme block was not read ({read - shared}), so defined utilities look undefined"
    pages = {rel: text for rel, text in sources.items() if rel.endswith(".vue")}
    found = {rel: hits for rel, text in pages.items() if (hits := undefined_in(text, shared))}
    assert not found, (
        f"these classes have no CSS, so they do nothing (#23138): {found}. "
        "Use a colour from @theme in src/assets/tailwind.css, e.g. bg-autobot-bg-elevated or border-autobot-border."
    )
