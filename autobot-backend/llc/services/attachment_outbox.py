# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Deletion outbox for attachment files (#19756).

A delete records the owed file removal in ``llc_attachment_file_deletions`` in the same
transaction as the row delete; :func:`drain_removals` retries until the file is gone.

Safety properties, each of which has a test:

* **Only requested deletes.** Entries are written by ``AttachmentService.delete`` from the row
  a caller deleted; nothing else writes them (#17038).
* **Contained.** The path is validated against the storage root at drain time, so a legacy or
  tampered entry cannot reach outside it.
* **Owned.** An entry carries the storage identity of the node that wrote it, and only a node
  with that identity drains it. On another node a missing file proves nothing, so the entry is
  skipped, never cleared.
* **Mounted.** The root must carry the marker holding this node's storage id (#20226); on a
  detached volume the bare mountpoint passes every existence check, so without the marker each
  entry would clear as "already gone". An unverified root drains nothing and touches nothing.
* **No starvation.** Entries are claimed oldest-attempt first with a retry gap; after
  ``AUTOBOT_LLC_ATTACHMENT_REMOVAL_MAX_ATTEMPTS`` failures an entry is marked stuck, kept, skipped
  and counted.
* **No double drain.** Claims use ``FOR UPDATE SKIP LOCKED``; a lost race simply drains nothing.

The claim, attempt, stuck-marking and delete-on-success steps are :mod:`llc.services.removal_outbox` (#23722).
"""

import asyncio
import hashlib
import socket
import uuid
from functools import partial
from pathlib import Path
from typing import Optional

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.path_validator import validate_path
from llc.models.attachment import LLCWorkItemAttachment
from llc.models.attachment_deletion import LLCAttachmentFileDeletion as Entry
from llc.services import removal_outbox
from llc.services.attachment_files import staging_dir, staging_path
from llc.storage_root import (
    LLC_ATTACHMENT_REMOVAL_MAX_ATTEMPTS,
    LLC_ATTACHMENT_REMOVAL_RETRY_SECONDS,
    LLC_ATTACHMENT_ROOT_ID_OVERRIDE,
    LLC_ATTACHMENT_VOLUME_MARKER,
    company_confined_path,
    is_store_internal,
)

logger = get_logger(__name__)

#: Entries claimed per drain, so one beat tick has a bounded amount of work.
MAX_REMOVALS_PER_DRAIN = 100


def storage_root_id(root: Path) -> str:
    """The identity of the storage this node owns: the override, else a digest of host and root."""
    if LLC_ATTACHMENT_ROOT_ID_OVERRIDE:
        return LLC_ATTACHMENT_ROOT_ID_OVERRIDE
    return hashlib.sha256(f"{socket.gethostname()}\0{root.resolve()}".encode()).hexdigest()[:32]


def removal_target(root: Path, storage_path: str, attachment_id: uuid.UUID, company_id: uuid.UUID) -> Path:
    """The file an outbox entry may remove: inside the root, and neither the root nor staging.

    One exception, and it is exact: the staged file of the entry's OWN attachment
    (``.staging/<attachment_id>.part``). A caller who deletes an attachment whose publish failed
    asked for those bytes to go too. Nothing else under staging -- another id, the quarantine
    directory -- is reachable. Every other path must sit inside the entry's own company tree
    (#17416), so a tampered entry cannot unlink another company's file.
    """
    resolved_root = root.resolve()
    target = validate_path(storage_path, allowed_roots=(str(resolved_root),))
    if target == staging_path(root, str(attachment_id)):
        return target
    if target == resolved_root or target.is_relative_to(staging_dir(root)):
        raise ValueError(f"outbox path is not an attachment file: {target}")
    return company_confined_path(storage_path, company_id, root)


def enqueue_removal(
    session: AsyncSession, row: LLCWorkItemAttachment, root_id: str, staged: Optional[Path] = None
) -> list[Entry]:
    """Record the owed removals in the caller's transaction; they commit or roll back with the row delete.

    *staged* is the attachment's staged file when one exists (its publish failed, or has not run):
    the delete covers those bytes too.
    """
    paths = [row.storage_path] + ([str(staged)] if staged is not None else [])
    entries = [
        Entry(id=uuid.uuid4(), attachment_id=row.id, company_id=row.company_id, storage_path=path, root_id=root_id)
        for path in paths
    ]
    session.add_all(entries)
    return entries


def _policy(root_id: str) -> removal_outbox.RemovalPolicy:
    """Only this node's entries; an explicit id list is tried at once, without the retry gap."""
    return removal_outbox.RemovalPolicy(
        entry=Entry,
        max_attempts=LLC_ATTACHMENT_REMOVAL_MAX_ATTEMPTS,
        retry_seconds=LLC_ATTACHMENT_REMOVAL_RETRY_SECONDS,
        batch_limit=MAX_REMOVALS_PER_DRAIN,
        issue="#19756",
        label="attachment file removal",
        stuck_outcome="kept for a person",
        log=logger,
        gap_applies_to_listed_ids=False,
        conditions=(Entry.root_id == root_id,),
    )


def _unlink(root: Path, storage_path: str, attachment_id: uuid.UUID, company_id: uuid.UUID) -> None:
    """Remove the file; a file already gone under a present directory counts as removed.

    A missing root or parent directory is a failure, not success: an unmounted volume looks the
    same as "nothing there", and clearing the entry would leave the real file with no retry.
    """
    target = removal_target(root, storage_path, attachment_id, company_id)
    if not root.is_dir():
        raise FileNotFoundError(f"storage root is not present: {root}")
    if not target.parent.is_dir():
        raise FileNotFoundError(f"parent directory of the attachment file is not present: {target.parent}")
    target.unlink(missing_ok=True)


def volume_present(root: Path, root_id: str) -> bool:
    """True when *root* is the volume this node's entries were written against (#20226).

    The marker must exist and equal *root_id*. A root with content (dot-prefixed entries such as `.staging`
    are not content) but no marker is an existing volume from before the marker: it is stamped here.
    An empty or missing root is never stamped, so a detached volume's bare mountpoint stays unverified.
    """
    marker = root / LLC_ATTACHMENT_VOLUME_MARKER
    try:
        if marker.is_file():
            return marker.read_text(encoding="utf-8").strip() == root_id
        if root.is_dir() and any(not is_store_internal(child.name) for child in root.iterdir()):
            marker.write_text(root_id + "\n", encoding="utf-8")
            return True
    except OSError as exc:
        logger.warning("#20226: attachment volume marker unreadable at %s: %s", root, exc)
    return False


async def _remove_file(root: Path, entry: Entry) -> Optional[removal_outbox.RemovalFailure]:
    """One removal attempt. Only file-system and path refusals are failures; anything else propagates."""
    try:
        await asyncio.to_thread(_unlink, root, entry.storage_path, entry.attachment_id, entry.company_id)
    except (OSError, ValueError) as exc:
        return removal_outbox.RemovalFailure(f"{type(exc).__name__}: {exc}", exc)
    return None


async def drain_removals(
    session: AsyncSession, root: Path, root_id: str, only_ids: Optional[list[uuid.UUID]] = None
) -> int:
    """Claim and drain this node's entries; returns how many files are now gone.

    An unverified volume claims and touches nothing. Otherwise see :func:`removal_outbox.drain_outbox`.
    """
    if not await asyncio.to_thread(volume_present, root, root_id):
        logger.warning(
            "#20226: attachment storage at %s is not the mounted volume (marker missing or different); "
            "pending file removals were left untouched and will retry",
            root,
        )
        return 0
    drained = await removal_outbox.drain_outbox(session, _policy(root_id), partial(_remove_file, root), only_ids)
    return drained.removed


async def outbox_counts(session: AsyncSession, root_id: str) -> dict[str, int]:
    """Entries needing a person (stuck here) and every entry belonging to another node's storage.

    ``other_root`` counts foreign entries whether or not they are stuck: a foreign stuck entry
    is still not drainable here, and leaving it out would hide it from the warning.
    """
    stuck = await session.scalar(
        sa.select(sa.func.count()).select_from(Entry).where(Entry.root_id == root_id, Entry.stuck_at.is_not(None))
    )
    other = await session.scalar(sa.select(sa.func.count()).select_from(Entry).where(Entry.root_id != root_id))
    return {"stuck": int(stuck or 0), "other_root": int(other or 0)}


async def held_back_count(session: AsyncSession, root: Path, root_id: str) -> int:
    """This node's removals that wait because *root* is not its mounted volume; 0 when it is (#20226).

    Such an entry is never attempted, so it never becomes stuck: without this count nothing reports it.
    """
    if await asyncio.to_thread(volume_present, root, root_id):
        return 0
    waiting = sa.select(sa.func.count()).select_from(Entry).where(Entry.root_id == root_id, Entry.stuck_at.is_(None))
    return int(await session.scalar(waiting) or 0)
