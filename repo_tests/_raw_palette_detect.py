# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Detector for raw Tailwind palette classes in `.vue` markup (#14580), and in every SLM source (#17566).

`stylelint`'s `color-no-hex` reads `<style>` blocks only. A class written
straight into a template -- `bg-red-50`, `text-gray-700`, `dark:border-blue-500/30`
-- bypasses the design tokens entirely, so a light-red banner stays light-red in
a dark theme and the SLM control plane (6,214 of them) cannot follow a theme at
all.

What counts: a utility prefix (`bg`, `text`, `border`, `ring`, `from`/`via`/`to`,
`divide`, `fill`, `stroke`, `outline`, `decoration`, `accent`, `caret`,
`placeholder`, `shadow`) + a Tailwind palette family + a numeric step of two or three
digits (50, 100..900, 950, and off-scale ones such as 750),
optionally `/opacity`, anywhere in a `.vue` file outside its `<style>` blocks.
A variant prefix (`hover:`, `dark:`, `md:`) does not hide it.

`bg-white` has no step, so it is a separate sweep over the control plane only (#22340,
``white_surfaces``): a white panel ignores the theme just as `bg-gray-50` does.

What does not: `text-black` (no step), the design-system utilities
(`bg-autobot-bg-card`), and `@apply` lines inside `<style>`, which `<style>`
scanning owns.

Keyed by the class literal, not the file, for the reason `_hardcoded_colour_detect`
gives: the repetition is the defect, and a per-file pin would list frontend
paths in `repo_tests`. The control plane's keys carry ``SLM_KEY_PREFIX`` so the
two apps keep separate counts.
"""

from __future__ import annotations

import re
from pathlib import Path

from repo_tests._hardcoded_colour_detect import REACH_IMPORTANT_FILES, _important_scanned_files

_FRONTEND = Path("autobot-frontend/src")
_SLM_FRONTEND = Path("autobot-slm-frontend/src")
SLM_KEY_PREFIX = "slm:"
#: The control plane is held to zero in every source kind that can carry a utility class.
SLM_SUFFIXES = (".vue", ".ts", ".css")

_PALETTES = (
    "slate|gray|grey|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|"
    "teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose|blueGray"
)
_PREFIXES = (
    "bg|text|border|border-[trblxy]|ring|ring-offset|from|via|to|divide|fill|stroke|"
    "outline|decoration|accent|caret|placeholder|shadow"
)
RAW_PALETTE_CLASS = re.compile(rf"(?<![\w-])(?:{_PREFIXES})-(?:{_PALETTES})-\d{{2,3}}(?:/\d{{1,3}})?(?![\w-])")
#: `bg-white` in any spelling: a variant (`dark:bg-white`), an opacity (`bg-white/10`), a selector (`.bg-white`).
WHITE_SURFACE = re.compile(r"(?<![\w-])bg-white(?:/(?:\d{1,3}|\[[^\]\s]+\]))?(?![\w-])")
#: The one shape that stays white in every theme: a switch thumb or radio dot on a coloured fill
#: (docs/developer/DESIGN_SYSTEM.md). It is round and has a fixed width and height.
_KNOB = tuple(re.compile(rf"(?<![\w:-]){c}(?![\w-])") for c in ("rounded-full", r"h-[\d.]+", r"w-[\d.]+"))
_QUOTES = "\"'`"
_STYLE_BLOCK = re.compile(r"<style\b[^>]*>.*?</style>", re.DOTALL | re.IGNORECASE)


#: The population is every `.vue` in both apps -- exactly what the `!important` sweep
#: (#17567) opens -- so this ratchet shares that ONE reach declaration (floor, growth and
#: verdicts live with it) instead of declaring a second for the same files.
REACH_PALETTE_FILES = REACH_IMPORTANT_FILES
scanned_files = _important_scanned_files


def _scan_text(path: Path, prefix: str) -> dict[str, int]:
    """The control plane's HTML entry point: a `<body class>` there styles every page (#17566)."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    counts: dict[str, int] = {}
    for hit in RAW_PALETTE_CLASS.findall(text):
        counts[prefix + hit] = counts.get(prefix + hit, 0) + 1
    return counts


def scan_tree(
    base: Path,
    prefix: str = "",
    suffixes: tuple[str, ...] = (".vue",),
    read_style: bool = False,
) -> dict[str, int]:
    """``class literal -> count`` over one app's sources.

    ``read_style`` keeps `<style>` blocks (and `@apply` lines) in view; the control plane
    reads them, plus its `.ts` and `.css` sources, because its exit is zero everywhere
    (#17566, #17567) -- a palette class in `utils/node-status.ts` or an `@apply` in
    `main.css` is the same defect as one in a template.
    """
    counts: dict[str, int] = {}
    for path in sorted(base.rglob("*.vue") if suffixes == (".vue",) else base.rglob("*")):
        if "node_modules" in path.parts or path.suffix not in suffixes or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if not read_style:
            text = _STYLE_BLOCK.sub("", text)
        for hit in RAW_PALETTE_CLASS.findall(text):
            key = prefix + hit
            counts[key] = counts.get(key, 0) + 1
    return counts


def _is_knob(text: str, start: int, end: int) -> bool:
    """Whether the quoted class list around ``text[start:end]`` describes a round, fixed-size knob."""
    left = max(text.rfind(q, 0, start) for q in _QUOTES)
    right = min((at for at in (text.find(q, end) for q in _QUOTES) if at != -1), default=-1)
    if left == -1 or right == -1:
        return False
    classes = text[left + 1 : right]
    return not set(classes) & set("<>{};") and all(part.search(classes) for part in _KNOB)


def white_surfaces(repo: Path) -> list[str]:
    """``path:line`` of every `bg-white` in the control plane that is not a knob (#22340)."""
    base = repo / _SLM_FRONTEND
    found: list[str] = []
    for path in sorted(base.rglob("*")):
        if "node_modules" in path.parts or path.suffix not in SLM_SUFFIXES or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for hit in WHITE_SURFACE.finditer(text):
            if path.suffix == ".css" or not _is_knob(text, *hit.span()):
                line = text.count("\n", 0, hit.start()) + 1
                found.append(f"{path.relative_to(repo).as_posix()}:{line}")
    return found


def scan(repo: Path) -> dict[str, int]:
    """The sweep over both apps."""
    counts = scan_tree(repo / _FRONTEND)
    slm = repo / _SLM_FRONTEND
    if slm.is_dir():
        counts.update(scan_tree(slm, SLM_KEY_PREFIX, SLM_SUFFIXES, read_style=True))
        counts.update(_scan_text(slm.parent / "index.html", SLM_KEY_PREFIX))
    return counts
