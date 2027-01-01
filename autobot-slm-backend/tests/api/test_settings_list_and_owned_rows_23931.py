# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The settings list carries a version per row (#22424), and rows with a route of their own stay with it (#23931)."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException, Response

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_settings_optimistic_concurrency import (  # noqa: E402,F401  (fixture)
    _Body,
    _db,
    _request,
    _Row,
    _setting_etag,
    settings_mod,
)

_OWNED = ["llm_providers", "llm_ollama_port", "npu_model_affinity", "time_ntp_servers", "tts_watermark_enabled"]
_UPDATE_STATE = ["slm_update_all_resume", "slm_pending_role_provision_nodes"]


def _row(key: str, value: str = "v1") -> _Row:
    return _Row(key=key, value=value, description=None, value_type="string", id=1, updated_at=None)


async def _listed(settings_mod, monkeypatch, *rows):  # noqa: F811
    """The list for *rows*; the stubbed ``select`` has no ``order_by``."""
    monkeypatch.setattr(settings_mod, "select", MagicMock())
    db = _db(None)
    db.execute.return_value.scalars.return_value.all.return_value = list(rows)
    return await settings_mod.list_settings(db, {})


@pytest.mark.asyncio
async def test_each_listed_row_carries_the_version_a_single_read_returns(settings_mod, monkeypatch):  # noqa: F811
    rows = [_row("a"), _row("b", "v2")]
    listed = await _listed(settings_mod, monkeypatch, *rows)
    assert [f'"{item.version}"' for item in listed] == [_setting_etag(row) for row in rows]
    assert listed[0].version != listed[1].version


@pytest.mark.asyncio
async def test_the_stored_llm_rows_are_not_listed(settings_mod, monkeypatch):  # noqa: F811
    listed = await _listed(settings_mod, monkeypatch, _row("llm_providers"), _row("llc.findings_policy"))
    assert len(listed) == 1


@pytest.mark.asyncio
async def test_the_stored_llm_rows_are_not_read_one_by_one(settings_mod):  # noqa: F811
    with pytest.raises(HTTPException) as refused:
        await settings_mod.get_setting("llm_providers", _db(_row("llm_providers")), {}, Response())
    assert refused.value.status_code == 403 and "/api/settings/admin/llm" in refused.value.detail


@pytest.mark.asyncio
@pytest.mark.parametrize("key", _OWNED + _UPDATE_STATE)
async def test_a_row_with_its_own_route_is_not_written_here(settings_mod, key):  # noqa: F811
    row = _row(key)
    db = _db(row)
    db.delete = MagicMock()
    for write in (
        settings_mod.update_setting(key, _Body(value="x"), db, {}, _request(), Response()),
        settings_mod.create_setting(key, _Body(value="x"), db, {}, Response()),
        settings_mod.delete_setting(key, db, {}),
    ):
        with pytest.raises(HTTPException) as refused:
            await write
        assert refused.value.status_code == 403
        assert ("/api/" in refused.value.detail) is (key in _OWNED)
    assert row.value == "v1"
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_creating_a_row_that_exists_is_a_conflict(settings_mod):  # noqa: F811
    db = _db(_row("k"))
    with pytest.raises(HTTPException) as refused:
        await settings_mod.create_setting("k", _Body(value="x"), db, {}, Response())
    assert refused.value.status_code == 409
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_another_row_is_still_read_and_written(settings_mod):  # noqa: F811
    row = _row("llc.findings_policy")
    await settings_mod.get_setting(row.key, _db(row), {}, Response())
    await settings_mod.update_setting(row.key, _Body(value="v2"), _db(row), {}, _request(), Response())
    assert row.value == "v2"
