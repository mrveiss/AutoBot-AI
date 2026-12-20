# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One pager for ``collection.get`` limit/offset reads (#23426).

An unbounded ``collection.get`` over a large collection materialises every row
at once (hundreds of thousands of embeddings is multiple GB).  Every full-
collection read goes through the pagers here instead, so no read is ever issued
without a ``limit`` and ``offset``.

``iter_collection_pages`` (async) and ``iter_collection_pages_sync`` share one
page-size/stop rule.  ``read`` is any callable taking ``limit=``, ``offset=`` and
the caller's keyword arguments (``include=``, ``where=`` ...) and returning a
``get`` result mapping; the async pager also accepts an awaitable-returning read.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any, AsyncIterator, Callable, Iterator, Mapping

from autobot_shared.env_utils import env_int_clamped

#: Rows per page for metadata/ids-only reads.
METADATA_PAGE_SIZE = env_int_clamped("AUTOBOT_CHROMA_METADATA_PAGE_SIZE", 2000, min_v=1, max_v=100_000)
#: Rows per page for embedding reads: smaller, because a row carries a full vector.
EMBEDDING_PAGE_SIZE = env_int_clamped("AUTOBOT_CHROMA_EMBEDDING_PAGE_SIZE", 1000, min_v=1, max_v=50_000)


def _next_size(page_size: int, offset: int, max_rows: int | None) -> int:
    """Rows to request at ``offset`` (0 = stop): ``page_size``, trimmed so ``max_rows`` is never exceeded."""
    if max_rows is None:
        return page_size
    return max(0, min(page_size, max_rows - offset))


def _page_len(page: Mapping[str, Any]) -> int:
    return len(page.get("ids") or [])


def threaded_read(read: Callable[..., Mapping[str, Any]]) -> Callable[..., Any]:
    """Wrap a blocking ``collection.get`` so the async pager runs each page off the event loop."""

    async def _read(**kwargs: Any) -> Mapping[str, Any]:
        return await asyncio.to_thread(read, **kwargs)

    return _read


async def iter_collection_pages(
    read: Callable[..., Any], *, page_size: int, max_rows: int | None = None, **kwargs: Any
) -> AsyncIterator[Mapping[str, Any]]:
    """Yield each non-empty page of ``read(limit=, offset=, **kwargs)``; stop on a short or empty page.

    ``max_rows`` caps the total rows read (the last request is trimmed to fit).
    """
    offset = 0
    while (size := _next_size(page_size, offset, max_rows)) > 0:
        page = read(limit=size, offset=offset, **kwargs)
        if inspect.isawaitable(page):
            page = await page
        count = _page_len(page)
        if count == 0:
            return
        yield page
        if count < size:
            return
        offset += count


def iter_collection_pages_sync(
    read: Callable[..., Mapping[str, Any]], *, page_size: int, max_rows: int | None = None, **kwargs: Any
) -> Iterator[Mapping[str, Any]]:
    """Synchronous twin of :func:`iter_collection_pages` (same stop rule)."""
    offset = 0
    while (size := _next_size(page_size, offset, max_rows)) > 0:
        page = read(limit=size, offset=offset, **kwargs)
        count = _page_len(page)
        if count == 0:
            return
        yield page
        if count < size:
            return
        offset += count


_DEFAULT_INCLUDE = ("documents", "metadatas")


def _merge_into(merged: dict[str, Any], page: Mapping[str, Any]) -> None:
    """Append every list-valued field of ``page`` onto ``merged`` (missing fields start empty)."""
    for key, value in page.items():
        if value is not None and key != "included":
            merged.setdefault(key, []).extend(value)


def _empty_result(include: Any) -> dict[str, Any]:
    """The shape an empty ``get`` returns: ``ids`` plus one empty list per requested field."""
    fields = _DEFAULT_INCLUDE if include is None else include
    return {"ids": [], **{field: [] for field in fields}}


