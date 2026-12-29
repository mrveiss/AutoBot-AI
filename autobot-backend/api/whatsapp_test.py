# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Wiring tests for the WhatsApp channel route (Issue #9007).

These verify the inbound path is actually reachable and secured:
- the router is registered in the integration router registry,
- Meta webhook signatures are verified (fail-closed),
- Meta's nested webhook envelope is flattened into adapter-ready messages,
- the gateway WhatsAppAdapter normalizes the flattened message.
"""

import hashlib
import hmac
import json
from types import SimpleNamespace

import pytest

from autobot_shared.webhook_signature import verify_webhook_signature
from initialization.router_registry.integration_routers import INTEGRATION_ROUTER_CONFIGS
from services.whatsapp_service import flatten_messages


class TestRouterRegistration:
    """The WhatsApp webhook router must be registered to be reachable."""

    def test_whatsapp_router_registered(self):
        module_paths = [cfg[0] for cfg in INTEGRATION_ROUTER_CONFIGS]
        assert "api.whatsapp" in module_paths

    def test_whatsapp_router_exposes_router(self):
        from api import whatsapp

        assert hasattr(whatsapp, "router")
        paths = {route.path for route in whatsapp.router.routes}
        assert "/whatsapp/webhook" in paths
        assert "/whatsapp/config" in paths


class TestSignatureVerification:
    """X-Hub-Signature-256 HMAC verification (Meta security requirement)."""

    def _sign(self, payload: bytes, secret: str) -> str:
        digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
        return f"sha256={digest}"

    def test_valid_signature_accepted(self):
        body = b'{"object":"whatsapp_business_account"}'
        secret = "top-secret"  # nosec B105  # test fixture
        assert verify_webhook_signature(body, self._sign(body, secret), secret) is True

    def test_tampered_body_rejected(self):
        secret = "top-secret"  # nosec B105  # test fixture
        sig = self._sign(b"original", secret)
        assert verify_webhook_signature(b"tampered", sig, secret) is False

    def test_missing_header_rejected(self):
        assert verify_webhook_signature(b"x", None, "secret") is False

    def test_missing_secret_rejected(self):
        body = b"x"
        assert verify_webhook_signature(body, self._sign(body, "secret"), "") is False

    def test_malformed_header_prefix_rejected(self):
        assert verify_webhook_signature(b"x", "md5=deadbeef", "secret") is False


class TestFlattenMessages:
    """Meta's nested envelope is flattened into adapter-ready dicts."""

    def _meta_payload(self, body_text: str) -> dict:
        return {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {
                                        "from": "15551234567",
                                        "id": "wamid.ABC",
                                        "timestamp": "1700000000",
                                        "type": "text",
                                        "text": {"body": body_text},
                                    }
                                ]
                            }
                        }
                    ]
                }
            ],
        }

    def test_text_message_flattened(self):
        flat = flatten_messages(self._meta_payload("hello bot"))
        assert len(flat) == 1
        msg = flat[0]
        assert msg["platform"] == "whatsapp"
        assert msg["from"] == "15551234567"
        assert msg["chat_id"] == "15551234567"
        assert msg["body"] == "hello bot"
        assert msg["id"] == "wamid.ABC"

    def test_non_text_message_has_empty_body(self):
        payload = self._meta_payload("ignored")
        payload["entry"][0]["changes"][0]["value"]["messages"][0]["type"] = "image"
        flat = flatten_messages(payload)
        assert flat[0]["body"] == ""
        assert flat[0]["message_type"] == "image"

    def test_empty_envelope_yields_no_messages(self):
        assert flatten_messages({"entry": []}) == []
        assert flatten_messages({}) == []

    def test_media_message_carries_media_id(self):
        # Media messages must surface the Graph API media object id so the
        # webhook can download/reference it (GH#10267).
        payload = self._meta_payload("ignored")
        msg = payload["entry"][0]["changes"][0]["value"]["messages"][0]
        msg["type"] = "image"
        msg.pop("text", None)
        msg["image"] = {"id": "media-123", "mime_type": "image/jpeg"}
        flat = flatten_messages(payload)
        assert flat[0]["body"] == ""
        assert flat[0]["message_type"] == "image"
        assert flat[0]["media_id"] == "media-123"


