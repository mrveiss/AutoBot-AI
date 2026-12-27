# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A Redis that answers other machines without a password is reported until it does not (#17551)."""

import asyncio
import socket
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


async def _ask(answer: bytes, tls: ssl.SSLContext | None = None) -> bool | None:
    """Ask a stand-in server that gives *answer*."""
    asked = []

    async def serve(reader, writer):
        asked.append(await reader.readline())
        writer.write(answer)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0, ssl=tls)
    port = server.sockets[0].getsockname()[1]
    result = await check.answers_without_password("127.0.0.1", port)
    server.close()
    assert b"PING\r\n" in asked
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
        (b"+PONGarbage\r\n", None),
        (b"+PONG", None),
        (b"-NOAUTHENTICATION\r\n", None),
        (b"-NOAUTH Authentication req", None),
        (b"", None),
    ],
)
def test_the_answer_says_whether_a_password_was_needed(answer, is_open) -> None:
    assert asyncio.run(_ask(answer)) is is_open


def test_a_port_where_nothing_listens_is_told_apart_from_no_answer() -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))  # bound, but it does not listen
        with pytest.raises(ConnectionRefusedError):
            asyncio.run(check.answers_without_password(*taken.getsockname()))


@pytest.mark.parametrize(("answer", "is_open"), [(b"+PONG\r\n", True), (b"-NOAUTH x\r\n", False)])
def test_a_redis_that_only_speaks_tls_is_asked_too(tmp_path, answer, is_open) -> None:
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    command = "openssl req -x509 -newkey rsa:2048 -nodes -subj /CN=stand-in -keyout".split()
    subprocess.run([*command, str(key), "-out", str(cert)], check=True, capture_output=True)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(cert, key)
    assert asyncio.run(_ask(answer, context)) is is_open


_REFUSED = "refused"


def _audit(monkeypatch, ports, answers, events=(), host="192.0.2.8"):
    """Run the check on one node; *answers* is what its Redis says, per port or on every port."""
    sessions = []

    async def ask(asked_host, port):
        assert asked_host == host
        assert len(sessions) == 1 and sessions[0].closed_here, "no session is open while a node is asked"
        answer = answers[port] if isinstance(answers, dict) else answers
        if answer == _REFUSED:
            raise ConnectionRefusedError
        return answer

    @asynccontextmanager
    async def session():
        node = SimpleNamespace(node_id="db", ip_address=host, listening_ports=ports)
        first = [] if sessions else [FakeResult([node])]
        db = FakeAsyncSession(results=first, default_result=list(events))
        db.closed_here = False
        sessions.append(db)
        yield db
        db.closed_here = True

    monkeypatch.setattr(check, "answers_without_password", ask)
    count = asyncio.run(check.record_open_redis(session, lambda address: address not in (None, "127.0.0.1")))
    return count, [event for recorded in sessions[1:] for event in recorded.added]


def _redis(address, port=None, process="redis-server"):
    return [{"port": port or config.port.redis, "address": address, "process": process}]


def _event(port=None):
    """An unresolved event about *port* of the node."""
    port = port or config.port.redis
    return SimpleNamespace(
        target_node_id="db", raw_data={"port": port}, is_resolved=False, resolved_at=None, resolution_notes=None
    )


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


def test_every_open_port_has_its_own_event(monkeypatch) -> None:
    ports, known = _redis(_ANY) + _redis(_ANY, _ELSEWHERE), _event()
    count, (event,) = _audit(monkeypatch, ports, True, [known])
    assert (count, event.raw_data["port"], known.is_resolved) == (1, _ELSEWHERE, False)


@pytest.mark.parametrize(
    ("ports", "answer"),
    [
        (_redis("192.0.2.8"), False),
        (_redis("127.0.0.1"), _REFUSED),
        (_redis("127.0.0.1"), False),
        ([], _REFUSED),
        (_redis(_ANY, 22, "sshd"), _REFUSED),
        (_redis(_ANY, process=None) + _redis(_ANY, 22, None), False),
    ],
)
def test_an_event_closes_when_its_port_asks_for_a_password_or_refuses(monkeypatch, ports, answer) -> None:
    event = _event()
    assert _audit(monkeypatch, ports, answer, [event]) == (0, [])
    assert event.is_resolved is True and event.resolved_at and event.resolution_notes


