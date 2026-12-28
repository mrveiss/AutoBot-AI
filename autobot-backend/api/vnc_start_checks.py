# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Why a VNC server cannot be started, asked before a running one is stopped (#13148)."""

from __future__ import annotations

import os
from pathlib import Path

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config

logger = get_logger(__name__)

VNC_SERVER_PROGRAM = "/usr/bin/vncserver"
WEBSOCKIFY_PROGRAM = "/usr/bin/websockify"


def _has_content(path: Path) -> bool:
    """Whether *path* is a file this process can read with something in it."""
    try:
        return path.is_file() and path.stat().st_size > 0 and os.access(path, os.R_OK)
    except OSError:
        return False


def vnc_start_refusal() -> dict[str, str] | None:
    """The error answer when a program, the password file or the list of login methods cannot be used, else ``None``.

    A method name the server does not know is not seen here: only the server knows its own list.
    """
    for program, name in ((VNC_SERVER_PROGRAM, "server"), (WEBSOCKIFY_PROGRAM, "proxy")):
        if not os.access(program, os.X_OK):
            logger.error("VNC %s program %s is missing or not executable", name, program)
            return {"status": "error", "message": f"The VNC {name} program is not installed."}
    vnc_passwd = Path.home() / ".vnc" / "passwd"
    if not _has_content(vnc_passwd):
        logger.error(
            "VNC passwd file %s is missing, empty or unreadable; run vncpasswd before starting VNC server", vnc_passwd
        )
        message = (
            "VNC passwd file not found or not usable. Run `vncpasswd` to create it before starting the VNC server."
        )
        return {"status": "error", "message": message}
    try:
        _ = config.misc.vnc_login_methods
    except ValueError as error:
        logger.error("VNC server is not started: %s", error)
        return {"status": "error", "message": "AUTOBOT_VNC_SECURITY_TYPES is not a usable list; the log says why."}
    return None
