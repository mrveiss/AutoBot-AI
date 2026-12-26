# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""GET then PUT /settings/admin/llm leaves every stored provider key untouched (#17826).

Saving any LLM setting used to overwrite every provider's stored key with its
display mask: GET masked the key, the settings page PUT the whole config back,
and the save stored the mask. Each test here GETs the config through a real
TestClient, makes one unrelated edit, PUTs the GET response back, and asserts
the stored secret reference is byte-identical and the vault was never written.
Both storage shapes are covered: the reference to the SLM vault and the inline
ciphertext an earlier version stored (a read-only fallback since #22630).

#22630: a key PUT through the route is sealed in the SLM's own vault (the real
``services/slm_vault.py`` and its envelope over in-memory rows,
``tests/test_slm_vault_double.py``) and checked by KEY NAME; a second PUT rotates it
and the consumer, ``retrieve_provider_api_key``, resolves the rotated value.

FastAPI, pydantic and ``llm_secrets.py`` are real, so response serialisation,
request validation and the merge are exercised end to end. ``api/llm_config.py``
is loaded by path with its database, auth and ORM imports stubbed -- the
package's own conftest replaces ``sqlalchemy``/``models``/``services`` with
spec-less mocks, which cannot tell one query from another -- mirroring
``tests/api/test_apply_secrets.py``. Every stub is installed through
``monkeypatch`` and withdrawn after the test.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("fastapi")

from _service_stubs import load_role_settings  # noqa: E402
from _service_stubs import stub_module as _module  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from testkit.fake_async_session import FakeAsyncSession  # noqa: E402

_BACKEND = Path(__file__).resolve().parents[2]
from test_slm_vault_double import install as _install_slm_vault  # noqa: E402

_PATH = "/settings/admin/llm"
_REF_NAME = "llm:provider:openai:api_key"  # pragma: allowlist secret -- the vault entry's name
_SECRET_FIELDS = ("api_key", "api_key_vault_id", "api_key_ref")


class _Key:
    """Stands in for ``Setting.key``: records the two comparisons llm_config makes."""

    def __eq__(self, other):  # type: ignore[override]
        return ("eq", other)

    def startswith(self, prefix):
        return ("prefix", prefix)


class _Setting:
    key = _Key()

    def __init__(self, key: str, value: str, description: str = ""):
        self.key, self.value, self.description = key, value, description


class _Select:
    def __init__(self, _model):
        self.condition = None

    def where(self, condition):
        self.condition = condition
        return self


class _Db(FakeAsyncSession):
    """A FakeAsyncSession over a dict of settings rows; queries are answered from the live dict."""

    def __init__(self, rows: dict[str, str]):
        self._rows = {k: _Setting(k, v) for k, v in rows.items()}
        super().__init__(default_result=self._answer)

    def stored(self) -> dict:
        return {p["name"]: p for p in json.loads(self._rows["llm_providers"].value)}

    def _answer(self, statement: _Select) -> list:
        kind, arg = statement.condition
        return [r for k, r in self._rows.items() if (k == arg if kind == "eq" else k.startswith(arg))]

    def add(self, row: _Setting, _warn: bool = True) -> None:
        self._rows[row.key] = row
        super().add(row, _warn)


