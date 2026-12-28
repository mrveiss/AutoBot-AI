# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a VNC server of this project accepts as a login: one home for every place that starts one (#13148).

Python reads ``config.misc.vnc_login_methods``. Shell scripts call ``ssot_vnc_security_types`` of
``autobot-infrastructure/shared/scripts/lib/ssot-config.sh``. The Ansible role ``vnc`` reads the setting on the control
node and checks it there. ``repo_tests/vnc_one_home_13148_test.py`` holds the copies of the default together.
"""

from __future__ import annotations

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings

#: The type whose password file ``vncpasswd`` writes, and the only one the desktop proxy can answer.
_PROXY_LOGIN = "VncAuth"


class VncSettings(BaseSettings):
    """The setting as it was given, and ``config.misc.vnc_login_methods``, the checked list a server is started with."""

    #: TigerVNC's ``-SecurityTypes``: ``TLSVnc`` is the same password inside an encrypted connection.
    vnc_security_types: str = Field(default="VncAuth,TLSVnc", alias="AUTOBOT_VNC_SECURITY_TYPES")

    @field_validator("vnc_security_types", mode="before")
    @classmethod
    def _trimmed_or_the_default(cls, value: object) -> object:
        """Spaces around the list are dropped and a blank one is unset, as in the shell library and in the role."""
        if not isinstance(value, str):
            return value
        return value.strip() or cls.model_fields["vnc_security_types"].default

    @property
    def vnc_login_methods(self) -> str:
        """The list; ``ValueError`` if it lets anybody in (``None``, ``TLSNone``, ``X509None``) or locks the proxy out.

        Checked where a server is started, not when the settings load: a typo here must not keep the backend or the
        SLM from starting.
        """
        value = self.vnc_security_types
        types = value.split(",")
        if _PROXY_LOGIN not in types or any(not name.isalnum() or name.lower().endswith("none") for name in types):
            raise ValueError(
                f"AUTOBOT_VNC_SECURITY_TYPES must name {_PROXY_LOGIN} and no type without a password, got {value!r}"
            )
        return value
