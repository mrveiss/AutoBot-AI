# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A chosen node id cannot leave its folder, and a provisioning log frame says which line it is (#21849)."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from api.websocket import ConnectionManager

sys.path.insert(0, str(Path(__file__).resolve().parent / "api"))
_real_orm = importlib.import_module("_real_orm_import")
SLM_ROOT = _real_orm.SLM_ROOT

_ssh_utils, schemas = _real_orm.import_modules_with_real_orm(
    (),
    path_loaded={
        "services.ssh_utils": SLM_ROOT / "services" / "ssh_utils.py",
        "models.schemas": SLM_ROOT / "models" / "schemas.py",
    },
)


def _create(node_id):
    return schemas.NodeCreate(hostname="n", ip_address="10.0.0.5", node_id=node_id)


@pytest.mark.parametrize("node_id", [".", "..", "../x", "a/b", "a\\b", "-x", ".hidden", "a b", "a\n", "", "x" * 65])
def test_registration_refuses_a_node_id_that_leaves_its_place(node_id):
    with pytest.raises(ValidationError):
        _create(node_id)


@pytest.mark.parametrize("node_id", [None, "00-SLM-Manager", "1a2b3c4d", "node.example_1", "x" * 64])
def test_registration_keeps_the_ids_in_use(node_id):
    assert _create(node_id).node_id == node_id


async def test_a_log_frame_carries_its_line_and_a_message_outside_the_log_none(monkeypatch):
    sent = []

    async def broadcast(channel, message):
        sent.append(message)

    manager = ConnectionManager()
    monkeypatch.setattr(manager, "broadcast", broadcast)

    await manager.send_provision_log("task", "in the log", line=3)
    await manager.send_provision_log("warning", "not in the log")

    assert [frame.get("line") for frame in sent] == [3, None]
    assert "line" not in sent[1]
