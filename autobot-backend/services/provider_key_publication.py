# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Ordering rule between a hydration's publication and a later evict/refresh of one name (#22641).

A hydration reads the vault, then publishes its snapshot as the whole process cache. A delete (evict) or
rotation (refresh) that lands between the read and the publication is newer than the snapshot, so the
publication must not undo it. Each evict/refresh bumps a per-name counter under :data:`publication_lock`; a
hydration records the counters before it reads and, at publication, keeps the live state of every name whose
counter moved. Holds only names and counters, never a value.
"""

from __future__ import annotations

import threading

#: Guards the provider-key cache and the counters: hydration runs on a worker thread, evict/refresh on the loop.
publication_lock = threading.RLock()

_changed: dict[str, int] = {}


def mark_changed(name: str) -> None:
    """Record that *name* was evicted or refreshed (caller holds :data:`publication_lock`)."""
    _changed[name] = _changed.get(name, 0) + 1


def publication_counts() -> dict[str, int]:
    """The counters now; taken before a hydration starts reading."""
    with publication_lock:
        return dict(_changed)


def reconcile_publication(
    keys: dict[str, str],
    unreadable: set[str],
    seen: dict[str, int],
    live_keys: dict[str, str],
    live_unreadable: set[str],
) -> None:
    """Make the hydrated *keys*/*unreadable* defer to the live cache for every name changed since *seen*.

    Caller holds :data:`publication_lock`. A name refreshed since keeps its refreshed value; one evicted
    since stays absent; neither is reinstated from the older snapshot.
    """
    for name, count in _changed.items():
        if count == seen.get(name, 0):
            continue
        keys.pop(name, None)
        unreadable.discard(name)
        if name in live_keys:
            keys[name] = live_keys[name]
        elif name in live_unreadable:
            unreadable.add(name)
