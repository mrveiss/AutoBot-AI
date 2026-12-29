# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Node Remote Execution API

Issue #3406: Adds POST /nodes/{node_id}/execute — a guarded endpoint that
runs a shell command on the target node.

Security model
--------------
- The route runs read-only diagnostics (#23786).  Each program it runs has a
  rule for its subcommands and options in services/node_command_rules.py;
  a program or a word without a rule is rejected with HTTP 400.
- cat, head and tail take absolute paths.  Links are followed on the node and
  the path they lead to is judged before it is read (#23786).
- One command per request: a standalone shell operator (``&&``, ``|``, ``>``)
  is refused, quoted or not, since no shell runs one (#23785).
- An executable given with a path is accepted only from the system program
  directories (#23785).
- No shell reads the command on the SLM host.  Over SSH the node's login shell
  does, so every word is quoted with shlex.join() and reaches the program as
  written: no operator, expansion or glob takes effect (#23785).
- This allowlist approach replaces the prior denylist, which was trivially
  bypassed via semicolons, &&, shell-newline chaining, python3 -c, eval,
  and many other vectors (#3421).
- The node must be ONLINE before a job is accepted.
- The endpoint requires admin.system permission (require_permission dependency).
- All executions are audit-logged including the command and acting user.
- SSH connections use a known_hosts file instead of StrictHostKeyChecking=no.
"""

import asyncio
import logging
import math
import os
import shlex
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.auth.permissions import Permission
from autobot_shared.network_utils import is_local_ip
from autobot_shared.read_only_programs import UNBOUNDED_PATHS
from autobot_shared.secret_file_names import is_secret_file_name
from autobot_shared.shell_syntax import SHELL_OPERATOR_WORD
from autobot_shared.ssot_config import config
from autobot_shared.ssot_ssh import effective_ssh_port, effective_ssh_user
from autobot_shared.status_enums import Severity
from autobot_shared.subprocess_reap import communicate_capped, kill_reap_and_drain
from models.database import Node, NodeEvent, NodeEventType, NodeStatus
from services.auth import require_permission
from services.database import get_db
from services.node_command_rules import PROGRAM_RULES, NodeCommandRefused, check_program
from services.ssh_utils import _ssh_key_usable, ssh_destination_args

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/nodes", tags=["nodes-execution"])

# ---------------------------------------------------------------------------
# Security: strict allowlist of permitted executables
# ---------------------------------------------------------------------------

# Only a program with a rule runs; the rules say what each may be asked (#23786).
ALLOWED_EXECUTABLES: frozenset[str] = frozenset(PROGRAM_RULES)

# The only directories an executable may be named from; a bare name uses PATH.
_SYSTEM_PROGRAM_DIRS: frozenset[str] = frozenset({"/bin", "/usr/bin", "/sbin", "/usr/sbin"})


def _rejected(reason: str) -> HTTPException:
    """The HTTP 400 that reports a refused command."""
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Command rejected: {reason}")


# ---------------------------------------------------------------------------
# Security: path restrictions for file-read commands
# ---------------------------------------------------------------------------

# Executables that read arbitrary file paths — require additional argument
# validation to prevent exposure of secrets, credentials, and system files.
_FILE_READ_EXECUTABLES: frozenset[str] = frozenset({"cat", "head", "tail"})

# Path prefixes that cat/head/tail must never be allowed to read.
# Any argument that resolves to (or starts with) one of these prefixes is
# rejected.  The list is intentionally broad: omission is the safe default.
_SENSITIVE_PATH_PREFIXES: tuple[str, ...] = (
    "/etc/",
    "/etc",  # block bare "/etc" as a directory reference too
    "/root/",
    "/root",
    "/home/",  # home directories contain .ssh, .env, etc.
    *UNBOUNDED_PATHS,  # devices, /proc and /sys
    "/run/secrets",
    "/var/lib/",  # databases, docker volumes, snapd state, etc.
    "/var/log/auth",  # an auth/ directory; its log files are in _SENSITIVE_NAME_PREFIXES
    "/boot/",
    "/snap/",
)

# Matched as the start of a file name, not as a directory: auth.log, auth.log.1, auth.log-20261223.
_SENSITIVE_NAME_PREFIXES: tuple[str, ...] = ("/var/log/auth.",)


def _refuse_file_read(executable: str, arg: str, reason: str) -> HTTPException:
    """Log a refused file read and build the HTTP 400 that reports it."""
    logger.warning("Command rejected — %r may not read %r: %s", executable, arg, reason)
    return _rejected(f"{executable!r} is not permitted to read {arg!r} — {reason}.")


def _check_restricted_location(executable: str, path: str) -> None:
    """Refuse a relative path, or one under *_SENSITIVE_PATH_PREFIXES*."""
    # Require absolute paths — relative paths bypass the prefix denylist
    # because the working directory on the remote host is unpredictable.
    if not os.path.isabs(path):
        logger.warning("Command rejected — %r argument %r is not an absolute path", executable, path)
        raise _rejected(f"file-read commands must use absolute paths, got {path!r}")

    # Normalise to collapse ../ traversal attempts.  normpath keeps a leading "//",
    # which Linux opens as "/", so it is collapsed before the prefix match.
    normalised = "/" + os.path.normpath(path).lstrip("/")
    for prefix in _SENSITIVE_PATH_PREFIXES:
        root = prefix.rstrip("/")
        if normalised == root or normalised.startswith((root + "/", *_SENSITIVE_NAME_PREFIXES)):
            raise _refuse_file_read(executable, path, "path is restricted")


def _check_file_path(executable: str, path: str) -> None:
    """Refuse a secret file name, a relative path or a restricted location.

    The name is judged by the shared ``is_secret_file_name``, part by part, so
    ``.kube/config`` counts (#23659).  A bare name is relative too: it would be
    read from the login user's home directory (#23786).
    """
    secret = any(is_secret_file_name(part) for part in os.path.normpath(path).split("/") if part)
    if "/" in path or not secret:
        _check_restricted_location(executable, path)
    if secret:
        raise _refuse_file_read(executable, path, "filename matches a restricted pattern")


def _check_sensitive_path(executable: str, tokens: list[str]) -> list[int]:
    """Judge every file a file-read command names; return their positions in *tokens*.

    Returns an empty list for a program that reads no file.  Raises HTTPException
    400 for a word its rule does not allow, or a path that may not be read.
    """
    try:
        positions = [position + 1 for position in check_program(executable, tokens[1:])]
    except NodeCommandRefused as exc:
        logger.warning("Command rejected — %s", exc)
        raise _rejected(str(exc)) from exc

    if executable not in _FILE_READ_EXECUTABLES:
        return []
    for position in positions:
        _check_file_path(executable, tokens[position])
    return positions


def _validate_command(script: str) -> str:
    """Parse *script* and hold it to its program's rule.

    Returns the normalised first token for logging.
    Raises HTTPException 400 if the command is empty, holds a NUL byte or a
    standalone shell operator, names a program without a rule or from another
    directory, carries a word the rule does not allow, or reads a restricted path.
    """
    if "\x00" in script:  # no argv can carry one: the spawn would raise, a 500
        raise _rejected("command contains a NUL byte")

    try:
        tokens = shlex.split(script)
    except ValueError as exc:
        logger.warning("Command rejected — shlex parse error: %s", exc)
        raise _rejected("could not parse command tokens") from exc

    if not tokens:
        raise _rejected("empty command")

    # shlex.split() has dropped the quotes, so a quoted "|" is refused too.
    operator = next((token for token in tokens if SHELL_OPERATOR_WORD.fullmatch(token)), None)
    if operator is not None:
        logger.warning("Command rejected — standalone shell operator %r", operator)
        raise _rejected(f"{operator!r} is a shell operator: send one command only, no shell runs")

    # The bare executable name is what the allowlist judges, so /bin/ls matches "ls".
    executable = Path(tokens[0]).name

    if executable not in ALLOWED_EXECUTABLES:
        logger.warning("Command rejected — executable %r not in allowlist", executable)
        raise _rejected(
            f"executable {executable!r} is not permitted: this route runs read-only diagnostics, "
            f"one of {', '.join(sorted(ALLOWED_EXECUTABLES))}."
        )

    # Compared as written, so "..", "//bin" and "./" match no directory (#23785).
    if "/" in tokens[0] and os.path.dirname(tokens[0]) not in _SYSTEM_PROGRAM_DIRS:
        logger.warning("Command rejected — %r is not in a system program directory", tokens[0])
        raise _rejected(f"executable path {tokens[0]!r} is not in a system program directory")

    _check_sensitive_path(executable, tokens)

    return executable


# ---------------------------------------------------------------------------
# Request / response schemas
# ---------------------------------------------------------------------------


class NodeExecuteRequest(BaseModel):
    """Body for POST /nodes/{node_id}/execute."""

    command: str = Field(
        ...,
        description="Shell command to execute on the node (single command, no shell chaining).",
        min_length=1,
        max_length=4096,
    )
    timeout: int = Field(
        default=300,
        ge=1,
        le=3600,
        description="Maximum execution time in seconds (1–3600).",
    )


class NodeExecuteResponse(BaseModel):
    """Result of a remote execution job."""

    node_id: str
    job_id: str
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _require_online_node(node_id: str, db: AsyncSession) -> Node:
    """Fetch node and verify it is ONLINE; raise 404/409 otherwise."""
    result = await db.execute(select(Node).where(Node.node_id == node_id))
    node = result.scalar_one_or_none()
    if node is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Node {node_id!r} not found",
        )
    if node.status != NodeStatus.ONLINE.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Node {node_id!r} is not ONLINE (status: {node.status})",
        )
    return node


async def _audit_execute_event(
    db: AsyncSession,
    node_id: str,
    job_id: str,
    command: str,
    acting_user: str,
    exit_code: int,
    duration_ms: int,
    severity: Severity,
) -> None:
    """Persist an audit NodeEvent for the remote-execute job.

    Records the full command and acting user identity to support forensic
    investigation (#3421).
    """
    # Truncate command in the message to keep it readable; full command is in details.
    short_cmd = command[:120] + ("..." if len(command) > 120 else "")
    event = NodeEvent(
        event_id=str(uuid.uuid4())[:16],
        node_id=node_id,
        event_type=NodeEventType.MANUAL_ACTION.value,
        severity=severity.value,
        message=(f"Remote execution job {job_id} by {acting_user!r}: " f"exit_code={exit_code} cmd={short_cmd!r}"),
        details={
            "job_id": job_id,
            "command": command,
            "acting_user": acting_user,
            "exit_code": exit_code,
            "duration_ms": duration_ms,
        },
    )
    db.add(event)
    await db.commit()


_SSH_KEY_PATH = config.path.ssh_key_path  # canonical inter-node key (#12429)
_SSH_KNOWN_HOSTS_PATH = os.environ.get("SLM_SSH_KNOWN_HOSTS", "/home/autobot/.ssh/known_hosts")  # noqa: ssot-path
# System-wide known_hosts populated by Ansible — used as fallback when the
# per-user file is absent.  Defined at module level so tests can patch it.
_SSH_SYSTEM_KNOWN_HOSTS_PATH = "/etc/ssh/ssh_known_hosts"

# Local-vs-SSH is decided by the shared authority (#17855): it enumerates interface
# addresses and the configured external_url host, where the removed local copy
# trusted gethostbyname(hostname) -- commonly 127.0.1.1. The leading-underscore
# name stays only because api/monitoring.py (not editable in this change)
# imports it from here; drop the alias when that import moves to network_utils.
_is_local_ip = is_local_ip

#: The most kept of a command's stdout, and of its stderr; the rest is read and dropped.
_OUTPUT_LIMIT_BYTES = 8 * 1024 * 1024


async def _collect_capped(proc: asyncio.subprocess.Process, timeout: int, late: str) -> tuple[int, str, str]:
    """Wait for *proc* and return (exit_code, stdout, stderr), each stream capped at ``_OUTPUT_LIMIT_BYTES``.

    The child is stopped and reaped when the wait ends early for any reason, a cancelled request included.
    """
    try:
        raw_out, raw_err, cut = await asyncio.wait_for(
            communicate_capped(proc, _OUTPUT_LIMIT_BYTES), timeout=float(timeout)
        )
    except asyncio.TimeoutError:
        await kill_reap_and_drain(proc)
        return 124, "", late
    except BaseException:
        await kill_reap_and_drain(proc)
        raise
    stderr = raw_err.decode("utf-8", errors="replace")
    if cut:
        stderr += f"\n[output cut at {_OUTPUT_LIMIT_BYTES} bytes per stream]"
    return proc.returncode if proc.returncode is not None else 1, raw_out.decode("utf-8", errors="replace"), stderr


async def _run_command(tokens: list[str], timeout: int) -> tuple[int, str, str]:
    """Execute a pre-tokenised command locally; return (exit_code, stdout, stderr).

    No shell is involved: each token from shlex.split() is one argv entry.
    """
    proc = await asyncio.create_subprocess_exec(
        *tokens,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    return await _collect_capped(proc, timeout, f"Execution timed out after {timeout}s")


async def _run_via_ssh(
    ip: str,
    ssh_user: str,
    ssh_port: int,
    tokens: list[str],
    timeout: int,
) -> tuple[int, str, str]:
    """Execute a pre-tokenised command on *ip* via SSH.

    ssh joins its command words and the node's login shell reads the result, so
    the tokens are sent as one string quoted by shlex.join (#23785).

    Uses known_hosts verification (StrictHostKeyChecking=yes) when a
    per-user or system-wide known_hosts file exists.  Falls back to the
    system-wide /etc/ssh/ssh_known_hosts (populated by Ansible) if the
    per-user file is absent.  Refuses the connection if neither file exists
    rather than falling back to accept-new+/dev/null, which provides no TOFU
    protection (every connection would accept whatever key is presented #3469).
    """
    known_hosts_path = Path(_SSH_KNOWN_HOSTS_PATH)
    if known_hosts_path.exists():
        host_key_checking = "yes"
        known_hosts_file = str(known_hosts_path)
    elif Path(_SSH_SYSTEM_KNOWN_HOSTS_PATH).exists():
        host_key_checking = "yes"
        known_hosts_file = _SSH_SYSTEM_KNOWN_HOSTS_PATH
        logger.warning(
            "Per-user known_hosts not found at %s — falling back to system " "known_hosts %s for %s",
            _SSH_KNOWN_HOSTS_PATH,
            _SSH_SYSTEM_KNOWN_HOSTS_PATH,
            ip,
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                f"SSH connection to {ip} refused: no known_hosts file found at "
                f"{_SSH_KNOWN_HOSTS_PATH} or {_SSH_SYSTEM_KNOWN_HOSTS_PATH}. "
                "Run the Ansible provisioning playbook to populate known_hosts "
                "before executing remote commands."
            ),
        )

    cmd = [
        "ssh",
        "-p",
        str(ssh_port),
        "-o",
        f"StrictHostKeyChecking={host_key_checking}",
        "-o",
        f"UserKnownHostsFile={known_hosts_file}",
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={min(timeout, 30)}",
    ]
    if _ssh_key_usable(_SSH_KEY_PATH):
        cmd.extend(["-i", _SSH_KEY_PATH])
    cmd.extend(ssh_destination_args(ssh_user, ip))
    cmd.append(shlex.join(tokens))  # quoted: the node's shell runs exactly these words

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    return await _collect_capped(proc, timeout, f"SSH execution timed out after {timeout}s")


async def _run_on_node(node: Node, tokens: list[str], timeout: int) -> tuple[int, str, str]:
    """Run *tokens* on *node*: here when it is this host, else over SSH."""
    if _is_local_ip(node.ip_address or ""):
        return await _run_command(tokens, timeout)
    ssh_user, ssh_port = effective_ssh_user(node.ssh_user), effective_ssh_port(node.ssh_port)
    return await _run_via_ssh(node.ip_address, ssh_user, ssh_port, tokens, timeout)


async def _run_following_links(node: Node, tokens: list[str], timeout: int) -> tuple[int, str, str]:
    """Run a validated command, reading only where its file paths really lead (#23786).

    The node resolves every link first, each result is judged as the written path
    was, and the program is given the resolved paths.  Both calls share *timeout*.
    """
    executable = Path(tokens[0]).name
    positions = _check_sensitive_path(executable, tokens)
    if not positions:
        return await _run_on_node(node, tokens, timeout)

    paths = [tokens[position] for position in positions]
    deadline = time.monotonic() + timeout
    exit_code, stdout, stderr = await _run_on_node(node, ["realpath", "-e", "--", *paths], timeout)
    if exit_code != 0:
        return exit_code, "", stderr
    resolved = stdout.removesuffix("\n").split("\n")
    if len(resolved) != len(paths):
        raise _rejected(f"{executable!r} paths could not be resolved on the node")
    command = list(tokens)
    for position, path in zip(positions, resolved):
        _check_file_path(executable, path)
        command[position] = path
    left = deadline - time.monotonic()
    if left <= 0:
        return 124, "", f"Execution timed out after {timeout}s"
    return await _run_on_node(node, command, math.ceil(left))


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------


@router.post(
    "/{node_id}/execute",
    response_model=NodeExecuteResponse,
    summary="Execute an allowlisted command on a fleet node",
)
async def execute_on_node(
    node_id: str,
    body: NodeExecuteRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.ADMIN_SYSTEM)),
) -> NodeExecuteResponse:
    """Run *body.command* on the node identified by *node_id*.

    The node must be ONLINE.  *body.command* is tokenised with shlex.split()
    and the first token (executable name) must be present in
    ALLOWED_EXECUTABLES — any other command is rejected with HTTP 400.

    Permission admin.system is required (require_permission dependency).

    Local nodes (manager host) execute via subprocess with shell=False;
    remote nodes execute via SSH using the canonical fleet key
    (ssot_config.path.ssh_key_path; env AUTOBOT_SSH_KEY_PATH / legacy SLM_SSH_KEY)
    and known_hosts verification (SLM_SSH_KNOWN_HOSTS env var). Default
    paths are documented at the module-level constants ``_SSH_KEY_PATH``
    and ``_SSH_KNOWN_HOSTS_PATH``.

    All executions are audit-logged including the full command and acting user.
    """
    acting_user: str = current_user.get("sub", "unknown")

    executable = _validate_command(body.command)
    tokens = shlex.split(body.command)

    node = await _require_online_node(node_id, db)

    job_id = str(uuid.uuid4())[:16]
    logger.info(
        "Execute: node=%s ip=%s job=%s executable=%s user=%s timeout=%s",
        node_id,
        node.ip_address,
        job_id,
        executable,
        acting_user,
        body.timeout,
    )

    t0 = time.monotonic()
    exit_code, stdout, stderr = await _run_following_links(node, tokens, body.timeout)
    duration_ms = int((time.monotonic() - t0) * 1000)

    severity = Severity.INFO if exit_code == 0 else Severity.WARNING
    await _audit_execute_event(
        db,
        node_id,
        job_id,
        body.command,
        acting_user,
        exit_code,
        duration_ms,
        severity,
    )

    logger.info(
        "Remote execute done: node=%s job=%s exit=%d dur=%dms user=%s",
        node_id,
        job_id,
        exit_code,
        duration_ms,
        acting_user,
    )

    return NodeExecuteResponse(
        node_id=node_id,
        job_id=job_id,
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        duration_ms=duration_ms,
    )