class TestMediaRoutingMetadata:
    """Inbound media is attached as lightweight references, never raw bytes (GH#10481)."""

    @pytest.mark.asyncio
    async def test_media_attached_as_references_not_raw_bytes(self, monkeypatch):
        from api import whatsapp as wa

        captured: dict = {}

        async def fake_process(message, **kwargs):
            captured["message"] = message
            return SimpleNamespace(content="ack")

        async def fake_send(to, text):
            captured["sent"] = (to, text)

        # process_chat_message / history / singleton are imported lazily inside the
        # function, so patch them at their source modules.
        monkeypatch.setattr("api.chat.process_chat_message", fake_process)
        monkeypatch.setattr(wa, "send_whatsapp_response", fake_send)
        monkeypatch.setattr("utils.chat_utils.get_chat_history_manager", lambda req: object())
        monkeypatch.setattr("utils.lazy_singleton.lazy_init_singleton", lambda state, name, cls: object())

        # Drive through the REAL adapter so file_type/placeholder are validated against
        # actual normalized metadata, not a hand-built namespace (GH#10481).
        from services.gateway.gateway_manager import GatewayManager

        unified = await GatewayManager().normalize_message(
            {
                "platform": "whatsapp",
                "from": "15551234567",
                "chat_id": "15551234567",
                "body": "",
                "id": "wamid.X",
                "timestamp": "1700000000",
                "message_type": "image",
                "media_id": "media-123",
            }
        )
        # Adapter must carry the message type through (regression guard).
        assert unified.metadata.get("message_type") == "image"
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))

        await wa._route_to_chat_and_reply(
            request,
            unified,
            media_bytes=b"\x89PNG\x00\x01\x02",
            media_mime_type="image/png",
            media_id="media-123",
        )

        # Caption-less media must still produce a valid (>=1 char) content — otherwise
        # ChatMessage raises ValidationError and the inbound batch is dropped (GH#10481).
        assert captured["message"].content == "[image attachment]"

        meta = captured["message"].metadata
        # Lightweight references attached (mirrors telegram_adapter's has_file pattern).
        assert meta["has_file"] is True
        assert meta["media_id"] == "media-123"
        assert meta["mime_type"] == "image/png"
        assert meta["file_type"] == "image"
        assert meta["file_size"] == 7
        # Regression GH#10481: raw bytes must NOT be persisted in chat metadata.
        assert "file_bytes" not in meta
        # The full metadata must be JSON-serializable — this is the persistence path
        # (chat_history/security.py:_encrypt_data uses json.dumps with no default=str).
        json.dumps(meta)
        assert captured["sent"] == ("15551234567", "ack")


class TestGatewayNormalization:
    """The flattened message normalizes through the gateway WhatsAppAdapter."""

    @pytest.mark.asyncio
    async def test_flattened_message_normalizes(self):
        from services.gateway.gateway_manager import GatewayManager

        gateway = GatewayManager()
        raw = {
            "platform": "whatsapp",
            "from": "15551234567",
            "chat_id": "15551234567",
            "body": "hi",
            "id": "wamid.X",
            "timestamp": "1700000000",
            "message_type": "text",
        }
        unified = await gateway.normalize_message(raw)
        assert unified.platform == "whatsapp"
        assert unified.user_id == "15551234567"
        assert unified.message == "hi"


class TestRoundTripSignatureOverRealPayload:
    """End-to-end: a signed Meta payload verifies and flattens to one message."""

    def test_signed_payload_verifies_and_flattens(self):
        secret = "app-secret"  # nosec B105  # test fixture
        payload = {
            "entry": [
                {
                    "changes": [
                        {"value": {"messages": [{"from": "1", "id": "m", "type": "text", "text": {"body": "yo"}}]}}
                    ]
                }
            ]
        }
        raw = json.dumps(payload).encode("utf-8")
        sig = "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        assert verify_webhook_signature(raw, sig, secret) is True
        flat = flatten_messages(json.loads(raw.decode("utf-8")))
        assert len(flat) == 1 and flat[0]["body"] == "yo"


