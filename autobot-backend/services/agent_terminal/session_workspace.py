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

from sqlalchemy.exc import IntegrityError

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from constants.path_constants import PATH
from llc.exceptions import refusal_text_keeping_public_reason
from llc.services.workspace_lease import (
    LEASE_TTL_SECONDS,
    SESSION_RELEASE_REASON,
    WorkspaceCapacityExhausted,
    WorkspaceFenced,
    WorkspaceHolderReleased,
    WorkspaceLeaseHeld,
    acquire_session_workspace,
    release_holder,
)
from security.named_company import parse_uuid
from security.session_owner_errors import SessionOwnerUnreadable
from services.simple_pty import simple_pty_manager
from user_management.database import get_async_session_factory
from user_management.platform_admin import is_platform_admin

from . import workspace_fence as fence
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

#: What every process-local map below is keyed on: ``(company, owner)`` (the company is ``None`` only in an unscoped
#: database release, which touches no map). One owner (``user:<id>``) can hold leases under
#: two companies (an organisation-less admin's reserved one, then a real one), and each lease needs its own beat.
WorkspaceKey = tuple[Optional[uuid.UUID], str]

#: key -> the surfaces on THIS worker using that workspace: it drives the heartbeat. Whether the lease is
#: released is decided by the holders recorded on the lease itself, which every worker shares.
_holders: dict[WorkspaceKey, set[str]] = {}
_heartbeats: dict[WorkspaceKey, "asyncio.Task[None]"] = {}
#: (key, holder) -> the generation of the grant this worker's holder was given (#23221): carried on every confirm and
#: renewal, so a holder of an earlier grant is refused (``WorkspaceFenced``) once the path was granted again.
_generations: dict[tuple[WorkspaceKey, str], int] = {}

#: key -> holders this worker let go of whose database release failed: retried until it lands, never renewed. A
#: holder left on the lease would keep the slot occupied after the last live holder closed.
_pending_release: dict[WorkspaceKey, set[str]] = {}
_retries: dict[WorkspaceKey, "asyncio.Task[None]"] = {}
#: owner -> holders of a hold this worker never recorded whose unscoped database release failed, and the task that
#: retries them. Keyed on the owner alone: no ``(None, owner)`` key enters any map above.
_pending_unscoped: dict[str, set[str]] = {}
_unscoped_retries: dict[str, "asyncio.Task[None]"] = {}
#: keys whose last heartbeat renewal was refused and already warned about: one warning per refusal run, cleared by the
#: next successful renewal or take, or when the key's last holder goes, so a refusal does not log on every beat.
_renewal_refused: set[WorkspaceKey] = set()
#: owner -> the ONE lock every mutation of that owner's state takes (a take, a release, a renewal, a retry, whichever
#: company): a holder re-taken while its release is in flight must not be released from under its new shell.
_owner_locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()


class WorkspaceUnavailable(Exception):
    """The session has no workspace to run commands in; ``public_detail`` is the reason a client may be told."""

    @property
    def public_detail(self) -> str:
        """A whitelist, deliberately narrower than ``PublicMessageMixin``'s ``str(self)`` (#21579, #17601): only a
        reason in ``fence.CLIENT_REFUSALS`` is told verbatim, any other maps to the generic text."""
        return str(self) if str(self) in fence.CLIENT_REFUSALS else GENERIC_REFUSAL


def _log_release_fault(exc: BaseException, holder: str, owner: object) -> None:
    """A cancelled release is expected on shutdown (a warning); any other fault keeps its traceback."""
    if isinstance(exc, asyncio.CancelledError):
        logger.warning("Release of %s from the workspace %s was cancelled; retrying until it lands", holder, owner)
    else:
        logger.exception("Could not release %s of the workspace %s; retrying until it lands", holder, owner)


def _owner_lock(owner: str) -> asyncio.Lock:
    """The lock for *owner*'s holders, over every company; it lives only while something holds or awaits it.

    INVARIANT: code holding it never acquires a second lock (and the lock is not re-entrant, so nothing under it calls
    a function that takes it): with one lock per owner there is no lock ordering to get wrong.
    """
    lock = _owner_locks.get(owner)
    if lock is None:
        lock = _owner_locks[owner] = asyncio.Lock()
    return lock


