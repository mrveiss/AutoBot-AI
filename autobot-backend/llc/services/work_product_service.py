# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""WorkProductService — CRUD for LLC work products (GH#8242)."""

import uuid
from typing import List, Optional, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.ssot_constants import QueryDefaults

from ..models.enums import ActivityEventType, WorkProductType
from ..models.work_product import LLCWorkProduct
from .actor import audit, resolve_actor
from .base import LLCServiceBase


class WorkProductService(LLCServiceBase):
    """Creates and retrieves work products; indexing is handled by ArtifactIngestor."""

    async def _add_and_audit(
        self,
        session: AsyncSession,
        product: LLCWorkProduct,
        company_id: str,
        work_item_id: str,
        actor_user_id: Optional[str],
        actor_agent_id: Optional[str],
    ) -> None:
        """Persist a new work product, then audit its creation in the same transaction."""
        session.add(product)
        await session.flush()
        actor = resolve_actor(actor_agent_id, actor_user_id)
        await audit(
            self.activity_log,
            session,
            company_id=company_id,
            actor_type=actor.type,
            actor_id=actor.id,
            event_type=ActivityEventType.WORK_PRODUCT_CREATED,
            entity_type="llc_work_product",
            entity_id=str(product.id),
            after={"work_item_id": work_item_id, "type": product.type.value, "title": product.title},
            metadata=actor.metadata(),
        )

    async def create(
        self,
        session: AsyncSession,
        company_id: str,
        work_item_id: str,
        type: WorkProductType,
        title: str,
        *,
        content_text: Optional[str] = None,
        storage_path: Optional[str] = None,
        url: Optional[str] = None,
        heartbeat_run_id: Optional[str] = None,
        actor_user_id: Optional[str] = None,
        actor_agent_id: Optional[str] = None,
    ) -> LLCWorkProduct:
        """Create a work product and audit it under its actor (none: the system's act, #20101)."""
        product = LLCWorkProduct(
            id=uuid.uuid4(),
            company_id=uuid.UUID(company_id),
            work_item_id=uuid.UUID(work_item_id),
            type=type,
            title=title,
            content_text=content_text,
            storage_path=storage_path,
            url=url,
            heartbeat_run_id=uuid.UUID(heartbeat_run_id) if heartbeat_run_id else None,
        )
        await self._add_and_audit(session, product, company_id, work_item_id, actor_user_id, actor_agent_id)
        return product

    async def list_by_work_item(
        self,
        session: AsyncSession,
        work_item_id: str,
        *,
        limit: int = QueryDefaults.LARGE_BATCH_LIMIT,
        offset: int = 0,
    ) -> Sequence[LLCWorkProduct]:
        result = await session.execute(
            select(LLCWorkProduct)
            .where(LLCWorkProduct.work_item_id == uuid.UUID(work_item_id))
            .order_by(LLCWorkProduct.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return result.scalars().all()

    async def list_indexed_by_project(
        self,
        session: AsyncSession,
        project_id: str,
        *,
        limit: int = QueryDefaults.DEFAULT_PAGE_SIZE,
        offset: int = 0,
    ) -> List[dict]:
        """Return recent KB-indexed artifacts for a project via ChromaDB query.

        Falls back to an empty list if ChromaDB is unavailable.
        """
        # Deferred: importing the llc.kb package from llc.services at module load
        # would cycle through llc.kb.context_builder -> llc.services.
        from ..kb.collections import kb_chroma_client, project_collection

        collection_name = project_collection(project_id)
        try:
            # #19519: the client the collection is created through; the raw
            # client's lookup of a ``:`` name is rejected by ChromaDB.
            client = await kb_chroma_client()
            try:
                collection = await client.get_collection(collection_name)
            except Exception:
                return []

            count = await collection.count()
            if count == 0:
                return []

            n = min(limit, count)
            results = await collection.get(
                limit=n,
                offset=offset,
                include=["documents", "metadatas"],
            )
            ids = results.get("ids", [])
            docs = results.get("documents", [])
            metas = results.get("metadatas", [])
            return [{"id": doc_id, "document": doc, "metadata": meta} for doc_id, doc, meta in zip(ids, docs, metas)]
        except Exception:
            import logging

            logging.getLogger(__name__).exception(
                "WorkProductService.list_indexed_by_project: ChromaDB error for project %s",
                project_id,
            )
            return []
