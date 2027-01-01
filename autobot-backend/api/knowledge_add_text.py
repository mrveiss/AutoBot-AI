# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The fields of an ``add_text`` request and the metadata they make (#1088), used by ``api.knowledge``."""

from autobot_shared.logging_manager import get_logger
from constants.threshold_constants import CategoryDefaults
from knowledge.entry_access import default_visibility, refuse_contradictory_access

logger = get_logger(__name__)


def _extract_add_text_fields(request: dict) -> tuple:
    """Helper for add_text_to_knowledge. Ref: #1088.

    Extracts and validates all request fields for the add_text endpoint.
    Raises ValueError when the text field is empty, and a 400 when access level and visibility contradict (#24012).

    Returns:
        Tuple of (text, title, source, category, access_level,
                  visibility, owner_id, organization_id, group_ids, shared_with,
                  board_id)
    """
    text = request.get("text", "")
    title = request.get("title", "")
    source = request.get("source", "manual")
    category = request.get("category", CategoryDefaults.GENERAL)
    # Issue #685: hierarchical access fields
    access_level = request.get("access_level", "user")
    visibility = request.get("visibility") or default_visibility(access_level)
    owner_id = request.get("owner_id")
    organization_id = request.get("organization_id")
    group_ids = request.get("group_ids", [])
    shared_with = request.get("shared_with", [])
    # Issue #3242: board scoping
    board_id = request.get("board_id")
    if not text:
        raise ValueError("Text content is required")
    refuse_contradictory_access(access_level, visibility)
    logger.info(
        "Adding text to knowledge: title='%s', source='%s', " "access_level='%s', visibility='%s', length=%d",
        title,
        source,
        access_level,
        visibility,
        len(text),
    )
    return (
        text,
        title,
        source,
        category,
        access_level,
        visibility,
        owner_id,
        organization_id,
        group_ids,
        shared_with,
        board_id,
    )


def _build_ownership_metadata(
    title: str,
    source: str,
    category: str,
    access_level: str,
    visibility: str,
    owner_id,
    organization_id,
    group_ids: list,
    shared_with: list,
    board_id: str | None = None,
) -> dict:
    """Helper for add_text_to_knowledge. Ref: #1088.

    Builds the metadata dict including optional ownership fields.
    Only non-empty/non-falsy ownership fields are included.

    Returns:
        Metadata dictionary ready to pass to store_fact.
    """
    metadata = {
        "title": title,
        "source": source,
        "category": category,
        "access_level": access_level,
        "visibility": visibility,
    }
    if owner_id:
        metadata["owner_id"] = owner_id
    if organization_id:
        metadata["organization_id"] = organization_id
    if group_ids:
        metadata["group_ids"] = group_ids
    if shared_with:
        metadata["shared_with"] = shared_with
    # Issue #3242: board scoping — only store when non-global
    if board_id and board_id != "__global__":
        metadata["board_id"] = board_id
    return metadata
