# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The directory a command from a chat runs in: the chat's own leased workspace (#23105).

A chat bound to a Company OS company runs its commands in a directory under the one configured workspaces root
(``AUTOBOT_WORKSPACES_DIR``): ``<root>/<company>/<session>``. The session takes its OWN lease on that directory
through ``llc.services.workspace_lease.acquire_lease`` (#16818), renews it as it is used, and releases it when the
session closes. A chat with no company, no configured root, a root or directory that overlaps the installation root,
or a lease it cannot take has nowhere to run: the command is refused with a stated reason, never started in the
installation root.
"""

from pathlib import Path
from typing import Any, Optional

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from constants.path_constants import PATH
from llc.services.workspace_lease import (
    SESSION_RELEASE_REASON,
    WorkspaceCapacityExhausted,
    WorkspaceLeaseHeld,
    acquire_session_workspace,
    release_for_owner,
)
from security.named_company import parse_uuid
from security.session_owner_errors import SessionOwnerUnreadable
from user_management.database import get_async_session_factory

from .models import REFUSAL_KEY, WORKSPACE_KEY

logger = get_logger(__name__)


class WorkspaceUnavailable(Exception):
    """The chat has no workspace to run commands in; ``str(exc)`` is the stated reason."""


def workspace_owner(conversation_id: str) -> str:
    """The lease owner of a chat's workspace: one per chat, shared by its agent terminal, overseer and terminal."""
    return f"chat:{conversation_id}"


def _outside_install_root(resolved: Path) -> Path:
    """*resolved*, if it is neither inside the installation root nor containing it."""
    install_root = Path(str(PATH.PROJECT_ROOT)).resolve()
    if resolved.is_relative_to(install_root) or install_root.is_relative_to(resolved):
        raise WorkspaceUnavailable("the workspaces root overlaps the installation root")
    return resolved


def _workspaces_root() -> Path:
    """The configured workspaces root, resolved; refused when unset or overlapping the installation root."""
    if not config.path.workspaces_dir:
        raise WorkspaceUnavailable("no workspaces root is configured")
    return _outside_install_root(config.path.resolve(config.path.workspaces_dir).resolve())


def _session_directory(leased_path: str, root: Path) -> str:
    """The leased directory, created on first use, and proven to lie under *root* once symlinks are resolved."""
    directory = Path(leased_path)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    resolved = _outside_install_root(directory.resolve())
    if not resolved.is_relative_to(root):
        raise WorkspaceUnavailable("the session workspace is outside the workspaces root")
    return str(resolved)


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


async def conversation_workspace(chat_history_manager: Any, conversation_id: Optional[str]) -> str:
    """The chat's leased workspace directory (taken or renewed now), or ``WorkspaceUnavailable`` with the reason."""
    company = await _chat_company(chat_history_manager, conversation_id)
    root = _workspaces_root()
    try:
        async with get_async_session_factory()() as db:
            lease = await acquire_session_workspace(
                db, company_id=company, owner=workspace_owner(conversation_id), root=root
            )
            await db.commit()
    except WorkspaceLeaseHeld:
        raise WorkspaceUnavailable("the session workspace is leased to another holder") from None
    except WorkspaceCapacityExhausted:
        raise WorkspaceUnavailable("every workspace slot is held by a live lease") from None
    return _session_directory(lease.path, root)


def shell_in_workspace(manager: Any, pty_session_id: str, workspace_dir: str) -> Any:
    """The session's shell if it is alive and was started in *workspace_dir*, else a new one there (None if it fails).

    A shell started anywhere else (the installation root, before #23105; another company's workspace) is closed, never
    reused: the directory a command runs in is the one it was resolved to now.
    """
    pty = manager.get_session(pty_session_id)
    if pty and pty.is_alive() and pty.start_cwd == workspace_dir:
        return pty
    if pty:
        logger.warning("PTY session %s is dead or outside its workspace; recreating", pty_session_id)
        manager.close_session(pty_session_id)
    return manager.create_session(pty_session_id, initial_cwd=workspace_dir, pipefail=True) or None


async def shell_for_chat(manager: Any, chat_history_manager: Any, conversation_id: str, pty_session_id: str) -> Any:
    """The chat's shell in its leased workspace (lease taken or renewed now); ``WorkspaceUnavailable`` if none."""
    workspace_dir = await conversation_workspace(chat_history_manager, conversation_id)
    pty = shell_in_workspace(manager, pty_session_id, workspace_dir)
    if pty is None:
        raise WorkspaceUnavailable("the shell could not be started in the session workspace")
    return pty


async def release_conversation_workspace(conversation_id: Optional[str]) -> None:
    """Hand the chat's workspace lease back when its session closes; the directory is left for disposal (#16818)."""
    if not conversation_id:
        return
    async with get_async_session_factory()() as db:
        await release_for_owner(db, workspace_owner(conversation_id), SESSION_RELEASE_REASON)
        await db.commit()


async def stamp_workspace(chat_history_manager: Any, conversation_id: Optional[str], metadata: dict) -> Optional[str]:
    """Resolve the workspace into *metadata* (server-set: any caller-supplied value is overwritten); None if refused."""
    metadata.pop(WORKSPACE_KEY, None)
    metadata.pop(REFUSAL_KEY, None)
    try:
        metadata[WORKSPACE_KEY] = await conversation_workspace(chat_history_manager, conversation_id)
    except WorkspaceUnavailable as exc:
        metadata[REFUSAL_KEY] = f"command not run: {exc}"
        logger.warning("Agent command workspace refused: %s", exc)
        return None
    return metadata[WORKSPACE_KEY]
