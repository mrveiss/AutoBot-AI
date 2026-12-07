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

from pathlib import Path

from autobot_shared.paths import project_root

REDIRECT: Path | None = None


def runtime_data_dir(default: Path) -> Path:
    """``default`` unchanged, unless a test redirected the runtime data directory."""
    return default if REDIRECT is None else REDIRECT


def chromadb_data_dir() -> Path:
    """The local ChromaDB store, ``<project root>/data/chromadb``: the one spelling of that directory (#18143).

    Resolved through :func:`runtime_data_dir`, so production keeps this exact default and a test that redirects the
    runtime data directory moves the store with it (#22829). Lives here, not in ``paths``, which stays stdlib-only.
    """
    return runtime_data_dir(project_root() / "data") / "chromadb"
