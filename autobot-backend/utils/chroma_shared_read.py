# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shared, stoppable full reads of a collection's metadata, in the analytics pool (#24586).

A full paged read holds its thread until the last page, and a deadline or a cancel ends
only the await on it.  :func:`read_rows_shared` therefore

* runs the read in the analytics pool, never in the default executor;
* lets callers that ask for the same collection and ``where`` filter, having seen the same
  state of it, while a read runs share that read;
* stops the read before its next page once every caller has stopped waiting;
* keeps nothing: a finished read, failed or not, is gone, and the next caller reads again.

The caller does its access checks before calling.  The ``where`` filter is part of the
key, so callers whose filters differ never share a read.  So is ``seen``, the caller's
marker of the state of the stored rows, taken before it asks: a caller joins only a read
whose starter saw the same state.  It does get what that read sees, including pages read
before it arrived, so a state that says "complete" must change once more rows are written.
"""

from __future__ import annotations

import asyncio
import functools
import json
import threading
from dataclasses import dataclass
from types import MappingProxyType, SimpleNamespace
from typing import Any, Mapping

from autobot_shared.single_flight import SingleFlight
from utils.cancel_tokens import raise_if_cancelled
from utils.chromadb_client import get_all_paginated
from utils.io_executor import run_in_analytics_executor


@dataclass
class _Audience:
    """Who waits for one running read, and the token that stops it."""

    stop: threading.Event
    waiting: int = 0


_flight: SingleFlight[tuple[str, str, str], Mapping[str, tuple]] = SingleFlight()
_audiences: dict[asyncio.Task, _Audience] = {}


def _read_only(rows: Mapping[str, list]) -> Mapping[str, tuple]:
    """The result as every waiter gets it: no waiter can change what another reads."""
    return MappingProxyType(
        {
            field: tuple(MappingProxyType(value) if isinstance(value, dict) else value for value in values)
            for field, values in rows.items()
        }
    )


def _read_all(collection: Any, where: dict, stop: threading.Event) -> Mapping[str, tuple]:
    """The blocking read; ``stop`` is looked at before each page."""

    def _page(limit: int, offset: int, **query: Any) -> Mapping[str, Any]:
        raise_if_cancelled(stop, what="collection read")
        return collection.get(limit=limit, offset=offset, **query)

    return _read_only(get_all_paginated(SimpleNamespace(get=_page), where=where, include=["metadatas"]))


def _start(key: tuple[str, str, str], collection: Any, where: dict) -> asyncio.Task:
    """The running read for *key*, or a new one with its own audience."""
    if task := _flight.live(key):
        return task
    stop = threading.Event()
    read = functools.partial(run_in_analytics_executor, _read_all, collection, where, stop)
    task = _flight.start(key, read)
    _audiences[task] = _Audience(stop)
    task.add_done_callback(_audiences.pop)
    return task


def _leave(key: tuple[str, str, str], task: asyncio.Task, audience: _Audience) -> None:
    """One waiter is gone; the last one to leave an unfinished read stops it."""
    audience.waiting -= 1
    if audience.waiting or task.done():
        return
    audience.stop.set()
    if _flight.current(key) is task:
        _flight.forget(key)  # a later caller must not join a read that is stopping


async def read_rows_shared(collection: Any, where: dict, *, seen: str) -> Mapping[str, tuple]:
    """Every ``metadatas`` row of *collection* that matches *where*, with its ``ids``; read-only.

    *seen* is the state of the stored rows as the caller saw it; another state, another read.
    """
    # The store's id is the same on every handle of one collection; without one, only this handle.
    identity = str(getattr(collection, "id", None) or id(collection))
    key = (identity, json.dumps(where, sort_keys=True), seen)
    task = _start(key, collection, where)
    audience = _audiences[task]
    audience.waiting += 1
    try:
        await _flight.wait(task)
        return task.result()
    finally:
        _leave(key, task, audience)


__all__ = ["read_rows_shared"]
