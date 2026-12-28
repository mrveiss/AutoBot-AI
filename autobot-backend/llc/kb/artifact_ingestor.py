# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""ArtifactIngestor — indexes work product artifacts into the project KB (GH#8242).

Called automatically when a work item transitions to ``done`` via WorkItemService.
Reads ``content_text`` or fetches text from ``storage_path`` (text-only; binary
files are skipped with ``kb_indexed = false``).

Text is split into ≤1000-token chunks (approximated as ≤4000 characters) and
added to the ``project:{project_id}`` ChromaDB collection with metadata that
links each chunk back to the source work item.

Write guard (GH#8598): Verifies that a sub-company agent does not write
to a parent company's project collection via ``assert_not_writing_to_ancestor_kb()``.
"""

import asyncio
import logging
import os
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from utils.file_types import TEXT_FILE_EXTENSIONS

from ..company_scope import belongs_to_company
from ..models.work_product import LLCWorkProduct
from ..storage_root import company_confined_path, llc_local_storage_root
from .collections import KbCollectionManager, kb_chroma_client, project_collection
from .write_guard import assert_not_writing_to_ancestor_kb

logger = logging.getLogger(__name__)

# Approximate 1 token ≈ 4 chars; target ≤1000 tokens ≈ 4000 chars per chunk.
_CHUNK_SIZE = 4000
_CHUNK_OVERLAP = 200


def _is_text_path(path: str) -> bool:
    """Whether this is a shape we can parse. NOT a containment check (#17302).

    An extension allowlist answers "can we read this", and for a while it was
    standing in for "are we allowed to read this". The two questions have no
    overlap: `/etc/anything.yaml` passes this and is not ours to read. Use
    `_contained_storage_path` for the second question; this one stays exactly
    as narrow as its name.
    """
    ext = os.path.splitext(path)[1].lower()
    return ext in TEXT_FILE_EXTENSIONS


def _contained_storage_path(raw: str, product_id: object, company_id: object) -> Optional[str]:
    """*raw* resolved inside the product's own company tree, or None if it escapes (#17302, #17416).

    Scoped to `<root>/<company_id>/`, not the shared root: another company's attachments are inside
    the root too. A row in-root but not in-company-tree is refused and logged, never ingested.

    `storage_path` is a free-form string on the agent request model
    (`llc/api/agent_api.py`), stored unvalidated and opened later. Nothing in
    this codebase produces one -- the field is only ever set from a caller's
    body -- so an authenticated agent could name any path on the host with an
    allowlisted extension and have it read into the knowledge index, where it
    becomes retrievable. `.yaml`/`.toml` config, `.json` credential files,
    `.py` source and `.sql` dumps are all in that allowlist.

    Returns the **validated** string, which is the string the caller must open:
    validating one path and opening something rebuilt from the original input
    is the bypass this shape invites (THREAT_MODEL.md section 1).

    Fails closed. A path that cannot be proven inside the root is skipped with a warning rather than
    read, because "we could not establish this is ours" and "this is ours" must not match.
    """
    try:
        return str(company_confined_path(raw, company_id, llc_local_storage_root()))
    except (ValueError, OSError) as exc:
        logger.warning(
            "ArtifactIngestor: refusing storage_path outside the product's company tree " "for product %s: %s (#17302)",
            product_id,
            exc,
        )
        return None


def _read_product_file(raw: str, product_id: Any, company_id: Any) -> Optional[str]:
    """The text of the file *raw* names, ``None`` if it is refused; checked and read in one go, for a thread (#24064).

    ``open``, by that name: the #17302 tests watch it to see what is read.
    """
    contained = _contained_storage_path(raw, product_id, company_id)
    if contained is None:
        return None
    # `contained`, never `raw`: the validated string is the string used (#17302).
    with open(contained, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _split_text(text: str) -> List[str]:
    """Split text into overlapping chunks of ~_CHUNK_SIZE characters."""
    if len(text) <= _CHUNK_SIZE:
        return [text]
    chunks: List[str] = []
    start = 0
    while start < len(text):
        end = start + _CHUNK_SIZE
        chunks.append(text[start:end])
        start += _CHUNK_SIZE - _CHUNK_OVERLAP
    return chunks


async def _upsert_chunks(
    collection_name: str, project_id: str, product_id: str, chunks: List[str], meta: Dict[str, Any]
) -> None:
    """Upsert one work product's chunks into its project collection (ArtifactIngestor.ingest)."""
    # #19519: the KB client maps ``:`` to a ChromaDB-valid name; the raw
    # client passes ``project:<id>`` through and ChromaDB rejects it.
    client = await kb_chroma_client()
    collection = await client.get_or_create_collection(
        collection_name, metadata={"entity_type": KbCollectionManager.PROJECT_PREFIX, "entity_id": project_id}
    )
    ids = [f"wp:{product_id}:chunk:{i}" for i in range(len(chunks))]
    await collection.upsert(ids=ids, documents=chunks, metadatas=[meta.copy() for _ in chunks])


class ArtifactIngestor:
    """Indexes work product text content into the project ChromaDB collection."""

    async def ingest(
        self,
        session: AsyncSession,
        work_product_id: str,
        project_id: Optional[str],
        work_item_identifier: str,
        company_id: str,
        completed_at: Optional[Any] = None,
    ) -> bool:
        """Read a work product row, chunk its text, index into project KB.

        Args:
            session: Async SQLAlchemy session.
            work_product_id: UUID of the ``llc_work_products`` row.
            project_id: UUID of the project (determines target collection).
            work_item_identifier: Human-readable identifier (e.g. ``MVA-123``).
            company_id: UUID of the requester's company (for write guard).
            completed_at: When the work item was completed (used as metadata).

        Returns:
            True if indexed successfully; False if skipped (binary/no project/not this company's).

        Raises:
            HTTPException: If requester's company is a child of the project's company (GH#8598), or
                the companies cannot be verified (#24059).
        """
        from sqlalchemy import select

        from ..models.sprint import LLCProject

        result = await session.execute(select(LLCWorkProduct).where(LLCWorkProduct.id == uuid.UUID(work_product_id)))
        product = result.scalar_one_or_none()
        if not belongs_to_company(product, company_id):  # nor for a caller without a company (#15989)
            logger.warning("ArtifactIngestor: work product %s not found", work_product_id)
            return False

        if not project_id:
            logger.info(
                "ArtifactIngestor: work product %s has no project — skipping KB index",
                work_product_id,
            )
            return False

        # Guard: verify requester's company does not write to ancestor company's project (GH#8598).
        # Deny-by-default: a missing project is not a bypass — it is a hard stop.
        project_result = await session.execute(select(LLCProject).where(LLCProject.id == uuid.UUID(project_id)))
        project = project_result.scalar_one_or_none()
        if not project:
            logger.warning(
                "ArtifactIngestor: project %s not found — denying KB write for company %s",
                project_id,
                company_id,
            )
            return False
        await assert_not_writing_to_ancestor_kb(
            requester_org_id=company_id,
            target_org_id=str(project.company_id),
            session=session,
        )

        text = await self._resolve_text(product)
        if text is None:
            product.kb_indexed = False
            await session.flush()
            return False

        chunks = _split_text(text)
        collection_name = project_collection(project_id)
        meta: Dict[str, Any] = {
            "work_item_id": str(product.work_item_id),
            "work_item_identifier": work_item_identifier,
            "product_type": product.type if isinstance(product.type, str) else product.type.value,
            "completed_at": str(completed_at) if completed_at else "",
            "work_product_id": str(product.id),
            "title": product.title,
        }

        try:
            await _upsert_chunks(collection_name, project_id, str(product.id), chunks, meta)
            logger.info(
                "ArtifactIngestor: indexed %d chunk(s) for work product %s into %s",
                len(chunks),
                work_product_id,
                collection_name,
            )
        except Exception:
            logger.exception(
                "ArtifactIngestor: failed to index work product %s — marking kb_indexed=false",
                work_product_id,
            )
            product.kb_indexed = False
            await session.flush()
            return False

        product.kb_indexed = True
        await session.flush()
        return True

    async def ingest_all_pending(
        self,
        session: AsyncSession,
        work_item_id: str,
        project_id: Optional[str],
        work_item_identifier: str,
        company_id: str,
        completed_at: Optional[Any] = None,
    ) -> int:
        """Ingest all non-indexed products for a work item (called on done transition).

        Args:
            session: Async SQLAlchemy session.
            work_item_id: UUID of the work item.
            project_id: UUID of the project (determines target collection).
            work_item_identifier: Human-readable identifier.
            company_id: UUID of the requester's company (for write guard).
            completed_at: When the work item was completed.

        Returns:
            Number of products successfully indexed.
        """
        from sqlalchemy import select

        result = await session.execute(
            select(LLCWorkProduct).where(
                LLCWorkProduct.work_item_id == uuid.UUID(work_item_id),
                LLCWorkProduct.kb_indexed == False,  # noqa: E712
            )
        )
        products = result.scalars().all()
        count = 0
        for p in products:
            ok = await self.ingest(
                session,
                str(p.id),
                project_id,
                work_item_identifier,
                company_id=company_id,
                completed_at=completed_at,
            )
            if ok:
                count += 1
        return count

    async def _resolve_text(self, product: LLCWorkProduct) -> Optional[str]:
        """Return indexable text from content_text or storage_path, or None to skip."""
        if product.content_text:
            return product.content_text

        if product.storage_path:
            if not _is_text_path(product.storage_path):
                # The product id and nothing derived from the path (#17302).
                # `storage_path` is agent-supplied, and CLAUDE.md forbids
                # internal filesystem paths in logs -- doubly so for one an
                # attacker chooses.
                #
                # An earlier version logged `splitext(path)[1][:16]`, reasoning
                # that a 16-char extension is bounded. Two things were wrong
                # with that. A bound is not a sanitiser: 16 characters of
                # attacker-chosen text is still attacker-chosen text, including
                # newlines and control characters that a log reader renders.
                # And CodeQL was right to keep flagging it -- taint propagates
                # through `splitext` and survives a slice, so the sink genuinely
                # still received data derived from the untrusted string.
                #
                # An allowlist does not rescue it here: this branch runs
                # precisely when the extension is NOT in `TEXT_FILE_EXTENSIONS`, so
                # "log it if allowlisted else a constant" logs the constant
                # every time. The message already states the reason, and the
                # product id is the join key to the row that holds the path.
                logger.info(
                    "ArtifactIngestor: skipping product %s -- storage_path is not an indexable text type",
                    product.id,
                )
                return None
            try:
                # In a thread: a large file on slow storage held up every user of the backend (#24064).
                return await asyncio.to_thread(_read_product_file, product.storage_path, product.id, product.company_id)
            except Exception as exc:
                # Type, not the exception object: an OSError stringifies with
                # the filename, so `logger.exception` would put the
                # agent-supplied path back into the log through the traceback
                # after it was removed from the format string. The cost is the
                # traceback; the product id recovers the path from the row.
                logger.warning(
                    "ArtifactIngestor: unreadable storage_path for product %s (%s)",
                    product.id,
                    type(exc).__name__,
                )
                return None

        logger.info(
            "ArtifactIngestor: work product %s has no text content — skipping",
            product.id,
        )
        return None


__all__ = ["ArtifactIngestor"]
