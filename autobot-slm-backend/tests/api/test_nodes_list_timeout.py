# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Regression test: GET /api/nodes must not hang on a slow/stale DB (#10913).

Root cause: ``list_nodes`` ran its DB query + service-count lookup inline
with no bound, so a stale/hung DB connection (e.g. a silently-dropped WSL2
idle socket, #10491) could block the whole request indefinitely — clients
observed a curl ``000`` after 45s.

Fix: the DB-bound body was extracted to ``_query_nodes_page`` and wrapped in
``asyncio.wait_for(..., timeout=_NODES_LIST_TIMEOUT)`` (mirrors the
``_ROLES_LIST_TIMEOUT`` precedent in ``api/roles.py``, #11360) so a slow
backend fails fast with ``504 Gateway Timeout`` instead of hanging.

Follows the code_version_test.py real-module-swap pattern (#11737): the
slm-backend root conftest stubs ``sqlalchemy``/``models.database``/
``models.schemas`` as MagicMocks for import-time safety, so ``api.nodes``
is imported with ``import_modules_with_real_orm`` to get the real FastAPI/
pydantic machinery ``asyncio.wait_for`` and ``HTTPException`` need. That
helper leaves ``sys.modules`` as it found it (#23158).
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from _real_orm_import import import_modules_with_real_orm
from fastapi import HTTPException

_SLM_ROOT = Path(__file__).parent.parent.parent
if str(_SLM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SLM_ROOT))


def _load_nodes_module():
    """The real ``api.nodes``, held by reference only."""
    (nodes_module,) = import_modules_with_real_orm(("api.nodes",))
    return nodes_module


class TestLoadLeavesSysModulesAlone:
    """Loading the real module for a test installs nothing (#23158)."""

    def test_an_absent_module_stays_absent(self, monkeypatch):
        monkeypatch.delitem(sys.modules, "api.nodes", raising=False)
        monkeypatch.delattr(sys.modules["api"], "nodes", raising=False)

        assert _load_nodes_module().list_nodes
        assert "api.nodes" not in sys.modules
        assert "nodes" not in vars(sys.modules["api"])

    def test_an_entry_that_was_there_is_put_back(self, monkeypatch):
        there = SimpleNamespace()
        monkeypatch.setitem(sys.modules, "api.nodes", there)
        monkeypatch.setattr(sys.modules["api"], "nodes", there, raising=False)

        assert _load_nodes_module() is not there
        assert sys.modules["api.nodes"] is there
        assert sys.modules["api"].nodes is there


class TestListNodesTimeout:
    """GET /nodes bounds the DB round-trip so it can't hang (#10913)."""

    @pytest.mark.asyncio
    async def test_returns_504_promptly_when_db_hangs(self):
        """A hung db.execute() must not block the endpoint past the timeout."""
        nodes_module = _load_nodes_module()
        nodes_module._NODES_LIST_TIMEOUT = 0.05  # keep the test itself fast

        async def _hang(*_args, **_kwargs):
            await asyncio.sleep(10)  # far longer than _NODES_LIST_TIMEOUT

        mock_db = AsyncMock()
        mock_db.execute.side_effect = _hang

        start = time.monotonic()
        with pytest.raises(HTTPException) as exc_info:
            await nodes_module.list_nodes(
                db=mock_db,
                _={"admin": True, "role": "admin"},
                status_filter=None,
                page=1,
                per_page=20,
            )
        elapsed = time.monotonic() - start

        assert exc_info.value.status_code == 504
        # Bounded well under the 10s hang -- proves wait_for actually cancelled it.
        assert elapsed < 2.0, f"list_nodes took {elapsed:.2f}s -- timeout did not bound it"

    @pytest.mark.asyncio
    async def test_fast_path_still_returns_page(self):
        """A normal (fast) DB round-trip is unaffected by the wait_for wrapper."""
        nodes_module = _load_nodes_module()
        nodes_module._NODES_LIST_TIMEOUT = 5.0

        expected = nodes_module.NodeListResponse(nodes=[], total=0, page=1, per_page=20)

        async def _fast_query(*_args, **_kwargs):
            return expected

        nodes_module._query_nodes_page = _fast_query

        result = await nodes_module.list_nodes(
            db=AsyncMock(),
            _={"admin": True, "role": "admin"},
            status_filter=None,
            page=1,
            per_page=20,
        )

        assert result is expected
