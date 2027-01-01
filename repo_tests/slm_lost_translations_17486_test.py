# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A string the SLM console showed translated stays translated (#17486).

The SLM's non-English locales are generated and untracked, so both sides are built here, each by its own
commit's generator from its own commit's inputs: the base's and this tree's. A key translated at the base,
still in the SLM's `en.json` with the same text, must still be translated (the main app's rule, #19673).
Judged against the base commit, with no committed numbers: a new English string, a removed screen and a
reworded string all pass. A base that cannot be read fails.

One loss is allowed: the main app no longer has the English text at all (it reworded or removed it), so
there is nothing left to lift from. Never for a key in the generator's ``KEY_MAPPINGS``: some of its
main-app source keys exist only for the console and look unused there, so deleting one must fail.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Callable

import pytest
from repo_tests._lost_translations import lost_translations
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import BaseUnavailable, base_text

from autobot_shared.locale_tree import flatten

_SCRIPT = "scripts/lift_locale_translations.py"
_SLM_EN = "autobot-slm-frontend/src/locales/en.json"
_MAIN_LOCALES = "autobot-frontend/src/i18n/locales"
_CODES = ("ar", "de", "es", "fa", "fr", "he", "lv", "pl", "pt", "ur")

#: ``(the SLM's English, {locale: what the generator built}, the main app's English texts, the mapped SLM keys)``.
_Built = tuple[dict, dict, set, set]


def _at_tree(rel: str) -> str:
    return (repo_root() / rel).read_text(encoding="utf-8")


def _at_base(rel: str) -> str:
    text = base_text(repo_root(), rel)
    assert text is not None, f"{rel} is not at the base: it moved, and nothing here would be judged"
    return text


def _generate(work: Path, read: Callable[[str], str]) -> _Built:
    """Run one commit's generator, through its command line, on that commit's inputs laid out under *work*.

    The script and its inputs are that commit's; the ``autobot_shared.locale_tree`` it imports is this
    tree's, for both sides.
    """
    locales = [f"{_MAIN_LOCALES}/{code}.json" for code in ("en", *_CODES)]
    for rel, source in [(_SCRIPT, _SCRIPT), ("app/en.json", _SLM_EN), *((path, path) for path in locales)]:
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(read(source), encoding="utf-8")
    spec = importlib.util.spec_from_file_location(f"lift_locales_in_{work.name}", work / _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    saved_path = list(sys.path)
    try:
        spec.loader.exec_module(module)
        assert module.main(["--app", "app", "--repo-root", str(work)]) == 0
    finally:
        sys.path[:] = saved_path

    def load(rel: str) -> dict:
        return flatten(json.loads((work / rel).read_text(encoding="utf-8")))

    english = {key: value for key, value in load("app/en.json").items() if not key.startswith("_meta.")}
    built = {code: load(f"app/{code}.json") for code in _CODES}
    return english, built, set(load(locales[0]).values()), set(module.KEY_MAPPINGS)


def _untranslated(english: dict, locale: dict) -> list[str]:
    """Keys the locale shows in English: absent (the run-time fallback) or holding the English text."""
    return [key for key, text in english.items() if locale.get(key, text) == text]


def _lost(base: _Built, head: _Built, code: str) -> list[str]:
    base_english, base_locales, _, base_mapped = base
    english, locales, main_texts, head_mapped = head
    mapped = base_mapped | head_mapped  # a mapping deleted along with its source key still counts
    lost = lost_translations(base_english, base_locales[code], english, locales[code], _untranslated)
    return [key for key in lost if key in mapped or english[key] in main_texts]


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> tuple[_Built, _Built]:
    return (
        _generate(tmp_path_factory.mktemp("base"), _at_base),
        _generate(tmp_path_factory.mktemp("head"), _at_tree),
    )


@pytest.mark.parametrize("code", _CODES)
def test_an_slm_translation_is_never_lost(built: tuple[_Built, _Built], code: str) -> None:
    base, head = built
    translated = len(base[0]) - len(_untranslated(base[0], base[1][code]))
    assert translated > 100, f"{code}: only {translated} keys translated at the base, so nearly nothing is judged"

    lost = _lost(base, head, code)
    assert not lost, (
        f"{code}: {len(lost)} SLM strings were translated at the base and show English now, for example "
        f"{lost[:5]} (#17486). Usually the main app's translations of that text now disagree, or one was "
        "removed: `scripts/lift_locale_translations.py --refusals` names the reason."
    )


def _side(english: dict, locale: dict, main_texts: set, mapped: tuple[str, ...] = ()) -> _Built:
    return english, {"lv": locale}, main_texts, set(mapped)


def test_a_loss_is_found_and_ordinary_changes_are_not() -> None:
    old, translated, main = "Save the file", "Saglabāt failu", {"Save the file", "Open the file"}
    base = _side({"a": old}, {"a": translated}, main)

    assert _lost(base, _side({"a": old}, {}, main), "lv") == ["a"], "a dropped translation is a loss"
    assert _lost(base, _side({"a": old}, {"a": old}, main), "lv") == ["a"], "an English copy is a loss"
    assert _lost(base, _side({"a": old, "b": "Open the file"}, {"a": translated}, main), "lv") == []
    assert _lost(base, _side({}, {}, main), "lv") == [], "a removed screen owes nothing"
    assert _lost(base, _side({"a": "Open the file"}, {}, main), "lv") == [], "a reworded string owes nothing"
    assert _lost(base, _side({"a": old}, {}, {"Open the file"}), "lv") == [], "the main app dropped the text"
    assert _lost(base, _side({"b": old}, {}, main), "lv") == ["b"], "a renamed key keeps what it owes"

    mapped_base = _side({"a": old}, {"a": translated}, main, ("a",))
    gone = _side({"a": old}, {}, {"Open the file"}, ("a",))
    assert _lost(mapped_base, gone, "lv") == ["a"], "a deleted mapping source is a loss"
    assert _lost(mapped_base, _side({"a": old}, {}, set()), "lv") == ["a"], "so is deleting the mapping with it"
    assert _lost(mapped_base, _side({"a": "Open the file"}, {}, set(), ("a",)), "lv") == [], "reworded: owes nothing"


def test_a_base_that_cannot_be_read_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def unreadable(_root: Path, _rel: str) -> str:
        raise BaseUnavailable("no base")

    monkeypatch.setattr(sys.modules[__name__], "base_text", unreadable)
    with pytest.raises(BaseUnavailable):
        _generate(tmp_path, _at_base)

    monkeypatch.setattr(sys.modules[__name__], "base_text", lambda _root, _rel: None)
    with pytest.raises(AssertionError, match="nothing here would be judged"):
        _generate(tmp_path, _at_base)
