# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a provider states about who answers a request, for whoever wants to reuse a reply (#23834).

``BaseProvider`` inherits this; a provider overrides a method only where it really differs.
"""

from __future__ import annotations

from functools import partial
from typing import Any, Dict

from autobot_shared.endpoint_identity import endpoint_without_credentials
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_hosted_models import hosted_default_model

from .models import LLMRequest
from .provider_egress import provider_base_url

logger = get_logger(__name__)


class AnswerIdentity:
    """The model, the endpoint and the credential's source behind a provider's name."""

    provider_name: str
    settings: Dict[str, Any]

    def model_sent_for(self, request: LLMRequest) -> str:
        """The model *request* is sent to: its own, else this provider's default."""
        if request.model_name:
            return request.model_name
        configured = self.settings.get("default_model") or getattr(self, "default_model", "")
        return str(configured or hosted_default_model(self.provider_name))

    def endpoint_identity(self) -> str | None:
        """Where requests go, credentials masked: "" for the SDK's own endpoint, None when it cannot be told."""
        url = endpoint_without_credentials(provider_base_url(self) or "")
        if url is None:
            return None
        return f"{url} {self.settings.get('region') or ''}".strip()

    def answers_with(self, request: LLMRequest) -> tuple[str, str] | None:
        """``(model, endpoint identity)`` that answer *request*, or None: then its reply is not shared."""
        try:
            model, endpoint = self.model_sent_for(request), self.endpoint_identity()
        except Exception as exc:  # never the message: it can hold the address
            logger.debug("%s cannot say what answers a request: %s", self.provider_name, type(exc).__name__)
            return None
        return None if not model or endpoint is None else (model, endpoint)

    async def credential_source(self) -> str | None:
        """Whose credential this call runs on, so a reply is shared only among calls on the same one.

        ``""`` is the configured API key, another value names the organisation's sign-in (never the credential or a
        digest of it). None: neither read from nor written to the shared cache, because the credentials were given
        for one run (``scoped_credentials``) or are the user's own sign-in.
        """
        from services.vault_bound_key import SCOPED_CREDENTIALS_KEY  # noqa: PLC0415  # lazy: DB stack

        if self.settings.get(SCOPED_CREDENTIALS_KEY):
            return None
        from .provider_oauth_credentials import sign_in_source  # noqa: PLC0415  # lazy: DB stack

        return await sign_in_source(self.provider_name, partial(provider_base_url, self))