@pytest.mark.parametrize(
    ("ports", "answers"),
    [
        (_redis("127.0.0.1", _ELSEWHERE), {_ELSEWHERE: True}),  # an old report, from before it was opened again
        (_redis(_ANY, process=None), {config.port.redis: False, _ELSEWHERE: True}),
        ([], {_ELSEWHERE: True}),
        ([], {_ELSEWHERE: None}),
        (_redis(_ANY, _ELSEWHERE), {_ELSEWHERE: _REFUSED}),
    ],
)
def test_no_report_closes_an_event_whose_own_port_was_not_seen_closed(monkeypatch, ports, answers) -> None:
    event = _event(_ELSEWHERE)
    assert _audit(monkeypatch, ports, answers, [event]) == (0, [])
    assert event.is_resolved is False


@pytest.mark.parametrize(
    ("ports", "host", "reason"),
    [
        ([], "192.0.2.8", "has reported no ports"),
        (None, "192.0.2.8", "has reported no ports"),
        (_redis(None), "192.0.2.8", "without its address"),
        (_redis(_ANY, _ELSEWHERE, None), "192.0.2.8", "without a process name"),
        (_redis(_ANY), "127.0.0.1", "no address that other machines use"),
    ],
)
def test_what_cannot_be_asked_is_logged_with_its_reason(monkeypatch, caplog, ports, host, reason) -> None:
    caplog.set_level("INFO")
    assert _audit(monkeypatch, ports, {}, host=host) == (0, [])
    assert reason in caplog.text


def test_a_redis_that_does_not_answer_is_logged(monkeypatch, caplog) -> None:
    assert _audit(monkeypatch, _redis(_ANY), None) == (0, [])
    assert "did not answer the check" in caplog.text


_NAMELESS = {"address": _ANY, "process": None}  # what the agent reports when it has to use netstat


def test_the_default_port_is_asked_beside_a_configured_one(monkeypatch) -> None:
    with monkeypatch.context() as other_port:
        other_port.setattr(check, "config", SimpleNamespace(port=SimpleNamespace(redis=_ELSEWHERE), tls=config.tls))
        ports = [{"port": port, **_NAMELESS} for port in (check._DEFAULT_PORT, _ELSEWHERE, 22)]
        count, events = _audit(other_port, ports, True)
    assert (count, {event.raw_data["port"] for event in events}) == (2, {check._DEFAULT_PORT, _ELSEWHERE})


@pytest.mark.parametrize("port", [65536, 0, -1, None, "redis"])
def test_a_reported_port_that_cannot_exist_is_not_asked(monkeypatch, port) -> None:
    ports = [{"port": port, "address": _ANY, "process": "redis-server"}, *_redis(_ANY)]
    count, (event,) = _audit(monkeypatch, ports, {config.port.redis: True})
    assert (count, event.raw_data["port"]) == (1, config.port.redis)


def test_an_error_at_one_node_does_not_end_the_check_of_the_others(monkeypatch, caplog) -> None:
    nodes = [SimpleNamespace(node_id=n, ip_address=f"host-{n}", listening_ports=_redis(_ANY)) for n in ("bad", "good")]
    recorded = FakeAsyncSession(default_result=[])
    sessions = iter([FakeAsyncSession(results=[FakeResult(nodes)], default_result=[]), recorded])

    async def ask(host, _port):
        if host == "host-bad":
            raise OverflowError("unexpected")
        return True

    @asynccontextmanager
    async def session():
        yield next(sessions)

    monkeypatch.setattr(check, "answers_without_password", ask)
    assert asyncio.run(check.record_open_redis(session, lambda _address: True)) == 1
    assert [event.target_node_id for event in recorded.added] == ["good"]
    assert "Redis check of node bad failed" in caplog.text


@pytest.mark.parametrize("raw_data", [{"port": [6379]}, {"port": "x"}, {"port": 65536}, {"port": True}, ["port"], None])
def test_an_event_that_names_no_real_port_is_skipped(monkeypatch, raw_data) -> None:
    made_by_hand = _event()
    made_by_hand.raw_data = raw_data
    count, (event,) = _audit(monkeypatch, _redis(_ANY), True, [made_by_hand])
    assert (count, event.raw_data["port"], made_by_hand.is_resolved) == (1, config.port.redis, False)


