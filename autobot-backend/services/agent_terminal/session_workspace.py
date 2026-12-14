# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The directory a command from a chat or terminal runs in: its own leased workspace (#23105).

A chat bound to a Company OS company runs its commands in a directory under the one configured workspaces root
(``AUTOBOT_WORKSPACES_DIR``): ``<root>/<company>/<session>``. The caller must own the chat
(``verified_conversation_owner``): a client-chosen conversation id is never enough. The session takes its OWN lease on
that directory through ``llc.services.workspace_lease.acquire_lease`` (#16818), renews it as it is used, and releases it
when its last user closes. A terminal opened with no chat gets the authenticated user's own workspace and lease. A
platform admin with no organisation (#23133) gets one keyed on their user id under a reserved directory of that same
root, resolved from the authenticated principal only; a non-admin with no organisation gets none. No
company, no configured root, a root or directory overlapping the installation root, or a lease that cannot be taken
means nowhere to run: the command is refused with a reason, never started in the installation root.
"""

import asyncio
import uuid
import weakref
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from constants.path_constants import PATH
from llc.services.workspace_lease import (
    LEASE_TTL_SECONDS,
    SESSION_RELEASE_REASON,
    WorkspaceCapacityExhausted,
    WorkspaceHolderReleased,
    WorkspaceLeaseHeld,
    acquire_session_workspace,
    release_holder,
)
from security.named_company import parse_uuid
from security.session_owner_errors import SessionOwnerUnreadable
from services.simple_pty import simple_pty_manager
from user_management.database import get_async_session_factory
from user_management.models import User

from .conversation_owner import ConversationNotOwnedError, verified_conversation_owner
from .models import REFUSAL_KEY, WORKSPACE_KEY

logger = get_logger(__name__)

#: What a client is told when a refusal is a deployment matter (no root, overlap, escape, lease); the detail is logged.
GENERIC_REFUSAL = "the session workspace is unavailable"

#: The reserved "company" an organisation-less platform admin's workspace lease is recorded under (#23133): a fixed
#: name-based (version 5) id, so it can never equal a real company's random one, and no company can be handed it.
ADMIN_WORKSPACE_COMPANY = uuid.uuid5(uuid.NAMESPACE_URL, "autobot:platform-admin-workspace")

#: How often a worker renews the lease of a workspace one of its shells is using, so an idle or long-running shell
#: never lets it expire (and the sweep never proposes a live directory for disposal).
HEARTBEAT_INTERVAL_S = env_int_clamped(
    "LLC_WORKSPACE_HEARTBEAT_SECONDS", LEASE_TTL_SECONDS // 8, 1, max(1, LEASE_TTL_SECONDS - 1)
)

#: How long a failed database release waits before it is tried again; never longer than the heartbeat interval.
RELEASE_RETRY_INTERVAL_S = env_int_clamped("LLC_WORKSPACE_RELEASE_RETRY_SECONDS", 60, 1, 3600)

#: owner -> the surfaces on THIS worker using that owner's workspace: it drives the heartbeat. Whether the lease is
#: released is decided by the holders recorded on the lease itself, which every worker shares.
_holders: dict[str, set[str]] = {}
_heartbeats: dict[str, "asyncio.Task[None]"] = {}

#: owner -> holders this worker let go of whose database release failed: retried until it lands, never renewed. A
#: holder left on the lease would keep the slot occupied after the last live holder closed.
_pending_release: dict[str, set[str]] = {}
_retries: dict[str, "asyncio.Task[None]"] = {}
#: owner -> the lock that orders a take against a release (and a retried release) of that owner's holders: a holder
#: re-taken while its release is in flight must not be released from under the shell that just took it.
_owner_locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()


class WorkspaceUnavailable(Exception):
    """The session has no workspace to run commands in; ``str(exc)`` is the reason a client may be told."""


def _owner_lock(owner: str) -> asyncio.Lock:
    """The lock for *owner*'s holders; it lives only while something holds or awaits it."""
    lock = _owner_locks.get(owner)
    if lock is None:
        lock = _owner_locks[owner] = asyncio.Lock()
    return lock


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


async def _take_lease(company: uuid.UUID, owner: str, root: Path, holder: str, renew_only: bool = False):
    """The owner's lease, taken or renewed. Two first acquires racing hit the live-path unique index (migration
    097) on one insert; that one retries, and then renews the lease the other took."""
    for attempt in (1, 2):
        try:
            async with get_async_session_factory()() as db:
                lease = await acquire_session_workspace(
                    db, company_id=company, owner=owner, root=root, holder=holder, renew_only=renew_only
                )
                await db.commit()
            return lease
        except WorkspaceLeaseHeld:
            raise _unavailable(f"the session workspace of {owner} is leased to another holder") from None
        except WorkspaceCapacityExhausted:
            raise _unavailable("every session workspace slot is held by a live lease") from None
        except IntegrityError:
            logger.info("Concurrent first lease for %s (attempt %d); retrying", owner, attempt)
    raise _unavailable(f"the session workspace of {owner} could not be leased")


def _forget_holder(owner: str, holder: str) -> None:
    """Drop a holder this worker no longer has; the owner's beat ends with its last holder."""
    users = _holders.get(owner)
    if users is None:
        return
    users.discard(holder)
    if not users:
        _holders.pop(owner, None)
        _heartbeats.pop(owner, None)  # the beat is the caller, or ends with its loop: never cancel it from here


async def _renew_holder(owner: str, company: uuid.UUID, root: Path, holder: str) -> None:
    """Renew the lease for one holder; one closed on another worker is forgotten here instead of re-recorded."""
    try:
        async with _owner_lock(owner):
            await _take_lease(company, owner, root, holder, renew_only=True)
            if holder not in _holders.get(owner, ()):
                await _release_in_db(owner, holder)  # released mid-beat: undo the holder the renewal re-added
    except WorkspaceHolderReleased:
        logger.info("Workspace holder %s of %s was closed on another worker; no longer renewing it", holder, owner)
        _forget_holder(owner, holder)
    except Exception:  # a DB or other fault must not end the beat: the next one retries
        logger.exception("Could not renew or settle the workspace lease of %s; the next beat retries", owner)


async def _beat(owner: str, company: uuid.UUID, root: Path) -> None:
    """Renew *owner*'s lease on a timer for as long as a shell of this worker uses the workspace."""
    while _holders.get(owner) and _heartbeats.get(owner) is asyncio.current_task():  # a superseded beat ends
        await asyncio.sleep(HEARTBEAT_INTERVAL_S)
        for holder in list(_holders.get(owner, ())):
            await _renew_holder(owner, company, root, holder)


async def _prepared_directory(company: uuid.UUID, owner: str, root: Path, holder: str) -> str:
    """The leased directory, prepared; a failed preparation lets go of a hold only this call took."""
    lease = await _take_lease(company, owner, root, holder)
    try:
        return _session_directory(lease.path, root)
    except WorkspaceUnavailable:
        if holder not in _holders.get(owner, ()):  # a hold already live (a renewal) is kept
            await _release_or_retain(owner, holder)
        raise


async def _leased_directory(company: uuid.UUID, owner: str, holder: str) -> str:
    root = _workspaces_root()
    async with _owner_lock(owner):
        directory = await _prepared_directory(company, owner, root, holder)
        _holders.setdefault(owner, set()).add(holder)
        _pending_release.get(owner, set()).discard(holder)  # taken again: active, no longer a release to retry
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


async def _is_platform_admin(principal_id: str) -> bool:
    """Whether the user is a platform admin NOW (``users.is_platform_admin``, the source of the token's admin role)."""
    try:
        user_id = uuid.UUID(str(principal_id))
        async with get_async_session_factory()() as db:
            flag = (await db.execute(select(User.is_platform_admin).where(User.id == user_id))).scalar_one_or_none()
    except Exception as exc:  # a malformed id or an unreadable user is no admin: fail closed
        logger.warning("Platform admin status of %s could not be read: %s", principal_id, exc.__class__.__name__)
        return False
    return bool(flag)


async def user_workspace(principal_id: Optional[str], org_id: Any, holder: str) -> str:
    """The authenticated user's own leased workspace, for a session with no chat (ids from the principal only).

    With an organisation it is under that company; a platform admin with none (#23133) gets one under the reserved
    admin directory, keyed on their user id. Anyone else with no organisation is refused.
    """
    if not principal_id:
        raise WorkspaceUnavailable("the session has no authenticated user and organization, so no workspace")
    company = parse_uuid(org_id)
    if company is None and await _is_platform_admin(str(principal_id)):
        company = ADMIN_WORKSPACE_COMPANY
    if company is None:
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
    """*holder* is done with *owner*'s workspace. The lease is released only when no holder on any worker is left.

    A database release that fails is kept and retried (``_pending_release``), so the close itself never fails.
    """
    async with _owner_lock(owner):
        users = _holders.get(owner, set())
        users.discard(holder)
        if not users:
            _holders.pop(owner, None)
            beat = _heartbeats.pop(owner, None)
            if beat:
                beat.cancel()
        await _release_or_retain(owner, holder)


async def _release_in_db(owner: str, holder: str) -> None:
    async with get_async_session_factory()() as db:
        await release_holder(db, owner, holder, SESSION_RELEASE_REASON)
        await db.commit()


async def _release_or_retain(owner: str, holder: str) -> None:
    """Release *holder* in the database; on a fault keep it pending and retry, never leave it on the lease."""
    try:
        await _release_in_db(owner, holder)
    except Exception:
        logger.exception("Could not release %s of the workspace %s; retrying until it lands", holder, owner)
        _pending_release.setdefault(owner, set()).add(holder)
        retry = _retries.get(owner)
        if retry is None or retry.done():
            _retries[owner] = asyncio.create_task(_retry_pending(owner))


async def _retry_pending(owner: str) -> None:
    """Retry the failed database releases of *owner* on the heartbeat interval until none is left."""
    while _pending_release.get(owner):
        await asyncio.sleep(min(RELEASE_RETRY_INTERVAL_S, HEARTBEAT_INTERVAL_S))
        for holder in list(_pending_release.get(owner, ())):
            await _retry_one(owner, holder)
        if not _pending_release.get(owner):
            _pending_release.pop(owner, None)


async def _retry_one(owner: str, holder: str) -> None:
    """One retry of a failed release, ordered against a take of the same holder by the owner's lock."""
    async with _owner_lock(owner):
        if holder in _holders.get(owner, ()):  # taken again meanwhile: it is active, not pending
            _pending_release.get(owner, set()).discard(holder)
            return
        try:
            await _release_in_db(owner, holder)
            _pending_release.get(owner, set()).discard(holder)
        except Exception:
            logger.exception("Could not release %s of the workspace %s; the next retry follows", holder, owner)


async def cancel_background_tasks() -> None:
    """Shutdown: stop every heartbeat and release retry of this worker; their leases then expire or are released."""
    tasks = [*_heartbeats.values(), *_retries.values()]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    _heartbeats.clear()
    _retries.clear()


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
