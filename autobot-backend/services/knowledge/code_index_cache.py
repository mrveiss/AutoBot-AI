# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The code indexer's per-file hash cache on disk: load it, say why it was discarded, save it (#13508, #23514).

A load never logs by itself. It returns the log call explaining a discard, and ``CodeIndexer`` makes it when a
run first consults the cache: so a run that loads twice says it once, and a forced run, which embeds every file
because its caller asked, never blames the cache.

The file is shared by every source, and by every backend worker process. A save therefore writes only what its
build changed, merged under a cross-process lock into the file as it is now, and replaces the file atomically.
"""

import json
import time
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Any

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.generated_file_output import exclusive_file_lock, write_atomically
from services.knowledge.code_graph_scope import NODE_NAMESPACE_SEP, graph_where

# Key under which the hash cache carries the version that wrote it (EXTRACTOR_VERSION +
# grammar versions, #21316). Deliberately not a valid relative path, so it can never
# collide with a cached file entry.
CACHE_VERSION_KEY = "::extractor_version"
# #13509: graph-shape fingerprints live in the same cache dict under this prefix,
# so the existing EXTRACTOR_VERSION gate discards them too rather than needing a
# second versioning mechanism. The prefix cannot collide with a relative path.
SIGNATURE_KEY_PREFIX = "::sig::"
# #23514: the embedding model a source's vectors are being written with, and whether a change of it is still being
# worked through. Neither is a relative path, so neither collides with a file entry.
MODEL_KEY_PREFIX = "::embed_model::"
REEMBED_KEY_PREFIX = "::reembed::"

# #23514: a directory run saves the cache after this many indexed files or this many seconds, not after each file.
SAVE_EVERY_FILES = env_int_clamped("AUTOBOT_CODE_INDEX_CACHE_SAVE_FILES", 50, 1, 10000)
SAVE_EVERY_SECONDS = env_int_clamped("AUTOBOT_CODE_INDEX_CACHE_SAVE_SECONDS", 30, 1, 3600)


class SavePacer:
    """How many indexed files are not saved yet, and whether it is time to save them."""

    def __init__(self) -> None:
        self.restart()

    def restart(self) -> None:
        self.pending, self._since = 0, time.monotonic()

    def due(self) -> bool:
        waited = time.monotonic() - self._since >= SAVE_EVERY_SECONDS
        return self.pending >= SAVE_EVERY_FILES or (self.pending > 0 and waited)


def _source_keys(entries: dict[str, str], source_id: str) -> list[str]:
    """The file entries (hashes and fingerprints) of *source_id*."""
    prefix = f"{source_id}{NODE_NAMESPACE_SEP}"
    return [key for key in entries if key.removeprefix(SIGNATURE_KEY_PREFIX).startswith(prefix)]


def mark_embedding_model(entries: dict[str, str], source_id: str, model: str, recorded: str, logger: Any) -> bool:
    """Note *model* for *source_id*; a change from the last one drops its entries so every unit is embedded again.

    *recorded* is the name the graph's provenance carries. With no name anywhere the stored vectors are taken to
    be *model*'s. True when *entries* changed.
    """
    key = MODEL_KEY_PREFIX + source_id
    previous = entries.get(key) or recorded or model
    if not model or entries.get(key) == model:
        return False
    if previous != model:
        message = "code_indexer: embedding model of source %s changed from %s to %s: full re-embed"
        logger.warning(message, source_id, previous, model)
        for stale in _source_keys(entries, source_id):
            del entries[stale]
        entries[REEMBED_KEY_PREFIX + source_id] = previous
    entries[key] = model
    return True


def is_reembedding(entries: dict[str, str], source_id: str) -> bool:
    """True until a run has finished cleanly after a change of embedding model: no stored vector is reused."""
    return REEMBED_KEY_PREFIX + source_id in entries


def recorded_model(entries: dict[str, str], source_id: str, model: str) -> str:
    """The name the graph's provenance carries: the previous one until the re-embed has finished.

    The marker lives in a cache that can be lost; the older name in the collection makes the change seen again.
    """
    return entries.get(REEMBED_KEY_PREFIX + source_id, model)


def finish_reembedding(entries: dict[str, str], source_id: str, result: Any) -> bool:
    """End the re-embed of *source_id* after a run that found files and had no failure; True when it was pending."""
    if result.failed or result.errors or not result.files_with_extractor:
        return False
    return entries.pop(REEMBED_KEY_PREFIX + source_id, None) is not None


def _read_cache(path: Path) -> "tuple[dict[str, str], str]":
    """What *path* holds, and why it cannot be used ("" when it can)."""
    if not path.exists():
        return {}, "missing"
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {}, "unreadable" if isinstance(exc, OSError) else "malformed"
    return (cached, "") if isinstance(cached, dict) else ({}, "malformed")


def load_hash_cache(
    path: Path, version: str, source_id: str, logger: Any
) -> "tuple[dict[str, str], Callable[[], None] | None]":
    """The entries of *path* written by *version*, and, when it was discarded, the log call that says why.

    #13508: bumping ``EXTRACTOR_VERSION`` must re-extract unchanged files too.
    """
    cached, reason = _read_cache(path)
    if reason:
        message = "code_indexer: hash cache %s, source %s: reading every file again"
        return {}, partial(logger.warning, message, reason, source_id)
    written_by = cached.pop(CACHE_VERSION_KEY, None)
    if written_by != version:
        message = (
            "code_indexer: hash cache was written by extractor/grammar version %s, now %s — "
            "re-extracting every file; unchanged units keep their stored embedding (#13508, #21316, #23514)"
        )
        return {}, partial(logger.info, message, written_by, version)
    return cached, None


async def forget_emptied_source(
    read: Callable[..., Awaitable[Any]], entries: dict[str, str], source_id: str, logger: Any
) -> bool:
    """Drop *source_id*'s *entries* when the collection holds none of its nodes; True when any were dropped.

    A recreated or emptied collection must not be hidden by a cache that survived it (#23514). A read that fails
    proves nothing about the collection, so the entries stay.
    """
    cached = _source_keys(entries, source_id)
    if not cached:
        return False
    try:
        where = graph_where(source_id, {"record_type": {"$eq": "node"}})
        found = await read(where=where, limit=1, include=[])
        if found.get("ids"):
            return False
    except Exception as exc:
        logger.warning("code_indexer: could not check the collection behind the hash cache: %s", exc)
        return False
    message = "code_indexer: the collection holds no nodes of source %s: dropping its %d cache entries, full re-embed"
    logger.warning(message, source_id, len(cached))
    for key in cached:
        del entries[key]
    return True


def _merged(path: Path, entries: dict[str, str], saved: dict[str, str], version: str) -> dict[str, str]:
    """The file's entries with this build's changes since *saved* applied: every other build's entry is kept.

    A file's hash and shape fingerprint describe one build, so when either changed both are written, or removed.
    A missing or malformed file, or one another version wrote, holds nothing to keep: *entries* replace it.
    An unreadable one raises ``OSError``: it was never read, so it is not replaced.
    """
    stored, reason = _read_cache(path)
    if reason == "unreadable":
        raise OSError(f"{path.name} cannot be read, so it is not replaced")
    if reason or stored.pop(CACHE_VERSION_KEY, None) != version:
        return dict(entries)
    for file_key in {key.removeprefix(SIGNATURE_KEY_PREFIX) for key in entries.keys() | saved.keys()}:
        pair = (file_key, SIGNATURE_KEY_PREFIX + file_key)
        if all(entries.get(key) == saved.get(key) for key in pair):
            continue
        for key in pair:
            if key in entries:
                stored[key] = entries[key]
            else:
                stored.pop(key, None)
    return stored


def save_hash_cache(
    path: Path, entries: dict[str, str], saved: dict[str, str], version: str, logger: Any
) -> dict[str, str]:
    """Merge the changes from *saved* to *entries* into *path*; a failed write is logged, never raised.

    Returns the *saved* of the next call: unchanged after a failure, so the changes are written again.
    """
    try:
        with exclusive_file_lock(path):
            payload = {**_merged(path, entries, saved, version), CACHE_VERSION_KEY: version}
            write_atomically(path, json.dumps(payload, indent=2))
    except OSError as e:
        logger.warning("Could not save code index cache: %s", e)
        return saved
    return dict(entries)
