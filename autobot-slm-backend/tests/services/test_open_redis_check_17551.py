# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A Redis that answers other machines without a password is reported until it does not (#17551)."""

import asyncio
import ssl
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from _service_stubs import real_orm_import

from autobot_shared.ssot_config import config
from testkit.fake_async_session import FakeAsyncSession, FakeResult

_ROOT = Path(__file__).resolve().parents[2]


# The conftest stubs sqlalchemy and models.database; built against the real ORM, the events here are real rows.
(check,) = real_orm_import().import_modules_with_real_orm(
    (), {"services.open_redis_check": _ROOT / "services/open_redis_check.py"}
)


async def _ask(answer: bytes | None, tls: ssl.SSLContext | None = None) -> bool | None:
    """Ask a stand-in server that gives *answer*, or a port where nothing listens."""
    asked = []

    async def serve(reader, writer):
        asked.append(await reader.readline())
        writer.write(answer or b"")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0, ssl=tls)
    port = server.sockets[0].getsockname()[1]
    if answer is None:
        server.close()
        await server.wait_closed()
    result = await check.answers_without_password("127.0.0.1", port)
    server.close()
    assert (b"PING\r\n" in asked) is (answer is not None)
    return result


@pytest.mark.parametrize(
    ("answer", "is_open"),
    [
        (b"+PONG\r\n", True),
        (b"-LOADING Redis is loading the dataset in memory\r\n", True),
        (b"-MISCONF Redis is configured to save RDB snapshots\r\n", True),
        (b"-NOAUTH Authentication required.\r\n", False),
        (b"-DENIED Redis is running in protected mode\r\n", False),
        (b"HTTP/1.1 400 Bad Request\r\n", None),
        (b"", None),
        (None, None),
    ],
)
def test_the_answer_says_whether_a_password_was_needed(answer, is_open) -> None:
    assert asyncio.run(_ask(answer)) is is_open


@pytest.mark.parametrize(("answer", "is_open"), [(b"+PONG\r\n", True), (b"-NOAUTH x\r\n", False)])
def test_a_redis_that_only_speaks_tls_is_asked_too(tmp_path, answer, is_open) -> None:
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    command = "openssl req -x509 -newkey rsa:2048 -nodes -subj /CN=stand-in -keyout".split()
    subprocess.run([*command, str(key), "-out", str(cert)], check=True, capture_output=True)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(cert, key)
    assert asyncio.run(_ask(answer, context)) is is_open


def _audit(monkeypatch, ports, answers, events=(), host="192.0.2.8"):
    """Run the check on one node; *answers* is what its Redis says, per port or on every port."""
    sessions = []

    async def ask(asked_host, port):
        assert asked_host == host
        assert len(sessions) == 1 and sessions[0].closed_here, "no session is open while a node is asked"
        return answers[port] if isinstance(answers, dict) else answers

    @asynccontextmanager
    async def session():
        node = SimpleNamespace(node_id="db", ip_address=host, listening_ports=ports)
        db = FakeAsyncSession(results=[FakeResult(list(events) if sessions else [node])])
        db.closed_here = False
        sessions.append(db)
        yield db
        db.closed_here = True

    monkeypatch.setattr(check, "answers_without_password", ask)
    count = asyncio.run(check.record_open_redis(session, lambda address: address != "127.0.0.1"))
    assert len(sessions) == 2
    return count, sessions[1].added


def _redis(address, port=None, process="redis-server"):
    return [{"port": port or config.port.redis, "address": address, "process": process}]


_ELSEWHERE = 7001
_ANY = "0.0.0.0"  # nosec B104  # reported data, not a bind


def test_an_open_redis_is_reported_once(monkeypatch) -> None:
    count, (event,) = _audit(monkeypatch, _redis(_ANY), True)
    assert (count, event.event_type, event.severity) == (1, "redis_without_password", "critical")
    assert event.target_resource.split(":")[-1] == str(config.port.redis), "the page reads the port from here"
    assert (event.target_node_id, event.is_resolved) == ("db", None), "the database default applies"
    assert _audit(monkeypatch, _redis("192.0.2.8"), True, [event]) == (0, [])


def test_a_redis_on_another_port_is_found_by_its_process(monkeypatch) -> None:
    ports = _redis(_ANY) + _redis(_ANY, _ELSEWHERE)
    _, (event,) = _audit(monkeypatch, ports, {config.port.redis: False, _ELSEWHERE: True})
    assert event.raw_data["port"] == _ELSEWHERE


@pytest.mark.parametrize(
    ("ports", "answer"),
    [(_redis("192.0.2.8"), False), (_redis("127.0.0.1"), True), (_redis(_ANY, 22, "sshd"), True)],
)
def test_the_report_closes_when_the_password_is_on_or_nobody_else_reaches_it(monkeypatch, ports, answer) -> None:
    event = SimpleNamespace(is_resolved=False, resolved_at=None, resolution_notes=None)
    assert _audit(monkeypatch, ports, answer, [event]) == (0, [])
    assert event.is_resolved is True and event.resolved_at and event.resolution_notes


@pytest.mark.parametrize(
    ("ports", "answer", "host"),
    [
        ([], True, "192.0.2.8"),
        (None, True, "192.0.2.8"),
        (_redis(None), True, "192.0.2.8"),
        (_redis("::"), None, "192.0.2.8"),
        (_redis(_ANY, _ELSEWHERE, None), True, "192.0.2.8"),
        (_redis(_ANY) + _redis(_ANY, _ELSEWHERE), {config.port.redis: False, _ELSEWHERE: None}, "192.0.2.8"),
        (_redis(_ANY), True, "127.0.0.1"),
    ],
)
def test_what_is_not_known_changes_nothing(monkeypatch, ports, answer, host) -> None:
    event = SimpleNamespace(is_resolved=False)
    assert _audit(monkeypatch, ports, answer, [event], host) == (0, [])
    assert event.is_resolved is False


def test_a_redis_that_does_not_answer_is_logged(monkeypatch, caplog) -> None:
    _audit(monkeypatch, _redis(_ANY), None)
    assert "did not answer the check" in caplog.text


def test_the_hourly_audit_runs_it() -> None:
    source = (_ROOT / "services/security_posture_auditor.py").read_text(encoding="utf-8")
    assert "for audit in (audit_fleet_security_posture, audit_open_redis):" in source
