# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23282: only a leading YES reads as SUFFICIENT; a substring never does."""

import pytest

from services.context_sufficiency import SufficiencyVerdict, _parse_llm_verdict


def _verdict(answer):
    result = _parse_llm_verdict(answer, 1.0)
    return None if result is None else result.verdict


@pytest.mark.parametrize("answer", ["YES", "YES.", "yes", "  Yes!\n", "YES, it does."])
def test_a_plain_yes_is_sufficient(answer):
    assert _verdict(answer) == SufficiencyVerdict.SUFFICIENT


@pytest.mark.parametrize("answer", ["NO, IT DOES NOT. YES, PARTS ARE RELEVANT", "I CANNOT SAY YES", "YES BUT NO"])
def test_a_negated_or_mixed_answer_is_not_sufficient(answer):
    assert _verdict(answer) != SufficiencyVerdict.SUFFICIENT


@pytest.mark.parametrize("answer", ["EYES", "YESTERDAY", "EYES ON THE PRIZE", ""])
def test_a_word_containing_yes_is_not_sufficient(answer):
    assert _verdict(answer) is None


@pytest.mark.parametrize("answer", ["NO", "No.", "NO, MISSING DATA"])
def test_a_leading_no_is_insufficient(answer):
    assert _verdict(answer) == SufficiencyVerdict.INSUFFICIENT


def test_a_word_starting_with_no_is_not_a_verdict():
    assert _verdict("NOTHING USEFUL") is None
