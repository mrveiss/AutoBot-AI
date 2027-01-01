# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unparsed call spans: stored and visible text agree, mentions and code examples stay (#23296, #23626 review)."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from chat_workflow import final_pass
from chat_workflow.graph_parse_feedback import apply_parse_feedback
from chat_workflow.reflection_gate import NO_ANSWER_FALLBACK
from chat_workflow.reply_persistence import reply_prose_text
from chat_workflow.tool_call_args import clean_reply_text, lacks_answer, visible_answer
from testkit.awaitable_recorder import awaiting

PARSED = "<tool_call name=\"x\" params='{}'>x</tool_call>"
UNMATCHED = '<TOOL_CALL tool="web_search">Search for weather</TOOL_CALL>'
UNDECODABLE = '<TOOL_CALL name="web_search" params=\'{"query": }\'>search</TOOL_CALL>'


def test_an_unmatched_call_leaves_its_body_in_neither_stored_nor_visible_text():
    assert reply_prose_text(UNMATCHED) == visible_answer(UNMATCHED) == ""
    reply = f"Let me look.\n{UNMATCHED}\nDone."
    assert reply_prose_text(reply) == visible_answer(reply) == "Let me look.\n\nDone."


def test_prose_after_an_unclosed_call_is_not_taken_by_a_later_calls_closer():
    reply = f'<TOOL_CALL tool="a"> Keep this.\n{UNMATCHED}'
    assert clean_reply_text(reply) == "Keep this."


def test_tags_quoted_alone_do_not_take_the_prose_between_them():
    reply = 'Open with `<TOOL_CALL tool="x">` and close with `</TOOL_CALL>` here.'
    assert "and close with" in clean_reply_text(reply) and "and close with" in visible_answer(reply)


def test_a_line_of_backticks_and_tildes_does_not_close_a_backtick_fence():
    reply = f"```\n{UNDECODABLE}\n```~~~\n[THOUGHT]literal[/THOUGHT]\n```"
    assert clean_reply_text(reply) == "```\n```~~~\n[THOUGHT]literal[/THOUGHT]\n```"


@pytest.mark.parametrize(
    "text",
    ["```xml\n<think>example</think>\n```", "Write `<think>example</think>` like that."],
    ids=["fence", "span"],
)
def test_a_think_example_in_code_is_kept_and_is_an_answer(text):
    assert visible_answer(text) == text
    update = {
        "llm_response": text,
        "iteration_count": 2,
        "all_llm_responses": [text],
        "workflow_messages": [],
        "tool_calls": [],
    }
    out = asyncio.run(apply_parse_feedback({}, update))
    assert out["llm_response"] == text and not out["workflow_messages"]


def test_a_think_block_holding_an_unclosed_fence_is_still_reasoning():
    assert visible_answer("<think>\n```\nls\n</think>") == ""


@pytest.mark.parametrize("fence", ["`", "``", "```"])
@pytest.mark.parametrize("call", [PARSED, UNDECODABLE, UNMATCHED], ids=["parsed", "undecodable", "unmatched"])
def test_an_inline_span_holding_only_a_call_is_no_answer(fence, call):
    text = f"{fence}{call}{fence}"
    assert reply_prose_text(text) == "" and visible_answer(text) == "" and lacks_answer(text, 2)


def test_a_span_with_code_beside_its_call_and_an_empty_pair_of_backticks_stay():
    assert reply_prose_text(f"Run `ls {PARSED}` now.") == "Run `ls ` now."
    assert reply_prose_text("Type `` to start.") == "Type `` to start."


QUOTED_SLASH = '<TOOL_CALL name="web_search" params=\'{"html": "a/>b"}\'>x'


def test_a_slash_bracket_inside_quoted_params_does_not_close_the_tag():
    assert visible_answer(QUOTED_SLASH) == "" and lacks_answer(QUOTED_SLASH, 2)
    assert clean_reply_text(QUOTED_SLASH) == "x"  # an unclosed call loses its tag, not what follows
    closed = '<TOOL_CALL tool="web_search" params=\'{"html": "a/>b"}\'>x</TOOL_CALL>'
    assert reply_prose_text(closed) == visible_answer(closed) == ""


def test_a_real_self_closing_call_still_ends_at_its_tag():
    reply = "<TOOL_CALL tool='x' params='{\"q\": \"it's\"}' /> Done."
    assert reply_prose_text(reply) == visible_answer(reply) == "Done."


@pytest.mark.parametrize(
    "call",
    [
        "<TOOL_CALL tool='x' params='{\"q\": \"the users' files\"}' />",
        '<TOOL_CALL tool="x" params={"a": 1} />',
    ],
    ids=["apostrophe-then-space", "unquoted"],
)
def test_a_self_closing_call_with_unreadable_attributes_ends_at_its_tag(call):
    reply = f"{call} The answer is 4."
    assert reply_prose_text(reply) == visible_answer(reply) == "The answer is 4."


def test_a_slash_bracket_inside_an_unreadable_value_does_not_close_the_tag():
    reply = "<TOOL_CALL tool='x' params='{\"q\": \"the users' a/>b\"}'>x"
    assert visible_answer(reply) == "" and lacks_answer(reply, 2)


def test_a_closer_in_a_later_fence_takes_no_prose_with_it():
    reply = 'Start:\n```\n<TOOL_CALL name="x">\n```\nThen write args.\nEnd:\n```\n</TOOL_CALL>\n```'
    stored = reply_prose_text(reply)
    assert "Then write args." in stored and "End:" in stored and "TOOL_CALL" not in stored
    assert visible_answer(reply) == "Start:"


