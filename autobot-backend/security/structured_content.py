# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Read and clean the text inside a structured result, for the content firewall (#23706).

No policy lives here: ``security.content_firewall.apply_verdict`` decides when these are used.

``str(result)`` is not what a model reads: it escapes invisible characters and newlines, so the detector
never sees them. :func:`render_text` hands it the strings themselves, keys included. No container is ever
read or rebuilt through ``str()``/``repr()``.
"""

from __future__ import annotations

import dataclasses
import re
from collections import UserString, deque
from collections.abc import Mapping, Sequence, Set, ValuesView
from datetime import date, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import PurePath
from typing import Any, Callable, List, Optional, Tuple
from uuid import UUID

from pydantic import BaseModel

# Nesting beyond this is never rebuilt (reading has no limit); it bounds the rebuild's recursion.
_MAX_DEPTH = 64
# Stands between two unrelated strings: not whitespace, so ``rm`` and ``-r`` of an argv list do not become a
# command (no space beside it for ``\s`` to match), yet on the same line, so ``.*`` patterns still reach across.
_FIELD_BREAK = "\x00"
# Values with no free text of their own; a quarantined structure keeps them as they are.
_UNCHANGED = (bool, int, float, complex, type(None), date, time, timedelta, Decimal, UUID, Enum, PurePath)
# Top-level entries through which consumers tell a failed result from a good one.
_SIGNAL_KEYS = ("success", "ok", "isError", "status", "return_code", "exit_code", "error")
_FAILED_STATUSES = ("error", "failed", "failure")
_SUCCESS_STATUSES = ("success", "ok")
# Escapes a ``repr``-built ``str()`` writes in place of the character itself.
_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|([nrt]))")


class Unrebuildable(Exception):
    """The value cannot be rebuilt with every string inside it cleaned."""


def render_text(value: Any) -> str:
    """What the detector reads: every string, key and scalar, then each run of MCP text parts as one text.

    Text holding newlines is read twice: as it is, so ``$`` matches each line end, and with the newlines as
    spaces, so ``.*`` also matches a command continued over several lines.
    """
    leaves, runs = _read(value)
    text = _FIELD_BREAK.join(leaves + runs)
    return text if "\n" not in text else text + "\n" + _FIELD_BREAK + text.replace("\n", " ")


def plain_text(value: Any) -> str:
    """Every string, key and scalar in *value*, one per line: the text that can replace the structure."""
    return "\n".join(_read(value)[0])


def _dumped(value: Any) -> Optional[dict]:
    """The fields of a pydantic model or dataclass instance, else None."""
    if isinstance(value, BaseModel):
        return value.model_dump()
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: getattr(value, f.name) for f in dataclasses.fields(value)}
    return None


def _children(value: Any) -> Optional[list]:
    """What *value* contains, or None when it is not a container."""
    if isinstance(value, Mapping):
        return [part for pair in value.items() for part in pair]
    if isinstance(value, Enum):
        return [value.value]
    if isinstance(value, (Sequence, Set, ValuesView, deque)) and not isinstance(value, range):
        return list(value)
    dumped = _dumped(value)
    return None if dumped is None else [dumped]


def _part_text(child: Any) -> Optional[str]:
    """The text of an MCP text part, embedded resource or resource content, else None."""
    if not isinstance(child, Mapping):
        return None
    if child.get("type") == "resource" and isinstance(child.get("resource"), Mapping):
        text = child["resource"].get("text")
    elif child.get("type") == "text" or "uri" in child:
        text = child.get("text")
    else:
        return None
    return text if isinstance(text, str) else None


def _unescaped(text: str) -> str:
    """*text* with its backslash escapes decoded, so none of them hides a character from the detector."""

    def decode(match: re.Match) -> str:
        if match[4]:
            return {"n": "\n", "r": "\r", "t": "\t"}[match[4]]
        code = int(match[1] or match[2] or match[3], 16)
        return chr(code) if code <= 0x10FFFF else match[0]

    return _ESCAPE.sub(decode, text)


def _text_run(children: list) -> str:
    """The MCP text parts among *children* as the running text a model reads, when there are several."""
    parts = [text for text in map(_part_text, children) if text is not None]
    return " ".join(parts) if len(parts) > 1 else ""


def _read(value: Any) -> Tuple[List[str], List[str]]:
    """``(strings in document order, text runs)``; iterative, so no nesting depth hides anything."""
    leaves: List[str] = []
    runs: List[str] = []
    seen: dict = {}  # id -> the objects, held so that an id is not reused while reading
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, (str, UserString)):  # a UserString iterates into UserStrings without end
            leaves.append(str(item))
        elif isinstance(item, (bytes, bytearray, memoryview)):
            leaves.append(bytes(item).decode("utf-8", errors="replace"))
        elif (children := _children(item)) is None:
            shown = str(item)
            leaves.extend(dict.fromkeys((shown, _unescaped(shown))))  # once when nothing was escaped
        elif id(item) not in seen:  # a cycle or a shared container is read once
            seen[id(item)] = (item, children)
            if run := _text_run(children):
                runs.append(run)
            stack.extend(reversed(children))
    return leaves, runs


def clean_structure(value: Any, clean: Callable[[str], str], depth: int = 0) -> Any:
    """*value* rebuilt with *clean* applied to every string, dict keys included.

    A pydantic model or dataclass comes back as its cleaned field dict, any mapping as a dict. Raises
    :class:`Unrebuildable` for anything it cannot rebuild faithfully: an object of another type, nesting
    past the limit (cycles included), bytes that are not text, or keys that clean to the same key.
    A string the sanitiser changes also loses its leading and trailing whitespace.
    """
    if isinstance(value, str):
        return _clean_leaf(value, clean)
    if isinstance(value, _UNCHANGED):
        return value
    if isinstance(value, (bytes, bytearray)):
        return _clean_bytes(value, clean)
    if depth >= _MAX_DEPTH:
        raise Unrebuildable("nesting limit")
    dumped = _dumped(value)
    value = value if dumped is None else dumped
    if isinstance(value, Mapping):
        return _clean_mapping(value, clean, depth)
    if not isinstance(value, (list, tuple, set, frozenset, deque)):
        raise Unrebuildable(type(value).__name__)
    items = [clean_structure(item, clean, depth + 1) for item in value]
    if hasattr(value, "_make"):  # named tuple
        return value._make(items)
    return type(value)(items)


def _clean_leaf(text: str, clean: Callable[[str], str]) -> str:
    cleaned = clean(text)
    # The sanitiser also strips outer whitespace; a leaf it did not otherwise change keeps its own.
    return text if cleaned == text.strip() else cleaned


def _clean_bytes(value: Any, clean: Callable[[str], str]) -> Any:
    try:
        text = bytes(value).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Unrebuildable("binary data") from exc
    cleaned = _clean_leaf(text, clean)
    return value if cleaned == text else cleaned.encode("utf-8")


def _clean_mapping(value: Mapping, clean: Callable[[str], str], depth: int) -> dict:
    cleaned = {clean_structure(k, clean, depth + 1): clean_structure(v, clean, depth + 1) for k, v in value.items()}
    if len(cleaned) != len(value):
        raise Unrebuildable("two keys clean to the same key")
    return cleaned


def _signals(value: Mapping, text: str) -> dict:
    """The entries of *value* that say whether it failed, without any free text of theirs."""
    kept: dict = {}
    for key in (k for k in _SIGNAL_KEYS if k in value):
        signal = value[key]
        if signal is None or isinstance(signal, (bool, int, float)) or (key == "error" and not signal):
            kept[key] = signal
        elif key == "error":
            kept[key] = text
        elif key == "status" and signal in _FAILED_STATUSES + _SUCCESS_STATUSES:
            kept[key] = signal
    return kept


def replace_structure(value: Any, text: str, *, withheld: bool) -> Any:
    """*text* in place of *value*, in the closest shape its readers expect (MCP tool or resource result).

    A dict keeps its failure signals. When *text* is a withheld notice it is also marked failed, because
    consumers such as the agent loop read a dict without ``error`` as a success.
    """
    dumped = _dumped(value)
    value = value if dumped is None else dumped
    if not isinstance(value, Mapping):
        return [text] if isinstance(value, (Sequence, Set, deque)) else text
    if isinstance(value.get("contents"), list):  # MCP resources/read
        shaped: dict = {"contents": [{"uri": "", "text": text}]}
    elif isinstance(value.get("content"), list) or "isError" in value:  # MCP tools/call
        shaped = {"content": [{"type": "text", "text": text}]}
    else:
        shaped = {"content": text}
    shaped.update(_signals(value, text))
    if withheld:
        shaped["error"] = text
        shaped.update({key: False for key in ("success", "ok") if key in shaped})
        if shaped.get("status") in _SUCCESS_STATUSES:
            shaped["status"] = "error"
        if isinstance(shaped.get("content"), list):
            shaped["isError"] = True
    return shaped
