# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which fact ids a knowledge route may tell its caller about (#16654).

For routes that answer with ids, statuses or counts and no fact content. An admin is told about every id.
Anyone else is told about the facts they may read; an id that is unreadable and one that is unknown look alike.
"""

from knowledge.search_filters import caller_reader
from knowledge.summary_visibility import visible_by_source


async def readable_fact_ids(kb, fact_ids: list, current_user) -> list:
    """The members of *fact_ids* the caller may read, in their given order; 401 when the caller is unresolvable.

    Its routes answer with ids, statuses and counts, never fact content, so an admin's call is not audited.
    """
    reader = caller_reader(current_user)
    if reader.is_admin:
        return list(fact_ids)
    items = [{"id": str(fact_id)} for fact_id in fact_ids]
    kept = await visible_by_source(items, kb, reader, lambda item: item["id"])
    allowed = {item["id"] for item in kept}
    return [fact_id for fact_id in fact_ids if str(fact_id) in allowed]
