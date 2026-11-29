# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A credential attribute that re-resolves from the vault on every read (#22628).

A consumer that reads a key once keeps serving the old value after a rotation in ``/secrets``.
:class:`LazyProviderKey` reads through ``resolve_provider_key`` each time, so the vault's current
value wins. A value assigned to the attribute (a constructor argument, a settings entry) is only
the fallback behind the vault, matching ``resolve_provider_key``'s order (#18094): the vault is the
single home. Rotation is per process: ``_hydrated_keys`` is refreshed in the process that wrote.
"""

from __future__ import annotations

import os
from typing import Any

from autobot_shared.logging_manager import get_logger
from services.provider_key_vault import VaultKeyUnavailableError, resolve_provider_key

logger = get_logger(__name__)


def resolve_vault_bound(env_var: str, config_attr: str, explicit: str = "") -> str:
    """The vault's value for *env_var*, else *explicit*, else the config/env fallback; ``""`` when refused."""
    fallback = explicit
    if not fallback:
        fallback = _config_value(config_attr) if config_attr else os.getenv(env_var, "")
    try:
        return resolve_provider_key(env_var, fallback or "") or ""
    except VaultKeyUnavailableError as exc:
        logger.error("credential %s unavailable: %s", env_var, exc)
        return ""


def _config_value(config_attr: str) -> str:
    from autobot_shared.ssot_config import config

    return getattr(config, config_attr, "") or ""


class LazyProviderKey:
    """Descriptor: the vault-first key resolved on every read; an assigned value is the fallback."""

    def __init__(self, env_var: str, config_attr: str = "") -> None:
        self._env_var = env_var
        self._config_attr = config_attr
        self._slot = f"_vault_bound_{env_var}"

    def __get__(self, obj: Any, owner: Any = None) -> Any:
        if obj is None:
            return self
        return resolve_vault_bound(self._env_var, self._config_attr, obj.__dict__.get(self._slot, ""))

    def __set__(self, obj: Any, value: str | None) -> None:
        obj.__dict__[self._slot] = value or ""
