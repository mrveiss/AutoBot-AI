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

import logging
from pathlib import Path

from autobot_shared.paths import project_root

REDIRECT: Path | None = None


def runtime_data_dir(default: Path) -> Path:
    """``default`` unchanged, unless a test redirected the runtime data directory."""
    return default if REDIRECT is None else REDIRECT


#: What the shipped config files write for the local store: it means "no override", not a folder of its own.
DEFAULT_CHROMADB_SPELLING = "data/chromadb"


def chromadb_data_dir() -> Path:
    """The default local ChromaDB store, ``<project root>/data/chromadb`` (#18143).

    Resolved through :func:`runtime_data_dir`, so production keeps this exact default and a test that redirects the
    runtime data directory moves the store with it (#22829). Lives here, not in ``paths``, which stays stdlib-only.
    """
    return runtime_data_dir(project_root() / "data") / "chromadb"


def chromadb_store_dir(db_path: str | None = None) -> Path:
    """The folder a local open of *db_path* uses: configured path and default, resolved in one place (#18336).

    A configured path is returned as written. Blank or the shipped spelling means :func:`chromadb_data_dir`,
    unless the start directory's own ``data/chromadb`` holds a store: that one was used until now, so it stays.
    With a ChromaDB server configured no local folder is opened and this is not asked.
    """
    start = Path(DEFAULT_CHROMADB_SPELLING)
    if db_path and Path(db_path) != start:
        return Path(db_path)
    return _keep_present(start, chromadb_data_dir())


def chromadb_migration_store_dir() -> Path:
    """Where the Redis-to-ChromaDB migration scripts write: their old folder while it holds a store."""
    old = project_root() / "autobot-infrastructure" / "shared" / "data" / "chromadb"
    return _keep_present(old, chromadb_data_dir())


def _keep_present(present: Path, default: Path) -> Path:
    """*present* while it holds a store that is not the default one, and say so; else *default*.

    Nothing is moved or deleted: moving a store is a proposal a person approves (#17038).
    """
    if present.resolve() == default.resolve() or not (present / "chroma.sqlite3").is_file():
        return default
    from autobot_shared.logging_manager import get_logger  # only this branch needs more than the stdlib
    from autobot_shared.logging_once import log_once

    log_once(
        get_logger(__name__),
        logging.WARNING,
        f"chromadb-store:{present.resolve()}",
        "ChromaDB store kept at %s, not the default %s, because it holds data; moving it needs approval (#17038)",
        present.resolve(),
        default,
    )
    return present
