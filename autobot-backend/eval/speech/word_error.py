# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Word error rate, the one home for it in speech measurements (#21362, #23654).

The rate is the word edit distance (substitutions, deletions and insertions) divided by the words in the
reference, so it can exceed 1. Transcripts are compared verbatim: only letter case, punctuation and spacing
are normalised, with ``normalize_transcript``. Spelling, grammar, diacritics and how a number is written stay
as they are.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

import numpy as np

from voice_processing.hallucination_filter import normalize_transcript


@dataclass(frozen=True)
class WordErrors:
    """Errors against a number of reference words; counts of several texts add up to a pooled rate."""

    errors: int = 0
    reference_words: int = 0

    @property
    def rate(self) -> float:
        if not self.reference_words:
            raise ValueError("No reference words: there is no word error rate")
        return self.errors / self.reference_words

    def __add__(self, other: "WordErrors") -> "WordErrors":
        return WordErrors(self.errors + other.errors, self.reference_words + other.reference_words)


def scoring_words(text: str) -> list[str]:
    """The words of *text* as they are compared; composed and decomposed letters count as the same."""
    return normalize_transcript(unicodedata.normalize("NFC", text)).split()


def _edit_distance(reference: list[str], hypothesis: list[str]) -> int:
    """Levenshtein distance over words, one row at a time, so an hour of speech fits in memory."""
    ids: dict[str, int] = {}
    heard = np.array([ids.setdefault(word, len(ids)) for word in hypothesis], dtype=np.int64)
    offsets = np.arange(len(hypothesis) + 1, dtype=np.int64)
    row = offsets.copy()
    for index, word in enumerate(reference, start=1):
        step = np.empty_like(row)
        step[0] = index
        step[1:] = np.minimum(row[1:] + 1, row[:-1] + (heard != ids.setdefault(word, len(ids))))
        row = np.minimum.accumulate(step - offsets) + offsets  # the insertions, along the row
    return int(row[-1])


def count_word_errors(reference: str, hypothesis: str) -> WordErrors:
    """The word errors of *hypothesis* against *reference*."""
    wanted = scoring_words(reference)
    return WordErrors(_edit_distance(wanted, scoring_words(hypothesis)), len(wanted))
