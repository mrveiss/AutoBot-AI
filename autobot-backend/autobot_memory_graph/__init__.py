# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
AutoBot Memory Graph - Modular Package

This package provides the AutoBotMemoryGraph system for entity-relationship tracking,
semantic search, and cross-conversation context management.

Issue #716: Refactored from monolithic autobot_memory_graph.py (2,104 lines) into
a modular package structure for improved maintainability.

Package Structure:
- core.py: Core graph operations and initialization
- entities.py: Entity management (create, get, update, delete)
- relations.py: Relationship management and traversal
- queries.py: Search and query operations
- user_session.py: User-centric session tracking (Issue #608)
- property_graph.py: Queryable property graph with typed edges (#3230)

Key Features:
- Entity management (conversations, bugs, features, decisions, tasks)
- Bidirectional relationship tracking
- Hybrid search (RedisSearch filters + Ollama semantic embeddings)
- Cross-conversation context and project continuity
- User-centric session tracking with activity logging
- Secret management with scoping (user, session, shared)

Backward Compatibility:
- All existing imports continue to work:
  `from autobot_memory_graph import AutoBotMemoryGraph`
"""

from .chat_provenance import ChatProvenanceMixin
from .conversation_entities import ConversationEntityMixin
from .core import (  # noqa: F401 - re-exports for package API
    CORE_RELATION_TYPES,
    ENTITY_TYPES,
    IDENTITY_RELATION_TYPES,
    INCOMING_DIRECTIONS,
    OUTGOING_DIRECTIONS,
    RELATION_TYPE_ALIASES,
    RELATION_TYPES,
    VALID_ACTIVITY_TYPES,
    AutoBotMemoryGraphCore,
    canonical_relation_type,
    config,
)
from .entities import EntityOperationsMixin
from .owner_scope import (  # noqa: F401  # Issue #18825
    SHARED_OWNER_ID,
    SYSTEM_OWNER_ID,
    UNSCOPED_ALL_USERS,
    OwnerScope,
    OwnerScopeRequired,
)
from .property_graph import PropertyGraph  # noqa: F401  # Issue #3230
from .property_graph_mixin import PropertyGraphMixin  # noqa: F401  # Issue #3230
from .queries import QueryOperationsMixin
from .relation_traversal import RelationTraversalMixin
from .relations import RelationOperationsMixin
from .secrets import SecretManagementMixin
from .semantic_search import (  # noqa: F401
    EntitySearchResult,
    HybridScorer,
    MemoryGraphQueryProcessor,
    QueryIntent,
    ensure_indexes,
)
from .user_session import UserSessionMixin


class AutoBotMemoryGraph(
    PropertyGraphMixin,
    ChatProvenanceMixin,
    EntityOperationsMixin,
    ConversationEntityMixin,
    RelationOperationsMixin,
    RelationTraversalMixin,
    QueryOperationsMixin,
    UserSessionMixin,
    SecretManagementMixin,
    AutoBotMemoryGraphCore,
):
    """
    Enhanced memory system with graph-based relationship tracking
    and semantic search capabilities.

    This class combines all functionality from the modular package:
    - Core initialization and configuration (AutoBotMemoryGraphCore)
    - Entity operations (EntityOperationsMixin)
    - Relation operations (RelationOperationsMixin)
    - Query operations (QueryOperationsMixin)
    - User-centric session tracking (UserSessionMixin)

    Integrates with existing ChatHistoryManager to provide:
    - Entity extraction from conversations
    - Relationship tracking
    - Semantic search
    - Cross-conversation context
    - User session management (Issue #608)

    Usage:
        ```python
        from autobot_memory_graph import AutoBotMemoryGraph

        memory = AutoBotMemoryGraph()
        await memory.initialize()

        # Create entity
        owner = OwnerScope.for_user(user_id, org_id)  # #18825: every write/read is owner-scoped
        entity = await memory.create_entity(
            entity_type="task",
            name="Implement feature X",
            observations=["Started implementation"],
            owner=owner,
        )

        # Search entities
        results = await memory.search_entities("feature", owner=owner)

        # Create relations
        await memory.create_relation(
            from_entity="Task A",
            to_entity="Task B",
            relation_type="depends_on"
        )

        # Close when done
        await memory.close()
        ```
    """

    # Expose class-level constants for backward compatibility
    ENTITY_TYPES = ENTITY_TYPES
    RELATION_TYPES = RELATION_TYPES


# Public API exports
__all__ = [
    # Main class
    "AutoBotMemoryGraph",
    # Property graph (#3230)
    "PropertyGraph",
    # Core class (for advanced usage)
    "AutoBotMemoryGraphCore",
    # Constants
    "ENTITY_TYPES",
    "CORE_RELATION_TYPES",
    "IDENTITY_RELATION_TYPES",
    "RELATION_TYPES",
    "RELATION_TYPE_ALIASES",
    "VALID_ACTIVITY_TYPES",
    "OUTGOING_DIRECTIONS",
    "INCOMING_DIRECTIONS",
    # Helpers
    "canonical_relation_type",
    # Owner scoping (#18825)
    "OwnerScope",
    "OwnerScopeRequired",
    "UNSCOPED_ALL_USERS",
    "SHARED_OWNER_ID",
    "SYSTEM_OWNER_ID",
    # Mixins (for extension)
    "EntityOperationsMixin",
    "RelationOperationsMixin",
    "RelationTraversalMixin",
    "ConversationEntityMixin",
    "QueryOperationsMixin",
    "UserSessionMixin",
    "SecretManagementMixin",
    "PropertyGraphMixin",
    # Semantic search (#3612)
    "MemoryGraphQueryProcessor",
    "HybridScorer",
    "EntitySearchResult",
    "QueryIntent",
    "ensure_indexes",
]
