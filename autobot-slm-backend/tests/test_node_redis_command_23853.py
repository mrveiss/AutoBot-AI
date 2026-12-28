# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23853: the Tools page's Redis command goes to the configured port with the configured password.

The page used to send ``redis-cli <command>`` as a plain shell command, so it asked 6379 whatever the server's
port was, and a server with a password refused it.
"""

from __future__ import annotations

import asyncio
import importlib.util
import shlex
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

_SLM = Path(__file__).resolve().parents[1]
#: Not Redis's own default, so a command that names no port is seen.
_PORT = 6390
_SAMPLE = "stdin-only-sample-value"


def _load(name: str, path: Path):
    """The module at *path*, registered only while it loads: a dataclass looks its module up there."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


_auth_mod = _load("_redis_cli_auth_23853", _SLM / "services" / "redis_cli_auth.py")


def _load_route():
    """The route module, built while stand-ins hold the names of the modules it takes its helpers from.

    Importing them for real builds every route of ``api/services.py`` too, and at collection another test's mock may
    stand in for ``models.schemas``: no route can be built from that. The entries are put back as they were, and no
    others, so a shared module that is first imported here stays the one copy.
    """
    stand_ins = {
        "api.nodes_execution": {"_audit_execute_event": AsyncMock()},
        "api.services": {"_get_node_or_404": AsyncMock()},
        "models.database": {"EventSeverity": MagicMock(name="EventSeverity"), "Node": SimpleNamespace},
        "services.auth": {"require_permission": lambda _permission: lambda: None},
        "services.database": {"get_db": lambda: None},
        "services.redis_cli_auth": {
            "mask_redis_password": _auth_mod.mask_redis_password,
            "redis_cli_auth": _auth_mod.redis_cli_auth,
        },
    }
    before = {name: sys.modules.get(name) for name in stand_ins}
    try:
        sys.modules.update({name: SimpleNamespace(**names) for name, names in stand_ins.items()})
        return _load("_nodes_redis_cli_23853", _SLM / "api" / "nodes_redis_cli.py")
    finally:
        for name, module in before.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


_mod = _load_route()


@pytest.fixture
def world(monkeypatch):
    """The route with a recorded process, node lookup and audit; the credential module is the real one."""
    redis = SimpleNamespace(password=_SAMPLE, username=None)
    monkeypatch.setattr(_auth_mod, "ssot_config", SimpleNamespace(redis=redis, port=SimpleNamespace(redis=_PORT)))
    process = MagicMock(returncode=0)
    seen = SimpleNamespace(
        node=SimpleNamespace(node_id="n1", ip_address="192.0.2.10", ssh_user="deploy", ssh_port=2222),
        spawn=AsyncMock(return_value=process),
        answer=AsyncMock(return_value=(b"PONG\n", b"")),
        audit=AsyncMock(),
        process=process,
        local=False,
    )
    monkeypatch.setattr(_mod, "redis_cli_auth", _auth_mod.redis_cli_auth)
    monkeypatch.setattr(_mod, "is_local_ip", lambda _ip: seen.local)
    monkeypatch.setattr(_mod, "build_ssh_base_cmd", lambda host, user, port, _key: ["ssh", f"{user}@{host}:{port}"])
    monkeypatch.setattr(_mod, "_get_node_or_404", AsyncMock(return_value=seen.node))
    timeout = SimpleNamespace(subprocess=30.0)
    path = SimpleNamespace(ssh_key_path="/nonexistent")
    settings = SimpleNamespace(port=SimpleNamespace(redis=_PORT), timeout=timeout, path=path)
    monkeypatch.setattr(_mod, "config", settings)
    monkeypatch.setattr(_mod, "_audit_execute_event", seen.audit)
    monkeypatch.setattr(_mod, "communicate_or_kill", seen.answer)
    monkeypatch.setattr(_mod.asyncio, "create_subprocess_exec", seen.spawn)
    return seen


async def _run(command: str):
    body = _mod.NodeRedisCommandRequest(command=command)
    return await _mod.run_node_redis_command("n1", body, db=MagicMock(), current_user={"sub": "admin"})


@pytest.mark.asyncio
async def test_a_remote_command_names_the_configured_port_and_sends_the_password_on_stdin(world) -> None:
    answer = await _run("GET 'a b; id'")

    argv = world.spawn.await_args.args
    assert argv[:2] == ("ssh", "deploy@192.0.2.10:2222")
    assert f"redis-cli -p {_PORT} --user default " in argv[-1]
    assert shlex.split(argv[-1])[-2:] == ["GET", "a b; id"], "the node's shell must not read the argument"
    assert world.answer.await_args.kwargs["input"] == f"{_SAMPLE}\n".encode()
    assert _SAMPLE not in " ".join(argv)
    assert (answer.stdout, answer.success) == ("PONG\n", True)


@pytest.mark.asyncio
async def test_a_command_on_this_host_runs_without_ssh_or_shell(world) -> None:
    world.local = True
    await _run("-n 1 DBSIZE")

    assert world.spawn.await_args.args == (
        "/usr/bin/redis-cli", "-p", str(_PORT), "--user", "default", "--no-raw", "-n", "1", "DBSIZE",
    )  # fmt: skip
    assert world.spawn.await_args.kwargs["env"]["REDISCLI_AUTH"] == _SAMPLE
    assert world.answer.await_args.kwargs["input"] is None


