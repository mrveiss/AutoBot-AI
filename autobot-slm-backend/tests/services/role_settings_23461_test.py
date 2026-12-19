# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stored role settings reach every playbook run, and never override a secret (#23461, #23316)."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from models.database import Setting
from services import role_settings
from services.ansible_secrets import _SECRET_TO_ANSIBLE_VAR

_SECRET_VAR = _SECRET_TO_ANSIBLE_VAR["hf_token"]  # the var a stored secret becomes (tts_hf_token)


@pytest.fixture(autouse=True)
def _empty_registry(monkeypatch):
    """Each test registers only its own providers."""
    monkeypatch.setattr(role_settings, "_PROVIDERS", {})


@pytest.fixture()
def run_session(monkeypatch):
    """What ``merge_run_vars`` opens for its read: a session of its own, as ``fetch_deploy_secrets`` does."""
    session = object()

    @asynccontextmanager
    async def _session():
        yield session

    monkeypatch.setattr(role_settings.database, "db_service", SimpleNamespace(session=_session))
    return session


def _provider(values: dict):
    async def _provide(_db):
        return dict(values)

    return _provide


def _db(existing=None) -> MagicMock:
    result = MagicMock()
    result.scalar_one_or_none.return_value = existing
    db = MagicMock()
    db.execute = AsyncMock(return_value=result)
    return db


@pytest.mark.asyncio
async def test_upsert_creates_a_missing_row_and_updates_an_existing_one():
    db = _db(None)
    await role_settings.upsert_setting(db, "k", "v1", "a setting")
    (created,) = db.add.call_args.args
    assert (created.key, created.value, created.description) == ("k", "v1", "a setting")

    row = Setting(key="k", value="old", description="d")
    db = _db(row)
    await role_settings.upsert_setting(db, "k", "v2", "a setting")
    assert row.value == "v2" and row.description == "d"
    db.add.assert_not_called()


@pytest.mark.asyncio
async def test_collect_role_vars_merges_every_registered_provider():
    role_settings.register_role_vars_provider("one", _provider({"a": "1"}))
    role_settings.register_role_vars_provider("two", _provider({"b": 2}))
    assert await role_settings.collect_role_vars(object()) == {"a": "1", "b": 2}


def test_a_secret_named_role_var_is_refused_at_write_time():
    with pytest.raises(role_settings.RoleVarShadowsSecret, match=_SECRET_VAR):
        role_settings.refuse_secret_named_vars("tts-worker", {"tts_watermark_enabled": "true", _SECRET_VAR: "x"})
    role_settings.refuse_secret_named_vars("tts-worker", {"tts_watermark_enabled": "true"})  # a clean one passes


@pytest.mark.asyncio
async def test_a_secret_named_role_var_is_dropped_loudly_at_merge_time(caplog):
    # pragma: allowlist nextline secret
    role_settings.register_role_vars_provider("bad", _provider({_SECRET_VAR: "from-settings", "ok": "1"}))
    with caplog.at_level(logging.ERROR):
        assert await role_settings.collect_role_vars(object()) == {"ok": "1"}
    assert _SECRET_VAR in caplog.text and "from-settings" not in caplog.text


@pytest.mark.asyncio
async def test_a_secret_wins_over_a_role_var_of_the_same_name(run_session):
    """Precedence: secrets, then role vars, then the deploy ref, then the caller's vars."""
    # pragma: allowlist nextline secret
    role_settings.register_role_vars_provider("bad", _provider({_SECRET_VAR: "from-settings", "stored": "role"}))
    secrets = {_SECRET_VAR: "from-vault"}  # pragma: allowlist secret

    merged, _ = await role_settings.merge_run_vars(secrets, {"deploy_ref": "abc"}, {"stored": "caller"})

    assert merged == {_SECRET_VAR: "from-vault", "stored": "caller", "deploy_ref": "abc"}  # pragma: allowlist secret
    assert (await role_settings.merge_run_vars(secrets, {}, None))[0]["stored"] == "role"


@pytest.mark.asyncio
async def test_role_vars_and_caller_vars_are_unsafe_but_secrets_are_not(run_session):
    role_settings.register_role_vars_provider("one", _provider({"a": "1"}))
    merged, unsafe = await role_settings.merge_run_vars({_SECRET_VAR: "s"}, {}, {"c": "3"})
    assert set(unsafe) == {"a", "c"} and _SECRET_VAR in merged


@pytest.mark.asyncio
async def test_a_failing_provider_is_logged_and_skipped_not_fatal(run_session, caplog):
    async def _broken(_db):
        raise ValueError("bad json")

    role_settings.register_role_vars_provider("broken", _broken)
    role_settings.register_role_vars_provider("fine", _provider({"a": "1"}))
    with caplog.at_level(logging.ERROR):
        merged, _ = await role_settings.merge_run_vars({}, {}, None)
    assert merged == {"a": "1"} and "broken" in caplog.text


@pytest.mark.asyncio
async def test_apply_role_config_runs_the_playbook_and_counts_the_nodes(monkeypatch):
    executor = SimpleNamespace(execute_playbook=AsyncMock(return_value={"success": True, "output": "ok"}))
    monkeypatch.setattr("services.playbook_executor.get_playbook_executor", lambda: executor)
    monkeypatch.setattr(role_settings, "_resolve_limit", AsyncMock(return_value=(["n1"], 1)))

    result = await role_settings.apply_role_config(object(), "playbooks/x.yml", ["t"], {"v": "1"}, ["n1"])

    assert result == {"success": True, "message": "Apply complete", "node_count": 1, "output": "ok"}
    executor.execute_playbook.assert_awaited_once_with(
        playbook_name="playbooks/x.yml", limit=["n1"], tags=["t"], extra_vars={"v": "1"}
    )
