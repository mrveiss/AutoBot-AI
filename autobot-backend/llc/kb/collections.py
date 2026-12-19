# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""KB collection lifecycle manager (GH#8235).

Canonical naming and lifecycle for ChromaDB collections across all LLC entities.
Collections are created by their first write (#19725) and archived on entity deletion,
with document merging support for ephemeral entities (sprints, work items).
"""

import uuid
from typing import Any, Optional

from autobot_shared import kb_collection_prefixes as kb_prefixes
from autobot_shared.logging_manager import get_logger
from autobot_shared.time_utils import now_utc
from utils.chroma_paging import EMBEDDING_PAGE_SIZE, iter_collection_pages

logger = get_logger(__name__)

# A copy carries the vectors across; the async client no longer returns them unless asked (#23426).
_COPY_INCLUDE = ["documents", "metadatas", "embeddings"]


def _missing_rows(page: dict, present: set) -> dict:
    """The columns of ``page`` restricted to rows whose id is not in ``present``, filtered consistently."""
    ids = page["ids"]
    keep = [i for i, row_id in enumerate(ids) if row_id not in present]
    rows: dict = {"ids": [ids[i] for i in keep]}
    for column in ("documents", "metadatas", "embeddings"):
        values = page.get(column)
        if values is None:
            continue
        if len(values) != len(ids):
            raise ValueError(f"page column '{column}' has {len(values)} entries for {len(ids)} ids")
        rows[column] = [values[i] for i in keep]
    return rows


async def _copy_pages(src: Any, dst: Any) -> int:
    """Copy every row of ``src`` into ``dst`` one page at a time; returns the number of rows read (#23426).

    Each page is read with ``limit``/``offset``; the ids of it already in ``dst`` are looked up first and only the
    missing rows are added, so a retry after a mid-copy failure resumes where it stopped. An existing destination
    row is never overwritten (no upsert) and nothing is deleted (#17038). A failure on any page raises, and
    callers run whatever follows the copy (the archive's delete of the original) only after this returns.
    """
    read = 0
    async for page in iter_collection_pages(src.get, page_size=EMBEDDING_PAGE_SIZE, include=_COPY_INCLUDE):
        existing = await dst.get(ids=page["ids"], include=[])
        rows = _missing_rows(page, set(existing.get("ids") or []))
        if rows["ids"]:
            await dst.add(**rows)
        if len(rows["ids"]) < len(page["ids"]):
            logger.info("Copy skipped %d rows already present in the destination", len(page["ids"]) - len(rows["ids"]))
        read += len(page["ids"])
    return read


async def _get_kb():
    from knowledge import get_knowledge_base  # lazy — avoids chromadb at import time

    return await get_knowledge_base()


class KbCollectionManager:
    """Manages KB collection lifecycle for all LLC entities.

    Provides canonical collection naming, creation, archiving, and merging.
    Acts as the single authority for collection naming conventions.
    """

    # Collection name prefixes
    COMPANY_PREFIX = kb_prefixes.COMPANY_PREFIX
    PROJECT_PREFIX = kb_prefixes.PROJECT_PREFIX
    SPRINT_PREFIX = kb_prefixes.SPRINT_PREFIX
    WORK_ITEM_PREFIX = kb_prefixes.WORK_ITEM_PREFIX
    AGENT_PREFIX = kb_prefixes.AGENT_PREFIX

    # Collection suffixes (optional per entity)
    AGENTS_SUFFIX = "agents"
    DECISIONS_SUFFIX = "decisions"

    @classmethod
    def collection_name(
        cls,
        entity_type: str,
        entity_id: uuid.UUID | str,
        suffix: Optional[str] = None,
    ) -> str:
        """Generate canonical collection name.

        Args:
            entity_type: Type of entity (company, project, sprint, work_item, agent)
            entity_id: Unique identifier for the entity
            suffix: Optional suffix (agents, decisions, etc.)

        Returns:
            Collection name in format: prefix:id or prefix:id:suffix
        """
        entity_id_str = str(entity_id) if isinstance(entity_id, uuid.UUID) else entity_id
        name = f"{entity_type}:{entity_id_str}"
        if suffix:
            name = f"{name}:{suffix}"
        return name

    async def ensure_collection(
        self,
        entity_type: str,
        entity_id: uuid.UUID | str,
        suffix: Optional[str] = None,
    ) -> str:
        """Create ChromaDB collection if not exists; idempotent.

        No production caller since entities stopped creating one (#19725); that issue's
        health-scan proposal is its next caller.

        Args:
            entity_type: Type of entity
            entity_id: Unique identifier for the entity
            suffix: Optional suffix

        Returns:
            Collection name

        Raises:
            RuntimeError: If KB initialization fails
        """
        collection_name = self.collection_name(entity_type, entity_id, suffix)

        try:
            kb = await _get_kb()
            # get_or_create_collection is idempotent
            await kb._async_chroma_client.get_or_create_collection(
                name=collection_name,
                metadata={"entity_type": entity_type, "entity_id": str(entity_id)},
            )
            logger.info("Ensured KB collection: %s", collection_name)
            return collection_name
        except Exception as e:
            logger.error(
                "Failed to ensure KB collection %s: %s",
                collection_name,
                str(e),
            )
            raise RuntimeError(f"Failed to ensure KB collection {collection_name}") from e

    async def archive_collection(
        self,
        entity_type: str,
        entity_id: uuid.UUID | str,
        suffix: Optional[str] = None,
    ) -> str:
        """Archive collection by renaming to :archived:timestamp format.

        Data is preserved for audit. Original collection is deleted.

        Args:
            entity_type: Type of entity
            entity_id: Unique identifier for the entity
            suffix: Optional suffix

        Returns:
            Archived collection name

        Raises:
            RuntimeError: If KB operations fail
        """
        original_name = self.collection_name(entity_type, entity_id, suffix)
        timestamp = now_utc().isoformat()
        archived_name = f"{original_name}:archived:{timestamp}"

        try:
            kb = await _get_kb()
            # Get original collection to verify it exists
            try:
                original = await kb._async_chroma_client.get_collection(original_name)
            except Exception:
                logger.debug(  # the usual case: a collection appears only on its first write (#19725)
                    "Collection %s does not exist; nothing to archive",
                    original_name,
                )
                return archived_name

            # Create archived collection
            archived = await kb._async_chroma_client.create_collection(
                name=archived_name,
                metadata={
                    "entity_type": entity_type,
                    "entity_id": str(entity_id),
                    "archived_at": timestamp,
                },
            )

            # Copy all documents from original to archived
            # Page by page: no copy holds the whole collection (#23426). The delete below runs only after
            # every page has been written, so a failure on any page leaves the original untouched (#17038).
            await _copy_pages(original, archived)

            # Delete original collection
            await kb._async_chroma_client.delete_collection(original_name)
            logger.info(
                "Archived KB collection %s -> %s",
                original_name,
                archived_name,
            )
            return archived_name

        except RuntimeError:
            raise
        except Exception as e:
            logger.error(
                "Failed to archive KB collection %s: %s",
                original_name,
                str(e),
            )
            raise RuntimeError(f"Failed to archive KB collection {original_name}") from e

    async def drop_collection(
        self,
        entity_type: str,
        entity_id: uuid.UUID | str,
        suffix: Optional[str] = None,
    ) -> bool:
        """Drop an entity's collection when the entity itself is deleted (#13920).

        Returns True if a collection was removed, False if there was nothing to
        remove. Never raises: deleting a work item must not fail because its KB
        collection is already gone, or because ChromaDB is momentarily
        unreachable. The entity is the source of truth; a stranded collection is
        a tidiness problem, a failed delete is a correctness one.

        Before this, the only ``delete_collection`` under ``llc/`` was the
        archive/rename path, so a deleted entity left its collection behind
        permanently.
        """
        collection_name = self.collection_name(entity_type, entity_id, suffix)

        try:
            kb = await _get_kb()
            client = kb._async_chroma_client
            if await client.get_collection_or_none(collection_name) is None:
                return False
            await client.delete_collection(collection_name)
        except Exception as exc:  # noqa: BLE001 - see the docstring
            logger.warning("Could not drop KB collection %s: %s", collection_name, exc)
            return False

        logger.info("Dropped KB collection %s with its entity", collection_name)
        return True

    async def merge_collection(
        self,
        src_entity_type: str,
        src_entity_id: uuid.UUID | str,
        dst_entity_type: str,
        dst_entity_id: uuid.UUID | str,
        src_suffix: Optional[str] = None,
        dst_suffix: Optional[str] = None,
        summarize: bool = False,
    ) -> None:
        """Copy documents from source collection into destination collection.

        For ephemeral entities (work items, sprints) merged into project KB.
        If summarize=True, documents are LLM-summarized before merging
        (not yet implemented; returns early for now).

        Args:
            src_entity_type: Source entity type
            src_entity_id: Source entity ID
            dst_entity_type: Destination entity type
            dst_entity_id: Destination entity ID
            src_suffix: Optional source suffix
            dst_suffix: Optional destination suffix
            summarize: Whether to LLM-summarize before merge (GH#8238)

        Raises:
            RuntimeError: If merge fails
        """
        src_name = self.collection_name(src_entity_type, src_entity_id, src_suffix)
        dst_name = self.collection_name(dst_entity_type, dst_entity_id, dst_suffix)

        if summarize:
            logger.info(
                "Collection merge with summarization requested (%s -> %s); " "deferring to GH#8238",
                src_name,
                dst_name,
            )
            return

        try:
            kb = await _get_kb()

            # Get source collection
            try:
                src = await kb._async_chroma_client.get_collection(src_name)
            except Exception:
                logger.warning(
                    "Source collection %s does not exist; skipping merge",
                    src_name,
                )
                return

            # Ensure destination collection exists
            dst = await kb._async_chroma_client.get_or_create_collection(
                name=dst_name,
                metadata={
                    "entity_type": dst_entity_type,
                    "entity_id": str(dst_entity_id),
                },
            )

            # Copy all documents from source to destination
            copied = await _copy_pages(src, dst)
            if copied:
                logger.info("Merged %d documents from %s into %s", copied, src_name, dst_name)
            else:
                logger.info(
                    "Source collection %s is empty; merge complete",
                    src_name,
                )

        except Exception as e:
            logger.error(
                "Failed to merge KB collection %s -> %s: %s",
                src_name,
                dst_name,
                str(e),
            )
            raise RuntimeError(f"Failed to merge KB collection {src_name} -> {dst_name}") from e


# ------------------------------------------------------------------
# The one name builder for LLC entity collections (#19519)
# ------------------------------------------------------------------
# Creation (``KbCollectionManager.ensure_collection``) and every reader build
# names here, so a create and a query for the same ids cannot drift apart again.
# The format is the one already stored: ``<entity>:<id>``.


def company_collection(company_id: uuid.UUID | str, suffix: Optional[str] = None) -> str:
    """Return a company KB collection name: ``company:<id>`` or ``company:<id>:<suffix>``."""
    return KbCollectionManager.collection_name(KbCollectionManager.COMPANY_PREFIX, company_id, suffix)


def project_collection(project_id: uuid.UUID | str) -> str:
    """Return the project's KB collection name: ``project:<id>``."""
    return KbCollectionManager.collection_name(KbCollectionManager.PROJECT_PREFIX, project_id)


def agent_collection(agent_id: uuid.UUID | str) -> str:
    """Return the agent's KB collection name: ``agent:<id>``."""
    return KbCollectionManager.collection_name(KbCollectionManager.AGENT_PREFIX, agent_id)


def work_item_collection(work_item_id: uuid.UUID | str) -> str:
    """Return the work item's KB collection name: ``work_item:<id>``."""
    return KbCollectionManager.collection_name(KbCollectionManager.WORK_ITEM_PREFIX, work_item_id)


def company_id_of(collection_name: str) -> str:
    """Parse the company id out of a ``company:<id>[:suffix]`` collection name.

    Raises:
        ValueError: If the name is not a company collection name.
    """
    prefix, _, rest = collection_name.partition(":")
    company_id = rest.split(":", 1)[0]
    if prefix != KbCollectionManager.COMPANY_PREFIX or not company_id:
        raise ValueError(f"not a company KB collection name: {collection_name!r}")
    return company_id


async def kb_chroma_client():
    """Return the async client LLC KB collections are created through.

    Readers must use this client, not the raw ``utils.async_chromadb_client``:
    the KB client maps ``:`` to a ChromaDB-valid name, which the raw client
    does not, so a raw lookup of ``company:<id>`` is rejected by ChromaDB.
    """
    kb = await _get_kb()
    client = kb._async_chroma_client
    if client is None:
        raise RuntimeError("KB async ChromaDB client is not initialised")
    return client