def _unavailable(detail: str, quiet: bool = False) -> WorkspaceUnavailable:
    """A refusal for a deployment matter: the client gets the generic text, the log the detail.

    *quiet* (a heartbeat renewal, which repeats every beat) logs the detail at DEBUG; the beat warns once itself.
    """
    (logger.debug if quiet else logger.warning)("Session workspace refused: %s", detail)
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
    try:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        for level in (directory.parent, directory):
            _contained(level, root)
            level.mkdir(exist_ok=True)
            level.chmod(0o700)  # an existing directory keeps its mode, and mkdir's is subject to the umask
    except OSError as exc:
        raise _unavailable(f"the session workspace could not be prepared: {exc.__class__.__name__}") from None
    return str(_contained(directory, root))


async def _chat_company(chat_history_manager: Any, conversation_id: Optional[str]):
    if not conversation_id:
        raise WorkspaceUnavailable(fence.NOT_BOUND_TO_CHAT)
    if not chat_history_manager:
        raise WorkspaceUnavailable(fence.COMPANY_CANNOT_BE_READ)
    try:
        company = parse_uuid(await chat_history_manager.get_session_company(conversation_id))
    except SessionOwnerUnreadable:
        raise WorkspaceUnavailable(fence.COMPANY_COULD_NOT_BE_READ) from None
    if company is None:
        raise WorkspaceUnavailable(fence.CHAT_HAS_NO_COMPANY)
    return company


async def require_chat_owner(chat_history_manager: Any, conversation_id: Optional[str], caller: Optional[str]) -> None:
    """Refuse unless *caller* (the authenticated principal, never a client field) owns the chat (#22605, #17422)."""
    if not conversation_id or not caller:
        raise WorkspaceUnavailable(fence.CHAT_NOT_YOURS)
    try:
        owner = await verified_conversation_owner(chat_history_manager, conversation_id)
    except ConversationNotOwnedError:
        raise WorkspaceUnavailable(fence.CHAT_NOT_YOURS) from None
    if owner != caller:
        raise WorkspaceUnavailable(fence.CHAT_NOT_YOURS)


async def _take_lease(
    company: uuid.UUID, owner: str, root: Path, holder: str, renew_only: bool = False, generation: Optional[int] = None
):
    """The owner's lease, taken or renewed (a *generation* is checked on a renewal, #23221). Two first acquires racing
    hit the live-path unique index (migration 097) on one insert; that one retries, and then renews the lease the
    other took."""
    for attempt in (1, 2):
        try:
            async with get_async_session_factory()() as db:
                lease = await acquire_session_workspace(
                    db,
                    company_id=company,
                    owner=owner,
                    root=root,
                    holder=holder,
                    renew_only=renew_only,
                    generation=generation,
                )
                await db.commit()
            return lease
        except WorkspaceLeaseHeld:
            raise _unavailable(f"the session workspace of {owner} is leased to another holder", renew_only) from None
        except WorkspaceCapacityExhausted:
            raise _unavailable("every session workspace slot is held by a live lease", renew_only) from None
        except IntegrityError:
            logger.info("Concurrent first lease for %s (attempt %d); retrying", owner, attempt)
    raise _unavailable(f"the session workspace of {owner} could not be leased", renew_only)


def _forget_holder(key: WorkspaceKey, holder: str) -> None:
    """Drop a holder this worker no longer has; the workspace's beat ends with its last holder."""
    _generations.pop((key, holder), None)
    users = _holders.get(key)
    if users is None:
        return
    users.discard(holder)
    if not users:
        _holders.pop(key, None)
        _renewal_refused.discard(key)
        _heartbeats.pop(key, None)  # the beat is the caller, or ends with its loop: never cancel it from here


async def _renew_holder(key: WorkspaceKey, root: Path, holder: str) -> None:
    """Renew the lease for one holder; one closed on another worker is forgotten here instead of re-recorded."""
    company, owner = key
    try:
        async with _owner_lock(owner):
            await _take_lease(company, owner, root, holder, renew_only=True, generation=_generations.get((key, holder)))
            _renewal_refused.discard(key)
            if holder not in _holders.get(key, ()):
                await _release_in_db(key, holder)  # released mid-beat: undo the holder the renewal re-added
    except WorkspaceHolderReleased as exc:  # closed on another worker, or (``WorkspaceFenced``) granted again since
        logger.info(
            "Workspace holder %s of %s was %s; no longer renewing it",
            holder,
            owner,
            "reassigned" if isinstance(exc, WorkspaceFenced) else "closed on another worker",
        )
        _forget_holder(key, holder)
        fence.stop_holder_commands(holder)  # a command already running keeps writing: the token cannot stop it (#23221)
    except WorkspaceUnavailable:  # refused (the detail is logged at DEBUG by _take_lease): the next beat retries
        if key not in _renewal_refused:
            _renewal_refused.add(key)
            logger.warning("Workspace lease of %s was not renewed; retrying each beat until it is", owner)
    except Exception:  # a DB or other fault must not end the beat: the next one retries
        logger.exception("Could not renew or settle the workspace lease of %s; the next beat retries", owner)


