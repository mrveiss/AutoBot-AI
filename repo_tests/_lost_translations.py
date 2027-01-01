# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What counts as a lost translation against the base commit, for both apps (#19673, #17486)."""

from __future__ import annotations

from collections import Counter
from typing import Callable

from scripts.list_untranslated import untranslated_keys


def lost_translations(
    base_english: dict[str, str],
    base_locale: dict[str, str],
    english: dict[str, str],
    locale: dict[str, str],
    untranslated: Callable[[dict[str, str], dict[str, str]], list[str]] = untranslated_keys,
) -> list[str]:
    """Keys whose translation at the base is gone, leaving out keys `en.json` added or reworded.

    A key renamed in `en.json` keeps its text, so a new key is that key moved, and owes the translation
    it had, when exactly one key went away with that text and no older key still holds it. Anything less
    certain would refuse an unrelated PR for a string that merely reads the same.

    *untranslated* names the keys of a catalogue that a locale shows in English: by default the main
    app's rule (`scripts/list_untranslated.py`).
    """
    translated_at_base = set(base_english) - set(untranslated(base_english, base_locale))
    vanished = Counter(text for key, text in base_english.items() if key not in english)
    still_held = {text for key, text in english.items() if key in base_english}
    moved_texts = {
        base_english[key]
        for key in translated_at_base - set(english)
        if vanished[base_english[key]] == 1 and base_english[key] not in still_held
    }
    return sorted(
        key
        for key in untranslated(english, locale)
        if (key in translated_at_base and base_english[key] == english[key])
        or (key not in base_english and english[key] in moved_texts)
    )
