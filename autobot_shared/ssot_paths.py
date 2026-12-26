# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the SSOT settings modules look for the project root and its ``.env`` (#19356).

``autobot_shared.paths.project_root`` raises when nothing identifies a root (#14544). A settings module that
called it at import therefore could not be imported at all in, say, a container holding only ``/app/config``.
The settings modules ask here instead: the same resolver, with the fleet install root named as the fallback.

The fallback decides where ``.env`` is read and every path built on :func:`ssot_project_root`: the TLS certificate
paths, ``PathConstants`` (its data and temp directories included) and the state-tracking export.
``config.path.base_dir`` and ``config.path.code_source_dir`` do not use it and still raise when no root is
determinable, as does a relative ``AUTOBOT_LOGS_DIR``, which is relative to that base.
"""

from __future__ import annotations

import logging
from pathlib import Path

from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT
from autobot_shared.logging_once import log_once
from autobot_shared.paths import project_root_or

logger = logging.getLogger(__name__)  # stdlib: runs while the settings that configure logging are being defined

_FALLBACK_ROOT = Path(FLEET_INSTALL_ROOT)


def ssot_project_root() -> Path:
    """The project root, or the fleet install root (logged once) when none is determinable."""
    root = project_root_or(_FALLBACK_ROOT)
    if root is _FALLBACK_ROOT:
        log_once(
            logger,
            logging.WARNING,
            "project-root-fallback",
            "No project root is determinable; the settings use the install root %s. "
            "Set AUTOBOT_PROJECT_ROOT to name the root.",
            root,
        )
    return root


def ssot_env_file() -> str:
    """The ``.env`` every settings class reads: ``<project root>/.env``."""
    return str(ssot_project_root() / ".env")
