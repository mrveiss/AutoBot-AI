# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tool-call argument parsing and parse-failure feedback (#4483, #21843).

``parse_tool_args`` is the single parser for the ``params='…'`` blob of a
``<TOOL_CALL>``. When a call's args cannot be parsed the tool never runs;
``tool_call_parse_error`` produces the message that is fed back to the model so
the turn continues instead of ending, and ``clean_reply_text`` guarantees that
raw tool-call markup is never persisted as the final answer.
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass
from typing import Any

import chat_workflow.limits as limits
from autobot_shared.logging_manager import get_logger
from chat_workflow.thought_markers import (
    TOOL_CALL_MARK,
    drop_bare_opener_after,
    drop_call_only_spans,
    drop_mark_lines_in_fences,
    marks_off_fence_lines,
    masked_lines,
    replace_fenced_blocks,
    scan_code_regions,
    split_reasoning_blocks,
    unwrap_invented_tags,
)
from chat_workflow.tool_call_grammar import (
    TOOL_CALL_PATTERN,
    TOOL_CALL_TRUNCATED_OPENING_RE,
    call_opening_re,
    decode_reply,
    normalize_tool_call_brackets,
    strip_unparsed_tool_tags,
)
from chat_workflow.unparsed_calls import mark_unparsed_calls, unparsed_call_spans

logger = get_logger(__name__)

_PARSE_ERROR_SNIPPET_CHARS = 200
#: Stands for markup ``clean_reply_text`` removed; not ``TOOL_CALL_MARK``, which its callers' text may already hold.
_REMOVED_MARK = "\ue001"
#: Everything ``ast.literal_eval`` can raise on model-written text; none may escape the reply path (#21843).
_LITERAL_EVAL_ERRORS = (ValueError, SyntaxError, TypeError, RecursionError, MemoryError)
# `'key': '` at the start of a dict, or `', 'key': '` between entries.
_QUOTED_KEY_START_RE = re.compile(r"(?:^\{\s*|'\s*,\s*)'(\w+)'\s*:\s*'")
_QUOTED_DICT_END_RE = re.compile(r"'\s*\}\s*$")
# A quoted key inside a recovered value: the entry after it is not a quoted string, so it cannot be split off.
_NON_STRING_ENTRY_RE = re.compile(r"'\s*,\s*'\w+'\s*:")


def _split_quoted_entries(raw: str) -> dict | None:
    """Parse ``{'k': 'v', ...}`` whose string values hold unescaped apostrophes.

    ``ast.literal_eval`` rejects ``{'expression': 'a.querySelector('x')'}``. Every
    value must be a quoted string, delimited by the ``', 'key': '`` boundaries and
    the closing ``'}``; anything else returns None so the caller still errors.
    """
    text = raw.strip()
    end = _QUOTED_DICT_END_RE.search(text)
    starts = list(_QUOTED_KEY_START_RE.finditer(text))
    if not end or not starts or starts[0].start() != 0:
        return None
    out: dict = {}
    for i, m in enumerate(starts):
        stop = starts[i + 1].start() if i + 1 < len(starts) else end.start()
        value = text[m.end() : stop]
        if _NON_STRING_ENTRY_RE.search(value):  # e.g. `'timeout': 10` swallowed into the previous value
            return None
        out[m.group(1)] = value
    return out


def parse_tool_args(raw: str) -> dict:
    """Parse tool call args: JSON, then literals, then apostrophe-tolerant dicts. (#4483, #21843)

    ``ast.literal_eval`` only accepts Python literal structures, so it is safe.
    Raises ``json.JSONDecodeError`` when nothing parses to a dict (a non-object JSON value is a failure).
    """
    try:
        parsed = json.loads(raw, strict=False)  # strict=False: raw newlines/tabs inside strings
        if isinstance(parsed, dict):
            return parsed
        # `null`, `[]`, `"x"` are valid JSON but not arguments: a caller would call `.get` on them (#21843)
        first_error = json.JSONDecodeError("tool args must be a JSON object", raw[:_PARSE_ERROR_SNIPPET_CHARS], 0)
    except json.JSONDecodeError as err:
        first_error = err
    except ValueError:  # a number past the interpreter's digit limit
        first_error = json.JSONDecodeError("number too long", raw[:_PARSE_ERROR_SNIPPET_CHARS], 0)
    except RecursionError:  # a deeply nested blob is unparseable, not a crash
        first_error = json.JSONDecodeError("nesting too deep", raw[:_PARSE_ERROR_SNIPPET_CHARS], 0)
    try:
        result = ast.literal_eval(raw)  # noqa: S307 - literals only, safe
        if isinstance(result, dict):
            logger.warning("Tool args parsed via ast.literal_eval fallback — LLM produced near-valid JSON")
            return result
    except _LITERAL_EVAL_ERRORS:  # `{[1]: 2}` is a TypeError, deep nesting a RecursionError/MemoryError
        pass
    if (recovered := _split_quoted_entries(raw)) is not None:
        logger.warning("Tool args recovered from unescaped apostrophes in single-quoted values (#21843)")
        return recovered
    raise first_error


