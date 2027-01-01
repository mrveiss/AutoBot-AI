# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A node id cannot leave its folder; provisioning frames say their line, run and type (#21849)."""

from __future__ import annotations

import ast
import hashlib
import importlib
import logging
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from api.websocket import ConnectionManager
from services import provision_progress as progress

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
    assert "run" not in sent[1]

    await manager.send_provision_status("running", run=12.5)
    assert sent[2]["run"] == 12.5


@pytest.mark.parametrize("ansible_name", ["..", ".", "a/b", "../../etc"])
def test_a_derived_node_id_is_a_hash_whatever_the_inventory_name_holds(ansible_name):
    """``api.nodes`` is too heavy to import here, so the one function is taken from its source."""
    source = (SLM_ROOT / "api" / "nodes.py").read_text(encoding="utf-8")
    function = next(node for node in ast.parse(source).body if getattr(node, "name", None) == "_generate_node_id")
    namespace = {"hashlib": hashlib, "NodeCreate": object, "logger": logging.getLogger(__name__)}
    exec(compile(ast.Module(body=[function], type_ignores=[]), "nodes.py", "exec"), namespace)

    derived = namespace["_generate_node_id"](SimpleNamespace(node_id=None, ansible_name=ansible_name))

    assert re.fullmatch(r"[0-9a-f]{8}", derived)


def test_a_replayed_line_has_the_type_its_live_frame_had():
    state = {"output_lines": []}
    for stage, message in [("heartbeat", "Still running... [failed hosts]"), ("phase", "Provision Phase 1: x")]:
        progress.append_line(state, message, progress.progress_line_type(stage, message))
    progress.append_line(state, "TASK [Provision Phase 0: Shared Dependencies]")

    assert state["line_types"] == ["heartbeat", "phase", "info"]


def _run(started_at):
    state = {"status": "running", "started_at": started_at, "output_lines": [], "error": None}
    return progress.ProvisionRun(state, AsyncMock())


async def test_a_superseded_run_writes_into_its_own_state_under_its_own_id(monkeypatch):
    monkeypatch.setattr(progress, "write_provision_log", lambda line: None)
    old, new = _run(1.0), _run(2.0)

    await old.progress({"stage": "task", "message": "late line"})
    old.finish("failed")

    assert old.state["output_lines"] == ["late line"]
    assert (new.state["output_lines"], new.state["status"]) == ([], "running")
    assert old.channel.send_provision_log.await_args.kwargs == {"line": 1, "run": 1.0}


def test_the_playbook_result_leaves_the_run_running_until_it_is_finished(monkeypatch):
    monkeypatch.setattr(progress, "write_provision_log", lambda line: None)
    run = _run(1.0)

    assert progress.handle_provision_result(run.state, {"success": True}) == "completed"
    assert run.state["status"] == "running"


async def test_the_closing_line_is_sent_before_the_status_that_closes_the_socket():
    run = _run(1.0)
    run.finish("completed")

    await run.report()

    assert [call[0] for call in run.channel.method_calls] == ["send_provision_log", "send_provision_status"]
