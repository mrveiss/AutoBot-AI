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
from _service_stubs import real_orm_import

from testkit.fake_async_session import FakeAsyncSession

# The harness stubs sqlalchemy and models.database as MagicMocks; the module is built against the real ORM, so
# ``Setting(...)`` is a real row. Its own secrets names and refusal class are used, so the test sees one identity.
(role_settings,) = real_orm_import().import_modules_with_real_orm(("services.role_settings",))
Setting = role_settings.Setting
DeploySecretUnavailable = role_settings.DeploySecretUnavailable

_SECRET_VAR = role_settings._SECRET_TO_ANSIBLE_VAR["hf_token"]  # the var a stored secret becomes (tts_hf_token)


@pytest.fixture(autouse=True)
def _empty_registry(monkeypatch):
    """Each test registers only its own providers."""
    monkeypatch.setattr(role_settings, "_PROVIDERS", {})


class _Sessions:
    """``database.db_service``: every ``session()`` is a new object, and one that saw an exception is noted."""

    def __init__(self) -> None:
        self.opened: list = []
        self.failed: list = []

    @asynccontextmanager
    async def session(self):
        session = object()
        self.opened.append(session)
        try:
            yield session
        except Exception:
            self.failed.append(session)
            raise


@pytest.fixture()
def sessions(monkeypatch) -> _Sessions:
    """What ``merge_run_vars`` opens for its reads: sessions of its own, as ``fetch_deploy_secrets`` does."""
    fake = _Sessions()
    monkeypatch.setattr(role_settings.database, "db_service", fake)
    return fake


@pytest.fixture()
def ansible_dir(tmp_path):
    """An ansible tree with a playbook that uses ``a_var`` and one that uses nothing of any role's."""
    (tmp_path / "uses.yml").write_text("- hosts: all\n  vars:\n    x: '{{ a_var }}'\n", encoding="utf-8")
    (tmp_path / "plain.yml").write_text("- hosts: all\n  tasks: []\n", encoding="utf-8")
    return tmp_path


def _provider(values: dict):
    async def _provide(_db):
        return dict(values)

    return _provide


async def _broken(_db):
    raise ValueError("bad json")


def _db(existing=None) -> MagicMock:
    result = MagicMock()
    result.scalar_one_or_none.return_value = existing
    db = MagicMock()
    db.execute = AsyncMock(return_value=result)
    return db


def _register(role: str, values: dict, names=None) -> None:
    role_settings.register_role_vars_provider(role, _provider(values), names if names is not None else list(values))


async def _merge(ansible_dir, playbook="plain.yml", secrets=None, extra=None):
    return await role_settings.merge_run_vars(secrets or {}, extra, ansible_dir, playbook)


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


def test_a_secret_named_role_var_is_refused_at_write_time():
    with pytest.raises(role_settings.RoleVarShadowsSecret, match=_SECRET_VAR):
        role_settings.refuse_secret_named_vars("tts-worker", {"tts_watermark_enabled": "true", _SECRET_VAR: "x"})
    role_settings.refuse_secret_named_vars("tts-worker", {"tts_watermark_enabled": "true"})  # a clean one passes


@pytest.mark.asyncio
async def test_every_provider_is_merged_and_the_caller_wins(sessions, ansible_dir):
    _register("one", {"a": "1", "same": "role"})
    _register("two", {"b": 2})

    merged, unsafe = await _merge(ansible_dir, extra={"same": "caller"})

    assert merged == {"a": "1", "b": 2, "same": "caller"}
    assert set(unsafe) == {"a", "b", "same"}  # role vars and the caller's, all literal (#19005)


@pytest.mark.asyncio
async def test_a_secret_wins_over_a_role_var_of_the_same_name(sessions, ansible_dir, caplog):
    """Precedence: secrets, then role vars, then the deploy ref, then the caller's vars."""
    # pragma: allowlist nextline secret
    _register("bad", {_SECRET_VAR: "from-settings", "stored": "role"})
    secrets = {_SECRET_VAR: "from-vault"}  # pragma: allowlist secret

    with caplog.at_level(logging.ERROR):
        merged, unsafe = await _merge(ansible_dir, secrets=secrets)

    assert merged == {_SECRET_VAR: "from-vault", "stored": "role"}  # pragma: allowlist secret
    assert _SECRET_VAR not in unsafe, "a secret stays plain"
    assert "from-settings" not in caplog.text


@pytest.mark.asyncio
async def test_the_full_precedence_is_secrets_then_role_vars_then_the_deploy_ref_then_the_caller(
    sessions, ansible_dir, monkeypatch
):
    async def _deploy_ref(_playbook_name):
        return {"b": "ref", "c": "ref", "d": "ref"}

    monkeypatch.setattr(role_settings, "deploy_ref_vars", _deploy_ref)
    # pragma: allowlist nextline secret
    _register("one", {_SECRET_VAR: "from-settings", "a": "role", "b": "role", "c": "role", "s": "role"})
    secrets = {_SECRET_VAR: "from-vault", "s": "vault"}  # pragma: allowlist secret

    merged, _ = await _merge(ansible_dir, secrets=secrets, extra={"c": "caller"})

    assert merged == {
        _SECRET_VAR: "from-vault",  # pragma: allowlist secret
        "s": "vault",  # a secret beats a role var of the same name
        "a": "role",  # a role var alone
        "b": "ref",  # the deploy ref beats a role var
        "c": "caller",  # the caller beats the deploy ref and the role var
        "d": "ref",
    }


