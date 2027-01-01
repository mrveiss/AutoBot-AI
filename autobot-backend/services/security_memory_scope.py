# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Owner scoping for the security-assessment memory-graph entities (#18825).

The entries belong to the platform, written on nobody's personal behalf. They are stamped
``OwnerScope.system()``, so every user-scoped read (Graph-RAG, chat context) leaves them out,
and are read back here through the explicit unscoped sentinel. This module makes no
permission check: whoever calls it is responsible for that.
"""

from typing import Any, Dict, List

from autobot_memory_graph import ENTITY_TYPES
from autobot_memory_graph.owner_scope import UNSCOPED_ALL_USERS, OwnerScope

_PLATFORM_OWNER = OwnerScope.system()

# Security subtypes, kept in ``metadata["type"]``. They are not graph entity types.
SECURITY_ENTITY_TYPES = {
    "security_assessment": "Root assessment entity",
    "target_network": "Network/CIDR being assessed",
    "target_host": "Individual host IP",
    "service": "Service running on a port",
    "vulnerability": "Identified vulnerability/CVE",
    "exploit_attempt": "Exploitation attempt (training mode)",
    "finding": "General security finding",
}

# The canonical graph entity type each security subtype is stored as (#13840).
SECURITY_TO_BASE_ENTITY: Dict[str, str] = {
    "security_assessment": "TASK",
    "target_network": "CONTEXT",
    "target_host": "CONTEXT",
    "service": "CONTEXT",
    "vulnerability": "BUG",
    "exploit_attempt": "TASK",
    "finding": "BUG",
}


def verify_security_entity_vocabulary() -> None:
    """Raise if the security entity tables have drifted from the canonical vocabulary.

    Called by tests, not at import, like ``verify_security_relation_vocabulary``.

    Raises:
        RuntimeError: If the two tables disagree, or a target is not in ``ENTITY_TYPES``.
    """
    if set(SECURITY_ENTITY_TYPES) != set(SECURITY_TO_BASE_ENTITY):
        raise RuntimeError(
            "security entity tables disagree: " f"{sorted(set(SECURITY_ENTITY_TYPES) ^ set(SECURITY_TO_BASE_ENTITY))}"
        )
    unmapped = set(SECURITY_TO_BASE_ENTITY.values()) - ENTITY_TYPES
    if unmapped:
        raise RuntimeError(f"security entities map onto non-canonical types: {sorted(unmapped)}")


class PlatformGraphAccess:
    """Mixin: owner-stamped writes and explicitly unscoped reads against ``self._memory_graph``."""

    async def _create_platform_entity(self, **fields: Any) -> Dict[str, Any]:
        """Create an entity owned by the platform (never visible to a user-scoped read)."""
        return await self._memory_graph.create_entity(owner=_PLATFORM_OWNER, **fields)

    async def _search_all_owners(self, **query: Any) -> List[Dict[str, Any]]:
        """Read across owners -- the unscoped sentinel is deliberate (see module doc)."""
        return await self._memory_graph.search_entities(owner=UNSCOPED_ALL_USERS, **query)

    async def _related_all_owners(self, **query: Any) -> List[Dict[str, Any]]:
        """Traversal across owners -- the unscoped sentinel is deliberate (see module doc)."""
        return await self._memory_graph.get_related_entities(owner=UNSCOPED_ALL_USERS, **query)
