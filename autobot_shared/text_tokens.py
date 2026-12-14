#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one word tokenizer: lowercase, split on non-word characters, marks kept in the word (#18093, #21891).

Three copies existed and are now parameter sets of this module:

* `prepared_facts._tok` and `skills/builtin/skill_router._tokenize` split on `[\\W_]+`
  (underscore is a separator) and wanted a set;
* `agent_loop/fingerprint.tokenize`, `knowledge/search_quality`,
  `llm_shared/tiered_routing/complexity_scorer`, `services/skill_management/skill_extractor`
  and `markdown_reference_system` used `re.findall(r"\\b\\w+\\b")` (underscore stays
  inside a token); the first wants the ordered list with duplicates.

`\\b\\w+\\b` finds exactly the maximal runs of `\\w`, which is what splitting on `\\W+`
leaves, so the two differ only in the underscore. The module lives in `autobot_shared`
because `prepared_facts` cannot import anything under `skills` (`skills.registry`
imports it).

`training/data_loader.Tokenizer.tokenize` is the same rule with `keep_punctuation=True,
lowercase=False, split_underscore=False`: it keeps case and emits each punctuation
character as its own token to build a code-completion vocabulary (#22797).
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import FrozenSet, List, Pattern

__all__ = ["word_token_list", "word_tokens"]

_MARK_CATEGORIES = frozenset({"Mn", "Mc", "Me"})


# Codepoint ranges that can hold a mark (Mn, Mc, Me); every other plane has none. Scanning only
# these (about 131k codepoints, tens of ms) instead of all 1.1M (about 1s) keeps the first
# tokenizing request fast. The test `test_mark_scan_ranges_match_a_full_scan` proves the set
# complete for the running Python's unicodedata, so a Unicode upgrade that adds a mark elsewhere
# fails CI rather than silently dropping it.
_MARK_SCAN_RANGES = (
    (0x0000, 0x10000),  # plane 0 (BMP): Combining Diacriticals, Indic/Arabic/Hebrew signs, ...
    (0x10000, 0x20000),  # plane 1 (SMP): Brahmi, Grantha, Kaithi, Musical Symbols, ...
    (0xE0000, 0xE0200),  # plane 14 (SSP): Variation Selectors Supplement (U+E0100-E01EF)
)


def _scan_marks(scan_ranges) -> list:
    """Maximal (start, end) runs of mark codepoints in the half-open *scan_ranges*."""
    runs, start = [], None
    for lo, hi in scan_ranges:
        for cp in range(lo, hi):
            if unicodedata.category(chr(cp)) in _MARK_CATEGORIES:
                start = cp if start is None else start
            elif start is not None:
                runs.append((start, cp - 1))
                start = None
        if start is not None:
            runs.append((start, hi - 1))
            start = None
    return runs


def _mark_class_body() -> str:
    """Regex class body listing every Unicode mark (Mn, Mc, Me) as `\\U` ranges.

    `re` has no `\\p{M}` and the `regex` package is not a dependency, so the ranges
    are read from `unicodedata`, the tables `str.isalnum` (and so `\\w`) already use.
    """
    runs = _scan_marks(_MARK_SCAN_RANGES)
    return "".join(f"\\U{a:08x}" if a == b else f"\\U{a:08x}-\\U{b:08x}" for a, b in runs)


@lru_cache(maxsize=None)
def _pattern(split_underscore: bool) -> Pattern[str]:
    """Separator pattern: a run of non-word characters, with marks kept inside the word (#21891).

    Marks (Devanagari vowel signs, Tamil pulli, Arabic harakat, NFD diacritics) are not
    `\\w`, so `\\W+` cut such words apart. Built on first use, not at import.
    """
    separator = f"[^\\w{_mark_class_body()}]"
    return re.compile(f"(?:_|{separator})+" if split_underscore else f"{separator}+")


@lru_cache(maxsize=None)
def _word_or_punct_pattern() -> Pattern[str]:
    """Matches a maximal word run (marks inside, `_` a word character) or one punctuation character."""
    word = f"\\w{_mark_class_body()}"
    return re.compile(f"[{word}]+|[^{word}\\s]")


def word_token_list(
    text: str,
    *,
    split_underscore: bool = True,
    lowercase: bool = True,
    keep_punctuation: bool = False,
) -> List[str]:
    """Lowercase *text* and return its word tokens in order, duplicates kept.

    Args:
        text: Source text.
        split_underscore: True (default) treats `_` as a separator, so `snake_case`
            is two tokens; False keeps it inside a token, as `\\w` does.
        lowercase: False when the caller has already lowercased (or deliberately
            counts case-preserved runs), so the text is not lowered a second time.
        keep_punctuation: True also returns each non-word, non-space character as
            its own token (for lossless code tokenizing); `split_underscore` is
            ignored then, `_` stays inside the word.

    >>> word_token_list("Analyze_this PDF-document!")
    ['analyze', 'this', 'pdf', 'document']
    >>> word_token_list("Analyze_this PDF-document!", split_underscore=False)
    ['analyze_this', 'pdf', 'document']
    """
    text = text.lower() if lowercase else text
    if keep_punctuation:
        return _word_or_punct_pattern().findall(text)
    return [t for t in _pattern(split_underscore).split(text) if t]


def word_tokens(text: str, *, split_underscore: bool = True, lowercase: bool = True) -> FrozenSet[str]:
    """The set view of `word_token_list`, for callers that only test membership."""
    return frozenset(word_token_list(text, split_underscore=split_underscore, lowercase=lowercase))
