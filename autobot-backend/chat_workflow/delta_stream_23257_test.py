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
import random
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api import chat as chat_api
from api.chat_streaming import SSE_HEADERS, _stream_chat_workflow_messages, parse_stream_format
from chat_workflow import delta_stream
from chat_workflow.delta_stream import IncrementalCleaner, delta_stream_scope
from chat_workflow.models import StreamingMessage
from chat_workflow.thought_markers import unwrap_invented_tags

SPLIT_CHUNKS = ["Hello [NO", "TE]wrapped te", "xt[/NO", "TE] and more [OK] done."]
SPLIT_CLEANED = "Hello wrapped text and more [OK] done."


@pytest.fixture(autouse=True)
def _own_chat(monkeypatch):
    """The routes' ownership check (#24482) is not what these tests drive."""
    monkeypatch.setattr("api.chat.validate_chat_ownership", AsyncMock(return_value={}))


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


def _clean_in_chunks(parts):
    """What a cleaner sends for *parts*, and what it still owes at the end."""
    cleaner, sent = IncrementalCleaner(), ""
    for part in parts:
        sent += cleaner.feed(part)
    return sent, cleaner.remainder()


CORPUS = [
    "plain [NOTE]wrapped[/NOTE] text [OK] and [A]x[A]y[/A]z[/A] nested",
    "[RESULT] out: [ERROR] failed [/RESULT] done",
    "an unpaired [ERROR] opener, then [BB]pair[/BB] after, and [link](url) [ref]: x",
    "split closer [TAG]body[/TAG] and [TAG](not a pair) [/TAG]",
    "code `[XX]a[/XX]` and ``[XX]b[/XX] `tick` `` and ```\n[XX]c[/XX]\n``` then [XX]d[/XX]",
    "tilde ~~~\n[XX]a[/XX]\n~~~ then [YY]b[/YY] and ~~~ [Z]c[/Z]",
    "unclosed `tick [XX]a[/XX] and ```fence [XX]b[/XX]",
    "unicode \u00e9\u4e2d [NOTE]\u00e9[/NOTE] \U0001f600 [ERR\u00d6R] x",
    "[A1]x[/A1](y) [A1]z[/A1]: w [TOOL_CALL]n[/TOOL_CALL] [DEBUG][XX]i[/XX][/DEBUG]",
    "Here:\n```python\nx = 1\n[NOTE]a[/NOTE]\n```\nthen [NOTE]b[/NOTE] and `[NOTE]c[/NOTE]`",
    "open fence\n~~~\n[NOTE]a[/NOTE]\n  ~~\nmore\n",
    "it's a `stray\n[NOTE]a[/NOTE] and `x` [NOTE]b[/NOTE]\nit`s ``two\n[NOTE]c[/NOTE]",
    "a `[NOTE]` b `` `[NOTE]`` c ``` d ``` e [NOTE]f[/NOTE]\n```py\n[NOTE]g[/NOTE]\n````\n```\n````\nh",
    "```\n[NOTE]a[/NOTE]\n``` x\n[NOTE]b[/NOTE]\n~~~\n```\n[NOTE]c[/NOTE]",
    "  ```\n  [NOTE]a[/NOTE]\n  ```\r\n[NOTE]b[/NOTE]\r\n~~~~\n~~~\n~~~~~\n[NOTE]c[/NOTE]",
]
ATOMS = [
    "```py\n",
    "~~~\n",
    "```\n",
    "  ",
    "~~",
    "````",
    "\r\n",
    "[A1]",
    "[/A1]",
    "[NOTE]",
    "[/NOTE]",
    "`",
    "``",
    "```",
    "~~~",
    "\n",
    "x",
    " ",
    "[OK]",
    "\u00e9",
    "[",
    "]",
    "[/",
    "(",
    ":",
    "[BB]",
    "[/BB]",
    "a`b",
]


def _random_chunking(rng, text):
    cuts = sorted(rng.sample(range(len(text) + 1), min(len(text) + 1, rng.randint(0, 6))))
    return [text[i:j] for i, j in zip([0] + cuts, cuts + [len(text)])]


def _assert_exact(parts):
    sent, tail = _clean_in_chunks(parts)
    assert sent + tail == unwrap_invented_tags("".join(parts)), parts


