# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Delta framing of the reply stream (#23257) and the legacy stream's proxy header (#23259).

AC1: bytes per chunk do not grow with reply length.
AC2: the final message equals today's cleaned full content, including a tag split across chunks.
AC3: the contract is negotiated, and the default (cumulative) frames are unchanged.
"""

import json

import pytest
from fastapi import HTTPException

from api import chat as chat_api
from api.chat_streaming import SSE_HEADERS, _stream_chat_workflow_messages, parse_stream_format
from chat_workflow.delta_stream import IncrementalCleaner, delta_stream_scope
from chat_workflow.models import StreamingMessage
from chat_workflow.thought_markers import unwrap_invented_tags

SPLIT_CHUNKS = ["Hello [NO", "TE]wrapped te", "xt[/NO", "TE] and more [OK] done."]
SPLIT_CLEANED = "Hello wrapped text and more [OK] done."


def _frames(chunks, delta):
    """Frames a reply of *chunks* yields in the given mode, plus the closing frames the SSE layer adds."""
    msg = StreamingMessage(type="response")
    if not delta:
        return [msg.stream(c).to_workflow_message() for c in chunks]
    with delta_stream_scope() as stream:
        out = [msg.stream(c).to_workflow_message() for c in chunks]
        return out + [WorkflowDict(f) for f in stream.finish()]


class WorkflowDict:
    """A frame dict with the attribute access the tests share with WorkflowMessage."""

    def __init__(self, data):
        self.content, self.metadata = data["content"], data["metadata"]


def test_bytes_per_delta_frame_do_not_grow_with_reply_length():
    chunks = ["word "] * 400
    deltas = [f.content for f in _frames(chunks, delta=True)[:-1]]
    cumulative = [f.content for f in _frames(chunks, delta=False)]
    assert {len(d) for d in deltas} == {5}
    assert len(cumulative[-1]) == 2000  # today's frames grow with the reply
    assert sum(map(len, deltas)) < sum(map(len, cumulative)) / 100


def test_final_frame_is_todays_cleaned_full_content_with_a_tag_split_across_chunks():
    frames = _frames(SPLIT_CHUNKS, delta=True)
    *deltas, final = frames
    assert final.metadata["content_mode"] == "final"
    assert final.content == SPLIT_CLEANED == unwrap_invented_tags("".join(SPLIT_CHUNKS))
    assert final.content == _frames(SPLIT_CHUNKS, delta=False)[-1].content  # what the cumulative stream ends on
    sent = "".join(d.content for d in deltas)
    assert SPLIT_CLEANED.startswith(sent)  # nothing a later chunk would rewrite was sent
    assert "NOTE" not in sent and "[NO" not in sent


def test_delta_frames_carry_a_per_message_sequence():
    frames = _frames(SPLIT_CHUNKS, delta=True)
    assert [f.metadata["seq"] for f in frames] == [1, 2, 3, 4, 5]
    assert [f.metadata["content_mode"] for f in frames] == ["delta"] * 4 + ["final"]


def test_default_stream_is_unchanged_cumulative():
    frames = _frames(SPLIT_CHUNKS, delta=False)
    assert all("content_mode" not in f.metadata and "seq" not in f.metadata for f in frames)
    assert [f.content for f in frames] == [unwrap_invented_tags("".join(SPLIT_CHUNKS[: i + 1])) for i in range(4)]


def test_code_region_open_across_chunks_is_not_unwrapped():
    cleaner = IncrementalCleaner()
    sent = cleaner.feed("see ```\n[TAG]a") + cleaner.feed("[/TAG] still code")
    assert "[TAG]a[/TAG]" in sent


@pytest.mark.parametrize("value", [None, "cumulative", "delta"])
def test_parse_stream_format_accepts_known_values(value):
    assert parse_stream_format({"stream_format": value}) == value


def test_parse_stream_format_rejects_unknown_value():
    with pytest.raises(HTTPException) as exc:
        parse_stream_format({"stream_format": "chunks"})
    assert exc.value.status_code == 422


class _Manager:
    async def process_message_stream(self, **_kwargs):
        msg = StreamingMessage(type="response")
        for chunk in SPLIT_CHUNKS:
            yield msg.stream(chunk).to_workflow_message()


async def _sse(stream_format):
    gen = _stream_chat_workflow_messages(_Manager(), "chat", "hi", {}, "req", stream_format=stream_format)
    return [json.loads(line[len("data: ") :]) for line in [raw async for raw in gen]]


async def test_sse_delta_ends_the_reply_with_one_final_frame_before_end():
    events = await _sse("delta")
    modes = [e.get("metadata", {}).get("content_mode") for e in events]
    assert modes == [None, "delta", "delta", "delta", "delta", "final", None]
    assert events[-2]["content"] == SPLIT_CLEANED and events[-1]["type"] == "end"


async def test_sse_without_opt_in_is_cumulative_and_has_no_final_frame():
    events = await _sse(None)
    chunks = [e for e in events if e["type"] == "response"]
    assert len(chunks) == 4 and all("content_mode" not in e["metadata"] for e in chunks)
    assert chunks[-1]["content"] == SPLIT_CLEANED


async def test_legacy_chat_stream_sends_the_shared_sse_headers():
    response = await chat_api.stream_chat_response(None, None, None, "req")
    assert response.headers["x-accel-buffering"] == "no"
    assert all(response.headers[k.lower()] == v for k, v in SSE_HEADERS.items())


def test_message_stream_uses_the_same_header_set():
    assert chat_api._create_streaming_response(iter(())).headers["x-accel-buffering"] == "no"
    assert SSE_HEADERS["X-Accel-Buffering"] == "no"
