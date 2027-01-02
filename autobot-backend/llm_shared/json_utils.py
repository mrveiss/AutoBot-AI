# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
llm_shared.json_utils — Shared JSON parsing helpers for LLM responses.

Issue #11520: Extracted from judges/__init__.py `_extract_json_object` so
every LLM call site in the codebase shares a single fence-tolerant parser.
judges/__init__.py now imports from here instead of defining its own copy.
"""

import json
import logging
import re
from typing import Any, Iterator

logger = logging.getLogger(__name__)

#: Short JSON escapes for the most common raw control characters (#11587).
_CONTROL_ESCAPES = {"\n": "\\n", "\t": "\\t", "\r": "\\r"}

#: A code fence tagged ``json``; an unclosed one runs to the end of the reply.
_JSON_FENCE_RE = re.compile(r"```[ \t]*json\b(.*?)(?:```|\Z)", re.DOTALL | re.IGNORECASE)

#: Trailing comma immediately before a closing brace/bracket (#11688).
_TRAILING_COMMA_RE = re.compile(r",\s*(?=[}\]])")

#: Bare (unquoted) object key following '{' or ',' (#11688).
_BARE_KEY_RE = re.compile(r"([{,]\s*)([A-Za-z_]\w*)(\s*:)")

#: An escaped character outside strings, a double-quoted string, or a single-quoted one (group 1).
_STRING_RE = re.compile(r"""\\.|"(?:[^"\\]|\\.)*"|'((?:[^'\\]|\\.)*)'""", re.DOTALL)

#: What a single-quoted string's text needs changed to stand between double quotes.
_REQUOTE_RE = re.compile(r'\\.|"', re.DOTALL)

#: The start of a reply that is itself JSON; prose in brackets (``[Note: ...]``) is not.
_STARTS_AS_JSON_RE = re.compile(r"""\s*(?:\{|\[\s*(?:["'{\[\d-]|(?:null|true|false)\s*[,\]]))""")

#: A string where JSON may hold one (after a bracket, comma or colon; group 2 is its closing quote, if it has one),
#: or a bracket outside such a string.
_VALUE_TOKEN_RE = re.compile(r"""[{\[,:]\s*(["'])(?:(?!\1)[^\\]|\\.)*(\1|\\?\Z)|[{\[}\]]""", re.DOTALL)

#: What a token's first character does to the nesting depth.
_DEPTH_CHANGE = {"{": 1, "[": 1, "}": -1, "]": -1}


def _escape_controls_in_strings(text: str) -> str:
    """Escape raw C0 control chars inside JSON string literals (#11587).

    Single-pass state machine tracking in-string and backslash-escape state.
    Inside double-quoted string literals, raw control characters (< 0x20) are
    replaced with their JSON escape sequences; structural whitespace outside
    strings is left untouched. Already-escaped sequences are never
    double-escaped because the escape state consumes the following character.
    ``\\'``, which JSON does not allow, becomes ``'`` (#17274).
    """
    out = []
    in_string = False
    escaped = False
    for ch in text:
        if in_string and not escaped and ch < "\x20":
            out.append(_CONTROL_ESCAPES.get(ch, f"\\u{ord(ch):04x}"))
            continue
        if escaped and ch == "'":
            out.pop()
        out.append(ch)
        if escaped:
            escaped = False
        elif in_string and ch == "\\":
            escaped = True
        elif ch == '"':
            in_string = not in_string
    return "".join(out)


def repair_json_syntax(text: str) -> str:
    """Repair common LLM JSON syntax errors (#11688).

    Promoted from agents/json_formatter_agent.py so every extract_json_object()
    caller (structured_ops, judges, the formatter agent) shares one repair
    cascade: strips trailing commas before a closing brace/bracket and
    double-quotes bare object keys. Purely textual — the caller still gates the
    result through json.loads(), so a repair that is wrong for a given input
    fails the parse exactly as the unrepaired text would have.
    """
    repaired = _TRAILING_COMMA_RE.sub("", text)
    return _BARE_KEY_RE.sub(r'\1"\2"\3', repaired)


