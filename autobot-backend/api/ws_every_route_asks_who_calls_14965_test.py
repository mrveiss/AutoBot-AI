# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every WebSocket route of the backend refuses a caller without a login, or is public by name (#14965).

Each route is opened for real, with nothing presented, on the router its module ships. What counts is how the socket
ends, so a check that is imported and never called does not pass. A module with a new socket has to be named in
``_MODULES``, and a new route in a module already named there is opened by itself.
"""

from __future__ import annotations

import ast
import asyncio
import importlib
import importlib.util
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import APIRouter, FastAPI, WebSocket
from fastapi.exceptions import WebSocketRequestValidationError
from fastapi.routing import APIWebSocketRoute

from autobot_shared.testfile_names import is_test_filename

_REPO = Path(__file__).resolve().parents[2]
_BACKEND = "autobot-backend"
_LOGIN_REFUSED = frozenset({1008, 4001})
_GIVE_UP_AFTER = 20
_ADDS_A_SOCKET = frozenset({"websocket", "websocket_route", "add_api_websocket_route", "add_websocket_route"})

#: Module -> how many sockets it opens.
_MODULES = {
    "api.advanced_control": 2,
    "api.analytics": 2,
    "api.analytics_quality": 1,
    "api.intelligent_agent": 1,
    "api.knowledge_research_ws": 1,
    "api.live_events": 1,
    "api.logs": 1,
    "api.long_running_operations": 1,
    "api.monitoring": 1,
    "api.overseer_handlers": 1,
    "api.presence_ws": 1,
    "api.process_management": 1,
    "api.startup": 1,
    "api.task_workspace_ws": 1,
    "api.terminal": 2,
    "api.transcripts": 1,
    "api.vnc_proxy": 1,
    "api.voice_stream": 1,
    "api.websockets": 2,
    "services.workflow_automation.routes": 1,
}

#: Open to a caller without a login, each with the reason.
_PUBLIC = {
    ("api.startup", "/ws"): "shows how far the start has come, before anyone can log in; its page twin is public too",
}

#: Module -> how many sockets it builds on a router that no registry mounts, so nobody can reach them. None today.
_NOT_MOUNTED: dict[str, int] = {}


def _sockets_in(source: str) -> int:
    """How many calls in *source* add a WebSocket route to a router."""
    return sum(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _ADDS_A_SOCKET
        for node in ast.walk(ast.parse(source))
    )


def _tracked_backend_files() -> list[str]:
    """Loaded by path: ``autobot-backend/tools`` shadows the top-level ``tools`` package."""
    spec = importlib.util.spec_from_file_location("_scan_helpers_14965", _REPO / "tools" / "lint" / "_scan_helpers.py")
    helpers = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helpers)
    return helpers.tracked_paths(_REPO, _BACKEND)


def _modules_with_sockets() -> dict[str, int]:
    found = {}
    for rel in _tracked_backend_files():
        if not rel.endswith(".py") or is_test_filename(rel, include_js=False) or "/tests/" in rel:
            continue
        source = (_REPO / rel).read_text(encoding="utf-8")
        if "websocket" in source and (count := _sockets_in(source)):
            found[rel.removeprefix(f"{_BACKEND}/").removesuffix(".py").replace("/", ".")] = count
    return found


def _socket_routes(router: APIRouter) -> list[APIWebSocketRoute]:
    return [route for route in router.routes if isinstance(route, APIWebSocketRoute)]


def _handshake(route: APIWebSocketRoute) -> dict:
    """A connection to *route* that presents nothing, with a value for each path and query parameter."""
    path = re.sub(r"\{[^}]+\}", "1", route.path)
    query = "&".join(f"{param.alias}=1" for param in route.dependant.query_params)
    return {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "scheme": "ws",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": query.encode(),
        "headers": [(b"host", b"testserver")],
        "subprotocols": [],
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
    }


async def _answers(route: APIWebSocketRoute) -> list[dict]:
    """What the server sent, in order, to a caller with no credential that opened *route*.

    The route is mounted alone, so no other route with a matching path can answer for it. The caller leaves right
    after connecting. A route that let it in sees that and ends, or is stopped here.
    """
    alone = APIRouter()
    alone.routes.append(route)
    app = FastAPI()
    app.include_router(alone)

    @app.exception_handler(WebSocketRequestValidationError)
    async def not_a_refusal(_socket: WebSocket, exc: WebSocketRequestValidationError) -> None:
        raise AssertionError(f"{route.path} was not called with the parameters it needs: {exc}")

    incoming = [{"type": "websocket.disconnect", "code": 1000}, {"type": "websocket.connect"}]
    sent: list[dict] = []

    async def receive() -> dict:
        return incoming.pop() if len(incoming) > 1 else incoming[0]

    async def send(message: dict) -> None:
        sent.append(message)

    try:
        await asyncio.wait_for(app(_handshake(route), receive, send), timeout=_GIVE_UP_AFTER)
    except asyncio.TimeoutError:
        pass  # still busy with a caller that never said who it is: there is no close among the answers
    return sent


def _is_a_refusal(answers: list[dict]) -> bool:
    """Whether *answers* are a close with a login code and nothing else but an accept, so no data went out first."""
    *before, last = answers or [{"type": "nothing"}]
    accepted_at_most = all(message["type"] == "websocket.accept" for message in before)
    return accepted_at_most and last["type"] == "websocket.close" and last.get("code") in _LOGIN_REFUSED


@pytest.fixture(autouse=True)
def asked(monkeypatch) -> AsyncMock:
    """Nobody is signed in, and this says whether a route asked. The backend's test set-up would answer with an admin.

    The switches that open a socket without a login on a developer's machine are off.
    """
    who = AsyncMock(return_value=None)
    monkeypatch.setattr("auth_middleware.resolve_human_user", who)
    monkeypatch.setattr("auth_middleware.authenticate_websocket", who)
    monkeypatch.delenv("AUTOBOT_REQUIRE_WS_AUTH", raising=False)
    monkeypatch.setattr("api.live_events._auth_required", lambda: True)
    # Built before the route asks who calls, and no business of this test.
    monkeypatch.setattr("services.workflow_automation.routes.get_workflow_manager", MagicMock())
    return who


async def _refused_for_want_of_a_login(route: APIWebSocketRoute, asked: AsyncMock) -> bool:
    """Whether the socket was closed with a login code after the route asked who calls.

    The code alone is not enough: a route may close with the same one because it does not know the id it was given.
    """
    asked.reset_mock()
    return _is_a_refusal(await _answers(route)) and asked.await_count > 0


def test_every_module_that_opens_a_socket_is_named_here() -> None:
    assert _modules_with_sockets() == {**_MODULES, **_NOT_MOUNTED}


def test_a_module_that_is_not_mounted_is_in_no_registry() -> None:
    registry = _REPO / _BACKEND / "initialization" / "router_registry"
    sources = "\n".join(path.read_text(encoding="utf-8") for path in sorted(registry.glob("*.py")))
    assert "api.process_management" in sources  # the registry is what was read
    assert [name for name in _NOT_MOUNTED if name in sources] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _MODULES)
async def test_a_caller_without_a_login_is_refused_on_every_socket(name: str, asked, monkeypatch) -> None:
    module = importlib.import_module(name)
    if hasattr(module, "authenticate_websocket"):  # imported by name, so replaced where it is used
        monkeypatch.setattr(module, "authenticate_websocket", asked)
    routes = _socket_routes(module.router)
    assert len(routes) == _MODULES[name]
    private = [route for route in routes if (name, route.path) not in _PUBLIC]
    let_in = [route.path for route in private if not await _refused_for_want_of_a_login(route, asked)]
    assert let_in == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "path"), _PUBLIC)
async def test_a_public_socket_exists_and_is_open(name: str, path: str) -> None:
    router = importlib.import_module(name).router
    (route,) = [route for route in _socket_routes(router) if route.path == path]
    answers = await _answers(route)
    assert answers and answers[0]["type"] == "websocket.accept"
    assert not _is_a_refusal(answers)
    assert any(answer["type"] == "websocket.send" for answer in answers)  # it says something before it reads


@pytest.mark.asyncio
async def test_a_shipped_route_that_loses_its_check_is_seen(asked, monkeypatch) -> None:
    from api import process_management

    service = MagicMock(get_process_status=AsyncMock(return_value=None))
    monkeypatch.setattr(process_management, "_process_svc", service)
    (route,) = _socket_routes(process_management.router)
    assert await _refused_for_want_of_a_login(route, asked)
    service.get_process_status.assert_not_awaited()
    monkeypatch.setattr(process_management, "enforce_ws_admin", AsyncMock(return_value=True))
    assert not await _refused_for_want_of_a_login(route, asked)
    service.get_process_status.assert_awaited()


@pytest.mark.asyncio
async def test_the_process_log_refuses_a_login_that_is_no_administrator(asked, monkeypatch) -> None:
    """#24129: the socket asks for the same right as the routes beside it."""
    from api import process_management

    service = MagicMock(get_process_status=AsyncMock(return_value=None))
    monkeypatch.setattr(process_management, "_process_svc", service)
    asked.return_value = {"username": "someone", "role": "user"}
    (route,) = _socket_routes(process_management.router)
    assert await _refused_for_want_of_a_login(route, asked)
    service.get_process_status.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("knows_the_id", [True, False])