@dataclass(frozen=True)
class ToolCallParseReport:
    """What the parser found in one reply: a TOOL_CALL tag present, how many calls parsed, how many failed. (#21843)

    ``failures`` holds one description per failed call; ``failed`` is their count.
    """

    tag_present: bool
    parsed: int
    failures: tuple[str, ...] = ()

    @property
    def failed(self) -> int:
        return len(self.failures)

    def summary(self) -> str:
        """``tag present, N parsed, M failed`` (``no tag`` when the reply has none)."""
        return f"tag present, {self.parsed} parsed, {self.failed} failed" if self.tag_present else "no tag"


def tool_call_parse_report(text: str) -> ToolCallParseReport:
    """Parse *text*'s TOOL_CALL tags and report ``tag present, N parsed, M failed`` to the caller. (#21843)

    Covers a well-formed tag whose args are invalid, and an opening tag that never matched the full grammar.
    A tag that parses cleanly counts as parsed. A bare ``<TOOL_CALL>`` (no attributes, body or closer) is prose
    about the tag, not a call, and is no failure (#23295).
    """
    if not text or not (call_opening_re(text).search(text) or TOOL_CALL_TRUNCATED_OPENING_RE.search(text)):
        return ToolCallParseReport(False, 0)
    matches = list(TOOL_CALL_PATTERN.finditer(text))
    failures = _param_failures(matches)
    parsed = len(matches) - len(failures)
    outside = _outside_calls(text, matches)
    if call_opening_re(outside).search(outside):  # an opening beside complete calls never closed
        failures.append("a TOOL_CALL tag was not closed or is malformed, so no tool ran")
    elif TOOL_CALL_TRUNCATED_OPENING_RE.search(outside):  # generation stopped before the tag's `>`
        failures.append("a TOOL_CALL tag was cut off before its closing '>', so no tool ran")
    return ToolCallParseReport(True, parsed, tuple(failures))


def tool_call_parse_error(text: str) -> str | None:
    """Describe why *text*'s TOOL_CALL did not parse, or None if it has no failed call. (#21843)"""
    return "; ".join(tool_call_parse_report(text).failures) or None


def _outside_calls(text: str, matches: list[re.Match]) -> str:
    """*text* with every complete call removed: a tag quoted inside a call's params is not an opening."""
    pieces, pos = [], 0
    for match in matches:
        pieces.append(text[pos : match.start()])
        pos = match.end()
    pieces.append(text[pos:])
    return " ".join(pieces)


def _param_failures(matches: list[re.Match]) -> list[str]:
    """One message per complete call whose params do not parse."""
    failures = []
    for match in matches:
        try:
            parse_tool_args(match.group(3))
        except json.JSONDecodeError as err:
            snippet = match.group(3)[:_PARSE_ERROR_SNIPPET_CHARS]
            failures.append(f"tool '{match.group(1)}': params are not valid JSON ({err.msg}): {snippet}")
    return failures


def is_deferred_plan(text: str, iteration: int) -> bool:
    """True for a first-iteration ``[PLANNING]`` + TOOL_CALL reply, whose call ``tool_handler`` defers (#716)."""
    lowered = normalize_tool_call_brackets(decode_reply(text or "")).lower()  # a failover reply may be `[TOOL_CALL`
    return iteration == 1 and "[planning]" in lowered and "<tool_call" in lowered


def parse_failure_step(text: str, iteration: int) -> dict | None:
    """Execution-history entry telling the model its TOOL_CALL did not parse, or None. (#21843)

    The first iteration of a plan-first reply (``[PLANNING]`` + TOOL_CALL) is
    deferred on purpose and is not a failure.
    """
    if iteration == 1 and "[planning]" in (text or "").lower():
        return None
    report = tool_call_parse_report(text)
    if not report.failures:
        return None
    error = "; ".join(report.failures)
    advice = "Re-emit the call with params as strict JSON using double quotes; escape any quote inside a value."
    return {
        "tool": "tool_call_parse",
        "status": "error",
        "error": f"Your TOOL_CALL was not executed ({report.summary()}): {error}. {advice}",
        "parsed": report.parsed,
        "failed": report.failed,
    }


