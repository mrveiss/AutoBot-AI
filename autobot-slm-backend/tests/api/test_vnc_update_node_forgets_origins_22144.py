# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A node address change drops the cached VNC egress origins exactly once; an unchanged address keeps them (#22144).

``api.nodes`` is imported against the real ORM and real ``models.schemas``: under the root conftest's MagicMock
schemas, FastAPI rejects ``response_model=<MagicMock NodeListResponse>`` while the router module is still loading.
"""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_orm_import import SLM_ROOT, import_modules_with_real_orm  # noqa: E402

_codestatus, _nodes = import_modules_with_real_orm(
    import_names=("api.nodes",),
    path_loaded={"services.code_status": SLM_ROOT / "services" / "code_status.py"},
)


async def _update_node_ip(old_ip: str, new_ip: str) -> MagicMock:
    node = SimpleNamespace(ip_address=old_ip)
    db = MagicMock()
    db.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=node)))
    db.commit = AsyncMock()
    db.refresh = AsyncMock()
    payload = _nodes.NodeUpdate(ip_address=new_ip)
    with patch.object(_nodes, "forget_node_origins") as forget, patch.object(_nodes, "NodeResponse"):
        await _nodes.update_node("n1", payload, db, {"sub": "admin1"})
    return forget


@pytest.mark.asyncio
async def test_update_node_forgets_the_origins_once_when_the_ip_changes():
    forget = await _update_node_ip("10.0.0.1", "10.0.0.2")

    forget.assert_called_once_with()


@pytest.mark.asyncio
async def test_update_node_leaves_the_origins_alone_when_the_ip_is_unchanged():
    forget = await _update_node_ip("10.0.0.1", "10.0.0.1")

    forget.assert_not_called()
