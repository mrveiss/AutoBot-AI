# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""POST /nodes/{node_id}/redis-command: one ``redis-cli`` command for the Tools page (#23853).

The browser cannot know the port the Redis server is configured with, nor its password. Both come from
``services.redis_cli_auth`` here: the port from the central configuration, the password on the session's stdin and
never in a command line. Mounted under the execute router (``api/__init__.py``), with the same permission and audit
entry as ``POST /nodes/{node_id}/execute``. The node may have any status: a degraded one is the one to look at.
"""

import asyncio
import re
import shlex
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.nodes_execution import _audit_execute_event
from api.services import _get_node_or_404
from autobot_shared.auth.permissions import Permission
from autobot_shared.logging_manager import get_logger
from autobot_shared.network_utils import is_local_ip
from autobot_shared.secret_redaction import LOG_MASK
from autobot_shared.ssot_config import config
from autobot_shared.ssot_ssh import effective_ssh_port, effective_ssh_user
from autobot_shared.subprocess_reap import communicate_or_kill
from models.database import EventSeverity, Node
from services.auth import require_permission
from services.database import get_db
from services.redis_cli_auth import redis_cli_auth
from services.ssh_utils import InvalidSshDestination, build_ssh_base_cmd

logger = get_logger(__name__)

router = APIRouter(tags=["nodes-execution"])

#: A Redis command name, module commands such as ``FT.SEARCH`` included. A word with a space is several, quoted as one.
_COMMAND_NAME = re.compile(r"[A-Za-z][\w.-]*")
#: These print until they are stopped; the page waits for an end.
_NEVER_END = frozenset({"MONITOR", "SUBSCRIBE", "PSUBSCRIBE", "SSUBSCRIBE", "SYNC", "PSYNC"})
#: These wait as long as their timeout says, and a timeout of 0 means for ever. Where it stands: its place among the
#: arguments, or the word before it.
_TIMEOUT_AT: dict[str, int | str] = {
    **dict.fromkeys(("BLPOP", "BRPOP", "BZPOPMIN", "BZPOPMAX", "BLMOVE", "BRPOPLPUSH", "WAIT", "WAITAOF"), -1),
    **dict.fromkeys(("BLMPOP", "BZMPOP"), 0),
    **dict.fromkeys(("XREAD", "XREADGROUP"), "BLOCK"),
}
#: Every way Redis reads a timeout as 0, such as ``0.0``, ``-0`` and ``0x0``.
_ZERO = re.compile(r"[+-]?(?:0x)?(?=\.*0)[0.]+(?:[ep][+-]?\d+)?", re.IGNORECASE)
#: Formatted output marks an error reply, and quotes stored text, so the two differ. ``-e`` would need redis-cli 7.
_FORMATTED = "--no-raw"
#: ``redis-cli`` exits 0 on an error reply. ``INFO`` prints one without the mark: ``NOAUTH Authentication…``.
_ERROR_REPLY = re.compile(r"\(error\) |(?:ERR|NOAUTH|NOPERM|LOADING|MASTERDOWN) ")
#: How formatted output writes these bytes; any other byte outside printable ASCII is ``\xNN``.
_ESCAPES = {34: '\\"', 92: "\\\\", 10: "\\n", 13: "\\r", 9: "\\t", 7: "\\a", 8: "\\b"}


class NodeRedisCommandRequest(BaseModel):
    """Body for POST /nodes/{node_id}/redis-command."""

    command: str = Field(
        ..., description="A Redis command, such as PING or -n 1 DBSIZE.", min_length=1, max_length=4096
    )


class NodeRedisCommandResponse(BaseModel):
    """What ``redis-cli`` answered."""

    node_id: str
    exit_code: int
    stdout: str
    stderr: str
    success: bool


def _waits_for_ever(name: str, arguments: list[str]) -> bool:
    """Whether the blocking command *name* has a timeout of 0 among its *arguments*."""
    place = _TIMEOUT_AT.get(name)
    if isinstance(place, str):
        return any(word.upper() == place and _ZERO.fullmatch(after) for word, after in zip(arguments, arguments[1:]))
    return place is not None and bool(arguments) and _ZERO.fullmatch(arguments[place]) is not None


def _redis_command_words(command: str) -> list[str]:
    """The words of *command*; 400 when it is no Redis command.

    ``-n <database>`` may come first. Any other option is refused: ``-h`` or ``-p`` would send the password to
    another server, and ``--eval`` or ``--rdb`` would read or write files on the node.
    """
    try:
        words = shlex.split(command)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The command has a quote that is not closed.") from exc
    selects = len(words) > 1 and words[0] == "-n" and words[1].isascii() and words[1].isdecimal()
    redis_words = words[2:] if selects else words
    if redis_words and redis_words[0].startswith("-"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Only the option -n <database> is allowed before a command.")
    if not redis_words or not _COMMAND_NAME.fullmatch(redis_words[0]) or "\x00" in command:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Enter a Redis command, for example PING.")
    name = redis_words[0].upper()
    if name in _NEVER_END:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{name} does not end, so it cannot run here.")
    if _waits_for_ever(name, redis_words[1:]):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"{name} with a timeout of 0 may never end. Give it a timeout."
        )
    return words


def _redis_cli_invocation(node: Node, words: list[str]) -> tuple[list[str], dict[str, str] | None, bytes | None]:
    """Argv, environment and stdin that run *words* on *node*, on this host or over SSH."""
    auth = redis_cli_auth()
    if is_local_ip(node.ip_address or ""):
        argv, env = auth.local(_FORMATTED, *words)
        return argv, env, None
    user, port = effective_ssh_user(node.ssh_user), effective_ssh_port(node.ssh_port)
    ssh = build_ssh_base_cmd(node.ip_address, user, port, config.path.ssh_key_path)
    # The node's login shell reads the line, so each word is quoted and reaches redis-cli as written.
    return [*ssh, auth.remote(shlex.join([_FORMATTED, *words]))], None, auth.stdin


async def _run_redis_command(node: Node, words: list[str]) -> tuple[int, str, str]:
    """Exit code, stdout and stderr; 504 when Redis does not answer in time, 502 when nothing could be started."""
    timeout = config.timeout.subprocess
    try:
        # In a thread: telling this host from another looks up names and lists the interfaces.
        argv, env, stdin = await asyncio.to_thread(_redis_cli_invocation, node, words)
        process = await asyncio.create_subprocess_exec(
            *argv,
            env=env,
            stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await communicate_or_kill(process, timeout=timeout, input=stdin)
    except asyncio.TimeoutError as exc:
        raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, f"Redis did not answer within {timeout:g} s.") from exc
    except (OSError, InvalidSshDestination) as exc:
        logger.error("redis-cli could not be started for node %s: %s", node.node_id, exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "redis-cli could not be started for this node.") from exc
    return _outcome(process.returncode, out.decode("utf-8", errors="replace"), err.decode("utf-8", errors="replace"))


def _outcome(code: int | None, stdout: str, stderr: str) -> tuple[int, str, str]:
    """An error reply becomes a failure on stderr; the configured password (``CONFIG GET requirepass``) is masked."""
    if code == 0 and _ERROR_REPLY.match(stdout):
        code, stdout, stderr = 1, "", stdout.removeprefix("(error) ")
    return 1 if code is None else code, _without_password(stdout), _without_password(stderr)


def _without_password(text: str) -> str:
    """*text* with the configured password masked, as it is and as formatted output escapes it."""
    secret = config.redis.password
    if not secret:
        return text
    escaped = "".join(_ESCAPES.get(b) or (chr(b) if 32 <= b < 127 else f"\\x{b:02x}") for b in secret.encode())
    return text.replace(escaped, LOG_MASK).replace(secret, LOG_MASK)


@router.post(
    "/{node_id}/redis-command",
    response_model=NodeRedisCommandResponse,
    summary="Run one Redis command on a fleet node",
)
async def run_node_redis_command(
    node_id: str,
    body: NodeRedisCommandRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_permission(Permission.ADMIN_SYSTEM)),
) -> NodeRedisCommandResponse:
    """Run *body.command* with ``redis-cli`` on the node, on the configured port and with the configured password.

    The audit entry names the Redis command without its arguments: an argument can be a password or stored data.
    """
    words = _redis_command_words(body.command)
    node = await _get_node_or_404(db, node_id)
    verb = words[2] if words[0] == "-n" else words[0]
    exit_code, started = 1, time.monotonic()
    try:
        exit_code, stdout, stderr = await _run_redis_command(node, words)
    finally:
        severity = EventSeverity.INFO if exit_code == 0 else EventSeverity.WARNING
        spent_ms = int((time.monotonic() - started) * 1000)
        job, user = str(uuid.uuid4())[:16], current_user.get("sub", "unknown")
        await _audit_execute_event(
            db, node_id, job, f"redis-cli -p {config.port.redis} {verb}", user, exit_code, spent_ms, severity
        )
    return NodeRedisCommandResponse(
        node_id=node_id, exit_code=exit_code, stdout=stdout, stderr=stderr, success=exit_code == 0
    )
