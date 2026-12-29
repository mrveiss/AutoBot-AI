# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a file type declares, and the check it has to pass (#23845).

The declaration only says what a type is and how its bytes are read. Size limits, the filename policy, content
sniffing, archive checks, HTML sanitising and redaction stay with the base and are applied around the reader.
A type in one of :data:`TEXT_CATEGORIES` is decoded by the base itself, in the way its category says.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from autobot_shared.plugin_sdk.contracts import takes
from autobot_shared.security.upload_filename_policy import is_safe_file

#: Plain text, structured data (JSON) and markup (HTML): the base reads these itself.
TEXT_CATEGORIES = frozenset({"text", "data", "markup"})
CATEGORIES = TEXT_CATEGORIES | {"document", "spreadsheet", "presentation", "drawing"}

_MEDIA_TYPE = re.compile(r"[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*")


@dataclass(frozen=True)
class FileType:
    """One file type.

    ``read(raw, filename)`` returns an ``ExtractedDocument``. ``parse(path, metadata)`` returns text and adds
    counts to *metadata*; the document parser uses it for a file on disk. ``layout(extracted)`` is set by a
    reader that returns page or table structure, and writes it out as text.
    """

    name: str
    extensions: tuple[str, ...]
    media_types: tuple[str, ...]
    category: str
    read: Callable[[bytes, str], Any]
    parse: Callable[[Path, dict[str, Any]], str] | None = None
    upload_extensions: tuple[str, ...] = ()
    layout: Callable[[Any], str] | None = None


def _is_extension(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(".") and len(value) > 1 and value == value.lower()


def is_media_type(value: Any) -> bool:
    """A lower-case ``type/subtype``, without parameters."""
    return isinstance(value, str) and _MEDIA_TYPE.fullmatch(value) is not None


def _claims_refusal(file_type: FileType) -> str | None:
    media = file_type.media_types
    if not isinstance(media, tuple) or not media or not all(is_media_type(m) for m in media):
        return "needs a tuple of lower-case type/subtype media types"
    if not isinstance(file_type.extensions, tuple) or not isinstance(file_type.upload_extensions, tuple):
        return "needs its extensions as tuples"
    if not file_type.extensions or not all(_is_extension(e) for e in file_type.extensions):
        return "needs lower-case extensions that start with a dot"
    if not all(e in file_type.extensions for e in file_type.upload_extensions):
        return "accepts an upload extension it does not declare"
    unsafe = [e for e in file_type.extensions if not is_safe_file(f"file{e}", frozenset({e}))]
    return f"declares {unsafe[0]}, which the filename policy refuses" if unsafe else None


def file_type_refusal(value: Any) -> str | None:
    """Why *value* is not a usable file type, or None."""
    if not isinstance(value, FileType):
        return "is not a FileType"
    if not isinstance(value.name, str) or not value.name or value.name != value.name.lower():
        return "needs a lower-case name"
    if not isinstance(value.category, str) or value.category not in CATEGORIES:
        return f"has the unknown category {value.category!r}"
    refusal = _claims_refusal(value) or takes(value.read, 2, coroutine=False)
    if refusal:
        return refusal
    if value.parse is not None and takes(value.parse, 2, coroutine=False):
        return "has a parse that does not take a path and a metadata dict"
    if value.layout is not None and takes(value.layout, 1, coroutine=False):
        return "has a layout that does not take the extracted document"
    return None
