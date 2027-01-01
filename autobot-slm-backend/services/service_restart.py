# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SLM Service Restart

The restart execution steps, plus the session-owning seam for the part of a
restart that outlives the HTTP request which started it (#15611).

``api/services.py``'s ``restart_all_node_services`` defers the SLM services to a
FastAPI background task so the response is sent before the backend restarts
itself (#816). Background tasks run *after* the response, which is after
``Depends(get_db)`` teardown has committed and closed the request session
(``services/database.py``). A job therefore cannot borrow that session, and it
cannot borrow a row loaded through it either: the boundary carries plain
identifiers only, and ``restart_slm_services`` opens and owns its own session
here — the idiom ``_run_backup`` (``api/stateful.py``), ``run_restore`` (``services/restore_record.py``) and
``_run_deployment`` (``services/deployment.py``) already follow.

The failure this replaces was silent rather than loud. ``expire_on_commit=False``
leaves the already-loaded columns readable on the detached rows, so the Ansible
restart really ran and the WebSocket notification really fired, while every
``svc.status`` / ``active_state`` / ``sub_state`` / ``last_checked`` write landed
on a row no live session was tracking. There was no ``commit()`` anywhere in the
deferred path — the route's own commit fires before the task starts — so those
writes were simply dropped. The job commits each service's status as it is
written, rather than depending on a commit that has already happened.

Extracted from ``api/services.py`` rather than added to it: that module sits at
the line count the Python file-size ratchet grandfathered it at (#14236), and
the restart steps have to live somewhere a background job can import without
importing the router.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shlex
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterator, Sequence, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.env_utils import env_float_clamped, env_int_clamped
from autobot_shared.restart_flush import RESPONSE_FLUSH_DELAY_SECONDS
from autobot_shared.ssot_config import config
from autobot_shared.ssot_ssh import effective_ssh_port, effective_ssh_user
from autobot_shared.subprocess_reap import communicate_or_kill
from models.database import Node, Service, SystemdState
from services.docker_proxy_client import is_compose_node, run_compose_service_action
from services.journal_fetch import build_journal_command, fetch_service_journal
from services.ssh_utils import ssh_destination
from services.unit_names import validate_unit_name

logger = logging.getLogger(__name__)

# Seconds the deferred SLM restart waits for the HTTP response to flush (#816); one shared definition (#22946).
_RESPONSE_FLUSH_DELAY_SECONDS = RESPONSE_FLUSH_DELAY_SECONDS

# Seconds to wait for one `systemctl restart` over SSH before giving up on it.
# Same reasoning as the flush delay: a literal here is a deployment assumption
# in disguise, since a slow node restarting a heavy unit legitimately exceeds a
# value that is generous on a fast one.
_RESTART_SSH_TIMEOUT_SECONDS = env_float_clamped("AUTOBOT_SLM_RESTART_SSH_TIMEOUT_SECONDS", 30.0, 1.0, 600.0)

# Journal lines and characters (per section) a failed fleet action brings back from the node (#18714).
# The retired `manage-service.yml` rescue block returned the same two pieces; both bounds are
# env-backed because the useful size depends on how chatty the fleet's units are.
_FAILURE_DIAG_JOURNAL_LINES = env_int_clamped("AUTOBOT_SLM_FAILURE_DIAG_JOURNAL_LINES", 30, 1, 500)
_FAILURE_DIAG_MAX_CHARS = env_int_clamped("AUTOBOT_SLM_FAILURE_DIAG_MAX_CHARS", 4000, 200, 65536)


def build_service_ssh_base_cmd(node: Node) -> list:
    """The ssh argv for *node*, up to but not including the remote command. Ref: #1088.

    Raises ``InvalidSshDestination`` for a user or host that ssh would read as an option (#18366).
    """
    ssh_user = effective_ssh_user(node.ssh_user)
    ssh_port = effective_ssh_port(node.ssh_port)
    ssh_key = config.path.ssh_key_path  # canonical inter-node key (#12429)
    return [
        "/usr/bin/ssh",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "BatchMode=yes",
        "-i",
        ssh_key,
        "-p",
        str(ssh_port),
        "--",
        ssh_destination(ssh_user, node.ip_address),
    ]


def build_service_ssh_cmd(node: Node, remote_cmd: str) -> list:
    """Build SSH command list for service action. Ref: #1088."""
    return [*build_service_ssh_base_cmd(node), remote_cmd]


@dataclass(frozen=True)
class SystemctlResult:
    """What one remote `systemctl` call produced; the caller decides how to report it.

    `stderr` is None when the call merged it into `stdout` (`merge_stderr=True`).
    """

    returncode: int | None
    stdout: bytes
    stderr: bytes | None


# systemctl verbs the executor will put on a remote command line (#18359).
ALLOWED_SYSTEMCTL_ACTIONS = frozenset({"start", "stop", "restart", "status", "reload"})
#: The actions that clear a start-limit park first (#20767).
_RESETS_START_LIMIT = frozenset({"start", "restart"})


def systemctl_remote_command(
    action: str,
    units: Sequence[str],
    *,
    use_noninteractive_sudo: bool = True,
    tolerate_failure: bool = False,
    user_scope: bool = False,
    no_pager: bool = False,
) -> str:
    """The ONE remote shell line for ``systemctl <action> -- <units>``: validated, units quoted (#18359).

    ``user_scope`` builds ``systemctl --user`` (no sudo) for the per-user manager.
    """
    if action not in ALLOWED_SYSTEMCTL_ACTIONS:
        raise ValueError(f"systemctl action not allowed: {action!r}")
    if not units:
        raise ValueError("systemctl needs at least one unit")
    quoted = " ".join(shlex.quote(validate_unit_name(unit)) for unit in units)
    tail = " || true" if tolerate_failure else ""
    flags = " --no-pager" if no_pager else ""
    # #20767: a unit parked by its start limit (#4090, #20764) refuses start and restart until the
    # window passes. Every start or restart clears that first, as the SLM watchdog does; resetting a
    # unit that isn't failed is a no-op, and the line's exit status stays the action's own.
    # `systemctl` stays literal on every line, so the #18359 quoting and #18186 executor guards read each one.
    resets = action in _RESETS_START_LIMIT
    if user_scope:
        reset = f"systemctl --user reset-failed -- {quoted} 2>/dev/null; " if resets else ""
        return f"{reset}systemctl --user {action}{flags} -- {quoted}{tail}"
    sudo = "sudo -n" if use_noninteractive_sudo else "sudo"
    reset = f"{sudo} systemctl reset-failed -- {quoted} 2>/dev/null; " if resets else ""
    return f"{reset}{sudo} systemctl {action}{flags} -- {quoted}{tail}"


class ServiceActionRefused(RuntimeError):
    """The action may not run now. ``operator_message`` is the reason, written for the person who asked for it."""

    @property
    def operator_message(self) -> str:
        return str(self)


#: What has to agree to a service action, given (host or None, action, units): the context manager it returns raises
#: ``ServiceActionRefused`` on entry, or lasts as long as the action. A layer above registers here what this one
#: cannot know, such as a copy that is still writing the files a service runs from (#23746).
ActionGuard = Callable[[str | None, str, Sequence[str]], contextlib.AbstractContextManager]
_ACTION_GUARDS: list[ActionGuard] = []

#: Set while an action that consists of several calls is agreed to as a whole.
_ACTION_AGREED: ContextVar[bool] = ContextVar("service_action_agreed", default=False)


def guard_service_actions_with(guard: ActionGuard) -> None:
    """Ask *guard* about every service action from now on."""
    _ACTION_GUARDS.append(guard)


@contextlib.contextmanager
def agreed_action(host: str | None, action: str, units: Sequence[str]) -> Iterator[None]:
    """Do *action* on *units* inside this block; ``ServiceActionRefused`` if it may not run now (*host* None: unknown).

    The calls inside the block belong to the same action and are not asked about again.
    """
    if _ACTION_AGREED.get():
        yield
        return
    with contextlib.ExitStack() as guards:
        for guard in _ACTION_GUARDS:
            guards.enter_context(guard(host, action, units))
        token = _ACTION_AGREED.set(True)
        try:
            yield
        finally:
            _ACTION_AGREED.reset(token)


async def run_systemctl_over_ssh(
    ssh_base_cmd: list,
    action: str,
    units: Sequence[str],
    *,
    use_noninteractive_sudo: bool,
    timeout: float,
    merge_stderr: bool = False,
    tolerate_failure: bool = False,
    no_pager: bool = False,
) -> SystemctlResult:
    """The ONE place an SSH `sudo [-n] systemctl <action> -- <units>` command is built and run (#18186).

    `units` are joined into a single call (#16025). `ssh_base_cmd` is the caller's ssh argv up
    to the host, so each caller keeps the builder it already used. Nothing is caught here: a
    timeout or spawn error propagates, because each site reports failure its own way
    (the unification of the `-n` flag, the timeout and that contract is #17455's decision).
    `action` is allowlisted and each unit validated and `shlex.quote`d (#18359), so a bad value
    raises ValueError before anything is spawned. `tolerate_failure` appends exactly ` || true`.
    A registered guard can refuse the action with `ServiceActionRefused` (#23746).
    """
    remote_cmd = systemctl_remote_command(
        action,
        units,
        use_noninteractive_sudo=use_noninteractive_sudo,
        tolerate_failure=tolerate_failure,
        no_pager=no_pager,
    )
    ssh_cmd = [*ssh_base_cmd, remote_cmd]
    with agreed_action(ssh_base_cmd[-1].rpartition("@")[2], action, units):
        process = await asyncio.create_subprocess_exec(
            *ssh_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT if merge_stderr else asyncio.subprocess.PIPE,
        )
        stdout, stderr = await communicate_or_kill(process, timeout=timeout)
    return SystemctlResult(process.returncode, stdout, stderr)


async def _diagnostic_status(node: Node, service_name: str) -> str:
    """`systemctl status --no-pager` of the unit, over the same SSH helper the action used."""
    result = await run_systemctl_over_ssh(
        build_service_ssh_base_cmd(node),
        "status",
        [service_name],
        use_noninteractive_sudo=True,
        timeout=_RESTART_SSH_TIMEOUT_SECONDS,
        merge_stderr=True,
        no_pager=True,
    )
    return result.stdout.decode("utf-8", errors="replace")  # non-zero is normal for a failed unit


async def _diagnostic_journal(node: Node, service_name: str) -> str:
    """The last `_FAILURE_DIAG_JOURNAL_LINES` journal lines, through the shared journal fetch."""
    remote = build_journal_command(service_name, _FAILURE_DIAG_JOURNAL_LINES)
    ok, text = await fetch_service_journal(build_service_ssh_cmd(node, remote), service_name)
    return text if ok else f"unavailable: {text}"


async def _diagnostic_section(title: str, fetch, node: Node, service_name: str) -> str:
    """One bounded section; a failing fetch is logged and named in the text, never raised."""
    try:
        body = (await fetch(node, service_name))[-_FAILURE_DIAG_MAX_CHARS:]
    except Exception as exc:
        logger.exception("Failure diagnostics (%s) for %s on %s failed", title, service_name, node.hostname)
        body = f"unavailable: {type(exc).__name__}"
    return f"== {title} ==\n{body.rstrip()}"


async def fetch_failure_diagnostics(node: Node, service_name: str) -> str:
    """`systemctl status` and recent journal of *service_name* on *node*, for a failed action (#18714).

    Replaces the retired `manage-service.yml` rescue block. Never raises: each section that cannot
    be fetched says so in its own text, so the caller's original error is never masked.
    """
    status = await _diagnostic_section("systemctl status", _diagnostic_status, node, service_name)
    journal = await _diagnostic_section("journalctl", _diagnostic_journal, node, service_name)
    return f"{status}\n{journal}"


async def run_ansible_service_action(
    node: Node,
    service_name: str,
    action: str,
) -> Tuple[bool, str]:
    """Run SSH command to control a service via systemctl. Ref: #1088."""
    if is_compose_node(node):  # #20629: a container has no SSH or systemd
        return await run_compose_service_action(node, service_name, action)
    ssh_base_cmd = build_service_ssh_base_cmd(node)  # outside the try, as before: a bad node row raises

    try:
        result = await run_systemctl_over_ssh(
            ssh_base_cmd,
            action,
            [service_name],
            use_noninteractive_sudo=True,
            timeout=_RESTART_SSH_TIMEOUT_SECONDS,
        )

        if result.returncode == 0:
            logger.info("Service %s %s on %s completed", service_name, action, node.hostname)
            return True, f"Service {service_name} {action} completed"
        else:
            error = (result.stderr or b"").decode("utf-8", errors="replace")
            logger.error("Service action failed on %s: %s", node.hostname, error[:500])
            return False, f"Failed to {action} service: {error[:200]}"

    except asyncio.TimeoutError:
        return False, f"Timeout waiting for {action} to complete"
    except ServiceActionRefused as refused:
        logger.warning("Service %s %s on %s: %s", service_name, action, node.hostname, refused)
        return False, refused.operator_message
    except Exception as e:
        logger.exception("Service action error: %s", e)
        return False, "Service action failed"


def _mark_service_running(svc: Service) -> None:
    """Record a successful restart on *svc*.

    The caller owns the session ``svc`` is attached to and is responsible for
    committing: these writes are worthless on a row nothing is tracking (#15611).
    """
    svc.status = SystemdState.RUNNING.value
    svc.active_state = "active"
    svc.sub_state = "running"
    svc.last_checked = datetime.now(timezone.utc)


async def _notify_service_restart(node_id: str, service_name: str, success: bool, message: str) -> None:
    """Push the restart outcome to WebSocket subscribers.

    Imported at call time, as ``services/reconciler.py`` does: ``api.websocket``
    is an api-layer module and importing it here at module scope would make a
    service import a router package.
    """
    from api.websocket import ws_manager

    await ws_manager.send_service_status(
        node_id=node_id,
        service_name=service_name,
        status="running" if success else "unknown",
        action="restart",
        success=success,
        message=message,
    )


async def restart_single_service(
    node: Node,
    svc: Service,
    node_id: str,
    is_slm: bool,
) -> dict:
    """
    Execute restart for a single service and handle status updates.

    Updates the status columns on *svc*, sends a WebSocket notification, and
    logs the result. Returns a result dict with service_name, success, message,
    is_slm_agent. *svc* must be attached to a session the caller owns and
    commits (#15611).

    Helper for restart_all_node_services (Issue #665).
    """
    logger.info(
        "Restarting service %s on %s%s",
        svc.service_name,
        node.hostname,
        " (SLM service - last)" if is_slm else "",
    )

    success, message = await run_ansible_service_action(node, svc.service_name, "restart")

    if success:
        _mark_service_running(svc)
    else:
        logger.error("Failed to restart %s on %s: %s", svc.service_name, node.hostname, message)
    await _notify_service_restart(node_id, svc.service_name, success, message)

    return {
        "service_name": svc.service_name,
        "success": success,
        "message": message,
        "is_slm_agent": is_slm,
    }


async def restart_service_list(node: Node, services: list, node_id: str, is_slm: bool) -> tuple[list, int, int]:
    """Restart a list of services sequentially, return results.

    Helper for restart_all_node_services (#816).
    """
    results = []
    successful = 0
    failed = 0
    for svc in services:
        svc_result = await restart_single_service(node, svc, node_id, is_slm)
        results.append(svc_result)
        if svc_result["success"]:
            successful += 1
        else:
            failed += 1
    return results, successful, failed


async def _load_node(db: AsyncSession, node_id: str) -> Node | None:
    """Load the node through the job's own session."""
    result = await db.execute(select(Node).where(Node.node_id == node_id))
    return result.scalar_one_or_none()


async def _load_services(db: AsyncSession, node_id: str, service_names: list) -> list:
    """Load *service_names* on *node_id* through the job's own session.

    Returned in the order the caller asked for, so the SLM restart sequence the
    route computed survives the trip across the background boundary as names.
    """
    result = await db.execute(
        select(Service).where(Service.node_id == node_id, Service.service_name.in_(service_names))
    )
    by_name = {svc.service_name: svc for svc in result.scalars().all()}
    return [by_name[name] for name in service_names if name in by_name]


async def wait_for_response_flush() -> None:
    """Let the HTTP response flush before a restart that may kill this process (#816, #17455)."""
    await asyncio.sleep(_RESPONSE_FLUSH_DELAY_SECONDS)


async def restart_slm_services(node_id: str, service_names: list) -> None:
    """Restart the deferred SLM services on *node_id*, owning the session used.

    Takes identifiers rather than a ``Node`` and a list of ``Service`` rows
    (#15611): this runs as a FastAPI background task, after the request that
    scheduled it has been torn down. Each service's status is committed as it is
    written, so a failure part-way through keeps the restarts that did happen.

    Args:
        node_id: Node whose SLM services are being restarted
        service_names: Service names, in the order they must be restarted
    """
    await wait_for_response_flush()  # #816

    from services.database import db_service

    async with db_service.session() as db:
        node = await _load_node(db, node_id)
        if node is None:
            logger.error("Deferred SLM restart: node %s is no longer registered", node_id)
            return
        services = await _load_services(db, node_id, service_names)
        if len(services) != len(service_names):
            missing = sorted(set(service_names) - {svc.service_name for svc in services})
            logger.warning("Deferred SLM restart on %s: services no longer known: %s", node_id, missing)
        for svc in services:
            await restart_single_service(node, svc, node_id, is_slm=True)
            # #15611: the route's commit already fired; this path must persist
            # its own writes, per service, so one failure cannot discard them all.
            await db.commit()
