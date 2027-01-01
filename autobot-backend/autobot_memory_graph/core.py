# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
AutoBot Memory Graph - Core Module

This module contains the core base class, constants, and initialization logic
for the modular autobot_memory_graph package.

Part of Issue #716 - Refactored from monolithic autobot_memory_graph.py
"""

import inspect
from typing import Any, Dict, List, Set

from cachetools import LRUCache

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_management.types import DATABASE_MAPPING
from autobot_shared.single_flight import SHUTDOWN_SETUP_WAIT_SECONDS, SingleFlight
from autobot_shared.ssot_config import config as _ssot_config

logger = get_logger(__name__)

#: Entries kept in the per-instance entity search cache. 1000 is the size the
#: pre-#716 monolith used; it is restored alongside the attribute itself
#: (#13811) rather than re-chosen, so this change does not also move a tuning
#: decision nobody asked to revisit. Deliberately a plain constant rather than an
#: env var: the repo backs TTLs with the environment, and registering a knob
#: nobody has asked to turn would grow ``env_registry.py`` past its own ceiling.
SEARCH_CACHE_MAXSIZE = 1000


# ============================================================================
# CONSTANTS
# ============================================================================

ENTITY_TYPES: Set[str] = {
    "CONVERSATION",
    "BUG",
    "FEATURE",
    "DECISION",
    "TASK",
    "USER",  # Issue #608
    "SECRET",  # Issue #608
    "TERMINAL_ACTIVITY",  # Issue #608
    "FILE_ACTIVITY",  # Issue #608
    "BROWSER_ACTIVITY",  # Issue #608
    "DESKTOP_ACTIVITY",  # Issue #608
    "SECRET_USAGE",  # Issue #608
    # Artifact types (#17539). Every type above is a unit of work or a record
    # of something a user did; none names the thing the activity acted on.
    # FILE_ACTIVITY is "a file was opened", not "a file" — so until these two
    # existed, "this fact came from that document" and "this task implements
    # that function" were unsayable, while the verbs for both (references,
    # implements, informs) were already canonical in CORE_RELATION_TYPES below.
    "DOCUMENT",
    "CODE",
    # Written by the graph's own callers (#13840). CONTEXT is something observed
    # in an environment, such as a host or a service.
    "CHAT_SESSION",
    "CONTEXT",
}

# ----------------------------------------------------------------------------
# Relation vocabulary (Issue #13452)
#
# CORE_RELATION_TYPES is the single canonical, domain-neutral relation
# vocabulary for the whole codebase. Every other relation store derives from
# it instead of restating its own list:
#   - autobot_memory_graph  -> RELATION_TYPES     (core + identity extras)
#   - knowledge.relations   -> KB_RELATION_TYPES  (core, fact-to-fact)
#   - api.schemas_knowledge -> RelationCreateRequest validator
#
# Before #13452 the memory graph spelled the general relation "related_to"
# while the knowledge base spelled it "relates_to", and neither accepted the
# other's spelling. create_relation() raises ValueError for unknown types and
# several callers swallow it, so every edge written with the wrong spelling
# was silently dropped (#13367 fixed one call site; the divergence itself is
# fixed here). "related_to" is canonical; "relates_to" survives only as a
# read/write alias in RELATION_TYPE_ALIASES so already-persisted Redis
# relations stay resolvable without a data migration.
# ----------------------------------------------------------------------------

CORE_RELATION_TYPES: Set[str] = {
    "contains",
    "depends_on",
    "implements",
    "references",
    "caused_by",
    "related_to",
    "leads_to",
    "blocks",
    # Document/issue-level names — previously knowledge-base-only, promoted to
    # the canonical set because agents.graph_entity_extractor infers them and
    # writes them straight into the memory graph.
    "fixes",
    "informs",
    "guides",
    "follows",
    "supersedes",
    "contradicts",
}

# Identity/activity relations — memory-graph only, meaningless between facts.
IDENTITY_RELATION_TYPES: Set[str] = {
    "owns",  # Issue #608 - User owns Secret
    "has_secret",  # Issue #608 - User/Session has Secret
    "shared_with",  # Issue #608 - Secret shared with User
    "has_participant",  # Issue #608 - Session has User
    "performed_by",  # Issue #608 - Activity performed by User
    "used_secret",  # Issue #608 - Activity used Secret
    # #13452: user_session.py has always written these two, but neither was
    # ever declared, so create_relation_by_id raised ValueError on both and
    # create_chat_session_entity re-raised it — leaving a half-built graph with
    # "owns" written and nothing else. get_user_sessions and the activity
    # listing then filtered on names that could never match.
    "has_session",  # Issue #608 - User has Session
    "has_activity",  # Issue #608 - Session has Activity
}

RELATION_TYPES: Set[str] = CORE_RELATION_TYPES | IDENTITY_RELATION_TYPES

# Legacy/alternate spellings mapped onto their canonical name. Callers are
# canonicalised on write, so no new relation is ever persisted under an alias,
# while relations already stored under one keep resolving.
RELATION_TYPE_ALIASES: Dict[str, str] = {
    "relates_to": "related_to",  # knowledge-base spelling before #13452
    # Same concept as "used_secret" (Activity → Secret) in a different tense.
    # "used_secret" is the declared #608 name but had no writer; "uses_secret"
    # is what user_session.py actually emits. Mapped rather than added, so the
    # vocabulary does not carry two spellings of one relation (#13452).
    "uses_secret": "used_secret",  # nosec B105  # relation name, not a credential
}


def canonical_relation_type(relation_type: str) -> str:
    """Return the canonical spelling for a relation type.

    Unknown names are returned unchanged so the caller's own validation still
    reports them, rather than this helper masking a genuine typo.

    Args:
        relation_type: Relation name as supplied by the caller.

    Returns:
        The canonical relation name.
    """
    return RELATION_TYPE_ALIASES.get(relation_type, relation_type)


def relation_type_matches(stored_type: str, wanted_type: str | None) -> bool:
    """Compare a stored relation type against a caller-supplied filter.

    Both sides are canonicalised, so relations persisted under a legacy
    spelling stay reachable through the canonical name and vice versa — reads
    and deletes therefore stay symmetric with writes, which canonicalise. An
    empty or absent filter matches everything.

    Args:
        stored_type: Relation type as read back from the store.
        wanted_type: Relation type the caller filtered on, or None/"" for any.

    Returns:
        True when the stored relation satisfies the filter.
    """
    if not wanted_type:
        return True
    return canonical_relation_type(stored_type) == canonical_relation_type(wanted_type)


def canonical_relation_filter(relation_types: List[str] | None) -> Set[str] | None:
    """Canonicalise a list-shaped relation filter once, for repeated matching.

    Args:
        relation_types: Relation names the caller filtered on, or None for any.

    Returns:
        A set of canonical names, or None when no filter was supplied.
    """
    if not relation_types:
        return None
    return {canonical_relation_type(rt) for rt in relation_types}


# Activity kind -> the entity type it is stored as (#13840). "file" and "desktop" are the
# names the activities API documents for "file_browser" and "novnc".
ACTIVITY_ENTITY_TYPES: Dict[str, str] = {
    "chat": "CONTEXT",  # not CONVERSATION: that is the one entry per chat, which the orphan clean-up reads
    "terminal": "TERMINAL_ACTIVITY",
    "file": "FILE_ACTIVITY",
    "file_browser": "FILE_ACTIVITY",
    "browser": "BROWSER_ACTIVITY",
    "desktop": "DESKTOP_ACTIVITY",
    "novnc": "DESKTOP_ACTIVITY",
}

VALID_ACTIVITY_TYPES: Set[str] = set(ACTIVITY_ENTITY_TYPES)

# Relation direction constants
OUTGOING_DIRECTIONS: Set[str] = {"outgoing", "both"}
INCOMING_DIRECTIONS: Set[str] = {"incoming", "both"}


# ============================================================================
# CONFIGURATION
# ============================================================================


class Config:
    """Configuration for AutoBotMemoryGraph."""

    def __init__(self):
        self.redis_host = _ssot_config.vm.redis  # (#1148)
        self.redis_port = _ssot_config.port.redis
        self.redis_db = DATABASE_MAPPING["memory"]  # DB 0 — required for RediSearch FT.* (#9943)
        self.index_prefix = "autobot:entities"
        self.relations_prefix = "autobot:relations"
        self.embedding_dimensions = 768

    @property
    def embedding_model(self) -> str:
        """The active embedding model, read from the ssot each time this property is accessed (#18143).

        ``AutoBotMemoryGraphCore.embedding_model_name`` copies it once, at construction, so a core built before a
        model change keeps the earlier name. No stored vectors are written here, so nothing is left in another space.
        """
        from autobot_shared.embedding_model import active_embedding_model

        return active_embedding_model()


config = Config()


# ============================================================================
# CORE BASE CLASS
# ============================================================================


class AutoBotMemoryGraphCore:
    """
    Core base class for AutoBotMemoryGraph.

    Provides initialization, configuration, and foundational methods
    that all mixin classes depend on.

    This class is not meant to be used directly. Instead, use the
    AutoBotMemoryGraph class which combines this core with all mixins.
    """

    def __init__(
        self,
        chat_history_manager: Any | None = None,
        knowledge_base: Any | None = None,
    ) -> None:
        """Initialize the memory graph core.

        Args:
            chat_history_manager: Optional ChatHistoryManager instance to wire in
                so memory graph mixins can read/write chat history. Restored in
                #6613 — the kwarg was lost in a refactor but
                ``chat_history/base.py`` still passes it.
            knowledge_base: Optional KnowledgeBase used as an "embeddings
                available" flag by the entity paths. Restored in #13811 — the
                same loss as ``chat_history_manager`` above, one refactor later.

        ``knowledge_base`` and ``search_cache`` were both dropped when #716 split
        the ``autobot_memory_graph.py`` monolith into this package, while their
        readers came across intact: ``entities.py`` still reads
        ``self.knowledge_base`` three times and calls ``self.search_cache.clear()``
        three times. Neither had a default here, so every read raised
        ``AttributeError`` rather than taking the disabled branch it was written
        for — ``create_entity`` wrote the entity to Redis and *then* raised, so
        the row persisted while the caller got a 500 (#13811).

        They are restored as **state with a default**, not resolved eagerly:

        * The pre-#716 default was exactly ``self.knowledge_base = None``,
          populated best-effort during ``initialize()`` and reset to ``None``
          whenever that failed. ``None`` is therefore a supported, intended
          state, not a degraded one — and all three readers only test it for
          truthiness, never calling a method on it.
        * Building a ``KnowledgeBase`` here instead would switch on
          ``_generate_entity_embedding``, which stores a *str* into
          ``embedding_cache``, declared ``Dict[str, List[float]]`` below. That
          path has never run, and turning it on is a change to make once it
          stores an embedding rather than a sentence — filed as #17967.

        Injecting is what #13811 asks for, and it keeps the loud failure loud:
        ``getattr(self, "knowledge_base", None)`` at the three call sites would
        have silenced the crash while leaving the attribute permanently absent.
        """
        self.redis_client: Any | None = None
        self.chat_history_manager: Any | None = chat_history_manager
        self.knowledge_base: Any | None = knowledge_base
        self.search_cache: LRUCache = LRUCache(maxsize=SEARCH_CACHE_MAXSIZE)
        self.embedding_cache: Dict[str, List[float]] = {}
        self.embedding_model_name: str = config.embedding_model
        self.embedding_dimensions: int = config.embedding_dimensions
        self._initialized: bool = False
        self._init_flight: SingleFlight[None, bool] = SingleFlight()
        self.index_name: str = f"{config.index_prefix}:idx"

    @property
    def initialized(self) -> bool:
        """Public readiness flag — True once ``initialize()`` has completed.

        Exposes the private ``_initialized`` state so callers (e.g. the
        Graph-RAG health probe, #12316) can read readiness without touching a
        private attribute or triggering ``AttributeError``.
        """
        return self._initialized

    def ensure_initialized(self) -> None:
        """Sync guard — raise if ``initialize()`` has not been awaited.

        Mixin methods call this before performing operations that require the
        Redis client and search index. Restored in #6613 — multiple call sites
        in user_session.py / property_graph_mixin.py / queries.py / relations.py
        rely on it but the method had been removed in a refactor.
        """
        if not self._initialized:
            raise RuntimeError("AutoBotMemoryGraph not initialized — call await initialize() first")

    async def initialize(self) -> bool:
        """
        Initialize Redis connection and search indexes.

        This method is idempotent and thread-safe.

        Returns:
            True once the graph is usable.

        #12873: this used to be declared ``-> None`` and returned nothing, but
        ``chat_history/base.py`` does ``initialized = await
        memory_graph.initialize()`` and then ``if initialized:``. A SUCCESSFUL
        init therefore returned None, which is falsy, so conversation entity
        tracking was disabled on every boot while the graph itself was fine —
        and nothing logged an error, because nothing had failed. That is why
        #12780's fix removed the visible errors without recovering the feature.
        """
        if self._initialized:
            logger.debug("AutoBotMemoryGraph already initialized")
            return True
        return await self._init_flight.run(None, self._open_graph)

    async def _open_graph(self) -> bool:
        try:
            # Initialize Redis client
            # RediSearch FT.CREATE only operates on Redis logical DB 0.
            # Both the FT indexes (memory_entity_idx, memory_fulltext_idx) and
            # the data keys (memory:entity:*, memory:relations:*) must live on
            # the same DB.  The "memory" alias maps to DB 0 for exactly this
            # purpose — see autobot_shared/redis_management/types.py _ALIASES.
            # Fixed by #9943 (same root cause as #9904).
            self.redis_client = await get_async_redis_client(database="memory")

            # Create search indexes if they don't exist
            await self._create_search_indexes()

            if self._init_flight.abandoned():  # close() stopped waiting: release the client, publish nothing
                await self._close_client()
                return False

            self._initialized = True
            logger.info("AutoBotMemoryGraph initialized successfully")
            return True

        except Exception as e:
            logger.error(f"Failed to initialize AutoBotMemoryGraph: {e}")
            raise

    async def close(self) -> None:
        """Close Redis connection and cleanup resources; a set-up under way is waited for first."""
        await self._init_flight.abandon(SHUTDOWN_SETUP_WAIT_SECONDS, "memory graph set-up")
        await self._close_client()

        self._initialized = False
        self.embedding_cache.clear()
        # Owned by this instance, so cleared here (#13811). ``knowledge_base``
        # deliberately is NOT closed: the pre-#716 monolith constructed its own
        # and closed it, whereas this one is injected, and closing a caller's
        # object is not this class's to do.
        self.search_cache.clear()

    async def _close_client(self) -> None:
        """Close the Redis client, if there is one; a failure is logged."""
        if self.redis_client:
            try:
                # redis-py's async client deprecated close() (which now returns
                # None) in favour of aclose(); awaiting the None return raised
                # "object NoneType can't be used in 'await' expression" on every
                # shutdown. Prefer aclose() and only await an awaitable result.
                closer = getattr(self.redis_client, "aclose", None) or self.redis_client.close
                result = closer()
                if inspect.isawaitable(result):
                    await result
                logger.info("AutoBotMemoryGraph closed successfully")
            except Exception as e:
                logger.error(f"Error closing AutoBotMemoryGraph: {e}")

    async def _create_search_indexes(self) -> None:
        """
        Create the RediSearch FT indexes for entity/full-text search.

        Delegates to the canonical ``ensure_indexes`` coroutine in
        ``semantic_search`` (the single source of the FT.CREATE schema for
        ``memory_entity_idx`` / ``memory_fulltext_idx`` over ``memory:entity:*``
        JSON keys).  Without this call the production init path created no
        index, so FT.SEARCH always degraded to the slow SCAN fallback (#9943).

        Imported lazily because ``semantic_search`` imports from this module
        at import time (circular-import guard).

        Issue #665 / #9943: Helper for initialize().
        """
        from .semantic_search import ensure_indexes

        # ensure_indexes performs its own per-index existence check and swallows
        # creation errors with a warning, so initialization is never blocked.
        await ensure_indexes(self.redis_client)
        # #18825: the owner TAG fields; FT.CREATE above is skipped on an existing index.
        from .owner_index import ensure_owner_fields

        await ensure_owner_fields(self.redis_client)

    async def _check_index_exists(self, index_name: str) -> bool:
        """
        Check if a Redis search index exists.

        Issue #665: Helper for _create_search_indexes()

        Args:
            index_name: Name of the index to check

        Returns:
            True if index exists, False otherwise
        """
        try:
            if not self.redis_client:
                return False

            # Try to get index info
            # This is a simplified check
            info = await self.redis_client.execute_command("FT.INFO", index_name)
            return info is not None

        except Exception:
            # Index doesn't exist or error occurred
            return False


# ============================================================================
# PUBLIC EXPORTS
# ============================================================================

__all__ = [
    # Core class
    "AutoBotMemoryGraphCore",
    # Constants
    "ENTITY_TYPES",
    "CORE_RELATION_TYPES",
    "IDENTITY_RELATION_TYPES",
    "RELATION_TYPES",
    "RELATION_TYPE_ALIASES",
    "ACTIVITY_ENTITY_TYPES",
    "VALID_ACTIVITY_TYPES",
    "OUTGOING_DIRECTIONS",
    "INCOMING_DIRECTIONS",
    # Helpers
    "canonical_relation_type",
    "canonical_relation_filter",
    "relation_type_matches",
    # Config
    "config",
]
