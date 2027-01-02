# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM's same-origin VNC proxy (#22144).

Pins the four properties the design rests on: the socket is authenticated before anything is resolved or
relayed; an unknown id gets one answer; host and port come from the credential/node rows, never the request
(so the proxy is not an open relay); and the RFB password is answered server-side from the stored credential.
"""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import ssl
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import vnc_proxy
from services import vnc_proxy_target
from services.vnc_proxy_target import VncProxyTarget, resolve_vnc_proxy_target, vnc_proxy_path

_TARGET = VncProxyTarget(host="10.9.9.9", port=6081, password=b"stored-pw")
_ADMIN = {"sub": "admin1", "admin": True, "role": "admin", "jti": "j1"}


def _fake_ws(subprotocol: str = "bearer, jwt", **query: str) -> AsyncMock:
    ws = AsyncMock()
    ws.headers = MagicMock()
    headers = {"sec-websocket-protocol": subprotocol} if subprotocol else {}
    ws.headers.get = MagicMock(side_effect=lambda key, default=None: headers.get(key, default))
    ws.url = MagicMock(path="/ws/vnc/c1")
    ws.client = ("127.0.0.1", 12345)
    ws.query_params = query
    return ws


def _close_code(ws: AsyncMock) -> int | None:
    return ws.close.await_args.kwargs.get("code") if ws.close.await_args else None


@asynccontextmanager
async def _fake_connect(captured: dict, url: str, **kwargs):
    captured["url"], captured["kwargs"] = url, kwargs
    yield captured.setdefault("conn", MagicMock(close=AsyncMock()))


def _wired(resolve=None, authorize=_ADMIN):
    """Patch the route's collaborators; returns the context managers' shared capture dict."""
    captured: dict = {}
    return captured, (
        patch("api.vnc_proxy._authenticate_websocket_token", AsyncMock(return_value=authorize)),
        patch("api.vnc_proxy.is_admin_session", return_value=True),
        patch("api.vnc_proxy._permission_gate", SimpleNamespace(enforce=AsyncMock())),
        patch("api.vnc_proxy._resolve_target", AsyncMock(return_value=resolve)),
        patch("api.vnc_proxy.assert_egress_policy", AsyncMock()),
        patch("api.vnc_proxy.connect_no_redirect", lambda url, **kw: _fake_connect(captured, url, **kw)),
        patch("api.vnc_proxy.upstream_ssl_context", return_value="ctx"),
    )


async def _run(ws, patches, credential_id="c1", relay=None):
    from contextlib import ExitStack

    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        stack.enter_context(patch("api.vnc_proxy.relay_authenticated", relay or AsyncMock()))
        await vnc_proxy.vnc_websocket_proxy(ws, credential_id)


@pytest.mark.asyncio
async def test_an_unauthenticated_socket_is_closed_before_anything_is_resolved_or_relayed():
    ws = _fake_ws()
    resolve = AsyncMock()
    with (
        patch("api.websocket._extract_ws_token", return_value=None),
        patch("api.vnc_proxy._resolve_target", resolve),
        patch("api.vnc_proxy.connect_no_redirect") as connect,
    ):
        await vnc_proxy.vnc_websocket_proxy(ws, "c1")

    assert _close_code(ws) == 4001
    resolve.assert_not_awaited()
    connect.assert_not_called()


@pytest.mark.asyncio
async def test_a_query_token_alone_is_rejected_4001_and_never_decoded():
    ws = _fake_ws(subprotocol="", token="a.jwt.in-the-url")
    captured, patches = _wired(resolve=_TARGET)
    authenticate = AsyncMock(return_value=_ADMIN)
    with patch("api.vnc_proxy._authenticate_websocket_token", authenticate):
        await _run(ws, list(patches[1:]))

    assert _close_code(ws) == 4001
    authenticate.assert_not_awaited()
    assert "url" not in captured


@pytest.mark.asyncio
async def test_a_principal_without_service_management_is_refused_before_resolution():
    ws = _fake_ws()
    captured, patches = _wired(resolve=_TARGET)
    resolve = AsyncMock(return_value=_TARGET)
    denied = SimpleNamespace(enforce=AsyncMock(side_effect=HTTPException(status_code=403)))
    with patch("api.vnc_proxy._resolve_target", resolve), patch("api.vnc_proxy._permission_gate", denied):
        await _run(ws, patches[:2] + patches[4:])

    assert _close_code(ws) == 4003
    resolve.assert_not_awaited()
    assert "url" not in captured


@pytest.mark.asyncio
async def test_a_service_token_is_not_an_admin_session_and_is_refused():
    ws = _fake_ws()
    captured, patches = _wired(resolve=_TARGET, authorize={"sub": "service:backend", "service": True})
    with patch("api.vnc_proxy.is_admin_session", return_value=False):
        await _run(ws, [patches[0]] + list(patches[2:]))

    assert _close_code(ws) == 4001 and "url" not in captured


@pytest.mark.asyncio
async def test_an_unknown_or_foreign_credential_id_gets_one_answer_and_no_connection():
    ws = _fake_ws()
    captured, patches = _wired(resolve=None)

    await _run(ws, patches, credential_id="not-a-credential")

    assert _close_code(ws) == 4404
    assert ws.close.await_args.kwargs.get("reason") == "VNC credential not found"
    assert "url" not in captured


@pytest.mark.asyncio
async def test_host_and_port_come_from_the_rows_never_from_the_request():
    ws = _fake_ws(host="evil.example", port="1", url="wss://evil.example/x", target="evil.example:1")
    captured, patches = _wired(resolve=_TARGET)

    await _run(ws, patches)

    assert captured["url"] == "wss://10.9.9.9:6081/websockify"
    assert "evil" not in captured["url"]
    assert list(inspect.signature(vnc_proxy.vnc_websocket_proxy).parameters) == ["websocket", "credential_id"]


@pytest.mark.asyncio
async def test_the_connect_refuses_redirects_verifies_tls_and_bounds_the_handshake():
    ws = _fake_ws()
    captured, patches = _wired(resolve=_TARGET)

    await _run(ws, patches)

    assert captured["kwargs"]["ssl"] == "ctx"
    assert captured["kwargs"]["open_timeout"] == vnc_proxy.VNC_PROXY_CONNECT_TIMEOUT_S
    assert captured["kwargs"]["max_size"] == vnc_proxy.VNC_PROXY_MAX_MESSAGE_BYTES


@pytest.mark.asyncio
async def test_the_rfb_password_is_the_stored_credentials_and_reaches_the_relay_as_a_lookup():
    ws = _fake_ws()
    relay = AsyncMock()
    _, patches = _wired(resolve=_TARGET)

    await _run(ws, patches, relay=relay)

    relay.assert_awaited_once()
    websocket, _upstream, label, get_password = relay.await_args.args
    assert websocket is ws and label == "c1"
    assert await get_password() == b"stored-pw"


@pytest.mark.asyncio
async def test_an_egress_refusal_closes_the_socket_without_connecting():
    from autobot_shared.http_egress_guard import EgressBlockedError

    ws = _fake_ws()
    captured, patches = _wired(resolve=_TARGET)
    with patch("api.vnc_proxy.assert_egress_policy", AsyncMock(side_effect=EgressBlockedError("no"))):
        await _run(ws, patches[:4] + patches[5:])

    assert _close_code(ws) == 1011
    assert ws.close.await_args.kwargs.get("reason") == "VNC server unavailable"
    assert "url" not in captured


@pytest.mark.asyncio
async def test_a_failed_vnc_handshake_closes_1011_without_leaking_the_reason():
    from autobot_shared.vnc_rfb_auth import VncAuthError

    ws = _fake_ws()
    _, patches = _wired(resolve=_TARGET)

    await _run(ws, patches, relay=AsyncMock(side_effect=VncAuthError("rejected: stored-pw")))

    assert _close_code(ws) == 1011
    assert ws.close.await_args.kwargs.get("reason") == "VNC authentication failed"


def _row(**credential):
    cred = SimpleNamespace(is_active=True, websockify_enabled=True, encrypted_password="enc", port=6081, **credential)
    node = SimpleNamespace(ip_address="10.9.9.9")
    return cred, node


def _db(row):
    db = MagicMock()
    db.execute = AsyncMock(return_value=SimpleNamespace(first=lambda: row))
    return db


@pytest.mark.asyncio
async def test_resolution_takes_host_port_and_password_from_the_node_and_credential_rows():
    with patch.object(vnc_proxy_target, "decrypt_data", return_value="stored-pw"):
        target = await resolve_vnc_proxy_target(_db(_row()), "c1")

    assert target == VncProxyTarget(host="10.9.9.9", port=6081, password=b"stored-pw")


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"is_active": False}, {"websockify_enabled": False}, {"encrypted_password": None}])
async def test_an_inactive_or_unusable_credential_resolves_to_nothing(change):
    cred, node = _row()
    for key, value in change.items():
        setattr(cred, key, value)

    with patch.object(vnc_proxy_target, "decrypt_data", return_value="stored-pw"):
        assert await resolve_vnc_proxy_target(_db((cred, node)), "c1") is None


@pytest.mark.asyncio
async def test_an_unknown_id_or_undecryptable_password_resolves_to_nothing():
    assert await resolve_vnc_proxy_target(_db(None), "missing") is None
    with patch.object(vnc_proxy_target, "decrypt_data", side_effect=ValueError("bad key")):
        assert await resolve_vnc_proxy_target(_db(_row()), "c1") is None


def test_the_target_url_brackets_an_ipv6_host_and_uses_the_configured_scheme():
    v6 = VncProxyTarget(host="fd00::5", port=6080, password=b"")
    assert v6.base_url == f"{vnc_proxy_target.VNC_UPSTREAM_SCHEME}://[fd00::5]:6080"


@pytest.mark.parametrize("verify", [True, False])
def test_node_tls_follows_the_slm_verify_policy(monkeypatch, verify):
    monkeypatch.setattr(vnc_proxy_target.settings, "verify_ssl", verify, raising=False)

    ctx = vnc_proxy_target.upstream_ssl_context()

    assert (ctx.verify_mode == ssl.CERT_REQUIRED) is verify
    assert ctx.check_hostname is verify


def test_the_browser_path_is_same_origin_relative_and_names_only_the_credential(monkeypatch):
    monkeypatch.setattr(vnc_proxy_target.settings, "public_api_prefix", "/slm/api/", raising=False)

    assert vnc_proxy_path("abc123") == "/slm/api/ws/vnc/abc123"


def _real_vnc_credentials():
    """The real module by path: conftest.py stubs ``services.vnc_credentials`` as a MagicMock, so its
    ``VNCCredentialService()`` is a mock whose ``to_response`` never builds a response."""
    path = Path(__file__).resolve().parents[1] / "services" / "vnc_credentials.py"
    spec = importlib.util.spec_from_file_location("_vnc_credentials_real_22144", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_credential_responses_carry_the_relative_path_not_the_node_address(monkeypatch):
    monkeypatch.setattr(vnc_proxy_target.settings, "public_api_prefix", "/slm/api", raising=False)
    response = MagicMock()
    real = _real_vnc_credentials()

    with patch.object(real, "VNCCredentialResponse", response):
        real.VNCCredentialService().to_response(
            SimpleNamespace(
                id=1,
                credential_id="c1",
                node_id="n1",
                vnc_type="desktop",
                name=None,
                port=6080,
                display_number=1,
                vnc_port=5901,
                websockify_enabled=True,
                is_active=True,
                last_used=None,
                created_at=None,
                updated_at=None,
            ),
            SimpleNamespace(ip_address="10.9.9.9"),
        )

    assert response.call_args.kwargs["websocket_url"] == "/slm/api/ws/vnc/c1"
    assert "10.9.9.9" not in response.call_args.kwargs["websocket_url"]


@pytest.mark.asyncio
async def test_an_http_upstream_is_dialled_over_ws_without_an_ssl_context():
    ws = _fake_ws()
    captured, patches = _wired(resolve=_TARGET)

    with patch("api.vnc_proxy.websockify_url", return_value="ws://10.9.9.9:6081/websockify"):
        await _run(ws, patches)

    assert captured["url"].startswith("ws://")
    assert captured["kwargs"]["ssl"] is None


def test_a_node_address_change_drops_the_cached_egress_origins():
    with patch("services.vnc_proxy_target.invalidate_internal_origin_cache") as invalidate:
        vnc_proxy_target.forget_node_origins()

    invalidate.assert_called_once_with()


def test_the_vnc_password_is_absent_from_the_target_repr():
    assert "stored-pw" not in repr(_TARGET)
    assert "password" not in repr(_TARGET)


async def _relay_with_checks(session_reads, relay, may_use=True):
    """Run the route with an instant check interval; returns the socket and the tasks left behind."""
    ws = _fake_ws()
    _, patches = _wired(resolve=_TARGET)
    # The opening check always passes; ``may_use`` is what the permission gate answers afterwards.
    enforce = AsyncMock() if may_use else AsyncMock(side_effect=[None, HTTPException(status_code=403)])
    before = asyncio.all_tasks()
    with (
        patch("api.vnc_proxy.VNC_PROXY_SESSION_CHECK_INTERVAL_S", 0.01),
        patch("api.vnc_proxy.VNC_PROXY_SESSION_CHECK_TIMEOUT_S", 0.5),
        patch("api.vnc_proxy.VNC_PROXY_SESSION_CHECK_RETRY_DELAY_S", 0.01),
        patch("api.vnc_proxy.read_websocket_session", session_reads),
        patch("api.vnc_proxy.is_admin_session", side_effect=lambda payload: payload.get("admin") is True),
        patch("api.vnc_proxy._permission_gate", SimpleNamespace(enforce=enforce)),
    ):
        await asyncio.wait_for(_run(ws, patches[:1] + patches[3:], relay=relay), 5)
    await asyncio.sleep(0)  # a cancelled task finishes on the next turn of the loop
    return ws, asyncio.all_tasks() - before


def _until(reads, count):
    """A relay that stays open until *reads* was awaited *count* times."""

    async def _relay(*_args):
        while reads.await_count < count:
            await asyncio.sleep(0.005)

    return _relay


async def _forever(*_args, **_kwargs):
    await asyncio.get_running_loop().create_future()


@pytest.mark.asyncio
async def test_the_relay_stays_open_while_the_session_holds():
    reads = AsyncMock(return_value=_ADMIN)

    ws, left = await _relay_with_checks(reads, _until(reads, 3))

    ws.close.assert_not_awaited()
    assert not left


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("session", "may_use", "code"),
    [(None, True, 4001), ({**_ADMIN, "admin": False}, True, 4003), (_ADMIN, False, 4003)],
)
async def test_the_relay_closes_when_the_session_no_longer_holds(session, may_use, code):
    ws, left = await _relay_with_checks(AsyncMock(return_value=session), _forever, may_use)

    assert _close_code(ws) == code
    assert not left


@pytest.mark.asyncio
async def test_one_unreadable_check_does_not_close_the_relay():
    unreadable = HTTPException(status_code=503)
    reads = AsyncMock(side_effect=[unreadable, _ADMIN, unreadable, _ADMIN, _ADMIN, _ADMIN, _ADMIN, _ADMIN])

    ws, _ = await _relay_with_checks(reads, _until(reads, 4))

    ws.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_several_unreadable_checks_in_a_row_close_the_relay():
    reads = AsyncMock(side_effect=ConnectionError("database gone"))

    ws, left = await _relay_with_checks(reads, _forever)

    assert _close_code(ws) == 1013
    assert reads.await_count == 2
    assert not left


_NOT_THIS_ROUTES = [{**_ADMIN, "authority_token": True}, {k: v for k, v in _ADMIN.items() if k != "jti"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", _NOT_THIS_ROUTES, ids=["marked", "no jti"])
async def test_only_the_slms_own_sessions_open_the_relay(payload):
    ws = _fake_ws()
    captured, patches = _wired(resolve=_TARGET, authorize=payload)

    await _run(ws, patches)

    assert _close_code(ws) == 4001 and "url" not in captured


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", _NOT_THIS_ROUTES, ids=["marked", "no jti"])
async def test_only_the_slms_own_sessions_keep_the_relay(payload):
    ws, left = await _relay_with_checks(AsyncMock(return_value=payload), _forever)

    assert _close_code(ws) == 4001
    assert not left


@pytest.mark.asyncio
async def test_a_check_that_hangs_ends_within_its_limits():
    with patch("api.vnc_proxy._session_refusal", _forever):
        ws, _ = await _relay_with_checks(AsyncMock(return_value=_ADMIN), _forever)

    assert _close_code(ws) == 1013


@pytest.mark.asyncio
async def test_a_peer_that_does_not_read_does_not_hold_the_route():
    ws = _fake_ws()
    ws.close = AsyncMock(side_effect=_forever)
    conn = MagicMock(close=AsyncMock(side_effect=_forever))
    captured, patches = _wired(resolve=_TARGET)
    captured["conn"] = conn

    with (
        patch("api.vnc_proxy.VNC_PROXY_CLOSE_TIMEOUT_S", 0.05),
        # Long enough for the relay to have connected before the first check ends it.
        patch("api.vnc_proxy.VNC_PROXY_SESSION_CHECK_INTERVAL_S", 0.5),
        patch("api.vnc_proxy.read_websocket_session", AsyncMock(return_value=None)),
    ):
        await asyncio.wait_for(_run(ws, patches, relay=_forever), 5)

    conn.transport.abort.assert_called_once_with()
    ws.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_check_that_ends_the_relay_while_the_node_is_closing_aborts_the_node_connection():
    ws = _fake_ws()
    conn = MagicMock(close=AsyncMock(side_effect=_forever))
    captured, patches = _wired(resolve=_TARGET)
    captured["conn"] = conn

    with (
        patch("api.vnc_proxy.VNC_PROXY_CLOSE_TIMEOUT_S", 60),  # only the cancellation can end the close in time
        patch("api.vnc_proxy.VNC_PROXY_SESSION_CHECK_INTERVAL_S", 0.5),
        patch("api.vnc_proxy.read_websocket_session", AsyncMock(return_value=None)),
    ):
        await asyncio.wait_for(_run(ws, patches, relay=AsyncMock()), 5)

    conn.transport.abort.assert_called_once_with()
    assert _close_code(ws) == 4001


def test_the_default_limits_end_an_unreadable_session_within_a_minute():
    looks = 2 * vnc_proxy.VNC_PROXY_SESSION_CHECK_TIMEOUT_S + vnc_proxy.VNC_PROXY_SESSION_CHECK_RETRY_DELAY_S
    ends = 3 * vnc_proxy.VNC_PROXY_CLOSE_TIMEOUT_S  # the relay's backstop (twice), then the browser

    assert vnc_proxy.VNC_PROXY_SESSION_CHECK_INTERVAL_S + looks + ends < 60


@pytest.mark.parametrize(
    ("setting", "limit"),
    [
        ("SESSION_CHECK_INTERVAL_S", 60),
        ("SESSION_CHECK_TIMEOUT_S", 30),
        ("SESSION_CHECK_RETRY_DELAY_S", 30),
        ("CLOSE_TIMEOUT_S", 10),
    ],
)
def test_a_too_large_setting_is_held_at_its_limit(monkeypatch, setting, limit):
    monkeypatch.setenv(f"AUTOBOT_VNC_PROXY_{setting}", "100000")
    spec = importlib.util.spec_from_file_location("_vnc_proxy_settings_22144", Path(vnc_proxy.__file__))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert getattr(module, f"VNC_PROXY_{setting}") == limit