class TestWebhookRouteSignatureRejection18464:
    """#18464: a bad or non-ASCII signature header is a 403 from the route, never a 500."""

    @pytest.mark.parametrize("header", ["sha256=deadbeef", "sha256=é" + "€" * 63, "md5=x"])
    def test_route_answers_403(self, header):
        from unittest.mock import AsyncMock, patch

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from api import whatsapp

        app = FastAPI()
        app.include_router(whatsapp.router)
        client = TestClient(app, raise_server_exceptions=False)
        # A test value, not a credential.
        with patch.object(whatsapp, "get_whatsapp_app_secret", AsyncMock(return_value="app-secret")):  # nosec B105
            resp = client.post(
                "/whatsapp/webhook",
                content=b"{}",
                headers={"X-Hub-Signature-256": header.encode("utf-8")},
            )
        assert resp.status_code == 403


class TestWebhookUnreadableSecret17981:
    """#17981: a stored secret that cannot be decrypted is closed exactly like an unset one (503)."""

    @pytest.mark.parametrize(
        ("getter", "method", "path"),
        [
            ("get_whatsapp_app_secret", "post", "/whatsapp/webhook"),
            (
                "get_whatsapp_verify_token",
                "get",
                "/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=x&hub.challenge=1",
            ),
        ],
    )
    def test_route_answers_503(self, getter, method, path):
        from unittest.mock import AsyncMock, patch

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from api import whatsapp
        from autobot_shared.field_encryption import FieldDecryptionError
        from initialization.credential_handlers import CREDENTIAL_UNREADABLE, register_credential_handlers

        app = FastAPI()
        register_credential_handlers(app)
        app.include_router(whatsapp.router)
        client = TestClient(app, raise_server_exceptions=False)
        with patch.object(whatsapp, getter, AsyncMock(side_effect=FieldDecryptionError("redis:k: unreadable"))):
            resp = getattr(client, method)(path, **({"content": b"{}"} if method == "post" else {}))
        assert resp.status_code == 503
        assert resp.json() == {"detail": CREDENTIAL_UNREADABLE}, "one shape for an unreadable credential on every route"


class TestVerifyTokenUsesSecureCompare20761:
    """#20761: the Meta subscription challenge compares the verify token through secure_compare."""

    def _client(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from api import whatsapp

        app = FastAPI()
        app.include_router(whatsapp.router)
        return TestClient(app, raise_server_exceptions=False)

    def test_verify_goes_through_secure_compare(self):
        from unittest.mock import AsyncMock, patch

        from api import whatsapp

        path = "/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=sent&hub.challenge=42"
        with (
            # A test value, not a credential.
            patch.object(whatsapp, "get_whatsapp_verify_token", AsyncMock(return_value="stored")),  # nosec B105
            patch.object(whatsapp, "secure_compare", return_value=True) as compare,
        ):
            resp = self._client().get(path)
        compare.assert_called_once_with("sent", "stored")
        assert resp.status_code == 200 and resp.text == "42"

    def test_non_ascii_token_is_refused_not_a_500(self):
        from unittest.mock import AsyncMock, patch

        from api import whatsapp

        path = "/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=%C3%A9&hub.challenge=1"
        # A test value, not a credential.
        with patch.object(whatsapp, "get_whatsapp_verify_token", AsyncMock(return_value="stored")):  # nosec B105
            assert self._client().get(path).status_code == 403

    @pytest.mark.parametrize(
        "query",
        [
            "hub.mode=subscribe&hub.challenge=42",
            "hub.mode=unsubscribe&hub.verify_token=stored&hub.challenge=42",
            "hub.verify_token=stored&hub.challenge=42",
        ],
    )
    def test_a_missing_token_or_a_non_subscribe_mode_is_a_403(self, query):
        from unittest.mock import AsyncMock, patch

        from api import whatsapp

        # A test value, not a credential.
        with patch.object(whatsapp, "get_whatsapp_verify_token", AsyncMock(return_value="stored")):  # nosec B105
            resp = self._client().get(f"/whatsapp/webhook?{query}")
        assert resp.status_code == 403 and "42" not in resp.text
