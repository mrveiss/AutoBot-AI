# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The run state a request saw, carried to its shared read of the findings (#24586).

``run_status.run_response_fields`` notes what it answered, and :func:`read_rows_as_seen`
hands that to ``read_rows_shared``, so a request never joins a read that was started
under another run state.  Without this, a request that saw ``completed`` could be given
rows a running read fetched before the run's last writes.

The note is a context variable: it belongs to the request's own task, and the tasks it
starts inherit it.  A caller that read no run state has the empty marker, which no
noted state equals.
"""

from __future__ import annotations

import json
from contextvars import ContextVar
from typing import Any, Mapping

from utils.chroma_shared_read import read_rows_shared

#: The parts of a run state that change when a run starts or ends, and not while it runs.
_MARKER_FIELDS = ("run_id", "status", "started_at", "finished_at", "last_completed_at")

_SEEN_RUN: ContextVar[str] = ContextVar("codebase_seen_run", default="")


def note_seen_run(run: dict | None) -> None:
    """Note the run state this request answers with (``None``: no run record)."""
    _SEEN_RUN.set(json.dumps([run.get(field, "") for field in _MARKER_FIELDS] if run else []))


async def read_rows_as_seen(collection: Any, where: dict) -> Mapping[str, tuple]:
    """``read_rows_shared`` for the run state this request saw."""
    return await read_rows_shared(collection, where, seen=_SEEN_RUN.get())
