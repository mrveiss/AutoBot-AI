# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Keep a fact's ownership indexes in step with its metadata (#16663).

``KnowledgeOwnership.set_owner`` only ever adds to the Redis indexes. A visibility
change written through it alone left the fact in the index it was leaving --
``kb:system:facts`` included, which every signed-in user reads -- so a fact demoted
from SYSTEM stayed platform-wide. A write that changes ownership metadata goes
through :func:`reindex_ownership`, which removes the old entries before adding the
new ones.
"""

import asyncio
from typing import Any, Dict, Optional

from autobot_shared.auth.permissions import is_admin_role
from knowledge.ownership import VisibilityLevel

#: Read for every signed-in user (``KnowledgeOwnership.get_system_facts``).
SYSTEM_FACTS_INDEX = "kb:system:facts"

#: The metadata fields ``set_owner`` indexes a fact by.
OWNERSHIP_KEYS = ("visibility", "source_type", "shared_with", "organization_id", "group_ids", "access_level")
OWNER_KEYS = ("owner_id", "user_id")


def ownership_changed(old: Dict[str, Any], new: Dict[str, Any]) -> bool:
    """Whether any field the ownership indexes depend on differs between *old* and *new*.

    Compared by value, not by presence: callers routinely write the whole metadata dict
    back with only a flag changed, and that must not cost a reindex.
    """
    return any(old.get(key) != new.get(key) for key in OWNERSHIP_KEYS + OWNER_KEYS)


#: Metadata values that give a fact the reach of every signed-in user (owner decision, #16654).
PLATFORM_WIDE_VISIBILITY = ("system", "public")
PLATFORM_WIDE_ACCESS = ("general", "autobot")


def requests_platform_wide(metadata: Optional[Dict[str, Any]]) -> bool:
    """Whether *metadata* asks for a platform-wide reach: SYSTEM/PUBLIC, or a general/autobot access level."""
    meta = metadata or {}
    return (
        _norm(meta.get("visibility")) in PLATFORM_WIDE_VISIBILITY
        or _norm(meta.get("access_level")) in PLATFORM_WIDE_ACCESS
    )


#: Metadata fields that tie a fact to principals other than its owner (#19296).
_PRINCIPAL_KEYS = ("shared_with", "organization_id", "group_ids")


def is_ownerless_platform_fact(metadata: Optional[Dict[str, Any]]) -> bool:
    """Whether *metadata* belongs to no principal: no owner, no org/group/share, and no visibility
    narrower than platform-wide (absent, SYSTEM or PUBLIC). Only such a fact may be written by a
    system job acting for no user (#19296); anything else is someone's data.
    """
    meta = metadata or {}
    if any(meta.get(key) for key in OWNER_KEYS + _PRINCIPAL_KEYS):
        return False
    visibility = _norm(meta.get("visibility"))
    if visibility and visibility not in PLATFORM_WIDE_VISIBILITY:
        return False
    # An explicit access level narrower than platform-wide is someone's restriction too
    # (CodeRabbit on #19309): {"access_level": "private"} with no visibility is NOT ownerless.
    access = _norm(meta.get("access_level"))
    return not access or access in PLATFORM_WIDE_ACCESS


def _norm(value: Any) -> Any:
    """``" PUBLIC "`` asks for ``public`` too: compare the value the way a lenient reader would."""
    return value.strip().lower() if isinstance(value, str) else value


def refuses_platform_wide(metadata: Optional[Dict[str, Any]], caller_role: Optional[str]) -> bool:
    """True when a non-admin asks for a platform-wide reach -- a route answers that with 403 (#16663)."""
    return requests_platform_wide(metadata) and not is_admin_role(caller_role)


def drop_ownership_unless_admin(metadata: Optional[Dict[str, Any]], caller_role: Optional[str]) -> Dict[str, Any]:
    """*metadata* as a caller may set it on ingestion: only an admin chooses who owns or sees a fact.

    A route that forwards caller metadata into the store otherwise lets any signed-in
    user file a fact as SYSTEM or PUBLIC, or under another user's name.
    """
    if is_admin_role(caller_role):
        return dict(metadata or {})
    return without_ownership(metadata)


def without_ownership(metadata: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """*metadata* without the fields that say who owns and sees a fact."""
    return {key: value for key, value in (metadata or {}).items() if key not in OWNERSHIP_KEYS + OWNER_KEYS}


async def index_ownership(ownership_manager, fact_id: str, metadata: Dict[str, Any]) -> bool:
    """Add *fact_id* to every index *metadata* names; False when it names none.

    A fact nobody owns has no owner index, but an ownerless SYSTEM fact, an ingested
    document (#16693), still belongs in ``kb:system:facts``.
    """
    owner_id = metadata.get("owner_id") or metadata.get("user_id")
    if not owner_id:
        if metadata.get("visibility") != VisibilityLevel.SYSTEM:
            return False
        await asyncio.to_thread(ownership_manager.redis_client.sadd, SYSTEM_FACTS_INDEX, fact_id)
        return True
    ownership = {key: metadata[key] for key in OWNERSHIP_KEYS if metadata.get(key)}
    await ownership_manager.set_owner(fact_id=fact_id, owner_id=owner_id, **ownership)
    return True


async def reindex_ownership(ownership_manager, fact_id: str, old: Dict[str, Any], new: Dict[str, Any]) -> None:
    """Move *fact_id* from the indexes *old* filed it under to the ones *new* names.

    Remove first, then add. A failure in between leaves the fact in fewer indexes, never
    in one its metadata no longer grants, so it fails closed, and the caller sees the error.
    A retry of the same write does NOT repair the indexes: ``update_fact`` has already
    stored the new metadata, so the retry sees no ownership change. The ownership
    reconciliation (#16676) is what brings the indexes back in step.
    """
    # Clean up as though it had been SYSTEM: srem of a non-member is a no-op, and this
    # also drops a stale kb:system:facts entry an add-only write before #16663 left.
    await ownership_manager.cleanup_ownership_indexes(fact_id, {**old, "visibility": VisibilityLevel.SYSTEM})
    await index_ownership(ownership_manager, fact_id, new)
