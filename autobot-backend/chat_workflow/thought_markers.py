# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where a streamed answer changes between response, thought and planning.

The model marks its reasoning with `[THOUGHT]...[/THOUGHT]` and
`[PLANNING]...[/PLANNING]`, and the streaming path splits an answer into
separate messages at those boundaries, typing each segment so the UI can badge
reasoning differently from the answer.

THE DEFECT THIS MODULE EXISTS TO FIX (#17513). The markers were matched with a
plain regex over the whole accumulated text, so a marker the model merely
QUOTED was indistinguishable from one it emitted. A reply containing::

    - Thinking tags (`[THOUGHT]`, `[PLANNING]`) requirements

was cut into three segments at those two quoted markers. The user saw one answer
arrive as two messages -- the first ending mid-clause at ``- Thinking tags (``,
the second badged **Thought** and opening with the orphaned ``` `, ` ``` that had
sat between the markers, followed by a broken ``` `) requirements ```. The reply
was not escaped or corrupted in storage; the persisted text is intact. It was
*parsed* wrongly on the way to the screen.

It is self-triggering on its own subject: any answer that documents the markers,
shows them in a code block, or reads the system prompt back to the user breaks
the same way. That is how it was found.

WHY MASKING AND NOT A SMARTER REGEX. A regex that tries to exclude backticked
spans in one pass has to reason about nesting and about the unterminated span
that streaming always produces mid-emission. Blanking code regions to
equal-length runs of spaces keeps the two concerns apart: one function decides
what is code, the scanners stay trivial, and because the mask preserves length
every position found in the masked copy still indexes the original -- which
matters, because the segment boundary is used to slice the real text.

THE STREAMING CASE. Detection runs on text that is still arriving, so when the
model has emitted ``` `[THOUGHT] ``` the opening backtick is present and the
closing one is not. Detection masks with ``streaming=True``: a backtick run with
no partner on the unterminated last line masks to the end of the text, so a
quoted marker is not seen one chunk before its span closes (the late-badge
trade-off: a real marker after a stray backtick on the same line is seen once
the line ends, where the opposite error severs the reply into three messages).
An unclosed FENCE masks to the end of the text in either mode. CLEANING
(``unwrap_invented_tags``, tool-call masking) is exact instead (#23257): an
unpartnered backtick is literal, and the mask depends only on text up to the
position in question, never on what comes later, which is the property the
delta stream relies on.
"""

from __future__ import annotations

import re
from typing import Callable, Dict, FrozenSet, Iterator, List, Optional, Tuple

#: Segment types whose content is reasoning rather than answer.
BLOCK_CONTENT_TYPES: FrozenSet[str] = frozenset({"thought", "planning"})

THOUGHT_TAG_PATTERN = re.compile(r"\[THOUGHT\]", re.IGNORECASE)
#: A reasoning block ends at its own closer or at ``</think>``: models open with one marker family and close with
#: the other (#23173).
REASONING_ALT_CLOSE = r"</think>"
THOUGHT_END_PATTERN = re.compile(rf"\[/THOUGHT\]|{REASONING_ALT_CLOSE}", re.IGNORECASE)
PLANNING_TAG_PATTERN = re.compile(r"\[PLANNING\]", re.IGNORECASE)
PLANNING_END_PATTERN = re.compile(rf"\[/PLANNING\]|{REASONING_ALT_CLOSE}", re.IGNORECASE)

#: The bracket-marker families this backend can EMIT, named once so the set is a
#: fact rather than four scattered literals (#18065).
#:
#: It exists because the frontend has to strip every one of them and had no way
#: to know what they are: it carries its own hardcoded list
#: (`autobot-frontend/src/utils/llmProtocolTags.ts`), and a family added here
#: would have reached a reader as raw text until somebody noticed. The contract
#: is a SUBSET one, checked by `repo_tests/protocol_tag_parity_18065_test.py`:
#: every family here must appear there. The reverse is deliberately allowed --
#: the frontend also strips `DEBUG` and `SOURCES`, which nothing in this backend
#: declares or produces, and stripping a marker that never arrives is harmless
#: whereas rendering one that does is the defect.
BRACKET_MARKER_FAMILIES: FrozenSet[str] = frozenset({"THOUGHT", "PLANNING"})

#: One line with its newline (the last line may have none).
_LINE_RE = re.compile(r"[^\n]*\n|[^\n]+")

#: A fence opener line: optional indent, then three or more backticks or tildes (CommonMark), then an info string.
_FENCE_OPEN_RE = re.compile(r"[ \t]*(`{3,}|~{3,})([^\n]*)")

_BACKTICK_RUN_RE = re.compile(r"`+")

#: What may follow a bare opener's fence run: nothing, or one language word. Prose holds a space or ends in a stop.
_BARE_INFO_RE = re.compile(r"[ \t\r]*(?:[\w+#-]+(?:\.[\w+#-]+)*)?[ \t\r]*")


def _blank(line: str) -> str:
    """Spaces of the same width, so positions survive masking."""
    return " " * len(line)


def _fence_opener(line: str) -> Optional[str]:
    """The fence run (three or more backticks or tildes) a line opens, or None.

    A backtick fence's info string cannot hold a backtick: ``` ```a``` ``` is an inline span.
    """
    opened = _FENCE_OPEN_RE.match(line)
    if not opened or (opened.group(1)[0] == "`" and "`" in opened.group(2)):
        return None
    return opened.group(1)


def _is_bare_opener(line: str) -> bool:
    """True for a fence opener with no prose after its run: ``` ``` All tests passed. ``` is text to keep."""
    return bool(_fence_opener(line)) and bool(_BARE_INFO_RE.fullmatch(_FENCE_OPEN_RE.match(line).group(2)))


def _closes_fence(line: str, fence: str) -> bool:
    """True for a line of only the fence's character, at least as long as the opener, with only blanks around it."""
    body = line.strip(" \t\r\n")
    return len(body) >= len(fence) and not body.strip(fence[0])


def backtick_runs(line: str) -> List[Tuple[int, int]]:
    """``(start, end)`` of each backtick run in *line*."""
    return [(m.start(), m.end()) for m in _BACKTICK_RUN_RE.finditer(line)]


def pair_backtick_runs(runs: List[Tuple[int, int]]) -> List[Tuple[int, Optional[int]]]:
    """``(opener index, partner index or None)`` in order: a run closes at the next run of exactly its width.

    The runs between an opener and its partner are inside the span and take no part. A run with no partner is
    literal (``None``) and the scan moves to the next run.
    """
    pairs, i = [], 0
    while i < len(runs):
        width = runs[i][1] - runs[i][0]
        partner = next((k for k in range(i + 1, len(runs)) if runs[k][1] - runs[k][0] == width), None)
        pairs.append((i, partner))
        i = i + 1 if partner is None else partner + 1
    return pairs


def _mask_inline(line: str, streaming_tail: bool = False) -> str:
    """*line* with its inline code spans blanked. A span never crosses the line; an unpartnered run masks nothing.

    With *streaming_tail* (the unterminated last line of text still arriving) an unpartnered run may yet be
    closed, so it masks from itself to the end of the line.
    """
    runs = backtick_runs(line)
    chars = list(line)
    for opener, partner in pair_backtick_runs(runs):
        start = runs[opener][0]
        if partner is not None:
            chars[start : runs[partner][1]] = " " * (runs[partner][1] - start)
        elif streaming_tail:
            chars[start:] = " " * (len(line) - start)
            break
    return "".join(chars)


def scan_code_regions(text: str, fence: Optional[str] = None, streaming: bool = False) -> Tuple[str, Optional[str]]:
    """``(masked, open fence)``: *text* with code regions blanked, and the fence run still open at its end.

    *fence* is a fence already open where *text* starts. *streaming* is for detection on text still arriving: a
    backtick run with no partner on the unterminated last line may yet be closed, so it masks to the end of the text
    (a fence opener line already does: its info string can still gain a backtick).
    The rules are CommonMark's, less its multi-line spans:

    * a fence opens on a line that starts (after blanks) with 3+ backticks or tildes and closes on a line of only
      that character, at least as long; an unclosed fence masks from its opener to the end of the text;
    * elsewhere a backtick run closes at the next run of exactly its length on the same line; a run with no
      partner is a literal backtick and masks nothing.

    A closed region is masked the same however much text follows it. Only a construct unfinished at the end of the
    text can change when more arrives: a fence opener line (its info string may still gain a backtick), a partial
    closer line, a backtick run that can still grow or still lacks its partner on the line.
    """
    out: List[str] = []
    for match in _LINE_RE.finditer(text):
        line = match.group()
        if fence is not None:
            out.append(_blank(line))
            fence = None if _closes_fence(line, fence) else fence
        elif opener := _fence_opener(line):
            out.append(_blank(line))
            fence = opener
        else:
            out.append(_mask_inline(line, streaming and not line.endswith("\n")))
    return "".join(out), fence


def mask_code_regions(text: str, streaming: bool = False) -> str:
    """*text* with markdown code regions blanked, same length (see ``scan_code_regions`` for the rules)."""
    return scan_code_regions(text, streaming=streaming)[0]


def masked_lines(text: str, pos: int = 0) -> Iterator[Tuple[int, int, str]]:
    """``(start, end, masked)`` of each line of *text* from *pos*, read as if no fence is open there."""
    fence: Optional[str] = None
    for match in _LINE_RE.finditer(text, pos):
        masked, fence = scan_code_regions(match.group(), fence)
        yield match.start(), match.end(), masked


def fence_boundaries(text: str, fence: Optional[str] = None) -> List[int]:
    """Each position where *text* goes into or out of a fenced block, in order; inside one after an odd count.

    *fence* is a fence already open where *text* starts.
    """
    bounds = [] if fence is None else [0]
    for match in _LINE_RE.finditer(text):
        after = scan_code_regions(match.group(), fence)[1]
        if (fence is None) != (after is None):
            bounds.append(match.start() if fence is None else match.end())
        fence = after
    return bounds


def marks_off_fence_lines(text: str, mark: str) -> str:
    """*text* with each call *mark* that shares a fence line moved off that line (#23296, #23174).

    A closer with a mark on its line no longer closes its fence, and a mark in an opener's info string goes with the
    opener when an empty box is dropped. A fence line is one that ``scan_code_regions`` would take as an opener or a
    closer, in the state it is read in, without its marks. Every other line, an inline span or prose, stays as written.
    """
    out: List[str] = []
    fence: Optional[str] = None
    for match in _LINE_RE.finditer(text):
        line = match.group()
        if mark in line:
            line = _split_fence_line(line, mark, fence)
        fence = scan_code_regions(line, fence)[1]
        out.append(line)
    return "".join(out)


def _split_fence_line(line: str, mark: str, fence: Optional[str]) -> str:
    """*line* with its marks on their own lines around the fence run, or as written when it is no fence line.

    A mark reads as a blank, never as nothing: ``` ```<mark>``` ``` must not join into a six-backtick fence.
    """
    body = line.rstrip("\r\n")
    blanked = body.replace(mark, " ")
    if not (_closes_fence(blanked, fence) if fence else _fence_opener(blanked)):
        return line
    start = len(body) - len(body.lstrip(" \t" + mark))
    run_line = body[:start].replace(mark, "") + blanked[start:].rstrip()
    parts = [mark * body[:start].count(mark), run_line, mark * body[start:].count(mark)]
    return "\n".join(part for part in parts if part) + line[len(body) :]


def drop_mark_lines_in_fences(text: str, mark: str) -> str:
    """*text* without the lines inside a fence that hold only call *mark*s (#23296).

    Removing just the mark from such a line would leave a blank line in the code box.
    """
    out: List[str] = []
    fence: Optional[str] = None
    for match in _LINE_RE.finditer(text):
        line = match.group()
        if not (fence and mark in line and not line.replace(mark, "").strip()):
            out.append(line)
        fence = scan_code_regions(line, fence)[1]
    return "".join(out)


def drop_call_only_spans(text: str, mark: str) -> str:
    """*text* with each inline code span holding only call *mark*s replaced by one *mark* (#23296)."""
    out: List[str] = []
    fence: Optional[str] = None
    for match in _LINE_RE.finditer(text):
        line = match.group()
        after = scan_code_regions(line, fence)[1]
        if fence is None and after is None and mark in line:
            line = _collapse_call_spans(line, mark)
        out.append(line)
        fence = after
    return "".join(out)


def _collapse_call_spans(line: str, mark: str) -> str:
    """One prose *line* with its mark-only spans collapsed, last first so the earlier positions hold."""
    runs = backtick_runs(line)
    for opener, partner in reversed(pair_backtick_runs(runs)):
        if partner is None:
            continue
        body = line[runs[opener][1] : runs[partner][0]]
        if mark in body and not body.replace(mark, "").strip():
            line = line[: runs[opener][0]] + mark + line[runs[partner][1] :]
    return line


def replace_fenced_blocks(text: str, replacement: Callable[[str], Optional[str]]) -> str:
    """*text* with each fenced block that *replacement* answers for swapped for its answer; ``None`` keeps it (#23174).

    Fences are paired line by line by ``scan_code_regions``' rules, so one block's closer is never read as the next
    block's opener. A fence the text never closes is a block too, running to the end. *replacement* gets the body.
    An unclosed fence with a blank body and prose on its opener line is kept as written: the prose is not an empty box.
    A block that is swapped keeps the prose on its opener line, as plain text ahead of the answer (``_swapped_block``).
    """
    out: List[str] = []
    block: List[str] = []
    fence: Optional[str] = None
    for match in _LINE_RE.finditer(text):
        line = match.group()
        if fence is None:
            fence = _fence_opener(line)
            (block if fence else out).append(line)
            continue
        block.append(line)
        if _closes_fence(line, fence):
            out.append(_swapped_block(block, block[1:-1], replacement))
            block, fence = [], None
    if block:
        prose = not "".join(block[1:]).strip() and not _is_bare_opener(block[0])
        out.append("".join(block) if prose else _swapped_block(block, block[1:], replacement))
    return "".join(out)


def _swapped_block(block: List[str], body: List[str], replacement: Callable[[str], Optional[str]]) -> str:
    """The lines of *block* as written, or what *replacement* gives for its *body*, ending as the block ended.

    Prose on the opener line is never part of the box: it stays, without the fence run, which left unclosed would
    turn the text after it into code (#23174).
    """
    new = replacement("".join(body))
    if new is None:
        return "".join(block)
    if not _is_bare_opener(block[0]):
        prose = _FENCE_OPEN_RE.match(block[0]).group(2).strip()
        new = f"{prose}\n{new}" if new else prose
    return new + ("\n" if block[-1].endswith("\n") else "")


def drop_bare_opener_after(text: str, mark: str) -> str:
    """*text* without a last line that is a bare fence opener right after a call *mark* (#23174).

    That is what ``<call>```` leaves: moving the call off the line made it an opener with nothing after it.
    """
    head, _, last = text.rstrip().rpartition("\n")
    bare = head.endswith(mark) and _is_bare_opener(last) and scan_code_regions(head)[1] is None
    return head if bare else text


def find_last_tag_positions(content: str) -> Dict[str, int]:
    """Last position of each marker, ignoring markers inside code regions.

    Positions index *content*, not the masked copy -- the mask is
    length-preserving for exactly this reason.
    """
    positions = {
        "thought_start": -1,
        "thought_end": -1,
        "planning_start": -1,
        "planning_end": -1,
    }
    scannable = mask_code_regions(content, streaming=True)

    for key, pattern in (
        ("thought_start", THOUGHT_TAG_PATTERN),
        ("thought_end", THOUGHT_END_PATTERN),
        ("planning_start", PLANNING_TAG_PATTERN),
        ("planning_end", PLANNING_END_PATTERN),
    ):
        for match in pattern.finditer(scannable):
            positions[key] = match.start()

    return positions


def may_change_segment(text: str, chunk: str) -> bool:
    """True when *chunk*, the end of *text*, may have completed a marker: a bracket, or ``</think>`` (#1313, #23173).

    The window reaches back one character short of the closer, so a tag split across chunks is seen when it ends.
    """
    if "[" in chunk or "]" in chunk:
        return True
    return REASONING_ALT_CLOSE in text[1 - len(chunk) - len(REASONING_ALT_CLOSE) :].lower()


def detect_content_type(content: str, current_type: str = "response") -> str:
    """The segment type *content* currently reads as (Issue #351, #17513)."""
    positions = find_last_tag_positions(content)
    thought_start = positions["thought_start"]
    thought_end = positions["thought_end"]
    planning_start = positions["planning_start"]
    planning_end = positions["planning_end"]

    if thought_start >= 0:
        if thought_end > thought_start:
            # Block is closed - check for planning after
            if planning_start > thought_end and planning_end < planning_start:
                return "planning"
            return "response"
        return "thought"

    if planning_start >= 0:
        if planning_end > planning_start:
            return "response"
        return "planning"

    # No tags - maintain current type if in block
    if current_type in BLOCK_CONTENT_TYPES:
        return current_type

    return "response"


def find_new_segment_start(llm_response: str, new_type: str, previous_type: str = "response") -> str:
    """Content after the marker that opens *new_type* (Issue #680, #17513).

    For an opening type the boundary is after ``[TYPE]``; for a return to
    ``response`` it is after the previous type's ``[/TYPE]``. The search runs on
    the masked copy so a quoted marker cannot become the boundary, and the slice
    is taken from the original text.
    """
    opening_tag_map = {
        "thought": THOUGHT_TAG_PATTERN,
        "planning": PLANNING_TAG_PATTERN,
    }
    closing_tag_map = {
        "thought": THOUGHT_END_PATTERN,
        "planning": PLANNING_END_PATTERN,
    }

    if new_type in opening_tag_map:
        pattern = opening_tag_map[new_type]
    elif new_type == "response" and previous_type in closing_tag_map:
        pattern = closing_tag_map[previous_type]
    else:
        return ""

    match = None
    for candidate in pattern.finditer(mask_code_regions(llm_response, streaming=True)):
        match = candidate

    return llm_response[match.end() :] if match else ""


#: Stands for one complete tool call in text given to ``split_reasoning_blocks``; an unclosed block ends there (#21880).
TOOL_CALL_MARK = "\ue000"

_REASONING_BLOCK_RE = re.compile(
    rf"\[(THOUGHT|PLANNING)\](.*?)(?:\[/\1\]|{REASONING_ALT_CLOSE}|(?=\[(?:THOUGHT|PLANNING)\]|{TOOL_CALL_MARK}))",
    re.IGNORECASE | re.DOTALL,
)


def split_reasoning_blocks(text: str) -> tuple[list[tuple[str, str]], str]:
    """(``(type, body)`` of each thought/planning block, the text without them) (#21904).

    The live view types a block as ``thought`` / ``planning`` and badges it; the stored reply kept the markers'
    text inline, and a reload strips only the markers, so the reasoning showed as part of the answer. Markers in
    code regions are not blocks (#17513). A block ends at its closing marker, at the next opener, or at a
    ``TOOL_CALL_MARK`` (#21880: a thought left open before its tool call). An unclosed block with none stays in
    the text: live it runs to the end, but storing it that way would swallow the answer. The text is a finished
    reply, so the exact mask applies: an unterminated last line is complete, not still arriving (#23257).
    """
    masked = mask_code_regions(text)
    blocks: list[tuple[str, str]] = []
    rest: list[str] = []
    pos = 0
    for match in _REASONING_BLOCK_RE.finditer(masked):
        rest.append(text[pos : match.start()])
        body = text[match.start(2) : match.end(2)].strip()
        if body:
            blocks.append((match.group(1).lower(), body))
        pos = match.end()
    rest.append(text[pos:])
    return blocks, "".join(rest).strip()


#: Wrapper tags the model invents (``[TAG]x[/TAG]``, #22249): a PAIRED upper-case word, ``[X]...[/X]``.
#: An unpaired ``[ERROR]`` / ``[OK]`` / ``[API]`` is prose or a log line, and a bracket followed by ``(`` or ``:``
#: is a link or a reference (``[README](url)``); none of those is touched.
#: The families the system handles itself keep their own handling and are never unwrapped.
_HANDLED_TAG_NAMES: FrozenSet[str] = frozenset(BRACKET_MARKER_FAMILIES | {"TOOL_CALL", "DEBUG", "SOURCES"})
_INVENTED_PAIR_RE = re.compile(r"\[([A-Z][A-Z0-9_]{1,31})\](?![(:])(.*?)\[/\1\](?![(:])", re.DOTALL)


def unwrap_invented_tags(text: str) -> str:
    """*text* with each paired ``[TAG]x[/TAG]`` replaced by its content ``x`` (#22249).

    The one cleaner for streamed and stored text. Unpaired tags, links and references are kept, and so are
    markers in code regions (examples, #17513).
    """
    if not text or "[" not in text:
        return text
    out, pos = [], 0
    for match in _INVENTED_PAIR_RE.finditer(mask_code_regions(text)):
        if match.group(1) in _HANDLED_TAG_NAMES:
            continue
        out.append(text[pos : match.start()])
        out.append(unwrap_invented_tags(text[match.start(2) : match.end(2)]))
        pos = match.end()
    out.append(text[pos:])
    return "".join(out)
