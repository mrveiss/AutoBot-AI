# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Knowledge Ownership and Access Control Module

Manages user ownership, visibility, and sharing for knowledge base facts.
Provides Redis index management and access control checking.

Issue #688: User ownership model for chat-derived knowledge
"""

import asyncio
import json
from enum import Enum
from typing import AsyncIterator, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.scoping import Principal, ResourceDescriptor, ScopeLevel, is_visible
from knowledge.acl_epoch import bump_acl_epoch
from knowledge.utils import compared_team_id, decode_id_list, lists_not_in_force

logger = get_logger(__name__)

_METADATA_BATCH = 500  # facts whose stored metadata is read in one round trip


class AccessLevel(str, Enum):
    """Access level types for knowledge classification.

    Issue #685: Hierarchical knowledge categorization.
    No member name is one of ``ScopeLevel``'s: ``access_level`` is not ``visibility`` (#16687).
    The values are the stored ones.
    """

    AUTOBOT = "autobot"  # Platform documentation (available to all authenticated users)
    GENERAL = "general"  # Public knowledge (no auth required, org-wide shared)
    CAPABILITY_DOC = "system"  # System capability documentation (scoped by visibility)
    USER_CONTENT = "user"  # User-created content (scoped by visibility, default)


# Deprecated alias (#11290): VisibilityLevel is now the canonical
# autobot_shared.scoping.ScopeLevel. Kept so existing imports keep working;
# new code should import ScopeLevel directly. Stored knowledge visibility
# metadata values (private/shared/group/organization/system/public) are
# unchanged — the canonical enum carries the same .value strings.
VisibilityLevel = ScopeLevel


class FactSourceType(str, Enum):
    """Source type for fact creation."""

    CHAT = "chat"  # Created from chat conversation
    MANUAL = "manual"  # Manually created by user
    IMPORT = "import"  # Imported from external source
    SYSTEM = "system"  # System-generated fact


class KnowledgeOwnership:
    """
    Manages ownership and access control for knowledge base facts.

    Maintains Redis indexes for efficient user-based queries:
    - user:kb:facts:{user_id} -> Set of fact IDs owned by user
    - user:kb:shared:{user_id} -> Set of fact IDs shared with user
    - kb:category:chat_knowledge -> Set of all chat-derived facts
    """

    def __init__(self, redis_client):
        """Initialize ownership manager with Redis client.

        Args:
            redis_client: Redis client instance (sync)
        """
        self.redis_client = redis_client
        logger.info("KnowledgeOwnership initialized")

    async def _set_owner_indexes(
        self,
        fact_id: str,
        owner_id: str,
        visibility: str,
        source_type: str,
        organization_id: str | None,
        group_ids: List[str],
        shared_with: List[str],
    ) -> None:
        """Helper for set_owner. Ref: #1088.

        Writes all Redis index entries for a newly owned fact.
        """
        # Add to owner's facts index
        await asyncio.to_thread(self.redis_client.sadd, f"user:kb:facts:{owner_id}", fact_id)

        # Add to chat_knowledge category if source is chat
        if source_type == FactSourceType.CHAT:
            await asyncio.to_thread(self.redis_client.sadd, "kb:category:chat_knowledge", fact_id)

        # Add to organization index
        if organization_id:
            await asyncio.to_thread(self.redis_client.sadd, f"org:kb:facts:{organization_id}", fact_id)

        # Each list is indexed only where it is in force (#24137)
        if visibility in (VisibilityLevel.SHARED, VisibilityLevel.GROUP):
            for group_id in group_ids:
                await asyncio.to_thread(self.redis_client.sadd, f"group:kb:facts:{group_id}", fact_id)
        if visibility == VisibilityLevel.SHARED:
            for user_id in shared_with:
                await asyncio.to_thread(self.redis_client.sadd, f"user:kb:shared:{user_id}", fact_id)

        # Add to system-wide index
        if visibility == VisibilityLevel.SYSTEM:
            await asyncio.to_thread(self.redis_client.sadd, "kb:system:facts", fact_id)

    async def set_owner(
        self,
        fact_id: str,
        owner_id: str,
        visibility: str = VisibilityLevel.PRIVATE,
        source_type: str = FactSourceType.MANUAL,
        shared_with: List[str] | None = None,
        organization_id: str | None = None,
        group_ids: List[str] | None = None,
        access_level: str = AccessLevel.USER_CONTENT,
    ) -> None:
        """Set ownership metadata and update Redis indexes.

        Issue #679: Extended with organization and group support.
        Issue #685: Added access_level for hierarchical knowledge types.

        Args:
            fact_id: Fact ID
            owner_id: User ID of the owner
            visibility: Visibility level (private/shared/group/organization/system)
            source_type: Source type (chat/manual/import/system)
            shared_with: Optional list of user IDs to share with
            organization_id: Organization ID for org-level knowledge
            group_ids: List of group/team IDs for group-level knowledge
            access_level: Access level (autobot/general/system/user)
        """
        shared_with = shared_with or []
        group_ids = group_ids or []

        await self._set_owner_indexes(
            fact_id,
            owner_id,
            visibility,
            source_type,
            organization_id,
            group_ids,
            shared_with,
        )

        logger.debug(
            "Set ownership for fact %s: owner=%s, visibility=%s, org=%s, groups=%d, shared=%d",
            fact_id,
            owner_id,
            visibility,
            organization_id,
            len(group_ids),
            len(shared_with),
        )

    def _check_access_level_grants(
        self,
        access_level: str,
        is_authenticated: bool,
    ) -> bool | None:
        """Helper for check_access (#1088): True if access_level alone grants access, else None."""
        # GENERAL knowledge: Public, no auth required
        if access_level == AccessLevel.GENERAL:
            return True
        # AUTOBOT knowledge: Platform docs, requires authentication
        if access_level == AccessLevel.AUTOBOT and is_authenticated:
            return True
        return None

    def _check_visibility_grants(
        self,
        user_id: str,
        visibility: str,
        owner_id: str | None,
        shared_with: List,
        fact_org_id: str | None,
        fact_group_ids: List,
        user_org_id: str | None,
        user_group_ids: List[str],
        is_authenticated: bool,
    ) -> bool:
        """Helper for check_access (#1088): owner, visibility, org, group and share grants.

        #11290: a thin adapter over ``autobot_shared.scoping.is_visible``. The knowledge rule lives here:
        ``shared`` reaches the listed people and teams, ``group`` the listed teams (#24137).
        """
        principal = Principal(
            user_id=user_id,
            company_id=user_org_id or None,
            group_ids=frozenset(user_group_ids),
            is_authenticated=is_authenticated,
        )
        try:
            scope = ScopeLevel(visibility)
        except ValueError:
            scope = ScopeLevel.PRIVATE  # unknown stored visibility: fail closed (owner-only)
        resource = ResourceDescriptor(
            owner_id=owner_id or None,
            company_id=fact_org_id or None,
            scope=scope,
            group_ids=frozenset(fact_group_ids),
        )
        same_org = resource.company_id in (None, principal.company_id)  # a stored team of another one gives nothing
        listed = user_id in shared_with or (same_org and bool(resource.group_ids & principal.group_ids))
        return is_visible(principal, resource, lambda: scope is ScopeLevel.SHARED and listed)

    async def check_access(
        self,
        fact_id: str,
        user_id: str,
        fact_metadata: Dict,
        user_org_id: str | None = None,
        user_group_ids: List[str] | None = None,
        is_authenticated: bool = True,
        is_admin: bool = False,
    ) -> bool:
        """Check if user has access to a fact.

        Issues #679 (hierarchy), #685 (access levels), #16662 (admin input, list metadata).

        Args:
            fact_id: Fact ID to check
            user_id: User ID requesting access
            fact_metadata: Fact metadata dict
            user_org_id: User's organization ID
            user_group_ids: List of group/team IDs user belongs to
            is_authenticated: Whether user is authenticated
            is_admin: Explicit admin read; only explicit read APIs pass it (#16662)

        Returns:
            True if user has access, False otherwise
        """
        if is_admin:  # #16662: never passed by chat grounding
            return True
        user_group_ids = user_group_ids or []

        owner_id = fact_metadata.get("owner_id")
        visibility = fact_metadata.get("visibility", VisibilityLevel.PRIVATE)
        access_level = fact_metadata.get("access_level", AccessLevel.USER_CONTENT)
        shared_with = decode_id_list(fact_metadata.get("shared_with"))
        fact_org_id = fact_metadata.get("organization_id")
        fact_group_ids = decode_id_list(fact_metadata.get("group_ids"))

        # Issue #685: Access level-based checks
        level_grant = self._check_access_level_grants(access_level, is_authenticated)
        if level_grant is not None:
            return level_grant

        return self._check_visibility_grants(
            user_id,
            visibility,
            owner_id,
            shared_with,
            fact_org_id,
            fact_group_ids,
            user_org_id,
            user_group_ids,
            is_authenticated,
        )

    async def _share_with_users(self, fact_id: str, user_ids: List[str], shared_with: set) -> List[str]:
        """Helper for share_fact (#1088): add and index *user_ids*; returns the newly added."""
        new_users = []
        for user_id in user_ids:
            if user_id not in shared_with:
                shared_with.add(user_id)
                new_users.append(user_id)
                await asyncio.to_thread(self.redis_client.sadd, f"user:kb:shared:{user_id}", fact_id)
        return new_users

    async def _share_with_groups(self, fact_id: str, group_ids: List[str], fact_group_ids: set) -> List[str]:
        """Helper for share_fact (#1088): add and index *group_ids*; returns the newly added."""
        new_groups = []
        for group_id in group_ids:
            if group_id not in fact_group_ids:
                fact_group_ids.add(group_id)
                new_groups.append(group_id)
                await asyncio.to_thread(self.redis_client.sadd, f"group:kb:facts:{group_id}", fact_id)
        return new_groups

    async def share_fact(
        self,
        fact_id: str,
        user_ids: List[str] | None = None,
        group_ids: List[str] | None = None,
        fact_metadata: Dict = None,
    ) -> Dict:
        """Share a fact with additional users and/or groups.

        Issue #679: Extended to support group sharing.
        ``group`` is read by the listed teams; ``shared`` by the listed people and teams (#24137).

        Args:
            fact_id: Fact ID to share
            user_ids: List of user IDs to share with
            group_ids: List of group IDs to share with
            fact_metadata: Current fact metadata

        Returns:
            Updated metadata dict
        """
        user_ids = user_ids or []
        group_ids = group_ids or []

        if fact_metadata is None:
            fact_metadata = {}

        await self.drop_lists_not_in_force(fact_id, fact_metadata)  # a share never brings an old name back
        shared_with = set(decode_id_list(fact_metadata.get("shared_with")))  # #16662: may be comma-joined
        fact_group_ids = set(decode_id_list(fact_metadata.get("group_ids")))

        new_users = await self._share_with_users(fact_id, user_ids, shared_with)
        new_groups = await self._share_with_groups(fact_id, group_ids, fact_group_ids)

        # Update metadata
        fact_metadata["shared_with"] = list(shared_with)
        fact_metadata["group_ids"] = list(fact_group_ids)

        # #24137: naming a person gives shared, only teams keeps a private fact to them; wider ones stay
        current = fact_metadata.get("visibility", VisibilityLevel.PRIVATE)
        if user_ids and current in (VisibilityLevel.PRIVATE, VisibilityLevel.GROUP):
            fact_metadata["visibility"] = VisibilityLevel.SHARED
        elif group_ids and current == VisibilityLevel.PRIVATE:
            fact_metadata["visibility"] = VisibilityLevel.GROUP

        logger.info(
            "Shared fact %s with %d new users and %d new groups (total: %d users, %d groups)",
            fact_id,
            len(new_users),
            len(new_groups),
            len(shared_with),
            len(fact_group_ids),
        )

        return fact_metadata

    async def _unshare_from_users(self, fact_id: str, user_ids: List[str], shared_with: set) -> List[str]:
        """Helper for unshare_fact (#1088): remove and unindex *user_ids*; returns the removed."""
        removed_users = []
        for user_id in user_ids:
            if user_id in shared_with:
                shared_with.remove(user_id)
                removed_users.append(user_id)
                await asyncio.to_thread(self.redis_client.srem, f"user:kb:shared:{user_id}", fact_id)
        return removed_users

    async def _unshare_from_groups(self, fact_id: str, group_ids: List[str], fact_group_ids: set) -> List[str]:
        """Helper for unshare_fact (#1088): remove and unindex *group_ids*, however spelled; returns the removed."""
        named = {compared_team_id(group_id) for group_id in group_ids}
        removed_groups = [group_id for group_id in fact_group_ids if compared_team_id(group_id) in named]
        for group_id in removed_groups:
            fact_group_ids.remove(group_id)
            await asyncio.to_thread(self.redis_client.srem, f"group:kb:facts:{group_id}", fact_id)
        return removed_groups

    async def drop_lists_not_in_force(self, fact_id: str, fact_metadata: Dict) -> None:
        """Remove the stored lists the visibility does not put in force, and their index entries (#24137)."""
        ignored = lists_not_in_force(fact_metadata.get("visibility"))
        people = set(decode_id_list(fact_metadata.get("shared_with")))
        teams = set(decode_id_list(fact_metadata.get("group_ids")))
        if "shared_with" in ignored:
            await self._unshare_from_users(fact_id, list(people), people)
        if "group_ids" in ignored:
            await self._unshare_from_groups(fact_id, list(teams), teams)
        fact_metadata["shared_with"], fact_metadata["group_ids"] = list(people), list(teams)

    async def unshare_fact(
        self,
        fact_id: str,
        user_ids: List[str] | None = None,
        group_ids: List[str] | None = None,
        fact_metadata: Dict = None,
    ) -> Dict:
        """Remove users and/or groups from fact sharing list.

        Issue #679: Extended to support group unsharing.

        Args:
            fact_id: Fact ID to unshare
            user_ids: List of user IDs to remove
            group_ids: List of group IDs to remove
            fact_metadata: Current fact metadata

        Returns:
            Updated metadata dict
        """
        user_ids = user_ids or []
        group_ids = group_ids or []

        if fact_metadata is None:
            fact_metadata = {}

        shared_with = set(decode_id_list(fact_metadata.get("shared_with")))  # #16662: may be comma-joined
        fact_group_ids = set(decode_id_list(fact_metadata.get("group_ids")))

        removed_users = await self._unshare_from_users(fact_id, user_ids, shared_with)
        removed_groups = await self._unshare_from_groups(fact_id, group_ids, fact_group_ids)

        fact_metadata["shared_with"] = list(shared_with)
        fact_metadata["group_ids"] = list(fact_group_ids)
        await asyncio.to_thread(bump_acl_epoch, self.redis_client)  # #16664: orphan cached RAG results

        # Private again only when nobody in force is left (#24137)
        people = shared_with if fact_metadata.get("visibility") == VisibilityLevel.SHARED else set()
        if not people and not fact_group_ids:
            if fact_metadata.get("visibility") in (
                VisibilityLevel.SHARED,
                VisibilityLevel.GROUP,
            ):
                fact_metadata["visibility"] = VisibilityLevel.PRIVATE

        logger.info(
            "Unshared fact %s from %d users and %d groups (remaining: %d users, %d groups)",
            fact_id,
            len(removed_users),
            len(removed_groups),
            len(shared_with),
            len(fact_group_ids),
        )

        return fact_metadata

    async def get_user_facts(self, user_id: str, limit: int | None = None, offset: int = 0) -> List[str]:
        """Get all fact IDs owned by a user.

        Args:
            user_id: User ID
            limit: Optional limit on results
            offset: Pagination offset

        Returns:
            List of fact IDs
        """
        fact_ids = await asyncio.to_thread(self.redis_client.smembers, f"user:kb:facts:{user_id}")

        fact_ids = [decode_redis_value(fid) for fid in (fact_ids or [])]

        # Sort for consistent pagination
        fact_ids = sorted(fact_ids)

        # Apply pagination
        if offset > 0:
            fact_ids = fact_ids[offset:]
        if limit is not None:
            fact_ids = fact_ids[:limit]

        return fact_ids

    async def get_shared_facts(self, user_id: str, limit: int | None = None, offset: int = 0) -> List[str]:
        """Get all fact IDs shared with a user.

        Args:
            user_id: User ID
            limit: Optional limit on results
            offset: Pagination offset

        Returns:
            List of fact IDs
        """
        fact_ids = await asyncio.to_thread(self.redis_client.smembers, f"user:kb:shared:{user_id}")

        fact_ids = [decode_redis_value(fid) for fid in (fact_ids or [])]

        # Sort for consistent pagination
        fact_ids = sorted(fact_ids)

        # Apply pagination
        if offset > 0:
            fact_ids = fact_ids[offset:]
        if limit is not None:
            fact_ids = fact_ids[:limit]

        return fact_ids

    async def get_chat_knowledge_facts(self, limit: int | None = None, offset: int = 0) -> List[str]:
        """Get all chat-derived fact IDs.

        Args:
            limit: Optional limit on results
            offset: Pagination offset

        Returns:
            List of fact IDs
        """
        fact_ids = await asyncio.to_thread(self.redis_client.smembers, "kb:category:chat_knowledge")

        fact_ids = [decode_redis_value(fid) for fid in (fact_ids or [])]

        # Sort for consistent pagination
        fact_ids = sorted(fact_ids)

        # Apply pagination
        if offset > 0:
            fact_ids = fact_ids[offset:]
        if limit is not None:
            fact_ids = fact_ids[:limit]

        return fact_ids

    async def get_organization_facts(
        self, organization_id: str, limit: int | None = None, offset: int = 0
    ) -> List[str]:
        """Get all fact IDs for an organization.

        Issue #679: Organization-level knowledge access.

        Args:
            organization_id: Organization ID
            limit: Optional limit on results
            offset: Pagination offset

        Returns:
            List of fact IDs
        """
        fact_ids = await asyncio.to_thread(self.redis_client.smembers, f"org:kb:facts:{organization_id}")

        fact_ids = [decode_redis_value(fid) for fid in (fact_ids or [])]

        # Sort for consistent pagination
        fact_ids = sorted(fact_ids)

        # Apply pagination
        if offset > 0:
            fact_ids = fact_ids[offset:]
        if limit is not None:
            fact_ids = fact_ids[:limit]

        return fact_ids

    async def get_group_facts(self, group_id: str, limit: int | None = None, offset: int = 0) -> List[str]:
        """Get all fact IDs for a group/team.

        Issue #679: Group-level knowledge access.

        Args:
            group_id: Group/Team ID
            limit: Optional limit on results
            offset: Pagination offset

        Returns:
            List of fact IDs
        """
        fact_ids = await asyncio.to_thread(self.redis_client.smembers, f"group:kb:facts:{group_id}")

        fact_ids = [decode_redis_value(fid) for fid in (fact_ids or [])]

        # Sort for consistent pagination
        fact_ids = sorted(fact_ids)

        # Apply pagination
        if offset > 0:
            fact_ids = fact_ids[offset:]
        if limit is not None:
            fact_ids = fact_ids[:limit]

        return fact_ids

    async def get_system_facts(self, limit: int | None = None, offset: int = 0) -> List[str]:
        """Get all system-wide fact IDs.

        Issue #679: System-level knowledge access.

        Args:
            limit: Optional limit on results
            offset: Pagination offset

        Returns:
            List of fact IDs
        """
        fact_ids = await asyncio.to_thread(self.redis_client.smembers, "kb:system:facts")

        fact_ids = [decode_redis_value(fid) for fid in (fact_ids or [])]

        # Sort for consistent pagination
        fact_ids = sorted(fact_ids)

        # Apply pagination
        if offset > 0:
            fact_ids = fact_ids[offset:]
        if limit is not None:
            fact_ids = fact_ids[:limit]

        return fact_ids

    async def _stored_metadata(self, fact_ids: List[str]) -> AsyncIterator[tuple[str, Dict]]:
        """Each fact's id and stored metadata, in the order given, read in batches; a missing record is left out.

        Metadata that is not a JSON object reads as ``{}``: no owner and private, so it grants nobody access.
        """
        for start in range(0, len(fact_ids), _METADATA_BATCH):
            batch = fact_ids[start : start + _METADATA_BATCH]
            pipeline = self.redis_client.pipeline(transaction=False)
            for fact_id in batch:
                pipeline.hget(f"fact:{fact_id}", "metadata")
            for fact_id, raw in zip(batch, await asyncio.to_thread(pipeline.execute), strict=True):
                if raw is None:
                    continue
                try:
                    metadata = json.loads(decode_redis_value(raw))
                except (ValueError, RecursionError):  # one unreadable record must not fail the whole list
                    metadata = {}
                yield fact_id, metadata if isinstance(metadata, dict) else {}

    async def filter_accessible_facts(
        self,
        fact_ids: List[str],
        user_id: str,
        user_org_id: str | None = None,
        user_group_ids: List[str] | None = None,
    ) -> List[str]:
        """The facts of *fact_ids* the user may read, in the same order (#679, #16654).

        An index says where a fact is filed, not who may read it: ``check_access`` decides on the stored record.
        """
        return [
            fact_id
            async for fact_id, metadata in self._stored_metadata(fact_ids)
            if await self.check_access(fact_id, user_id, metadata, user_org_id, user_group_ids)
        ]

    async def filter_stored_facts(self, fact_ids: List[str], visibility: VisibilityLevel | None = None) -> List[str]:
        """The facts of *fact_ids* that have a record, with *visibility* if given, in order; no access decision."""
        return [f async for f, meta in self._stored_metadata(fact_ids) if visibility in (None, meta.get("visibility"))]

    async def get_indexed_facts(
        self, user_id: str, user_org_id: str | None = None, user_group_ids: List[str] | None = None
    ) -> List[str]:
        """Sorted ids filed under the user, the user's organization and groups, and the system; not access-checked."""
        found = {
            *await self.get_user_facts(user_id),
            *await self.get_shared_facts(user_id),
            *await self.get_system_facts(),
        }
        if user_org_id:
            found.update(await self.get_organization_facts(user_org_id))
        for group_id in user_group_ids or []:
            found.update(await self.get_group_facts(group_id))
        return sorted(found)

    async def get_all_accessible_facts(
        self, user_id: str, user_org_id: str | None = None, user_group_ids: List[str] | None = None
    ) -> List[str]:
        """Sorted ids of the facts the user may read across all scopes, each one checked (#679, #16654)."""
        indexed = await self.get_indexed_facts(user_id, user_org_id, user_group_ids)
        return await self.filter_accessible_facts(indexed, user_id, user_org_id, user_group_ids)

    async def cleanup_ownership_indexes(self, fact_id: str, fact_metadata: Dict):
        """Clean up Redis indexes when a fact is deleted.

        Issue #679: Extended to clean up org/group indexes.

        Args:
            fact_id: Fact ID being deleted
            fact_metadata: Fact metadata for cleanup
        """
        owner_id = fact_metadata.get("owner_id")
        source_type = fact_metadata.get("source_type")
        shared_with = decode_id_list(fact_metadata.get("shared_with"))  # #16662: may be comma-joined
        organization_id = fact_metadata.get("organization_id")
        group_ids = decode_id_list(fact_metadata.get("group_ids"))
        visibility = fact_metadata.get("visibility")

        if owner_id:
            await asyncio.to_thread(self.redis_client.srem, f"user:kb:facts:{owner_id}", fact_id)

        # Remove from chat_knowledge category
        if source_type == FactSourceType.CHAT:
            await asyncio.to_thread(self.redis_client.srem, "kb:category:chat_knowledge", fact_id)

        # Remove from organization index
        if organization_id:
            await asyncio.to_thread(self.redis_client.srem, f"org:kb:facts:{organization_id}", fact_id)

        # Remove from group indexes
        for group_id in group_ids:
            await asyncio.to_thread(self.redis_client.srem, f"group:kb:facts:{group_id}", fact_id)

        # Remove from all shared users' indexes
        for user_id in shared_with:
            await asyncio.to_thread(self.redis_client.srem, f"user:kb:shared:{user_id}", fact_id)

        if visibility == VisibilityLevel.SYSTEM:
            await asyncio.to_thread(self.redis_client.srem, "kb:system:facts", fact_id)
        await asyncio.to_thread(bump_acl_epoch, self.redis_client)  # #16664: orphan cached RAG results

        logger.debug(
            "Cleaned up ownership indexes for fact %s (owner=%s, org=%s, groups=%d, shared=%d)",
            fact_id,
            owner_id,
            organization_id,
            len(group_ids),
            len(shared_with),
        )
