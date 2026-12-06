# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A non-English main-app locale never stores a copy of the English text (#22746).

``fallbackLocale`` is ``en`` (``autobot-frontend/src/i18n/index.ts``), so an
identical value renders what a missing key renders, and costs bytes and merge
conflicts. The detector is ``scripts/prune_locale_english_copies.prune`` -- the
same function the pruning script runs -- so the guard and the fix cannot
disagree. Regenerate with ``python3 scripts/prune_locale_english_copies.py``.

No allowlist: every identical value, brand names included, falls back correctly.
Keys absent from ``en.json`` stay forbidden (``locale-parity.test.ts`` is the
frontend twin of that half).
"""

from __future__ import annotations

import json
from pathlib import Path

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from scripts.prune_locale_english_copies import english_copy_counts, prune

# What this guard reads, declared for scoping (#22586): only the frontend trees.
SUBJECTS = ("frontend",)

_REL = Path("autobot-frontend/src/i18n/locales")


def _locale_files(root: Path) -> list[Path]:
    return sorted(p for p in (root / _REL).glob("*.json") if p.stem != "en")


#: MEASURED 2026-12-05: 10 non-English locale files. growth=2 admits a new language
#: without a ratchet; floor 10 makes a moved directory fail instead of passing empty.
REACH = declare(
    "locale-english-copies",
    discover=_locale_files,
    floor=10,
    growth=2,
    what="non-English main-app locale files",
    roots=("autobot-frontend",),
)


def _leaves(tree: dict, prefix: str = "") -> set[str]:
    out: set[str] = set()
    for key, value in tree.items():
        path = f"{prefix}.{key}" if prefix else key
        out |= _leaves(value, path) if isinstance(value, dict) else {path}
    return out


def test_no_locale_holds_a_copy_of_the_english_text() -> None:
    REACH.examined(repo_root())
    counts = {code: n for code, n in english_copy_counts(repo_root() / _REL).items() if n}
    assert not counts, f"English copies found {counts}; run python3 scripts/prune_locale_english_copies.py"


def test_no_locale_has_a_key_absent_from_english() -> None:
    root = repo_root() / _REL
    english = _leaves(json.loads((root / "en.json").read_text(encoding="utf-8")))
    for path in _locale_files(repo_root()):
        extra = _leaves(json.loads(path.read_text(encoding="utf-8"))) - english
        assert not extra, f"{path.name} has keys en.json lacks: {sorted(extra)[:10]}"


def test_the_detector_flags_a_synthetic_copy_and_keeps_a_translation() -> None:
    english = {"a": {"b": "Save changes", "c": "Cancel"}, "n": 1, "_meta": {"dir": "ltr"}}
    locale = {"a": {"b": "Save changes", "c": "Abbrechen"}, "n": True, "_meta": {"dir": "ltr"}}
    pruned, removed = prune(locale, english)
    assert removed == 1
    assert pruned == {"a": {"c": "Abbrechen"}, "n": True, "_meta": {"dir": "ltr"}}
    assert prune(pruned, english)[1] == 0, "pruning must be idempotent"


def test_an_emptied_object_is_dropped_and_a_shape_mismatch_kept() -> None:
    english = {"g": {"x": "Same"}, "s": "text"}
    assert prune({"g": {"x": "Same"}, "s": "text"}, english) == ({}, 2)
    assert prune({"g": "flat", "s": {"k": "v"}}, english)[1] == 0
