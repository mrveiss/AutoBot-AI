# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``response_done`` passes the provider's token split on, and marks usage that came without one (#16326)."""

from __future__ import annotations

import pytest

from api.realtime_session import ResponseDoneRequest, _token_kinds

_SPLIT = {"audio_input_tokens": 30, "audio_output_tokens": 15, "cached_audio_tokens": 0}


def test_a_whole_split_is_recorded_as_sent():
    body = ResponseDoneRequest(input_tokens=40, output_tokens=20, **_SPLIT)
    assert _token_kinds(body) == _SPLIT


@pytest.mark.parametrize("missing", list(_SPLIT))
def test_a_split_with_a_count_missing_marks_every_token_unsplit(missing):
    body = ResponseDoneRequest(input_tokens=40, output_tokens=20, **{**_SPLIT, missing: None})
    assert _token_kinds(body) == {"unsplit_tokens": 60}


@pytest.mark.parametrize("field", ["input_tokens", "audio_output_tokens", "audio_in_s"])
def test_a_negative_count_is_refused(field):
    with pytest.raises(ValueError):
        ResponseDoneRequest(**{field: -1})
