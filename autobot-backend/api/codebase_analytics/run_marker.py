# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The run state a request saw, carried to its shared read of the findings (#24586).

``run_status.run_response_fields`` notes what it answered, and :func:`read_rows_as_seen`
hands that to ``read_rows_shared``, so a request never joins a read that was started
under another run state.  Without this, a request that saw ``completed`` could be given
rows a running read fetched before the run's last writes.

The rows of a run that completed are kept for a while, per source (#24627).  Only a
request that saw that source's run as ``completed`` takes or leaves such rows.

The note is a context variable: it belongs to the request's own task, and the tasks it
starts inherit it.  A caller that read no run state has the empty marker, which no
noted state equals.
"""

from __future__ import annotations

import json
from contextvars import ContextVar
from typing import Any, Callable

from utils.chroma_shared_read import SharedRows, read_rows_shared, worked_out_shared

#: The parts of a run state that change when a run starts or ends, and not while it runs.
_MARKER_FIELDS = ("run_id", "status", "started_at", "finished_at", "last_completed_at")

_SEEN_RUN: ContextVar[str] = ContextVar("codebase_seen_run", default="")
#: The source whose run this request saw as completed; empty otherwise.
_SEEN_COMPLETED: ContextVar[str] = ContextVar("codebase_seen_completed_source", default="")


def note_seen_run(run: dict | None, completed_source: str | None = None) -> None:
    """Note the run state this request answers with (``None``: no run record).

    *completed_source* names the source when that run completed.
    """
    _SEEN_RUN.set(json.dumps([run.get(field, "") for field in _MARKER_FIELDS] if run else []))
    _SEEN_COMPLETED.set(completed_source or "")


def seen_run_marker() -> str:
    """The noted run state as one string, to be compared for equality only."""
    return _SEEN_RUN.get()


def _slot_of(source_id: str) -> str | None:
    """The slot this request may keep something in: the source whose run it saw as completed."""
    return source_id if source_id and _SEEN_COMPLETED.get() == source_id else None


async def read_rows_as_seen(collection: Any, where: dict, source_id: str = "") -> SharedRows:
    """``read_rows_shared`` for the run state this request saw.

    With *source_id*, the rows are kept for that source when its run was seen as completed.
    """
    return await read_rows_shared(collection, where, seen=_SEEN_RUN.get(), keep_for=_slot_of(source_id))


async def worked_out_as_seen(collection: Any, where: dict, source_id: str, work: Callable[[SharedRows], Any]) -> Any:
    """``worked_out_shared`` for the run state this request saw, kept as :func:`read_rows_as_seen` keeps."""
    return await worked_out_shared(collection, where, seen=_SEEN_RUN.get(), keep_for=_slot_of(source_id), work=work)
