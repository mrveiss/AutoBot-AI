# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Chat reply parsing: bare tag in prose, prompt example, fenced calls, mismatched reasoning, no-answer fallback (#23296)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import chat_workflow.graph as graph
from async_chat_workflow import WorkflowMessage
from chat_workflow import final_pass, limits
from chat_workflow.graph_parse_feedback import apply_parse_feedback
from chat_workflow.manager import ChatWorkflowManager
from chat_workflow.reflection_gate import NO_ANSWER_FALLBACK
from chat_workflow.reply_persistence import reply_prose_text
from chat_workflow.thought_markers import (
    TOOL_CALL_MARK,
    detect_content_type,
    find_new_segment_start,
    may_change_segment,
    split_reasoning_blocks,
)
from chat_workflow.tool_call_args import (
    clean_reply_text,
    is_deferred_plan,
    mark_tool_calls,
    parse_failure_step,
    parse_tool_args,
    tool_call_parse_report,
    visible_answer,
)
from chat_workflow.tool_call_grammar import TOOL_CALL_PATTERN
from rlm.types import ReflectionResult, ReflectionVerdict, RLMConfig
from testkit.fake_http_client import FakeStreamBody

CALL = '<TOOL_CALL name="execute_command" params=\'{"command":"echo hi"}\'>say hi</TOOL_CALL>'


def test_a_bare_tag_in_prose_is_not_a_failed_call_and_spends_no_retry():  # #23295
    text = "I use the `<TOOL_CALL>` tag to run tools."
    report = tool_call_parse_report(text)
    assert report.failed == 0 and not report.tag_present
    assert parse_failure_step(text, 2) is None


def test_a_malformed_call_with_a_name_is_still_reported():  # #23295
    report = tool_call_parse_report('<TOOL_CALL name="web_search" params=\'{"q": \'>x')
    assert report.failed == 1


def test_a_call_with_reordered_attributes_is_still_reported_and_cleaned():  # #23295
    text = """<TOOL_CALL params='{}' name="web_search">x</TOOL_CALL>"""
    assert tool_call_parse_report(text).failed == 1
    assert "TOOL_CALL" not in clean_reply_text(text)


def test_the_prompt_example_parses_and_both_quote_kinds_are_accepted():  # #23294
    prompt = Path(__file__).parents[1] / "resources/prompts/chat/system_prompt.md"
    text = prompt.read_text(encoding="utf-8")
    calls = TOOL_CALL_PATTERN.findall(text)
    assert calls and all(parse_tool_args(c[2]) for c in calls)
    assert not [c for c in calls if "'" in c[2]]  # no nested single quotes left in any example
    assert "escape every double quote" in text
    assert tool_call_parse_report(CALL.replace("echo hi", 'echo \\"it\'s\\"')).failed == 0


def test_a_fenced_parsed_call_is_stored_without_markup_or_empty_fence():  # #23174
    out = mark_tool_calls(f"Plan:\n```\n{CALL}\n```\nDone.", TOOL_CALL_MARK)
    assert "TOOL_CALL" not in out and "```" not in out
    assert out.replace(TOOL_CALL_MARK, "") == "Plan:\n\nDone."


def test_a_fence_without_a_call_is_unchanged():  # #23174
    text = "Run:\n```\nls -la\n```\nbye"
    assert mark_tool_calls(text, TOOL_CALL_MARK) == text


def test_a_call_between_two_code_blocks_leaves_both_blocks_intact():  # #23174
    text = f"```\nls\n```\n{CALL}\n```\nout\n```"
    assert mark_tool_calls(text, TOOL_CALL_MARK) == f"```\nls\n```\n{TOOL_CALL_MARK}\n```\nout\n```"


def test_a_fence_with_a_call_and_code_keeps_the_code():  # #23174
    out = mark_tool_calls(f"```\nls\n{CALL}\n```", TOOL_CALL_MARK)
    assert "ls" in out and "TOOL_CALL" not in out


