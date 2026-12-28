# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""data_loader.Tokenizer tokenizes through the shared mark-aware rule (#22797)."""

import pytest

from autobot_shared.text_tokens import word_token_list


def test_shared_rule_keeps_case_and_punctuation_and_marks():
    tokens = word_token_list("Foo_bar(x) हिन्दी!", lowercase=False, split_underscore=False, keep_punctuation=True)
    assert tokens == ["Foo_bar", "(", "x", ")", "हिन्दी", "!"]


def test_tokenizer_keeps_indic_word_with_vowel_sign_whole():
    pytest.importorskip("torch", reason="torch not installed - optional ML dep")
    from training.data_loader import Tokenizer

    assert Tokenizer().tokenize("हिन्दी = x") == ["हिन्दी", "=", "x"]


def test_tokenizer_matches_old_split_on_ascii_code():
    pytest.importorskip("torch", reason="torch not installed - optional ML dep")
    from training.data_loader import Tokenizer

    text = "def Foo_bar(a, b): return a+b"
    assert Tokenizer().tokenize(text) == [
        "def",
        "Foo_bar",
        "(",
        "a",
        ",",
        "b",
        ")",
        ":",
        "return",
        "a",
        "+",
        "b",
    ]