@pytest.mark.parametrize("fails_at", ["execute", "commit"])
def test_a_finding_that_cannot_be_recorded_does_not_undo_the_others(monkeypatch, caplog, fails_at) -> None:
    nodes = [SimpleNamespace(node_id=n, ip_address=n, listening_ports=_redis(_ANY)) for n in ("one", "two", "three")]
    committed, opened = [], []

    @asynccontextmanager
    async def session():
        db = FakeAsyncSession(results=[] if opened else [FakeResult(nodes)], default_result=[])
        opened.append(db)
        is_second_finding = len(opened) == 3
        if is_second_finding and fails_at == "execute":
            db.execute = _database_is_gone
        yield db
        if is_second_finding:
            await _database_is_gone()
        committed.extend(event.target_node_id for event in db.added)

    async def ask(_host, _port):
        return True

    monkeypatch.setattr(check, "answers_without_password", ask)
    assert asyncio.run(check.record_open_redis(session, lambda _address: True)) == 2
    assert committed == ["one", "three"]
    assert "of node two was not recorded" in caplog.text


async def _database_is_gone(*_args, **_kwargs):
    raise RuntimeError("connection lost")


@pytest.mark.parametrize("answer", [False, _REFUSED, None])
def test_a_redis_on_an_address_the_manager_does_not_know_keeps_its_event(monkeypatch, caplog, answer) -> None:
    event = _event()
    assert _audit(monkeypatch, _redis("192.0.2.9"), answer, [event]) == (0, [])
    assert event.is_resolved is False, "the listener on the other address was not asked"
    assert "not the node's own" in caplog.text


def test_a_reported_address_is_not_asked_when_it_is_not_the_nodes_own(monkeypatch, caplog) -> None:
    assert _audit(monkeypatch, _redis("198.51.100.7"), {}) == (0, [])
    assert "failed" not in caplog.text, "no port of the node was asked instead either"
    assert "not the node's own" in caplog.text


def test_a_protected_listener_does_not_hide_another_one_on_the_same_port(monkeypatch) -> None:
    both, event = _redis("192.0.2.8") + _redis("192.0.2.9"), _event()
    assert _audit(monkeypatch, both, False, [event]) == (0, [])
    assert event.is_resolved is False
    assert _audit(monkeypatch, both, True)[0] == 1, "one open listener is enough"


@pytest.mark.parametrize("address", ["*", "::", "0.0.0.0%eth0", "::ffff:192.0.2.8", "192.0.2.8"])  # nosec B104
def test_every_spelling_of_the_nodes_own_address_is_asked(monkeypatch, address) -> None:
    assert _audit(monkeypatch, _redis(address), True)[0] == 1


def _fleet(monkeypatch, ports_of, ask):
    """Run the check on several nodes, each at an address that is its name; returns the recorded node and port."""
    nodes = [SimpleNamespace(node_id=n, ip_address=n, listening_ports=ports) for n, ports in ports_of.items()]
    recorded, opened = [], []

    @asynccontextmanager
    async def session():
        db = FakeAsyncSession(results=[] if opened else [FakeResult(nodes)], default_result=[])
        opened.append(db)
        yield db
        recorded.extend((event.target_node_id, event.raw_data["port"]) for event in db.added)

    async def ask_with_record(host, port):
        return await ask(host, port, recorded)

    monkeypatch.setattr(check, "answers_without_password", ask_with_record)
    asyncio.run(check.record_open_redis(session, lambda _address: True))
    return recorded


def test_a_node_with_a_long_list_of_silent_ports_ends_in_time_and_keeps_what_it_found(monkeypatch, caplog) -> None:
    monkeypatch.setattr(check, "_NODE_LIMIT_S", 0.2)
    silent = [entry for port in range(7001, 8001) for entry in _redis(_ANY, port)]

    async def ask(_host, port, _recorded):
        if port != config.port.redis:
            await asyncio.Event().wait()  # never answers
        return True

    assert _fleet(monkeypatch, {"slow": silent + _redis(_ANY)}, ask) == [("slow", config.port.redis)]
    assert "ran out of time, 1000 port(s) not looked at" in caplog.text


def test_a_finding_is_recorded_while_another_node_is_still_being_asked(monkeypatch) -> None:
    async def ask(host, _port, recorded):
        if host == "slow":
            async with asyncio.timeout(10):
                while not recorded:
                    await asyncio.sleep(0)
        return True

    port = config.port.redis
    found = _fleet(monkeypatch, {"slow": _redis(_ANY), "quick": _redis(_ANY)}, ask)
    assert found == [("quick", port), ("slow", port)]


def test_ports_of_events_and_known_redis_ports_are_asked_first() -> None:
    target = check.NodeRedisPorts("db", "192.0.2.8", {1, config.port.redis, 9000}, set(), {9001})
    assert target.in_order() == [9001, config.port.redis, 1, 9000]
