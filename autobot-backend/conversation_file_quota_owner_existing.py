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
from dataclasses import dataclass, field, replace

from autobot_shared.logging_manager import get_logger
from chat_history.session_lease import CHAT_LEASE_BEST_EFFORT_WAIT_S, SessionLeaseError, session_lease
from conversation_file_quota import STILL_STORED, remaining_bytes
from security.session_owner_errors import SessionOwnerUnreadable
from services.approval_execution import ActionRefused

logger = get_logger(__name__)

# What tells an agent's file from a person's: the MCP tool writes as "agent" and marks the file as generated, the
# other agent route keeps the agent's name beside the file. A person's file has neither. Constants only (B608).
_AGENT_FILE_WITHOUT_OWNER = (
    f"quota_owner IS NULL AND {STILL_STORED} AND file_id IN ("  # nosec B608  # constants only, values are bound
    "SELECT m.file_id FROM file_metadata m JOIN conversation_files w ON w.file_id = m.file_id "
    "WHERE (m.metadata_key = 'agent_name' AND m.metadata_value = w.uploaded_by) "
    "OR (m.metadata_key = 'file_type' AND m.metadata_value = 'generated' AND w.uploaded_by = 'agent'))"
)
_PER_CONVERSATION_SQL = (
    "SELECT session_id, "  # nosec B608  # constants only, values are bound
    "GROUP_CONCAT(DISTINCT uploaded_by) AS writers, COUNT(*) AS files, SUM(file_size) AS size "
    f"FROM conversation_files WHERE {_AGENT_FILE_WITHOUT_OWNER} "
    "GROUP BY session_id ORDER BY session_id"
)
_PER_WRITER_SQL = (
    "SELECT uploaded_by, SUM(file_size) "  # nosec B608  # constants only, values are bound
    f"FROM conversation_files WHERE session_id = ? AND {_AGENT_FILE_WITHOUT_OWNER} GROUP BY uploaded_by"
)
_IN_SCOPE_SQL = (
    "SELECT COUNT(*), COALESCE(SUM(file_size), 0) "  # nosec B608  # constants only, values are bound
    f"FROM conversation_files WHERE session_id = ? AND {_AGENT_FILE_WITHOUT_OWNER}"
)
_CHARGE_SQL = (
    "UPDATE conversation_files SET quota_owner = ? "  # nosec B608  # constants only, values are bound
    f"WHERE session_id = ? AND {_AGENT_FILE_WITHOUT_OWNER}"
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
    #: Per owner, how much more counts against that name afterwards (less than nothing when more leaves it).
    added_by_owner: Counter[str] = field(default_factory=Counter)

    @property
    def files(self) -> int:
        return sum(item.files for item in self.conversations)


@dataclass(frozen=True)
class ApprovedCharge:
    """What the approver saw of one conversation."""

    owner: str
    files: int
    size: int


async def stored_session_owner(chats, session_id: str) -> str | None:
    """The recorded owner of a conversation; None when there is none, or it cannot be read (never a guess)."""
    try:
        owner = await chats.get_session_owner(session_id)
    except SessionOwnerUnreadable as exc:
        logger.warning("Quota owner: the owner of conversation %s could not be read: %s", session_id, exc)
        return None
    return owner if owner and isinstance(owner, str) else None


async def _added_by_owner(connection, conversations: tuple[AgentFiles, ...]) -> Counter[str]:
    """What moves to each owner, less what leaves that name: files of an agent that is called like the owner."""
    added: Counter[str] = Counter()
    leaving: Counter[str] = Counter()
    for item in conversations:
        added[item.owner] += item.size
        async with connection.execute(_PER_WRITER_SQL, (item.session_id,)) as cursor:
            for writer, size in await cursor.fetchall():
                leaving[writer] += size
    for owner in added:
        added[owner] -= leaving[owner]
    return added


async def _over_quota(connection, plan: QuotaOwnerPlan) -> frozenset[str]:
    return frozenset(
        [owner for owner, size in plan.added_by_owner.items() if await remaining_bytes(connection, owner) < size]
    )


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
    connection = await manager._get_async_db_connection()
    try:
        added = await _added_by_owner(connection, tuple(owned))
        plan = QuotaOwnerPlan(tuple(owned), files_left, added_by_owner=added)
        return replace(plan, over_quota=await _over_quota(connection, plan))
    finally:
        await connection.close()


async def _refuse_changed(connection, session_id: str, approved: ApprovedCharge) -> None:
    """Refuse when the conversation's files are not the number and size the approver saw."""
    async with connection.execute(_IN_SCOPE_SQL, (session_id,)) as cursor:
        files, size = await cursor.fetchone()
    if (files, size) != (approved.files, approved.size):
        raise ActionRefused(
            f"{approved.files} files ({approved.size} bytes) of conversation {session_id} were approved and "
            f"{files} ({size} bytes) are in scope; nothing was changed"
        )


async def _charge_one(connection, chats, session_id: str, approved: ApprovedCharge) -> int | None:
    """Charge one conversation while its lease is held, so its owner cannot change between the look and the update.

    None when the owner is not the approved one, or cannot be shown to be. The wait for the lease is short: the
    caller holds the database's write lock, which the holder of the lease may be waiting for.
    """
    try:
        async with session_lease(session_id, "charge_quota_owner", CHAT_LEASE_BEST_EFFORT_WAIT_S):
            if await stored_session_owner(chats, session_id) != approved.owner:
                return None
            await _refuse_changed(connection, session_id, approved)
            return (await connection.execute(_CHARGE_SQL, (approved.owner, session_id))).rowcount
    except SessionLeaseError as exc:
        logger.warning("Quota owner: conversation %s stays as it is, its lease: %s", session_id, type(exc).__name__)
        return None


async def charge_to_owners(manager, chats, approved: dict[str, ApprovedCharge]) -> tuple[int, int]:
    """Charge the agent files of each approved conversation to its owner; ``(files, conversations)`` changed.

    A conversation with another owner by now is left out. One whose files differ in number or size from what was
    approved means the approver saw something else: nothing is changed then, in any of them.
    """
    connection = await manager._get_async_db_connection()
    try:
        await connection.execute("BEGIN IMMEDIATE")
        charged = [await _charge_one(connection, chats, session_id, item) for session_id, item in approved.items()]
        await connection.commit()
        done = [files for files in charged if files is not None]
        return sum(done), len(done)
    finally:
        await connection.close()  # an unfinished transaction is rolled back with it
