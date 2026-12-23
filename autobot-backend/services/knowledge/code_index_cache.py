# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The code indexer's per-file hash cache on disk: load it, say why it was discarded, save it (#13508, #23514).

A load never logs by itself. It returns the log call explaining a discard, and ``CodeIndexer`` makes it when a
run first consults the cache: so a run that loads twice says it once, and a forced run, which embeds every file
because its caller asked, never blames the cache.
"""

import json
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

# Key under which the hash cache carries the version that wrote it (EXTRACTOR_VERSION +
# grammar versions, #21316). Deliberately not a valid relative path, so it can never
# collide with a cached file entry.
CACHE_VERSION_KEY = "::extractor_version"


def load_hash_cache(
    path: Path, version: str, source_id: str, logger: Any
) -> "tuple[dict[str, str], Callable[[], None] | None]":
    """The entries of *path* written by *version*, and, when it was discarded, the log call that says why.

    #13508: bumping ``EXTRACTOR_VERSION`` must re-extract unchanged files too.
    """
    reason = "missing"
    if path.exists():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            reason = "" if isinstance(cached, dict) else "malformed"
        except Exception as exc:
            reason = "unreadable" if isinstance(exc, OSError) else "malformed"
    if reason:
        message = "code_indexer: hash cache %s, source %s: embedding every file"
        return {}, partial(logger.warning, message, reason, source_id)
    written_by = cached.pop(CACHE_VERSION_KEY, None)
    if written_by != version:
        message = (
            "code_indexer: hash cache was written by extractor/grammar version %s, now %s — "
            "re-extracting every file (#13508, #21316)"
        )
        return {}, partial(logger.info, message, written_by, version)
    return cached, None


def save_hash_cache(path: Path, entries: dict[str, str], version: str, logger: Any) -> None:
    """Write *entries* to *path*, stamped with *version*; a failed write is logged, never raised."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {**entries, CACHE_VERSION_KEY: version}
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except OSError as e:
        logger.warning("Could not save code index cache: %s", e)
