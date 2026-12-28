# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A stale write to an SLM setting is a 409 that changes nothing (#18493).

``api/settings.py`` and ``api/config.py`` are loaded by path with their ORM, auth and database imports
stubbed, as in ``test_settings_log_keys_only_20485.py``. A concurrent writer is simulated at the one
point it can land: while the second request waits for the row lock (``db.refresh(..., with_for_update=True)``),
the first request commits, so the re-read sees its value.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from _service_stubs import load_role_settings
from _service_stubs import stub_module as _module
from fastapi import HTTPException, Response
from pydantic import BaseModel, ConfigDict

from autobot_shared import settings_version as real_settings_version
from autobot_shared.settings_version import STALE_VERSION_CODE, compute_settings_version, format_etag

_BACKEND = Path(__file__).resolve().parents[2]


class _Body(BaseModel):
    model_config = ConfigDict(extra="allow")
    value: str = ""
    value_type: str = "string"
    description: str | None = None


class _Out(_Body):
    @classmethod
    def model_validate(cls, obj, *a, **kw):  # type: ignore[override]
        return cls()


class _Row:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _load(monkeypatch, alias: str, relative: str) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(alias, _BACKEND / relative)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    monkeypatch.setitem(sys.modules, alias, mod)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def _stub_common(monkeypatch) -> None:
    _module(monkeypatch, "sqlalchemy", select=lambda *_a: SimpleNamespace(where=lambda *_b: None))
    _module(monkeypatch, "sqlalchemy.ext")
    _module(monkeypatch, "sqlalchemy.ext.asyncio", AsyncSession=type("AsyncSession", (), {}))
    _module(monkeypatch, "models")
    _module(monkeypatch, "services")
    _module(monkeypatch, "services.database", get_db=lambda: None)
    _module(monkeypatch, "autobot_shared")
    _module(monkeypatch, "autobot_shared.auth")
    monkeypatch.setitem(sys.modules, "autobot_shared.settings_version", real_settings_version)


@pytest.fixture()
def settings_mod(monkeypatch):
    _stub_common(monkeypatch)
    _module(monkeypatch, "models.database", Node=object, Setting=MagicMock(key=MagicMock(), side_effect=_Row))
    _module(monkeypatch, "models.schemas", SettingResponse=_Out, SettingUpdate=_Body)
    _module(
        monkeypatch,
        "services.auth",
        get_current_user=lambda: None,
        require_permission=lambda _p: (lambda: None),
    )
    _module(monkeypatch, "services.playbook_executor", get_playbook_executor=lambda: None)
    _module(monkeypatch, "autobot_shared.auth.permissions", Permission=SimpleNamespace(ADMIN_CONFIG_WRITE="w"))
    _module(monkeypatch, "api.security", create_audit_log=AsyncMock())
    load_role_settings(monkeypatch)  # #23461: the real shared upsert, after the stubs it binds
    return _load(monkeypatch, "_settings_under_test_18493", "api/settings.py")


@pytest.fixture()
def config_mod(monkeypatch):
    _stub_common(monkeypatch)
    _module(monkeypatch, "models.database", Node=MagicMock(), NodeConfig=MagicMock())
    _module(
        monkeypatch,
        "models.schemas",
        NodeConfigBulkResponse=_Body,
        NodeConfigResponse=_Body,
        NodeConfigSetRequest=_Body,
    )
    _module(monkeypatch, "services.auth", get_current_user=lambda: None)
    return _load(monkeypatch, "_config_under_test_18493", "api/config.py")


def _db(row, landed_while_waiting=None):
    """A session whose row lock re-read first applies ``landed_while_waiting`` (the writer ahead of us)."""
    result = MagicMock()
    result.scalar_one_or_none.return_value = row

    async def refresh(_row, **_kw):
        if landed_while_waiting is not None and _kw.get("with_for_update"):
            row.__dict__.update(landed_while_waiting)

    db = MagicMock()
    db.execute = AsyncMock(return_value=result)
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    db.refresh = AsyncMock(side_effect=refresh)
    return db


def _request(if_match=None):
    return SimpleNamespace(headers={} if if_match is None else {"If-Match": if_match})


def _setting_etag(row) -> str:
    return format_etag(compute_settings_version({"key": row.key, "value": row.value, "description": row.description}))


def _config_etag(row) -> str:
    return format_etag(
        compute_settings_version(
            {
                "node_id": row.node_id,
                "config_key": row.config_key,
                "config_value": row.config_value,
                "value_type": row.value_type,
            }
        )
    )


