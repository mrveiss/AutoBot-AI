# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Word error rate against hand-counted examples (#21362, #23654)."""

import unicodedata

import pytest

from eval.speech.word_error import WordErrors, count_word_errors


@pytest.mark.parametrize(
    "reference, hypothesis, errors, words",
    [
        ("the cat sat", "the cat sat", 0, 3),
        ("a b c d", "a x c", 2, 4),  # b heard as x, d missing
        ("a b", "a z b", 1, 2),  # z added
        ("a b c", "", 3, 3),
        ("a", "x y z", 3, 1),  # more errors than words
        ("Labdien, Pasaule!", "labdien   pasaule", 0, 2),  # case, punctuation, spacing
        ("mēs gājām", "mēs gāja", 1, 2),  # grammar is not normalised
        ("māja", "maja", 1, 1),  # nor diacritics
    ],
)
def test_errors_are_the_word_edit_distance(reference, hypothesis, errors, words):
    assert count_word_errors(reference, hypothesis) == WordErrors(errors, words)


def test_composed_and_decomposed_letters_are_the_same_word():
    assert count_word_errors("mēs", unicodedata.normalize("NFD", "mēs")).errors == 0


def test_counts_pool_before_the_rate_is_taken():
    assert (WordErrors(1, 2) + WordErrors(0, 8)).rate == pytest.approx(0.1)


def test_no_reference_words_is_no_rate():
    with pytest.raises(ValueError):
        WordErrors(0, 0).rate