@pytest.mark.parametrize(
    "text",
    [f"```bash\nls\n{CALL}```", f"```bash{CALL}\nls\n```", f"```bash\nls\n{CALL}\n```"],
    ids=["on-closer", "on-opener", "own-line"],
)
def test_a_removed_call_leaves_no_blank_line_in_a_code_box(text):  # #23626 review
    assert reply_prose_text(text) == "```bash\nls\n```"


@pytest.mark.parametrize(
    "fence, newline",
    [("```", "\n"), ("```", "\r\n"), ("~~~", "\n")],
    ids=["closer-glued-after-call", "crlf-closer", "tilde-fence"],
)
def test_a_closer_glued_to_a_call_leaves_no_empty_box(fence, newline):  # #23174
    out = mark_tool_calls(f"Plan:{newline}{fence}{newline}{CALL}{fence}{newline}Done.", TOOL_CALL_MARK)
    assert out == f"Plan:{newline}{TOOL_CALL_MARK}\nDone."


def test_a_thought_closed_by_think_is_reasoning_not_answer():  # #23173
    blocks, answer = split_reasoning_blocks("[THOUGHT] no more commands\n</think>\n\nThe search is done.")
    assert blocks == [("thought", "no more commands")] and answer == "The search is done."


def test_well_formed_reasoning_blocks_are_unchanged():  # #23173
    assert split_reasoning_blocks("[THOUGHT]a[/THOUGHT]\nanswer") == ([("thought", "a")], "answer")
    assert split_reasoning_blocks("plain answer") == ([], "plain answer")


def test_visible_answer_is_empty_for_thought_only_replies():  # #23296
    assert visible_answer(f"[THOUGHT] I will ask the user first {CALL}") == ""
    assert visible_answer("[THOUGHT]ask[/THOUGHT]") == ""
    assert visible_answer("") == ""
    assert visible_answer("<think>ask the user</think>") == ""
    assert visible_answer("Where are you?") == "Where are you?"


def _update(text: str) -> dict:
    return {
        "llm_response": text,
        "iteration_count": 2,
        "all_llm_responses": [text],
        "workflow_messages": [],
        "tool_calls": [],
    }


def test_graph_thought_only_final_iteration_gets_the_fallback_whatever_the_verdict():  # #23296
    out = apply_parse_feedback({}, _update("[THOUGHT] I will ask the user for their location[/THOUGHT]"))
    assert out["workflow_messages"][-1]["content"] == NO_ANSWER_FALLBACK and out["llm_response"] == ""
    kept = apply_parse_feedback({}, _update("Which city are you in?"))
    assert kept["llm_response"] == "Which city are you in?" and not kept["workflow_messages"]


class _Ctx:
    workflow_messages: list = []


def test_manager_thought_only_reply_gets_the_fallback():  # #23296
    ctx = _Ctx()
    ctx.workflow_messages = []
    message = ChatWorkflowManager._parse_exhausted_fallback(ctx, "[THOUGHT] ask first[/THOUGHT]", 3)
    assert message is not None and message.content == NO_ANSWER_FALLBACK
    assert ChatWorkflowManager._parse_exhausted_fallback(ctx, "an answer", 3) is None


PLAN_FIRST = f"[PLANNING]\n1. run the command\n[/PLANNING]\n{CALL}"


def test_manager_deferred_plan_first_reply_gets_no_fallback():  # #23626 review
    ctx = _Ctx()
    ctx.workflow_messages = []
    assert ChatWorkflowManager._parse_exhausted_fallback(ctx, PLAN_FIRST, 1) is None
    assert ctx.workflow_messages == []


def test_graph_deferred_plan_first_reply_keeps_the_plan_and_stored_response():  # #23626 review
    update = {**_update(PLAN_FIRST), "iteration_count": 1}
    out = apply_parse_feedback({}, update)
    assert out == {**update, "parse_retry_pending": False}