def record_parse_failure(ctx: Any, text: str, iteration: int, max_iterations: int) -> bool:
    """Append the parse-error step to ``ctx.execution_history``; True when the turn should continue. (#21843)

    Bounded by *max_iterations* and by ``limits.INVALID_CALL_LIMIT`` (the same bound the graph path uses):
    past either, the turn ends and the reply is still cleaned.
    """
    spent = iteration >= max_iterations or ctx.parse_failures >= limits.INVALID_CALL_LIMIT
    step = None if spent else parse_failure_step(text, iteration)
    if step is None:
        return False
    ctx.parse_failures += 1
    logger.warning(
        "[Issue #21843] Iteration %d: TOOL_CALL did not parse (%d parsed, %d failed) - feeding error back",
        iteration,
        step["parsed"],
        step["failed"],
    )
    ctx.execution_history.append(step)
    return True


def clean_reply_text(text: str) -> str:
    """User-visible reply text with no raw tool-call markup, parsed or not. (#21843)

    ``strip_unparsed_tool_tags`` trusts any full-grammar match as "already parsed";
    a match whose args fail ``parse_tool_args`` never ran, so it is removed here. A removal leaves no empty code
    box and no blank line in one (#23174).
    """

    def _drop_if_failed(match: re.Match) -> str:
        try:
            parse_tool_args(match.group(3))
        except json.JSONDecodeError:
            return _REMOVED_MARK
        return match.group(0)

    normalized = normalize_tool_call_brackets(text or "")  # `[TOOL_CALL ...]` must meet the same parse check
    kept = TOOL_CALL_PATTERN.sub(_drop_if_failed, normalized)
    # A mark glued to a fence closer would keep the fence open while unwrapping, so it leaves the line first.
    marked = marks_off_fence_lines(_drop_unmatched_fragments(kept), _REMOVED_MARK)
    cleaned = _unwrap_outside_calls(strip_unparsed_tool_tags(marked))
    return drop_marks(cleaned, _REMOVED_MARK)


def drop_marks(text: str, mark: str) -> str:
    """*text* without its *mark*s, and without the empty code box or blank code line one would leave (#23174)."""
    if mark not in text:
        return text.strip()
    collapsed = _drop_call_only_fences(marks_off_fence_lines(text, mark), mark)
    unboxed = drop_call_only_spans(drop_mark_lines_in_fences(collapsed, mark), mark)
    return unboxed.replace(mark, "").strip()


def _unwrap_outside_calls(text: str) -> str:
    """``unwrap_invented_tags`` on the prose only; a kept call's params (a regex like ``[AB]``) stay (#22249)."""
    out, pos = [], 0
    for match in TOOL_CALL_PATTERN.finditer(text):
        out.append(unwrap_invented_tags(text[pos : match.start()]))
        out.append(match.group(0))
        pos = match.end()
    out.append(unwrap_invented_tags(text[pos:]))
    return "".join(out)


def _drop_unmatched_fragments(text: str) -> str:
    """*text* without the unparsed calls and tag fragments outside every complete call (kept calls untouched)."""
    out, pos, fence = [], 0, None
    for match in TOOL_CALL_PATTERN.finditer(text):
        out.append(mark_unparsed_calls(text[pos : match.start()], _REMOVED_MARK, fence))
        out.append(match.group(0))
        fence = scan_code_regions(text[pos : match.end()], fence)[1]  # a kept call may sit inside a fence
        pos = match.end()
    tail = mark_unparsed_calls(text[pos:], _REMOVED_MARK, fence)
    out.append(TOOL_CALL_TRUNCATED_OPENING_RE.sub(_REMOVED_MARK, tail))  # a tag cut off before `>` (#21843)
    return "".join(out)


_THINK_TAG_RE = re.compile(r"<(/?)think>", re.IGNORECASE)


def _drop_think_blocks(text: str) -> str:
    """*text* without each ``<think>...</think>`` block, in one pass over its tags.

    A block runs from an opener to the first closer after it; an opener never closed stays in the text. An opener in
    a code region is an example, not a block. Code is read afresh after each removed block, so a fence left open
    inside one does not hide the next.
    """
    out, pos, start = [], 0, None
    lines, line = masked_lines(text), (0, 0, "")
    for tag in _THINK_TAG_RE.finditer(text):
        if not tag.group(1):
            if start is None:
                while line[1] <= tag.start():
                    line = next(lines)
                if line[2][tag.start() - line[0]] == "<":
                    start = tag.start()
        elif start is not None:
            out.append(text[pos:start])
            pos, start = tag.end(), None
            lines, line = masked_lines(text, pos), (pos, pos, "")
    out.append(text[pos:])
    return "".join(out)


