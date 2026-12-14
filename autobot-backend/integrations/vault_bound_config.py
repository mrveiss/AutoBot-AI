# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An ``IntegrationConfig`` whose ``token`` is re-resolved from the vault on every read (#22628).

The Slack and Discord integrations read ``self.config.token`` at each call, so binding the token
to its vault name here lets a rotation in ``/secrets`` take effect without rebuilding them. The
token the config was built with is the fallback behind the vault, never ahead of it.
"""

from __future__ import annotations

from typing import Any

from integrations.base import IntegrationConfig
from services.vault_bound_key import resolve_vault_bound

_TOKEN_ENV_KEY = "token_env_var"  # nosec B105  # the vault name, not a credential


class VaultBoundIntegrationConfig(IntegrationConfig):
    """``IntegrationConfig`` with ``token`` bound to the vault name held in ``extra``."""

    @classmethod
    def for_token(cls, env_var: str, token: str | None = None, **fields: Any) -> "VaultBoundIntegrationConfig":
        """A config whose ``token`` is the vault's *env_var*, falling back to *token*."""
        extra = {**fields.pop("extra", {}), _TOKEN_ENV_KEY: env_var}
        return cls(token=token or None, extra=extra, **fields)

    def __getattribute__(self, name: str) -> Any:
        value = super().__getattribute__(name)
        if name != "token":
            return value
        env_var = super().__getattribute__("extra").get(_TOKEN_ENV_KEY)
        if not env_var:
            return value
        return resolve_vault_bound(env_var, "", value or "", explicit_wins=False) or None
