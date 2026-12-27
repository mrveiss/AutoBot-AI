# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Say so while a Redis that other machines can reach answers without a password (#17551).

Turning the password on for a running store is a credential change that a person approves (#17038).
Until then the store keeps serving, updates keep running, and this makes the open state visible: one
unresolved security event per node and port.

An event closes by itself on one rule: the port it names was asked again now, and it asks for a password or
refuses the connection. What the agent reported earlier only says which ports to ask, so an old report closes
nothing. A port that is still reported as reachable but refuses, or does not answer, leaves the event as it is.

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

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from models.database import Node, SecurityEventSeverity, SlmSecurityEvent

logger = get_logger(__name__)

EVENT_TYPE = "redis_without_password"
_TIMEOUT_S = env_float_clamped("SLM_REDIS_PASSWORD_CHECK_TIMEOUT_S", 3.0, positive_finite=True)
_AT_ONCE = 10
#: Redis's own default, looked at whatever port is configured: a report may not name the process (netstat).
_DEFAULT_PORT = type(config.port).model_fields["redis"].default
_PORTS = range(1, 65536)
_RESOLVED_NOTE = "Closed by the check: this port asks for a password or refuses other machines."

#: Redis looks at the password before it looks at any of these, so they too answer a caller without one.
_OPEN_ANSWERS = (b"+PONG\r\n", b"-LOADING ", b"-MISCONF ", b"-BUSY ", b"-MASTERDOWN ")
#: "DENIED" is protected mode: it refuses other machines while no password is set.
_CLOSED_ANSWERS = (b"-NOAUTH ", b"-DENIED ")


class Finding(NamedTuple):
    """What a port of a node answered: ``is_open`` is None when it could not be told."""

    node_id: str
    port: int
    is_open: bool | None


def _any_certificate() -> ssl.SSLContext:
    """TLS that accepts every certificate: nothing secret is sent, and only the answer to PING counts."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


async def _ping(host: str, port: int, tls: ssl.SSLContext | None) -> bytes:
    """The first line Redis answers to PING; empty without an answer. A refused connection is raised."""
    try:
        async with asyncio.timeout(_TIMEOUT_S):
            reader, writer = await asyncio.open_connection(host, port, ssl=tls)
            try:
                writer.write(b"PING\r\n")
                await writer.drain()
                return await reader.readline()
            finally:
                writer.close()
    except ConnectionRefusedError:
        raise
    except (OSError, TimeoutError, ValueError):
        return b""


async def answers_without_password(host: str, port: int) -> bool | None:
    """Whether the Redis at *host* runs a command for a caller without credentials; None when unknown.

    Raises ``ConnectionRefusedError`` when nothing accepts connections there.
    """
    for tls in (None, _any_certificate()):
        answer = await _ping(host, port, tls)
        if not answer.endswith(b"\r\n"):
            continue  # cut off, or not Redis: it says nothing either way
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
        target_resource=f"port:{port}",
        title=f"Redis on {node_id} answers without a password",
        description=(
            f"Redis on port {port} of node {node_id} answered the SLM manager without a password. Any machine "
            "that reaches this port can read and change what is stored there. AutoBot keeps working; "
            "turning the password on needs an administrator's approval."
        ),
        raw_data={"port": port, "service": "redis"},
    )


async def _unresolved_events(db: Any, *where: Any) -> list[SlmSecurityEvent]:
    result = await db.execute(
        select(SlmSecurityEvent).where(
            SlmSecurityEvent.event_type == EVENT_TYPE, SlmSecurityEvent.is_resolved.is_(False), *where
        )
    )
    return list(result.scalars().all())


def _is_port(value: Any) -> bool:
    return type(value) is int and value in _PORTS


def _port_of(event: SlmSecurityEvent) -> int | None:
    """The port an event names; None when it names none that can exist. An event can also be made through the API."""
    port = event.raw_data.get("port") if isinstance(event.raw_data, dict) else None
    return port if _is_port(port) else None


async def _record(db: Any, finding: Finding) -> bool:
    """Bring the event of one port in line with what it answered; True when a new one was written."""
    of_node = await _unresolved_events(db, SlmSecurityEvent.target_node_id == finding.node_id)
    events = [event for event in of_node if _port_of(event) == finding.port]
    if finding.is_open and not events:
        db.add(_open_event(finding.node_id, finding.port))
        logger.warning("Redis on node %s answers without a password", finding.node_id)
        return True
    for event in events if not finding.is_open else ():
        event.is_resolved = True
        event.resolved_at = datetime.now(timezone.utc)
        event.resolution_notes = _RESOLVED_NOTE
    return False


def _reachable_redis_ports(node_id: str, reported: list | None, is_public_address: Callable[[str], bool]) -> set[int]:
    """The reported ports that are Redis, by number or by process, and that other machines reach."""
    entries = [entry for entry in reported or [] if isinstance(entry, dict) and _is_port(entry.get("port"))]
    known = {_DEFAULT_PORT, config.port.redis, config.tls.redis_tls_port}
    found = [e for e in entries if e.get("port") in known or (e.get("process") or "").startswith("redis")]
    if not entries:
        logger.info("Redis check: node %s has reported no ports", node_id)
    elif not all(entry.get("process") for entry in entries):
        # an agent without root rights, or one that uses netstat: a Redis on another port cannot be recognised
        logger.info("Redis check: node %s reports ports without a process name", node_id)
    if not all(entry.get("address") for entry in found):
        logger.info("Redis check: node %s reports a Redis port without its address", node_id)
    return {entry["port"] for entry in found if is_public_address(entry.get("address"))}


async def _look(node_id: str, host: str, reported: set[int], in_events: set[int]) -> list[Finding]:
    """Ask every Redis port of one node that was reported as reachable, or that an unresolved event names."""
    findings = []
    for port in sorted(reported | in_events):
        try:
            is_open = await answers_without_password(host, port)
        except ConnectionRefusedError:
            # reported as reachable and yet refused: a firewall that lets others through, or an old report
            is_open = None if port in reported else False
        if is_open is None:
            logger.warning("Redis on node %s port %s did not answer the check", node_id, port)
        findings.append(Finding(node_id, port, is_open))
    return findings


async def _what_to_ask(db: Any, is_public_address: Callable[[str], bool]) -> list[tuple[str, str, set[int], set[int]]]:
    """``(node_id, host, reported ports, ports of unresolved events)`` for every node with something to ask."""
    nodes = (await db.execute(select(Node))).scalars().all()
    in_events: dict[str, set[int]] = {}
    for event in await _unresolved_events(db):
        if _port_of(event):
            in_events.setdefault(event.target_node_id, set()).add(_port_of(event))
    wanted = []
    for node in nodes:
        reported = _reachable_redis_ports(node.node_id, node.listening_ports, is_public_address)
        named = in_events.get(node.node_id, set())
        if not reported | named:
            continue
        if not is_public_address(node.ip_address):
            # asked from the machine itself, where protected mode allows everything
            logger.info("Redis check: node %s has no address that other machines use", node.node_id)
            continue
        wanted.append((node.node_id, node.ip_address, reported, named))
    return wanted


async def _record_alone(session: Callable[[], AbstractAsyncContextManager], finding: Finding) -> bool:
    """:func:`_record` in a transaction of its own: one that fails leaves what was recorded for other ports."""
    try:
        async with session() as db:
            is_new = await _record(db, finding)
    except Exception as exc:
        logger.error("Redis check: port %s of node %s was not recorded: %s", finding.port, finding.node_id, exc)
        return False
    return is_new


async def record_open_redis(
    session: Callable[[], AbstractAsyncContextManager], is_public_address: Callable[[str], bool]
) -> int:
    """Check every node, from the ports its agent reported; returns how many new events were written.

    No session is open while the nodes are asked, so a slow node holds no row that a person wants to change.
    """
    async with session() as db:
        wanted = await _what_to_ask(db, is_public_address)
    limit = asyncio.Semaphore(_AT_ONCE)

    async def look(node: tuple) -> list[Finding]:
        async with limit:
            try:
                return await _look(*node)
            except Exception as exc:  # one node must not end the check of the others
                logger.error("Redis check of node %s failed: %s", node[0], exc)
                return []

    findings = [found for of_node in await asyncio.gather(*map(look, wanted)) for found in of_node]
    return sum([await _record_alone(session, found) for found in findings if found.is_open is not None])
