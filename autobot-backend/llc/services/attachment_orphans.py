# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Count attachment files that have no row, and propose them for a human decision (#20160, #17038).

A file at its final path always had a row when it was published (stage -> commit -> publish), so a
final-store file with neither a row nor an owed removal is left over from an older bug or a manual
change. This module only *looks*: it walks the final store, compares against ``llc_work_item_attachments``
and the deletion outbox, and raises ONE pending approval naming the count and a capped list of paths
relative to the root. It never deletes, moves or rewrites a file; a person decides, and acting on an
approved proposal is separate work.

A file younger than the staging window is skipped: it may be a publish whose row commit is in flight.
At most one proposal is pending at a time, and a rejected one suppresses an identical file set for
``AUTOBOT_LLC_ATTACHMENT_ORPHAN_REJECTION_DAYS``.
"""

import asyncio
import hashlib
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.constant_time import secure_compare
from llc.models.attachment import LLCWorkItemAttachment
from llc.models.attachment_deletion import LLCAttachmentFileDeletion
from llc.models.enums import ApprovalStatus, ApprovalType
from llc.services.approval import ApprovalService
from llc.storage_root import (
    LLC_ATTACHMENT_ORPHAN_LISTED_MAX,
    LLC_ATTACHMENT_ORPHAN_REJECTION_DAYS,
    LLC_ATTACHMENT_ORPHAN_SCAN_MAX_FILES,
    LLC_ATTACHMENT_STAGING_MAX_AGE_SECONDS,
    is_store_internal,
)
from models.approval import Approval
from services.kb_cleanup_proposals import flushed_proposal_or_none

logger = get_logger(__name__)

#: Marks the proposal this module raises, to tell it apart from other destructive gates.
PROPOSAL_KIND = "attachment_orphan_files"

#: The requester recorded on the proposal; there is no agent, so no UUID is invented.
ORPHAN_REQUESTER = "llc-attachment-orphan-scan"

_LOOKUP_CHUNK = 500


def _old_enough(path: Path, cutoff: float) -> bool:
    """Whether *path* is old enough to judge; a file that vanished mid-walk or cannot be read is skipped."""
    try:
        return path.stat().st_mtime <= cutoff
    except FileNotFoundError:
        return False  # unlinked between the listing and the stat: nothing left to judge
    except OSError:
        logger.warning("attachment_orphans.stat_failed path=%s", path, exc_info=True)
        return False


def scan_final_store(root: Path, min_age_seconds: int, max_files: int) -> tuple[list[Path], bool]:
    """Final-store files old enough to judge, and whether the scan stopped at *max_files*.

    Dot-prefixed top-level entries (staging, the volume marker) are not the final store. Symlinks
    are never followed or listed. Reads directory entries and mtimes only.
    """
    found: list[Path] = []
    cutoff = time.time() - min_age_seconds
    if not root.is_dir():
        return found, False
    for top in sorted(root.iterdir()):
        if is_store_internal(top.name) or top.is_symlink() or not top.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
            dirnames.sort()
            for name in sorted(filenames):
                path = Path(dirpath) / name
                if path.is_symlink() or not _old_enough(path, cutoff):
                    continue
                if len(found) >= max_files:
                    return found, True
                found.append(path)
    return found, False


async def _known_paths(session: AsyncSession, candidates: list[str]) -> set[str]:
    """The candidates that have an attachment row or an owed removal; those are not orphans."""
    known: set[str] = set()
    for start in range(0, len(candidates), _LOOKUP_CHUNK):
        chunk = candidates[start : start + _LOOKUP_CHUNK]
        for column in (LLCWorkItemAttachment.storage_path, LLCAttachmentFileDeletion.storage_path):
            rows = await session.execute(sa.select(column).where(column.in_(chunk)))
            known.update(rows.scalars().all())
    return known


async def find_orphan_files(session: AsyncSession, root: Path) -> tuple[list[str], bool]:
    """Paths (relative to *root*, sorted) of final-store files with no row; and whether the scan was cut short."""
    resolved = root.resolve()
    files, truncated = await asyncio.to_thread(
        scan_final_store, resolved, LLC_ATTACHMENT_STAGING_MAX_AGE_SECONDS, LLC_ATTACHMENT_ORPHAN_SCAN_MAX_FILES
    )
    known = await _known_paths(session, [str(p) for p in files])
    return sorted(str(p.relative_to(resolved)) for p in files if str(p) not in known), truncated


def _digest(paths: list[str]) -> str:
    return hashlib.sha256("\0".join(paths).encode("utf-8")).hexdigest()


async def _proposals(session: AsyncSession, status: ApprovalStatus) -> list[Approval]:
    """This module's proposals in *status*."""
    result = await session.execute(
        sa.select(Approval).where(
            Approval.requested_by_agent == ORPHAN_REQUESTER,
            Approval.approval_type == ApprovalType.DESTRUCTIVE_ACTION.value,
            Approval.status == status.value,
        )
    )
    return list(result.scalars().all())


def _recently_rejected(approval: Approval, digest: str) -> bool:
    """True when *approval* rejected exactly this file set inside the suppression window."""
    since = datetime.now(timezone.utc) - timedelta(days=LLC_ATTACHMENT_ORPHAN_REJECTION_DAYS)
    decided = approval.decided_at
    recent = decided is None or decided.replace(tzinfo=decided.tzinfo or timezone.utc) >= since
    return recent and secure_compare((approval.context or {}).get("digest"), digest)


async def propose_orphan_files(session: AsyncSession, root: Path) -> tuple[dict[str, int], Any]:
    """Count orphan files and raise one pending approval for them; delete nothing.

    Returns ``(counts, approval)``. The approval is handed back unpublished: the caller commits,
    then calls ``ApprovalService().publish_requested``. While a proposal is pending nothing is
    scanned, so ``orphan_files`` is 0 and ``orphan_pending`` is 1.
    """
    if await _proposals(session, ApprovalStatus.PENDING):
        return {"orphan_files": 0, "orphan_proposed": 0, "orphan_pending": 1}, None
    orphans, truncated = await find_orphan_files(session, root)
    logger.info("#20160: %d attachment file(s) have no row (scan truncated: %s)", len(orphans), truncated)
    counts = {"orphan_files": len(orphans), "orphan_proposed": 0, "orphan_pending": 0}
    if not orphans:
        return counts, None
    digest = _digest(orphans)
    if any(_recently_rejected(a, digest) for a in await _proposals(session, ApprovalStatus.REJECTED)):
        return counts, None
    approval = await flushed_proposal_or_none(session, _request(session, orphans, truncated), PROPOSAL_KIND)
    counts["orphan_proposed" if approval is not None else "orphan_pending"] = 1
    return counts, approval


async def _request(session: AsyncSession, orphans: list[str], truncated: bool) -> Any:
    listed = orphans[:LLC_ATTACHMENT_ORPHAN_LISTED_MAX]
    return await ApprovalService().request_approval(
        session,
        company_id=None,
        gate_type=ApprovalType.DESTRUCTIVE_ACTION,
        payload={
            "kind": PROPOSAL_KIND,
            "summary": f"Review {len(orphans)} attachment file(s) in storage that have no attachment record",
            "count": len(orphans),
            "files": listed,
            "files_truncated": len(listed) < len(orphans),
            "scan_truncated": truncated,
            "digest": _digest(orphans),
            "proposed_at": datetime.now(timezone.utc).isoformat(),
        },
        requested_by=ORPHAN_REQUESTER,
    )