async def _beat(key: WorkspaceKey, root: Path) -> None:
    """Renew the lease of *key*'s company and owner on a timer for as long as a shell of this worker uses it."""
    while _holders.get(key) and _heartbeats.get(key) is asyncio.current_task():  # a superseded beat ends
        await asyncio.sleep(HEARTBEAT_INTERVAL_S)
        for holder in list(_holders.get(key, ())):
            await _renew_holder(key, root, holder)


async def _confirm_known(key: WorkspaceKey, root: Path, holder: str, known: int):
    """Confirm *holder*'s grant at generation *known*; a fence stops what it still runs and forgets the hold (#23221).

    The stale commands are stopped here, not left to the next beat: the next command takes afresh and gets a new shell,
    never the one a stale command is still writing in. ``WorkspaceHolderReleased`` (closed elsewhere) propagates.
    """
    try:
        return await _take_lease(key[0], key[1], root, holder, renew_only=True, generation=known)
    except (WorkspaceFenced, WorkspaceHolderReleased) as exc:
        _forget_holder(key, holder)
        fence.stop_holder_commands(holder)
        if not isinstance(exc, WorkspaceFenced):
            raise  # closed elsewhere: the caller decides, what it still ran here has no grant either
        logger.warning("Workspace of %s was granted again since %s took it; refusing this command", key[1], holder)
        raise WorkspaceUnavailable(fence.FENCED_REFUSAL) from None


async def _confirm_or_take(key: WorkspaceKey, root: Path, holder: str):
    """Confirm-and-renew the holder's grant at the generation it was given, else take the lease afresh (#23221).

    A holder this worker knows is confirmed with ``renew_only`` and its generation: a lease granted again since
    refuses it (``WorkspaceUnavailable`` with the fixed text), and the next call, its hold forgotten, takes afresh. A
    hold closed elsewhere is simply taken again, as before the token.
    """
    known = _generations.get((key, holder))
    if known is None:
        return await _take_lease(key[0], key[1], root, holder)
    try:
        return await _confirm_known(key, root, holder, known)
    except WorkspaceHolderReleased:  # forgotten and stopped by _confirm_known
        return await _take_lease(key[0], key[1], root, holder)


async def _prepared_directory(key: WorkspaceKey, root: Path, holder: str) -> str:
    """The leased directory, prepared; a failed preparation lets go of a hold only this call took."""
    lease = await _confirm_or_take(key, root, holder)
    _generations[(key, holder)] = lease.generation
    try:
        return _session_directory(lease.path, root)
    except WorkspaceUnavailable:
        if holder not in _holders.get(key, ()):  # a hold already live (a renewal) is kept
            _generations.pop((key, holder), None)
            await _release_or_retain(key, holder)
        raise


def granted_generation(owner: str, holder: str, company: Optional[uuid.UUID] = None) -> Optional[int]:
    """The generation of the grant *holder* holds on *owner*'s workspace on this worker, or None if it holds none."""
    for (key, held_by), generation in _generations.items():
        if held_by == holder and key[1] == owner and company in (None, key[0]):
            return generation
    return None


def _unqueue_unscoped(owner: str, holder: str) -> None:
    """*holder* is taken again here: an unscoped release queued for it must not strip the live hold."""
    pending = _pending_unscoped.get(owner)
    if pending is None:
        return
    pending.discard(holder)
    if not pending:
        _pending_unscoped.pop(owner, None)
        task = _unscoped_retries.pop(owner, None)
        if task:
            task.cancel()


async def _leased_directory(company: uuid.UUID, owner: str, holder: str) -> str:
    root = _workspaces_root()
    key: WorkspaceKey = (company, owner)
    async with _owner_lock(owner):
        directory = await _prepared_directory(key, root, holder)
        _renewal_refused.discard(key)
        _holders.setdefault(key, set()).add(holder)
        _pending_release.get(key, set()).discard(holder)  # taken again: active, no longer a release to retry
        _unqueue_unscoped(key[1], holder)
    beat = _heartbeats.get(key)
    if beat is None or beat.done():
        _heartbeats[key] = asyncio.create_task(_beat(key, root))
    return directory


