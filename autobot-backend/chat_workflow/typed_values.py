# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Mask what a browser call types into a password field, in every SHOWN or STORED copy (#24000).

A password a person chose has no recognisable shape and its parameter is called ``value``, so the shared redactor
cannot see it. What makes it a password is the element it is typed into, so this reads the target the call names,
with the shared redactor's field-name vocabulary. The raw call is never changed: it is what runs and what the
approval fingerprint binds.

Not visible from the call alone: a numbered element (``fill_index``), a positional or uninformative selector, a
label in another language, and text a script or program types.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, List, Sequence

from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER, MatchPolicy, is_credential_entry
from chat_workflow.tool_call_args import parse_tool_args
from chat_workflow.tool_call_grammar import TOOL_CALL_PATTERN, normalize_tool_call_brackets

_TYPING_VERBS = frozenset({"fill", "type"})
_VALUE_KEYS = frozenset({"value", "values", "text"})
#: Parameters that say which element is typed into. ``selector`` describes it only with an id, class or attribute.
_TARGET_KEYS = frozenset(
    {"selector", "name", "type", "label", "placeholder", "id", "element", "field", "autocomplete", "aria_label"}
)
_POLICIES = (MatchPolicy.PRECISE, MatchPolicy.CONFIG_VALUE)
_WORD_RE = re.compile(r"[A-Za-z0-9_-]+")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
#: A shorter value is still masked in its own parameter; replacing it throughout a reply would garble the text.
_MIN_PROSE_VALUE_CHARS = 4


@dataclass
class TypedValues:
    """A call's params as they may be shown, the values masked in them, and whether a target could not be judged."""

    params: Any = None
    secrets: List[str] = field(default_factory=list)
    unjudged: bool = False


def _is_typing_tool(name: str) -> bool:
    return bool(_TYPING_VERBS.intersection(re.split(r"[^a-z]+", str(name).lower())))


def _names_password(text: str, value: Any) -> bool:
    words = (word.lower().replace("-", "_") for word in _WORD_RE.findall(_CAMEL_RE.sub("_", text)))
    return any(is_credential_entry(word, value, policy) for word in words for policy in _POLICIES)


def _describes(key: str, text: str) -> bool:
    return any(mark in text for mark in "#.[") if key == "selector" else bool(text.strip())


def _collect(value: Any, found: List[str]) -> None:
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        for item in value:
            _collect(item, found)
    elif value not in (None, "", REDACTED_PLACEHOLDER) and not isinstance(value, bool):
        found.append(str(value))


def _walk(node: Any, targets: List[tuple], out: TypedValues) -> Any:
    if isinstance(node, (list, tuple)):
        return [_walk(item, targets, out) for item in node]
    if not isinstance(node, dict):
        return node
    targets = [*targets, *((k, v) for k, v in node.items() if k in _TARGET_KEYS and isinstance(v, str))]
    shown = {}
    for key, value in node.items():
        is_value = key in _VALUE_KEYS
        hidden = is_value and any(_names_password(text, value) for _, text in targets)
        if not hidden and key not in _TARGET_KEYS and not isinstance(value, (dict, list, tuple)):
            hidden = _names_password(str(key), value)  # a form mapping: {"#password": "..."}
        if hidden and value not in (None, ""):
            _collect(value, out.secrets)
            shown[key] = REDACTED_PLACEHOLDER
            continue
        if is_value and value not in (None, "") and not any(_describes(k, text) for k, text in targets):
            out.unjudged = True
        shown[key] = _walk(value, targets, out)
    return shown


def mask_typed(name: str, params: Any) -> TypedValues:
    """*params* of the call *name* with every value typed into a password field masked (a copy)."""
    out = TypedValues(params=params)
    if _is_typing_tool(name):
        out.params = _walk(params, [], out)
    return out


def scrub(value: Any, secrets: Sequence[str]) -> Any:
    """*value* with each of *secrets* replaced in every string it holds (a copy)."""
    if isinstance(value, dict):
        return {key: scrub(item, secrets) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in sorted(set(secrets), key=len, reverse=True):
            value = value.replace(secret, REDACTED_PLACEHOLDER)
    return value


def _mask_tags(text: str, secrets: List[str]) -> str:
    changed = []

    def swap(match: re.Match) -> str:
        name = match.group(1)
        if not _is_typing_tool(name):
            return match.group(0)
        try:
            typed = mask_typed(name, parse_tool_args(match.group(3)))
        except json.JSONDecodeError:
            typed = TypedValues(params={})  # it never ran, and what it would have typed cannot be read
        else:
            if not typed.secrets:
                return match.group(0)
        secrets.extend(typed.secrets)
        changed.append(True)
        safe = json.dumps(typed.params).replace("'", "\\u0027")
        return f"<TOOL_CALL name=\"{name}\" params='{safe}'>{match.group(4)}</TOOL_CALL>"

    masked = TOOL_CALL_PATTERN.sub(swap, normalize_tool_call_brackets(text))
    return masked if changed else text


def mask_replies(replies: Sequence[str]) -> List[str]:
    """The model's replies as they may be stored: password values masked in their calls and in their prose."""
    secrets: List[str] = []
    masked = [_mask_tags(reply or "", secrets) for reply in replies]
    return scrub(masked, [s for s in secrets if len(s) >= _MIN_PROSE_VALUE_CHARS])
