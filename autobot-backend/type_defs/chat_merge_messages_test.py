# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for chat.py merge_messages deduplication logic.

Tests the merge_messages function's ability to handle:
- Streaming token accumulation (prevents 49+ duplicate messages)
- Message ID-based deduplication
- Timestamp + sender fallback deduplication
- Backend-added message preservation
"""

from enum import Enum

import pytest

from api.chat import _is_streaming_response, merge_messages
from type_defs import common
from type_defs.common import (
    SKIP_WEBSOCKET_PERSISTENCE_TYPES,
    STREAMING_MESSAGE_TYPES,
    MessageTypes,
)


class TestMessageTypeVocabulary:
    """Drift guard for the message-type vocabulary (Issue #13452)."""

    def test_message_types_is_an_enum(self):
        """A bare constant bag let the two derived sets be aliased (#13402)."""
        assert issubclass(MessageTypes, Enum)

    def test_members_are_plain_strings(self):
        """(str, Enum) keeps `message_type in <set>` working for raw strings."""
        assert MessageTypes.LLM_RESPONSE == "llm_response"
        assert hash(MessageTypes.LLM_RESPONSE) == hash("llm_response")

    def test_both_collections_are_frozensets_of_str_at_runtime(self):
        """NewType is erased at runtime; behaviour must be unchanged."""
        for collection in (SKIP_WEBSOCKET_PERSISTENCE_TYPES, STREAMING_MESSAGE_TYPES):
            assert isinstance(collection, frozenset)
            assert all(type(item) is str for item in collection)

    def test_no_collection_member_is_outside_the_enum(self):
        """Every entry must come from MessageTypes — no stray literals."""
        known = {member.value for member in MessageTypes}
        assert SKIP_WEBSOCKET_PERSISTENCE_TYPES <= known
        assert STREAMING_MESSAGE_TYPES <= known

    def test_the_two_collections_have_distinct_types(self):
        """Assigning one where the other is expected must be a type error."""
        skip_type = common.__annotations__["SKIP_WEBSOCKET_PERSISTENCE_TYPES"]
        streaming_type = common.__annotations__["STREAMING_MESSAGE_TYPES"]
        assert skip_type is not streaming_type
        assert skip_type is common.SkipPersistenceTypes
        assert streaming_type is common.StreamingTypes


class TestStreamingMessageTypes:
    """Which message types accumulate as a stream."""

    def test_streaming_message_types_constant(self):
        """Verify STREAMING_MESSAGE_TYPES contains expected values."""
        assert "llm_response" in STREAMING_MESSAGE_TYPES
        assert "llm_response_chunk" in STREAMING_MESSAGE_TYPES
        assert "response" in STREAMING_MESSAGE_TYPES
        assert len(STREAMING_MESSAGE_TYPES) == 3

    def test_streaming_types_are_not_the_persistence_skip_list(self):
        """Issue #13162: the two sets must stay distinct.

        Aliasing STREAMING_MESSAGE_TYPES to SKIP_WEBSOCKET_PERSISTENCE_TYPES made
        api/chat.py treat terminal output, approval requests and reasoning-trace
        events as token-accumulating streams, so merge_messages kept only the
        longest one per 2-minute window and dropped the rest.
        """
        assert STREAMING_MESSAGE_TYPES < SKIP_WEBSOCKET_PERSISTENCE_TYPES
        for never_streaming in (
            "terminal_command",
            "terminal_output",
            "command_approval_request",
            "terminal_interpretation",
            "agent.step.start",
            "agent.tool.result",
        ):
            assert never_streaming in SKIP_WEBSOCKET_PERSISTENCE_TYPES
            assert never_streaming not in STREAMING_MESSAGE_TYPES

    @pytest.mark.parametrize(
        "message, streaming",
        [
            ({"messageType": "llm_response"}, True),
            ({"messageType": "llm_response_chunk"}, True),
            ({"messageType": "response"}, True),
            ({"type": "llm_response"}, True),
            ({"messageType": "terminal_command"}, False),
            ({"messageType": "system"}, False),
            ({}, False),
        ],
    )
    def test_the_type_is_read_from_either_key(self, message, streaming):
        assert _is_streaming_response(message) is streaming


def _message(text, sender="assistant", kind="llm_response", timestamp="2025-11-25 21:03:31", **extra):
    return {"timestamp": timestamp, "sender": sender, "text": text, "messageType": kind, **extra}


class TestMergeMessages:
    """``api.chat.merge_messages``: what a browser save keeps of the stored messages."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("saved_by_the_browser", [False, True])
    async def test_accumulated_stream_states_become_one_message(self, saved_by_the_browser):
        """Chat 9 (session 0922a948): every accumulated state had been stored as its own message."""
        final_text = "`Retrieving system information...`"
        states = [_message(f" {final_text[:end]}") for end in [*range(1, len(final_text), 3), len(final_text)]]

        merged = await merge_messages(states, [states[-1]] if saved_by_the_browser else [])

        assert [message["text"] for message in merged] == [f" {final_text}"]

    @pytest.mark.asyncio
    async def test_the_longer_streaming_text_wins(self):
        merged = await merge_messages([_message("Hello")], [_message("Hello world, how are you?")])

        assert [message["text"] for message in merged] == ["Hello world, how are you?"]

    @pytest.mark.asyncio
    async def test_saved_replies_more_than_two_minutes_apart_are_both_kept(self):
        new = [_message("first", timestamp="2025-01-01 10:00:00"), _message("later", timestamp="2025-01-01 10:05:00")]

        merged = await merge_messages([], new)

        assert [message["text"] for message in merged] == ["first", "later"]

    @pytest.mark.asyncio
    async def test_terminal_output_the_browser_does_not_hold_is_preserved(self):
        hello = _message("Hello", sender="user", kind="default", timestamp="2025-01-01 10:00:00")
        output = _message("$ whoami", "agent_terminal", "terminal_output", "2025-01-01 10:00:05")

        merged = await merge_messages([hello, output], [hello])

        assert merged == [hello, output]

    @pytest.mark.asyncio
    async def test_a_command_approval_request_is_preserved(self):
        reply = _message("`Retrieving system information...`")
        request = _message("Agent wants to execute: `uname -a`", kind="command_approval_request")
        request["timestamp"] = "2025-11-25 21:04:12"

        merged = await merge_messages([reply, request], [reply])

        assert merged == [reply, request]

    @pytest.mark.asyncio
    async def test_the_new_version_replaces_the_one_with_the_same_id(self):
        merged = await merge_messages([_message("Hello", id="msg-001")], [_message("Hello world!", id="msg-001")])

        assert [message["text"] for message in merged] == ["Hello world!"]

    @pytest.mark.asyncio
    async def test_an_assistant_message_with_the_same_content_and_another_id_is_a_duplicate(self):
        """Issue #716: the content identifies an assistant message, not its id."""
        merged = await merge_messages([_message("Hello there!", id="a")], [_message("Hello there! ", id="b")])

        assert [message["id"] for message in merged] == ["b"]
