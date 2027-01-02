# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Knowledge Collaboration API - Multi-Level Access Control

Issue #679: Hierarchical knowledge access control system supporting:
- System-wide knowledge (platform-level)
- Organization knowledge (company-wide)
- Group knowledge (team-level)
- User knowledge (private)
- Shared knowledge (explicit sharing)
"""

import asyncio
import functools
from typing import Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from api.knowledge_error_mapping import raise_if_fact_refused
from api.knowledge_readable_ids import readable_fact_ids
from api.schemas_knowledge import (
    KnowledgeAccessInfoResponse,
    KnowledgePermissionsUpdateResponse,
    KnowledgeScopedFactsResponse,
    KnowledgeShareResponse,
    KnowledgeUnshareResponse,
    ShareKnowledgeRequest,
    UpdatePermissionsRequest,
)
from auth_middleware import get_current_user
from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.models.pagination import PaginationParams, apply_pagination
from autobot_shared.redis_utils import decode_redis_value
from knowledge.acl_epoch import bump_acl_epoch
from knowledge.fact_claim import CHANGE_KEYS, share_write
from knowledge.organization_write import require_own_teams, require_writable_organization
from knowledge.ownership import VisibilityLevel
from knowledge.search_filters import (
    authorize_fact_write,
    can_read_fact,
    extract_user_context_from_request,
    fact_not_found,
    parse_fact_metadata,
    request_user_context,
    require_fact_owner,
)
from knowledge.utils import compared_team_id
from knowledge_factory import get_or_create_knowledge_base

logger = get_logger(__name__)

router = APIRouter(prefix="/knowledge/collaboration", tags=["knowledge-collaboration"])


# =============================================================================
# Pydantic Models
# =============================================================================


# =============================================================================
# Private Helpers
# =============================================================================


async def _fetch_facts_from_redis(
    fact_ids: List[str], kb, current_user: Dict, include_title_only: bool = False, context: tuple | None = None
) -> List[Dict]:
    """The stored facts, each checked again on the record that is returned (#1088, #16654)."""
    facts = []
    context = context or await request_user_context(current_user)  # once per request (#24137)
    for fact_id in fact_ids:
        fact_data = await kb.redis().hgetall(f"fact:{fact_id}")
        if fact_data:
            content = fact_data.get(b"content") or fact_data.get("content")
            metadata_raw = fact_data.get(b"metadata") or fact_data.get("metadata")

            content = decode_redis_value(content)
            metadata_raw = decode_redis_value(metadata_raw)

            metadata = parse_fact_metadata(fact_id, metadata_raw) if metadata_raw else {}
            if not await can_read_fact(kb.ownership_manager, fact_id, metadata, current_user, context=context):
                continue  # it changed since the list was made

            entry: Dict = {
                "id": fact_id,
                "content": content,
                "metadata": metadata,
                "title": metadata.get("title", "Untitled"),
            }
            if not include_title_only:
                entry["visibility"] = metadata.get("visibility", VisibilityLevel.PRIVATE)
            facts.append(entry)
    return facts


async def _title_page(indexed: List[str], kb, current_user: Dict, context: tuple, pagination) -> Dict:
    """The page of *indexed* the caller may read, titles only, under one look-up of the caller (#24137)."""
    readable = await readable_fact_ids(kb, indexed, current_user, stored_only=True, context=context)
    page = apply_pagination(readable, pagination)
    facts = await _fetch_facts_from_redis(page, kb, current_user, include_title_only=True, context=context)
    return {"facts": facts, "count": len(facts)}


async def _fetch_and_verify_owner(fact_id: str, kb, current_user) -> Dict:
    """Helper for update_knowledge_permissions. Ref: #1088, #18220."""
    metadata = await _fetch_fact_metadata(fact_id, kb.redis())
    await require_fact_owner(
        kb.ownership_manager, fact_id, metadata, current_user, "Only the owner can update permissions"
    )
    return metadata


def _apply_visibility_to_metadata(
    metadata: Dict,
    permissions_request: "UpdatePermissionsRequest",
    user_org_id: str | None,
    caller_role: str | None = None,
) -> Dict:
    """Helper for update_knowledge_permissions (#1088); SYSTEM/PUBLIC are admin-only (#16663).

    ORGANIZATION means the caller's own when none is named; the route checks a named one (#24050).
    """
    platform_wide = (VisibilityLevel.SYSTEM, VisibilityLevel.PUBLIC)
    if permissions_request.visibility in platform_wide and not is_admin_role(caller_role):
        raise HTTPException(status_code=403, detail="Only admins can make knowledge visible to every signed-in user")
    if permissions_request.visibility == VisibilityLevel.ORGANIZATION and not permissions_request.organization_id:
        if not user_org_id:
            raise HTTPException(
                status_code=403, detail="Cannot create organization knowledge without organization membership"
            )
        permissions_request.organization_id = user_org_id

    metadata["visibility"] = permissions_request.visibility
    metadata["organization_id"] = permissions_request.organization_id
    metadata["group_ids"] = permissions_request.group_ids or []
    return metadata


async def _write_fact_metadata(kb, fact_id: str, metadata: Dict) -> None:
    """Write through update_fact: durable row, Redis, ChromaDB and the ownership indexes together (#16663).

    A bare ``hset`` left the durable row and ChromaDB -- whose metadata the search pre-filter
    reads -- on the old visibility and sharing.
    """
    changed = {key: metadata[key] for key in CHANGE_KEYS if key in metadata}  # only who may read it (#24316)
    result = await kb.update_fact(fact_id=fact_id, metadata=changed)
    raise_if_fact_refused(result)  # 503, not 500, when the claim store fails here
    if result.get("status") != "success":
        # ``search_stale`` marks update_fact's own fixed text; any other message stays hidden
        detail = result["message"] if result.get("search_stale") else "Failed to update the fact's permissions"
        raise HTTPException(status_code=500, detail=detail)


async def _fetch_fact_metadata(fact_id: str, redis) -> Dict:
    """Fetch and decode a fact's metadata hash from Redis. Ref: #1088."""
    fact_data = await redis.hget(f"fact:{fact_id}", "metadata")
    if not fact_data:
        raise fact_not_found()
    fact_data = decode_redis_value(fact_data)
    return parse_fact_metadata(fact_id, fact_data)  # #18220: non-object or malformed reads as unreadable


def _build_access_response(fact_id: str, metadata: Dict, user_id: str) -> Dict:
    """Build the access-info response dict for a fact. Ref: #1088."""
    is_owner = metadata.get("owner_id") == user_id
    return {
        "fact_id": fact_id,
        "owner_id": metadata.get("owner_id"),
        "visibility": metadata.get("visibility", VisibilityLevel.PRIVATE),
        "organization_id": metadata.get("organization_id"),
        "group_ids": metadata.get("group_ids", []),
        "shared_with": metadata.get("shared_with", []),
        "can_edit": is_owner,
        "can_share": is_owner,
        "can_delete": is_owner,
        "has_access": True,
    }


async def _authorize_share_write(fact_id: str, kb, current_user) -> Dict:
    """Metadata of a fact the caller may share/unshare: its owner or an admin (#18795).

    404 when the caller cannot read the fact, 403 for a reader who may not write it.
    """
    fact = await authorize_fact_write(kb, fact_id, current_user)
    metadata = fact.get("metadata")  # a non-object was already warned about by authorize_fact_write
    return metadata if isinstance(metadata, dict) else {}


async def _unshare_fact_by_entity(
    fact_id: str, entity_id: str, entity_type: str, metadata: Dict, ownership_manager
) -> Dict:
    """Dispatch unshare_fact for user or group entity. Helper for unshare_knowledge. Ref: #1088."""
    if entity_type == "user":
        return await ownership_manager.unshare_fact(fact_id=fact_id, user_ids=[entity_id], fact_metadata=metadata)
    return await ownership_manager.unshare_fact(fact_id=fact_id, group_ids=[entity_id], fact_metadata=metadata)


# =============================================================================
# Endpoints - Scope-Based Retrieval
# =============================================================================


@router.get("/facts", response_model=KnowledgeScopedFactsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_knowledge_by_scope",
    error_code_prefix="KNOWLEDGE_COLLABORATION",
)
async def get_knowledge_by_scope(
    request: Request,
    current_user: Dict = Depends(get_current_user),
    scope: VisibilityLevel | None = Query(default=None, description="Filter by visibility scope"),
    pagination: PaginationParams = Depends(),
):
    """Get knowledge facts filtered by scope.

    Issue #679: Returns facts accessible to the current user based on scope.

    Args:
        scope: Optional scope filter (system/organization/group/private/shared)
        pagination: Limit and offset for result pagination

    Returns:
        List of accessible knowledge facts
    """
    kb = await get_or_create_knowledge_base(request.app, force_refresh=False)
    if kb is None or not kb.ownership_manager:
        raise HTTPException(status_code=503, detail="Knowledge base not available")

    try:
        manager = kb.ownership_manager
        is_admin = is_admin_role(current_user.get("role"))  # an admin reads any fact filed under these scopes
        list_facts = manager.get_indexed_facts if is_admin else manager.get_all_accessible_facts
        context = await request_user_context(current_user)
        fact_ids = await list_facts(*context)
        if scope or is_admin:  # an index may name a fact whose record is gone
            fact_ids = await manager.filter_stored_facts(fact_ids, scope)
        page = apply_pagination(fact_ids, pagination)
        facts = await _fetch_facts_from_redis(page, kb, current_user, include_title_only=False, context=context)

        return {"facts": facts, "count": len(facts), "total": len(fact_ids)}

    except Exception as e:
        logger.error("Error retrieving scoped knowledge: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/facts/organization/{organization_id}", response_model=KnowledgeScopedFactsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_organization_knowledge",
    error_code_prefix="KNOWLEDGE_COLLABORATION",
)
async def get_organization_knowledge(
    organization_id: str,
    request: Request,
    current_user: Dict = Depends(get_current_user),
    pagination: PaginationParams = Depends(),
):
    """Get all knowledge facts for an organization.

    Issue #679: Organization-level knowledge access.

    Args:
        organization_id: Organization UUID
        pagination: Limit and offset for result pagination

    Returns:
        List of organization knowledge facts

    Raises:
        403: If user is not a member of the organization
    """
    kb = await get_or_create_knowledge_base(request.app, force_refresh=False)
    if kb is None or not kb.ownership_manager:
        raise HTTPException(status_code=503, detail="Knowledge base not available")

    # Verify user belongs to organization
    _, user_org_id, _ = extract_user_context_from_request(current_user)
    if user_org_id != organization_id:
        raise HTTPException(status_code=403, detail="Not authorized to access this organization's knowledge")

    try:
        context = await request_user_context(current_user)
        indexed = await kb.ownership_manager.get_organization_facts(organization_id=organization_id)
        return await _title_page(indexed, kb, current_user, context, pagination)

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error retrieving organization knowledge: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/facts/group/{group_id}", response_model=KnowledgeScopedFactsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_group_knowledge",
    error_code_prefix="KNOWLEDGE_COLLABORATION",
)
async def get_group_knowledge(
    group_id: str,
    request: Request,
    current_user: Dict = Depends(get_current_user),
    pagination: PaginationParams = Depends(),
):
    """Get all knowledge facts for a group/team.

    Issue #679: Group-level knowledge access.

    Args:
        group_id: Group/Team UUID
        pagination: Limit and offset for result pagination

    Returns:
        List of group knowledge facts

    Raises:
        403: If user is not a member of the group
    """
    kb = await get_or_create_knowledge_base(request.app, force_refresh=False)
    if kb is None or not kb.ownership_manager:
        raise HTTPException(status_code=503, detail="Knowledge base not available")

    # Verify user is a member of the group
    context = await request_user_context(current_user)
    group_id = compared_team_id(group_id)
    if group_id not in context[2]:
        raise HTTPException(status_code=403, detail="Not authorized to access this group's knowledge")

    try:
        indexed = await kb.ownership_manager.get_group_facts(group_id=group_id)
        return await _title_page(indexed, kb, current_user, context, pagination)

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error retrieving group knowledge: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


