# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tools of the three worker-run bridges, called with their arguments through the real worker entrypoint (#24191).

The bridges, the dispatcher, the client mapping and the handlers are real. Replaced: the subprocess pipe, the
account lookup and audit store, Redis, the browser, and the screen capture.
"""

from __future__ import annotations

import asyncio
import base64
import importlib
import json
import os
import subprocess  # nosec B404  # runs this interpreter with a fixed script
import sys
import tempfile
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import fakeredis
import pytest

from api.vnc_host_target import DESKTOP_VM_HOST_ID
from autobot_shared.auth.mcp_tool_permissions import required_permission
from services import mcp_isolated_runtime
from services.mcp_bridge_workers import worker_entrypoint
from services.mcp_dispatch import MCPDispatcher
from services.mcp_isolated_runtime import IsolatedBridgeClient
from services.mcp_isolation_config import IsolationMode, policy_for, resolve_mode
from services.vnc_observations import add_observation
from services.worker_call_context import read_call_context, sent_call_context

browser = importlib.import_module("api.browser_mcp")
control_lock = importlib.import_module("api.desktop_control_lock")
filesystem = importlib.import_module("api.filesystem_mcp")
vnc = importlib.import_module("api.vnc_mcp")
vnc_context = importlib.import_module("api.vnc_mcp_context")
vnc_proxy = importlib.import_module("api.vnc_proxy")

BRIDGES = {"browser_mcp": browser, "filesystem_mcp": filesystem, "vnc_mcp": vnc}
CHAT_USER = "11111111-1111-1111-1111-111111111111"
ADMIN = {"role": "admin"}
PNG = b"not really a png"


@pytest.fixture(autouse=True)
def _no_run_token_check(monkeypatch):
    monkeypatch.setattr(worker_entrypoint, "_JWT_ENFORCE", False)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(filesystem, "ALLOWED_DIRECTORIES", [f"{tmp_path}/"])
    (tmp_path / "note.txt").write_text("hello", encoding="utf-8")
    return tmp_path


@pytest.fixture
def screen(tmp_path, monkeypatch):
    async def _capture(path: str) -> bool:
        await asyncio.to_thread(Path(path).write_bytes, PNG)
        return True

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(vnc, "_capture_desktop_png", _capture)


@pytest.fixture
def page(monkeypatch):
    """The browser service is replaced; the rate limiter is the bridge's own, over the backend's Redis."""
    server = fakeredis.FakeServer()
    lookup = AsyncMock(side_effect=lambda **_kwargs: fakeredis.FakeAsyncRedis(server=server, decode_responses=True))
    monkeypatch.setattr("autobot_shared.rate_limiter.get_async_redis_client", lookup)
    sent = AsyncMock(return_value={"title": "a page"})
    monkeypatch.setattr(browser, "send_to_browser_vm", sent)
    return sent


@pytest.fixture
def store(monkeypatch):
    """One Redis server; each lookup gets its own client, as two processes would."""
    server = fakeredis.FakeServer()
    lookup = AsyncMock(side_effect=lambda **_kwargs: fakeredis.FakeAsyncRedis(server=server))
    monkeypatch.setattr("services.vnc_observations.get_async_redis_client", lookup)
    monkeypatch.setattr(control_lock, "get_async_redis_client", lookup)
    return lookup


def _client(bridge: str) -> IsolatedBridgeClient:
    client = IsolatedBridgeClient(bridge, policy_for(bridge))

    async def _pipe(request: dict, timeout: float) -> dict:
        sent = json.loads(json.dumps({"id": 1, **request}))
        return json.loads(json.dumps(await worker_entrypoint._handle_request(BRIDGES[bridge], sent)))

    client._ensure_alive = AsyncMock()
    client._raw_request = _pipe
    return client


@contextmanager
def _worker_of(bridge: str, *, held_now: str = "admin"):
    registry = MagicMock(get_or_create=AsyncMock(return_value=_client(bridge)))
    with (
        patch("services.mcp_isolated_runtime.get_isolated_registry", return_value=registry),
        patch("auth_middleware.get_auth_middleware", return_value=SimpleNamespace(enable_auth=True), create=True),
        patch("services.mcp_admin_access.current_role_of", AsyncMock(return_value=held_now)),
        patch("services.audit.audit.record_committed", AsyncMock(return_value=True)),
    ):
        yield


async def _dispatch(bridge: str, tool: str, arguments: dict, *, user_id: str | None = CHAT_USER) -> dict:
    dispatcher = MCPDispatcher()
    dispatcher._ensure_cache_fresh = AsyncMock()
    entry = {"bridge": bridge, "endpoint": "/unused", "required_permission": required_permission(tool).value}
    dispatcher._tool_cache = {tool: entry}
    return await dispatcher.dispatch(tool, arguments, role="admin", user_id=user_id)


@pytest.mark.parametrize("bridge", sorted(BRIDGES))
def test_the_three_bridges_run_in_a_worker_by_default(bridge, monkeypatch) -> None:
    monkeypatch.delenv(f"MCP_ISOLATION_MODE_{bridge.upper()}", raising=False)

    assert resolve_mode(bridge) is IsolationMode.SUBPROCESS


@pytest.mark.asyncio
async def test_filesystem_tools_with_and_without_a_parameter(root) -> None:
    listed = await worker_entrypoint._invoke_tool(filesystem, "list_allowed_directories", {}, ADMIN)
    read = await worker_entrypoint._invoke_tool(filesystem, "read_text_file", {"path": f"{root}/note.txt"}, ADMIN)

    assert listed["allowed_directories"] == [f"{root}/"]
    assert read["content"] == "hello"


@pytest.mark.asyncio
async def test_a_browser_tool_reaches_its_handler_with_its_arguments(page) -> None:
    result = await worker_entrypoint._invoke_tool(browser, "browser_state", {"session_id": "s-1"}, ADMIN)

    assert result["result"] == {"title": "a page"}
    assert page.await_args.kwargs["session_id"] == "s-1"


@pytest.mark.asyncio
async def test_a_chat_still_may_not_use_the_browser(page) -> None:
    with _worker_of("browser_mcp"):
        result = await _dispatch("browser_mcp", "browser_state", {})

    assert not result["success"]
    page.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_desktop_tool_without_a_parameter_runs_through_the_dispatcher(screen) -> None:
    with _worker_of("vnc_mcp"):
        result = await _dispatch("vnc_mcp", "desktop_screenshot", {})

    assert result["success"], result
    assert base64.b64decode(result["result"]["image_data"]) == PNG


async def _observe(vnc_type: str = "desktop") -> dict:
    return await _dispatch("vnc_mcp", "observe_vnc_activity", {"vnc_type": vnc_type, "duration_seconds": 60})


@pytest.mark.asyncio
async def test_what_the_route_records_reaches_the_tool_without_address_or_user(store) -> None:
    data = {"status": "connected", "user": "alice", "x": "y"}
    await vnc.record_vnc_observation("desktop", {"type": "connection", "data": data})

    with _worker_of("vnc_mcp"):
        result = await _observe()

    assert result["success"], result
    (seen,) = result["result"]["observations"]
    assert sorted(seen) == ["status", "timestamp", "type"]
    assert (seen["type"], seen["status"]) == ("connection", "connected")


@pytest.mark.asyncio
async def test_the_write_helper_caps_a_field_and_refuses_an_item_without_a_type(store) -> None:
    await add_observation("browser", {"type": "t" * 500, "data": {"endpoint": "somewhere"}})

    (seen,) = await vnc_context.recent_observations("browser")
    assert len(seen["type"]) == 64 and "endpoint" not in seen
    with pytest.raises(ValueError):
        await add_observation("browser", {"data": {"status": "x"}})


@pytest.mark.asyncio
async def test_a_failed_record_does_not_reach_the_desktop_connection(monkeypatch) -> None:
    monkeypatch.setattr(vnc_proxy, "get_http_client", MagicMock(side_effect=RuntimeError("down")))

    await vnc_proxy.record_observation("desktop", "connection", {"status": "connected"})


@pytest.mark.asyncio
async def test_observations_the_backend_cannot_read_are_an_error_not_an_empty_list(store) -> None:
    store.side_effect = RuntimeError("down")

    with _worker_of("vnc_mcp"):
        result = await _observe()

    assert result["result"]["success"] is False
    assert result["result"]["message"] == "VNC observations could not be read"


@pytest.mark.asyncio
async def test_a_worker_reads_no_store_of_its_own(store) -> None:
    await add_observation("desktop", {"type": "connection"})

    with sent_call_context({}):
        assert await control_lock.is_human_active("default") is True
        answer = await vnc.observe_vnc_activity_mcp(vnc.VNCObservationRequest(vnc_type="desktop"))

    assert answer["success"] is False


@pytest.mark.asyncio
async def test_a_persons_lock_is_sent_and_mutes_input(store) -> None:
    await control_lock.acquire_human_control(DESKTOP_VM_HOST_ID, "alice")

    sent = await read_call_context("vnc_mcp", "desktop_mouse_click", {"session_id": "another-host"})

    with sent_call_context(sent):
        assert await control_lock.is_human_active(DESKTOP_VM_HOST_ID) is True
        assert await control_lock.is_human_active("another-host") is True  # not sent: fails closed
    assert await control_lock.is_human_active("another-host") is False


@pytest.mark.asyncio
async def test_the_browser_context_keeps_the_vnc_state_when_observations_fail(monkeypatch) -> None:
    probe = AsyncMock(return_value={"accessible": True, "status": 200, "endpoint": "somewhere"})
    monkeypatch.setattr(vnc_context, "probe_vnc_status", probe)
    monkeypatch.setattr(vnc_context, "recent_observations", AsyncMock(side_effect=RuntimeError("down")))

    state = await vnc_context.browser_vnc_state()

    assert state["accessible"] is True and "endpoint" not in state
    assert state["recent_observations_error"] == "VNC observations could not be read"


@pytest.mark.asyncio
async def test_a_real_vnc_worker_needs_no_redis_setting(store, tmp_path) -> None:
    """The worker answers with the lock the backend read, from the environment it is really given."""
    await control_lock.acquire_human_control(DESKTOP_VM_HOST_ID, "alice")
    client = IsolatedBridgeClient("vnc_mcp", policy_for("vnc_mcp"))
    env = client._build_worker_env()
    assert not [name for name in env if "REDIS" in name]
    env["AUTOBOT_BASE_DIR"] = str(tmp_path)
    client._build_worker_env = lambda: env
    try:
        result = await client.call_tool(
            "desktop_control_status",
            {},
            timeout=90,
            caller=ADMIN,
            call_context=partial(read_call_context, "vnc_mcp", "desktop_control_status", {}),
        )
    finally:
        await client.stop()

    assert result["success"], result
    assert (result["result"]["human_active"], result["result"]["owner"]) == (True, "alice")


@pytest.mark.asyncio
async def test_an_invalid_argument_is_named_and_its_value_is_not_repeated(store) -> None:
    with _worker_of("vnc_mcp"):
        result = await _dispatch("vnc_mcp", "observe_vnc_activity", {"duration_seconds": "private-value"})

    assert not result["success"]
    assert result["result"] == "invalid arguments for observe_vnc_activity: duration_seconds"


@pytest.mark.parametrize(
    "caller",
    [None, {}, {"role": None}, {"role": "user"}, {"role": "nobody"}, "admin"],
)
@pytest.mark.parametrize(
    "bridge,tool",
    [("browser_mcp", "browser_state"), ("filesystem_mcp", "read_text_file"), ("vnc_mcp", "desktop_screenshot")],
)
@pytest.mark.asyncio
async def test_the_worker_refuses_a_missing_or_unfit_caller(bridge, tool, caller) -> None:
    with pytest.raises(worker_entrypoint.CallerRefusedError):
        await worker_entrypoint._invoke_tool(BRIDGES[bridge], tool, {}, caller)


@pytest.mark.asyncio
async def test_a_caller_named_in_the_arguments_counts_for_nothing(root) -> None:
    params = {"tool": "read_text_file", "arguments": {"path": f"{root}/note.txt", "caller": ADMIN}}

    response = await worker_entrypoint._handle_request(filesystem, {"id": 1, "method": "call", "params": params})

    assert response["error"]["message"] == "read_text_file: no caller who may use this tool"


@pytest.mark.parametrize("user_id,held_now", [(None, "admin"), (CHAT_USER, "user"), (CHAT_USER, None)])
@pytest.mark.asyncio
async def test_the_dispatcher_refuses_a_caller_who_may_not_use_the_tool(screen, user_id, held_now) -> None:
    with _worker_of("vnc_mcp", held_now=held_now):
        result = await _dispatch("vnc_mcp", "desktop_screenshot", {}, user_id=user_id)

    assert not result["success"]
    assert "denied" in result["result"]


async def _browse(client: IsolatedBridgeClient, *, context: bool = True) -> dict:
    read = partial(read_call_context, "browser_mcp", "browser_state", {}) if context else None
    return await client.call_tool("browser_state", {}, caller=ADMIN, call_context=read)


@pytest.mark.asyncio
async def test_the_backend_takes_the_browser_slot_and_the_worker_obeys_it(page, monkeypatch) -> None:
    monkeypatch.setattr(browser, "MAX_REQUESTS_PER_MINUTE", 1)
    client = _client("browser_mcp")

    first, second = await _browse(client), await _browse(client)

    assert first["success"], first
    assert not second["success"] and "429" in second["result"]
    page.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_browser_call_that_carries_no_verdict_is_refused(page) -> None:
    result = await _browse(_client("browser_mcp"), context=False)
    with sent_call_context({}):
        assert await browser._rate_limiter.acquire_window("global", 60, 60) is False

    assert not result["success"] and "429" in result["result"]
    page.assert_not_awaited()


@pytest.mark.asyncio
async def test_every_browser_tool_has_its_slot_taken_in_the_backend() -> None:
    context = importlib.import_module("api.browser_mcp_context")

    listed = {tool.name for tool in await browser.get_browser_mcp_tools()}

    assert listed == set(context.BROWSER_RATE_LIMITED_TOOLS)


@pytest.mark.asyncio
async def test_a_lock_taken_while_the_worker_starts_refuses_the_action(store, monkeypatch) -> None:
    typed = MagicMock(return_value={"status": "success"})
    monkeypatch.setattr(vnc, "_run_xdotool_cmd", typed)
    client = _client("vnc_mcp")
    client._fresh = True  # a worker that has not answered yet
    worker = client._raw_request
    methods = []

    async def _slow_start(request: dict, timeout: float) -> dict:
        methods.append(request["method"])
        if len(methods) == 1:  # the person takes control while the new worker is still loading
            await control_lock.acquire_human_control(DESKTOP_VM_HOST_ID, "alice")
        return await worker(request, timeout)

    client._raw_request = _slow_start
    result = await client.call_tool(
        "desktop_mouse_click",
        {"x": 1, "y": 1},
        caller=ADMIN,
        call_context=partial(read_call_context, "vnc_mcp", "desktop_mouse_click", {}),
    )

    assert methods == ["ping", "call"]
    assert result["success"], result
    assert result["result"]["muted"] is True
    typed.assert_not_called()


@pytest.mark.asyncio
async def test_a_context_that_is_not_read_in_time_sends_nothing(store, monkeypatch) -> None:
    async def _never() -> dict:
        await asyncio.Event().wait()

    monkeypatch.setattr(mcp_isolated_runtime, "_CALL_CONTEXT_TIMEOUT_S", 0.05)

    result = await _client("vnc_mcp").call_tool("desktop_control_status", {}, caller=ADMIN, call_context=_never)

    assert result["result"]["human_active"] is True


def test_a_process_that_only_dispatches_still_reads_a_context() -> None:
    """A new interpreter, as `python -m acp` is: nothing has imported the bridge or its context module."""
    script = """
import asyncio, json, sys
from unittest.mock import AsyncMock
import services.mcp_dispatch
from services.worker_call_context import read_call_context
assert "api.vnc_mcp_context" not in sys.modules
import fakeredis, api.desktop_control_lock as lock
lock.get_async_redis_client = AsyncMock(return_value=fakeredis.FakeAsyncRedis())
print(json.dumps(asyncio.run(read_call_context("vnc_mcp", "desktop_control_status", {}))))
"""
    backend = Path(__file__).resolve().parents[1]

    run = subprocess.run(  # nosec B603  # this interpreter, a fixed script
        [sys.executable, "-c", script],
        cwd=backend,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        # the two roots a worker is given; pytest's own path holds folders that shadow the standard library
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(backend), str(backend.parent)])},
    )

    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout.strip().splitlines()[-1])
