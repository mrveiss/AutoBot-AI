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

Only the address the manager itself has for a node is asked. The report comes from the node, so another address in
it could point the manager at a foreign machine. A Redis on such an address is logged as not looked at, and it
keeps the event of its port as it is: what the main address answers says nothing about it.

Acknowledging the event keeps one entry. Resolving it while Redis is still open brings a new one with
the next check, because the state it reports is still there.

The check only asks PING, without credentials, from the SLM manager. It changes nothing on the node.
"""

import asyncio
import ipaddress
import ssl
import uuid
from contextlib import AbstractAsyncContextManager
from datetime import datetime, timezone
from typing import Any, Callable, NamedTuple

from sqlalchemy import select

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from autobot_shared.status_enums import Severity
from models.database import Node, SlmSecurityEvent

logger = get_logger(__name__)

EVENT_TYPE = "redis_without_password"
_TIMEOUT_S = env_float_clamped("SLM_REDIS_PASSWORD_CHECK_TIMEOUT_S", 3.0, positive_finite=True)
#: For all ports of one node together, so that a long report cannot hold up the check of the fleet.
_NODE_LIMIT_S = env_float_clamped("SLM_REDIS_PASSWORD_CHECK_NODE_LIMIT_S", 60.0, positive_finite=True)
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
        severity=Severity.CRITICAL.value,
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


class NodeRedisPorts(NamedTuple):
    """What to ask one node: the ports reported for *host*, those with a listener elsewhere, those of events."""

    node_id: str
    host: str
    at_node: set[int]
    elsewhere: set[int]
    in_events: set[int]

    def in_order(self) -> list[int]:
        """Every port to ask; the ones known to be Redis first, because the time may end before the last."""
        return sorted(
            self.at_node | self.in_events,
            key=lambda port: (port not in self.in_events, port not in _known_ports(), port),
        )


def _known_ports() -> set[int]:
    return {_DEFAULT_PORT, config.port.redis, config.tls.redis_tls_port}


def _plain_address(address: str) -> str:
    """*address* in one spelling: without a ``%zone``, and an IPv4 address in IPv6 clothes as itself."""
    try:
        parsed = ipaddress.ip_address(address.strip("[] ").partition("%")[0])
    except ValueError:
        return address
    return str(getattr(parsed, "ipv4_mapped", None) or parsed)


def _is_answered_at(address: str, host: str) -> bool:
    """Whether asking *host* reaches a listener on *address*: the same address, or every address of the node."""
    plain = _plain_address(address)
    return plain in ("*", "0.0.0.0", "::", _plain_address(host))  # nosec B104  # compared, not bound


def _reachable_redis(node_id: str, reported: list | None, is_public_address: Callable[[str], bool]) -> list[dict]:
    """The reported listeners that are Redis, by number or by process, and that other machines reach."""
    entries = [entry for entry in reported or [] if isinstance(entry, dict) and _is_port(entry.get("port"))]
    known = _known_ports()
    found = [e for e in entries if e["port"] in known or str(e.get("process") or "").startswith("redis")]
    if not entries:
        logger.info("Redis check: node %s has reported no ports", node_id)
    elif not all(entry.get("process") for entry in entries):
        # an agent without root rights, or one that uses netstat: a Redis on another port cannot be recognised
        logger.info("Redis check: node %s reports ports without a process name", node_id)
    named = [entry for entry in found if isinstance(entry.get("address"), str) and entry["address"]]
    if len(named) < len(found):
        logger.info("Redis check: node %s reports a Redis port without its address", node_id)
    return [entry for entry in named if is_public_address(entry["address"])]


def _target(node: Node, in_events: set[int], is_public_address: Callable[[str], bool]) -> NodeRedisPorts:
    at_node: set[int] = set()
    elsewhere: set[int] = set()
    for entry in _reachable_redis(node.node_id, node.listening_ports, is_public_address):
        (at_node if _is_answered_at(entry["address"], node.ip_address) else elsewhere).add(entry["port"])
    if elsewhere:
        logger.warning(
            "Redis check: node %s reports Redis on an address that is not the node's own here; not asked, ports %s",
            node.node_id,
            sorted(elsewhere),
        )
    return NodeRedisPorts(node.node_id, node.ip_address, at_node, elsewhere, in_events)


async def _look(target: NodeRedisPorts, findings: list[Finding]) -> None:
    """Ask the ports of one node, one after the other; *findings* has what is known when the time ends."""
    for port in target.in_order():
        try:
            is_open = await answers_without_password(target.host, port)
        except ConnectionRefusedError:
            # reported as reachable and yet refused: a firewall that lets others through, or an old report
            is_open = None if port in target.at_node else False
        if is_open is None:
            logger.warning("Redis on node %s port %s did not answer the check", target.node_id, port)
        elif not is_open and port in target.elsewhere:
            is_open = None  # this listener is closed, the one on the other address was not asked
        findings.append(Finding(target.node_id, port, is_open))


async def _findings_of(target: NodeRedisPorts) -> list[Finding]:
    """What the ports of one node answered within the node's time; a port not reached by then is not in it."""
    findings: list[Finding] = []
    try:
        async with asyncio.timeout(_NODE_LIMIT_S):
            await _look(target, findings)
    except TimeoutError:
        left = len(target.in_order()) - len(findings)
        logger.warning("Redis check of node %s ran out of time, %s port(s) not looked at", target.node_id, left)
    except Exception as exc:  # one node must not end the check of the others
        logger.error("Redis check of node %s failed: %s", target.node_id, exc)
    return findings


async def _what_to_ask(db: Any, is_public_address: Callable[[str], bool]) -> list[NodeRedisPorts]:
    """Every node with something to ask."""
    nodes = (await db.execute(select(Node))).scalars().all()
    in_events: dict[str, set[int]] = {}
    for event in await _unresolved_events(db):
        if _port_of(event):
            in_events.setdefault(event.target_node_id, set()).add(_port_of(event))
    wanted = []
    for node in nodes:
        target = _target(node, in_events.get(node.node_id, set()), is_public_address)
        if not target.at_node | target.in_events:
            continue
        if not is_public_address(node.ip_address):
            # asked from the machine itself, where protected mode allows everything
            logger.info("Redis check: node %s has no address that other machines use", node.node_id)
            continue
        wanted.append(target)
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

    What a node answered is recorded as soon as that node is done, so a slow one holds up nobody else's result. No
    session is open while a node is asked for it: a slow node holds no row that a person wants to change.
    """
    async with session() as db:
        wanted = await _what_to_ask(db, is_public_address)
    asking, recording = asyncio.Semaphore(_AT_ONCE), asyncio.Lock()

    async def check(target: NodeRedisPorts) -> int:
        async with asking:
            findings = await _findings_of(target)
        async with recording:
            return sum([await _record_alone(session, found) for found in findings if found.is_open is not None])

    return sum(await asyncio.gather(*map(check, wanted)))
