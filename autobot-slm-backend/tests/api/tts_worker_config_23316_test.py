# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The TTS worker admin settings: GET, PUT and Apply, and the vars every ``tts-worker`` run carries (#23316).

``api/tts_worker_config.py`` is loaded by path (the ``api`` package pulls in every router), with the real
``services/role_settings.py`` and ORM; only the permission gate, the session and the executor are stand-ins.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from services import role_settings  # noqa: E402
from services.database import get_db  # noqa: E402

_BACKEND = Path(__file__).resolve().parents[2]
_PATH = "/settings/admin/tts-worker"


class _Db:
    """One ``Setting`` row at most: every query is for the watermark key."""

    def __init__(self, row=None) -> None:
        self.row = row
        self.commits = 0
        self.queries = 0

    async def execute(self, _statement):
        self.queries += 1
        result = MagicMock()
        result.scalar_one_or_none.return_value = self.row
        return result

    def add(self, row) -> None:
        self.row = row

    async def commit(self) -> None:
        self.commits += 1


@pytest.fixture()
def tts(monkeypatch):
    async def _allow() -> dict:
        return {"sub": "admin", "role": "admin"}

    auth = types.ModuleType("services.auth")
    auth.require_permission = lambda _permission: _allow  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "services.auth", auth)
    monkeypatch.setattr(role_settings, "_PROVIDERS", {})
    spec = importlib.util.spec_from_file_location("_tts_worker_config_23316", _BACKEND / "api/tts_worker_config.py")
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)  # type: ignore[union-attr]  # registers its provider in the emptied registry
    return module


def _client(module, db: _Db) -> TestClient:
    app = FastAPI()
    app.include_router(module.router)

    async def _db():
        yield db

    app.dependency_overrides[get_db] = _db
    return TestClient(app)


def test_an_unsaved_switch_reads_as_off(tts):
    response = _client(tts, _Db()).get(_PATH)
    assert response.status_code == 200 and response.json()["config"] == {"watermark_enabled": False}


def test_put_stores_true_or_false_under_the_one_key_and_commits(tts):
    db = _Db()
    client = _client(tts, db)

    on = client.put(_PATH, json={"watermark_enabled": True})
    assert on.status_code == 200 and on.json()["config"] == {"watermark_enabled": True}
    assert (db.row.key, db.row.value) == ("tts_watermark_enabled", "true") and db.commits == 1

    off = client.put(_PATH, json={"watermark_enabled": False})
    assert off.json()["config"] == {"watermark_enabled": False} and db.row.value == "false"
    assert client.get(_PATH).json()["config"] == {"watermark_enabled": False}


def test_apply_pushes_the_stored_value_with_the_tts_playbook(tts, monkeypatch):
    executor = SimpleNamespace(execute_playbook=AsyncMock(return_value={"success": True, "output": "o"}))
    monkeypatch.setattr("services.playbook_executor.get_playbook_executor", lambda: executor)
    monkeypatch.setattr(role_settings, "_resolve_limit", AsyncMock(return_value=(["n1"], 1)))
    db = _Db(SimpleNamespace(key="tts_watermark_enabled", value="true"))

    response = _client(tts, db).post(f"{_PATH}/apply", json={"node_ids": ["n1"]})

    assert response.status_code == 200, response.text
    assert response.json() == {"success": True, "message": "Apply complete", "node_count": 1, "output": "o"}
    executor.execute_playbook.assert_awaited_once_with(
        playbook_name="playbooks/update-tts-worker-config.yml",
        limit=["n1"],
        tags=["tts-worker"],
        extra_vars={"tts_watermark_enabled": "true"},
    )


@pytest.mark.asyncio
async def test_the_provider_declares_its_var_and_emits_the_stored_switch_only_when_saved(tts):
    registered = role_settings._PROVIDERS["tts-worker"]
    assert registered.var_names == ("tts_watermark_enabled",)

    saved = _Db(SimpleNamespace(key="tts_watermark_enabled", value="true"))
    assert await registered.provider(saved) == {"tts_watermark_enabled": "true"}
    assert await registered.provider(_Db()) == {}, "unsaved: the role default (off) applies"
    assert saved.queries == 1, "one query per read"
