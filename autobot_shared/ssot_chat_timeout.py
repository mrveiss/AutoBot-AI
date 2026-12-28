# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The ``/chat`` whole-turn timeout setting, split out of ``ssot_config.MiscConfig`` (#23503).

``AUTOBOT_CHAT_TIMEOUT`` overrides it; unset, it follows ``TimeoutConfig.llm_long``. That default is read with the
same ``_env_file`` selection as the ``MiscConfig`` being built, so an isolated ``MiscConfig(_env_file=None)`` does not
pick up a value from, or fail on, the project ``.env`` it excluded.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

from pydantic import Field
from pydantic_settings import BaseSettings
from pydantic_settings.sources import ENV_FILE_SENTINEL

#: The ``_env_file`` the settings object under construction was given; the sentinel means "the class default".
_ENV_FILE: ContextVar[Any] = ContextVar("chat_timeout_env_file", default=ENV_FILE_SENTINEL)


def _default_chat_timeout() -> int:
    """``TimeoutConfig.llm_long`` under the dotenv selection of the settings object being built."""
    from autobot_shared.ssot_config import (  # lazy: ssot_config imports this module
        MIN_LLM_TIMEOUT_SECONDS,
        TimeoutConfig,
    )

    # ``_env_file`` is a BaseSettings init option the generated signature does not declare, hence the mapping.
    llm_long = TimeoutConfig(**{"_env_file": _ENV_FILE.get()}).llm_long
    return max(MIN_LLM_TIMEOUT_SECONDS, int(llm_long))  # a sub-second llm_long must not become a 0s turn


class ChatTimeoutSettings(BaseSettings):
    """The ``config.misc.chat_timeout`` field."""

    chat_timeout: int = Field(default_factory=_default_chat_timeout, alias="AUTOBOT_CHAT_TIMEOUT")

    def __init__(self, **values: Any) -> None:
        token = _ENV_FILE.set(values.get("_env_file", ENV_FILE_SENTINEL))
        try:
            super().__init__(**values)
        finally:
            _ENV_FILE.reset(token)
