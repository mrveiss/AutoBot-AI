# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which voices the speech worker used lately, so that a restart can warm them again (#21365).

Deployed beside ``tts-worker.py``; standard library only. The file holds voice ids and the time each was last
used: never a text, never who asked. It is bounded by a count and an age, replaced whole on every write, and a
missing or damaged one reads as empty.
"""

import json
import logging
import os
import threading
import time
from pathlib import Path

logger = logging.getLogger("tts-worker")

_SECONDS_PER_DAY = 86400
_recent_file_lock = threading.Lock()  # one read-modify-write of the file at a time


def _stored_entries(path: Path) -> list:
    """The ``(voice id, time last used)`` pairs in *path*; what cannot be read or is not such a pair is left out."""
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))["voices"]
        pairs = [(entry.get("id"), entry.get("used")) for entry in stored if isinstance(entry, dict)]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, TypeError, KeyError) as e:
        logger.warning("The list of recently used voices cannot be read (%s); starting an empty one", type(e).__name__)
        return []
    return [(vid, used) for vid, used in pairs if isinstance(vid, str) and isinstance(used, (int, float))]


def _bounded_entries(path: Path, keep: int, max_age_days: int) -> list:
    """The stored pairs young enough, most recently used first, at most *keep* of them."""
    oldest = time.time() - max_age_days * _SECONDS_PER_DAY
    young = [pair for pair in _stored_entries(path) if pair[1] >= oldest]
    return sorted(young, key=lambda pair: pair[1], reverse=True)[: max(keep, 0)]


def _write_voice_list(path: Path, entries: list) -> None:
    """Write *entries* so that a reader sees the old file or the new one; a failure is logged, never raised."""
    staged = path.with_name(path.name + ".tmp")
    body = {"voices": [{"id": vid, "used": used} for vid, used in entries]}
    try:
        staged.write_text(json.dumps(body), encoding="utf-8")
        os.replace(staged, path)
    except OSError as e:
        logger.warning("The list of recently used voices cannot be saved: %s", type(e).__name__)


def recent_voices(path: Path, keep: int, max_age_days: int) -> list:
    """The ids to warm, most recently used first."""
    with _recent_file_lock:
        return [vid for vid, _used in _bounded_entries(path, keep, max_age_days)]


def remember_voice(path: Path, voice_id: str, keep: int, max_age_days: int) -> None:
    """Put *voice_id* at the front, dropping what is over the count or the age; ``keep`` 0 remembers nothing."""
    if keep <= 0:
        return
    with _recent_file_lock:
        others = [pair for pair in _bounded_entries(path, keep, max_age_days) if pair[0] != voice_id]
        _write_voice_list(path, [(voice_id, time.time()), *others][:keep])


def forget_voice(path: Path, voice_id: str, keep: int, max_age_days: int) -> None:
    """Drop *voice_id*; the file is left untouched when it is not listed."""
    with _recent_file_lock:
        entries = _bounded_entries(path, keep, max_age_days)
        others = [pair for pair in entries if pair[0] != voice_id]
        if len(others) != len(entries):
            _write_voice_list(path, others)
