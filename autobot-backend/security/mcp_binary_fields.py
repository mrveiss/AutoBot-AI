# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The binary fields of an MCP result: data that is not text to be read (#23752).

A field is binary by its place: the ``data`` of an image or audio part and the ``blob`` of a resource, as the
protocol puts them, or a field one of our own bridge tools is listed with in :data:`_OWN_FIELDS`. Its value is
treated as binary only when it is strict base64 whose first decoded bytes are a known format that agrees with the
declared MIME type. Anything else there is text like any other; so is SVG, which has no entry.

The content check leaves such a value out (the MCP client), and the places that turn a result into text a model
reads replace it (:func:`without_binary`), so the bytes are never read as words.
"""

from __future__ import annotations

import base64
import re
from typing import Any, Iterator

from autobot_shared.env_utils import env_int_clamped

#: The most base64 characters of binary data one result may carry; more is withheld whole.
BINARY_MAX_CHARS = env_int_clamped("AUTOBOT_MCP_BINARY_MAX_CHARS", 20_000_000, min_v=1_000, max_v=100_000_000)
#: The most text of one server answer that the content check reads. Longer text is withheld whole, never cut.
SCREEN_MAX_CHARS = env_int_clamped("AUTOBOT_MCP_SCREEN_MAX_CHARS", 200_000, min_v=1_000, max_v=4_000_000)
#: The longest line a server's pipe may send: the binary data, and the checked text at JSON's six bytes a character.
LINE_LIMIT_BYTES = BINARY_MAX_CHARS + 6 * SCREEN_MAX_CHARS
#: ``(bridge, tool)`` to the field and the field that declares its format, for our tools that return no content part.
_OWN_FIELDS = {
    ("browser_mcp", "screenshot"): ("base64_image", "mime_type"),
    ("filesystem_mcp", "read_media_file"): ("base64_data", "mime_type"),
    ("vnc_mcp", "desktop_screenshot"): ("image_data", "format"),
    ("vnc_mcp", "desktop_observe_state"): ("screenshot", "screenshot_format"),
}
_BASE64_RE = re.compile(r"[A-Za-z0-9+/]+={0,2}")
_HEAD_CHARS = 32  # base64 characters decoded to name the format: 24 bytes
#: Where each kind of answer holds its parts.
_PARTS_KEY = {"tool output": "content", "resource": "contents", "prompt": "messages"}

Path = tuple[Any, ...]


def _formats(head: bytes) -> tuple[str, ...]:
    """The MIME types that agree with a file starting with *head*."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ("image/png",)
    if head.startswith(b"\xff\xd8\xff"):
        return ("image/jpeg",)
    if head.startswith((b"GIF87a", b"GIF89a")):
        return ("image/gif",)
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return ("image/webp",)
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return ("audio/wav", "audio/x-wav", "audio/wave")
    if head.startswith((b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")):
        return ("audio/mpeg", "audio/mp3")
    if head.startswith(b"OggS"):
        return ("audio/ogg",)
    if head.startswith(b"fLaC"):
        return ("audio/flac", "audio/x-flac")
    return ()


def is_binary(data: Any, mime: Any) -> bool:
    """Whether *data* is strict base64 of the known format *mime* declares. A short name (``png``) is an image."""
    if not isinstance(data, str) or not isinstance(mime, str) or len(data) % 4 or not _BASE64_RE.fullmatch(data):
        return False
    declared = mime.lower() if "/" in mime else f"image/{mime.lower()}"
    return declared in _formats(base64.b64decode(data[:_HEAD_CHARS]))


def _part_fields(part: Any, path: Path) -> Iterator[tuple[Path, Any, Any]]:
    """The binary field of one content part, as ``(path, value, declared format)``."""
    if not isinstance(part, dict):
        return
    if part.get("type") in ("image", "audio"):
        yield (*path, "data"), part.get("data"), part.get("mimeType")
    elif part.get("type") == "resource" and isinstance(resource := part.get("resource"), dict):
        yield (*path, "resource", "blob"), resource.get("blob"), resource.get("mimeType")


def _protocol_fields(result: dict, what: str) -> Iterator[tuple[Path, Any, Any]]:
    key = _PARTS_KEY.get(what)
    parts = result.get(key) if key else None
    for index, part in enumerate(parts if isinstance(parts, list) else []):
        if what == "resource" and isinstance(part, dict):
            yield (key, index, "blob"), part.get("blob"), part.get("mimeType")
        elif what == "prompt" and isinstance(part, dict):
            yield from _part_fields(part.get("content"), (key, index, "content"))
        elif what == "tool output":
            yield from _part_fields(part, (key, index))


def binary_fields(result: Any, *, what: str = "tool output", bridge: str = "", tool: str = "") -> dict[Path, str]:
    """``{path: data}`` of every binary value *result* carries where one belongs."""
    if not isinstance(result, dict):
        return {}
    found = list(_protocol_fields(result, what))
    if own := _OWN_FIELDS.get((bridge, tool)) if what == "tool output" else None:
        found.append(((own[0],), result.get(own[0]), result.get(own[1])))
    return {path: data for path, data, mime in found if is_binary(data, mime)}


def with_values(value: Any, values: dict[Path, Any]) -> Any:
    """A copy of *value* with each path of *values* set; a path *value* no longer has is left alone."""
    for path, new in values.items():
        value = _set(value, path, new)
    return value


def _set(value: Any, path: Path, new: Any) -> Any:
    key, rest = path[0], path[1:]
    if not (isinstance(value, dict) and key in value) and not (isinstance(value, list) and key < len(value)):
        return value
    copy = value.copy()
    copy[key] = _set(copy[key], rest, new) if rest else new
    return copy


def without_binary(result: Any, bridge: str = "", tool: str = "") -> Any:
    """*result* with each binary value replaced by what it was, for a place that turns it into text."""
    found = binary_fields(result, bridge=bridge, tool=tool)
    return with_values(result, {p: f"[binary data, {len(d)} base64 characters, not shown]" for p, d in found.items()})


def largest_part(result: Any) -> str:
    """``content[1]``: the protocol part of *result* that holds the most text, or nothing. No server text in it."""
    for key in _PARTS_KEY.values():
        parts = result.get(key) if isinstance(result, dict) else None
        if isinstance(parts, list) and parts:
            return f"{key}[{max(range(len(parts)), key=lambda i: len(str(parts[i])))}]"
    return ""