@pytest.mark.asyncio
async def test_a_failing_provider_refuses_a_playbook_that_uses_its_vars(sessions, ansible_dir):
    role_settings.register_role_vars_provider("broken", _broken, ["a_var"])

    with pytest.raises(role_settings.RoleSettingsUnavailable, match="broken") as refused:
        await _merge(ansible_dir, "uses.yml")

    assert isinstance(refused.value, DeploySecretUnavailable), "the executor's existing refusal path catches it"
    assert "bad json" not in str(refused.value), "the message names the role and the exception type, never a value"


@pytest.mark.asyncio
async def test_a_failing_provider_only_warns_for_a_playbook_that_does_not_use_its_vars(sessions, ansible_dir, caplog):
    role_settings.register_role_vars_provider("broken", _broken, ["a_var"])
    _register("fine", {"b": "2"})

    with caplog.at_level(logging.WARNING):
        merged, _ = await _merge(ansible_dir, "plain.yml")

    assert merged == {"b": "2"} and "broken" in caplog.text


@pytest.mark.asyncio
async def test_each_provider_reads_in_a_session_of_its_own_so_one_failure_cannot_cascade(sessions, ansible_dir):
    seen: list = []

    async def _second(db):
        seen.append(db)
        return {"b": "2"}

    role_settings.register_role_vars_provider("broken", _broken, ["a_var"])
    role_settings.register_role_vars_provider("fine", _second, ["b"])

    merged, _ = await _merge(ansible_dir, "plain.yml")

    assert merged == {"b": "2"}
    assert len(sessions.opened) == 2 and sessions.opened[0] is not sessions.opened[1]
    assert sessions.failed == [sessions.opened[0]], "only the failing provider's session saw the exception"
    assert seen == [sessions.opened[1]], "the next provider did not inherit the failed session"


def test_the_scanner_is_the_one_the_secrets_use(ansible_dir):
    from services.ansible_secrets import references_names

    assert references_names(ansible_dir, ansible_dir / "uses.yml", ("a_var",))
    assert not references_names(ansible_dir, ansible_dir / "plain.yml", ("a_var",))


@pytest.mark.asyncio
async def test_apply_role_config_runs_the_playbook_and_counts_the_nodes(monkeypatch):
    executor = SimpleNamespace(execute_playbook=AsyncMock(return_value={"success": True, "output": "ok"}))
    monkeypatch.setattr("services.playbook_executor.get_playbook_executor", lambda: executor)
    resolve = AsyncMock(return_value=(["n1"], 1))
    monkeypatch.setattr(role_settings, "_resolve_limit", resolve)
    db, gate = object(), frozenset({"tts-worker"})

    result = await role_settings.apply_role_config(db, "playbooks/x.yml", ["t"], {"v": "1"}, ["n1"], gate)

    assert result == {"success": True, "message": "Apply complete", "node_count": 1, "output": "ok"}
    resolve.assert_awaited_once_with(db, ["n1"], gate)
    executor.execute_playbook.assert_awaited_once_with(
        playbook_name="playbooks/x.yml", limit=["n1"], tags=["t"], extra_vars={"v": "1"}
    )


@pytest.mark.asyncio
async def test_a_failed_apply_is_not_reported_as_complete(monkeypatch):
    executor = SimpleNamespace(execute_playbook=AsyncMock(return_value={"success": False, "output": "fatal"}))
    monkeypatch.setattr("services.playbook_executor.get_playbook_executor", lambda: executor)
    monkeypatch.setattr(role_settings, "_resolve_limit", AsyncMock(return_value=(["n1"], 1)))

    result = await role_settings.apply_role_config(object(), "playbooks/x.yml", ["t"], {}, ["n1"])

    assert (result["success"], result["node_count"], result["output"]) == (False, 1, "fatal")
    assert "complete" not in result["message"]


def _node(node_id: str, roles=(), detected=()) -> SimpleNamespace:
    return SimpleNamespace(node_id=node_id, roles=list(roles), detected_roles=list(detected))


_TTS = frozenset({"tts-worker", "autobot-tts-worker"})


@pytest.mark.asyncio
async def test_an_explicit_selection_that_matches_no_node_is_refused_never_run_unlimited():
    """An empty limit means no ``--limit``: every node. A selection of unknown ids must stop before the run."""
    with pytest.raises(role_settings.HTTPException) as caught:
        await role_settings._resolve_limit(FakeAsyncSession(default_result=[]), ["gone"], _TTS)
    assert caught.value.status_code == 404


@pytest.mark.asyncio
async def test_the_count_is_the_nodes_the_role_gate_selects_declared_or_detected():
    nodes = [_node("a", ["tts-worker"]), _node("b", detected=["autobot-tts-worker"]), _node("c", ["llm"])]

    assert await role_settings._resolve_limit(FakeAsyncSession(default_result=nodes), None, _TTS) == (None, 2)
    assert await role_settings._resolve_limit(FakeAsyncSession(default_result=nodes), None) == (None, 3), "no gate"
    picked = FakeAsyncSession(default_result=nodes[1:])
    assert await role_settings._resolve_limit(picked, ["b", "c"], _TTS) == (["b", "c"], 1), "the limit stays whole"


@pytest.mark.asyncio
@pytest.mark.parametrize("picked", [["c"], None])
async def test_a_run_that_would_change_no_node_is_refused(picked):
    db = FakeAsyncSession(default_result=[_node("c", ["llm"])])

    with pytest.raises(role_settings.HTTPException) as caught:
        await role_settings._resolve_limit(db, picked, _TTS)

    assert caught.value.status_code == 404 and "nothing was applied" in caught.value.detail
