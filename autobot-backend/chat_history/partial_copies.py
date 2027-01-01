# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""When one stored chat message is only a copy of another (#24478).

One rule for a browser save (``api.chat.merge_messages``) and a session load
(``chat_history.deduplication``). A copy is dropped only when both the time and the text
say it is the same message; in any doubt it is kept.
"""

from datetime import datetime
from typing import Any, Callable, Dict, Iterator, List

from autobot_shared.ssot_constants import CategoryDefaults
from chat_history.message_schema import message_role, message_text
from chat_history.message_times import parse_message_timestamp

Message = Dict[str, Any]

#: Copies further apart than this are separate messages.
COPY_WINDOW_S = 120


def _is_whole_reply(message: Message) -> bool:
    """A finished reply, never an unfinished streaming state (#21904)."""
    metadata = message.get("metadata")
    if not isinstance(metadata, dict):
        return False
    return metadata.get("completed") is True or metadata.get("iteration") is not None


def _is_partial_copy(message: Message, other: Message) -> bool:
    """True when *message* is an earlier state of *other*: *other*'s text starts with all of it."""
    if _is_whole_reply(message) or message_role(message) != message_role(other):
        return False
    return message_text(other).strip().startswith(message_text(message).strip())


def _close_in_time(first: datetime | None, second: datetime | None) -> bool:
    if first is None or second is None:
        return False
    return abs((second - first).total_seconds()) <= COPY_WINDOW_S


def _streaming_windows(messages: List[Message], is_streaming: Callable[[Message], bool]) -> Iterator[List[int]]:
    """Indexes of the streaming messages of each window.

    Any other message ends a window, and so does a gap in time. A streaming message with no
    readable time is in no window.
    """
    window: List[int] = []
    last: datetime | None = None
    for index, message in enumerate(messages):
        if not is_streaming(message):
            yield window
            window, last = [], None
            continue
        at = parse_message_timestamp(message.get("timestamp"))
        if at is None:
            continue
        if last and not _close_in_time(last, at):
            yield window
            window = []
        window.append(index)
        last = at
    yield window


def without_partial_copies(messages: List[Message], is_streaming: Callable[[Message], bool]) -> List[Message]:
    """*messages*, in their order, without the streaming states a longer one of the same window continues."""
    dropped: set = set()
    for window in _streaming_windows(messages, is_streaming):
        kept: List[Message] = []
        longest_first = sorted(
            window,
            key=lambda i: (len(message_text(messages[i]).strip()), _is_whole_reply(messages[i])),
            reverse=True,
        )
        for index in longest_first:
            if any(_is_partial_copy(messages[index], longer) for longer in kept):
                dropped.add(index)
            else:
                kept.append(messages[index])
    return [message for index, message in enumerate(messages) if index not in dropped]


def with_longer_stored_versions(
    stored: List[Message], supplied: List[Message], is_streaming: Callable[[Message], bool]
) -> List[Message]:
    """*supplied*, where an earlier state of a stored streaming reply with the same id gives way to it."""
    by_id = {m.get("id") or m.get("messageId"): m for m in stored if is_streaming(m)}
    by_id.pop(None, None)
    result = []
    for message in supplied:
        held = by_id.get(message.get("id") or message.get("messageId"))
        if held is not None and len(message_text(message).strip()) < len(message_text(held).strip()):
            if _is_partial_copy(message, held):
                message = held
        result.append(message)
    return result


def without_repeated_saves(messages: List[Message]) -> List[Message]:
    """*messages* without a second save of one user message.

    That is the same text, close in time, with nothing from another sender in between. The same
    words sent again later are a message of their own.
    """
    kept: List[Message] = []
    seen: Dict[str, datetime | None] = {}
    for message in messages:
        if message.get("sender") != CategoryDefaults.ROLE_USER:
            seen.clear()
            kept.append(message)
            continue
        text, at = message_text(message), parse_message_timestamp(message.get("timestamp"))
        if not _close_in_time(seen.get(text), at):
            kept.append(message)
            seen[text] = at
    return kept
