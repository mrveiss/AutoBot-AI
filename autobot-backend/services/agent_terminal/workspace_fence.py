# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a worker does once a holder of a session workspace is fenced or released (#23221).

The fencing token (``llc.services.workspace_lease``) refuses a stale holder at the next confirm-and-renew, i.e. at
the start of a command. A command already running when its worker stalled keeps writing: its writes are kernel
writes and no token check can see them. The heartbeat's renewal is where this worker learns the holder is gone, so it
stops what that holder is running here: its PTY shells are closed, and the in-flight subprocess runs it registered
are cancelled (``execute_shell_command_streaming`` then kills the whole process group, ``finished`` flag permitting).
"""

import asyncio
import contextlib
import signal
from typing import Any, Iterator, Optional

from autobot_shared.logging_manager import get_logger
from services.simple_pty import simple_pty_manager

logger = get_logger(__name__)

#: What a client is told when its command was refused because its grant of the workspace is no longer the current one.
#: Fixed text: never the exception's (#17601).
FENCED_REFUSAL = "the session workspace was reassigned; retry to rejoin it"

#: What a client is told when the chat is not the caller's own. Fixed text (#17601).
CHAT_NOT_YOURS = "the chat could not be verified as yours"

#: Fixed reasons a workspace was not given, with no interpolation and no deployment detail: a client or an agent may be
#: told each verbatim (#17601). A refusal built from an f-string or a value from below is not here, and maps to the
#: generic text.
NOT_BOUND_TO_CHAT = "the session is not bound to a chat, so it has no company workspace"
COMPANY_CANNOT_BE_READ = "the chat's company cannot be read"
COMPANY_COULD_NOT_BE_READ = "the chat's company could not be read"
CHAT_HAS_NO_COMPANY = "the chat belongs to no company, so it has no workspace"
NO_AUTHENTICATED_ORG = "the session has no authenticated user and organization, so no workspace"
CLIENT_REFUSALS = frozenset(
    {
        FENCED_REFUSAL,
        CHAT_NOT_YOURS,
        NOT_BOUND_TO_CHAT,
        COMPANY_CANNOT_BE_READ,
        COMPANY_COULD_NOT_BE_READ,
        CHAT_HAS_NO_COMPANY,
        NO_AUTHENTICATED_ORG,
    }
)

#: holder -> the ``(manager, pty session id, pty instance)`` shells started for it on THIS worker. The id is reused by
#: the agent sessions of one conversation, so the instance says whose shell it was.
_shells: dict[str, set[tuple[Any, str, Any]]] = {}
#: holder -> the tasks on THIS worker currently running a subprocess command for it.
_runs: dict[str, set["asyncio.Task[Any]"]] = {}


def bind_shell(holder: str, pty_session_id: str, manager: Optional[Any] = None, pty: Optional[Any] = None) -> None:
    """Record that *holder* runs commands in the shell *pty* (default: the one now at *pty_session_id*)."""
    manager = manager or simple_pty_manager
    _shells.setdefault(holder, set()).add((manager, pty_session_id, pty or manager.get_session(pty_session_id)))


def _current_task() -> Optional["asyncio.Task[Any]"]:
    """The running task, or None when called with no event loop (a synchronous caller has no task to exempt)."""
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


@contextlib.contextmanager
def tracked_run(holder: str) -> Iterator[None]:
    """Register the current task as running a subprocess command for *holder*, for the length of the block."""
    task = _current_task()
    if task is None:
        yield
        return
    _runs.setdefault(holder, set()).add(task)
    try:
        yield
    finally:
        tasks = _runs.get(holder)
        if tasks is not None:
            tasks.discard(task)
            if not tasks:
                _runs.pop(holder, None)


def _signal_group(pty: Any, pty_session_id: str) -> None:
    """SIGKILL *pty*'s process group and session; recorded at spawn: reached after the leader exits."""
    if not pty.send_signal(signal.SIGKILL, whole_session=True) and pty.is_alive():
        logger.warning("Could not signal the process group of shell %s; closing it anyway", pty_session_id)


def _kill_shell(manager: Any, pty_session_id: str, bound: Any = None) -> None:
    """SIGKILL the shell's whole process group and session, then close the session.

    A PTY shell is spawned with ``preexec_fn=os.setsid`` (``services.simple_pty``), so it leads its own session and
    group, and ``SimplePTY.send_signal`` signals that group and every process of the session (jobs of ``set -m``
    lead groups of their own): the commands it started die with it, even after the leader exited.
    ``close_session`` alone only terminates the leader, and a child would keep writing.
    """
    pty = manager.get_session(pty_session_id)
    if bound is not None and pty is not bound:
        # None: the manager already cleaned a shell it no longer lists; another instance: the id is not ours to close.
        if pty is None:  # ours, but unlisted: nothing else will stop what it left running
            _signal_group(bound, pty_session_id)
            bound.cleanup()  # releases its fd and threads, which the manager's close would have
        return
    if pty is not None:
        _signal_group(pty, pty_session_id)
    manager.close_session(pty_session_id)


def shared_across_grants(pty: Any, holder: str, generations: dict) -> bool:
    """Whether *pty* also serves a holder of a different grant than *holder*'s (``generations``: (key, holder) -> n).

    Such a shell is never reused: the fence of the other grant would stop the commands of this one.
    """

    def _grant(who: str) -> Optional[int]:
        return next((n for (_, name), n in generations.items() if name == who), None)

    others = (name for name, shells in _shells.items() if name != holder and any(p is pty for _, _, p in shells))
    return any(_grant(name) not in (None, _grant(holder)) for name in others)


def stop_holder_commands(holder: str) -> int:
    """Close every shell and cancel every subprocess run of *holder* on this worker; returns how many were stopped.

    Call it from the thread running the tasks' loop: ``task.cancel()`` is not thread-safe from any other thread.
    """
    stopped = 0
    for manager, pty_session_id, pty in _shells.pop(holder, set()):
        _kill_shell(manager, pty_session_id, pty)
        stopped += 1
    current = _current_task()  # None with no loop: every run is cancelled
    for task in _runs.pop(holder, set()):
        if task is not current and not task.done():
            task.cancel()
            stopped += 1
    if stopped:
        logger.warning("Stopped %d command(s) of %s: its hold on the session workspace ended", stopped, holder)
    return stopped


def forget_holder_commands(holder: str) -> None:
    """*holder* closed cleanly: drop its shell records without stopping anything."""
    _shells.pop(holder, None)