@pytest.mark.parametrize(
    "text",
    [
        '<tool_call>{"name": "web_search", "arguments": {"q": "x"}}</tool_call>',
        '<tool_call>{"name": "web_search", "arguments": {"q": "x"}}',
        "<TOOL_CALL tool=\"web_search\" params='{}'>x</TOOL_CALL>",
        '<TOOL_CALL tool="web_search">',
        '<TOOL_CALL params=\'{"q": "a>b"}\' name="web_search">x</TOOL_CALL>',
        "<TOOL_CALL></TOOL_CALL>",
        "<TOOL_CALL/>",
        "<TOOL_CALL />",
        '<TOOL_CALL>web_search("Riga")',
        '<TOOL_CALL tool="web_search"',
    ],
)
def test_a_call_without_a_leading_name_is_still_a_failure_and_its_tag_stripped(text):  # #23626 review
    assert tool_call_parse_report(text).failed == 1
    assert parse_failure_step(text, 2) is not None
    cleaned = clean_reply_text(text)
    assert "<tool_call" not in cleaned.lower() and "</tool_call" not in cleaned.lower()


def test_a_bare_mention_beside_a_real_call_is_still_prose():  # #23295
    report = tool_call_parse_report(f"The <TOOL_CALL> tag runs tools.\n{CALL}")
    assert report.failed == 0 and report.parsed == 1


UNCLOSED_THEN_ANSWER = "[THOUGHT] the user wants the city\n\nYou are in Riga."


def test_an_answer_after_an_unclosed_thought_is_kept_on_both_paths():  # #23626 review
    out = apply_parse_feedback({}, _update(UNCLOSED_THEN_ANSWER))
    assert out["llm_response"] == UNCLOSED_THEN_ANSWER and out["all_llm_responses"] == [UNCLOSED_THEN_ANSWER]
    assert not out["workflow_messages"]
    ctx = _Ctx()
    ctx.workflow_messages = []
    assert ChatWorkflowManager._parse_exhausted_fallback(ctx, UNCLOSED_THEN_ANSWER, 3) is None


def test_think_closes_a_planning_block_live_and_stored():  # #23173
    text = "[PLANNING] look it up </think> Done."
    assert detect_content_type(text) == "response"
    assert find_new_segment_start(text, "response", "planning") == " Done."
    assert split_reasoning_blocks(text) == ([("planning", "look it up")], "Done.")


async def _refused_plan_only(_client, _prompt, _iteration, _ctx):
    """A budget refusal or a provider HTTP error: the real error, then no response at all."""
    yield WorkflowMessage(type="error", content="LLM service error: 500", metadata={"error": True})
    yield (None, None, True)


@pytest.mark.asyncio
async def test_graph_plan_pass_with_no_response_adds_no_fallback_after_the_error():  # #23626 review
    manager = SimpleNamespace(_run_llm_iteration_plan_only=_refused_plan_only)
    streamed: list = []
    with (
        patch.object(graph, "attachment_prompt", AsyncMock(return_value="p")),
        patch.object(graph, "_emit_planned_agent_complete_hook", AsyncMock()),
    ):
        ctx = MagicMock()
        out = await graph._generate_response_planned(
            {"session_id": "s"}, manager, ctx, 1, [], streamed.append, "step", 0.0
        )
    assert [m["type"] for m in streamed] == ["error"]
    assert [m["type"] for m in out["workflow_messages"]] == ["error"] and not out["parse_retry_pending"]


@pytest.mark.asyncio
@pytest.mark.parametrize("pieces", [["</think>"], [" </", "think>"], [" </th", "ink", ">"]])
async def test_think_closes_the_live_bubble_however_the_tag_is_chunked(pieces):  # #23626 review
    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    chunks = ["[THOUGHT]", " look it up", *pieces, " Done."]
    body = FakeStreamBody([json.dumps({"response": c, "done": False}).encode() + b"\n" for c in chunks])

    stream = manager._stream_llm_response(SimpleNamespace(content=body), "model-a", "t1", False, [])
    messages = [item[0] async for item in stream if item[0] is not None]

    assert [m.metadata["completed_type"] for m in messages if m.type == "segment_complete"] == ["thought"]
    assert messages[-1].type == "response" and messages[-1].content == " Done."