def mark_tool_calls(text: str, mark: str) -> str:
    """*text* with every complete tool call replaced by *mark* (#21880), and a fence left holding only calls dropped.

    A sibling of ``clean_reply_text``, which keeps parsed calls and which other callers rely on. Only the stored
    reply (``reply_persistence``) uses this: a stored reply never carries a call, the call is a step, not prose.
    The parser runs on the unmasked text, so a call inside a code fence or span is executed like any other; it is
    removed the same way, and the then-empty fence with it (#23174).
    """
    normalized = normalize_tool_call_brackets(text or "")
    marked = marks_off_fence_lines(TOOL_CALL_PATTERN.sub(mark, normalized), mark)
    return _drop_call_only_fences(marked, mark)


def _drop_call_only_fences(text: str, mark: str) -> str:
    """*text* with each fence whose body is only *mark*s and blanks replaced by one *mark* (#23174).

    Closed or never closed: a call removed from an unclosed fence takes the opener with it, leaving no empty box.
    """
    if mark not in text:
        return text

    def _collapse(body: str) -> str | None:
        return mark if mark in body and not body.replace(mark, "").strip() else None

    return drop_bare_opener_after(replace_fenced_blocks(text, _collapse), mark)


def visible_answer(text: str) -> str:
    """The part of a no-tool-call reply a user can read: no markup, no reasoning block, no call (#23296)."""
    unthought = _drop_think_blocks(mark_tool_calls(text, TOOL_CALL_MARK))
    marked = marks_off_fence_lines(unthought, TOOL_CALL_MARK)  # a removed block can leave a mark beside a fence
    # Closed reasoning goes first, so a tag it only mentions cannot cut off the answer written after it.
    prose = split_reasoning_blocks(marked)[1]
    spoken = clean_reply_text(_mark_failed_calls(prose))
    # A block left open with no call after it stays: the answer may follow it, and storage keeps the text (#23296).
    rest = split_reasoning_blocks(_drop_empty_fences(spoken))[1]
    return drop_call_only_spans(rest, TOOL_CALL_MARK).replace(TOOL_CALL_MARK, "").strip()


def _mark_failed_calls(text: str) -> str:
    """*text*, its complete calls already marked, with each call that did not parse marked too (#23296).

    Such a call runs through its closer, or else to the next call or the end of *text* (``unparsed_call_spans``).
    None of it is an answer, and the mark ends a reasoning block left open before it.
    """
    out, pos = [], 0
    for start, end, closed in unparsed_call_spans(text):
        head = text[pos:start]
        if not closed:
            head = _close_open_fence("".join(out), head)
        out += [head, TOOL_CALL_MARK]
        pos = end
    return marks_off_fence_lines("".join([*out, text[pos:]]), TOOL_CALL_MARK)


def _close_open_fence(before: str, head: str) -> str:
    """*head*, with a fence still open at its end (counted from *before*) closed: the cut took the closer (#23296).

    Left open, the fence would mask the ``TOOL_CALL_MARK`` that follows, and reasoning would not end there. The
    count reads the marks off their fence lines, as the result will have them.
    """
    fence = scan_code_regions(marks_off_fence_lines(before + head, TOOL_CALL_MARK))[1]
    return head if fence is None else f"{head}\n{fence}\n"


def lacks_answer(text: str, iteration: int) -> bool:
    """True when the turn's last reply holds no answer: an unparsed TOOL_CALL (#21843), only reasoning or nothing
    (#23296).

    Cleaning removes the call and the reasoning, so without a fallback the turn would end with no reply a user can
    read. The manager and graph (``graph_parse_feedback``) paths both decide by this rule and substitute the same
    ``NO_ANSWER_FALLBACK``. A deferred plan-first reply is exempt (#716).
    """
    return not is_deferred_plan(text, iteration) and not visible_answer(text)


def _drop_empty_fences(text: str) -> str:
    """*text* without its empty code boxes, closed or not; a fence holding only call marks becomes one mark, which
    still ends reasoning left open before it."""

    def _drop(body: str) -> str | None:
        if body.replace(TOOL_CALL_MARK, "").strip():
            return None
        return TOOL_CALL_MARK if TOOL_CALL_MARK in body else ""

    return replace_fenced_blocks(text, _drop)
