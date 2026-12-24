# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Read and clean the text inside a structured result, for the content firewall (#23706).

No policy lives here: ``security.content_firewall.apply_verdict`` decides when these are used.

``str(result)`` is not what a model reads: it escapes invisible characters and newlines, so the detector
never sees them. :func:`render_text` hands it the strings themselves, keys included.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable, Iterator, Optional, Set

from pydantic import BaseModel

# Nesting beyond this is read as one string and never rebuilt; it also bounds the recursion.
_MAX_DEPTH = 64


class Unrebuildable(Exception):
    """The value cannot be rebuilt with every string inside it cleaned."""


def plain_text(value: Any) -> str:
    """Every string, key and scalar in *value*, in order and space-joined."""
    return " ".join(_leaves(value, 0, set(), prose=False))


def render_text(value: Any) -> str:
    """What the detector reads: :func:`plain_text`, then the values alone where that differs.

    The second view drops dict keys and ``type`` discriminators, so a phrase split across two fields or two
    MCP text blocks reads as one.
    """
    full = plain_text(value)
    prose = " ".join(_leaves(value, 0, set(), prose=True))
    return full if prose == full else f"{full}\n{prose}"


def _children(value: Any, prose: bool) -> Optional[list]:
    """What *value* contains, or None when it is not a container this module can look into."""
    if isinstance(value, dict):
        if prose:
            return [item for key, item in value.items() if key != "type"]
        return [part for pair in value.items() for part in pair]
    if isinstance(value, (list, tuple, set, frozenset)):
        return list(value)
    if isinstance(value, BaseModel):
        return [value.model_dump()]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return [{f.name: getattr(value, f.name) for f in dataclasses.fields(value)}]
    return None


def _leaves(value: Any, depth: int, path: Set[int], *, prose: bool) -> Iterator[str]:
    if isinstance(value, str):
        yield value
        return
    if isinstance(value, (bytes, bytearray)):
        yield bytes(value).decode("utf-8", errors="replace")
        return
    children = _children(value, prose)
    if children is None or depth >= _MAX_DEPTH or id(value) in path:
        yield str(value)
        return
    path.add(id(value))
    for child in children:
        yield from _leaves(child, depth + 1, path, prose=prose)
    path.discard(id(value))


def clean_structure(value: Any, clean: Callable[[str], str], depth: int = 0) -> Any:
    """*value* rebuilt with *clean* applied to every string, dict keys included.

    Raises :class:`Unrebuildable` for anything it cannot rebuild faithfully: an object of another type,
    nesting past the limit (cycles included), bytes that are not text, or keys that clean to the same key.
    """
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _clean_leaf(value, clean)
    if isinstance(value, (bytes, bytearray)):
        return _clean_bytes(value, clean)
    if depth >= _MAX_DEPTH or not isinstance(value, (dict, list, tuple, set, frozenset)):
        raise Unrebuildable(type(value).__name__)
    if isinstance(value, dict):
        return _clean_dict(value, clean, depth)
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


def _clean_dict(value: dict, clean: Callable[[str], str], depth: int) -> dict:
    cleaned = {clean_structure(k, clean, depth + 1): clean_structure(v, clean, depth + 1) for k, v in value.items()}
    if len(cleaned) != len(value):
        raise Unrebuildable("two keys clean to the same key")
    return cleaned


def replace_structure(value: Any, text: str) -> Any:
    """*text* in place of *value*, in the closest shape its readers expect (MCP tool or resource result)."""
    if isinstance(value, dict):
        if isinstance(value.get("contents"), list):  # MCP resources/read
            return {"contents": [{"uri": "", "text": text}]}
        if isinstance(value.get("content"), list) or "isError" in value:  # MCP tools/call
            shaped: dict = {"content": [{"type": "text", "text": text}]}
            if "isError" in value:
                shaped["isError"] = bool(value["isError"])
            return shaped
        return {"content": text}
    return [text] if isinstance(value, (list, tuple)) else text