def _setting_row():
    return _Row(key="k", value="v1", description=None, value_type="string", id=1, updated_at=None)


def _config_row():
    return _Row(
        id=1, node_id=None, config_key="k", config_value="v1", value_type="string", created_at=None, updated_at=None
    )


class TestSettingWrites:
    @pytest.mark.asyncio
    async def test_a_read_returns_the_row_version_as_etag(self, settings_mod):
        row, response = _setting_row(), Response()
        await settings_mod.get_setting("k", _db(row), {}, response)
        assert response.headers["etag"] == _setting_etag(row)

    @pytest.mark.asyncio
    async def test_a_current_version_writes_and_returns_the_next_one(self, settings_mod):
        row, response = _setting_row(), Response()
        db = _db(row)
        await settings_mod.update_setting("k", _Body(value="v2"), db, {}, _request(_setting_etag(row)), response)
        assert row.value == "v2"
        db.commit.assert_awaited_once()
        db.refresh.assert_any_await(row, with_for_update=True)
        assert response.headers["etag"] == _setting_etag(row)

    @pytest.mark.asyncio
    async def test_a_write_that_lost_the_race_is_409_and_changes_nothing(self, settings_mod):
        row = _setting_row()
        seen = _setting_etag(row)  # both admins read v1
        db = _db(row, landed_while_waiting={"value": "from-the-first-admin"})
        with pytest.raises(HTTPException) as refused:
            await settings_mod.update_setting("k", _Body(value="v2"), db, {}, _request(seen), Response())
        assert refused.value.status_code == 409
        assert refused.value.detail["code"] == STALE_VERSION_CODE
        assert refused.value.headers["ETag"] == _setting_etag(row)
        assert row.value == "from-the-first-admin"  # the second admin's write did not land
        db.commit.assert_not_awaited()
        db.rollback.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_write_without_if_match_stays_unconditional(self, settings_mod):
        row = _setting_row()
        db = _db(row, landed_while_waiting={"value": "other"})
        await settings_mod.update_setting("k", _Body(value="v2"), db, {}, _request(), Response())
        assert row.value == "v2"  # the other writer's change was overwritten: no precondition, no protection
        assert not any(call.kwargs.get("with_for_update") for call in db.refresh.await_args_list)

    @pytest.mark.asyncio
    async def test_a_versioned_write_to_a_deleted_row_is_409_and_does_not_create_it(self, settings_mod):
        db = _db(None)
        with pytest.raises(HTTPException) as refused:
            await settings_mod.update_setting("k", _Body(value="v2"), db, {}, _request('"seen"'), Response())
        assert refused.value.status_code == 409 and refused.value.detail["code"] == STALE_VERSION_CODE

    @pytest.mark.asyncio
    async def test_an_unversioned_write_to_a_missing_row_stays_404(self, settings_mod):
        with pytest.raises(HTTPException) as refused:
            await settings_mod.update_setting("k", _Body(value="v2"), _db(None), {}, _request(), Response())
        assert refused.value.status_code == 404


class TestGlobalDefaultWrites:
    @pytest.mark.asyncio
    async def test_a_read_returns_the_row_version_as_etag(self, config_mod):
        row, response = _config_row(), Response()
        await config_mod.get_global_default("k", _db(row), {}, response)
        assert response.headers["etag"] == _config_etag(row)

    @pytest.mark.asyncio
    async def test_a_write_that_lost_the_race_is_409_and_changes_nothing(self, config_mod):
        row = _config_row()
        seen = _config_etag(row)
        db = _db(row, landed_while_waiting={"config_value": "from-the-first-admin"})
        with pytest.raises(HTTPException) as refused:
            await config_mod.set_global_default("k", _Body(value="v2"), db, {}, _request(seen), Response())
        assert refused.value.status_code == 409
        assert row.config_value == "from-the-first-admin"
        db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_versioned_write_to_a_deleted_row_is_409_and_does_not_create_it(self, config_mod):
        db = _db(None)
        with pytest.raises(HTTPException) as refused:
            await config_mod.set_global_default("k", _Body(value="v2"), db, {}, _request('"seen"'), Response())
        assert refused.value.status_code == 409
        db.add.assert_not_called()
        db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_current_version_writes(self, config_mod):
        row = _config_row()
        await config_mod.set_global_default(
            "k", _Body(value="v2"), _db(row), {}, _request(_config_etag(row)), Response()
        )
        assert row.config_value == "v2"
