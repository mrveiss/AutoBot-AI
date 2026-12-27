# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which facts hold a source's own copy of a text (#24057).

The passage of a document, a connected source or a watched file goes, or gets other words, with that source. Were it
to answer for the same words elsewhere, they would go there too. So such a fact is a duplicate only of itself.
"""

from typing import Any, Dict

#: Marks a document stored under a name of its own, which a later version of it is stored under again.
OWN_COPY = "own_copy"

#: The ``source`` of what a watched folder stores.
WATCH_SOURCE = "watch_folder"


def is_own_copy(metadata: Dict[str, Any]) -> bool:
    """True for a named document, a connected source, and every chunk (``chunk_count``) of a document."""
    return any(metadata.get(key) for key in (OWN_COPY, "chunk_count", "source_connector_id"))