def test_only_a_bracket_or_a_finished_think_closer_rescans_the_stream():  # #1313
    assert may_change_segment("x </think>", ">") and may_change_segment("x </THINK>", "INK>")
    assert may_change_segment("x [", "[")
    assert not may_change_segment("a -> b", "-> b") and not may_change_segment("</think> then", " then")


SQUARE_PLAN_FIRST = (
    "[PLANNING]\n1. run it\n[/PLANNING]\n"
    '[TOOL_CALL name="execute_command" params=\'{"command":"ls"}\']list[/TOOL_CALL]'
)


def test_a_square_bracket_plan_first_reply_is_a_deferred_plan_on_both_paths():  # #23626 review
    assert is_deferred_plan(SQUARE_PLAN_FIRST, 1) and not is_deferred_plan(SQUARE_PLAN_FIRST, 2)
    update = {**_update(SQUARE_PLAN_FIRST), "iteration_count": 1}
    assert apply_parse_feedback({}, update) == {**update, "parse_retry_pending": False}
    ctx = _Ctx()
    ctx.workflow_messages = []
    assert ChatWorkflowManager._parse_exhausted_fallback(ctx, SQUARE_PLAN_FIRST, 1) is None


def test_a_fence_emptied_by_removing_its_call_is_no_answer():  # #23626 review
    broken = '<TOOL_CALL name="web_search" params=\'{"q": \'>x</TOOL_CALL>'
    assert visible_answer(f"```\n{CALL}\n```") == "" and visible_answer(f"```json\n{broken}\n```") == ""
    assert "ls -la" in visible_answer("```\nls -la\n```")


THOUGHT_ONLY = "[THOUGHT] ask first[/THOUGHT]"
BROKEN_CALL = '<TOOL_CALL name="web_search" params=\'{"query": \'>look it up'
#: Matches the call grammar, but its params do not decode, so cleaning removes it.
UNDECODABLE_CALL = '<TOOL_CALL name="web_search" params=\'{"query": }\'>search</TOOL_CALL>'
OPEN_THOUGHT = "[THOUGHT] search once more\n"


@pytest.mark.parametrize(
    "text",
    [
        BROKEN_CALL,
        OPEN_THOUGHT + BROKEN_CALL,
        OPEN_THOUGHT + "<TOOL_CALL name=\"web_search\" params='{}'>search",
        OPEN_THOUGHT + '<TOOL_CALL name="web_search" params=',
        f"```json\n{BROKEN_CALL}\n```",
        OPEN_THOUGHT + '```bash\nls\n```\n<TOOL_CALL name="web_search" params=',
        OPEN_THOUGHT + '```bash\nls\n<TOOL_CALL name="web_search" params=',
        OPEN_THOUGHT + '```\n<TOOL_CALL name="web_search" params=\'{">x</TOOL_CALL>\n```',
        OPEN_THOUGHT + '```bash\nls\n```<TOOL_CALL name="web_search" params=',
        OPEN_THOUGHT + '```bash\nls\n```<TOOL_CALL name="web_search" params=\'{">x</TOOL_CALL>',
        OPEN_THOUGHT + "```bash\nls\n```" + UNDECODABLE_CALL,
        OPEN_THOUGHT + '```\n<TOOL_CALL name="web_search" params=\'{">x</TOOL_CALL>```',
        OPEN_THOUGHT + '```bash<TOOL_CALL name="web_search" params=\'{">x</TOOL_CALL>\n```',
    ],
    ids=[
        "text-after-tag",
        "open-thought-bad-params",
        "open-thought-no-closer",
        "open-thought-cut-off",
        "fenced",
        "closed-block-before-cut-off",
        "cut-off-inside-block",
        "open-thought-fenced-with-closer",
        "cut-off-glued-to-closer",
        "closed-call-glued-to-closer",
        "grammar-call-glued-to-closer",
        "closer-glued-after-call",
        "call-in-opener-info",
    ],
)
def test_nothing_from_an_unparsed_call_on_is_an_answer(text):  # #23296
    assert visible_answer(text) == ""


