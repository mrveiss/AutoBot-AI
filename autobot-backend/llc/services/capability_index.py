# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Index what agents can do once the change that wrote them has committed (#14864), and take terminated ones out.

The indexer reads the agents through a session of its own, so it can only see committed rows. Asked inside the
writing transaction it did not find a new agent at all, and the caller waited for the vector store.
"""

import uuid
from typing import List, Sequence, Union

from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.after_commit import defer_until_commit
from autobot_shared.db_session import async_session_scope
from autobot_shared.logging_manager import get_logger

from ..models.activity import ActorType
from ..models.enums import ActivityEventType
from .activity_log import LLCActivityLogService

logger = get_logger(__name__)


def index_after_commit(session: AsyncSession, agent_ids: Sequence[str], company_id: Union[str, uuid.UUID]) -> None:
    """Queue one indexing run for *agent_ids* until *session* commits; a rollback drops it.

    The run is a task of its own, so neither the commit nor the response waits for it.
    """
    agents = list(agent_ids)
    if agents:
        defer_until_commit(
            session, lambda: _index(agents, str(company_id)), f"capability index of {len(agents)} agent(s)"
        )


def remove_after_commit(session: AsyncSession, agent_id: str, company_id: Union[str, uuid.UUID]) -> None:
    """Queue the removal of a terminated agent from the search until *session* commits; a rollback drops it (#24127)."""
    defer_until_commit(session, lambda: _remove(agent_id, str(company_id)), "removal from the capability index")


async def _index(agent_ids: List[str], company_id: str) -> None:
    """Index the agents. A failure goes to the company's activity log, where a person sees it, and is never raised."""
    try:
        from ..kb.capability_indexer import AgentCapabilityIndexer  # noqa: PLC0415 -- loads the knowledge base

        await AgentCapabilityIndexer().index_many(agent_ids, company_id)
    except Exception as exc:
        logger.exception("Capability index failed for %d agent(s) of company %s", len(agent_ids), company_id)
        await _record_failure(agent_ids, company_id, type(exc).__name__)


async def _remove(agent_id: str, company_id: str) -> None:
    """Remove one agent's document. A failure is recorded like one of :func:`_index`: the agent is still found."""
    try:
        from ..kb.capability_indexer import AgentCapabilityIndexer  # noqa: PLC0415 -- loads the knowledge base

        await AgentCapabilityIndexer().remove(agent_id, company_id)
    except Exception as exc:
        logger.exception("Agent %s could not be removed from the search of company %s", agent_id, company_id)
        await _record_failure([agent_id], company_id, type(exc).__name__, step="removal")


async def _record_failure(agent_ids: List[str], company_id: str, reason: str, **details: str) -> None:
    try:
        from user_management.database import get_async_session_factory  # noqa: PLC0415 -- as the other llc jobs do

        log = LLCActivityLogService()
        async with async_session_scope(get_async_session_factory()) as session:
            await log.record(
                session,
                company_id=company_id,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                event_type=ActivityEventType.AGENT_CAPABILITY_INDEX_FAILED,
                entity_type="company",
                entity_id=company_id,
                metadata={"agent_ids": agent_ids, "reason": reason, **details},
            )
    except Exception:
        logger.exception("The failed capability index of company %s could not be recorded", company_id)


__all__ = ["index_after_commit", "remove_after_commit"]
