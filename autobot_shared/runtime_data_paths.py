# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One redirect point for writers whose production data directory is their own, not the data-root SSOT (#22259).

Several writers default to a directory that is NOT ``PathConstants.DATA_DIR`` in production: the current working
directory's ``data/`` (systemd: ``<install>/autobot-backend/data``; container: ``/app/data``), or
``<autobot-backend>/data``. Moving them onto the data-root SSOT would silently hide existing stored data
(production path consolidation is #18308 and needs an updater migration), so each keeps its exact production
default and passes it through :func:`runtime_data_dir`. Production never sets :data:`REDIRECT`, so the default
is returned unchanged; the test isolation fixture sets it to a ``tmp_path`` so nothing lands in the repo.
"""

from __future__ import annotations

import os
from pathlib import Path

REDIRECT: Path | None = None
# The same redirect for a child process (a test that spawns the backend): REDIRECT cannot cross the exec.
REDIRECT_ENV = "AUTOBOT_RUNTIME_DATA_REDIRECT"


def runtime_data_dir(default: Path) -> Path:
    """``default`` unchanged, unless a test redirected the runtime data directory."""
    if REDIRECT is not None:
        return REDIRECT
    inherited = os.environ.get(REDIRECT_ENV)
    return Path(inherited) if inherited else default
