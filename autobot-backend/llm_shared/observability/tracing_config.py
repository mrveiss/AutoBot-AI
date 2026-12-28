# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Pydantic-settings config classes for optional LangFuse and LangSmith tracing (GH#9012).

Both classes implement an `.enabled` property that gates client construction —
callers must check `.enabled` before instantiating the observer.
"""

from __future__ import annotations

import logging

from pydantic_settings import BaseSettings

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.secret_redaction import RedactedReprMixin
from services.provider_key_vault import VaultKeyUnavailableError, resolve_provider_key, vault_has_been_read

logger = get_logger(__name__)

_LANGSMITH_KEY_NAME = "LANGSMITH_API_KEY"  # vault name, #23412  # pragma: allowlist secret  # nosec B105


class LangFuseTracingConfig(RedactedReprMixin, BaseSettings):
    host: str = ""
    public_key: str = ""
    secret_key: str = ""

    model_config = {"env_prefix": "LANGFUSE_", "extra": "ignore"}

    @property
    def enabled(self) -> bool:
        return bool(self.host and self.public_key and self.secret_key)

    @property
    def registrable(self) -> bool:
        """Whether an observer is registered at import: its settings come from the env and do not change."""
        return self.enabled

    @property
    def key_known(self) -> bool:
        """Always: the settings come from the env."""
        return True


class LangSmithTracingConfig(RedactedReprMixin, BaseSettings):
    api_url: str = "https://api.smith.langchain.com"
    project: str = "autobot"

    model_config = {"env_prefix": "LANGSMITH_", "extra": "ignore"}

    @property
    def api_key(self) -> str:
        """The vaulted key, resolved on every read (#23412); the env is never read.

        A rotation is seen by the worker that handled it; other workers see it after a restart (#22628).
        """
        try:
            return resolve_provider_key(_LANGSMITH_KEY_NAME, "")
        except VaultKeyUnavailableError:
            msg = "LangSmith tracing: vault key %s is unavailable; tracing disabled"
            # Read on every request, so the outage is logged once, not per call.
            log_once(logger, logging.ERROR, f"unavailable:{_LANGSMITH_KEY_NAME}", msg, _LANGSMITH_KEY_NAME)
            return ""

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    @property
    def key_known(self) -> bool:
        """Whether asking for the key reads only what this process already holds."""
        return vault_has_been_read()

    @property
    def registrable(self) -> bool:
        """Enabled, or the key is not yet known: then a dormant observer picks it up later (#23412).

        Registration runs only at import, which never reads the vault (that would start threads and a
        database engine inside ``import llm_shared``), and skipping an unread or unanswering vault would
        disable tracing until restart.
        """
        if not self.key_known:
            return True
        try:
            return bool(resolve_provider_key(_LANGSMITH_KEY_NAME, ""))
        except VaultKeyUnavailableError:
            return True
