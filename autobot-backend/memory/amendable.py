# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a listed memory shows, and whether its text can be amended (#18167).

Only the verbatim and working-memory stores can be amended. Their list rows carry
the full stored text as ``editable_content``, so an edit starts from the whole text
and never from the cut preview, which would shorten the memory on save.
"""

from typing import Any, Dict

#: The longest text ``PUT /memory/privacy/{store}/{memory_id}`` accepts.
AMEND_MAX_CHARS = 8192
_PREVIEW_CHARS = 300


def listed_text(raw: Any, stored: Any) -> Dict[str, Any]:
    """The text fields of a list row: a preview, and the stored text where an amend can work.

    *raw* is previewed when *stored* is not text. A text longer than an amend accepts is not editable.
    """
    is_text = isinstance(stored, str)
    return {
        "content": str(stored if is_text else raw)[:_PREVIEW_CHARS],
        "editable_content": stored if is_text and 0 < len(stored) <= AMEND_MAX_CHARS else None,
    }
