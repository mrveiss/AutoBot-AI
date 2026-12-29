# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who the files agents wrote before #20678 would be charged to, and the change itself (#21123).

Such a row names no ``quota_owner``, so it is charged to the agent's name, which every user's agents share. The
owner of the conversation is who pays for new ones (``conversation_file_quota_owner``). :func:`plan_quota_owners`
only reads. :func:`charge_to_owners` rewrites stored rows, so it runs only for an approved request
(``services.conversation_file_quota_owner_action``, #17038).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace

from autobot_shared.logging_manager import get_logger
from conversation_file_quota import STILL_STORED, remaining_bytes
from security.session_owner_errors import SessionOwnerUnreadable
from services.approval_execution import ActionRefused

logger = get_logger(__name__)

# What tells an agent's file from a person's: the MCP tool writes as "agent" and marks the file as generated, the
# other agent route keeps the agent's name beside the file. A person's file has neither. Constants only (B608).
_AGENT_FILE_WITHOUT_OWNER = (
    f"quota_owner IS NULL AND {STILL_STORED} AND file_id IN ("  # nosec B608
    "SELECT m.file_id FROM file_metadata m JOIN conversation_files w ON w.file_id = m.file_id "
    "WHERE (m.metadata_key = 'agent_name' AND m.metadata_value = w.uploaded_by) "
    "OR (m.metadata_key = 'file_type' AND m.metadata_value = 'generated' AND w.uploaded_by = 'agent'))"
)
_PER_CONVERSATION_SQL = (
    "SELECT session_id, GROUP_CONCAT(DISTINCT uploaded_by) AS writers, COUNT(*) AS files, "  # nosec B608
    f"SUM(file_size) AS size FROM conversation_files WHERE {_AGENT_FILE_WITHOUT_OWNER} "
    "GROUP BY session_id ORDER BY session_id"
)
_OWN_NAME_SQL = (
    "SELECT COALESCE(SUM(file_size), 0) FROM conversation_files "  # nosec B608
    f"WHERE session_id = ? AND uploaded_by = ? AND {_AGENT_FILE_WITHOUT_OWNER}"
)
_CHARGE_SQL = (
    f"UPDATE conversation_files SET quota_owner = ? WHERE session_id = ? AND {_AGENT_FILE_WITHOUT_OWNER}"  # nosec B608
)


@dataclass(frozen=True)
class AgentFiles:
    """The agent-written files of one conversation, and the owner they would be charged to."""

    session_id: str
    owner: str
    writers: str
    files: int
    size: int


@dataclass(frozen=True)
class QuotaOwnerPlan:
    conversations: tuple[AgentFiles, ...]
    #: Files in conversations that record no owner, or whose owner cannot be read; they stay as they are.
    files_left: int
    #: Owners these files would take over their quota: they keep what they have and can store nothing more.
    over_quota: frozenset[str] = frozenset()

    @property
    def files(self) -> int:
        return sum(item.files for item in self.conversations)

    @property
    def size_by_owner(self) -> Counter[str]:
        sizes: Counter[str] = Counter()
        for item in self.conversations:
            sizes[item.owner] += item.size
        return sizes


async def stored_session_owner(chats, session_id: str) -> str | None:
    """The recorded owner of a conversation; None when there is none, or it cannot be read (never a guess)."""
    try:
        owner = await chats.get_session_owner(session_id)
    except SessionOwnerUnreadable as exc:
        logger.warning("Quota owner: the owner of conversation %s could not be read: %s", session_id, exc)
        return None
    return owner if owner and isinstance(owner, str) else None


async def _charged_already(connection, item: AgentFiles) -> int:
    """Bytes of these files the owner pays for now: those of an agent that has the owner's name."""
    if item.owner not in item.writers.split(","):
        return 0
    async with connection.execute(_OWN_NAME_SQL, (item.session_id, item.owner)) as cursor:
        (size,) = await cursor.fetchone()
    return size


async def _over_quota(connection, plan: QuotaOwnerPlan) -> frozenset[str]:
    added = plan.size_by_owner
    for item in plan.conversations:
        added[item.owner] -= await _charged_already(connection, item)
    return frozenset([owner for owner, size in added.items() if await remaining_bytes(connection, owner) < size])


async def agent_files_without_owner(manager) -> list:
    """One row per conversation: ``session_id``, ``writers``, ``files``, ``size``. Reads only this database."""
    connection = await manager._get_async_db_connection()
    try:
        async with connection.execute(_PER_CONVERSATION_SQL) as cursor:
            return list(await cursor.fetchall())
    finally:
        await connection.close()


async def plan_quota_owners(manager, rows: list, chats) -> QuotaOwnerPlan:
    """Read only: who would be charged for the files of *rows* (:func:`agent_files_without_owner`)."""
    owned, files_left = [], 0
    for row in rows:
        if owner := await stored_session_owner(chats, row["session_id"]):
            owned.append(AgentFiles(row["session_id"], owner, row["writers"], row["files"], row["size"]))
        else:
            files_left += row["files"]
    plan = QuotaOwnerPlan(tuple(owned), files_left)
    connection = await manager._get_async_db_connection()
    try:
        return replace(plan, over_quota=await _over_quota(connection, plan))
    finally:
        await connection.close()


async def charge_to_owners(manager, owners: dict[str, str], approved_files: dict[str, int]) -> int:
    """Charge the agent files of each conversation in *owners* to its owner, all or none; how many were changed.

    *approved_files* counts per conversation. More files in one of them means the approver saw something else:
    nothing is changed then, in any of them.
    """
    connection = await manager._get_async_db_connection()
    try:
        changed = 0
        for session_id, owner in owners.items():
            files = (await connection.execute(_CHARGE_SQL, (owner, session_id))).rowcount
            if files > (approved := approved_files[session_id]):
                await connection.rollback()
                raise ActionRefused(
                    f"{approved} files of conversation {session_id} were approved and {files} are in scope; "
                    "nothing was changed"
                )
            changed += files
        await connection.commit()
        return changed
    finally:
        await connection.close()
