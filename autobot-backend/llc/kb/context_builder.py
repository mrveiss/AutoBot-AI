# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC Heartbeat context builder — parallel RAG assembly (GH#8236).

Assembles rich agent context from company goals, projects, agent memory, and
similar past work items. Queries happen in parallel for performance (P95 ≤ 2s).
"""

import asyncio
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from knowledge.provenance import document_origins

from ..company_scope import belongs_to_company
from ..config import AGENT_API_BASE_URL, AGENT_API_KEY_PLACEHOLDER
from ..services.company_os.errors import CompanyOsError, CompanyOsNotFound
from ..services.goal import GoalService
from ..services.work_item_service import WorkItemService
from .inheritance import KbInheritanceResolver
from .rag_assembler import AssemblerProfile, LLCRAGAssembler

logger = get_logger(__name__)


class HeartbeatContextBuilder:
    """Build rich context payload for agent heartbeat runs (GH#8236).

    Assembles parallel RAG queries over company/project/agent KB collections,
    plus goal ancestry and past work summaries. Final payload stored compressed
    in heartbeat_run.context_snapshot.
    """

    def __init__(
        self,
        rag_assembler: LLCRAGAssembler,
        goal_service: GoalService,
        work_item_service: WorkItemService,
        inheritance_resolver: Optional[KbInheritanceResolver] = None,
    ):
        """Initialize builder with services.

        Args:
            rag_assembler: RAG service for KB queries
            goal_service: Goal ancestry and retrieval
            work_item_service: Work item details and history
            inheritance_resolver: KB inheritance resolver (GH#8241), optional for backwards compat
        """
        self.rag_assembler = rag_assembler
        self.goal_service = goal_service
        self.work_item_service = work_item_service
        self.inheritance_resolver = inheritance_resolver or KbInheritanceResolver(rag_assembler)

    async def build(
        self,
        session: AsyncSession,
        agent_id: str,
        work_item_id: uuid.UUID,
        context_mode: str = "fat",
        *,
        company_id: str,
    ) -> Dict[str, Any]:
        """Build heartbeat context for an agent.

        Args:
            session: DB session
            agent_id: Agent ID
            work_item_id: Work item being checked out
            context_mode: "thin" (minimal) or "fat" (rich, GH#8236)
            company_id: Caller's tenant scope (#13756). Keyword-only and
                required — the work item is fetched under this scope, so an
                item belonging to another company is reported as missing.

        Returns:
            Dict with assembled context, ready to compress and store.

        Raises:
            ValueError: If work_item_id is not found within ``company_id``
        """
        if context_mode == "thin":
            return await self._build_thin(session, agent_id, work_item_id, company_id=company_id)
        elif context_mode == "fat":
            return await self._build_fat(session, agent_id, work_item_id, company_id=company_id)
        else:
            raise CompanyOsError(f"Unknown context_mode: {context_mode}")

    async def _build_thin(
        self,
        session: AsyncSession,
        agent_id: str,
        work_item_id: uuid.UUID,
        *,
        company_id: str,
    ) -> Dict[str, Any]:
        """Build minimal context for quick heartbeat startup.

        Returns:
            Dict with work_item_id, api_base, agent_api_key
        """
        work_item = await self.work_item_service.get(session, work_item_id, company_id=company_id)
        if work_item is None:
            raise CompanyOsNotFound(f"Work item {work_item_id} not found")

        return {
            "work_item_id": str(work_item_id),
            "api_base": AGENT_API_BASE_URL,
            "agent_api_key": AGENT_API_KEY_PLACEHOLDER,
        }

    async def _gather_rag_results(
        self,
        company_collections: List,
        company_id: str,
        project_id: Optional[str],
        agent_id: str,
        work_item_id: uuid.UUID,
        query_text: str,
    ) -> list:
        """Run the company/project/agent RAG queries in parallel (helper for _build_fat)."""
        company_task = (
            self.inheritance_resolver.search_with_collections(
                collections=company_collections,
                query_text=query_text,
                top_k=5,
            )
            if company_collections and hasattr(self.inheritance_resolver, "search_with_collections")
            else asyncio.sleep(0)
        )

        project_task = (
            self.rag_assembler.assemble(
                company_id=company_id,
                profile=AssemblerProfile.HEARTBEAT,
                project_id=project_id,
                agent_id=None,
                work_item_id=work_item_id,
                query_text=query_text,
            )
            if project_id
            else asyncio.sleep(0)
        )

        agent_task = (
            self.rag_assembler.assemble(
                company_id=company_id,
                profile=AssemblerProfile.HEARTBEAT,
                project_id=None,
                agent_id=agent_id,
                work_item_id=work_item_id,
                query_text=query_text,
            )
            if hasattr(self.rag_assembler, "assemble")
            else asyncio.sleep(0)
        )

        return await asyncio.gather(
            company_task,
            project_task,
            agent_task,
            return_exceptions=True,
        )

    async def _build_fat(
        self,
        session: AsyncSession,
        agent_id: str,
        work_item_id: uuid.UUID,
        *,
        company_id: str,
    ) -> Dict[str, Any]:
        """Build rich context with parallel RAG queries (GH#8236).

        DB-dependent steps run sequentially first to avoid sharing an AsyncSession
        across concurrent tasks (GH#8566). RAG queries (no session) then run in
        parallel for performance (P95 ≤ 2s total).

        Returns:
            Dict with goal_ancestry, company_context, project_context, agent_memory,
            similar_past_work, acceptance_criteria, work_item_detail
        """
        work_item = await self.work_item_service.get(session, work_item_id, company_id=company_id)
        if work_item is None:
            raise CompanyOsNotFound(f"Work item {work_item_id} not found")

        # The scope every downstream RAG/goal lookup runs under is the caller's,
        # never the fetched row's (#13756). The row is only reachable under that
        # scope now, so a mismatch means the store ignored the filter.
        if not belongs_to_company(work_item, company_id):
            raise CompanyOsNotFound(f"Work item {work_item_id} not found")

        project_id = str(work_item.project_id) if work_item.project_id else None
        query_text = f"{work_item.title}\n{work_item.description or ''}"

        # Step 1: Resolve inheritance collection chain from DB (sequential — session safety).
        company_collections: List = []
        if hasattr(self.inheritance_resolver, "get_query_collections"):
            try:
                company_collections = await self.inheritance_resolver.get_query_collections(session, company_id)
            except Exception as e:
                logger.warning("Failed to resolve KB collections for company %s: %s", company_id, e)

        # Step 2: Fetch similar completed items from DB (sequential — session safety).
        past_work = await self._get_similar_completed_items(session, project_id, query_text, max_results=3)

        # Step 2b: Fetch agent wiki entries (DB, sequential — session safety; GH#9021).
        agent_wiki_md = await self._get_agent_wiki(session, agent_id, work_item.company_id)

        # Step 3: Parallel RAG queries — no session needed after this point (GH#8566).
        rag_results = await self._gather_rag_results(
            company_collections, company_id, project_id, agent_id, work_item_id, query_text
        )

        company_ctx_raw = rag_results[0] if not isinstance(rag_results[0], Exception) else None
        project_ctx_raw = rag_results[1] if not isinstance(rag_results[1], Exception) else None
        agent_mem_raw = rag_results[2] if not isinstance(rag_results[2], Exception) else None

        # Normalize all three contexts to the same {chunks, sources} dict shape (GH#8567).
        company_ctx = self._format_inherited_context(company_ctx_raw)
        project_ctx = self._normalize_rag_context(project_ctx_raw)
        agent_mem = self._normalize_rag_context(agent_mem_raw)

        # Build goal ancestry
        goal_ancestry = []
        if work_item.goal_id:
            # #15930: the work item's company enables the entry check, which
            # refuses a goal belonging to another company. Omitting it left that
            # check off -- an optional tenant scope is off by default.
            goal_ancestry = await self.goal_service.get_goal_ancestry_for_work_item(
                session, work_item.goal_id, company_id=str(work_item.company_id)
            )

        return {
            "work_item_id": str(work_item_id),
            "work_item_detail": {
                "title": work_item.title,
                "description": work_item.description,
                "status": work_item.status,
                "priority": work_item.priority,
                "acceptance_criteria": work_item.acceptance_criteria,
            },
            "goal_ancestry": goal_ancestry,
            "company_context": company_ctx,
            "project_context": project_ctx,
            "agent_memory": agent_mem,
            "agent_wiki": agent_wiki_md,
            "similar_past_work": past_work,
            "api_base": AGENT_API_BASE_URL,
            "agent_api_key": AGENT_API_KEY_PLACEHOLDER,
        }

    def _format_inherited_context(self, results: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
        """Format inheritance resolver results into standard context format (GH#8241).

        Args:
            results: List of dicts from KbInheritanceResolver.search_with_inheritance()

        Returns:
            Dict with 'chunks', 'sources' and 'document_sources' keys.

        ``sources`` holds **company** ids and always has -- it answers which tenant a chunk
        was inherited from. The document's origin is surfaced beside it as
        ``document_sources`` (#17618), because a key named ``sources`` answering tenancy
        is a provenance-shaped name over a different question. The tenancy list is
        unchanged: callers depend on it.
        """
        if not results:
            return {"chunks": [], "sources": [], "document_sources": []}

        chunks = []
        sources_set = set()

        for result in results:
            chunks.append(
                {
                    "id": result.get("id"),
                    "content": result.get("content", ""),
                    "score": result.get("weighted_score", result.get("score", 0.0)),
                    "source_company_id": result.get("source_company_id"),
                    "metadata": result.get("metadata", {}),
                }
            )
            if result.get("source_company_id"):
                sources_set.add(result["source_company_id"])

        return {
            "chunks": chunks,
            "sources": list(sources_set),
            # Five intake legs write provenance in five dialects; the accessor speaks all of
            # them and omits a shape it does not recognise rather than inventing a placeholder.
            "document_sources": document_origins(chunks),
        }

    def _normalize_rag_context(self, result: Any) -> Dict[str, Any]:
        """Normalize LLCContext or dict from rag_assembler.assemble() to {chunks, sources} (GH#8567).

        Ensures project_context and agent_memory have the same shape as company_context,
        regardless of whether assemble() returns an LLCContext object or a raw dict.
        """
        if result is None:
            return {"chunks": [], "sources": []}
        if isinstance(result, dict):
            return {"chunks": result.get("chunks", []), "sources": result.get("sources", [])}
        # LLCContext dataclass
        return {
            "chunks": getattr(result, "chunks", []),
            "sources": getattr(result, "sources", []),
        }

    async def _get_agent_wiki(
        self,
        session: AsyncSession,
        agent_id: str,
        company_id,
    ) -> str:
        """Return wiki entries for this agent as a Markdown string (GH#9021)."""
        try:
            from ..services.accessors import get_agent_wiki_service

            svc = get_agent_wiki_service()
            return await svc.get_wiki_context(session, agent_id, company_id)
        except Exception as e:
            logger.warning("Failed to fetch agent wiki for %s: %s", agent_id, e)
            return ""

    async def _get_similar_completed_items(
        self,
        session: AsyncSession,
        project_id: Optional[str],
        query_text: str,
        max_results: int = 3,
    ) -> List[Dict[str, Any]]:
        """Find similar completed work items in the same project.

        Args:
            session: DB session
            project_id: Project to search in
            query_text: Query text for similarity matching
            max_results: Max results to return

        Returns:
            List of similar completed work items
        """
        if not project_id:
            return []

        try:
            from sqlalchemy import select

            from ..models.work_item import LLCWorkItem, WorkItemStatus

            stmt = (
                select(LLCWorkItem)
                .where(LLCWorkItem.project_id == uuid.UUID(project_id))
                .where(LLCWorkItem.status == WorkItemStatus.DONE.value)
                .order_by(LLCWorkItem.updated_at.desc())
                .limit(max_results)
            )
            result = await session.execute(stmt)
            items = result.scalars().all()
            return [
                {
                    "id": str(item.id),
                    "title": item.title,
                    "description": item.description,
                }
                for item in items
            ]
        except Exception as e:
            logger.warning("Failed to fetch similar completed items: %s", e)
            return []