def test_a_call_whose_body_holds_a_whole_fence_is_still_removed_whole():
    reply = 'Before.\n<TOOL_CALL name="x">\n```\nls\n```\n</TOOL_CALL>\nAfter.'
    assert reply_prose_text(reply) == visible_answer(reply) == "Before.\n\nAfter."


def test_a_fence_left_open_in_one_think_block_does_not_hide_the_next():
    assert visible_answer("<think>\n```\nls\n</think>\n<think>hmm</think>") == ""


@pytest.mark.parametrize("mention", ["`<TOOL_CALL>`", "<TOOL_CALL>"], ids=["quoted", "bare"])
def test_a_bare_mention_stays_beside_another_calls_closer(mention):
    text = f"I use the {mention} tag."
    reply = f'{text}\n<TOOL_CALL tool="x">x</TOOL_CALL>'
    assert clean_reply_text(reply) == reply_prose_text(reply) == visible_answer(reply) == text


def test_a_quoted_mention_stays_beside_a_stray_closer():
    reply = "I use the `<TOOL_CALL>` tag.\n</TOOL_CALL>"
    assert clean_reply_text(reply) == "I use the `<TOOL_CALL>` tag."


@pytest.mark.parametrize("params", ["{}", '"{}"'], ids=["unquoted", "quoted"])
def test_a_long_attribute_value_is_read_to_its_end(params):
    # Checks only that a long value is read to its end. This input did not reproduce CodeQL's py/redos report on the
    # old one-pattern reader, so it is no ReDoS regression guard; the CodeQL check is.
    value = params.format("!\x7f-=" * 20_000)
    reply = f"<TOOL_CALL tool='x' params={value} /> The answer is 4."
    assert reply_prose_text(reply) == visible_answer(reply) == "The answer is 4."


# The decision table of ``unparsed_calls._self_closes``, one group of rows per cell.
SELF_CLOSING = {
    "1-readable": "<TOOL_CALL tool='x' params='{}'/>",
    "2-quote": "<TOOL_CALL tool='x' params='{\"q\": \"the users' files\"}' />",
    "2-quote-no-blank": "<TOOL_CALL tool='x' params='{\"q\": \"the users' files\"}'/>",
    "2-brace": '<TOOL_CALL tool="x" params={"a": 1} />',
    "2-brace-no-blank": '<TOOL_CALL tool="x" params={"a": 1}/>',
    "2-no-params": "<TOOL_CALL tool='the users' files' />",
    "2-escaped-quotes": r"""<TOOL_CALL name=\"search\" params=\"{}\" />""",
    "2-attr-after-params": '<TOOL_CALL params=\'{"q": "the users\' files"}\' name="search" />',
}
NOT_SELF_CLOSING = {
    "3-element": '<TOOL_CALL name="execute_command" params=\'{"command":"echo <br/> >> index.html',
    "3-other-quote": '<TOOL_CALL name="execute_command" params=\'{"command":"echo <a href="x"/> >> index.html',
    "3-brace-in-quoted": '<TOOL_CALL name="execute_command" params=\'{"command":"echo ${HOME}/> index.html',
    "3-unquoted": '<TOOL_CALL name="execute_command" params={"command":"echo <a href="x"/> >> index.html',
    "4-closes-later": "<TOOL_CALL tool='x' params='{\"q\": \"the users' a'/>b\"}'>x",
    "4-closes-later-after-quote": "<TOOL_CALL tool='x' params='{\"h\": \"the users' <a b='1'/> link\"}'>x",
    "4-closes-later-escaped": r"""<TOOL_CALL tool=\"x\" params=\"{"h": "<a b=\"1\"/> <br> link"}\">x""",
    "5-readable": "<TOOL_CALL tool='x' params='{}'> The answer is 4.",
    "5-unreadable": "<TOOL_CALL tool='x' params='{\"q\": \"the users' files\"}'> The answer is 4.",
}


@pytest.mark.parametrize("call", SELF_CLOSING.values(), ids=SELF_CLOSING.keys())
def test_a_self_closing_cell_keeps_the_text_after_its_tag(call):
    reply = f"{call} The answer is 4."
    assert reply_prose_text(reply) == visible_answer(reply) == "The answer is 4."
    assert not lacks_answer(reply, 2)


@pytest.mark.parametrize("reply", NOT_SELF_CLOSING.values(), ids=NOT_SELF_CLOSING.keys())
def test_a_cell_that_does_not_self_close_runs_to_the_end(reply):
    assert visible_answer(reply) == "" and lacks_answer(reply, 2)


@pytest.mark.asyncio
async def test_a_call_cut_off_after_an_element_gets_one_fallback():
    streamed: list = []
    text = NOT_SELF_CLOSING["3-element"]
    held = AsyncMock(return_value=(0, [{"type": "response", "content": text}], text, ("step", 0.0)))
    with (
        patch.object(final_pass, "_run_held", held),
        patch("chat_workflow.graph_hooks._emit_planned_agent_complete_hook", AsyncMock()),
    ):
        out = await final_pass.run_final_pass({}, {"configurable": {"stream_callback": awaiting(streamed)}})
    assert [m["content"] for m in out["workflow_messages"]] == [NO_ANSWER_FALLBACK]
    assert [m["content"] for m in streamed if m.get("content") == NO_ANSWER_FALLBACK] == [NO_ANSWER_FALLBACK]
