# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a listed memory shows, and whether its text can be amended (#18167).

Only the verbatim and working-memory stores can be amended. A row says so with
``editable``. Where the stored text is longer than the preview it also carries
``editable_content``, so an edit starts from the whole text and never from the cut
preview, which would shorten the memory on save. Both are for the caller's own
memories only: see ``preview_only``.
"""

from typing import Any, Dict, List

#: The longest text ``PUT /memory/privacy/{store}/{memory_id}`` accepts.
AMEND_MAX_CHARS = 8192
_PREVIEW_CHARS = 300


def listed_text(raw: Any, stored: Any) -> Dict[str, Any]:
    """The text fields of a list row: a preview, and the stored text where an amend needs it.

    *raw* is previewed when *stored* is not text. A text longer than an amend accepts is not editable.
    """
    is_text = isinstance(stored, str)
    editable = is_text and 0 < len(stored) <= AMEND_MAX_CHARS
    fields = {"content": str(stored if is_text else raw)[:_PREVIEW_CHARS], "editable": editable}
    if editable and len(stored) > _PREVIEW_CHARS:
        fields["editable_content"] = stored
    return fields


def preview_only(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The rows as shown for another person's memories: the preview alone, nothing to edit."""
    return [{k: v for k, v in item.items() if k not in ("editable", "editable_content")} for item in items]


def general_row(entry: Any) -> Dict[str, Any]:
    """Shape one general memory row as a transparency item."""
    category = entry.category.value if hasattr(entry.category, "value") else str(entry.category)
    return {
        "memory_id": str(entry.id),
        "store": "general",
        "content": entry.content,
        # Splat metadata FIRST: a metadata key named "category" or
        # "reference_path" must not overwrite the real provenance.
        "provenance": {
            **(entry.metadata or {}),
            "category": category,
            "reference_path": entry.reference_path or "",
        },
        "timestamp": entry.timestamp.isoformat() if entry.timestamp else "",
    }
