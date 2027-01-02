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
* keeps nothing, unless the caller names a slot in ``keep_for`` (#24627): then the rows of
  that read stay, one read per slot, for ``KEEP_SECONDS`` at most and ``KEEP_SLOTS`` slots at
  most, and answer a caller with the same collection, filter and ``seen``.  A failed or
  stopped read is never kept.  A caller names a slot only when ``seen`` says the rows are
  finished.  :func:`drop_kept_rows` empties a slot: no later caller joins a read that was
  running for it, and nothing that started before is stored.  Each worker process keeps its own;
* returns :class:`SharedRows`, whose :meth:`SharedRows.once` also shares what is worked out
  from the rows;
* with :func:`worked_out_shared` keeps what was worked out instead of the rows, under the same
  rules, in slots of its own: neither kind pushes the other out.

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
from dataclasses import dataclass, field
from types import MappingProxyType, SimpleNamespace
from typing import Any, Callable, Hashable, Iterator, Mapping

from cachetools import TTLCache

from autobot_shared.env_utils import env_float_clamped, env_int_clamped
from autobot_shared.single_flight import SingleFlight
from utils.cancel_tokens import raise_if_cancelled
from utils.chromadb_client import get_all_paginated
from utils.io_executor import run_in_analytics_executor

#: How long the rows of a finished read stay for their slot, and how many slots are kept.
KEEP_SECONDS = env_float_clamped("AUTOBOT_SHARED_ROWS_KEEP_SECONDS", 300.0, 1.0, 3600.0)
KEEP_SLOTS = env_int_clamped("AUTOBOT_SHARED_ROWS_KEEP_SLOTS", 2, 1, 16)


class SharedRows(Mapping[str, tuple]):
    """The rows of one read, read-only, and what was worked out from them."""

    def __init__(self, rows: Mapping[str, list]) -> None:
        self._rows = {
            field: tuple(MappingProxyType(value) if isinstance(value, dict) else value for value in values)
            for field, values in rows.items()
        }
        self._derived: dict[Hashable, Any] = {}
        self._working: SingleFlight[Hashable, None] = SingleFlight()

    def __getitem__(self, field: str) -> tuple:
        return self._rows[field]

    def __iter__(self) -> Iterator[str]:
        return iter(self._rows)

    def __len__(self) -> int:
        return len(self._rows)

    async def once(self, key: Hashable, work: Callable[..., Any], *args: Any) -> Any:
        """``work(self, *args)`` in the analytics pool, once for these rows and *key*; a failure is not kept."""
        if key not in self._derived:
            await self._working.run(key, functools.partial(self._derive, key, work, args))
        return self._derived[key]

    async def _derive(self, key: Hashable, work: Callable[..., Any], args: tuple) -> None:
        self._derived[key] = await run_in_analytics_executor(work, self, *args)


@dataclass
class _Audience:
    """Who waits for one running read, the token that stops it, and the slots it is read for."""

    key: tuple[str, str, str]
    stop: threading.Event
    waiting: int = 0
    keep_for: str | None = None  # the slot that gets the rows
    wanted_by: set[str] = field(default_factory=set)  # every slot a caller reads for


_Key = tuple[str, str, str]
_flight: SingleFlight[_Key, SharedRows] = SingleFlight()
_audiences: dict[asyncio.Task, _Audience] = {}
_kept: TTLCache[str, tuple[_Key, SharedRows]] = TTLCache(maxsize=KEEP_SLOTS, ttl=KEEP_SECONDS)
#: What was worked out from a read, per slot; the caller's own claim while it is being worked out.
_worked: TTLCache[str, tuple[_Key, Any]] = TTLCache(maxsize=KEEP_SLOTS, ttl=KEEP_SECONDS)


class _Claim:
    """One caller's hold on a slot while it works: only the holder stores its result there."""


def _read_all(collection: Any, where: dict, stop: threading.Event) -> SharedRows:
    """The blocking read; ``stop`` is looked at before each page."""

    def _page(limit: int, offset: int, **query: Any) -> Mapping[str, Any]:
        raise_if_cancelled(stop, what="collection read")
        return collection.get(limit=limit, offset=offset, **query)

    return SharedRows(get_all_paginated(SimpleNamespace(get=_page), where=where, include=["metadatas"]))


def _finish(key: _Key, task: asyncio.Task) -> None:
    """A read has ended; keep its rows when a caller named a slot for them."""
    audience = _audiences.pop(task)
    if audience.keep_for is None or task.cancelled() or task.exception() is not None:
        return
    _kept[audience.keep_for] = (key, task.result())
    task.get_loop().call_later(KEEP_SECONDS, _kept.expire)  # frees the rows when no later call does


def _start(key: _Key, collection: Any, where: dict) -> asyncio.Task:
    """The running read for *key*, or a new one with its own audience."""
    if task := _flight.live(key):
        return task
    stop = threading.Event()
    read = functools.partial(run_in_analytics_executor, _read_all, collection, where, stop)
    task = _flight.start(key, read)
    _audiences[task] = _Audience(key, stop)
    task.add_done_callback(functools.partial(_finish, key))
    return task


def _leave(key: _Key, task: asyncio.Task, audience: _Audience) -> None:
    """One waiter is gone; the last one to leave an unfinished read stops it."""
    audience.waiting -= 1
    if audience.waiting or task.done():
        return
    audience.stop.set()
    if _flight.current(key) is task:
        _flight.forget(key)  # a later caller must not join a read that is stopping


def _key_and_slot(collection: Any, where: dict, seen: str, keep_for: str | None) -> tuple[_Key, str | None]:
    """The identity of one read, and the slot it may be kept in."""
    # The store's id is the same on every handle of one collection; without one, only this handle.
    store_id = getattr(collection, "id", None)
    key = (str(store_id or id(collection)), json.dumps(where, sort_keys=True), seen)
    return key, keep_for if store_id else None  # an object's id() can be reused once it is gone


async def read_rows_shared(collection: Any, where: dict, *, seen: str, keep_for: str | None = None) -> SharedRows:
    """Every ``metadatas`` row of *collection* that matches *where*, with its ``ids``; read-only.

    *seen* is the state of the stored rows as the caller saw it; another state, another read.
    *keep_for* names the slot that keeps the rows, for a state in which they are finished.
    """
    key, slot = _key_and_slot(collection, where, seen, keep_for)
    if slot is not None and (kept := _kept.get(slot)) and kept[0] == key:
        return kept[1]
    return await _join(key, collection, where, keep_for=slot, wanted_by=slot)


async def _join(key: _Key, collection: Any, where: dict, *, keep_for: str | None, wanted_by: str | None) -> SharedRows:
    """Wait for the running read of *key*, started here when there is none."""
    task = _start(key, collection, where)
    audience = _audiences[task]
    audience.keep_for = keep_for or audience.keep_for
    if wanted_by is not None:
        audience.wanted_by.add(wanted_by)
    audience.waiting += 1
    try:
        await _flight.wait(task)
        return task.result()
    finally:
        _leave(key, task, audience)


async def worked_out_shared(
    collection: Any, where: dict, *, seen: str, keep_for: str | None, work: Callable[[SharedRows], Any]
) -> Any:
    """``work(rows)`` of the shared read; with *keep_for* the result is kept for the slot, not the rows.

    *work* runs in the analytics pool and does not return ``None``.
    """
    key, slot = _key_and_slot(collection, where, seen, keep_for)
    claim = _Claim()
    if slot is not None:
        kept = _worked.get(slot)
        if kept and kept[0] == key and not isinstance(kept[1], _Claim):
            return kept[1]
        _worked[slot] = (key, claim)  # a drop or a later caller replaces it, and then nothing is stored here
    rows = await _join(key, collection, where, keep_for=None, wanted_by=slot)
    result = await rows.once(work, work)
    if slot is not None and (held := _worked.get(slot)) and held[1] is claim:
        _worked[slot] = (key, result)
        asyncio.get_running_loop().call_later(KEEP_SECONDS, _worked.expire)
    return result


def drop_kept_rows(slot: str) -> None:
    """Forget what *slot* keeps; a read running for it is joined by nobody new and stores nothing."""
    _kept.pop(slot, None)
    _worked.pop(slot, None)
    for task, audience in _audiences.items():
        if slot in audience.wanted_by:
            audience.keep_for = None
            if _flight.current(audience.key) is task:
                _flight.forget(audience.key)


__all__ = ["SharedRows", "drop_kept_rows", "read_rows_shared", "worked_out_shared"]
