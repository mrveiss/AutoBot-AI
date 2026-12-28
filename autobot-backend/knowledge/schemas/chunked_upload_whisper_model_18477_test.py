# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A resumable upload's whisper_model is a known Whisper size, checked at create time (#18477)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from autobot_shared.ssot_hf_models import SPEECH_TO_TEXT_SIZE
from knowledge.schemas.chunked_upload import UploadCreate


def _create(**extra) -> UploadCreate:
    return UploadCreate(filename="a.wav", total_size=1, target="transcript", **extra)


@pytest.mark.parametrize("given", [{}, {"whisper_model": None}, {"whisper_model": ""}, {"whisper_model": "  "}])
def test_unset_none_or_blank_is_the_pinned_size(given):
    assert _create(**given).whisper_model == SPEECH_TO_TEXT_SIZE


@pytest.mark.parametrize("given", ["Base", " base ", "SMALL.EN", "turbo"])
def test_a_known_size_in_any_case_is_accepted_and_lower_cased(given):
    assert _create(whisper_model=given).whisper_model == given.strip().lower()


@pytest.mark.parametrize("given", ["foo", "x.pt", "../m", "base.pt"])
def test_an_unknown_size_is_refused_at_create_time(given):
    with pytest.raises(ValidationError, match="Unknown whisper_model"):
        _create(whisper_model=given)
