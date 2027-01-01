# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whose an entry is that a signed-in person adds by hand, and which entries are nobody's (#24012).

``KnowledgeOwnership.check_access`` gives a private entry to its owner only. An entry stored without one is given
to nobody, the person who added it included, so the routes that add an entry store that person as its owner.
"""

from __future__ import annotations

from collections import Counter
from contextlib import nullcontext
from typing import Any, ContextManager, Dict, List

from fastapi import HTTPException

from autobot_shared.principal import require_principal_id
from knowledge.ownership_index import PLATFORM_WIDE_ACCESS, PLATFORM_WIDE_VISIBILITY
from knowledge.utils import decode_id_list
from knowledge.write_scope import caller_write_scope_for


def default_visibility(access_level: str) -> str:
    """The visibility of an entry whose author names only an access level: private, unless everyone may read it."""
    return "system" if access_level in PLATFORM_WIDE_ACCESS else "private"


def refuse_contradictory_access(access_level: str | None, visibility: str) -> None:
    """400 with the reason when the two choices contradict each other.

    The access level is read first: with "general" or "autobot" everybody may read the entry, whatever the visibility.
    """
    if access_level not in PLATFORM_WIDE_ACCESS or visibility in PLATFORM_WIDE_VISIBILITY:
        return
    chosen = getattr(visibility, "value", visibility)  # an enum member prints its class name
    raise HTTPException(
        status_code=400,
        detail=f"An entry with the access level '{access_level}' can be read by everyone, so it can't have the "
        f"visibility '{chosen}'. Choose a visibility that is open to everyone, or another access level.",
    )


def with_owner(metadata: Dict[str, Any], user: Dict[str, Any] | None) -> Dict[str, Any]:
    """*metadata* with the signed-in *user* as owner, unless it names one; 401 when there is no such user."""
    signed_in = require_principal_id(user)
    return {**metadata, "owner_id": metadata.get("owner_id") or signed_in}


def entry_write_scope(owned: Dict[str, Any], user: Dict[str, Any] | None) -> ContextManager[Any]:
    """The write scope of the signed-in *user* for an entry of their own.

    Not for one an administrator files under another person: inside the scope a duplicate is looked for among the
    entries the administrator may read, so that person's copy would be missed and stored again on every repeat.
    """
    return caller_write_scope_for(user) if owned["owner_id"] == require_principal_id(user) else nullcontext()


def _given_to_somebody(metadata: Dict[str, Any]) -> bool:
    """Whether ``KnowledgeOwnership.check_access`` gives the entry to anybody. Same fields, same exact values."""
    if metadata.get("owner_id") or metadata.get("access_level") in PLATFORM_WIDE_ACCESS:
        return True
    visibility = metadata.get("visibility")
    if visibility == "organization":
        return bool(metadata.get("organization_id"))
    if visibility in ("group", "shared"):
        people = decode_id_list(metadata.get("shared_with")) if visibility == "shared" else []
        return bool(people or decode_id_list(metadata.get("group_ids")))
    return visibility in PLATFORM_WIDE_VISIBILITY


def private_to_nobody(facts: List[Dict[str, Any]]) -> Dict[str, Any]:
    """How many of *facts* the access rule gives to nobody, in all and by category.

    Only a count. Giving them an owner changes who may read them, so that is proposed and approved (#17038).
    """
    found = Counter()
    for fact in facts:
        metadata = fact.get("metadata") or {}
        if not _given_to_somebody(metadata):
            found[str(metadata.get("category") or "-")] += 1
    return {"total": sum(found.values()), "by_category": dict(found)}
