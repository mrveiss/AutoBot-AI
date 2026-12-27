# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Mask what a browser call types into a password field, in the shown or stored copies of THAT call (#24000).

A password a person chose has no recognisable shape and its parameter is called ``value``, so the shared redactor
cannot see it. What makes it a password is the element it is typed into, so this reads the target the call names,
with the shared ``PASSWORD_FIELD_WORDS``. The raw call is never changed: it is what runs and what the approval
fingerprint binds. No other call is ever changed: one that repeats the value is shown as it is, because it runs.

Not visible from the call alone: a numbered element (``fill_index``), a positional or uninformative selector, a
label in another language, and text a script or program types.
"""

from __future__ import annotations

import json
import re
from bisect import bisect_left
from dataclasses import dataclass, field
from typing import AbstractSet, Any, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from autobot_shared.secret_redaction import PASSWORD_FIELD_WORDS, REDACTED_PLACEHOLDER
from autobot_shared.text_tokens import word_token_list
from chat_workflow.text_spelling import Spelling, apply_edits
from chat_workflow.tool_call_args import parse_tool_args
from chat_workflow.tool_call_grammar import TOOL_CALL_PATTERN, decode_reply, respelled

_TYPING_VERBS = frozenset({"fill", "type"})
_VALUE_KEYS = frozenset({"value", "values", "text", "content", "input"})
#: Parameters that say which element is typed into. ``selector`` describes it only with an id, class or attribute.
_TARGET_KEYS = frozenset(
    {"selector", "name", "type", "label", "placeholder", "id", "element", "field", "autocomplete", "aria_label"}
)
#: Result keys holding encoded image bytes: replacing text inside them would corrupt the image.
_BINARY_KEYS = frozenset({"image", "screenshot"})
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
#: A selector's condition on what the element is NOT, or on what it contains, does not describe the element.
_CONDITION_RE = re.compile(r":(?:not|has)\([^)]*\)")
#: A pick among the matches: the element is described by what stands before it.
_PICK_RE = re.compile(r">>\s*(?:nth|visible)=\S+")
_OUTSIDE_BRACKETS = r"(?![^\[]*\])"
#: The references ``html.unescape`` replaces, to find where each decoded character stands in the stored text.
_ENTITY_RE = re.compile(r"&(?:#[0-9]+;?|#[xX][0-9a-fA-F]+;?|[^\t\n\f <&#;]{1,32};?)")
_LIST_RE = re.compile("," + _OUTSIDE_BRACKETS)
_COMBINATOR_RE = re.compile(r"[\s>+~]+" + _OUTSIDE_BRACKETS)
#: In FREE text (descriptions, errors, results, prose) a shorter value is left alone, because replacing it would garble
#: the text. In the typing call's own value parameter it is masked whatever its length.
MIN_FREE_TEXT_VALUE_CHARS = 4
PLACEHOLDER_REFUSAL = (
    "That value is the placeholder shown in place of a hidden password, so it was not typed. "
    "Ask the person for the password again."
)


@dataclass
class TypedValues:
    """A call's params as they may be shown, the values masked in them, and what could be told about the target."""

    params: Any = None
    secrets: List[str] = field(default_factory=list)
    hidden: bool = False
    unjudged: bool = False
    value_seen: bool = False


def _words(text: str) -> List[str]:
    """The lowercase words of *text*. A character outside ASCII ends a word, so ``password`` is found beside one."""
    return word_token_list(_CAMEL_RE.sub(" ", text).encode("ascii", "replace").decode("ascii"))


def _is_typing_tool(name: str) -> bool:
    return bool(_TYPING_VERBS.intersection(_words(str(name))))


def _names_password(text: str) -> bool:
    return any(word in PASSWORD_FIELD_WORDS for word in _words(text))


def _judge_selector(selector: str) -> str:
    """Judge one selector by the element itself; a password word only on an ancestor is ``mixed``."""
    described = _PICK_RE.sub("", _CONDITION_RE.sub("", selector)).strip()
    element = _COMBINATOR_RE.split(described)[-1]
    if _names_password(element):
        return "password"
    if _names_password(described):
        return "mixed"
    return "ordinary" if any(mark in element for mark in "#.[") else "unknown"


def _judge(key: str, text: str) -> str:
    """``password``, ``ordinary``, ``mixed`` (a selector naming both) or ``unknown`` for one target parameter."""
    if key != "selector":
        return "password" if _names_password(text) else "ordinary" if text.strip() else "unknown"
    judged = {_judge_selector(part) for part in _LIST_RE.split(text) if part.strip()}
    if judged == {"password"}:
        return "password"
    if judged & {"password", "mixed"}:
        return "mixed"
    return "ordinary" if "ordinary" in judged else "unknown"


