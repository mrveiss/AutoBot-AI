# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
OpenAI Realtime provider (Issue #9025) — first concrete RealtimeVoiceProvider.

Wraps the existing SDP-proxy upstream call (originally inline in
``api.realtime_session``, GH#7342) behind the provider abstraction. It sends the
browser's SDP offer and a server-built session configuration as multipart to
OpenAI's Realtime API with the server-side OPENAI_API_KEY injected and returns
the SDP answer (#23697). The key never reaches the browser.

Format: the provider's "Realtime API with WebRTC" guide, unified interface.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any
from urllib.parse import urlsplit

import aiohttp

from autobot_shared.http_egress_guard import EGRESS_POLICY
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.security.redaction import safe_log_text
from autobot_shared.ssot_config import get_config
from autobot_shared.ssot_value import declared_default
from voice_processing.realtime.base import (
    RealtimeCapabilities,
    RealtimeNegotiation,
    RealtimeProviderError,
    RealtimeTransport,
    RealtimeVoiceProvider,
)

logger = get_logger(__name__)

_OPENAI_REALTIME_PATH = "/realtime/calls"  # under the configured OpenAI endpoint
_CALL_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")  # it goes into a URL path
#: Hang-up answers after which the call is over; 404 and 410 say it already was.
_CALL_OVER_STATUSES = (200, 201, 204, 404, 410)
_HANGUP_TIMEOUT_SECONDS = 15


def _provider_error_text(body: bytes) -> str:
    """The provider's error code and message for a log line: redacted, control characters escaped, truncated."""
    try:
        error = json.loads(body)["error"]
        text = f"code={error.get('code') or error.get('type')} message={error.get('message')}"
    except (ValueError, KeyError, TypeError, AttributeError):
        text = body.decode("utf-8", errors="replace")
    return safe_log_text(text)


def _call_id(location: object) -> str | None:
    """The call id a ``Location`` header names (``.../calls/<id>``), or None when it names none."""
    if not isinstance(location, str):
        return None
    try:
        parts = urlsplit(location).path.split("/")
    except ValueError:
        return None
    if len(parts) < 2 or parts[-2] != "calls" or not _CALL_ID.fullmatch(parts[-1]):
        return None
    return parts[-1]


class OpenAIRealtimeProvider(RealtimeVoiceProvider):
    """OpenAI Realtime WebRTC provider (used only when chosen)."""

    provider_id = "openai"

    @property
    def provider_name(self) -> str:
        return "OpenAI Realtime"

    @property
    def is_configured(self) -> bool:
        from services.provider_key_vault import VaultKeyUnavailableError

        try:
            return bool(self._api_key()) and self._endpoint_is_https()
        except VaultKeyUnavailableError as exc:  # #18094: reported unconfigured here; negotiate() raises the reason
            logger.error("OpenAI Realtime unavailable: %s", exc)
            return False

    @property
    def capabilities(self) -> RealtimeCapabilities:
        return RealtimeCapabilities(
            transport=RealtimeTransport.WEBRTC,
            supports_tools=True,
            supports_audio_output=True,
            supports_cost_tracking=True,
            supports_hangup=True,
        )

    @staticmethod
    def _api_key() -> str:
        """Return the OpenAI API key: env (via ssot_config), then the System vault.

        Exactly two tiers -- no third ``os.environ.get(...)`` fallback.
        ``cfg.llm.openai_api_key`` is itself populated straight from
        ``os.environ``/``.env`` at load, so once it is non-empty an unconditional
        literal ``os.environ`` re-read could only ever repeat the same value:
        nothing in this codebase mutates ``os.environ`` for ``OPENAI_API_KEY`` at
        runtime, and a process's environment does not change out from under it
        externally, so the two can never diverge within one process lifetime. A
        prior revision of this method carried such a tail; it was dead code that
        could not fire, removed rather than kept as a decoration (#15269 review,
        #15280: naming the field here no longer trips the resolution-path guard).

        Found during #15269's guard sweep: a key captured through the setup wizard
        resolved for every other OpenAI consumer but silently failed realtime voice
        negotiation, since this call site never consulted the vault seam.
        """
        from services.provider_key_vault import resolve_provider_key

        cfg = get_config()
        return resolve_provider_key("OPENAI_API_KEY", cfg.llm.openai_api_key)

    @staticmethod
    def _model() -> str:
        cfg = get_config()
        return cfg.misc.voice_realtime_model or declared_default("misc.voice_realtime_model")

    @staticmethod
    def _endpoint_is_https() -> bool:
        """Whether the endpoint may be sent the API key; one that may not is reported as not configured."""
        if urlsplit(get_config().llm.openai_endpoint).scheme.lower() == "https":
            return True
        # Once: every provider listing asks.
        log_once(
            logger,
            logging.ERROR,
            "realtime-endpoint-not-https",
            "AUTOBOT_OPENAI_ENDPOINT is not an https address; realtime voice is unavailable",
        )
        return False

    @classmethod
    def _url(cls) -> str:
        """The upstream address. The request carries the API key, so an endpoint that is not https is refused."""
        if not cls._endpoint_is_https():
            raise RealtimeProviderError("Voice service not available: its endpoint must use HTTPS", status=503)
        return get_config().llm.openai_endpoint.rstrip("/") + _OPENAI_REALTIME_PATH

    async def negotiate(
        self,
        *,
        offer: str,
        tools: list[dict[str, Any]],
        session_id: str,
        model: str | None = None,
    ) -> RealtimeNegotiation:
        """Proxy the SDP offer to OpenAI Realtime and return the SDP answer.

        The session is built here: the model, the tools and the tool choice, which decide cost and what the
        model may try, come from the server only (#23697, #23707).
        """
        api_key = self._api_key()
        if not api_key:
            logger.error("OPENAI_API_KEY not configured — cannot proxy SDP offer")
            raise RealtimeProviderError("Voice service not available: API key not configured", status=503)

        url = self._url()  # before the key is put on anything
        form = aiohttp.FormData()
        form.add_field("sdp", offer, content_type="application/sdp")
        form.add_field("session", self._session(tools, model), content_type="application/json")
        headers = {"Authorization": f"Bearer {api_key}"}

        body, location = await self._post(url, form, headers)
        return RealtimeNegotiation(answer=body, media_type="application/sdp", call_id=_call_id(location))

    def _session(self, tools: list[dict[str, Any]], model: str | None) -> str:
        """The session configuration the call is opened with, as JSON."""
        choice = "auto" if tools else "none"
        return json.dumps({"type": "realtime", "model": model or self._model(), "tools": tools, "tool_choice": choice})

    async def end_call(self, call_id: str) -> None:
        """Hang the call up. Same endpoint, egress policy and key as the negotiation, and no redirects."""
        if not _CALL_ID.fullmatch(call_id):
            raise RealtimeProviderError("Refusing a malformed call id")
        api_key = await asyncio.to_thread(self._api_key)
        if not api_key:
            raise RealtimeProviderError("Voice service not available: API key not configured", status=503)

        url = f"{self._url()}/{call_id}/hangup"
        from autobot_shared.http_client import get_http_client

        async with get_http_client().tracked_request(
            "POST",
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=aiohttp.ClientTimeout(total=_HANGUP_TIMEOUT_SECONDS),
            guard_egress=EGRESS_POLICY,
            allow_redirects=False,
        ) as upstream:
            if upstream.status not in _CALL_OVER_STATUSES:
                self._raise_for_status(upstream.status, await upstream.read())

    async def _post(self, url: str, form: aiohttp.FormData, headers: dict[str, str]) -> tuple[bytes, str | None]:
        """POST the offer upstream: the answer and its ``Location``; upstream failures become provider errors."""
        timeout = aiohttp.ClientTimeout(connect=30, total=60)
        try:
            from autobot_shared.http_client import get_http_client

            # The endpoint is configurable and the request carries the API key: egress policy, and no redirects.
            async with get_http_client().tracked_request(
                "POST",
                url,
                data=form,
                headers=headers,
                timeout=timeout,
                guard_egress=EGRESS_POLICY,
                allow_redirects=False,
            ) as upstream:
                body = await upstream.read()
                self._raise_for_status(upstream.status, body)
                return body, upstream.headers.get("Location")
        except RealtimeProviderError:
            raise
        except aiohttp.ClientError as exc:
            logger.error("Network error proxying SDP offer: %s", exc)
            raise RealtimeProviderError("Network error contacting voice service", status=502)

    @staticmethod
    def _raise_for_status(status: int, body: bytes) -> None:
        """Map upstream HTTP status to a RealtimeProviderError (502 on failure)."""
        if status in (200, 201):
            return
        logger.warning("OpenAI Realtime API returned %s: %s", status, _provider_error_text(body))
        if status == 401:
            raise RealtimeProviderError("Upstream authentication failed", status=502)
        if status >= 500:
            raise RealtimeProviderError(f"Upstream error: {status}", status=502)
        refused = status in (400, 422)  # the request itself; not authentication, quota or a server fault
        raise RealtimeProviderError(f"Unexpected upstream status: {status}", status=502, refused=refused)