@pytest.mark.asyncio
async def test_the_host_lookup_does_not_run_on_the_event_loop(world, monkeypatch) -> None:
    asked_on = []
    monkeypatch.setattr(_mod, "is_local_ip", lambda _ip: asked_on.append(threading.get_ident()) or False)
    await _run("PING")
    assert asked_on and threading.get_ident() not in asked_on


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        "-h 192.0.2.99 PING",
        "-p 1 PING",
        "--eval x",
        "-n 1 -h x PING",
        "-n 1",
        "-n \u0661 PING",
        " ",
        "GET 'a",
        "'SET key abc'",
        "monitor",
    ],
)
async def test_what_is_not_one_command_with_an_end_is_refused(world, command: str) -> None:
    with pytest.raises(HTTPException) as refused:
        await _run(command)
    assert refused.value.status_code == 400
    world.spawn.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        "BLPOP key 0",
        "-n 1 brpop a b 0.0",
        "BZPOPMIN key 0",
        "BZPOPMAX key -0",
        "BLMOVE a b LEFT RIGHT 0",
        "BRPOPLPUSH a b 0x0",
        "BLMPOP 0 1 key LEFT",
        "BZMPOP 0 1 key MIN",
        "XREAD BLOCK 0 STREAMS s $",
        "XREADGROUP GROUP g c COUNT 1 block 0 STREAMS s >",
        "WAIT 1 0",
        "WAITAOF 1 0 0",
    ],
)
async def test_a_command_that_may_wait_for_ever_is_refused(world, command: str) -> None:
    with pytest.raises(HTTPException) as refused:
        await _run(command)
    assert refused.value.status_code == 400
    world.spawn.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    ["BLPOP key 5", "BLPOP 0 0.5", "BLMPOP 2 1 key LEFT", "XREAD COUNT 5 STREAMS s 0", "WAIT 0 100", "LINDEX key 0"],
)
async def test_a_command_with_an_end_runs_although_a_0_stands_elsewhere(world, command: str) -> None:
    await _run(command)
    world.spawn.assert_awaited_once()


@pytest.mark.asyncio
async def test_the_audit_entry_names_the_command_without_its_arguments(world) -> None:
    await _run("-n 2 SET session-token abc")
    assert f"redis-cli -p {_PORT} SET" in world.audit.await_args.args
    assert "session-token" not in str(world.audit.await_args)


@pytest.mark.asyncio
async def test_a_failed_command_is_not_reported_as_an_answer(world) -> None:
    world.process.returncode = 255
    world.answer.return_value = (b"", b"ssh: connection refused")
    answer = await _run("PING")
    assert (answer.success, answer.exit_code, answer.stderr) == (False, 255, "ssh: connection refused")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("step", "fault", "code"),
    [("answer", asyncio.TimeoutError(), 504), ("spawn", FileNotFoundError("redis-cli"), 502)],
    ids=["no answer in time", "redis-cli is missing"],
)
async def test_a_command_that_does_not_finish_is_an_error_and_is_audited(world, step: str, fault, code: int) -> None:
    getattr(world, step).side_effect = fault
    with pytest.raises(HTTPException) as failed:
        await _run("PING")
    assert failed.value.status_code == code
    world.audit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("printed", "reason"),
    [
        ("(error) ERR unknown command 'FOO'\n", "ERR unknown command 'FOO'\n"),
        ("NOAUTH Authentication required.\n", "NOAUTH Authentication required.\n"),
    ],
    ids=["marked", "as INFO prints it"],
)
async def test_an_error_reply_is_a_failure_although_redis_cli_exits_0(world, printed: str, reason: str) -> None:
    world.answer.return_value = (printed.encode(), b"")
    answer = await _run("FOO")
    assert (answer.success, answer.stdout, answer.stderr) == (False, "", reason)
    assert world.audit.await_args.args[5] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "printed", ['"(error) stored text"\n', "OK\n", "JOB STARTED\n", "# Server\nredis_version:7\n", "(integer) 5\n"]
)
async def test_a_reply_that_is_no_error_stays_an_answer(world, printed: str) -> None:
    world.answer.return_value = (printed.encode(), b"")
    answer = await _run("GET key")
    assert (answer.success, answer.stdout) == (True, printed)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("configured", "printed"),
    [(_SAMPLE, _SAMPLE), ('q"b\\s \u00e9\t\x01', r"q\"b\\s \xc3\xa9\t\x01")],
    ids=["plain", "escaped by redis-cli"],
)
async def test_the_configured_password_is_masked_in_the_answer(world, monkeypatch, configured, printed) -> None:
    monkeypatch.setattr(_auth_mod.ssot_config.redis, "password", configured)
    world.answer.return_value = (f'1) "requirepass"\n2) "{printed}"\n'.encode(), b"")
    answer = await _run("CONFIG GET requirepass")
    assert (answer.success, answer.stdout) == (True, '1) "requirepass"\n2) "***"\n')


@pytest.mark.asyncio
async def test_an_error_is_seen_before_the_password_is_masked(world, monkeypatch) -> None:
    monkeypatch.setattr(_auth_mod.ssot_config.redis, "password", "NOAUTH")
    world.answer.return_value = (b"NOAUTH Authentication required.\n", b"")
    answer = await _run("INFO")
    assert (answer.success, answer.stderr) == (False, "*** Authentication required.\n")
