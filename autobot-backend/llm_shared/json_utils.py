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
from typing import Any

logger = logging.getLogger(__name__)

#: Short JSON escapes for the most common raw control characters (#11587).
_CONTROL_ESCAPES = {"\n": "\\n", "\t": "\\t", "\r": "\\r"}

#: Trailing comma immediately before a closing brace/bracket (#11688).
_TRAILING_COMMA_RE = re.compile(r",\s*(?=[}\]])")

#: Bare (unquoted) object key following '{' or ',' (#11688).
_BARE_KEY_RE = re.compile(r"([{,]\s*)([A-Za-z_]\w*)(\s*:)")

#: An escaped character outside strings, a double-quoted string, or a single-quoted one (group 1).
_STRING_RE = re.compile(r"""\\.|"(?:[^"\\]|\\.)*"|'((?:[^'\\]|\\.)*)'""", re.DOTALL)

#: What a single-quoted string's text needs changed to stand between double quotes.
_REQUOTE_RE = re.compile(r'\\.|"', re.DOTALL)

#: An unescaped double quote (an even run of backslashes before it).
_UNESCAPED_QUOTE_RE = re.compile(r'(?<!\\)(?:\\\\)*"')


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


def _parse_with_repairs(text: str) -> Any:
    """Parse one candidate through the repair tiers, safest first.

    The bare-key regex can touch colon-bearing string values, so it runs only
    when the trailing-comma fix alone was not enough. Single-quoted strings
    (python-repr text) are rewritten last.
    """
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    escaped = _escape_controls_in_strings(text)
    without_commas = _TRAILING_COMMA_RE.sub("", escaped)
    for attempt in (escaped, without_commas):
        try:
            return json.loads(attempt)
        except json.JSONDecodeError:
            pass
    try:
        return json.loads(_BARE_KEY_RE.sub(r'\1"\2"\3', without_commas))
    except json.JSONDecodeError:
        requoted = _escape_controls_in_strings(_single_to_double_quotes(text))
        return json.loads(repair_json_syntax(requoted))


def _candidates(text: str) -> list[str]:
    """Return the texts to try, in order: the ```json blocks, or the other blocks when there are none.

    A reply that starts as an object or array is tried whole first, and its
    fences count as wrappers only when the first one is outside a string.
    """
    if "```" not in text:
        return [text]
    tagged, others = [], []
    for block in text.split("```")[1::2]:
        if block.lstrip().lower().startswith("json"):
            tagged.append(block.lstrip()[4:].strip())
        else:
            others.append(block.strip())
    if not text.lstrip().startswith(("{", "[")):
        return tagged or others
    before_fence = text[: text.index("```")]
    if len(_UNESCAPED_QUOTE_RE.findall(before_fence)) % 2:
        return [text]
    return [text] + (tagged or others)


def extract_json_object(raw_text: str) -> Any:
    """Parse a JSON value from an LLM response, tolerating markdown code fences (#10672).

    A top-level array goes through the same tiers and comes back as a list
    (#17274), so a caller that needs one shape checks the type.

    structured_output=True makes supporting providers emit valid JSON; providers
    that ignore it may still wrap it in a ```json fence. Each candidate from
    ``_candidates`` goes through these tiers and the first that parses wins:

    1. Direct ``json.loads``.
    2. Raw control characters inside string literals escaped (#11587), and the
       invalid ``\\'`` escape replaced.
    3. Common syntax repair -- trailing commas, bare keys, then single-quoted
       strings rewritten for python-repr style objects (#11688).

    Args:
        raw_text: Raw LLM response content, possibly wrapped in markdown fences.

    Returns:
        The parsed JSON value: a dict for an object, a list for an array.

    Raises:
        json.JSONDecodeError: If no candidate can be parsed as JSON.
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
