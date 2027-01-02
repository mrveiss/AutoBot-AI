# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Writes that go over a fact only while it still is what was judged (#24106).

Code that reads a fact, decides that its own text may replace it, and then writes, can be overtaken by a person's
edit. Inside :func:`only_as_judged` the write of the row compares it with the one that was judged, under the row's
lock, and refuses with :class:`FactChanged`; ``update_fact`` and ``store_fact`` answer that as an error. The rows are
a ``ContextVar`` that Python code sets around its own write, as in ``knowledge.write_scope``. Any other write is
unconditional.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterator, Mapping, NamedTuple, Optional

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

_JUDGED_ROWS: ContextVar[Optional[Mapping[str, Optional[Dict[str, Any]]]]] = ContextVar("kb_judged_rows", default=None)


class FactChanged(RuntimeError):
    """The row is no longer the one that was judged; nothing was written."""


class JudgedFact(NamedTuple):
    """A fact as it was read for a decision about it."""

    fact_id: str
    content: str
    #: None: it cannot be read, or the row and its Redis copy do not say the same. Nothing may be decided from it.
    metadata: Optional[Dict[str, Any]]
    #: As ``fact_store.load_fact`` gave it; None for a fact without a row.
    row: Optional[Dict[str, Any]]


@contextmanager
def only_as_judged(rows: Mapping[str, Optional[Dict[str, Any]]]) -> Iterator[None]:
    """Inside, the row of each fact id in *rows* is written or deleted only while it is that one (None: no row)."""
    token = _JUDGED_ROWS.set(dict(rows))
    try:
        yield
    finally:
        _JUDGED_ROWS.reset(token)


def is_judged(fact_id: str) -> bool:
    """Whether the present write names the row it may replace."""
    return fact_id in (_JUDGED_ROWS.get() or {})


def judged_row(fact_id: str) -> Optional[Dict[str, Any]]:
    """The row that was judged, for a fact :func:`is_judged` says yes to."""
    return (_JUDGED_ROWS.get() or {})[fact_id]


def _readable(raw: Any, row: Optional[Dict[str, Any]]) -> bool:
    """Whether the copy's metadata field is a JSON object; a fact served from its row alone has no such field."""
    if raw is None:
        return row is not None
    try:
        return isinstance(raw if isinstance(raw, dict) else json.loads(raw), dict)
    except (TypeError, ValueError):
        return False


def _over_the_copy(row: Optional[Dict[str, Any]], copied: Dict[str, Any]) -> Dict[str, Any]:
    """The metadata of *row*; what only the Redis copy holds stays, and so do its tags, which are edited only there."""
    if row is None:
        return copied
    tags = {"tags": copied["tags"]} if "tags" in copied else {}
    return {**copied, **row["metadata"], **tags}


def metadata_to_update(fact_id: str, copied: Dict[str, Any]) -> Dict[str, Any]:
    """What an update of *fact_id* merges its keys into; *copied* is the metadata of the fact's Redis copy.

    For a judged fact it is the judged row's: the write is refused unless the locked row is that one, so a key the
    write does not name keeps the value the row has.
    """
    return _over_the_copy(judged_row(fact_id), copied) if is_judged(fact_id) else copied


def _says_the_same(row: Dict[str, Any], content: str, metadata: Dict[str, Any]) -> bool:
    """Whether the copy holds the row's text and is not known to be older than it."""
    held = row["metadata"]
    behind = str(metadata.get("updated_at") or "") < str(held.get("updated_at") or "")
    return row["content"] == content and not behind and (bool(metadata) or not held)


async def read_judged(kb: Any, fact_id: str) -> Optional[JudgedFact]:
    """The fact to decide about, from its row and its Redis copy; None when there is neither."""
    from knowledge import fact_store  # lazy, as in fact_projection.py

    row = await fact_store.load_fact(fact_id)  # before the copy: a write stores its row first
    current = await kb._read_fact_for_write(fact_id)
    if current is None:
        return None
    decoded, metadata = current
    content = decoded.get("content", "")
    readable = _readable(decoded.get("metadata"), row)
    if not readable or (row is not None and not _says_the_same(row, content, metadata)):
        return JudgedFact(fact_id, content if row is None else row["content"], None, row)
    return JudgedFact(fact_id, content, _over_the_copy(row, metadata), row)


async def serve_stored_row(kb: Any, fact_id: str) -> None:
    """After a write that another one overtook: search and the Redis copy follow the row again. Never raises.

    The copies and vectors of the two writes can have landed in either order. The vector goes, so that the
    reconciler, which embeds what has none, embeds the text of the row.
    """
    from knowledge.fact_projection import project_again_if_stored  # lazy: it brings the knowledge stack in

    try:
        await kb._delete_fact_from_vector_store(fact_id)
    except Exception as exc:
        logger.warning("Could not drop the vector of fact %s, overtaken by a write: %s", fact_id, type(exc).__name__)
    try:
        await project_again_if_stored(kb, fact_id)
    except Exception as exc:
        logger.warning("Could not project fact %s again after a write: %s", fact_id, type(exc).__name__)