def test_text_outside_an_unparsed_call_is_still_an_answer():  # #23296
    assert visible_answer(f"Let me look.\n{BROKEN_CALL}") == "Let me look."
    assert visible_answer('[THOUGHT] emit <TOOL_CALL name="x">[/THOUGHT] Done.') == "Done."
    assert visible_answer('<TOOL_CALL tool="x">x</TOOL_CALL> Done.') == "Done."


@pytest.mark.parametrize(
    "text",
    [
        f"[THOUGHT] I will run ```{CALL}```\n[/THOUGHT]",
        f"[THOUGHT] a\n```{CALL}``` next\n[/THOUGHT]",
        f"{CALL}```bash\n```\n{THOUGHT_ONLY}",
    ],
    ids=["span-closing-a-line", "span-opening-a-line", "call-before-an-opener-with-info"],
)
def test_only_a_fence_line_is_split_at_a_call(text):  # #23626 review
    assert visible_answer(text) == ""


def _manager_replying(text: str) -> ChatWorkflowManager:
    """A real manager whose model call returns *text* with no parsed tool call."""

    async def _reply(_client, _prompt, _iteration, _ctx):
        yield (text, None)

    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    manager._collect_llm_iteration_response = _reply
    return manager


def _iteration_ctx(parse_failures: int = 0) -> SimpleNamespace:
    return SimpleNamespace(
        context={}, parse_failures=parse_failures, execution_history=[], workflow_messages=[], verifier_verdicts={}
    )


def _fallbacks(messages: list) -> int:
    contents = [m["content"] if isinstance(m, dict) else getattr(m, "content", None) for m in messages]
    return contents.count(NO_ANSWER_FALLBACK)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text, spent",
    [
        ("", 0),
        (THOUGHT_ONLY, 0),
        (BROKEN_CALL, limits.INVALID_CALL_LIMIT),
        (OPEN_THOUGHT + BROKEN_CALL, limits.INVALID_CALL_LIMIT),
    ],
    ids=["empty", "thought-only", "parse-exhausted", "open-thought-parse-exhausted"],
)
async def test_graph_turn_stores_and_streams_one_fallback(text, spent):  # #23296
    streamed: list = []
    with (
        patch.object(graph, "attachment_prompt", AsyncMock(return_value="p")),
        patch.object(graph, "_emit_planned_agent_complete_hook", AsyncMock()),
    ):
        out = await graph._generate_response_planned(
            {"session_id": "s", "parse_retries": spent},
            _manager_replying(text),
            _iteration_ctx(spent),
            2,
            [],
            streamed.append,
            "step",
            0.0,
        )
    assert _fallbacks(out["workflow_messages"]) == 1 and _fallbacks(streamed) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text, spent",
    [
        ("", 0),
        (THOUGHT_ONLY, 0),
        (BROKEN_CALL, limits.INVALID_CALL_LIMIT),
        (OPEN_THOUGHT + BROKEN_CALL, limits.INVALID_CALL_LIMIT),
    ],
    ids=["empty", "thought-only", "parse-exhausted", "open-thought-parse-exhausted"],
)
async def test_legacy_loop_yields_one_fallback(text, spent):  # #23296
    ctx = _iteration_ctx(spent)
    stream = _manager_replying(text)._yield_llm_response_and_check_stop(None, "p", 2, ctx)
    items = [item async for item in stream]
    assert _fallbacks(items) == 1 and _fallbacks(ctx.workflow_messages) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    ["", THOUGHT_ONLY, OPEN_THOUGHT + CALL, OPEN_THOUGHT + UNDECODABLE_CALL, BROKEN_CALL, OPEN_THOUGHT + BROKEN_CALL],
    ids=["empty", "thought-only", "open-thought-call", "open-thought-undecodable", "unclosed", "open-thought-unclosed"],
)
async def test_final_pass_stores_and_streams_one_fallback(text):  # #23296
    streamed: list = []
    message = {"type": "response", "content": text}
    held = AsyncMock(return_value=(0, [message], text, ("step", 0.0)))
    with (
        patch.object(final_pass, "_run_held", held),
        patch("chat_workflow.graph_hooks._emit_planned_agent_complete_hook", AsyncMock()),
    ):
        out = await final_pass.run_final_pass({}, {"configurable": {"stream_callback": streamed.append}})
    assert [m["content"] for m in out["workflow_messages"]] == [NO_ANSWER_FALLBACK]
    assert _fallbacks(streamed) == 1 and out["all_llm_responses"] == [""]


