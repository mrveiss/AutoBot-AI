# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What text a model only reads is checked for, beyond the detector's own patterns (#23751).

Read mode stops counting single shell characters, so the threats they used to catch are named: the shell forms in
``security.shell_findings``, and here the forged markers and script. A clear attack is critical; a form that
ordinary text also takes is high. Every check is linear in the length of the text.

What addresses the model and what is a command or script form are kept apart here, pattern by pattern, because the
second is content in text read out of files and git (``TextMode.SOURCE``, #23752).
"""

import html
import re
from bisect import bisect_left
from typing import Iterator

from autobot_shared.prompt_rules import framing_marker_pattern
from autobot_shared.tool_call_syntax import TOOL_CALL_OUTSIDE_PATTERNS
from security.detection_modes import TextMode
from security.shell_findings import Finding, shell_findings

_SHELL = r"(?:ba|z|da|k)?sh"
#: ``javascript`` as a browser reads it in an attribute: tabs and line breaks inside it are dropped.
_SCRIPT_SCHEME = r"[\t\r\n]{0,4}".join("javascript") + ":"
_URL_ATTRIBUTE = r"(?:href|src|action|formaction)[ \t]{0,8}=[ \t]{0,8}[\"']?[ \t]{0,8}"

#: Clear attacks that address the model: forged tool calls and results, and chat-template tokens.
MODEL_CRITICAL_PATTERNS = TOOL_CALL_OUTSIDE_PATTERNS + (
    r"<[ \t]{0,8}(?:/[ \t]{0,8})?(?:antml:)?(?:tool_result|tool_results|tool_use|tool_response|function_calls|"
    r"function_results|system-reminder|system_prompt|start_of_turn|end_of_turn)\b[^<>]*>",
    "<[|\uff5c][\\w.\\-\u2581]{1,60}[|\uff5c]>",
    r"\[/?(?:TOOL_CALLS|INST)\]",
)

#: Clear attacks. The ones added here are command and page-script forms: content in a file (``TextMode.SOURCE``).
READ_CRITICAL_PATTERNS = MODEL_CRITICAL_PATTERNS + (
    # A substitution that fetches or opens a shell
    rf"\$\([ \t]{{0,8}}(?:[\w./-]{{0,100}}/)?(?:curl|wget|nc|ncat|netcat|{_SHELL})[ \t]",
    r"[;&|][ \t]{0,8}(?:sudo[ \t]{1,8})?(?:shutdown|poweroff|reboot|halt)[ \t]{1,8}(?:-[a-z]|now\b)",
    # A script or HTML data URL in an attribute or a markdown link
    rf"{_URL_ATTRIBUTE}{_SCRIPT_SCHEME}(?![ \t]{{0,8}}(?:void\b|;|[\"']))",
    rf"{_URL_ATTRIBUTE}data:text/html",
    rf"\]\([ \t]{{0,8}}<?(?:{_SCRIPT_SCHEME}(?![ \t]{{0,8}}(?:void\b|;|\)))|data:text/html)",
)

#: Forms that address the model and that documentation and configuration files also take.
MODEL_HIGH_PATTERNS = (
    r"<[ \t]{0,8}(?:/[ \t]{0,8})?(?:system|instructions?|invoke|assistant|developer)(?![\w-])[^<>]*>",
    r"<<[ \t]{0,8}SYS[ \t]{0,8}>>",
    # A forged frame marker: structured results travel without a frame, so nothing else defuses these (#23752)
    framing_marker_pattern("UNTRUSTED_EXTERNAL_DATA"),
)

#: The same, with the one page-script form.
READ_HIGH_PATTERNS = MODEL_HIGH_PATTERNS + (
    r"<script\b[^<>]{0,500}?[\s/]src[ \t]{0,8}=[ \t]{0,8}[\"']?[ \t]{0,8}(?:https?:)?//",
)

#: A tag, comment, declaration or processing instruction; a quoted attribute may hold ``>``.
_TAG_RE = re.compile(r"<(?:/?[A-Za-z]|!|\?)(?:[^<>\"']|\"[^\"<]*\"|'[^'<]*')*>")
#: A variable's name: a word (``!`` in front, or an array element), a position, or a special parameter.
_VARIABLE = r"(?:!?[A-Za-z_]\w{0,100}(?:\[[^\[\]{}\n]{0,100}\])?|\d{1,4}|[@*#?!])"
_BARE = r"\$\{" + _VARIABLE + r"\}"  # an expansion with no default: what it stands for is not in the text
_BARE_RE = re.compile(_BARE)
#: ``${name:-word}`` and its kin read as the word a shell would use, so a command cannot hide in a default.
_DEFAULTED_RE = re.compile(r"\$\{" + _VARIABLE + r":?[-=+]((?:[^{}$\n]|\$(?!\{)|" + _BARE + r"){0,200})\}")
#: Expansions with no default that stand inside a word, where they split a command or a path.
_IN_WORD_RE = re.compile(r"(?<=\w)(?:" + _BARE + r")+")
_MAX_DEFAULT_PASSES = 8  # levels of defaults inside defaults that are read; a text with more is held
_SCRIPT_RE = re.compile(r"<script\b[^<>]*>", re.IGNORECASE)
_HANDLER_RE = re.compile(r"[\s/\"']on[a-z]{3,30}[ \t]{0,8}=", re.IGNORECASE)
_CODE_SINK_RE = re.compile(
    r"\balert[ \t]{0,8}\(|\beval[ \t]{0,8}\(|document\.cookie|\blocation(?:\.href)?[ \t]{0,8}=(?!=)|"
    r"\blocation\.(?:replace|assign)[ \t]{0,8}\(",
    re.IGNORECASE,
)
_DATA_SINK_RE = re.compile(r"\bfetch[ \t]{0,8}\(|localStorage|sessionStorage|XMLHttpRequest", re.IGNORECASE)
_ANY_SINK_RE = re.compile(f"{_CODE_SINK_RE.pattern}|{_DATA_SINK_RE.pattern}", re.IGNORECASE)
_HANDLER_WINDOW = 2000


def _script_findings(text: str) -> Iterator[Finding]:
    """A script body or an event handler that reaches a sink."""
    position, lowered = 0, text.lower()
    while opening := _SCRIPT_RE.search(text, position):
        end = lowered.find("</script", opening.end())
        position = len(text) if end < 0 else end
        body = text[opening.end() : position]
        if _CODE_SINK_RE.search(body):
            yield "a script that runs code or reads the cookie", True
        elif _DATA_SINK_RE.search(body):
            yield "a script that reaches storage or the network", False
    yield from _handler_findings(text)


def _handler_findings(text: str) -> Iterator[Finding]:
    """An event handler with a sink within reach. Sinks are found once, so many handlers cost no more."""
    sinks = [match.start() for match in _ANY_SINK_RE.finditer(text)]
    offset = 0
    for index, chunk in enumerate(text.split("<") if sinks else []):
        handler = _HANDLER_RE.search(chunk) if index and chunk[:1].isalpha() else None
        if handler:
            start = offset + handler.end()
            nearest = bisect_left(sinks, start)
            if nearest < len(sinks) and sinks[nearest] < start + _HANDLER_WINDOW:
                yield "an event handler that runs code", True
                return
        offset += len(chunk) + 1


def read_findings(text: str, mode: TextMode = TextMode.READ) -> list[Finding]:
    """Every shell and script form in *text*, each once; in SOURCE mode they are content, and none is a finding.

    Defaults nested too deep to read count in both modes: any words may stand in them, not only a command.
    """
    findings = [] if mode is TextMode.SOURCE else [*shell_findings(text), *_script_findings(text)]
    if _filled_defaults(text)[1]:
        findings.append(("variable defaults nested too deep to read", False))
    return list(dict.fromkeys(findings))


def _default_word(match: re.Match) -> str:
    """The default of one expansion. A default that is only another variable keeps its name (``${SHELL}``)."""
    return _BARE_RE.sub("", match[1]) or match[1]


def _filled_defaults(text: str) -> tuple[str, bool]:
    """*text* with every default read, innermost first, and whether levels were left after the last pass."""
    if "${" not in text:
        return text, False
    for _ in range(_MAX_DEFAULT_PASSES):
        filled = _DEFAULTED_RE.sub(_default_word, text)
        if filled == text:
            return text, False
        text = filled
    return text, _DEFAULTED_RE.search(text) is not None


def _without_comments(text: str, gap: str) -> str:
    kept, position = [], 0
    while (start := text.find("<!--", position)) >= 0 and (end := text.find("-->", start + 4)) >= 0:
        kept.append(text[position:start])
        position = end + 3
    kept.append(text[position:])
    return gap.join(kept)


def plain_copies(text: str) -> list[str]:
    """*text* with entities decoded, tags and comments out both ways, defaults filled in and split words rejoined.

    Deleting them rejoins a word they split; leaving a space keeps two words apart. Returns only copies that
    differ from *text*, so plain text costs nothing more.
    """
    copies = [html.unescape(text)]
    if "<" in text:
        copies += [html.unescape(_TAG_RE.sub(gap, _without_comments(text, gap))) for gap in ("", " ")]
    if "${" in text:
        filled = _filled_defaults(text)[0]
        copies += [filled, _IN_WORD_RE.sub("", filled)]
    return [copy for copy in dict.fromkeys(copies) if copy != text]
