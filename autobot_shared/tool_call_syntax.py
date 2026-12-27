# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What opens a ``<TOOL_CALL ...>``: shared by the chat grammar that runs calls and the guards on outside text.

It lives here, below both ``chat_workflow`` and ``security``, so that neither has to import the other. The full
grammar stays in ``chat_workflow.tool_call_grammar``.
"""

import re

#: The tag word, tolerating the spaced spelling the chat grammar normalises (``TOOL_ CALL``).
TOOL_CALL_WORD = r"tool_?\s*call\b"

# #23295: every opening except a bare `<TOOL_CALL>` mentioned in prose: it has attributes or a self-closing slash, or
# a payload follows it (JSON, a nested element, a fence or `fn(`). The grammar's `call_opening_re` also counts one
# with a closer.
TOOL_CALL_ATTEMPT_OPENING_RE = re.compile(
    rf"<\s*{TOOL_CALL_WORD}(?:(?!\s*>)[^>]*>|\s*>(?=\s*(?:[{{\[<]|```|[\w.]+\()))", re.IGNORECASE
)


#: The attributes and payloads that make an opening one a reader could run, as opposed to a type or a component
#: of that name: ``list[ToolCall]``, ``List<ToolCall> foo(``, ``<ToolCall />``.
CALL_ATTRIBUTES = ("name", "tool", "params", "arguments", "args")
CALL_PAYLOAD = (
    r"(?:\{\s{0,20}\"|\[\s{0,20}\{|```|<(?:name|tool|params|arguments)\b)",  # after whitespace
    r"[\w.]{1,100}\(",  # only when it touches the closer
)


def _outside_opening(opener: str, closer: str, spaced: str) -> str:
    """An opening in text from outside: gaps bounded, no closer needed once an attribute shows."""
    attribute = rf"\s{{1,20}}(?:{'|'.join(CALL_ATTRIBUTES)})\s{{0,20}}="
    touching = CALL_PAYLOAD[1]
    payload = rf"\s{{0,20}}{closer}(?:\s{{0,20}}{spaced}|{touching})"
    return rf"{opener}\s{{0,20}}tool_?\s{{0,20}}call(?!\w)(?={attribute}|{payload})"


#: Both bracket shapes the grammar runs, for scanning text that did not come from the model.
#: After ``[tool_call]`` a JSON object is a call only when its first key is one a call has; ``<`` needs no key.
_KEYED_PAYLOAD = CALL_PAYLOAD[0].replace(r"\{\s{0,20}\"", rf'\{{\s{{0,20}}"(?:{"|".join(CALL_ATTRIBUTES)})"', 1)
TOOL_CALL_OUTSIDE_PATTERNS = (
    _outside_opening("<", ">", CALL_PAYLOAD[0]),
    _outside_opening(r"\[", r"\]", _KEYED_PAYLOAD),
)