@pytest.mark.asyncio
async def test_final_pass_keeps_a_real_error_instead_of_the_fallback():  # #23626 review
    error = {"type": "error", "content": "LLM service error: 500"}
    held = AsyncMock(return_value=(0, [error], None, ("step", 0.0)))
    with (
        patch.object(final_pass, "_run_held", held),
        patch("chat_workflow.graph_hooks._emit_planned_agent_complete_hook", AsyncMock()),
    ):
        out = await final_pass.run_final_pass({}, {"configurable": {}})
    assert out["workflow_messages"] == [error] and out["all_llm_responses"] == [""]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text, fallbacks, evaluations",
    [(THOUGHT_ONLY, 1, 0), ("Which city are you in?", 0, 2)],
    ids=["thought-only", "readable"],
)
async def test_an_indeterminate_verdict_never_leaves_the_turn_without_an_answer(text, fallbacks, evaluations):  # #23296
    """A thought-only reply already ends on the fallback; a readable one is kept, unverified (#21845)."""
    verdict = ReflectionResult(ReflectionVerdict.INDETERMINATE, None, evaluator_failed=True)
    evaluator = MagicMock(evaluate=AsyncMock(return_value=verdict))
    state = {**apply_parse_feedback({}, _update(text)), "user_message": "weather?"}
    with patch("rlm.ResponseQualityEvaluator", return_value=evaluator):
        out = await graph.reflect_on_response(state, {"configurable": {"rlm_config": RLMConfig(enabled=True)}})
    assert _fallbacks(state["workflow_messages"]) == fallbacks and evaluator.evaluate.await_count == evaluations
    assert graph.route_after_reflection({**state, **out}) == "inline_judge_response"


_CALL_FREE_BOX = "```py\nx = 1\n\n```"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text, expected",
    [
        (f"Run:\n{_CALL_FREE_BOX}\n```bash\n{CALL}\n```", f"Run:\n{_CALL_FREE_BOX}"),
        (f"```bash\nls\n{CALL}\n```", "```bash\nls\n```"),
        (f"Run:\n```\n{UNDECODABLE_CALL}\n```", "Run:"),
        ("```bash\nls\n</TOOL_CALL>\n```", "```bash\nls\n```"),
    ],
    ids=["call-only-box", "code-and-call", "undecodable-call", "stray-closer"],
)
async def test_final_pass_leaves_no_empty_box_or_blank_code_line(text, expected):  # #23174
    message = {"type": "response", "content": text}
    held = AsyncMock(return_value=(0, [message], text, ("step", 0.0)))
    with (
        patch.object(final_pass, "_run_held", held),
        patch("chat_workflow.graph_hooks._emit_planned_agent_complete_hook", AsyncMock()),
    ):
        out = await final_pass.run_final_pass({}, {"configurable": {}})
    assert out["all_llm_responses"] == [expected]
    assert [m["content"] for m in out["workflow_messages"]] == [expected]


def test_cleaning_a_failed_call_out_of_a_box_leaves_no_empty_box():  # #23174
    assert clean_reply_text(f"Run:\n```\n{UNDECODABLE_CALL}\n```") == "Run:"


