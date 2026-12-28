# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Why a VNC server cannot be started, asked before a running one is stopped (#13148)."""

from __future__ import annotations

from pathlib import Path

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config

logger = get_logger(__name__)


def vnc_start_refusal() -> dict[str, str] | None:
    """The error answer when the password file is missing or the login methods are refused, else ``None``."""
    vnc_passwd = Path.home() / ".vnc" / "passwd"
    if not vnc_passwd.exists():
        logger.error("VNC passwd file not found at %s; run vncpasswd before starting VNC server", vnc_passwd)
        message = "VNC passwd file not found. Run `vncpasswd` to create it before starting the VNC server."
        return {"status": "error", "message": message}
    try:
        _ = config.misc.vnc_login_methods
    except ValueError as error:
        logger.error("VNC server is not started: %s", error)
        return {"status": "error", "message": "AUTOBOT_VNC_SECURITY_TYPES is not a usable list; the log says why."}
    return None