async def conversation_workspace(
    chat_history_manager: Any, conversation_id: Optional[str], caller: Optional[str], holder: str
) -> str:
    """The chat's leased workspace (taken or renewed now) for its verified owner *caller*; else refused."""
    await require_chat_owner(chat_history_manager, conversation_id, caller)
    company = await _chat_company(chat_history_manager, conversation_id)
    return await _leased_directory(company, workspace_owner(conversation_id), holder)


async def user_workspace(principal_id: Optional[str], org_id: Any, holder: str) -> str:
    """The authenticated user's own leased workspace, for a session with no chat (ids from the principal only).

    With an organisation it is under that company; a platform admin with none (#23133) gets one under the reserved
    admin directory, keyed on their user id. Anyone else with no organisation is refused. An admin who later joins an
    organisation gets the company workspace; their organisation-less admin directory is not migrated.
    """
    if not principal_id:
        raise WorkspaceUnavailable(fence.NO_AUTHENTICATED_ORG)
    company = parse_uuid(org_id)
    if company is None and await is_platform_admin(None, principal_id):
        company = ADMIN_WORKSPACE_COMPANY
    if company is None:
        raise WorkspaceUnavailable(fence.NO_AUTHENTICATED_ORG)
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


def shell_in_workspace(
    pty_session_id: str, workspace_dir: str, manager: Any = None, holder: Optional[str] = None
) -> Any:
    """The session's shell if it is alive and was started in *workspace_dir*, else a new one there (None if it fails).

    A shell started anywhere else (the installation root, before #23105; another company's workspace) is closed, never
    reused: the directory a command runs in is the one it was resolved to now.
    """
    manager = manager or simple_pty_manager
    pty = manager.get_session(pty_session_id)
    reusable = pty and pty.is_alive() and pty.start_cwd == workspace_dir
    if not (reusable and not (holder and fence.shared_across_grants(pty, holder, _generations))):
        if pty:
            logger.warning("PTY session %s is dead, misplaced or of another grant; recreating", pty_session_id)
            manager.close_session(pty_session_id)
        pty = manager.create_session(pty_session_id, initial_cwd=workspace_dir, pipefail=True) or None
    if pty and holder:  # recorded, with its instance, so a fence of the holder closes this shell only (#23221)
        fence.bind_shell(holder, pty_session_id, manager, pty)
    return pty


async def shell_for_chat(
    manager: Any, chat_history_manager: Any, conversation_id: str, caller: Optional[str], pty_session_id: str
) -> Any:
    """The chat's shell in its leased workspace; ``WorkspaceUnavailable`` if the caller or chat has none."""
    holder = f"shell:{pty_session_id}"
    workspace_dir = await conversation_workspace(chat_history_manager, conversation_id, caller, holder)
    pty = shell_in_workspace(pty_session_id, workspace_dir, manager, holder)
    if pty is None:
        await release_workspace_hold(workspace_owner(conversation_id), holder)
        raise _unavailable("the shell could not be started in the session workspace")
    return pty


async def release_workspace_hold(owner: str, holder: str) -> None:
    """*holder* is done with *owner*'s workspace. The lease is released only when no holder on any worker is left.

    Under the owner's lock, so no take of that owner is mid-flight: the workspace is the one(s) of *owner* this worker
    recorded *holder* on. With none recorded (the hold is on another worker) the holder is let go of on every lease of
    *owner*; the database row lock orders that against the other worker. A release that fails is kept and retried
    (``_pending_release`` for a recorded workspace, ``_pending_unscoped`` otherwise).
    """
    async with _owner_lock(owner):
        keys = [key for key, users in _holders.items() if key[1] == owner and holder in users]
        if not keys:
            await _release_unrecorded(owner, holder)
        for key in keys:
            await _release_hold(key, holder)


async def _release_unrecorded(owner: str, holder: str) -> None:
    """Let go of *holder* on every lease of *owner*, for a hold this worker never recorded; never fails the close.

    A failure is retried until it lands: a holder left on the lease would be renewed by another worker's live holder.
    """
    try:
        await _release_in_db((None, owner), holder)
    except (Exception, asyncio.CancelledError) as exc:  # a cancelled close is unfinished too: queue it, then re-raise
        _log_release_fault(exc, holder, owner)
        _pending_unscoped.setdefault(owner, set()).add(holder)
        retry = _unscoped_retries.get(owner)
        if retry is None or retry.done():
            _unscoped_retries[owner] = asyncio.create_task(_retry_unscoped(owner))
        if isinstance(exc, asyncio.CancelledError):
            raise


