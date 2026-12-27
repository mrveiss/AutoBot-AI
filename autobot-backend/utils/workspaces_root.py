# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the configured workspaces folder is, and whether it may be used (#23105, #22474).

Shared by the session workspaces (``services/agent_terminal``, ``llc/services/workspace_lease``) and the
filesystem bridge. It imports nothing heavy, so an isolated bridge worker can use it.
"""

from __future__ import annotations

from contextvars import ContextVar
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5

from constants.path_constants import PATH


def resolved_workspaces_root(paths: Any) -> Path | None:
    """``paths.workspaces_dir`` of the SSOT path settings *paths*, links followed; None when unset."""
    if not paths.workspaces_dir:
        return None
    return paths.resolve(paths.workspaces_dir).resolve()


def overlaps_install_root(resolved: Path) -> bool:
    """Whether *resolved* is inside the installation root or contains it."""
    install_root = Path(str(PATH.PROJECT_ROOT)).resolve()
    return resolved.is_relative_to(install_root) or install_root.is_relative_to(resolved)


def workspace_owner(conversation_id: str) -> str:
    """The lease owner of a chat's workspace: one per chat, shared by its agent terminal, overseer and terminal."""
    return f"chat:{conversation_id}"


def session_workspace_path(root: Path, company_id: UUID, owner: str) -> str:
    """The directory a session's workspace lease is on: ``<root>/<company>/<id derived from the owner>``.

    Session-scoped, not company-scoped: a lease is one holder per path, so two concurrent chats of one company
    sharing a directory would collide on it, and one chat's close would release the other's workspace. The name is
    derived from the owner, so it is stable across the session and never carries caller-chosen characters.
    """
    return str(root / str(company_id) / str(uuid5(company_id, owner)))


#: ``(company id, chat id)`` of the running tool call, from its run token only; set by the filesystem router's
#: dependency, and in an isolated worker from what the main process verified. Never from a body or an argument.
CHAT_WORKSPACE: ContextVar[tuple[str, str] | None] = ContextVar("chat_workspace", default=None)


def bind_workspace_claim(principal: dict | None) -> None:
    """Bind the workspace claim of a verified run-token *principal*; None, or one without a claim, clears it."""
    company, chat = (principal or {}).get("workspace_company"), (principal or {}).get("chat_session_id")
    CHAT_WORKSPACE.set((str(company), str(chat)) if company and chat else None)
