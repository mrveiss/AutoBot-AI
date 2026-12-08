# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Project disposal: cascade-delete AutoBot data + linked non-shared CodeSource (#11129 P2).

NEVER deletes the GitHub repo. A source shared with other users is unlinked, not deleted.

Import strategy: ``get_source`` and ``delete_source_and_cleanup`` are lazy-imported inside
``_dispose_source`` to avoid heavy/circular imports from codebase_analytics.  Tests patch
them at their source modules:
  patch("api.codebase_analytics.source_storage.get_source", ...)
  patch("api.codebase_analytics.source_service.delete_source_and_cleanup", ...)
"""

import logging
import uuid
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from llc.models.sprint import LLCProject, LLCSprint
from llc.models.work_item import LLCWorkItem
from llc.services.accessors import get_attachment_service
from llc.services.after_commit import defer_until_commit

logger = logging.getLogger(__name__)


async def _child_ids(session: AsyncSession, project_id: uuid.UUID) -> tuple[list, list]:
    """Return ``(work_item_ids, sprint_ids)`` of the project's children."""
    wi = await session.execute(select(LLCWorkItem.id).where(LLCWorkItem.project_id == project_id))
    sp = await session.execute(select(LLCSprint.id).where(LLCSprint.project_id == project_id))
    work_items, sprints = wi.scalars().all(), sp.scalars().all()
    return list(work_items), list(sprints)


async def dispose(project: LLCProject, session: AsyncSession) -> tuple[Path, list[uuid.UUID]]:
    """Delete the project's work-items, sprints, the project row, and — when the
    linked CodeSource is not shared with other users — that source's clone + index.
    Idempotent; caller owns the surrounding transaction/commit. The KB collections are dropped only after
    that commit succeeds (#22587). The source drop stays inline: a failure aborts the batch and is retried.

    Returns ``(root, entry_ids)``: the attachment-file removals recorded in this transaction (#20160).
    The caller commits through ``commit_and_drain``."""
    project_id = project.id
    code_source_id = project.code_source_id

    # #13920: collect the child ids BEFORE the bulk deletes — afterwards there is
    # nothing left to derive the collection names from, and the collections would
    # be stranded with no entity to trace them back to.
    child_work_items, child_sprints = await _child_ids(session, project_id)

    root, entry_ids = await get_attachment_service().record_removals_for_work_items(
        session, str(project.company_id), list(child_work_items)
    )
    await session.execute(delete(LLCWorkItem).where(LLCWorkItem.project_id == project_id))
    await session.execute(delete(LLCSprint).where(LLCSprint.project_id == project_id))
    await session.execute(delete(LLCProject).where(LLCProject.id == project_id))

    # #22587: KB collections (never raise) wait for the commit; the source drop stays inline so a failure retries.
    if code_source_id:
        await _dispose_source(code_source_id)
    _drop_kb_after_commit(session, project_id, list(child_work_items), list(child_sprints))
    logger.info("Disposed project %s (source=%s)", project_id, code_source_id)
    return root, entry_ids


async def commit_and_drain(session: AsyncSession, removals: list[tuple[Path, list[uuid.UUID]]]) -> None:
    """Commit the disposal, then unlink the attachment files it recorded (#20160).

    A failed commit raises before any unlink; the outbox rows roll back with it."""
    await session.commit()
    for root, entry_ids in removals:
        await get_attachment_service().drain_after_work_item_delete(session, root, entry_ids)


def _drop_kb_after_commit(session: AsyncSession, project_id, work_item_ids, sprint_ids) -> None:
    """Register the disposed project's KB collection drops to run after the commit (#22587)."""
    defer_until_commit(
        session,
        lambda: _drop_kb_collections(project_id, work_item_ids, sprint_ids),
        f"project {project_id} KB collections",
    )


async def _drop_kb_collections(project_id, work_item_ids, sprint_ids) -> None:
    """Drop the KB collections belonging to a disposed project and its children (#13920).

    Never raises — a disposal must not fail because ChromaDB is unreachable.
    ``drop_collection`` already swallows and logs per collection; this only
    guards the import and the loop itself.
    """
    from llc.kb.collections import KbCollectionManager  # noqa: PLC0415

    manager = KbCollectionManager()
    targets = [(KbCollectionManager.PROJECT_PREFIX, project_id)]
    targets += [(KbCollectionManager.WORK_ITEM_PREFIX, wid) for wid in work_item_ids]
    targets += [(KbCollectionManager.SPRINT_PREFIX, sid) for sid in sprint_ids]

    for entity_type, entity_id in targets:
        try:
            await manager.drop_collection(entity_type, entity_id)
        except Exception:  # noqa: BLE001 - defensive; drop_collection does not raise
            logger.warning("Could not drop KB collection for %s %s", entity_type, entity_id, exc_info=True)


async def _dispose_source(code_source_id: str) -> None:
    """Delete the linked source's clone+index only when it is not shared with others."""
    from api.codebase_analytics.source_service import delete_source_and_cleanup  # noqa: PLC0415
    from api.codebase_analytics.source_storage import get_source  # noqa: PLC0415

    source = await get_source(code_source_id)
    if source is None:
        return
    if getattr(source, "shared_with", None):
        logger.info("Source %s is shared; unlinking only (not deleting)", code_source_id)
        return
    await delete_source_and_cleanup(code_source_id)