async def _retry_unscoped(owner: str) -> None:
    """Retry the failed unscoped releases of *owner* on the heartbeat interval until none is left."""
    while _pending_unscoped.get(owner):
        await asyncio.sleep(min(RELEASE_RETRY_INTERVAL_S, HEARTBEAT_INTERVAL_S))
        for holder in list(_pending_unscoped.get(owner, ())):
            try:
                await _retry_unscoped_one(owner, holder)
            except Exception:
                logger.exception("Could not release %s of the workspace %s; the next retry follows", holder, owner)
        if not _pending_unscoped.get(owner):
            _pending_unscoped.pop(owner, None)
    if _unscoped_retries.get(owner) is asyncio.current_task():  # done: drop it, never a replacement
        _unscoped_retries.pop(owner, None)


async def _retry_unscoped_one(owner: str, holder: str) -> None:
    """One unscoped retry under the owner's lock: a holder taken again on this worker is active, never released."""
    async with _owner_lock(owner):
        if not any(key[1] == owner and holder in users for key, users in _holders.items()):
            await _release_in_db((None, owner), holder)
        _pending_unscoped.get(owner, set()).discard(holder)


async def _release_hold(key: WorkspaceKey, holder: str) -> None:
    """Let go of *holder*'s hold on one workspace (the caller holds the owner's lock); its beat ends with its last."""
    users = _holders.get(key, set())
    users.discard(holder)
    _generations.pop((key, holder), None)
    fence.forget_holder_commands(holder)
    if not users:
        _holders.pop(key, None)
        _renewal_refused.discard(key)
        beat = _heartbeats.pop(key, None)
        if beat:
            beat.cancel()
    await _release_or_retain(key, holder)


async def _release_in_db(key: WorkspaceKey, holder: str) -> None:
    company, owner = key
    async with get_async_session_factory()() as db:
        await release_holder(db, owner, holder, SESSION_RELEASE_REASON, company_id=company)
        await db.commit()


async def _release_or_retain(key: WorkspaceKey, holder: str) -> None:
    """Release *holder* in the database; on a fault keep it pending and retry, never leave it on the lease."""
    try:
        await _release_in_db(key, holder)
    except (Exception, asyncio.CancelledError) as exc:  # cancelled mid-release: keep it pending, re-raise
        _log_release_fault(exc, holder, key[1])
        _pending_release.setdefault(key, set()).add(holder)
        retry = _retries.get(key)
        if retry is None or retry.done():
            _retries[key] = asyncio.create_task(_retry_pending(key))
        if isinstance(exc, asyncio.CancelledError):
            raise


async def _retry_pending(key: WorkspaceKey) -> None:
    """Retry the failed database releases of *key* on the heartbeat interval until none is left."""
    while _pending_release.get(key):
        await asyncio.sleep(min(RELEASE_RETRY_INTERVAL_S, HEARTBEAT_INTERVAL_S))
        for holder in list(_pending_release.get(key, ())):
            await _retry_one(key, holder)
        if not _pending_release.get(key):
            _pending_release.pop(key, None)
    if _retries.get(key) is asyncio.current_task():  # done: drop it, never a replacement
        _retries.pop(key, None)


async def _retry_one(key: WorkspaceKey, holder: str) -> None:
    """One retry of a failed release, ordered against a take of the same holder by the workspace's lock."""
    async with _owner_lock(key[1]):
        if holder in _holders.get(key, ()):  # taken again meanwhile: it is active, not pending
            _pending_release.get(key, set()).discard(holder)
            return
        try:
            await _release_in_db(key, holder)
            _pending_release.get(key, set()).discard(holder)
        except Exception:
            logger.exception("Could not release %s of the workspace %s; the next retry follows", holder, key[1])


async def cancel_background_tasks() -> None:
    """Shutdown: stop every heartbeat and release retry of this worker; their leases then expire or are released."""
    tasks = [*_heartbeats.values(), *_retries.values(), *_unscoped_retries.values()]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    _heartbeats.clear()
    _generations.clear()
    _retries.clear()
    _unscoped_retries.clear()
    _pending_unscoped.clear()
    _renewal_refused.clear()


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
        metadata[REFUSAL_KEY] = refusal_text_keeping_public_reason(exc, "command not run")
        logger.warning("Agent command workspace refused: %s", exc)
        return None
    return metadata[WORKSPACE_KEY]