async def gather_pages(read: Callable[..., Any], *, page_size: int | None = None, **kwargs: Any) -> dict[str, Any]:
    """Read every page of ``read`` and return them as ONE ``get``-shaped mapping (#23426).

    For the scan-to-completion-then-act callers (update or delete after a ``where`` read): the pages are
    read in full before the caller mutates anything, so offsets never shift under the scan. ``page_size``
    defaults to ``METADATA_PAGE_SIZE`` read at call time.
    """
    merged = _empty_result(kwargs.get("include"))
    async for page in iter_collection_pages(read, page_size=page_size or METADATA_PAGE_SIZE, **kwargs):
        _merge_into(merged, page)
    return merged


def gather_pages_sync(
    read: Callable[..., Mapping[str, Any]], *, page_size: int | None = None, **kwargs: Any
) -> dict[str, Any]:
    """Synchronous twin of :func:`gather_pages`."""
    merged = _empty_result(kwargs.get("include"))
    for page in iter_collection_pages_sync(read, page_size=page_size or METADATA_PAGE_SIZE, **kwargs):
        _merge_into(merged, page)
    return merged


async def fold_pages(
    read: Callable[..., Any],
    *,
    page_size: int,
    fold: Callable[[Any, Mapping[str, Any]], Any],
    initial: Any,
    **kwargs: Any,
) -> Any:
    """Fold every page of ``read`` into one value (``fold(acc, page)``) without keeping any row.

    For tallies and id sets over a whole collection: only the accumulator survives each page.
    A mutable ``initial`` (a set from ``collect_ids_with``) is updated in place and returned, so pass a fresh one.
    """
    acc = initial
    async for page in iter_collection_pages(read, page_size=page_size, **kwargs):
        acc = fold(acc, page)
    return acc


def count_ids(acc: int, page: Mapping[str, Any]) -> int:
    """``fold_pages`` fold: running count of rows."""
    return acc + len(page.get("ids") or [])


def tally_flagged(key: str) -> Callable[[tuple[int, int], Mapping[str, Any]], tuple[int, int]]:
    """``fold_pages`` fold over metadata pages: ``(rows, rows whose metadata[key] reads as true)``."""

    def _fold(acc: tuple[int, int], page: Mapping[str, Any]) -> tuple[int, int]:
        metas = page.get("metadatas") or []
        flagged = sum(1 for m in metas if isinstance(m, dict) and str(m.get(key)).lower() == "true")
        return acc[0] + len(metas), acc[1] + flagged

    return _fold


def collect_ids_with(key: str) -> Callable[[set, Mapping[str, Any]], set]:
    """``fold_pages`` fold over metadata pages: the ids whose metadata has a truthy ``key``.

    The fold adds to the accumulator set in place; start it from a fresh ``set()``.
    """

    def _fold(acc: set, page: Mapping[str, Any]) -> set:
        pairs = zip(page.get("ids") or [], page.get("metadatas") or [])
        acc.update(i for i, m in pairs if m and m.get(key))
        return acc

    return _fold


def sample_page_offsets(total: int, page_size: int, sample: int) -> list[int]:
    """Offsets of evenly spaced pages covering about ``sample`` rows of a ``total``-row collection.

    ``ceil(sample / page_size)`` pages (at most the pages the collection has), the first at 0 and the last
    ending at ``total``, so a training sample spans the whole collection rather than its first rows.
    """
    pages = min(-(-sample // page_size), -(-total // page_size))
    if pages <= 1:
        return [0] if total > 0 else []
    last = max(total - page_size, 0)
    return sorted({round(i * last / (pages - 1)) for i in range(pages)})


async def iter_sample_pages(
    read: Callable[..., Any], *, total: int, page_size: int, sample: int, **kwargs: Any
) -> AsyncIterator[Mapping[str, Any]]:
    """Yield the non-empty pages at :func:`sample_page_offsets`; every read carries ``limit`` and ``offset``."""
    for offset in sample_page_offsets(total, page_size, sample):
        page = read(limit=page_size, offset=offset, **kwargs)
        if inspect.isawaitable(page):
            page = await page
        if _page_len(page):
            yield page
