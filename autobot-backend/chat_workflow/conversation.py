# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Conversation history management for chat workflow.

The LLM context of a session is a projection of ``chat_sessions``, the one
system of record for conversation turns (#18293): read through
``ChatHistoryManager.load_session`` and cached under ``chat:conversation:{id}``.
This module writes no durable copy of a turn. The completed turn reaches
``chat_sessions`` through ``ChatWorkflowManager._persist_workflow_messages``
(and ``LLMHandlerMixin._save_to_chat_history`` for terminal interpretations).

It never reads the retired legacy transcripts: ownership of a legacy file cannot
be proven from current state, and an ownerless session id is granted to whoever
asks (``legacy_migration``), so serving one as context would hand another user's
conversation to a claimer. A session with no turns in ``chat_sessions`` starts
with no prior context until an approved #17038 backfill moves its legacy turns in.
"""

import asyncio
import json
import time
from typing import Dict, List, Optional

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from autobot_shared.ssot_constants import REDIS_KEY
from autobot_shared.store_authority import system_of_record
from chat_history.conversation_tombstone import (
    REDIS_REACQUIRE_INTERVAL_S,
    get_chat_async_redis,
    is_deleted,
    run_unless_deleted,
)
from chat_history.rolling_summary import schedule_refresh

from .models import WorkflowSession
from .typed_values import mask_replies

logger = get_logger(__name__)

#: This module writes the chat:conversation:* LLM-context cache, a projection
#: of chat_sessions; the lookup fails loudly if that declaration ever goes away.
SYSTEM_OF_RECORD = system_of_record("chat_sessions")


async def _write_history_cache(redis, session_id: str, key: str, value: str, ttl: int) -> bool:
    """SET the ``chat:conversation:*`` cache entry unless the session is tombstoned; True when written (#23333).

    The write itself is spelled here, on the redis transaction, so this module stays the one declared
    writer of the cache (#18293); the tombstone module owns only the WATCH/EXISTS/MULTI/EXEC skeleton.
    """
    return await run_unless_deleted(redis, session_id, lambda redis_pipe: redis_pipe.set(key, value, ex=ttl))


class ConversationHandlerMixin:
    """Mixin for conversation history management."""

    def _get_conversation_key(self, session_id: str) -> str:
        """Generate Redis key for conversation history."""
        return f"{REDIS_KEY.CHAT_CONVERSATION_PREFIX}{session_id}"

    _redis_retry_at: float = 0.0  # monotonic time before which a missing client is not asked for again

    async def _chat_redis(self):
        """The chat Redis client, re-acquired when init found none (Redis disabled or down); may be None.

        The accessor is not cheap while Redis is disabled (it logs per call) or down with the breaker still closed
        (it tries a connect), so after a None the next ask waits ``REDIS_REACQUIRE_INTERVAL_S`` (#23287).
        """
        if self.redis_client is not None:
            return self.redis_client
        now = time.monotonic()
        if now < self._redis_retry_at:
            return None
        self._redis_retry_at = now + REDIS_REACQUIRE_INTERVAL_S  # set first: a raising accessor is limited too
        self.redis_client = await get_chat_async_redis()
        return self.redis_client

    async def _try_redis_history(self, session_id: str) -> List[Dict[str, str]] | None:
        """Try to load conversation history from Redis (Issue #332 - extracted helper).

        Returns:
            History list if found, None if not found or on timeout. Non-timeout errors propagate
            to the callers, which log them.
        """
        client = await self._chat_redis()
        if client is None:
            return None

        key = self._get_conversation_key(session_id)
        try:
            if await is_deleted(client, session_id):  # #23333: a tombstoned chat never serves its leftover
                return None
            history_json = await asyncio.wait_for(client.get(key), timeout=config.timeout.redis_op)
            if history_json:
                logger.debug("Loaded conversation history from Redis for session %s", session_id)
                return json.loads(history_json)
        except asyncio.TimeoutError:
            logger.warning(
                "Redis get timeout after %.1fs for session %s, falling back to file",
                config.timeout.redis_op,
                session_id,
            )
        return None

    async def _project_from_chat_sessions(self, session_id: str) -> List[Dict[str, str]] | None:
        """The session's completed exchanges from chat_sessions, or None if it cannot be read.

        None (an unreadable session) is kept apart from ``[]`` (a session with no
        completed turns) so the first is logged as the error it is.
        """
        from chat_history.turn_projection import load_turn_pairs

        return await load_turn_pairs(session_id)

    async def _cache_is_stale(self, session_id: str, history: List[Dict[str, str]]) -> bool:
        """True when the cached copy differs from *history*; an unreadable cache is not a reason to drop *history*."""
        try:
            return await self._try_redis_history(session_id) != history
        except Exception as e:  # noqa: BLE001 - Redis down / invalid cached JSON: the durable projection still serves
            logger.warning("Conversation history cache comparison failed for session %s: %r", session_id, e)
            return False

    async def _load_conversation_history(self, session_id: str) -> List[Dict[str, str]]:
        """LLM context: projected from chat_sessions (the system of record), else the cache, else nothing (#18293).

        #21847: the durable projection is authoritative. The Redis copy is only a projection of it, so a
        short or stale cache must never win over chat_sessions; it is served only when chat_sessions
        cannot be read, and is refreshed from the projection whenever that is read.
        """
        try:
            history = await self._project_from_chat_sessions(session_id)
            if history is None:  # unreadable: a cached projection is better than none, never a legacy transcript
                return await self._try_redis_history(session_id) or []
            if history and await self._chat_redis() is not None and await self._cache_is_stale(session_id, history):
                fire_and_forget(  # #21847: no Redis write per turn when the cache already equals the projection
                    self._save_conversation_history(session_id, history),
                    name="conversation-history-cache-refill",
                )
            return history
        except Exception as e:
            logger.error("Failed to load conversation history: %s", e)
            return []

    async def _drop_cached_history(self, session_id: str) -> None:
        """Best-effort, bounded delete of the cached history so an older entry cannot be read back (#20921)."""
        try:
            await asyncio.wait_for(
                self.redis_client.delete(self._get_conversation_key(session_id)),
                timeout=config.timeout.redis_op,
            )
        except Exception as e:  # noqa: BLE001 - incl. TimeoutError; the durable projection still wins on load
            logger.warning("Could not invalidate conversation history cache for session %s: %r", session_id, e)

    async def _save_conversation_history(self, session_id: str, history: List[Dict[str, str]]):
        """Refill the Redis history cache; a write that fails or times out invalidates the key (#20921).

        Choice: invalidate rather than leave the previous entry. A timed-out SET may or may not have
        applied, so the old value is unknowable; a missing key is always safe because the cache is a
        projection of chat_sessions (the system of record) and the load path reads the durable store
        first (#21847), serving the cache only when chat_sessions is unreadable. If the bounded delete
        also fails, the load still prefers chat_sessions and the entry expires with its TTL.
        """
        client = await self._chat_redis()
        if client is None:
            return
        try:
            written = await asyncio.wait_for(  # the one write point: refused while the delete tombstone exists (#23333)
                _write_history_cache(
                    client,
                    session_id,
                    self._get_conversation_key(session_id),
                    json.dumps(history),
                    self.conversation_history_ttl,
                ),
                timeout=config.timeout.redis_op,
            )
            if written:
                logger.debug("Saved conversation history for session %s to Redis", session_id)
            else:  # deleted, or a connection error inside the transaction, which reads the same (#24448)
                logger.info("Conversation history of session %s not cached", session_id)
                await self._drop_cached_history(session_id)
        except asyncio.TimeoutError:
            logger.warning(
                "Redis set timeout after %gs for session %s - invalidating cached history",
                config.timeout.redis_op,
                session_id,
            )
            await self._drop_cached_history(session_id)
        except Exception as e:
            logger.error("Failed to save conversation history to Redis: %s", e)
            await self._drop_cached_history(session_id)

    def _handle_existing_user_entry(
        self,
        last_entry: Dict[str, str],
        llm_response: str,
        session_id: str,
    ) -> None:
        """Handle case where last entry has same user message.

        Issue #620.

        Args:
            last_entry: The last entry in conversation history
            llm_response: New LLM response to merge
            session_id: Session identifier for logging
        """
        existing_response = last_entry.get("assistant", "")
        if not existing_response:
            last_entry["assistant"] = llm_response
            logger.debug(
                "[_persist_conversation] Filled placeholder entry for session %s",
                session_id,
            )
        elif llm_response not in existing_response:
            last_entry["assistant"] = f"{existing_response}\n\n{llm_response}"
            logger.debug(
                "[_persist_conversation] Appended to existing entry for session %s (deduplication)",
                session_id,
            )
        else:
            logger.debug(
                "[_persist_conversation] Skipped duplicate response for session %s",
                session_id,
            )

    def _update_conversation_history(
        self,
        session: WorkflowSession,
        message: str,
        llm_response: str,
        session_id: str,
    ) -> None:
        """Update session conversation history with deduplication.

        Issue #620. A turn the trim evicts is still in chat_sessions, which the rolling summary (#20852) reads.

        Args:
            session: Workflow session object
            message: User message
            llm_response: LLM response
            session_id: Session identifier for logging
        """
        if session.conversation_history:
            last_entry = session.conversation_history[-1]
            if last_entry.get("user") == message:
                self._handle_existing_user_entry(last_entry, llm_response, session_id)
            else:
                session.conversation_history.append({"user": message, "assistant": llm_response})
        else:
            session.conversation_history.append({"user": message, "assistant": llm_response})

        if len(session.conversation_history) > 10:
            session.conversation_history = session.conversation_history[-10:]

    async def _persist_conversation(
        self,
        session_id: str,
        session: WorkflowSession,
        message: str,
        llm_response: str,
        model: Optional[str] = None,
    ):
        """Record a completed exchange in the session's LLM context and its cache.

        Issue #620. #18293: this writes no durable copy of the turn -- the turn's
        one durable home is chat_sessions, written by the caller's
        ``_persist_workflow_messages`` (or ``_save_to_chat_history``). The
        in-process history and the ``chat:conversation:*`` cache updated here
        are projections of it, re-derived by ``_load_conversation_history``.

        Args:
            session_id: Session identifier
            session: Workflow session object
            message: User message
            llm_response: LLM response
            model: The model the turn used; the rolling-summary refresh folds with it (#20852)
        """
        llm_response = mask_replies([llm_response])[0]  # #24000: history and its cache hold no typed password
        self._update_conversation_history(session, message, llm_response, session_id)
        # #20852: fold the older turns off the reply path, from the durable history.
        schedule_refresh(session, model)

        await self._save_conversation_history(session_id, session.conversation_history)

    async def _persist_turn(
        self,
        session_id: str,
        session: WorkflowSession,
        message: str,
        llm_response: str,
        model: Optional[str],
        workflow_messages: list,
        all_llm_responses: List[str],
        **persist_kwargs,
    ):
        """Commit the turn to chat_sessions, then publish the Redis context cache -- in that order (#23287).

        The cache is a projection of chat_sessions, so it may only ever hold a reply chat_sessions accepted.
        When the durable write fails nothing is cached (and the in-process history is not extended), so a later
        fallback read cannot serve a reply the system of record never saw. Returns the proof message or None.
        """
        all_llm_responses = mask_replies(all_llm_responses)  # #24000
        try:
            proof = await self._persist_workflow_messages(
                session_id, workflow_messages, all_llm_responses, raise_on_failure=True, **persist_kwargs
            )
        except Exception:  # noqa: BLE001 - already logged with traceback by the writer
            return None
        await self._persist_conversation(session_id, session, message, llm_response, model=model)
        return proof

    def _register_user_message_in_history(self, session: WorkflowSession, message: str) -> None:
        """
        Register user message in session history immediately (before LLM call).

        Issue #715: Fixes race condition where concurrent messages don't see
        each other's context. By adding the user message to conversation_history
        immediately (with empty assistant placeholder), subsequent concurrent
        messages will at least see the user part of previous messages in context.

        This is called before the LLM generates a response. The placeholder
        assistant response will be updated by _persist_conversation once the
        actual response is ready.

        Args:
            session: Workflow session object
            message: User message to register
        """
        # Check if this message is already registered (deduplication)
        if session.conversation_history:
            last_entry = session.conversation_history[-1]
            if last_entry.get("user") == message:
                # Already registered (possibly from a retry or rapid double-send)
                logger.debug("[_register_user_message] Message already in history, skipping")
                return

        # Add user message with empty placeholder for assistant response
        # The placeholder will be filled by _persist_conversation
        session.conversation_history.append(
            {
                "user": message,
                "assistant": "",  # Placeholder, will be updated when response is ready
            }
        )
        logger.debug(
            "[_register_user_message] Registered user message in history " "(history length: %d)",
            len(session.conversation_history),
        )
