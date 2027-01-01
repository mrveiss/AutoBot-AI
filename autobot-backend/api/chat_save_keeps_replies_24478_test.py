# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a browser save keeps of the stored replies (#24478)."""

import json

import pytest

from api.chat import _merge_chat_messages, merge_messages
from chat_history.session_lease_20862_test import _Manager
from testkit.async_bounds import bound_async_tests

_LONG_START = "x" * 400


def _message(ident, text, at, sender="assistant", kind="llm_response", **extra):
    stamp = f"2026-01-01T{at}+00:00"
    return {"id": ident, "sender": sender, "text": text, "messageType": kind, "timestamp": stamp, **extra}


def _user(ident, text, at):
    return _message(ident, text, at, sender="user", kind="default")


def _two_turns():
    return [
        _user("u1", "first question", "10:00:00"),
        _message("a1", "Yes.", "10:00:05"),
        _user("u2", "second question", "10:00:30"),
        _message("a2", "Yes. And here is a much longer answer.", "10:00:35"),
    ]


def _ids(messages):
    return [m["id"] for m in messages]


async def _merged_ids(stored, supplied):
    return _ids(await merge_messages(stored, supplied))


@pytest.mark.parametrize("held", [[], ["u1"], ["u2", "a2"]])
async def test_replies_of_different_turns_are_all_kept(held):
    stored = _two_turns()
    supplied = [m for m in stored if m["id"] in held]

    assert await _merged_ids(stored, supplied) == ["u1", "a1", "u2", "a2"]


async def test_a_shorter_reply_more_than_two_minutes_before_a_longer_one_is_kept():
    stored = [_message("a1", "Yes.", "10:00:00"), _message("a2", "Yes. More.", "10:02:01")]

    assert await _merged_ids(stored, [stored[1]]) == ["a1", "a2"]


@pytest.mark.parametrize("supplied_count", [0, 1])
async def test_two_different_answers_of_one_window_are_both_kept(supplied_count):
    stored = [_message("a1", "Done.", "10:00:00"), _message("a2", "I could not find the file.", "10:00:05")]

    assert await _merged_ids(stored, stored[1:][:supplied_count]) == ["a1", "a2"]


async def test_a_finished_reply_is_not_a_copy_of_a_longer_one_that_begins_with_it():
    stored = [
        _message("a1", "OK", "10:00:00", metadata={"completed": True}),
        _message("a2", "OK, I will also check the logs.", "10:00:05", metadata={"completed": True}),
    ]

    assert await _merged_ids(stored, stored[1:]) == ["a1", "a2"]


async def test_a_reply_with_no_readable_time_is_kept():
    unread = {"sender": "assistant", "text": "Yes.", "messageType": "llm_response"}

    merged = await merge_messages([unread], [_message("a2", "Yes. More.", "10:00:00")])

    assert [m["text"] for m in merged] == ["Yes.", "Yes. More."]


@pytest.mark.parametrize("supplied_count", [0, 1])
async def test_the_partial_copies_of_one_answer_become_the_longest(supplied_count):
    states = [_message(f"s{n}", "The disk is full."[:n], f"10:00:0{n % 10}") for n in (3, 8, 17)]

    assert await _merged_ids(states, states[-1:][:supplied_count]) == ["s17"]


async def test_an_earlier_state_in_the_browser_does_not_replace_the_stored_reply():
    stored = [_message("a1", "The disk is full.", "10:00:00")]

    merged = await merge_messages(stored, [_message("a1", "The disk", "10:00:00")])

    assert [m["text"] for m in merged] == ["The disk is full."]


async def test_words_repeated_on_purpose_are_kept_as_often_as_they_are_stored():
    stored = [_user("u1", "yes", "10:00:00"), _message("a1", "Next?", "10:00:05"), _user("u2", "yes", "10:01:00")]

    assert await _merged_ids(stored, stored[:1]) == ["u1", "a1", "u2"]


async def test_one_sent_message_stands_for_one_stored_message_under_another_id():
    stored = [_user("u1", "yes", "10:00:00")]

    assert await _merged_ids(stored, [_user("local-1", "yes", "10:00:00")]) == ["local-1"]


@pytest.mark.parametrize("sender", ["user", "assistant"])
async def test_messages_that_only_begin_alike_are_both_kept(sender):
    stored = [_message("m1", _LONG_START + "one", "10:00:00", sender=sender)]
    supplied = [_message("m2", _LONG_START + "two", "10:05:00", sender=sender)]

    assert await _merged_ids(stored, supplied) == ["m1", "m2"]


def _stored_ids(folder):
    return _ids(json.loads((folder / "c1_chat.json").read_text(encoding="utf-8"))["messages"])


@pytest.mark.parametrize("stored", [_two_turns(), [_user("u1", "yes", "10:00:00"), _user("u2", "yes", "10:05:00")]])
async def test_a_save_of_an_older_list_leaves_every_stored_message_in_the_file(tmp_path, stored):
    manager = _Manager(str(tmp_path))
    await manager.save_session("c1", messages=stored)
    older = stored[:1]

    merged, discard = await _merge_chat_messages(manager, "c1", older, "req")
    await manager.save_session("c1", messages=merged, discard=discard)

    assert discard == frozenset()
    assert _stored_ids(tmp_path) == _ids(stored)


async def test_a_save_removes_the_partial_copies_from_the_file(tmp_path):
    manager = _Manager(str(tmp_path))
    question = _user("u1", "what is wrong?", "10:00:00")
    states = [_message("s1", "The disk", "10:00:01"), _message("s2", "The disk is full.", "10:00:02")]
    await manager.save_session("c1", messages=[question, *states])

    merged, discard = await _merge_chat_messages(manager, "c1", [question, states[-1]], "req")
    await manager.save_session("c1", messages=merged, discard=discard)

    assert _stored_ids(tmp_path) == ["u1", "s2"]


bound_async_tests(globals(), seconds=10)
