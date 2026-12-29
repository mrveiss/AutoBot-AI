# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
AgentDiaryService — per-agent cross-session journal stored as KB facts.

Each diary entry is a KB fact whose metadata carries the agent_name,
session_id, and topic so entries can be retrieved or searched per agent
without touching any other KB content.
"""

import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List

from autobot_shared.embedding_model import SearchFailedError
from autobot_shared.logging_manager import get_logger
from knowledge.search_filters import filter_for_user_id
from knowledge.where_combine import and_where
from knowledge.write_scope import internal_write_scope

logger = get_logger(__name__)


async def _get_kb():
    """Module-level thin wrapper so tests can patch ``memory.agent_diary._get_kb``."""
    from knowledge._composed import get_knowledge_base

    return await get_knowledge_base()


class AgentDiaryService:
    """Persistent per-agent journal backed by the knowledge base.

    Entries are stored as KB facts with category ``AGENT_DIARY`` and
    ``source`` set to the agent name so they are easily filtered.

    Usage::

        diary = AgentDiaryService()
        fact_id = await diary.write("my_agent", session_id, "processed X", topic="work")
        entries  = await diary.read("my_agent", last_n=20)
        hits     = await diary.search("my_agent", "processed X")
    """

    CATEGORY = "AGENT_DIARY"
    # Issue #3808: generous fetch window — filters by category+source narrow it down
    _DIARY_FETCH_LIMIT = 500

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def _entry_metadata(self, agent_name: str, session_id: str, topic: str, user_id: str | None) -> Dict[str, Any]:
        """The metadata of one diary entry; the writing session's user, when known, owns it privately."""
        metadata: Dict[str, Any] = {
            "category": self.CATEGORY,
            "source": agent_name,
            "agent_name": agent_name,
            "session_id": session_id,
            "topic": topic,
            "diary_timestamp": datetime.now(tz=timezone.utc).isoformat(),
        }
        if user_id:
            metadata.update(owner_id=str(user_id), visibility="private")
        return metadata

    async def write(
        self,
        agent_name: str,
        session_id: str,
        entry: str,
        topic: str = "general",
        user_id: str | None = None,
    ) -> str:
        """Write a journal entry as a KB fact, owned by the writing session's user (#16665).

        Args:
            agent_name: Logical name of the agent (used as fact source).
            session_id:  Current processing session identifier.
            entry:       Free-text diary content to persist.
            topic:       Optional topic tag for grouping entries.
            user_id:     The writing session's user; stamped as ``owner_id`` with private visibility.
                         Without one the entry is ownerless, which no read path serves.

        Returns:
            fact_id of the created (or duplicate) KB fact, or ``""`` on error.
        """
        try:
            kb = await _get_kb()
            metadata = self._entry_metadata(agent_name, session_id, topic, user_id)
            with internal_write_scope():
                result = await kb.store_fact(content=entry, metadata=metadata)
            fact_id: str = result.get("fact_id", "")
            logger.debug(
                "AgentDiary write: agent=%s session=%s fact_id=%s status=%s",
                agent_name,
                session_id,
                fact_id,
                result.get("status"),
            )
            return fact_id
        except Exception as exc:
            logger.warning("AgentDiary write failed for agent=%s: %s", agent_name, exc)
            return ""

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    async def read(self, agent_name: str, last_n: int = 10, user_id: str | None = None) -> List[Dict[str, Any]]:
        """Return the last *last_n* diary entries for *agent_name*, newest first.

        Uses a metadata-filtered listing (``get_all_facts``) rather than
        semantic search so that all entries are deterministically retrieved
        regardless of their semantic similarity to a query string.

        Args:
            agent_name: Agent whose entries to retrieve.
            last_n:     Maximum number of entries to return.
            user_id:    The user the entries are read for (#16665): only entries that user may
                        read are returned, and none without a user id.

        Returns:
            List of fact dicts sorted newest-first (may be empty on error).
        """
        try:
            kb = await _get_kb()
            # Issue #3808: pass limit to avoid a full O(n) KB scan.
            # We fetch a generous window so that filtering by category+source
            # still yields enough entries even on large KBs.  The result is then
            # sorted and capped to last_n.
            all_facts = await kb.get_all_facts(limit=self._DIARY_FETCH_LIMIT)
            all_facts = await filter_for_user_id(all_facts, kb, user_id)  # #16665
            entries = [
                f
                for f in all_facts
                if (f.get("metadata") or {}).get("category") == self.CATEGORY
                and (f.get("metadata") or {}).get("source") == agent_name
            ]
            entries.sort(
                key=lambda r: r.get("metadata", {}).get("diary_timestamp", ""),
                reverse=True,
            )
            return entries[:last_n]
        except Exception as exc:
            logger.warning("AgentDiary read failed for agent=%s: %s", agent_name, exc)
            return []

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    async def search(self, agent_name: str, query: str, n: int = 5, user_id: str | None = None) -> List[Dict[str, Any]]:
        """Semantic search within one agent's diary.

        Args:
            agent_name: Agent whose diary to search.
            query:      Free-text search query.
            n:          Maximum number of results.
            user_id:    The user the search runs for (#16665); none returns nothing.

        Returns:
            List of matching result dicts, or empty list on error.
        """
        try:
            kb = await _get_kb()
            filters = and_where({"source": agent_name}, {"category": self.CATEGORY})  # one key per clause
            results = await kb.search(query=query, top_k=n, filters=filters)
            results = await filter_for_user_id(results, kb, user_id)  # #16665
            return results[:n]
        except SearchFailedError:
            raise  # #22373: not "no diary entries"
        except Exception as exc:
            logger.warning(
                "AgentDiary search failed for agent=%s query=%r: %s",
                agent_name,
                query,
                exc,
            )
            return []


async def list_with_diaries(
    agent_names: List[str], last_n: int = 3, user_id: str | None = None
) -> List[Dict[str, Any]]:
    """Return recent diary entries for multiple agents in parallel.

    Args:
        agent_names: Agents to include in the summary.
        last_n:      How many recent entries to fetch per agent.
        user_id:     The user the entries are read for (#16665).

    Returns:
        List of dicts ``{agent_name, recent_entries, entry_count}``,
        one per agent.  Agents with no entries are still included with
        ``recent_entries=[]`` and ``entry_count=0``.
    """
    diary = AgentDiaryService()

    async def _fetch(name: str) -> Dict[str, Any]:
        entries = await diary.read(name, last_n=last_n, user_id=user_id)
        return {
            "agent_name": name,
            "recent_entries": entries,
            "entry_count": len(entries),
        }

    results = await asyncio.gather(*[_fetch(name) for name in agent_names])
    return list(results)


__all__ = ["AgentDiaryService", "list_with_diaries"]