def _load_abs(monkeypatch, alias: str, path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(alias, path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    monkeypatch.setitem(sys.modules, alias, mod)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def _load(monkeypatch, alias: str, relative: str) -> types.ModuleType:
    return _load_abs(monkeypatch, alias, _BACKEND / relative)


async def _allow() -> dict:
    return {"sub": "admin", "role": "admin"}


async def _no_db():
    yield None


def _install_stubs(monkeypatch, vault: SimpleNamespace) -> types.ModuleType:
    """Stub the imports ``llm_secrets`` needs, load it; return the ``vault_client`` stub it holds."""
    _module(monkeypatch, "sqlalchemy", select=_Select)
    _module(monkeypatch, "sqlalchemy.ext")
    _module(monkeypatch, "sqlalchemy.ext.asyncio", AsyncSession=type("AsyncSession", (), {}))
    _module(monkeypatch, "models")
    _module(monkeypatch, "models.database", Node=object, Setting=_Setting)
    # a placeholder vault: ``from services import slm_vault`` binds this attribute; the SLM double replaces it
    _module(monkeypatch, "services", slm_vault=SimpleNamespace())
    _module(monkeypatch, "services.auth", require_permission=lambda _permission: _allow)
    _module(monkeypatch, "services.database", get_db=_no_db)
    _module(monkeypatch, "services.encryption", encrypt_data=lambda v: f"ENC[{v}]", decrypt_data=lambda v: v)
    _load(monkeypatch, "services.llm_default_models", "services/llm_default_models.py")
    _module(monkeypatch, "services.playbook_executor", get_playbook_executor=lambda: None)
    _module(monkeypatch, "autobot_shared")
    _module(monkeypatch, "autobot_shared.auth")
    permission = SimpleNamespace(ADMIN_CONFIG_READ="admin:config:read", ADMIN_CONFIG_WRITE="admin:config:write")
    _module(monkeypatch, "autobot_shared.auth.permissions", Permission=permission)
    load_role_settings(monkeypatch)  # #23461: the real shared upsert and Apply helper
    # The real URL rule, loaded by path: the stubbed package above has an empty
    # __path__, so `autobot_shared.ollama_urls` is not otherwise importable.
    _load_abs(monkeypatch, "autobot_shared.ollama_urls", _BACKEND.parent / "autobot_shared" / "ollama_urls.py")
    _module(monkeypatch, "autobot_shared.ssot_config", config=SimpleNamespace(llm=SimpleNamespace(ollama_endpoint="")))
    _module(monkeypatch, "user_management")
    _module(monkeypatch, "user_management.services")
    copy_id = _load_abs(monkeypatch, "_vault_copy_id_17826", _BACKEND / "vault_copy_id.py")
    client = _module(
        monkeypatch,
        "user_management.services.vault_client",
        copy_id_or_none=lambda raw, *, label: copy_id.parse_copy_id(raw, label=label),
        VaultClientError=RuntimeError,
        VaultSecretNotFound=LookupError,
        is_configured=lambda: vault.configured,
        vault_create=vault.create,
        vault_rotate=vault.rotate,
        vault_read=vault.read,
        vault_list=AsyncMock(return_value=[]),
    )
    _load(monkeypatch, "user_management.services.llm_secrets", "user_management/services/llm_secrets.py")
    return client


def _install_pending_store(monkeypatch) -> SimpleNamespace:
    """Stand in for ``services/pending_backend_copy_deletes`` (#23200): note what was recorded and drained, and when."""
    pending = SimpleNamespace(recorded=[], drained=[])

    async def record_pending(db, copy_id, provider_name, actor):
        pending.recorded.append((copy_id, provider_name, actor, db.commits))

    async def drain_pending_quietly(bounded=False):
        pending.drained.append(_LastDb.db.commits if _LastDb.db is not None else None)

    _module(
        monkeypatch,
        "services.pending_backend_copy_deletes",
        record_pending=record_pending,
        drain_pending_quietly=drain_pending_quietly,
    )
    return pending


class _LastDb:
    """The session of the request in flight, so the stand-in drain can read its commit count."""

    db: "_Db | None" = None


@pytest.fixture()
def vault() -> SimpleNamespace:
    return SimpleNamespace(configured=True, create=AsyncMock(), rotate=AsyncMock(), read=AsyncMock())


@pytest.fixture()
def client_for(monkeypatch, vault):
    vault_client = _install_stubs(monkeypatch, vault)
    slm_double = _install_slm_vault(monkeypatch)  # after the stubs, so its error class derives from the stub's
    pending = _install_pending_store(monkeypatch)
    llm_config = _load(monkeypatch, "_llm_config_under_test_17826", "api/llm_config.py")

    def build(db: _Db) -> TestClient:
        app = FastAPI()
        app.include_router(llm_config.router)

        _LastDb.db = db

        async def _db():
            yield db

        app.dependency_overrides[_no_db] = _db
        return TestClient(app)

    build.slm = slm_double
    build.pending = pending
    build.vault_client = vault_client
    return build


@pytest.fixture()
def slm(client_for):
    return client_for.slm


def _round_trip(client: TestClient) -> tuple[dict, dict]:
    """GET, flip one unrelated field, PUT the GET response back."""
    got = client.get(_PATH)
    assert got.status_code == 200, got.text
    body = got.json()["config"]
    for provider in body["providers"]:
        assert not set(_SECRET_FIELDS) & set(provider), f"GET carries a secret field: {provider}"
    body["providers"][0]["enabled"] = not body["providers"][0]["enabled"]
    put = client.put(_PATH, json=body)
    assert put.status_code == 200, put.text
    return body, put.json()["config"]


def test_vault_path_round_trip_leaves_the_stored_reference_untouched(client_for, slm):
    before = {"name": "openai", "enabled": True}
    before["api_key_ref"] = "llm:provider:openai:api_key"  # pragma: allowlist secret
    db = _Db({"llm_providers": json.dumps([before])})

    sent, returned = _round_trip(client_for(db))

    after = db.stored()["openai"]
    assert {k: after.get(k) for k in _SECRET_FIELDS} == {k: before.get(k) for k in _SECRET_FIELDS}
    assert after["enabled"] is sent["providers"][0]["enabled"], "the unrelated edit must still land"
    assert not set(_SECRET_FIELDS) & set(returned["providers"][0]), "PUT response carries a secret field"
    assert slm.names() == [] and slm.audit == []  # the settings API never writes or resolves a key here


def test_a_key_stored_by_an_earlier_version_round_trips_byte_identical(client_for, slm):
    before = {"name": "openai", "enabled": True, "api_key": "gAAAAB-opaque-ciphertext"}  # pragma: allowlist secret
    db = _Db({"llm_providers": json.dumps([before])})

    _round_trip(client_for(db))

    assert db.stored()["openai"]["api_key"] == before["api_key"]
    assert slm.audit == []


def test_a_display_mask_put_back_is_refused_and_nothing_is_written(client_for, slm):
    """A tab loaded before #17826 still holds the old masks in its state."""
    before = {
        "name": "openai",
        "enabled": True,
        "api_key_ref": _REF_NAME,
    }  # pragma: allowlist secret
    db = _Db({"llm_providers": json.dumps([before])})
    client = client_for(db)
    body = client.get(_PATH).json()["config"]
    body["providers"][0]["api_key"] = "sk-l...b3f2"  # pragma: allowlist secret

    put = client.put(_PATH, json=body)

    assert put.status_code == 422, put.text
    assert db.stored()["openai"] == before
    assert slm.names() == [] and slm.audit == []


def test_a_provider_name_too_long_for_the_vault_is_a_422_and_nothing_is_written(client_for, slm):
    """235 characters make a 256-character vault name; the column holds 255, so no retry could ever succeed."""
    db = _Db({"llm_providers": json.dumps([{"name": "p" * 235, "enabled": True}])})
    client = client_for(db)
    body = client.get(_PATH).json()["config"]
    body["providers"][0]["api_key"] = "sk-long-name-0001"  # pragma: allowlist secret

    put = client.put(_PATH, json=body)

    assert put.status_code == 422, put.text
    assert slm.names() == [] and slm.audit == []


def _saved() -> _Db:
    return _Db({"llm_providers": json.dumps([{"name": "openai", "enabled": True}])})


def _put_key(client: TestClient, key: str):
    body = client.get(_PATH).json()["config"]
    body["providers"][0]["api_key"] = key
    return client.put(_PATH, json=body)


def test_a_key_put_through_the_route_is_in_the_slm_vault_and_a_rotation_is_what_the_consumer_resolves(client_for, slm):
    from user_management.services.llm_secrets import retrieve_provider_api_key

    db = _saved()
    client = client_for(db)

    first = _put_key(client, "sk-first-0001")  # pragma: allowlist secret
    assert first.status_code == 200, first.text
    assert "sk-first-0001" not in first.text, "PUT response echoes the submitted key"
    assert not set(_SECRET_FIELDS) & set(first.json()["config"]["providers"][0])
    assert slm.names() == ["llm:provider:openai:api_key"]  # by key name, never by value
    assert "api_key" not in db.stored()["openai"], "the plaintext key reached the settings row"

    second = _put_key(client, "sk-rotated-0002")  # pragma: allowlist secret
    assert second.status_code == 200, second.text
    assert slm.names() == ["llm:provider:openai:api_key"], "a rotation must not create a second entry"
    resolved = asyncio.run(retrieve_provider_api_key("openai", db.stored()["openai"]))
    assert resolved == "sk-rotated-0002"  # resolved on use: no restart between the PUT and the read


def test_each_vault_write_through_the_route_audits_the_key_name_the_actor_and_the_operation_not_the_value(
    client_for, slm
):
    client = client_for(_saved())
    _put_key(client, "sk-first-0001")  # pragma: allowlist secret
    _put_key(client, "sk-rotated-0002")  # pragma: allowlist secret

    events = [(e["resource"], e["actor"], e["operation"]) for e in slm.audit]
    assert events == [
        ("llm:provider:openai:api_key", "admin", "set"),
        ("llm:provider:openai:api_key", "admin", "rotate"),
    ]
    assert "sk-first-0001" not in repr(slm.audit) and "sk-rotated-0002" not in repr(slm.audit)


@pytest.mark.parametrize("names", [["openai", "openai"], [""]])
def test_duplicate_or_empty_provider_names_are_refused(client_for, slm, names):
    """Secrets are matched by name: two providers sharing one would share -- and overwrite -- one secret."""
    client = client_for(_saved())
    body = client.get(_PATH).json()["config"]
    body["providers"] = [{"name": n, "api_key": "sk-new-0002"} for n in names]  # pragma: allowlist secret

    put = client.put(_PATH, json=body)

    assert put.status_code == 422, put.text
    assert slm.names() == []


def test_a_vault_outage_is_a_503_not_a_bare_500(client_for, slm):
    slm.audit_fails = True  # the vault refuses a write it cannot audit
    client = client_for(_saved())

    put = _put_key(client, "sk-new-0003")  # pragma: allowlist secret

    assert put.status_code == 503, put.text
    assert "audit store down" not in put.text


# ---------------------------------------------------------------------------
# Removing or renaming a provider (#17858)
# ---------------------------------------------------------------------------

_GONE_REF = "llm:provider:old-gone:api_key"  # pragma: allowlist secret -- what the removed entry references
_BY_NAME = "llm:provider:gone:api_key"  # pragma: allowlist secret -- a row that only shares the name


def _seed(slm, *names: str) -> None:
    for name in names:
        value = f"sk-{name}"  # pragma: allowlist secret
        kind = "llm-api-key"  # pragma: allowlist secret
        asyncio.run(slm.module.set_secret(None, name, value, secret_type=kind, actor="seed"))


def _two_providers_db() -> _Db:
    stored = [
        {"name": "openai", "enabled": True, "api_key_ref": _REF_NAME},
        {"name": "gone", "enabled": True, "api_key_ref": _GONE_REF},
    ]
    return _Db({"llm_providers": json.dumps(stored)})


def _put_providers(client: TestClient, providers: list[dict]):
    body = client.get(_PATH).json()["config"]
    body["providers"] = providers
    return client.put(_PATH, json=body)


def test_removing_a_provider_deletes_exactly_the_key_its_entry_references(client_for, slm):
    _seed(slm, _REF_NAME, _GONE_REF, _BY_NAME)
    db = _two_providers_db()

    put = _put_providers(client_for(db), [{"name": "openai", "enabled": True}])

    assert put.status_code == 200, put.text
    assert slm.names() == sorted([_REF_NAME, _BY_NAME]), "only the referenced entry goes; a same-named row stays"
    assert list(db.stored()) == ["openai"] and db.stored()["openai"]["api_key_ref"] == _REF_NAME
    assert [(e["resource"], e["operation"]) for e in slm.audit][-1] == (_GONE_REF, "delete")
    assert "sk-" not in repr(slm.audit[-1])


def test_a_failed_key_delete_is_a_503_and_the_save_does_not_commit(client_for, slm, monkeypatch):
    _seed(slm, _REF_NAME, _GONE_REF)
    monkeypatch.setattr(slm.module, "delete_secret", AsyncMock(side_effect=slm.module.SlmVaultError("down")))
    db = _two_providers_db()

    put = _put_providers(client_for(db), [{"name": "openai", "enabled": True}])

    assert put.status_code == 503, put.text
    assert (db.rollbacks, db.commits) == (1, 0)
    assert sorted(db.stored()) == ["gone", "openai"], "the stored list still holds the provider"
    assert slm.names() == sorted([_REF_NAME, _GONE_REF])


def test_a_dropped_providers_backend_copy_is_recorded_before_the_commit_and_deleted_only_after_it(
    client_for, slm, monkeypatch
):
    """#23200: the external delete moved after the commit; the save only records it, in its own transaction."""
    uvc = client_for.vault_client
    backend = AsyncMock(return_value=True)
    monkeypatch.setattr(uvc, "delete_backend_copy", backend, raising=False)
    copy_id = uuid.uuid4()
    stored = [{"name": "openai", "enabled": True}, {"name": "gone", "api_key_vault_id": str(copy_id)}]
    db = _Db({"llm_providers": json.dumps(stored)})

    put = _put_providers(client_for(db), [{"name": "openai", "enabled": True}])

    assert put.status_code == 200, put.text
    backend.assert_not_called()  # the save itself never makes the external call
    assert client_for.pending.recorded == [(copy_id, "gone", "admin", 0)]  # recorded before the commit ...
    assert client_for.pending.drained == [1] and db.commits == 1  # ... and performed after it


def test_a_failing_commit_after_a_dropped_provider_deletes_no_backend_copy(client_for, slm, monkeypatch):
    """#23200: the kept provider's key copy is still there when the save's commit fails."""
    uvc = client_for.vault_client
    backend = AsyncMock(return_value=True)
    monkeypatch.setattr(uvc, "delete_backend_copy", backend, raising=False)
    stored = [{"name": "openai", "enabled": True}, {"name": "gone", "api_key_vault_id": str(uuid.uuid4())}]
    db = _Db({"llm_providers": json.dumps(stored)})
    monkeypatch.setattr(db, "commit", AsyncMock(side_effect=RuntimeError("commit failed")))

    with pytest.raises(RuntimeError, match="commit failed"):
        _put_providers(client_for(db), [{"name": "openai", "enabled": True}])

    backend.assert_not_called()
    assert client_for.pending.drained == []  # the post-commit step never ran


def test_a_failing_commit_after_a_dropped_provider_leaves_the_kept_providers_key_readable(client_for, slm, monkeypatch):
    """#23200 AC2: the kept provider holds a stored key and a backend copy; a failed commit loses neither.

    The in-memory ``_Db`` has no rollback, so this proves the save does not strip the kept key and does not
    prove a DB rollback.
    """
    from user_management.services.llm_secrets import retrieve_provider_api_key

    _seed(slm, _REF_NAME, _GONE_REF)
    backend = AsyncMock(return_value=True)
    monkeypatch.setattr(client_for.vault_client, "delete_backend_copy", backend, raising=False)
    stored = [
        {"name": "openai", "enabled": True, "api_key_ref": _REF_NAME, "api_key_vault_id": str(uuid.uuid4())},
        {"name": "gone", "api_key_ref": _GONE_REF, "api_key_vault_id": str(uuid.uuid4())},
    ]
    db = _Db({"llm_providers": json.dumps(stored)})
    monkeypatch.setattr(db, "commit", AsyncMock(side_effect=RuntimeError("commit failed")))

    with pytest.raises(RuntimeError, match="commit failed"):
        _put_providers(client_for(db), [{"name": "openai", "enabled": True}])

    kept = db.stored()["openai"]
    assert kept["api_key_ref"] == _REF_NAME and kept["api_key_vault_id"] == stored[0]["api_key_vault_id"]
    assert _REF_NAME in slm.names(), "the kept provider's vault entry survived the failed save"
    resolved = asyncio.run(retrieve_provider_api_key("openai", kept))
    assert resolved == f"sk-{_REF_NAME}"  # pragma: allowlist secret -- the value _seed stored
    backend.assert_not_called()  # no external copy, the kept provider's included, was deleted
    assert client_for.pending.drained == []


def test_a_rename_that_leaves_the_new_name_keyless_is_refused_and_nothing_is_deleted(client_for, slm):
    """The request has no stable id or previous name, so remove+add cannot be told from a rename: 409."""
    _seed(slm, _REF_NAME, _GONE_REF)
    db = _two_providers_db()

    put = _put_providers(client_for(db), [{"name": "openai"}, {"name": "renamed", "enabled": True}])

    assert put.status_code == 409, put.text
    assert "enter the key again" in put.json()["detail"]
    assert slm.names() == sorted([_REF_NAME, _GONE_REF])
    assert sorted(db.stored()) == ["gone", "openai"] and db.commits == 0


def test_an_unrelated_keyless_provider_alongside_a_removal_is_refused_with_the_plain_text(client_for, slm):
    """No provider type exists to narrow on, so the guard stays and says what to do."""
    _seed(slm, _REF_NAME, _GONE_REF)
    db = _two_providers_db()

    put = _put_providers(client_for(db), [{"name": "openai"}, {"name": "ollama-local", "enabled": True}])

    detail = put.json()["detail"]
    assert put.status_code == 409 and "save the removal first" in detail and "enter the key again" in detail
    assert slm.names() == sorted([_REF_NAME, _GONE_REF]) and db.commits == 0


def _two_dropped_providers() -> tuple[list[dict], list[str]]:
    """The stored list: one kept provider and two with a vault ref and a backend copy; the refs in order."""
    stored: list[dict] = [{"name": "openai", "enabled": True}]
    for name in ("one", "two"):
        ref = f"llm:provider:{name}:api_key"  # pragma: allowlist secret
        stored.append({"name": name, "api_key_ref": ref, "api_key_vault_id": str(uuid.uuid4())})
    return stored, [p["api_key_ref"] for p in stored[1:]]


def _assert_vault_deletes(vault_delete: AsyncMock, refs: list[str]) -> None:
    """Phase 1 deleted each dropped provider's own vault row, in order, in one session as one actor."""
    assert [c.args[1] for c in vault_delete.await_args_list] == refs
    assert len({id(c.args[0]) for c in vault_delete.await_args_list}) == 1
    assert len({c.kwargs["actor"] for c in vault_delete.await_args_list}) == 1


def test_a_failed_vault_delete_for_the_second_dropped_provider_calls_no_backend_delete(
    client_for, slm, vault, monkeypatch
):
    uvc = client_for.vault_client
    backend = AsyncMock(return_value=True)
    monkeypatch.setattr(uvc, "delete_backend_copy", backend, raising=False)
    fail = slm.module.SlmVaultError("down")
    vault_delete = AsyncMock(side_effect=[True, fail])
    monkeypatch.setattr(slm.module, "delete_secret", vault_delete)
    stored, refs = _two_dropped_providers()
    db = _Db({"llm_providers": json.dumps(stored)})

    put = _put_providers(client_for(db), [{"name": "openai", "enabled": True}])

    assert put.status_code == 503, put.text
    _assert_vault_deletes(vault_delete, refs)
    backend.assert_not_called()
    assert (db.rollbacks, db.commits) == (1, 0)


def test_two_dropped_providers_record_two_pending_deletes_and_call_no_backend_delete(
    client_for, slm, vault, monkeypatch
):
    uvc = client_for.vault_client
    backend = AsyncMock(return_value=True)
    monkeypatch.setattr(uvc, "delete_backend_copy", backend, raising=False)
    vault_delete = AsyncMock(side_effect=[True, True])
    monkeypatch.setattr(slm.module, "delete_secret", vault_delete)
    stored, refs = _two_dropped_providers()
    db = _Db({"llm_providers": json.dumps(stored)})

    put = _put_providers(client_for(db), [{"name": "openai", "enabled": True}])

    assert put.status_code == 200, put.text
    _assert_vault_deletes(vault_delete, refs)
    backend.assert_not_called()
    assert [(c, n) for c, n, _a, _k in client_for.pending.recorded] == [
        (uuid.UUID(stored[1]["api_key_vault_id"]), "one"),
        (uuid.UUID(stored[2]["api_key_vault_id"]), "two"),
    ]


def test_a_rename_with_the_key_re_entered_replaces_the_old_key(client_for, slm):
    _seed(slm, _REF_NAME, _GONE_REF)
    db = _two_providers_db()

    new = {"name": "renamed", "enabled": True, "api_key": "sk-renamed-0005"}  # pragma: allowlist secret
    put = _put_providers(client_for(db), [{"name": "openai"}, new])

    assert put.status_code == 200, put.text
    assert slm.names() == sorted([_REF_NAME, "llm:provider:renamed:api_key"])
    assert sorted(db.stored()) == ["openai", "renamed"]


def test_the_connection_test_dials_the_ssot_ollama_url_by_default(client_for, slm, monkeypatch):
    """#18357: with no endpoint in the request, ``POST /test`` uses ``config.ollama_url``."""
    client = client_for(_saved())
    llm_config = sys.modules["_llm_config_under_test_17826"]
    ssot = sys.modules["autobot_shared.ssot_config"].config
    monkeypatch.setattr(ssot, "ollama_url", "http://ollama.example.test:21434", raising=False)
    dialed = []

    async def probe(endpoint):
        dialed.append(endpoint)
        return {"success": True, "message": "ok", "provider": "ollama"}

    monkeypatch.setattr(llm_config, "_test_ollama", probe)

    response = client.post(f"{_PATH}/test", json={"provider": "ollama"})

    assert response.status_code == 200, response.text
    assert dialed == ["http://ollama.example.test:21434"]