def _single_to_double_quotes(text: str) -> str:
    """Rewrite single-quoted strings as JSON strings; double-quoted ones, apostrophes included, stay (#17274)."""

    def fix(match: re.Match[str]) -> str:
        return {"\\'": "'", '"': '\\"'}.get(match.group(0), match.group(0))

    def requote(match: re.Match[str]) -> str:
        inner = match.group(1)
        return match.group(0) if inner is None else f'"{_REQUOTE_RE.sub(fix, inner)}"'

    return _STRING_RE.sub(requote, text)


def _repaired(text: str) -> Iterator[str]:
    """Yield the text, then one repair after the other, safest first; each is made only when asked for.

    The bare-key regex can touch colon-bearing string values, so it runs only
    when the trailing-comma fix alone was not enough. Single-quoted strings
    (python-repr text) are rewritten after that, and plain quotes swapped last;
    either text is tried as it is before its commas and keys are repaired.
    """
    yield text
    yield (escaped := _escape_controls_in_strings(text))
    yield (without_commas := _TRAILING_COMMA_RE.sub("", escaped))
    yield _BARE_KEY_RE.sub(r'\1"\2"\3', without_commas)
    yield (converted := _escape_controls_in_strings(_single_to_double_quotes(text)))
    yield repair_json_syntax(converted)
    yield (swapped := escaped.replace("'", '"'))
    yield repair_json_syntax(swapped)


def _parse_with_repairs(text: str) -> Any:
    """Parse one candidate; a repair is made only after the attempt before it has failed."""
    for attempt in _repaired(text):
        try:
            return json.loads(attempt)
        except json.JSONDecodeError as exc:
            failure = exc
    raise failure


def _fenced_block(text: str) -> str:
    """The content of the ``json``-tagged fence, else of the first fence (#17274)."""
    tagged = _JSON_FENCE_RE.search(text)
    if tagged:
        return tagged.group(1).strip()
    block = text.split("```", 2)[1].strip()
    # The tag may stand on the line below the fence.
    return block[4:].strip() if block.lower().startswith("json") else block


def _first_value_has_open_string(text: str, end: int) -> bool:
    """Whether a string of the first object or array in *text* is still open at *end*; text behind it is not read."""
    depth = 0
    for token in _VALUE_TOKEN_RE.finditer(text, 0, end):
        if token[2] != token[1]:
            return True
        depth += _DEPTH_CHANGE.get(token[0][0], 0)
        if depth == 0:
            return False
    return False


def _candidates(text: str) -> list[str]:
    """The texts to try, in order (#17274).

    A reply that starts as an object or array is tried whole first. When its first
    fence stands inside a string of that value, it is text and no block is taken from it.
    """
    fence = text.find("```")
    if fence < 0:
        return [text]
    if not _STARTS_AS_JSON_RE.match(text):
        return [_fenced_block(text)]
    if _first_value_has_open_string(text, fence):
        return [text]
    return [text, _fenced_block(text)]


def extract_json_object(raw_text: str) -> Any:
    """Parse a JSON object from an LLM response, tolerating markdown code fences (#10672).

    structured_output=True makes supporting providers emit valid JSON; providers
    that ignore it may still wrap the object in a ```json fence, so strip that
    before parsing. Repair tiers, each gated by a real parse attempt:

    1. Direct ``json.loads``.
    2. Markdown fence strip (#10672); a ``json``-tagged fence wins over an earlier untagged one,
       and in a reply that starts as JSON a fence inside a string value is not a wrapper (#17274).
    3. Raw control characters inside string literals escaped (#11587).
    4. Common syntax repair — trailing commas, bare keys, then, as a last resort,
       single-quoted strings rewritten for python-repr style objects (#11688).

    A prompt that asks for a JSON array gets a list back through the same tiers (#17274).

    Args:
        raw_text: Raw LLM response content, possibly wrapped in markdown fences.

    Returns:
        Parsed JSON: a dict for an object, a list for an array.

    Raises:
        json.JSONDecodeError: If the text cannot be parsed as JSON.
    """
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError as exc:
        failure = exc
    for candidate in _candidates(raw_text):
        try:
            return _parse_with_repairs(candidate)
        except json.JSONDecodeError as exc:
            failure = exc
    raise failure
