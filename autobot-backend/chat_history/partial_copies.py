# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""When one stored chat message is only a copy of another (#24478).

One rule for a browser save (``api.chat.merge_messages``) and a session load
(``chat_history.deduplication``). A copy is dropped only when both the time and the text
say it is the same message; in any doubt it is kept.
"""

from collections import defaultdict
from datetime import datetime
from typing import Any, Callable, Dict, Iterator, List

from autobot_shared.ssot_constants import CategoryDefaults
from chat_history.message_schema import COMPLETED_KEY, message_role, message_text
from chat_history.message_times import parse_message_timestamp

Message = Dict[str, Any]

#: Copies further apart than this are separate messages.
COPY_WINDOW_S = 120


def _is_whole_reply(message: Message) -> bool:
    """A finished reply, never an unfinished streaming state (#21904)."""
    metadata = message.get("metadata")
    if not isinstance(metadata, dict):
        return False
    return metadata.get(COMPLETED_KEY) is True or metadata.get("iteration") is not None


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


def _message_id(message: Message) -> Any:
    return message.get("id") or message.get("messageId")


def _seconds_apart(first: Message, second: Message) -> float:
    at, other = (parse_message_timestamp(m.get("timestamp")) for m in (first, second))
    return abs((other - at).total_seconds()) if at and other else float("inf")


def without_sent(stored: List[Message], sent: List[Message], signature: Callable[[Message], tuple]) -> List[Message]:
    """The *stored* messages that *sent* does not carry.

    A sent message stands for one stored message: one with its id, else one with its *signature*.
    Of several, one with the same signature goes first, then the nearest in time, then the newest.
    So words repeated on purpose, and messages that share an id, are each kept.
    """
    by_id: Dict[Any, List[int]] = defaultdict(list)
    by_signature: Dict[tuple, List[int]] = defaultdict(list)
    for index, message in enumerate(stored):
        if _message_id(message):
            by_id[_message_id(message)].append(index)
        by_signature[signature(message)].append(index)
    taken: set = set()
    for message in sorted(sent, key=lambda m: _message_id(m) not in by_id):  # those with a stored id first
        own = signature(message)
        candidates = by_id.get(_message_id(message)) or by_signature.get(own, [])
        free = [index for index in candidates if index not in taken]
        if free:
            rank = {i: (signature(stored[i]) != own, _seconds_apart(stored[i], message), -i) for i in free}
            taken.add(min(free, key=rank.__getitem__))
    return [message for index, message in enumerate(stored) if index not in taken]


def _fuller_version(sent: Message, held: List[Message]) -> Message:
    """*sent*, or the stored reply of the same id when *sent* is only an unfinished or earlier form of it."""
    text = message_text(sent).strip()
    same = [m for m in held if message_text(m).strip() == text]
    best = max(same or held, key=lambda m: (_is_whole_reply(m), len(message_text(m).strip())))
    if message_role(sent) != message_role(best):
        return sent
    if _is_whole_reply(best) and not _is_whole_reply(sent):
        return best  # a reply joined from several segments is stored under the last one's id
    return best if not same and _is_partial_copy(sent, best) else sent


def with_longer_stored_versions(
    stored: List[Message], supplied: List[Message], is_streaming: Callable[[Message], bool]
) -> List[Message]:
    """*supplied*, where a lesser form of a stored streaming reply with the same id gives way to it."""
    by_id: Dict[Any, List[Message]] = defaultdict(list)
    for message in stored:
        if is_streaming(message) and _message_id(message):
            by_id[_message_id(message)].append(message)
    return [_fuller_version(m, by_id[_message_id(m)]) if _message_id(m) in by_id else m for m in supplied]


def _origin(message: Message) -> tuple:
    """Who wrote a message, and the id its channel gave it; None where it names neither."""
    metadata = message.get("metadata")
    return message.get("authorId"), metadata.get("message_id") if isinstance(metadata, dict) else None


def _sent_apart(first: Message, second: Message) -> bool:
    """True when both name a writer, or both a channel message, and the two differ."""
    return any(a is not None and b is not None and a != b for a, b in zip(_origin(first), _origin(second)))


def without_repeated_saves(messages: List[Message]) -> List[Message]:
    """*messages* without a second save of one user message.

    That is the same text, close in time, with nothing from another sender in between, and no
    sign of another writer or channel message. The same words sent again are a message of their own.
    """
    kept: List[Message] = []
    seen: Dict[str, List[Message]] = defaultdict(list)
    for message in messages:
        if message.get("sender") != CategoryDefaults.ROLE_USER:
            seen.clear()
            kept.append(message)
            continue
        earlier = seen[message_text(message)]
        at = parse_message_timestamp(message.get("timestamp"))
        if any(
            _close_in_time(parse_message_timestamp(m.get("timestamp")), at) and not _sent_apart(m, message)
            for m in earlier
        ):
            continue
        kept.append(message)
        earlier.append(message)
    return kept
