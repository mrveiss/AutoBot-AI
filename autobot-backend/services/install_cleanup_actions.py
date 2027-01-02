# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Remove old ``.env.*~`` copies, only after a human approves it (#20567, #17038).

One copy is left beside the backend's ``.env`` for every old render. The newest (by mtime) stays, the
rest go. (The stale ``autobot-infrastructure`` directory is a separate follow-up, #20578.)

Only THIS node's files are handled: the install root is this process's own (``config.path.base_dir``),
and no other fleet node is reached. Paths are computed here, at execution, from that root; the request
and the approval's context carry only the action name, never a path. The plan is computed again when the
approval is executed. A symlink, or a path resolving outside the install root, is refused and nothing is
removed. A file's contents are never opened, read or logged: the audit entry names counts and paths.
Blocking file I/O runs in a worker thread, off the event loop.
"""

from __future__ import annotations

import asyncio
import os
import platform
import stat as stat_module
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from autobot_shared.ssot_config import config
from services.approval_execution import add_system_comment, register_post_approval_action
from services.approval_four_eyes import is_self_approval  # the one four-eyes rule (#19997, #20030)
from services.audit.outcome import FAILED, SUCCESS, record_control_attempt, record_control_outcome
from services.audit.taxonomy import AuditAction
from services.audit_logger import AuditResult, audit_log

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval
    from services.audit.taxonomy import AuditEvent

ENV_COPIES_ACTION = "env_backup_copies_cleanup"
#: The production module that PROPOSES these actions (#17315).
PROPOSED_BY = "api.admin_cleanup_proposals"

#: Beside the backend's own ``.env``: Ansible renders it into ``<install root>/autobot-backend``.
BACKEND_DIR_NAME = "autobot-backend"
ENV_COPY_GLOB = ".env.*~"


@dataclass(frozen=True)
class CleanupPlan:
    """What an action would do right now. ``refused`` set means nothing may be removed."""

    targets: tuple[Path, ...] = ()
    kept: Path | None = None
    refused: str | None = None
    #: (st_dev, st_ino) of the backend directory when planned; removal refuses a directory that is not that one.
    backend_id: tuple[int, int] | None = None

    @property
    def count(self) -> int:
        return 0 if self.refused else len(self.targets)


def _backend_dir(root: Path) -> Path:
    """Where the backend's ``.env`` lives. On a deployed host AUTOBOT_BASE_DIR already is that directory."""
    return root if root.name == BACKEND_DIR_NAME else root / BACKEND_DIR_NAME


def install_root() -> Path:
    """This node's install root, from the SSOT path config (never a literal)."""
    return Path(config.path.base_dir)


def node_identity() -> str:
    """Which installation this is. A proposal carries it, and only the same node may execute the approval."""
    return platform.node()


def _inside(path: Path, root: Path) -> bool:
    """Whether *path* resolves under *root* (both resolved, symlinks followed)."""
    try:
        path.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    return True


def _is_checkout(root: Path) -> bool:
    """A git checkout holds `.git` at its top; AUTOBOT_BASE_DIR may name the ``autobot-backend`` directory inside it."""
    if os.path.lexists(root / ".git"):
        return True
    return root.name == BACKEND_DIR_NAME and os.path.lexists(root.parent / ".git")


def _still_present(paths: list[Path]) -> list[tuple[float, Path]]:
    """(mtime, path) for each path; one that vanished since the glob is already gone, so it is not planned."""
    present = []
    for path in paths:
        try:
            present.append((path.stat().st_mtime, path))
        except FileNotFoundError:
            continue
    return present


def plan_env_copies(root: Path | None = None) -> CleanupPlan:
    """Which ``.env.*~`` copies to remove: all but the newest. Reads names and mtimes only."""
    root = root or install_root()
    if _is_checkout(root):
        return CleanupPlan(refused="the install root is a checkout, so these are not deployed files")
    backend = _backend_dir(root)
    if backend.is_symlink() or not _inside(backend, root):
        return CleanupPlan(refused="the backend directory is a symlink or outside the install root")
    if not backend.is_dir():
        return CleanupPlan()
    stat = backend.stat()
    found = sorted(backend.glob(ENV_COPY_GLOB), key=lambda p: p.name)
    for path in found:
        if path.is_symlink() or not path.is_file() or not _inside(path, backend):
            return CleanupPlan(refused=f"{path.name} is a symlink, not a regular file, or outside the install root")
    ranked = sorted(_still_present(found), key=lambda p: (p[0], p[1].name))
    ranked = [p for _mtime, p in ranked]
    if len(ranked) < 2:
        return CleanupPlan(kept=ranked[0] if ranked else None, backend_id=(stat.st_dev, stat.st_ino))
    return CleanupPlan(targets=tuple(ranked[:-1]), kept=ranked[-1], backend_id=(stat.st_dev, stat.st_ino))


def _open_pinned_backend(backend: Path, expected: tuple[int, int] | None) -> int:
    """An fd on the backend directory itself: a symlink is refused (``O_NOFOLLOW``) and it must be the planned one."""
    fd = os.open(backend, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    stat = os.fstat(fd)
    if expected is None or (stat.st_dev, stat.st_ino) != expected:
        os.close(fd)
        raise ValueError("the backend directory changed after it was planned; nothing removed")
    return fd


def _unlink_pinned(name: str, fd: int) -> bool:
    """Unlink *name* under *fd*; False when it is already gone (it vanished between plan and act)."""
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if not stat_module.S_ISREG(info.st_mode):
            raise ValueError(f"{name} changed to a symlink or left the install root; nothing further removed")
        os.unlink(name, dir_fd=fd)
    except FileNotFoundError:
        return False
    return True


def _remove_env_copies(plan: CleanupPlan, root: Path) -> tuple[int, list[str]]:
    """Unlink each target relative to the pinned directory fd, so a swapped path cannot redirect the removal.

    Returns (removed count, names that were already gone).
    """
    fd = _open_pinned_backend(_backend_dir(root), plan.backend_id)
    removed, gone = 0, []
    try:
        for path in plan.targets:
            if _unlink_pinned(path.name, fd):
                removed += 1
            else:
                gone.append(path.name)
    finally:
        os.close(fd)
    return removed, gone


async def _audit(
    approval: "Approval",
    action: AuditAction,
    result: AuditResult,
    **details: object,
) -> bool:
    """A row with no attempt before it (a refusal, a nothing-to-do run).

    The pair goes through ``record_control_attempt``.

    Whether the entry was written. Durable, as an entry about a removal must not be lost (#17038).
    """
    return await audit_log(
        action.value,
        result=result,
        user_id=approval.decided_by_user,
        resource=action.value,
        durable=True,
        details={"approval_id": str(approval.id), **details},
    )


_AUDIT = AuditAction.CLEANUP_ENV_COPIES


async def _stop_without_removal(approval: "Approval", session: "AsyncSession", reason: str, own: bool) -> None:
    """A refused run removes nothing: record why, then raise so the approval shows the failure."""
    await _audit(approval, _AUDIT, "denied", reason=reason, self_approval=own)
    await add_system_comment(approval, session, f"Nothing removed: {reason}.")
    raise ValueError(reason)


async def _record_intent(approval: "Approval", session: "AsyncSession", names: list[str], own: bool) -> "AuditEvent":
    """The paper trail comes first, through the shared helper: no committed entry means nothing is removed (#17038)."""
    attempt = await record_control_attempt(
        _AUDIT.value,
        user_id=approval.decided_by_user,
        resource=_AUDIT.value,
        details={"approval_id": str(approval.id), "phase": "intent", "paths": names, "self_approval": own},
    )
    if attempt is not None:
        return attempt
    await add_system_comment(approval, session, "Nothing removed: the audit entry could not be written.")
    raise ValueError("the audit entry could not be written, so nothing was removed")


async def _remove_audited(attempt: "AuditEvent", plan: CleanupPlan, root: Path) -> tuple[int, list[str]]:
    try:
        return await asyncio.to_thread(_remove_env_copies, plan, root)
    except (OSError, ValueError) as exc:
        error = type(exc).__name__
        await record_control_outcome(attempt, FAILED, error, {"phase": "failure", "error": error})
        raise


async def _finish_removal(
    attempt: "AuditEvent", approval: "Approval", session: "AsyncSession", removed: int, gone: list[str]
) -> None:
    """Write the completion audit entry and the approval note; fail loudly if the audit could not be written."""
    written = await record_control_outcome(
        attempt, SUCCESS, details={"phase": "completion", "removed": removed, "already_gone": gone}
    )
    names = attempt.metadata["details"]["paths"]
    suffix = " (self-approved by the only admin)." if attempt.metadata["details"]["self_approval"] else "."
    already = f" {len(gone)} were already gone: {', '.join(gone)}." if gone else ""
    await add_system_comment(
        approval, session, f"Removed {removed} .env.*~ copies: {', '.join(names)}{suffix}{already}"
    )
    if not written:
        await add_system_comment(
            approval, session, "The removal happened but its completion audit entry could not be written."
        )
        raise ValueError("the completion audit entry could not be written, though the copies were removed")


def other_installation(approval: "Approval") -> bool:
    """Whether the request was raised for an installation other than this one."""
    return (approval.context or {}).get("node") != node_identity()


async def _review_env_copies(approval: "Approval", session: "AsyncSession") -> bool:
    """The four-eyes check, run before the decision commits (so a refusal leaves it pending) and again at execution."""
    return await is_self_approval(approval, session, what="the .env.*~ cleanup")


async def execute_env_copies_cleanup(approval: "Approval", session: "AsyncSession") -> None:
    """Remove all but the newest ``.env.*~`` copy once a human approved it: four eyes, re-plan, audit first."""
    own = await _review_env_copies(approval, session)
    if other_installation(approval):
        await _stop_without_removal(approval, session, "the approval was raised for another installation", own)
    root = install_root()
    plan = await asyncio.to_thread(plan_env_copies, root)
    if plan.refused:
        await _stop_without_removal(approval, session, plan.refused, own)
    if not plan.targets:
        await _audit(approval, _AUDIT, "success", removed=0, self_approval=own)
        await add_system_comment(approval, session, "Nothing to remove: no .env.*~ copies found.")
        return
    names = [str(p.relative_to(root)) for p in plan.targets]
    attempt = await _record_intent(approval, session, names, own)
    removed, gone = await _remove_audited(attempt, plan, root)
    await _finish_removal(attempt, approval, session, removed, gone)


def register_install_cleanup_actions() -> None:
    """Idempotent. Admin-only: the copies hold stored credentials (#20046). The four-eyes rule applies too."""
    register_post_approval_action(
        ENV_COPIES_ACTION,
        execute_env_copies_cleanup,
        proposed_by=PROPOSED_BY,
        server_only=True,
        admin_only=True,
        review=_review_env_copies,
    )


__all__ = [
    "ENV_COPIES_ACTION",
    "PROPOSED_BY",
    "CleanupPlan",
    "execute_env_copies_cleanup",
    "install_root",
    "node_identity",
    "plan_env_copies",
    "register_install_cleanup_actions",
]
