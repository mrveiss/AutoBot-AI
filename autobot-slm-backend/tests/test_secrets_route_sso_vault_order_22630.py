# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""create/update of an ``sso:provider:`` secret writes the vault BEFORE the row commits (#22630).

A vault failure must roll the row back and answer 502 with nothing half-applied.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
KEY = "sso:provider:00000000-0000-4000-8000-000000000001:client_secret"


def _load_route():
    for extra in (str(ROOT), str(ROOT.parent)):
        if extra not in sys.path:
            sys.path.insert(0, extra)
    spec = importlib.util.spec_from_file_location("_real_secrets_api_22630", ROOT / "api/secrets.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Row:
    key = None

    def __init__(self, **kw):
        self.__dict__.update(kw)


class _Db:
    def __init__(self, existing=None):
        self.existing, self.events = existing, []

    async def execute(self, _stmt):
        return SimpleNamespace(scalar_one_or_none=lambda: self.existing)

    def add(self, _row):
        self.events.append("add")

    async def commit(self):
        self.events.append("commit")

    async def rollback(self):
        self.events.append("rollback")

    async def refresh(self, _row):
        self.events.append("refresh")


@pytest.fixture()
def route(monkeypatch):
    try:
        mod = _load_route()
    except Exception as exc:
        pytest.skip(f"SLM secrets route not importable here: {exc}")
    calls = {"manager": [], "mirror": []}

    class Manager:
        fail = False

        def __init__(self, db):
            self.db = db

        async def store_from_secret_key(self, key, value):
            self.db.events.append("vault")
            calls["manager"].append((key, value))
            if Manager.fail:
                raise mod.VaultClientError("down")
            return True

    async def mirror(key, value):
        calls["mirror"].append(key)

    async def no_warning(*_a):
        return None

    monkeypatch.setattr(mod, "SSOSecretsManager", Manager)
    monkeypatch.setattr(mod, "mirror_secret_to_vault", mirror)
    monkeypatch.setattr(mod, "_validate_if_hf_token", no_warning)
    monkeypatch.setattr(mod, "_drop_pepper_cache_for", lambda _k: None)
    monkeypatch.setattr(mod, "encrypt_data", lambda v: f"enc:{v}")
    monkeypatch.setattr(mod, "select", lambda *_a: SimpleNamespace(where=lambda *_b: None))
    monkeypatch.setattr(mod, "SystemSecret", _Row)
    monkeypatch.setattr(mod, "SecretResponse", SimpleNamespace(model_validate=lambda r: SimpleNamespace(warning=None)))
    return SimpleNamespace(mod=mod, Manager=Manager, calls=calls)


@pytest.mark.asyncio
async def test_create_writes_the_vault_before_the_commit(route):
    db = _Db()
    data = SimpleNamespace(key=KEY, value="v", category="sso", description="d")
    await route.mod.create_secret(data, db, {})
    assert route.calls["manager"] == [(KEY, "v")]
    assert db.events.index("vault") < db.events.index("commit")


@pytest.mark.asyncio
async def test_update_writes_the_vault_before_the_commit(route):
    row = _Row(encrypted_value="old", category="sso", description="d")
    db = _Db(existing=row)
    await route.mod.update_secret(KEY, SimpleNamespace(value="v", category=None, description=None), db, {})
    assert route.calls["manager"] == [(KEY, "v")]
    assert db.events.index("vault") < db.events.index("commit")


@pytest.mark.asyncio
async def test_update_without_a_value_does_not_touch_the_vault(route):
    db = _Db(existing=_Row(encrypted_value="old", category="sso", description="d"))
    await route.mod.update_secret(KEY, SimpleNamespace(value=None, category="x", description=None), db, {})
    assert route.calls["manager"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("op", ["create", "update"])
async def test_a_vault_failure_rolls_back_and_answers_502(route, op):
    from fastapi import HTTPException

    route.Manager.fail = True
    db = _Db(existing=None if op == "create" else _Row(encrypted_value="old", category="sso", description="d"))
    with pytest.raises(HTTPException) as err:
        if op == "create":
            await route.mod.create_secret(SimpleNamespace(key=KEY, value="v", category="sso", description="d"), db, {})
        else:
            await route.mod.update_secret(KEY, SimpleNamespace(value="v", category=None, description=None), db, {})
    assert err.value.status_code == 502
    assert err.value.detail == "vault write failed; nothing was changed"
    assert "commit" not in db.events and "rollback" in db.events
    assert route.calls["mirror"] == []