def test_deltas_plus_tail_equal_the_cleaned_whole_for_every_chunking():
    rng = random.Random(23257)
    for text in CORPUS:
        _assert_exact(list(text))  # one character per chunk: every cut point
        for _ in range(150):
            _assert_exact(_random_chunking(rng, text))
    for _ in range(6000):
        text = "".join(rng.choice(ATOMS) for _ in range(rng.randint(1, 18)))
        _assert_exact(_random_chunking(rng, text))


def test_an_earlier_opener_is_not_released_before_its_closer_arrives():
    parts = ["[RESULT] out: ", "[ERROR] failed ", "[/RESULT] done"]
    sent, tail = _clean_in_chunks(parts)
    assert "[RESULT]" not in sent and sent + tail == " out: [ERROR] failed  done"


def test_open_code_regions_are_exact_whatever_arrives_later():
    sent, tail = _clean_in_chunks(["see\n```\n[TAG]a", "[/TAG] still code"])
    assert sent + tail == "see\n```\n[TAG]a[/TAG] still code"
    sent, tail = _clean_in_chunks(["~~~\n[XX]a", "[/XX]\n~~~\n[YY]q[/YY]"])
    assert sent + tail == "~~~\n[XX]a[/XX]\n~~~\nq"


def test_deltas_resume_past_the_hold_cap_after_an_unpaired_opener(monkeypatch):
    monkeypatch.setattr(delta_stream, "HOLD_MAX_CHARS", 64)
    cleaner = IncrementalCleaner()
    sizes = [len(cleaner.feed("[ERROR] start"))] + [len(cleaner.feed("word " * 4)) for _ in range(300)]
    assert sizes[:3] == [0, 0, 0]  # held while the opener may still pair
    assert max(sizes) <= 64 + 20  # the release is bounded by the cap, not by the reply
    assert set(sizes[-100:]) == {20}  # then every chunk goes out as it arrives


@pytest.mark.parametrize("value", [None, "cumulative", "delta"])
def test_parse_stream_format_accepts_known_values(value):
    assert parse_stream_format({"stream_format": value}) == value


@pytest.mark.parametrize("value", ["chunks", ["delta"], {"delta": 1}, 1, True])
def test_parse_stream_format_rejects_unknown_or_non_string_value(value):
    with pytest.raises(HTTPException) as exc:
        parse_stream_format({"stream_format": value})
    assert exc.value.status_code == 422


class _Manager:
    fail_after = None

    async def process_message_stream(self, **_kwargs):
        msg = StreamingMessage(type="response")
        for i, chunk in enumerate(SPLIT_CHUNKS):
            if i == self.fail_after:
                raise RuntimeError("provider failed")
            yield msg.stream(chunk).to_workflow_message()


async def _sse(stream_format, manager=None):
    gen = _stream_chat_workflow_messages(manager or _Manager(), "chat", "hi", {}, "req", stream_format=stream_format)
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
    message = chat_api.ChatMessage(content="hi", session_id="chat-1")
    with patch("api.chat._prepare_turn", new=AsyncMock(return_value=None)):  # the turn is prepared before the stream
        response = await chat_api.stream_chat_response(message, None, None, "req")
    assert response.headers["x-accel-buffering"] == "no"
    assert all(response.headers[k.lower()] == v for k, v in SSE_HEADERS.items())


def test_message_stream_uses_the_same_header_set():
    assert chat_api._create_streaming_response(iter(())).headers["x-accel-buffering"] == "no"
    assert SSE_HEADERS["X-Accel-Buffering"] == "no"


async def test_sse_error_sends_the_open_reply_final_frame_before_the_error_event():
    manager = _Manager()
    manager.fail_after = 2
    events = await _sse("delta", manager)
    kinds = [(e["type"], e.get("metadata", {}).get("content_mode")) for e in events]
    assert kinds == [
        ("start", None),
        ("response", "delta"),
        ("response", "delta"),
        ("response", "final"),
        ("error", None),
    ]
    assert events[-2]["content"] == unwrap_invented_tags("".join(SPLIT_CHUNKS[:2]))


def _chunk_frame(msg, text):
    return msg.stream(text).to_workflow_message().to_dict()