async def test_a_new_route_without_a_check_is_seen(asked, knows_the_id: bool) -> None:
    """Also when it closes with the code of a refused login for a reason of its own."""
    router = APIRouter()

    @router.websocket("/new/{item}")
    async def new_socket(websocket: WebSocket, item: str) -> None:
        if not knows_the_id:
            await websocket.close(code=1008)
            return
        await websocket.accept()
        await websocket.receive()

    (route,) = _socket_routes(router)
    assert not await _refused_for_want_of_a_login(route, asked)


@pytest.mark.asyncio
async def test_a_route_that_sends_before_it_refuses_is_seen(asked) -> None:
    """It asks who calls and closes with the right code, but the caller already has the data."""
    from auth_middleware import authenticate_websocket

    router = APIRouter()

    @router.websocket("/late")
    async def late(websocket: WebSocket) -> None:
        await authenticate_websocket(websocket)
        await websocket.accept()
        await websocket.send_text("data")
        await websocket.close(code=1008)

    (route,) = _socket_routes(router)
    assert not await _refused_for_want_of_a_login(route, asked)
    asked.assert_awaited_once()


@pytest.mark.asyncio
async def test_each_route_answers_for_itself(asked) -> None:
    """Two paths that both match the same address: the open one is not hidden by the guarded one before it."""
    from auth_middleware import authenticate_websocket

    router = APIRouter()

    @router.websocket("/{item}")
    async def guarded(websocket: WebSocket, item: str) -> None:
        await authenticate_websocket(websocket)
        await websocket.close(code=1008)

    @router.websocket("/{other}")
    async def unguarded(websocket: WebSocket, other: str) -> None:
        await websocket.accept()

    assert [await _refused_for_want_of_a_login(route, asked) for route in _socket_routes(router)] == [True, False]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('@router.websocket("/a")\nasync def a(websocket): ...\n', 1),
        ('def build(self):\n    @self.router.websocket("/a")\n    async def a(websocket): ...\n', 1),
        ('router.add_api_websocket_route("/a", a)\nrouter.add_websocket_route("/b", b)\n', 2),
        ('@router.get("/a")\nasync def a():\n    """not @router.websocket()"""\n', 0),
    ],
)
def test_the_matcher_counts_added_sockets(source: str, expected: int) -> None:
    assert _sockets_in(source) == expected