# =============================================================================
# Endpoints - Sharing and Permissions
# =============================================================================


@router.post("/facts/{fact_id}/share", response_model=KnowledgeShareResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="share_knowledge",
    error_code_prefix="KNOWLEDGE_COLLABORATION",
)
async def share_knowledge(
    fact_id: str,
    share_request: ShareKnowledgeRequest,
    request: Request,
    current_user: Dict = Depends(get_current_user),
):
    """Share a knowledge fact with users or groups.

    Issue #679: Multi-entity sharing support.

    Args:
        fact_id: Fact ID to share
        share_request: Users and/or groups to share with

    Returns:
        Updated fact metadata

    Raises:
        403: If the caller can read the fact but is neither its owner nor an admin
        404: If the fact is absent or the caller cannot read it
        409: If another change to the fact is running; the body carries the current lists
        503: If changes cannot be coordinated; nothing was changed
    """
    kb = await get_or_create_knowledge_base(request.app, force_refresh=False)
    if kb is None or not kb.ownership_manager:
        raise HTTPException(status_code=503, detail="Knowledge base not available")

    try:
        _, user_org_id, _ = extract_user_context_from_request(current_user)
        authorize = functools.partial(_authorize_share_write, fact_id, kb, current_user)
        async with share_write(fact_id, authorize) as metadata:
            await require_own_teams(share_request.group_ids, user_org_id)
            updated_metadata = await kb.ownership_manager.share_fact(
                fact_id=fact_id,
                user_ids=share_request.user_ids,
                group_ids=share_request.group_ids,
                fact_metadata=metadata,
            )
            await _write_fact_metadata(kb, fact_id, updated_metadata)

        logger.info(
            "Shared fact %s with %d users and %d groups",
            fact_id,
            len(share_request.user_ids or []),
            len(share_request.group_ids or []),
        )

        return {
            "success": True,
            "fact_id": fact_id,
            "visibility": updated_metadata.get("visibility"),
            "shared_with": updated_metadata.get("shared_with", []),
            "group_ids": updated_metadata.get("group_ids", []),
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error sharing knowledge: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.delete("/facts/{fact_id}/share/{entity_id}", response_model=KnowledgeUnshareResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="unshare_knowledge",
    error_code_prefix="KNOWLEDGE_COLLABORATION",
)
async def unshare_knowledge(
    fact_id: str,
    entity_id: str,
    request: Request,
    current_user: Dict = Depends(get_current_user),
    entity_type: str = Query(..., pattern=r"^(user|group)\z"),
):
    """Revoke access to a knowledge fact from a user or group.

    Issue #679: Granular unsharing support.

    Args:
        fact_id: Fact ID
        entity_id: User ID or Group ID to revoke access from
        entity_type: "user" or "group"

    Returns:
        Updated fact metadata

    Raises:
        403: If the caller can read the fact but is neither its owner nor an admin
        404: If the fact is absent or the caller cannot read it
        409: If another change to the fact is running; the body carries the current lists
        503: If changes cannot be coordinated; nothing was changed
    """
    kb = await get_or_create_knowledge_base(request.app, force_refresh=False)
    if kb is None or not kb.ownership_manager:
        raise HTTPException(status_code=503, detail="Knowledge base not available")

    try:
        user_id, _, _ = extract_user_context_from_request(current_user)
        authorize = functools.partial(_authorize_share_write, fact_id, kb, current_user)
        async with share_write(fact_id, authorize) as metadata:
            updated_metadata = await _unshare_fact_by_entity(
                fact_id, entity_id, entity_type, metadata, kb.ownership_manager
            )
            try:
                await _write_fact_metadata(kb, fact_id, updated_metadata)
            finally:  # also when saved with search behind (#24338). #16664: unshare_fact bumped before the write; a
                # search in between cached the old metadata under the revoked principal's new-epoch key: orphan it.
                await asyncio.to_thread(bump_acl_epoch, kb.ownership_manager.redis_client)

        logger.info("Unshared fact %s from %s %s", fact_id, entity_type, entity_id)

        return {
            "success": True,
            "fact_id": fact_id,
            "visibility": updated_metadata.get("visibility"),
            "shared_with": updated_metadata.get("shared_with", []),
            "group_ids": updated_metadata.get("group_ids", []),
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error unsharing knowledge: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.put("/facts/{fact_id}/permissions", response_model=KnowledgePermissionsUpdateResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="update_knowledge_permissions",
    error_code_prefix="KNOWLEDGE_COLLABORATION",
)
async def update_knowledge_permissions(
    fact_id: str,
    permissions_request: UpdatePermissionsRequest,
    request: Request,
    current_user: Dict = Depends(get_current_user),
):
    """Update knowledge fact permissions and visibility.

    Issue #679: Change scope level (private/group/organization/system).

    Args:
        fact_id: Fact ID
        permissions_request: New permissions settings

    Returns:
        Updated fact metadata

    Raises:
        403: If user is not the owner or lacks permissions
        404: If fact not found
        409: If another change to the fact is running; the body carries the current lists
        503: If changes cannot be coordinated; nothing was changed
    """
    kb = await get_or_create_knowledge_base(request.app, force_refresh=False)
    if kb is None or not kb.ownership_manager:
        raise HTTPException(status_code=503, detail="Knowledge base not available")

    try:
        # Fetch metadata and verify the caller is the owner
        user_id, user_org_id, _ = extract_user_context_from_request(current_user)
        authorize = functools.partial(_fetch_and_verify_owner, fact_id, kb, current_user)
        async with share_write(fact_id, authorize) as metadata:
            await require_own_teams(permissions_request.group_ids, user_org_id)

            # Apply visibility changes, and the org-level and admin-only guards, to metadata dict
            old_visibility = metadata.get("visibility")
            await kb.ownership_manager.drop_lists_not_in_force(fact_id, metadata)  # by the previous visibility
            metadata = _apply_visibility_to_metadata(
                metadata, permissions_request, user_org_id, current_user.get("role")
            )
            await require_writable_organization(current_user, metadata["organization_id"])  # #24050
            await _write_fact_metadata(kb, fact_id, metadata)
        logger.info("Updated fact %s permissions: %s -> %s", fact_id, old_visibility, permissions_request.visibility)

        return {
            "success": True,
            "fact_id": fact_id,
            "visibility": metadata.get("visibility"),
            "organization_id": metadata.get("organization_id"),
            "group_ids": metadata.get("group_ids", []),
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error updating knowledge permissions: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/facts/{fact_id}/access", response_model=KnowledgeAccessInfoResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_knowledge_access_info",
    error_code_prefix="KNOWLEDGE_COLLABORATION",
)
async def get_knowledge_access_info(fact_id: str, request: Request, current_user: Dict = Depends(get_current_user)):
    """Get access information for a knowledge fact.

    Issue #679: Returns who has access and what permissions they have.

    Args:
        fact_id: Fact ID

    Returns:
        Access information including visibility, shared users/groups, and user permissions

    Raises:
        404: If fact not found
    """
    kb = await get_or_create_knowledge_base(request.app, force_refresh=False)
    if kb is None or not kb.ownership_manager:
        raise HTTPException(status_code=503, detail="Knowledge base not available")

    try:
        metadata = await _fetch_fact_metadata(fact_id, kb.redis())
        user_id, user_org_id, user_group_ids = extract_user_context_from_request(current_user)

        has_access = await can_read_fact(kb.ownership_manager, fact_id, metadata, current_user)  # #16662, #18184
        if not has_access:
            raise fact_not_found()  # #18220: a non-reader cannot tell this from a missing fact

        return _build_access_response(fact_id, metadata, user_id)

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Error getting knowledge access info: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")
