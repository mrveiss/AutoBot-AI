# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The directory a command from a chat or terminal runs in: its own leased workspace (#23105).

A chat bound to a Company OS company runs its commands in a directory under the one configured workspaces root
(``AUTOBOT_WORKSPACES_DIR``): ``<root>/<company>/<session>``. The caller must own the chat
(``verified_conversation_owner``): a client-chosen conversation id is never enough. The session takes its OWN lease on
that directory through ``llc.services.workspace_lease.acquire_lease`` (#16818), renews it as it is used, and releases it
when its last user closes. A terminal opened with no chat gets the authenticated user's own workspace and lease. No
company, no configured root, a root or directory overlapping the installation root, or a lease that cannot be taken
means nowhere to run: the command is refused with a reason, never started in the installation root.
"""

import asyncio
import uuid
from pathlib import Path
from typing import Any, Optional

from sqlalchemy.exc import IntegrityError

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from constants.path_constants import PATH
from llc.services.workspace_lease import (
    LEASE_TTL_SECONDS,
    SESSION_RELEASE_REASON,
    WorkspaceCapacityExhausted,
    WorkspaceLeaseHeld,
    acquire_session_workspace,
    release_holder,
)
from security.named_company import parse_uuid
from security.session_owner_errors import SessionOwnerUnreadable
from services.simple_pty import simple_pty_manager
from user_management.database import get_async_session_factory

from .conversation_owner import ConversationNotOwnedError, verified_conversation_owner
from .models import REFUSAL_KEY, WORKSPACE_KEY

logger = get_logger(__name__)

#: What a client is told when a refusal is a deployment matter (no root, overlap, escape, lease); the detail is logged.
GENERIC_REFUSAL = "the session workspace is unavailable"

#: How often a worker renews the lease of a workspace one of its shells is using, so an idle or long-running shell
#: never lets it expire (and the sweep never proposes a live directory for disposal).
HEARTBEAT_INTERVAL_S = env_int_clamped(
    "LLC_WORKSPACE_HEARTBEAT_SECONDS", LEASE_TTL_SECONDS // 8, 1, max(1, LEASE_TTL_SECONDS - 1)
)

#: owner -> the surfaces on THIS worker using that owner's workspace: it drives the heartbeat. Whether the lease is
#: released is decided by the holders recorded on the lease itself, which every worker shares.
_holders: dict[str, set[str]] = {}
_heartbeats: dict[str, "asyncio.Task[None]"] = {}


class WorkspaceUnavailable(Exception):
    """The session has no workspace to run commands in; ``str(exc)`` is the reason a client may be told."""


def _unavailable(detail: str) -> WorkspaceUnavailable:
    """A refusal for a deployment matter: the client gets the generic text, the log the detail."""
    logger.warning("Session workspace refused: %s", detail)
    return WorkspaceUnavailable(GENERIC_REFUSAL)


def workspace_owner(conversation_id: str) -> str:
    """The lease owner of a chat's workspace: one per chat, shared by its agent terminal, overseer and terminal."""
    return f"chat:{conversation_id}"


def user_owner(principal_id: str) -> str:
    """The lease owner of a user's own workspace, keyed on the stable principal id: a username can be renamed."""
    return f"user:{principal_id}"


def owner_key(conversation_id: Optional[str], principal_id: Optional[str]) -> str:
    """Whose workspace a session uses: its chat's, else its user's own."""
    return workspace_owner(conversation_id) if conversation_id else user_owner(principal_id or "")


def _outside_install_root(resolved: Path) -> Path:
    """*resolved*, if it is neither inside the installation root nor containing it."""
    install_root = Path(str(PATH.PROJECT_ROOT)).resolve()
    if resolved.is_relative_to(install_root) or install_root.is_relative_to(resolved):
        raise _unavailable("the workspaces root overlaps the installation root")
    return resolved


def _workspaces_root() -> Path:
    """The configured workspaces root, resolved; refused when unset or overlapping the installation root."""
    if not config.path.workspaces_dir:
        raise _unavailable("no workspaces root is configured")
    return _outside_install_root(config.path.resolve(config.path.workspaces_dir).resolve())


def _contained(path: Path, root: Path) -> Path:
    """*path* resolved (symlinks included) BEFORE it is created: it must lie under *root*, outside the install root."""
    resolved = _outside_install_root(path.resolve())
    if not resolved.is_relative_to(root):
        raise _unavailable("the session workspace is outside the workspaces root")
    return resolved


def _session_directory(leased_path: str, root: Path) -> str:
    """The leased directory and its company directory, each checked for containment and then created at 0o700."""
    directory = Path(leased_path)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        for level in (directory.parent, directory):
            _contained(level, root)
            level.mkdir(exist_ok=True)
            level.chmod(0o700)  # an existing directory keeps its mode, and mkdir's is subject to the umask
    except OSError as exc:
        raise _unavailable(f"the session workspace could not be prepared: {exc.__class__.__name__}") from None
    return str(_contained(directory, root))


async def _chat_company(chat_history_manager: Any, conversation_id: Optional[str]):
    if not conversation_id:
        raise WorkspaceUnavailable("the session is not bound to a chat, so it has no company workspace")
    if not chat_history_manager:
        raise WorkspaceUnavailable("the chat's company cannot be read")
    try:
        company = parse_uuid(await chat_history_manager.get_session_company(conversation_id))
    except SessionOwnerUnreadable:
        raise WorkspaceUnavailable("the chat's company could not be read") from None
    if company is None:
        raise WorkspaceUnavailable("the chat belongs to no company, so it has no workspace")
    return company


async def require_chat_owner(chat_history_manager: Any, conversation_id: Optional[str], caller: Optional[str]) -> None:
    """Refuse unless *caller* (the authenticated principal, never a client field) owns the chat (#22605, #17422)."""
    if not conversation_id or not caller:
        raise WorkspaceUnavailable("the chat could not be verified as yours")
    try:
        owner = await verified_conversation_owner(chat_history_manager, conversation_id)
    except ConversationNotOwnedError:
        raise WorkspaceUnavailable("the chat could not be verified as yours") from None
    if owner != caller:
        raise WorkspaceUnavailable("the chat could not be verified as yours")


async def _take_lease(company: uuid.UUID, owner: str, root: Path, holder: str):
    """The owner's lease, taken or renewed. Two first acquires racing hit the live-path unique index (migration
    097) on one insert; that one retries, and then renews the lease the other took."""
    for attempt in (1, 2):
        try:
            async with get_async_session_factory()() as db:
                lease = await acquire_session_workspace(db, company_id=company, owner=owner, root=root, holder=holder)
                await db.commit()
            return lease
        except WorkspaceLeaseHeld:
            raise _unavailable(f"the session workspace of {owner} is leased to another holder") from None
        except WorkspaceCapacityExhausted:
            raise _unavailable("every session workspace slot is held by a live lease") from None
        except IntegrityError:
            logger.info("Concurrent first lease for %s (attempt %d); retrying", owner, attempt)
    raise _unavailable(f"the session workspace of {owner} could not be leased")


async def _beat(owner: str, company: uuid.UUID, root: Path) -> None:
    """Renew *owner*'s lease on a timer for as long as a shell of this worker uses the workspace."""
    while _holders.get(owner):
        await asyncio.sleep(HEARTBEAT_INTERVAL_S)
        holders = _holders.get(owner)
        if not holders:
            return
        holder = next(iter(holders))
        try:
            await _take_lease(company, owner, root, holder)
            if holder not in _holders.get(owner, ()):
                await _release_in_db(owner, holder)  # released mid-beat: undo the holder the renewal re-added
        except Exception:  # a DB or other fault must not end the beat: the next one retries
            logger.exception("Could not renew or settle the workspace lease of %s; the next beat retries", owner)


async def _leased_directory(company: uuid.UUID, owner: str, holder: str) -> str:
    root = _workspaces_root()
    lease = await _take_lease(company, owner, root, holder)
    directory = _session_directory(lease.path, root)
    _holders.setdefault(owner, set()).add(holder)
    beat = _heartbeats.get(owner)
    if beat is None or beat.done():
        _heartbeats[owner] = asyncio.create_task(_beat(owner, company, root))
    return directory


async def conversation_workspace(
    chat_history_manager: Any, conversation_id: Optional[str], caller: Optional[str], holder: str
) -> str:
    """The chat's leased workspace (taken or renewed now) for its verified owner *caller*; else refused."""
    await require_chat_owner(chat_history_manager, conversation_id, caller)
    company = await _chat_company(chat_history_manager, conversation_id)
    return await _leased_directory(company, workspace_owner(conversation_id), holder)


async def user_workspace(principal_id: Optional[str], org_id: Any, holder: str) -> str:
    """The authenticated user's own leased workspace, for a session with no chat (ids from the principal only)."""
    company = parse_uuid(org_id)
    if not principal_id or company is None:
        raise WorkspaceUnavailable("the session has no authenticated user and organization, so no workspace")
    return await _leased_directory(company, user_owner(str(principal_id)), holder)


async def session_workspace_dir(
    chat_history_manager: Any,
    conversation_id: Optional[str],
    caller: Optional[str],
    principal_id: Optional[str],
    org_id: Any,
    holder: str,
) -> str:
    """A session's workspace: its chat's (the caller must own it), else the authenticated user's own."""
    if conversation_id:
        return await conversation_workspace(chat_history_manager, conversation_id, caller, holder)
    return await user_workspace(principal_id, org_id, holder)


def shell_in_workspace(pty_session_id: str, workspace_dir: str, manager: Any = None) -> Any:
    """The session's shell if it is alive and was started in *workspace_dir*, else a new one there (None if it fails).

    A shell started anywhere else (the installation root, before #23105; another company's workspace) is closed, never
    reused: the directory a command runs in is the one it was resolved to now.
    """
    manager = manager or simple_pty_manager
    pty = manager.get_session(pty_session_id)
    if pty and pty.is_alive() and pty.start_cwd == workspace_dir:
        return pty
    if pty:
        logger.warning("PTY session %s is dead or outside its workspace; recreating", pty_session_id)
        manager.close_session(pty_session_id)
    return manager.create_session(pty_session_id, initial_cwd=workspace_dir, pipefail=True) or None


async def shell_for_chat(
    manager: Any, chat_history_manager: Any, conversation_id: str, caller: Optional[str], pty_session_id: str
) -> Any:
    """The chat's shell in its leased workspace; ``WorkspaceUnavailable`` if the caller or chat has none."""
    holder = f"shell:{pty_session_id}"
    workspace_dir = await conversation_workspace(chat_history_manager, conversation_id, caller, holder)
    pty = shell_in_workspace(pty_session_id, workspace_dir, manager)
    if pty is None:
        await release_workspace_hold(workspace_owner(conversation_id), holder)
        raise _unavailable("the shell could not be started in the session workspace")
    return pty


async def release_workspace_hold(owner: str, holder: str) -> None:
    """*holder* is done with *owner*'s workspace. The lease is released only when no holder on any worker is left."""
    users = _holders.get(owner, set())
    users.discard(holder)
    if not users:
        _holders.pop(owner, None)
        beat = _heartbeats.pop(owner, None)
        if beat:
            beat.cancel()
    await _release_in_db(owner, holder)


async def _release_in_db(owner: str, holder: str) -> None:
    async with get_async_session_factory()() as db:
        await release_holder(db, owner, holder, SESSION_RELEASE_REASON)
        await db.commit()


async def stamp_workspace(
    chat_history_manager: Any,
    conversation_id: Optional[str],
    ids: tuple,
    holder: str,
    metadata: dict,
) -> Optional[str]:
    """Resolve the workspace into *metadata* (server-set: any caller-supplied value is overwritten); None if refused.

    ``ids`` is the authenticated ``(caller, principal id, organization id)``.
    """
    caller, principal_id, org_id = ids
    metadata.pop(WORKSPACE_KEY, None)
    metadata.pop(REFUSAL_KEY, None)
    try:
        metadata[WORKSPACE_KEY] = await session_workspace_dir(
            chat_history_manager, conversation_id, caller, principal_id, org_id, holder
        )
    except WorkspaceUnavailable as exc:
        metadata[REFUSAL_KEY] = f"command not run: {exc}"
        logger.warning("Agent command workspace refused: %s", exc)
        return None
    return metadata[WORKSPACE_KEY]