def _verdict(targets: List[tuple]) -> str:
    """``hide``, ``note`` or ``show`` for a value typed into what *targets* describe.

    A selector is what the browser acts on. Words beside it (a label, a type) cannot hide a value it does not call a
    password field: the person sees the value, with the note.
    """
    judged = {_judge(key, text) for key, text in targets}
    selected = {_judge(key, text) for key, text in targets if key == "selector"}
    if "mixed" in judged or ("password" in judged and selected and "password" not in selected):
        return "note"
    if "password" in judged:
        return "hide"
    return "show" if "ordinary" in judged else "note"


def _collect(value: Any, found: List[str]) -> None:
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        for item in value:
            _collect(item, found)
    elif value not in (None, "", REDACTED_PLACEHOLDER) and not isinstance(value, bool):
        found.append(str(value))


def _hide(value: Any, out: TypedValues) -> str:
    out.hidden = True
    _collect(value, out.secrets)
    return REDACTED_PLACEHOLDER


def _shown(key: str, value: Any, targets: List[tuple], out: TypedValues) -> Any:
    lowered = key.lower()
    empty = value is None or value == ""
    if lowered in _VALUE_KEYS and not isinstance(value, dict):
        out.value_seen = True
        verdict = _verdict(targets)
        if verdict == "hide" and not empty:
            return _hide(value, out)
        out.unjudged = out.unjudged or (verdict == "note" and not empty)
    elif lowered not in _TARGET_KEYS and not isinstance(value, (dict, list, tuple)) and not empty:
        if _names_password(key):  # a form mapping: {"#password": "..."}
            return _hide(value, out)
    return _walk(value, targets, out)


def _walk(node: Any, targets: List[tuple], out: TypedValues) -> Any:
    if isinstance(node, (list, tuple)):
        return [_walk(item, targets, out) for item in node]
    if not isinstance(node, dict):
        return node
    named = ((str(k).lower(), v) for k, v in node.items() if isinstance(v, str))
    targets = [*targets, *((k, v) for k, v in named if k in _TARGET_KEYS)]
    return {key: _shown(str(key), value, targets, out) for key, value in node.items()}


def mask_typed(name: str, params: Any) -> TypedValues:
    """*params* of the call *name* with every value typed into a password field masked (a copy)."""
    out = TypedValues(params=params)
    if _is_typing_tool(name):
        out.params = _walk(params, [], out)
        out.unjudged = out.unjudged or bool(params) and not (out.value_seen or out.hidden)  # no known value key
    return out


