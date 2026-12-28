# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Pytest tests for the backend SDP proxy endpoint (GH#7342).

Covers:
  - Happy path: mocked aiohttp upstream returns 200 + SDP body
  - Missing key: 503 when no OPENAI_API_KEY is configured
  - Upstream 401: mapped to 502
  - Upstream 5xx: mapped to 502
"""

from __future__ import annotations

import inspect
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers._voice_realtime_fakes import saved_switch_in_memory

# ---------------------------------------------------------------------------
# Minimal test app — avoids importing the full AutoBot stack
# ---------------------------------------------------------------------------


def _make_app() -> FastAPI:
    """Build a minimal FastAPI app with just the realtime_session router.

    The router is gated (#16375), so the gate is overridden here: these tests are
    about SDP proxying and provider selection, not about who may call them. What
    the gate actually is gets asserted directly in TestRouterIsGated below, which
    reads the router's declared dependencies instead of round-tripping HTTP --
    a request-level assertion would depend on whichever auth singleton a sibling
    test left installed.
    """
    from api.realtime_session import router
    from api.user_management.dependencies import get_current_user
    from auth_middleware import check_admin_permission

    app = FastAPI()
    app.include_router(router, prefix="/api/voice/realtime")
    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": "test-user",
        "sub": "test-sub",
        "username": "test",
        "org_id": "test-org",
    }
    app.dependency_overrides[check_admin_permission] = lambda: True
    return app


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(_make_app(), raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def _operator_chose_openai(monkeypatch):
    """There is no default provider (#17736): these tests run as a deployment that chose OpenAI."""
    monkeypatch.setattr("voice_processing.realtime.registry._config_selected", lambda: "openai")
    saved_switch_in_memory(monkeypatch)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_SDP_OFFER = "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"
_SESSION_JSON = '{"model":"gpt-realtime-2"}'
_SDP_ANSWER = b"v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"


def _form(sdp: str = _SDP_OFFER, session: str = _SESSION_JSON) -> dict:
    return {"sdp": (None, sdp), "session": (None, session), "provider": (None, "openai")}


def _mock_upstream(status: int = 200, body: bytes = _SDP_ANSWER):
    """Return a mock aiohttp response, itself the tracked_request() async CM.

    #12979: OpenAIRealtimeProvider._post() now routes through the shared
    pool's get_http_client().tracked_request() rather than a private
    ClientSession, so this is patched directly (see _patch_http_client())
    instead of patching aiohttp.ClientSession.
    """
    resp = MagicMock()
    resp.status = status
    resp.read = AsyncMock(return_value=body)

    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=resp)
    cm.__aexit__ = AsyncMock(return_value=False)
    return cm


def _patch_http_client(upstream_cm):
    """Patch the shared HTTPClientManager singleton's tracked_request()."""
    from autobot_shared.http_client import get_http_client

    return patch.object(get_http_client(), "tracked_request", return_value=upstream_cm)


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


class TestHappyPath:
    """GH#7342 — valid SDP offer proxied successfully to OpenAI."""

    def test_returns_200(self, client: TestClient):
        upstream_cm = _mock_upstream(200, _SDP_ANSWER)
        http_client_patch = _patch_http_client(upstream_cm)

        with (
            patch(
                "voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key", return_value="sk-test-key"
            ),
            http_client_patch,
        ):
            resp = client.post(
                "/api/voice/realtime/session",
                data={"sdp": _SDP_OFFER, "session": _SESSION_JSON, "provider": "openai"},
            )

        assert resp.status_code == 200

    def test_returns_sdp_content_type(self, client: TestClient):
        upstream_cm = _mock_upstream(200, _SDP_ANSWER)
        http_client_patch = _patch_http_client(upstream_cm)

        with (
            patch(
                "voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key", return_value="sk-test-key"
            ),
            http_client_patch,
        ):
            resp = client.post(
                "/api/voice/realtime/session",
                data={"sdp": _SDP_OFFER, "session": _SESSION_JSON, "provider": "openai"},
            )

        assert "application/sdp" in resp.headers.get("content-type", "")

    def test_returns_upstream_body(self, client: TestClient):
        upstream_cm = _mock_upstream(200, _SDP_ANSWER)
        http_client_patch = _patch_http_client(upstream_cm)

        with (
            patch(
                "voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key", return_value="sk-test-key"
            ),
            http_client_patch,
        ):
            resp = client.post(
                "/api/voice/realtime/session",
                data={"sdp": _SDP_OFFER, "session": _SESSION_JSON, "provider": "openai"},
            )

        assert resp.content == _SDP_ANSWER

    def test_accepts_201_from_upstream(self, client: TestClient):
        upstream_cm = _mock_upstream(201, _SDP_ANSWER)
        http_client_patch = _patch_http_client(upstream_cm)

        with (
            patch(
                "voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key", return_value="sk-test-key"
            ),
            http_client_patch,
        ):
            resp = client.post(
                "/api/voice/realtime/session",
                data={"sdp": _SDP_OFFER, "session": _SESSION_JSON, "provider": "openai"},
            )

        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Missing API key → 503
# ---------------------------------------------------------------------------


class TestMissingApiKey:
    """GH#7342 — no OPENAI_API_KEY configured must return 503."""

    def test_missing_key_returns_503(self, client: TestClient):
        with patch("voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key", return_value=""):
            resp = client.post(
                "/api/voice/realtime/session",
                data={"sdp": _SDP_OFFER, "session": _SESSION_JSON, "provider": "openai"},
            )

        assert resp.status_code == 503

    def test_missing_key_error_body(self, client: TestClient):
        with patch("voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key", return_value=""):
            resp = client.post(
                "/api/voice/realtime/session",
                data={"sdp": _SDP_OFFER, "session": _SESSION_JSON, "provider": "openai"},
            )

        body = resp.json()
        assert body.get("detail", {}).get("success") is False


# ---------------------------------------------------------------------------
# Upstream 401 → 502
# ---------------------------------------------------------------------------


class TestUpstream401:
    """GH#7342 — upstream 401 must be mapped to 502."""

    def test_upstream_401_returns_502(self, client: TestClient):
        upstream_cm = _mock_upstream(401, b'{"error":"unauthorized"}')
        http_client_patch = _patch_http_client(upstream_cm)

        with (
            patch(
                "voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key", return_value="sk-bad-key"
            ),
            http_client_patch,
        ):
            resp = client.post(
                "/api/voice/realtime/session",
                data={"sdp": _SDP_OFFER, "session": _SESSION_JSON, "provider": "openai"},
            )

        assert resp.status_code == 502

    def test_upstream_401_error_body(self, client: TestClient):
        upstream_cm = _mock_upstream(401, b'{"error":"unauthorized"}')
        http_client_patch = _patch_http_client(upstream_cm)

        with (
            patch(
                "voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key", return_value="sk-bad-key"
            ),
            http_client_patch,
        ):
            resp = client.post(
                "/api/voice/realtime/session",
                data={"sdp": _SDP_OFFER, "session": _SESSION_JSON, "provider": "openai"},
            )

        body = resp.json()
        assert body.get("detail", {}).get("success") is False


# ---------------------------------------------------------------------------
# Upstream 5xx → 502
# ---------------------------------------------------------------------------


class TestUpstream5xx:
    """GH#7342 — upstream 5xx must be mapped to 502."""

    @pytest.mark.parametrize("status", [500, 502, 503, 504])
    def test_upstream_5xx_returns_502(self, client: TestClient, status: int):
        upstream_cm = _mock_upstream(status, b"internal server error")
        http_client_patch = _patch_http_client(upstream_cm)

        with (
            patch(
                "voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key", return_value="sk-test-key"
            ),
            http_client_patch,
        ):
            resp = client.post(
                "/api/voice/realtime/session",
                data={"sdp": _SDP_OFFER, "session": _SESSION_JSON, "provider": "openai"},
            )

        assert resp.status_code == 502, f"Expected 502 for upstream {status}, got {resp.status_code}"

    def test_upstream_5xx_error_body(self, client: TestClient):
        upstream_cm = _mock_upstream(500, b"oops")
        http_client_patch = _patch_http_client(upstream_cm)

        with (
            patch(
                "voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key", return_value="sk-test-key"
            ),
            http_client_patch,
        ):
            resp = client.post(
                "/api/voice/realtime/session",
                data={"sdp": _SDP_OFFER, "session": _SESSION_JSON, "provider": "openai"},
            )

        body = resp.json()
        assert body.get("detail", {}).get("success") is False


# ---------------------------------------------------------------------------
# Multi-provider dispatch + providers endpoints (Issue #9025)
# ---------------------------------------------------------------------------


class TestProviderDispatch:
    """#9025 — /session dispatches through the selected provider; default unchanged."""

    def test_session_header_advertises_provider(self, client: TestClient):
        upstream_cm = _mock_upstream(200, _SDP_ANSWER)
        http_client_patch = _patch_http_client(upstream_cm)
        with (
            patch(
                "voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key",
                return_value="sk-test-key",
            ),
            http_client_patch,
        ):
            resp = client.post(
                "/api/voice/realtime/session",
                data={"sdp": _SDP_OFFER, "session": _SESSION_JSON, "provider": "openai"},
            )
        assert resp.status_code == 200
        assert resp.headers.get("x-realtime-provider") == "openai"


class TestProvidersEndpoint:
    """#9025 — GET/PATCH /providers list + select (never leaks credentials)."""

    def test_list_providers_reports_the_configured_choice(self, client: TestClient):
        resp = client.get("/api/voice/realtime/providers")
        assert resp.status_code == 200
        body = resp.json()
        assert body["selected"] == "openai"
        ids = {p["id"] for p in body["providers"]}
        assert {"openai", "gemini", "elevenlabs", "ultravox"} <= ids
        # no credential leakage
        assert "api_key" not in resp.text and "key" not in {k for p in body["providers"] for k in p}

    def test_patch_selects_then_clears(self, client: TestClient):
        resp = client.patch("/api/voice/realtime/providers", json={"provider": "gemini"})
        assert resp.status_code == 200
        assert resp.json()["selected"] == "gemini"
        # clear back to the configured choice
        resp = client.patch("/api/voice/realtime/providers", json={"provider": None})
        assert resp.status_code == 200
        assert resp.json()["selected"] == "openai"

    def test_patch_unknown_provider_422(self, client: TestClient):
        resp = client.patch("/api/voice/realtime/providers", json={"provider": "bogus"})
        assert resp.status_code == 422
        assert resp.json()["detail"] == "Unknown realtime provider"


class TestRouterIsGated:
    """#16375 -- these routes spend money and invoke tools; none of them is open.

    Asserted against the router's declared dependencies rather than a response
    code, because ``get_auth_middleware`` is a process-global singleton that
    sibling tests stub: a 200 here would say more about test order than about
    the gate.
    """

    @staticmethod
    def _deps(deps) -> set:
        """The dependency callables themselves, not their names.

        The repo's conftest installs an ``auth_middleware`` stub, so under pytest
        ``check_admin_permission.__name__`` is ``_check_admin_permission_stub``. A
        name assertion would therefore be checking the test double. Identity holds
        under the stub and in production alike, because the router and this test
        import the same symbol either way.
        """
        return {d.dependency for d in (deps or [])}

    def test_router_requires_authentication(self):
        from api.realtime_session import router
        from api.user_management.dependencies import get_current_user

        assert get_current_user in self._deps(router.dependencies)

    def test_patch_providers_requires_admin(self):
        """set_active_provider changes the provider for every session, not the caller's."""
        from api.realtime_session import router
        from auth_middleware import check_admin_permission

        patch_routes = [
            r
            for r in router.routes
            if getattr(r, "path", "") == "/providers" and "PATCH" in getattr(r, "methods", set())
        ]
        assert len(patch_routes) == 1, f"expected exactly one PATCH /providers, found {len(patch_routes)}"
        assert check_admin_permission in self._deps(patch_routes[0].dependencies)

    def test_tool_dispatch_is_not_reachable_anonymously(self):
        """POST /tools/call dispatches an arbitrary named MCP tool (#16375).

        It carries no gate of its own, so what protects it is the router-level
        dependency -- this asserts the route exists and that the gate reaches it.
        """
        from api.realtime_session import router
        from api.user_management.dependencies import get_current_user

        tool_routes = [r for r in router.routes if getattr(r, "path", "") == "/tools/call"]
        assert len(tool_routes) == 1
        assert get_current_user in self._deps(tool_routes[0].dependencies)


class TestToolCallIsTheOneScopedHandler:
    """POST /api/voice/realtime/tools/call has one handler, and it is this one (#18721, #18430)."""

    @staticmethod
    def _bridge(allowed: list[str]) -> MagicMock:
        bridge = MagicMock()
        bridge.list_realtime_tools = AsyncMock(return_value=[MagicMock(**{"name": n}) for n in allowed])
        for tool, name in zip(bridge.list_realtime_tools.return_value, allowed):
            tool.name = name
        bridge.call_tool = AsyncMock(return_value=MagicMock(content="ok", is_error=False))
        return bridge

    def _post(self, client: TestClient, bridge: MagicMock, headers: dict | None = None, **extra):
        with patch("services.realtime_mcp_bridge.get_realtime_bridge", AsyncMock(return_value=bridge)):
            return client.post(
                "/api/voice/realtime/tools/call",
                json={"call_id": "c1", "name": "crm", "arguments": {"a": 1}, **extra},
                headers=headers or {},
            )

    def test_a_tool_outside_the_active_bundle_is_refused(self, client: TestClient):
        bridge = self._bridge(["other"])
        assert self._post(client, bridge).status_code == 403
        bridge.call_tool.assert_not_called()

    @pytest.mark.parametrize(("owner", "attributed_to"), [("test-user", "sess-1"), ("another-user", None)])
    def test_a_permitted_call_carries_the_authenticated_scope_and_only_an_own_session_id(
        self, client: TestClient, owner: str, attributed_to: str | None
    ):
        bridge = self._bridge(["crm"])
        telemetry = MagicMock(get_session_strict=AsyncMock(return_value=MagicMock(user_id=owner)))
        with patch("services.voice_realtime_telemetry.get_voice_realtime_telemetry", return_value=telemetry):
            response = self._post(client, bridge, session_id="sess-1")
        assert response.json() == {"call_id": "c1", "content": "ok", "is_error": False}
        kwargs = bridge.call_tool.call_args.kwargs
        assert (kwargs["session_id"], kwargs["user_id"]) == (attributed_to, "test-user")
        assert kwargs["company_id"] == "test-org"
        bridge.list_realtime_tools.assert_awaited_once_with(user_id="test-user", role="user")

    def test_the_login_session_header_is_never_taken_as_the_realtime_session_id(self, client: TestClient):
        """``X-Session-ID`` is the login credential ``auth_middleware`` reads; it must not reach bridge or audit."""
        bridge = self._bridge(["crm"])
        assert self._post(client, bridge, {"X-Session-ID": "login-token"}).status_code == 200
        assert bridge.call_tool.call_args.kwargs["session_id"] is None
        assert "login-token" not in repr(bridge.call_tool.call_args)

    def test_the_handler_itself_declares_get_current_user_so_an_anonymous_caller_is_refused(self):
        """The handler's own parameters (not only the router) carry the auth dependency (#17851).

        Resolved through the route's own dependency list rather than a fabricated token, so it holds under
        whichever auth singleton a sibling test installed (see ``TestRouterIsGated``).
        """
        from api.realtime_session import router
        from api.user_management.dependencies import get_current_user

        route = next(r for r in router.routes if getattr(r, "path", "") == "/tools/call")
        param = inspect.signature(route.endpoint).parameters["current_user"]
        assert getattr(param.default, "dependency", None) is get_current_user
        # The router-level gate is a separate declaration (``APIRouter.dependencies`` holds ``Depends``).
        assert any(d.dependency is get_current_user for d in router.dependencies)


class TestTelemetryWriteFailureDegrades:
    """A failed telemetry write is logged and degrades; it never 500s and never skips the cost cap (#21678)."""

    _ERRORS = [RuntimeError("contended"), ConnectionError("redis down")]

    @staticmethod
    def _telemetry(write_error, breach=None):
        from services.voice_realtime_telemetry import CapBreachError, DisconnectReason

        t = MagicMock()
        t.get_session_strict = AsyncMock(return_value=None)  # no record: the write is allowed (#23695)
        t.record_response_done = AsyncMock(side_effect=write_error)
        t.session_end = AsyncMock(side_effect=write_error)
        exc = CapBreachError(DisconnectReason.COST_CAP, "internal: $5.00") if breach else None
        t.check_caps = AsyncMock(side_effect=exc)
        return t

    @staticmethod
    def _post(client: TestClient, telemetry, path: str, body: dict):
        with patch("services.voice_realtime_telemetry.get_voice_realtime_telemetry", return_value=telemetry):
            return client.post(f"/api/voice/realtime/session/s1/{path}", json=body)

    @pytest.mark.parametrize("error", _ERRORS)
    def test_response_done_still_checks_the_caps_when_the_usage_write_fails(self, client, error, caplog):
        t = self._telemetry(error)
        response = self._post(client, t, "response_done", {})
        assert response.status_code == 200 and response.json() == {"status": "ok"}
        t.check_caps.assert_awaited_once_with("s1")
        assert "session_id=s1" in caplog.text

    @pytest.mark.parametrize("error", _ERRORS)
    def test_response_done_cap_breach_still_ends_the_session_when_the_write_fails(self, client, error):
        t = self._telemetry(error, breach=True)
        response = self._post(client, t, "response_done", {})
        # a fixed notice for the reason, never the exception's own text
        notice = {"status": "cap_breach", "reason": "cost_cap", "message": "session ended: cost limit reached"}
        assert response.status_code == 200 and response.json() == notice
        t.check_caps.assert_awaited_once_with("s1")
        t.session_end.assert_awaited_once()  # attempted even though it fails too

    @pytest.mark.parametrize("error", _ERRORS)
    def test_end_returns_cleanly_when_the_telemetry_write_fails(self, client, error, caplog):
        t = self._telemetry(error)
        response = self._post(client, t, "end", {"reason": "normal"})
        assert response.status_code == 200 and response.json()["session_id"] == "s1"
        t.session_end.assert_awaited_once()
        assert "session_id=s1" in caplog.text


class TestHandshakeFormat:
    """#23697 -- the request the browser builds, the answer it reads, and who decides the session configuration."""

    _BROWSER_SESSION = '{"model": "browser-choice", "tools": [{"name": "x"}], "max_output_tokens": 999999}'

    @staticmethod
    def _negotiate(client: TestClient, **request):
        upstream = _patch_http_client(_mock_upstream(201, _SDP_ANSWER))
        key = patch("voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key", return_value="sk-test")
        with key, upstream as tracked:
            return client.post("/api/voice/realtime/session", **request), tracked

    def test_the_client_form_gets_the_providers_sdp_text_back(self, client: TestClient):
        response, _ = self._negotiate(client, files=_form(session="{}"))
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/sdp")
        assert response.text == _SDP_ANSWER.decode()

    def test_a_json_body_is_refused(self, client: TestClient):
        response, tracked = self._negotiate(client, json={"sdp": _SDP_OFFER})
        assert response.status_code == 422
        tracked.assert_not_called()

    @pytest.mark.parametrize("endpoint,sent", [("http://voice.example/v1", 0), ("https://voice.example/v1", 1)])
    def test_the_key_goes_to_an_https_endpoint_only(self, client: TestClient, monkeypatch, endpoint, sent):
        from autobot_shared.ssot_config import get_config

        monkeypatch.setattr(get_config().llm, "openai_endpoint", endpoint, raising=False)
        response, tracked = self._negotiate(client, files=_form(session="{}"))
        assert tracked.call_count == sent
        assert response.status_code == (200 if sent else 503)

    @pytest.mark.parametrize(
        "endpoint,configured", [("http://voice.example/v1", False), ("HTTPS://voice.example/v1", True)]
    )
    def test_a_provider_whose_endpoint_would_be_refused_is_listed_as_not_configured(
        self, client: TestClient, monkeypatch, endpoint, configured
    ):
        from autobot_shared.ssot_config import get_config

        monkeypatch.setattr(get_config().llm, "openai_endpoint", endpoint, raising=False)
        with patch("voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key", return_value="sk-test"):
            listed = client.get("/api/voice/realtime/providers").json()["providers"]
        assert [p["configured"] for p in listed if p["id"] == "openai"] == [configured]

    def test_the_server_alone_builds_the_upstream_session(self, client: TestClient):
        from autobot_shared.http_egress_guard import EGRESS_POLICY
        from autobot_shared.ssot_config import get_config

        _, tracked = self._negotiate(client, files=_form(session=self._BROWSER_SESSION))
        (method, url), kwargs = tracked.call_args.args, tracked.call_args.kwargs
        fields = {options["name"]: value for options, _headers, value in kwargs["data"]._fields}
        assert method == "POST"
        assert url == get_config().llm.openai_endpoint.rstrip("/") + "/realtime/calls"
        assert set(fields) == {"sdp", "session"} and "OpenAI-Beta" not in kwargs["headers"]
        assert kwargs["guard_egress"] is EGRESS_POLICY and kwargs["allow_redirects"] is False
        sent = json.loads(fields["session"])
        assert set(sent) == {"type", "model"} and sent["type"] == "realtime"
        assert sent["model"] != "browser-choice"

    @pytest.mark.parametrize(
        "status,message", [(401, "Could not reach the voice service"), (500, "Could not reach the voice service")]
    )
    def test_a_refused_handshake_does_not_echo_the_providers_words(self, client: TestClient, status, message):
        upstream = _patch_http_client(_mock_upstream(status, b"provider detail"))
        key = patch("voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key", return_value="sk-test")
        with key, upstream:
            response = client.post("/api/voice/realtime/session", files=_form())
        assert response.json()["detail"]["message"] == message

    def test_a_4xx_logs_the_providers_code_and_message_redacted(self, client: TestClient, caplog):
        echoed = "sk-" + "a1B2" * 12
        body = json.dumps({"error": {"code": "invalid_value", "message": f"bad key {echoed}\r\nforged line"}})
        upstream = _patch_http_client(_mock_upstream(400, body.encode()))
        key = patch("voice_processing.realtime.openai_provider.OpenAIRealtimeProvider._api_key", return_value="sk-test")
        with key, upstream:
            response = client.post("/api/voice/realtime/session", files=_form())
        assert "code=invalid_value message=bad key" in caplog.text
        assert echoed not in caplog.text and "\r\nforged line" not in caplog.text
        assert response.json()["detail"]["message"] == "Could not reach the voice service"
