# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Say so while a Redis that other machines can reach answers without a password (#17551).

Turning the password on for a running store is a credential change that a person approves (#17038).
Until then the store keeps serving, updates keep running, and this makes the open state visible: one
unresolved security event per node. It closes by itself only when Redis was seen to ask for a password,
or to listen for no other machine. Whatever cannot be told apart leaves the event as it is.

Acknowledging the event keeps one entry. Resolving it while Redis is still open brings a new one with
the next check, because the state it reports is still there.

The check only asks PING, without credentials, from the SLM manager. It changes nothing on the node.
"""

import asyncio
import ssl
import uuid
from contextlib import AbstractAsyncContextManager
from datetime import datetime, timezone
from typing import Any, Callable, NamedTuple

from sqlalchemy import select

from autobot_shared.env_utils import env_float
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from models.database import Node, SecurityEventSeverity, SlmSecurityEvent

logger = get_logger(__name__)

EVENT_TYPE = "redis_without_password"
_TIMEOUT_S = env_float("SLM_REDIS_PASSWORD_CHECK_TIMEOUT_S", 3.0)
_AT_ONCE = 10
_RESOLVED_NOTE = "Closed by the check: Redis asks for a password or no longer listens for other machines."

#: Redis looks at the password before it looks at any of these, so they too answer a caller without one.
_OPEN_ANSWERS = (b"+PONG", b"-LOADING", b"-MISCONF", b"-BUSY", b"-MASTERDOWN")
#: "DENIED" is protected mode: it refuses other machines while no password is set.
_CLOSED_ANSWERS = (b"-NOAUTH", b"-DENIED")


class Finding(NamedTuple):
    """What is known about one node: ``is_open`` is None when it could not be told."""

    node_id: str
    is_open: bool | None
    port: int | None = None


def _any_certificate() -> ssl.SSLContext:
    """TLS that accepts every certificate: nothing secret is sent, and only the answer to PING counts."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


async def _ping(host: str, port: int, tls: ssl.SSLContext | None) -> bytes:
    """The first line Redis answers to PING; empty when there is no answer."""
    try:
        async with asyncio.timeout(_TIMEOUT_S):
            reader, writer = await asyncio.open_connection(host, port, ssl=tls)
            try:
                writer.write(b"PING\r\n")
                await writer.drain()
                return await reader.readline()
            finally:
                writer.close()
    except (OSError, TimeoutError, ValueError):
        return b""


async def answers_without_password(host: str, port: int) -> bool | None:
    """Whether the Redis at *host* runs a command for a caller without credentials; None when unknown."""
    for tls in (None, _any_certificate()):
        answer = await _ping(host, port, tls)
        if answer.startswith(_OPEN_ANSWERS):
            return True
        if answer.startswith(_CLOSED_ANSWERS):
            return False
    return None


def _open_event(node_id: str, port: int) -> SlmSecurityEvent:
    return SlmSecurityEvent(
        event_id=str(uuid.uuid4())[:16],
        event_type=EVENT_TYPE,
        severity=SecurityEventSeverity.CRITICAL.value,
        category="network_exposure",
        source_node_id=node_id,
        target_node_id=node_id,
        target_resource=f"redis:{port}",
        title=f"Redis on {node_id} answers without a password",
        description=(
            f"Redis on port {port} of node {node_id} answered the SLM manager without a password. Any machine "
            "that reaches this port can read and change what is stored there. AutoBot keeps working; "
            "turning the password on needs an administrator's approval."
        ),
        raw_data={"port": port, "service": "redis"},
    )


async def _unresolved_events(db: Any, node_id: str) -> list[SlmSecurityEvent]:
    result = await db.execute(
        select(SlmSecurityEvent).where(
            SlmSecurityEvent.event_type == EVENT_TYPE,
            SlmSecurityEvent.target_node_id == node_id,
            SlmSecurityEvent.is_resolved.is_(False),
        )
    )
    return list(result.scalars().all())


async def _record(db: Any, finding: Finding) -> bool:
    """Bring the node's event in line with what was found; True when a new one was written."""
    events = await _unresolved_events(db, finding.node_id)
    if finding.is_open and not events:
        db.add(_open_event(finding.node_id, finding.port))
        logger.warning("Redis on node %s answers without a password", finding.node_id)
        return True
    for event in events if not finding.is_open else ():
        event.is_resolved = True
        event.resolved_at = datetime.now(timezone.utc)
        event.resolution_notes = _RESOLVED_NOTE
    return False


def _redis_listeners(reported: list | None) -> list[dict] | None:
    """The reported ports that are Redis, by number or by process; None when that cannot be told."""
    entries = [entry for entry in reported or [] if isinstance(entry, dict)]
    known = {config.port.redis, config.tls.redis_tls_port}
    found = [e for e in entries if e.get("port") in known or (e.get("process") or "").startswith("redis")]
    if found:
        return found
    # Redis may be on another port: an agent without root rights does not see the names of processes.
    return [] if entries and all(entry.get("process") for entry in entries) else None


async def _look(node_id: str, host: str, reported: list | None, is_public_address: Callable[[str], bool]) -> Finding:
    """Ask every Redis port of one node that other machines reach."""
    listeners = _redis_listeners(reported)
    if listeners is None or not all(entry.get("address") for entry in listeners):
        return Finding(node_id, None)  # nothing reported, or by an agent that does not report addresses
    ports = sorted({entry["port"] for entry in listeners if is_public_address(entry["address"])})
    if ports and not is_public_address(host):
        return Finding(node_id, None)  # asked from the machine itself, where protected mode allows everything
    answers = {port: await answers_without_password(host, port) for port in ports}
    for port, is_open in answers.items():
        if is_open:
            return Finding(node_id, True, port)
    if None in answers.values():
        logger.warning("Redis on node %s listens for other machines but did not answer the check", node_id)
        return Finding(node_id, None)
    return Finding(node_id, False)


async def record_open_redis(
    session: Callable[[], AbstractAsyncContextManager], is_public_address: Callable[[str], bool]
) -> int:
    """Check every node, from the ports its agent reported; returns how many new events were written.

    No session is open while the nodes are asked, so a slow node holds no row that a person wants to change.
    """
    async with session() as db:
        nodes = [(n.node_id, n.ip_address, n.listening_ports) for n in (await db.execute(select(Node))).scalars()]
    limit = asyncio.Semaphore(_AT_ONCE)

    async def look(node: tuple) -> Finding:
        async with limit:
            return await _look(*node, is_public_address)

    findings = await asyncio.gather(*map(look, nodes))
    async with session() as db:
        return sum([await _record(db, found) for found in findings if found.is_open is not None])
