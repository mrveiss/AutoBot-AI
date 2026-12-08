# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A non-English main-app locale never stores a copy of the English text (#22746).

``fallbackLocale`` is ``en`` (``autobot-frontend/src/i18n/index.ts``), so an
identical value renders what a missing key renders, and costs bytes and merge
conflicts. The detector is ``scripts/prune_locale_english_copies.prune_english_copies`` -- the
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

from scripts.prune_locale_english_copies import english_copy_counts, prune_english_copies

_REL = Path("autobot-frontend/src/i18n/locales")
#: The tree this guard reads, spelled as the glob it is so the filter-coverage guards see it.
_LOCALE_GLOB = "autobot-frontend/src/i18n/locales/*.json"


def _locale_files(root: Path) -> list[Path]:
    return sorted(p for p in root.glob(_LOCALE_GLOB) if p.stem != "en")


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


def _extra_keys(locale: dict, english: dict) -> set[str]:
    """Leaf paths the locale holds that English lacks -- the one comparison the guard makes."""
    return _leaves(locale) - _leaves(english)


def test_no_locale_has_a_key_absent_from_english() -> None:
    root = repo_root() / _REL
    english = json.loads((root / "en.json").read_text(encoding="utf-8"))
    for path in _locale_files(repo_root()):
        extra = _extra_keys(json.loads(path.read_text(encoding="utf-8")), english)
        assert not extra, f"{path.name} has keys en.json lacks: {sorted(extra)[:10]}"


def test_the_absent_key_detector_rejects_an_extra_leaf_and_accepts_a_subset() -> None:
    english = {"a": {"b": "B", "c": "C"}, "d": "D"}
    assert _extra_keys({"a": {"b": "x", "z": "y"}, "q": "r"}, english) == {"a.z", "q"}
    assert _extra_keys({"a": {"c": "x"}}, english) == set()
    assert _extra_keys({}, english) == set()


def test_the_detector_flags_a_synthetic_copy_and_keeps_a_translation() -> None:
    english = {"a": {"b": "Save changes", "c": "Cancel"}, "n": 1, "_meta": {"dir": "ltr"}}
    locale = {"a": {"b": "Save changes", "c": "Abbrechen"}, "n": True, "_meta": {"dir": "ltr"}}
    pruned, removed = prune_english_copies(locale, english)
    assert removed == 1
    assert pruned == {"a": {"c": "Abbrechen"}, "n": True, "_meta": {"dir": "ltr"}}
    assert prune_english_copies(pruned, english)[1] == 0, "pruning must be idempotent"


def test_an_emptied_object_is_dropped_and_a_shape_mismatch_kept() -> None:
    english = {"g": {"x": "Same"}, "s": "text"}
    assert prune_english_copies({"g": {"x": "Same"}, "s": "text"}, english) == ({}, 2)
    assert prune_english_copies({"g": "flat", "s": {"k": "v"}}, english)[1] == 0


def test_an_array_is_a_copy_only_when_every_element_matches_in_type() -> None:
    english = {"items": [1, "a"], "flags": [True]}
    assert prune_english_copies({"items": [1, "a"]}, english) == ({}, 1), "an identical array is pruned"
    assert prune_english_copies({"flags": [1]}, english) == ({"flags": [1]}, 0), "[1] is not [True]"
    assert prune_english_copies({"items": [1, "b"]}, english)[1] == 0
    assert prune_english_copies({"items": [1]}, english)[1] == 0
