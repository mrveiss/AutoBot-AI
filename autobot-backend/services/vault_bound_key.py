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

"""A credential attribute that re-resolves from the vault on every read (#22628).

A consumer that reads a key once keeps serving the old value after a rotation in ``/secrets``.
:class:`VaultBoundKey` reads through ``resolve_provider_key`` each time, so the vault's current
value wins over config-derived fallbacks (#18094).

Precedence: an EXPLICIT key (a per-run or per-user credential, an ``api_key`` passed in settings)
always wins; the vault then beats the env/SSOT fallback. A registration-time snapshot that is itself
vault-resolved is not "explicit": register without it so the vault is read on use, or pass
``explicit_wins=False``. A vault key is never combined with a caller-chosen ``base_url`` or with
run-scoped credentials (:func:`resolve_llm_api_key`): that path fails closed.
Rotation is per process: ``_hydrated_keys`` is refreshed in the process that wrote.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Callable, Mapping

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from services.provider_key_vault import VaultKeyUnavailableError

logger = get_logger(__name__)

#: Settings flag the registry sets on run-scoped (ephemeral) providers: the caller's credentials
#: are all such a provider may use, so the system vault key is never a fallback for it.
SCOPED_CREDENTIALS_KEY = "scoped_credentials"


def resolve_vault_bound(env_var: str, config_attr: str, explicit: str = "", explicit_wins: bool = True) -> str:
    """The explicit value (when *explicit_wins*), else the vault's value for *env_var*, else config/env.

    ``""`` when the vault refuses the name.
    """
    if explicit and explicit_wins:
        return explicit
    import services.provider_key_vault as vault  # late: tests and hooks replace the resolver on it

    fallback = explicit
    if not fallback:
        fallback = _config_value(config_attr) if config_attr else os.getenv(env_var, "")
    try:
        return vault.resolve_provider_key(env_var, fallback or "") or ""
    except VaultKeyUnavailableError as exc:
        log_once(logger, logging.ERROR, f"unavailable:{env_var}", "credential %s unavailable: %s", env_var, exc)
        return ""


def resolve_llm_api_key(settings: Mapping[str, Any], system_key: Callable[[], str]) -> str | None:
    """An LLM provider's key: explicit ``api_key`` first, else ``system_key()`` (the vault over config).

    A caller-supplied ``base_url`` or run-scoped credentials close the system fallback: the vault
    (and env) key is never sent to an endpoint the caller chose, so with no explicit key it is None.
    *system_key* is a callable so the call site keeps its ``resolve_provider_key(...)`` read.
    """
    explicit = settings.get("api_key")
    if explicit:
        return explicit
    if settings.get("base_url") or settings.get(SCOPED_CREDENTIALS_KEY):
        return None
    return system_key() or None


def _config_value(config_attr: str) -> str:
    from autobot_shared.ssot_config import config

    return getattr(config, config_attr, "") or ""


class VaultBoundKey:
    """Descriptor: an assigned value wins (``explicit_wins``), else the vault's current key."""

    def __init__(self, env_var: str, config_attr: str = "", *, explicit_wins: bool = True) -> None:
        self._env_var = env_var
        self._config_attr = config_attr
        self._explicit_wins = explicit_wins
        self._slot = f"_vault_bound_{env_var}"

    def __get__(self, obj: Any, owner: Any = None) -> Any:
        if obj is None:
            return self
        explicit = obj.__dict__.get(self._slot, "")
        return resolve_vault_bound(self._env_var, self._config_attr, explicit, self._explicit_wins)

    def __set__(self, obj: Any, value: str | None) -> None:
        obj.__dict__[self._slot] = value or ""