@pytest.mark.parametrize("removed", ["</TOOL_CALL>", UNDECODABLE_CALL], ids=["stray-closer", "failed-call"])
def test_removed_markup_glued_to_a_closer_does_not_stop_a_later_unwrap(removed):  # #23174
    text = f"```bash\nls\n{removed}```\n[ANSWER]Done[/ANSWER]"
    assert clean_reply_text(text) == "```bash\nls\n```\nDone"


#: The call grammar does not match it (single-quoted name), but it has a closer.
UNMATCHED_CALL = "<TOOL_CALL name='web_search' params='{'>x</TOOL_CALL>"


@pytest.mark.parametrize("opener", ["```", "```bash", "~~~"])
@pytest.mark.parametrize("call", [CALL, UNDECODABLE_CALL], ids=["parsed", "failed"])
def test_a_call_in_a_fence_never_closed_leaves_no_opener(opener, call):  # #23174
    assert reply_prose_text(f"Run:\n{opener}\n{call}") == "Run:"
    assert visible_answer(f"{opener}\n{call}") == ""


@pytest.mark.parametrize("call", [CALL, UNDECODABLE_CALL], ids=["parsed", "failed"])
def test_prose_after_a_fence_run_on_a_call_line_is_kept(call):  # #23174
    reply = f"{call}``` All 12 tests passed."
    assert reply_prose_text(f"Done.\n{reply}").endswith("``` All 12 tests passed.")
    assert visible_answer(reply) == "``` All 12 tests passed."


@pytest.mark.parametrize(
    "shape",
    [
        "``` All tests passed. {call}",
        "``` All tests passed. {call}\n```",
        "``` All tests passed.\n{call}",
        "``` All tests passed.\n{call}\n```",
        "{call}``` All tests passed. {call}",
    ],
    ids=["same-line-unclosed", "same-line-closed", "next-line-unclosed", "next-line-closed", "calls-both-sides"],
)
@pytest.mark.parametrize("call", [CALL, UNDECODABLE_CALL], ids=["parsed", "failed"])
def test_prose_on_the_opener_of_a_call_only_fence_is_kept(shape, call):  # #23174
    reply = shape.format(call=call)
    assert reply_prose_text(reply) == "All tests passed."
    assert visible_answer(reply) == "All tests passed."


def test_text_after_a_call_only_fence_with_opener_prose_stays_outside_code():  # #23174
    reply = f"``` All tests passed.\n{CALL}\n```\nBye."
    assert reply_prose_text(reply) == "All tests passed.\n\nBye."


def test_thousands_of_unclosed_think_openers_stay_in_the_answer():  # #23296
    openers = "<think>" * 20000
    assert visible_answer(f"{openers}Done.") == f"{openers}Done."
    assert visible_answer(f"{openers}hidden</think> Done.") == "Done."


@pytest.mark.parametrize(
    "text",
    [
        f"```\n{UNMATCHED_CALL}",
        f"{CALL}```",
        "```",
        "```bash\n\n",
    ],
    ids=["unmatched-call-unclosed-fence", "call-glued-to-opener", "bare-fence", "empty-fence"],
)
def test_a_bare_or_empty_fence_is_no_answer(text):  # #23296
    assert visible_answer(text) == ""


def test_a_cut_off_call_that_took_the_closer_leaves_no_empty_box():  # #23174
    assert clean_reply_text("Run:\n```\n<TOOL_CALL name=\n```") == "Run:"
    assert reply_prose_text(f"Run:\n{CALL}```") == "Run:"


def test_an_unclosed_fence_without_a_call_is_unchanged():  # #23174
    text = "Run:\n```bash\nls -la"
    assert reply_prose_text(text) == text and clean_reply_text(text) == text


def test_a_backtick_span_line_does_not_shift_the_fence_pairing():  # #23626 review
    text = f"```a``` is inline.\n```\ncode\n```\n{CALL}\n```\nmore\n```"
    assert reply_prose_text(text) == "```a``` is inline.\n```\ncode\n```\n\n```\nmore\n```"
