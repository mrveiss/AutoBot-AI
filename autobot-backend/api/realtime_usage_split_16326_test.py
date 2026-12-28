# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``response_done`` passes the provider's token split on, and marks usage that came without one (#16326)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from api.realtime_session import ResponseDoneRequest, _record_usage, _token_kinds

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


@pytest.mark.parametrize(
    "report",
    [
        {},
        {"input_tokens": 40, **_SPLIT},
        {"input_tokens": 10, "output_tokens": 20, **_SPLIT},
        {"input_tokens": 40, "output_tokens": 5, **_SPLIT},
        {"input_tokens": 40, "output_tokens": 20, **_SPLIT, "cached_audio_tokens": 8},
        {"input_tokens": 40, "output_tokens": 20, "cached_input_tokens": 20, **_SPLIT},
    ],
    ids=["empty", "no-output-total", "audio-over-input", "audio-over-output", "cached-audio-over-cached", "overlap"],
)
def test_a_report_that_cannot_be_priced_as_sent_is_never_free(report):
    assert _token_kinds(ResponseDoneRequest(**report))["unsplit_tokens"] >= 1


def test_a_report_of_nothing_used_that_states_so_is_read_as_sent():
    nothing = dict.fromkeys(_SPLIT, 0)
    assert _token_kinds(ResponseDoneRequest(input_tokens=0, output_tokens=0, **nothing)) == nothing


@pytest.mark.parametrize("status", ["cancelled", "failed", "incomplete"])
def test_an_unfinished_reply_with_no_usage_is_counted_as_not_measured(status):
    assert _token_kinds(ResponseDoneRequest(status=status)) == {"unmeasured_replies": 1}


@pytest.mark.parametrize("status", ["completed", None, "something_new"])
def test_any_other_reply_with_no_usage_has_an_unknown_cost(status):
    assert _token_kinds(ResponseDoneRequest(status=status)) == {"unsplit_tokens": 1}


@pytest.mark.parametrize("status", ["completed", "cancelled", "failed", "incomplete"])
def test_usage_with_a_whole_split_is_priced_whatever_the_status(status):
    stated = ResponseDoneRequest(input_tokens=40, output_tokens=20, status=status, **_SPLIT)

    assert _token_kinds(stated) == _SPLIT


_UNPRICEABLE = [
    {"input_tokens": 0, "output_tokens": 0},
    {"input_tokens": 40, "output_tokens": 20},
    {"input_tokens": 40, **_SPLIT},
    {"input_tokens": 10, "output_tokens": 20, **_SPLIT},
]
_UNPRICEABLE_IDS = ["zero", "no-split", "one-total", "does-not-add-up"]


@pytest.mark.parametrize("status", ["cancelled", "failed", "incomplete"])
@pytest.mark.parametrize("usage", _UNPRICEABLE, ids=_UNPRICEABLE_IDS)
def test_an_unfinished_reply_never_ends_the_call(status, usage):
    assert _token_kinds(ResponseDoneRequest(status=status, **usage)) == {"unmeasured_replies": 1}


@pytest.mark.parametrize("usage", _UNPRICEABLE, ids=_UNPRICEABLE_IDS)
def test_a_completed_reply_with_the_same_usage_has_an_unknown_cost(usage):
    assert _token_kinds(ResponseDoneRequest(status="completed", **usage))["unsplit_tokens"] >= 1


@pytest.mark.asyncio
async def test_a_reply_that_is_not_measured_adds_no_counts_to_the_session():
    telemetry = AsyncMock()
    body = ResponseDoneRequest(input_tokens=40, output_tokens=20, status="cancelled")

    await _record_usage(telemetry, "s1", body)

    telemetry.record_response_done.assert_awaited_once_with(session_id="s1", unmeasured_replies=1)
