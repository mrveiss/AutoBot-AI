# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which fact ids a knowledge route may tell its caller about (#16654): one answer for lists, statuses and counts."""

from knowledge.search_filters import caller_reader, request_user_context


async def readable_fact_ids(
    kb, fact_ids: list, current_user, *, stored_only: bool = False, context: tuple | None = None
) -> list:
    """The members of *fact_ids* the caller may read, in their given order; 401 when the caller is unresolvable.

    For anyone but an admin an id that is unreadable and one that is unknown look alike. An admin is told about
    every id, or with *stored_only* about those that have a record. That is not audited: ids carry no content.
    A route that looked the caller up already hands *context* on, so one request has one answer (#24137).
    """
    if caller_reader(current_user).is_admin:
        return await kb.ownership_manager.filter_stored_facts(fact_ids) if stored_only else list(fact_ids)
    if not kb.ownership_manager:
        return []
    return await kb.ownership_manager.filter_accessible_facts(
        fact_ids, *(context or await request_user_context(current_user))
    )
