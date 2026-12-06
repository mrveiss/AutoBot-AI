#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Drop main-app locale values that are byte-identical to ``en.json`` (#22746).

``autobot-frontend/src/i18n/index.ts`` sets ``fallbackLocale: 'en'`` and no
locale has its own fallback chain, so a key absent from ``de.json`` renders the
English string exactly as a copy of it would. A copy is dead weight and a merge
conflict; ``scripts/list_untranslated.py`` already counts a missing key as
untranslated, so pruning loses no information.

    python3 scripts/prune_locale_english_copies.py            # rewrite the files
    python3 scripts/prune_locale_english_copies.py --check    # exit 1 if any file would change

Idempotent, stdlib only. This is the ONE definition of "English copy":
``repo_tests/locale_english_copies_22746_test.py`` calls ``prune_english_copies`` too.
The top-level ``_meta`` block is file metadata, not a message, and is kept.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

LOCALES = Path(__file__).resolve().parent.parent / "autobot-frontend" / "src" / "i18n" / "locales"
KEEP_KEYS = frozenset({"_meta"})


def _same(value: Any, other: Any) -> bool:
    """Equal in type and value all the way down (``True == 1`` and ``[True] == [1]`` must not count)."""
    if type(value) is not type(other):
        return False
    if isinstance(value, list):
        return len(value) == len(other) and all(_same(a, b) for a, b in zip(value, other))
    return value == other


def _is_copy(present: bool, value: Any, en_value: Any) -> bool:
    """A leaf of the same type and value as English, arrays compared element by element."""
    return present and not isinstance(value, dict) and _same(value, en_value)


def prune_english_copies(locale: dict, english: dict, top: bool = True) -> tuple[dict, int]:
    """Return *locale* without the leaves equal to English at the same path, and the count dropped."""
    out: dict[str, Any] = {}
    removed = 0
    for key, value in locale.items():
        en_value = english.get(key)
        if top and key in KEEP_KEYS:
            out[key] = value
        elif isinstance(value, dict) and isinstance(en_value, dict):
            child, dropped = prune_english_copies(value, en_value, top=False)
            removed += dropped
            if child:
                out[key] = child
        elif _is_copy(key in english, value, en_value):
            removed += 1
        else:
            out[key] = value
    return out, removed


def render(tree: dict) -> str:
    """The on-disk format of the locale files: 2-space indent, UTF-8 text, trailing newline."""
    return json.dumps(tree, ensure_ascii=False, indent=2) + "\n"


def english_copy_counts(locales: Path = LOCALES) -> dict[str, int]:
    """Per non-English locale, how many English copies it still holds."""
    english = json.loads((locales / "en.json").read_text(encoding="utf-8"))
    counts: dict[str, int] = {}
    for path in sorted(locales.glob("*.json")):
        if path.stem != "en":
            counts[path.stem] = prune_english_copies(json.loads(path.read_text(encoding="utf-8")), english)[1]
    return counts


def _process(path: Path, english: dict, check: bool) -> tuple[int, bool]:
    before = path.read_text(encoding="utf-8")
    pruned, removed = prune_english_copies(json.loads(before), english)
    after = render(pruned)
    if after != before and not check:
        path.write_text(after, encoding="utf-8")
    return removed, after != before


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="write nothing; exit 1 if a file would change")
    parser.add_argument("--locales", type=Path, default=LOCALES, help="locale directory (must hold en.json)")
    args = parser.parse_args(argv)
    english = json.loads((args.locales / "en.json").read_text(encoding="utf-8"))
    dirty = 0
    for path in sorted(args.locales.glob("*.json")):
        if path.stem == "en":
            continue
        removed, changes = _process(path, english, args.check)
        dirty += changes
        print(f"{path.stem}: {removed} English cop{'y' if removed == 1 else 'ies'}")  # noqa: print -- CLI output
    return 1 if args.check and dirty else 0


if __name__ == "__main__":
    sys.exit(main())
