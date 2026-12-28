# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Agent capability indexing into KB (GH#8244).

When agents are hired, their capabilities are indexed into the company's agents
collection ``company:{company_id}:agents`` so they can be discovered via RAG queries
(\"who can handle security audits?\", \"who has cloud devops experience?\").

On agent capability update or termination, documents are updated or deleted.
"""

import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple

from autobot_shared.logging_manager import get_logger
from knowledge import get_knowledge_base

from .collections import KbCollectionManager, company_collection

logger = get_logger(__name__)

#: The id, text and metadata of one document.
Document = Tuple[str, str, Dict[str, Any]]


async def _fetch_agent_rows(agent_ids: Sequence[str], company_id: str) -> List[Dict[str, Any]]:
    """Read the agents and the agents that report to them, in one query. An agent that is not there has no row.

    A document names the agent's manager, so the direct reports of a renamed manager change with it.

    The company is bound as a UUID: as text it reaches PostgreSQL as VARCHAR, which the column does not compare with.
    """
    from sqlalchemy import bindparam, text

    from user_management.database import get_async_session_factory

    query = text("""
                SELECT aon.agent_id, aon.name, aon.title, aon.org_role,
                       aon.capabilities, aon.reports_to,
                       mgr.name AS manager_name
                FROM agent_org_nodes aon
                LEFT JOIN agent_org_nodes mgr
                       ON mgr.agent_id = aon.reports_to AND mgr.company_id = aon.company_id
                WHERE aon.company_id = :company_id
                  AND (aon.agent_id IN :agent_ids OR aon.reports_to IN :agent_ids)
            """).bindparams(
        bindparam("agent_ids", value=list(agent_ids), expanding=True), company_id=uuid.UUID(company_id)
    )
    factory = get_async_session_factory()
    async with factory() as session:
        result = await session.execute(query)
        return [dict(row) for row in result.mappings().all()]


class AgentCapabilityIndexer:
    """Indexes agent capabilities into the company KB agents collection."""

    @classmethod
    def _collection_name(cls, company_id: str) -> str:
        """Return the canonical collection name for agent capabilities."""
        return company_collection(company_id, KbCollectionManager.AGENTS_SUFFIX)

    @classmethod
    def _doc_id(cls, agent_id: str) -> str:
        """Return the canonical document ID for an agent capability document."""
        return f"agent:{agent_id}"

    async def index(
        self,
        agent_id: str,
        company_id: str,
        agent_name: str,
        title: str,
        role: str,
        capabilities: str,
        manager_name: Optional[str] = None,
    ) -> str:
        """Index agent capabilities into the company agents collection.

        Reads agent name, title, role, capabilities text and creates a document
        in the company:agents collection keyed by agent_id. Old documents are
        deleted and new ones inserted (upsert).

        Args:
            agent_id: Unique agent identifier
            company_id: Company that owns the agent
            agent_name: Display name for the agent
            title: Agent's title/role
            role: Agent's functional role
            capabilities: Freetext description of capabilities
            manager_name: Optional manager name for reporting structure

        Returns:
            The document ID inserted (format: ``agent:{agent_id}``).
        """
        document = self._document(
            company_id,
            {
                "agent_id": agent_id,
                "name": agent_name,
                "title": title,
                "org_role": role,
                "capabilities": capabilities,
                "manager_name": manager_name,
            },
        )
        await self._upsert(company_id, *document)
        return document[0]

    @classmethod
    def _document(cls, company_id: str, row: Dict[str, Any]) -> Document:
        """The id, text and metadata of one agent's capability document."""
        name, title, manager_name = row.get("name") or "", row.get("title") or "", row.get("manager_name")
        content = f"Agent {name} ({title}) handles: {row.get('capabilities') or ''}."
        metadata: Dict[str, Any] = {
            "agent_id": row["agent_id"],
            "company_id": company_id,
            "agent_name": name,
            "title": title,
            "role": row.get("org_role") or "",
        }
        if manager_name:
            content += f" Reports to: {manager_name}."
            metadata["manager_name"] = manager_name
        return cls._doc_id(row["agent_id"]), content, metadata

    async def index_many(self, agent_ids: Sequence[str], company_id: str) -> List[str]:
        """Index agents of one company, and who reports to them: one query and one write, however many there are.

        Returns the ids of the documents written. An agent that is not in the table is logged and left out.
        Raises what the database or the vector store raises, so the caller can record that nothing was written.
        """
        rows = await _fetch_agent_rows(agent_ids, company_id)
        for missing in sorted(set(agent_ids) - {row["agent_id"] for row in rows}):
            logger.warning("Agent %s not found in agent_org_nodes; skipping capability index", missing)
        documents = [self._document(company_id, row) for row in rows]
        if documents:
            await self._write(company_id, documents)
        return [doc_id for doc_id, _content, _metadata in documents]

    async def index_from_db(self, agent_id: str, company_id: str) -> Optional[str]:
        """Index one agent from agent_org_nodes; None if it is not there. Raises like :meth:`index_many`."""
        doc_id = self._doc_id(agent_id)
        return doc_id if doc_id in await self.index_many([agent_id], company_id) else None

    async def remove(self, agent_id: str, company_id: str) -> None:
        """Remove agent capability document from the company agents collection.

        Called when agent is terminated or deleted.

        Args:
            agent_id: Agent to remove
            company_id: Company that owns the agent
        """
        doc_id = self._doc_id(agent_id)
        await self._delete(company_id, doc_id)

    async def _write(self, company_id: str, documents: Sequence[Document]) -> None:
        """Write the documents into the company agents collection in one call."""
        kb = await get_knowledge_base()
        collection = await kb._async_chroma_client.get_or_create_collection(
            name=self._collection_name(company_id),
            metadata={"entity_type": "company", "entity_id": company_id},
        )
        ids, contents, metadatas = (list(column) for column in zip(*documents))
        await collection.upsert(ids=ids, documents=contents, metadatas=metadatas)
        logger.info("Indexed %d agent capability document(s) of company %s", len(ids), company_id)

    async def _upsert(
        self,
        company_id: str,
        doc_id: str,
        content: str,
        metadata: Dict[str, Any],
    ) -> None:
        """Upsert document into the company agents collection."""
        try:
            await self._write(company_id, [(doc_id, content, metadata)])
        except Exception as e:
            logger.exception(
                "Failed to upsert agent capability %s for company %s: %s",
                doc_id,
                company_id,
                str(e),
            )

    async def _delete(
        self,
        company_id: str,
        doc_id: str,
    ) -> None:
        """Delete document from the company agents collection."""
        try:
            kb = await get_knowledge_base()
            collection_name = self._collection_name(company_id)
            try:
                collection = await kb._async_chroma_client.get_collection(collection_name)
            except Exception:
                logger.debug("Agent collection %s not found; nothing to delete", collection_name)
                return

            await collection.delete(ids=[doc_id])
            logger.info("Deleted agent capability: doc_id=%s, company_id=%s", doc_id, company_id)
        except Exception as e:
            logger.exception(
                "Failed to delete agent capability %s for company %s: %s",
                doc_id,
                company_id,
                str(e),
            )


__all__ = ["AgentCapabilityIndexer"]
