# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who owns a fact a connector stores, and under which id (#16693, #18122).

A sync is system work: unclaimed content is a shared document. A crawl a person asked for runs inside their
write scope: it is theirs and private, whatever their role, since the request names no owner or reach.
"""

import hashlib
from typing import Any, Dict

from knowledge.ingestion_visibility import stamp_if_document
from knowledge.ownership import VisibilityLevel
from knowledge.write_scope import current_caller_write


def claim_for_writer(metadata: Dict[str, Any], source_id: str) -> str:
    """Stamp *metadata* for storage and return the fact id to store it under.

    A caller's id is their own: *source_id* is derived from the URL, so sharing it would let one person's
    crawl overwrite, and take over, the fact a sync or another person stored for the same page.
    """
    caller = current_caller_write()
    if caller is None:
        stamp_if_document(metadata)
        return source_id
    metadata.update(owner_id=caller.user_id, visibility=VisibilityLevel.PRIVATE.value)
    if caller.org_id:
        metadata["organization_id"] = caller.org_id
    return hashlib.sha256(f"{caller.user_id}:{source_id}".encode("utf-8")).hexdigest()[:32]
