# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The management-plane SSH identity, bound once for every settings model that reads it (#21925).

``AUTOBOT_SSH_KEY`` and ``AUTOBOT_SSH_USER`` were bound by two fields each: ``PathConfig`` (the
management scripts) and ``TLSConfig`` (the PKI code). One variable set two attributes, and an
operator could not tell which a service read. Both models now inherit the pair from here, so the
alias is declared by exactly one field (``repo_tests/env_planes_agree_on_defaults_17419_test.py``).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from autobot_shared.ssot_checked_values import checked_port
from autobot_shared.ssot_paths import ssot_env_file

DEFAULT_SSH_USER = "autobot"
# The port ``sshd`` listens on when a node row does not name one (#22391). The one place the literal lives.
DEFAULT_SSH_PORT = 22


def _default_management_ssh_key() -> str:
    return str(Path.home() / ".ssh" / "autobot_key")


class SSHIdentitySettings(BaseSettings):
    """Fields shared by ``PathConfig`` and ``TLSConfig``; each subclass reads them as its own attribute."""

    model_config = SettingsConfigDict(env_file=ssot_env_file(), env_file_encoding="utf-8", extra="ignore")

    # Management-plane SSH key (#14173), DISTINCT from ``PathConfig.ssh_key_path`` (the service
    # account's key under /etc/autobot/ssh, #12429). ``setup-ssh-keys.sh`` generates this one under
    # the operator's own $HOME, and ~24 scripts read AUTOBOT_SSH_KEY with a $HOME-relative fallback,
    # so it must not collapse onto the /etc default. The PKI code reads it as ``ssh_key_path``.
    management_ssh_key_path: str = Field(
        default_factory=_default_management_ssh_key,
        alias="AUTOBOT_SSH_KEY",
        description="Path to the management-plane SSH key for VM access",
    )

    # The 'autobot' operational account (ansible.cfg remote_user, inventory ansible_user).
    ssh_user: str = Field(default=DEFAULT_SSH_USER, alias="AUTOBOT_SSH_USER", description="SSH user for VM access")

    # Fallback for a node whose own ``ssh_port`` is unset (#22391); read through ``effective_ssh_port``.
    ssh_port: int = Field(
        default=DEFAULT_SSH_PORT, alias="AUTOBOT_SSH_PORT", description="Default SSH port for nodes that set none"
    )

    @field_validator("ssh_port", mode="wrap")
    @classmethod
    def _an_ssh_port_number(cls, value: Any, handler: Any, info: Any) -> Any:
        return checked_port(cls, value, handler, info)


@lru_cache(maxsize=1)
def _default_ssh_port() -> int:
    return SSHIdentitySettings().ssh_port


def effective_ssh_port(node_port: int | str | None = None) -> int:
    """The node's own SSH port, or the configured default when it is unset or 0 (#22391)."""
    return int(node_port) if node_port else _default_ssh_port()


@lru_cache(maxsize=1)
def _default_ssh_user() -> str:
    return SSHIdentitySettings().ssh_user


def effective_ssh_user(node_user: str | None = None) -> str:
    """The node's own SSH login user, or the configured default when it is unset or empty (#22391)."""
    return node_user or _default_ssh_user()