def scrub(value: Any, secrets: Sequence[str]) -> Any:
    """*value*, which belongs to the call that typed *secrets*, with them replaced in its free text (a copy)."""
    if isinstance(value, dict):
        return {key: item if key in _BINARY_KEYS else scrub(item, secrets) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in sorted(set(secrets), key=len, reverse=True):
            if len(secret) >= MIN_FREE_TEXT_VALUE_CHARS:
                value = value.replace(secret, REDACTED_PLACEHOLDER)
    return value


def scrub_own(text: Any, secrets: Sequence[str]) -> Any:
    """The typing call's OWN description: a short value goes too, as a whole word. Where one could still be read
    inside another word, there is no description rather than a garbled or a telling one.
    """
    text = scrub(text, secrets)
    short = sorted({s for s in secrets if len(s) < MIN_FREE_TEXT_VALUE_CHARS}, key=len, reverse=True)
    if not isinstance(text, str) or not short:
        return text
    for secret in short:
        text = re.sub(rf"(?<!\w){re.escape(secret)}(?!\w)", REDACTED_PLACEHOLDER, text)
    rest = text.split(REDACTED_PLACEHOLDER)
    return "" if any(secret in part for secret in short for part in rest) else text


def scrub_result(name: str, params: Any, result: Any) -> Any:
    """The result of the call *name* without what that same call typed into a password field."""
    return scrub(result, mask_typed(name, params).secrets)


def shown_error(error: BaseException, secrets: Sequence[str]) -> BaseException:
    """*error* for a hook: the same class name, and a message without what the failed call typed."""
    message = str(error)
    safe = scrub(message, secrets)
    return error if safe == message else type(type(error).__name__, (Exception,), {})(safe)


def types_placeholder(name: str, params: Any) -> bool:
    """True when a typing call would type the placeholder itself, copied from a masked text."""
    if isinstance(params, dict):
        params = list(params.values())
    if isinstance(params, (list, tuple)):
        return any(types_placeholder(name, item) for item in params)
    return params == REDACTED_PLACEHOLDER and _is_typing_tool(name)


def _decoded(reading: Spelling) -> Spelling:
    """*reading* as execution decodes it, still knowing where each character was written."""
    edits = []
    for match in _ENTITY_RE.finditer(reading.text):
        raw = match.group(0)
        shown = decode_reply(raw)
        if shown != raw:
            kept = 0  # ``&ampkey`` decodes to ``&key``: only the reference is decoded, ``key`` stands as written
            while kept < len(shown) - 1 and shown[-1 - kept] == raw[-1 - kept]:
                kept += 1
            edits.append((match.start(), match.end() - kept, shown[: len(shown) - kept]))
    return reading.rewrite(edits)


def _masked_block(match: re.Match, secrets: List[str]) -> Optional[str]:
    """The block to store for one decoded call, or ``None`` to keep it as it is."""
    name = match.group(1)
    if not _is_typing_tool(name):
        return None
    try:
        typed = mask_typed(name, parse_tool_args(match.group(3)))
    except json.JSONDecodeError:
        typed, description = TypedValues(params={}), ""  # it never ran, and what it would type cannot be read
    else:
        if not typed.hidden:
            return None
        description = scrub_own(match.group(4), typed.secrets)
    secrets.extend(typed.secrets)
    safe = json.dumps(typed.params).replace("'", "\\u0027")
    return f"<TOOL_CALL name=\"{name}\" params='{safe}'>{description}</TOOL_CALL>"


def _parses(params: str) -> bool:
    try:
        parse_tool_args(params)
    except json.JSONDecodeError:
        return False
    return True


def _typing_starts(view: Spelling) -> Set[int]:
    """Where, in the text as written, each typing call that *view* shows and can parse begins."""
    matches = TOOL_CALL_PATTERN.finditer(view.text)
    typing = (m for m in matches if _is_typing_tool(m.group(1)) and _parses(m.group(3)))
    return {view.span(m.start(), m.end())[0] for m in typing}


def _mask_tags(text: str, view: Spelling, secrets: List[str], judged_later: AbstractSet[int] = frozenset()) -> str:
    """*text* with each call *view* shows typing a password rewritten; every other character stays as stored.

    A call starting at one of *judged_later* whose params do not parse here is left to the reading that found it.
    """
    edits = []
    for match in TOOL_CALL_PATTERN.finditer(view.text):
        begin, end = view.span(match.start(), match.end())
        if begin in judged_later and not _parses(match.group(3)):
            continue
        block = _masked_block(match, secrets)
        if block is not None:
            edits.append((begin, end, block))
    return apply_edits(text, edits)


def _secret_spans(view: Spelling, secrets: Sequence[str]) -> Iterator[Tuple[int, int]]:
    """Where *view* shows one of *secrets*, as slices of the text as written."""
    for secret in set(secrets):
        if len(secret) >= MIN_FREE_TEXT_VALUE_CHARS:
            for match in re.finditer(re.escape(secret), view.text):
                yield view.span(match.start(), match.end())


def _outside(spans: Iterable[Tuple[int, int]], blocks: Sequence[Tuple[int, int]]) -> List[Tuple[int, int]]:
    """The *spans* that touch none of the ordered *blocks*, overlapping ones joined."""
    starts = [begin for begin, _ in blocks]
    joined: List[Tuple[int, int]] = []
    for begin, end in sorted(spans):
        before = bisect_left(starts, end) - 1
        if before >= 0 and blocks[before][1] > begin:
            continue
        if joined and begin < joined[-1][1]:
            joined[-1] = (joined[-1][0], max(joined[-1][1], end))
        else:
            joined.append((begin, end))
    return joined


def _scrub_prose(text: str, secrets: Sequence[str]) -> str:
    """Replace *secrets* between the call blocks only, plain or written with entities.

    Calls are found in the normalised reading; the text stored is the one written, so another call keeps its
    parameters exactly.
    """
    if not secrets:
        return text
    written = Spelling.of(text)
    normal = _decoded(respelled(text))
    blocks = [normal.span(match.start(), match.end()) for match in TOOL_CALL_PATTERN.finditer(normal.text)]
    views = (written, _decoded(written), normal)
    spans = _outside((span for view in views for span in _secret_spans(view, secrets)), blocks)
    return apply_edits(text, [(begin, end, REDACTED_PLACEHOLDER) for begin, end in spans])


def mask_replies(replies: Sequence[str]) -> List[str]:
    """The model's replies as they may be stored: password values masked in their typing calls and in their prose."""
    secrets: List[str] = []
    # A call can run from either reading: a failover reply is parsed as it came, a streamed one normalised.
    masked = []
    for reply in (reply or "" for reply in replies):
        later = _typing_starts(_decoded(respelled(reply)))
        masked.append(_mask_tags(reply, _decoded(Spelling.of(reply)), secrets, later))
    masked = [_mask_tags(reply, _decoded(respelled(reply)), secrets) for reply in masked]
    return [_scrub_prose(reply, secrets) for reply in masked]
