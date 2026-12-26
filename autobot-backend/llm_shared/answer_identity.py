# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a provider states about who answers a request, for whoever wants to reuse a reply (#23834).

``BaseProvider`` inherits this; a provider overrides a method only where it really differs.
"""

from __future__ import annotations

from typing import Any, Dict

from autobot_shared.endpoint_identity import endpoint_without_credentials
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_hosted_models import hosted_default_model

from .models import LLMRequest
from .provider_egress import provider_base_url

logger = get_logger(__name__)


class AnswerIdentity:
    """The model, the endpoint and the credential kind behind a provider's name."""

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

    async def uses_own_credential(self) -> bool:
        """True when this call runs on one run's or one user's own credential.

        Such a reply is neither read from nor written to the shared cache: the credentials were given for one run
        (the registry marks those providers ``scoped_credentials``), or the user has a provider sign-in of their own.
        """
        if self.settings.get("scoped_credentials"):
            return True
        from .provider_oauth_credentials import user_has_own_sign_in  # noqa: PLC0415  # lazy: DB stack

        return await user_has_own_sign_in(self.provider_name)