def test_interleaved_messages_get_exactly_one_final_each():
    with delta_stream_scope() as stream:
        a, b = StreamingMessage(type="thought"), StreamingMessage(type="response")
        sent = []
        for msg, text in [(a, "a1 "), (b, "b1 "), (a, "a2 "), (b, "b2 ")]:
            sent += stream.process(_chunk_frame(msg, text))
        sent += stream.finish()
        sent += stream.finish()
    finals = [f for f in sent if f["metadata"].get("content_mode") == "final"]
    assert sorted(f["id"] for f in finals) == sorted([a.id, b.id])  # once each, however the chunks interleaved
    late = [f for f in sent if f["metadata"].get("after_final")]
    assert {f["id"] for f in late} == {a.id}  # a chunk after its final is marked and carries the full text
    assert {f["content"] for f in late if f["id"] == a.id} == {"a1 a2 "}
    assert {f["metadata"]["content_mode"] for f in late} == {"replace"}


def test_segment_complete_closes_its_message_once_and_unrelated_frames_do_not():
    with delta_stream_scope() as stream:
        msg = StreamingMessage(type="thought")
        out = stream.process(_chunk_frame(msg, "thinking "))
        out += stream.process({"type": "execution_summary", "id": "x", "content": "", "metadata": {}})
        assert not [f for f in out if f["metadata"].get("content_mode") == "final"]
        done = {"type": "segment_complete", "id": "y", "content": "", "metadata": {"message_id": msg.id}}
        closed = stream.process(done) + stream.finish()
    assert [f["metadata"]["content_mode"] for f in closed if f["id"] == msg.id] == ["final"]


def test_an_updated_message_sends_replace_frames_never_deltas():
    with delta_stream_scope() as stream:
        msg = StreamingMessage(type="response")
        first = msg.stream("abc ").to_workflow_message()
        updated = msg.update("replaced").to_workflow_message()
        later = msg.stream(" more").to_workflow_message()
        final = stream.finish()[0]
    assert [f.metadata["content_mode"] for f in (first, updated, later)] == ["delta", "replace", "replace"]
    assert later.content == "replaced more" and final["content"] == "replaced more"


def test_sse_headers_are_read_only_and_copied_per_response():
    assert isinstance(SSE_HEADERS, MappingProxyType)
    assert chat_api._create_streaming_response(iter(())).headers["x-accel-buffering"] == "no"


async def test_ai_stack_stream_sends_the_shared_sse_headers(monkeypatch):
    monkeypatch.setattr(chat_api, "scan_chat_message", lambda content, _sid: content)
    monkeypatch.setattr(chat_api, "validate_chat_ownership", AsyncMock(return_value={}))
    message = SimpleNamespace(content="hi", session_id="s")
    response = await chat_api.stream_ai_stack_chat(current_user={}, message=message, request=None, preferences=None)
    assert response.headers["x-accel-buffering"] == "no"
    assert response.headers["access-control-allow-origin"] == "*"


def _sizes(text, width):
    cleaner = IncrementalCleaner()
    return [len(cleaner.feed(text[i : i + width])) for i in range(0, len(text), width)]


def test_an_open_fence_streams_its_content_progressively_not_in_one_burst():
    code = "Here:\n```python\n" + "".join(f"x{i} = {i}\n" for i in range(600))
    sizes = _sizes(code, 10)
    assert max(sizes) <= 10 + 12  # a chunk plus the opener line (held until its newline) at most
    assert max(sizes[4:]) <= 10 + 4  # then a chunk and the few characters a possible closer line holds
    assert sum(1 for n in sizes if n) >= len(sizes) - 3  # nearly every chunk sends something
    assert sum(sizes) >= len(code) - 10


def test_a_tilde_fence_streams_progressively_too():
    sizes = _sizes("~~~\n" + "word " * 400, 10)
    assert max(sizes) <= 10 + 4 and sum(1 for n in sizes if n) >= len(sizes) - 3


def test_a_stray_backtick_holds_no_more_than_to_the_end_of_its_line():
    cleaner, sent = IncrementalCleaner(), ""
    for chunk in ("it's a `str", "ay words here"):
        sent += cleaner.feed(chunk)
    assert sent == "it's a "  # held from the backtick, because a partner may still arrive on the line
    sent += cleaner.feed(" more\n")
    assert sent == "it's a `stray words here more\n"  # the line ended: the backtick is literal and all of it is out
    sent += cleaner.feed("next line ")
    assert sent.endswith("next line ")  # nothing from a finished line holds the next one
