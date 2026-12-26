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
_PAYLOAD_START = r"(?:[{\[<]|```|[\w.]{1,100}\()"

# #23295: every opening except a bare `<TOOL_CALL>` mentioned in prose: it has attributes or a self-closing slash, or
# a payload follows it (JSON, a nested element, a fence or `fn(`). The grammar's `call_opening_re` also counts one
# with a closer.
TOOL_CALL_ATTEMPT_OPENING_RE = re.compile(
    rf"<\s*{TOOL_CALL_WORD}(?:(?!\s*>)[^>]*>|\s*>(?=\s*(?:[{{\[<]|```|[\w.]+\()))", re.IGNORECASE
)


def _outside_opening(opener: str, closer: str) -> str:
    """The same attempt, for text from outside: gaps bounded, and no closer needed once an attribute shows."""
    word = r"tool_?\s{0,20}call\b"
    attribute = r"[\w-]{1,50}\s{0,20}="
    payload = rf"{closer}(?=\s{{0,20}}{_PAYLOAD_START})"
    return rf"{opener}\s{{0,20}}{word}(?=\s{{0,20}}(?:{attribute}|/|{payload}))"


#: Both bracket shapes the grammar runs, for scanning text that did not come from the model.
TOOL_CALL_OUTSIDE_PATTERNS = (_outside_opening("<", ">"), _outside_opening(r"\[", r"\]"))
