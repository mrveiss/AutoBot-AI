# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A key deleted without backend credentials never serves its possible main-backend copy (#23199 AC2).

``retrieve_secret`` is loaded by path over an in-memory tombstone table (the ``_find_tombstone`` /
``_new_tombstone`` seams, as ``test_pending_backend_copy_deletes_23200`` does for its table; the package conftest
stubs ``sqlalchemy`` and ``models``). The route's ``_record_possible_remote_copy`` is loaded by the shared route
loader. A SLM-only key on a standalone SLM keeps deleting without any backend: see
``test_apply_secrets.test_a_standalone_delete_still_succeeds_when_no_approval_queue_exists_and_the_audit_keeps_the_record``.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from _slm_secrets_route_loader import load_secrets_route
from fastapi import HTTPException
from test_slm_vault_double import import_seams  # noqa: E402

from testkit.fake_async_session import FakeAsyncSession

_BACKEND = Path(__file__).resolve().parents[2]
_UVC_KEY = "user_management.services.vault_client"
_KEY = "ollama_token"  # pragma: allowlist secret -- a key NAME
_COPY_VALUE = "main-backend-copy-value"


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def resolver(monkeypatch):
    """The real resolver over an in-memory tombstone table, a configured backend client holding a copy of the key."""
    client = sys.modules[_UVC_KEY]
    monkeypatch.setattr(client, "is_configured", lambda: True, raising=False)
    monkeypatch.setattr(client, "vault_read", AsyncMock(return_value=_COPY_VALUE), raising=False)
    spec = importlib.util.spec_from_file_location(
        "_resolver_tombstone_under_test", _BACKEND / "services" / "system_secrets_vault.py"
    )
    mod = importlib.util.module_from_spec(spec)
    with import_seams():
        spec.loader.exec_module(mod)
    committed: list = []
    session = FakeAsyncSession()

    async def _find(_session, key):
        return next((r for r in [*committed, *session.added] if r.key == key), None)

    monkeypatch.setattr(mod, "_find_tombstone", _find)
    monkeypatch.setattr(mod, "_new_tombstone", lambda key, actor: SimpleNamespace(key=key, actor=actor))
    monkeypatch.setattr(mod, "_slm_vault_get", AsyncMock(return_value=None))
    monkeypatch.setattr(mod, "_legacy_get", AsyncMock(return_value=None))
    monkeypatch.setattr(mod, "_find_vault_id_by_name", AsyncMock(return_value=uuid.uuid4()))
    mod.session, mod.committed, mod.vault_read = session, committed, client.vault_read
    return mod


def test_without_a_tombstone_the_main_backend_copy_is_served(resolver):
    assert _run(resolver.retrieve_secret(resolver.session, _KEY)) == _COPY_VALUE


def test_a_delete_without_credentials_then_credentials_restored_never_serves_the_copy(resolver):
    _run(resolver.record_backend_copy_tombstone(resolver.session, _KEY, "admin-1"))
    resolver.committed.extend(resolver.session.added)  # the delete committed; credentials are configured again

    assert _run(resolver.retrieve_secret(resolver.session, _KEY)) is None
    resolver.vault_read.assert_not_awaited()


def test_a_tombstone_names_only_its_own_key(resolver):
    _run(resolver.record_backend_copy_tombstone(resolver.session, _KEY, "admin-1"))

    assert _run(resolver.retrieve_secret(resolver.session, "another_key")) == _COPY_VALUE


def test_recording_a_tombstone_twice_adds_one_row_and_never_commits(resolver):
    _run(resolver.record_backend_copy_tombstone(resolver.session, _KEY, "admin-1"))
    _run(resolver.record_backend_copy_tombstone(resolver.session, _KEY, "admin-2"))

    assert [(r.key, r.actor) for r in resolver.session.added] == [(_KEY, "admin-1")]
    assert resolver.session.commits == 0


# -- the route: the tombstone rides the delete's own transaction ------------------------------------------------


class _VaultError(Exception):
    pass


@pytest.fixture()
def route(monkeypatch):
    mod = load_secrets_route("_secrets_tombstone_test")
    monkeypatch.setattr(mod, "propose_remote_copy_removal", AsyncMock(return_value={"status": "pending"}))
    monkeypatch.setattr(mod, "ApprovalRefused", type("_Refused", (Exception,), {}))

    async def _tombstone(db, key, actor):
        db.add(SimpleNamespace(key=key, actor=actor))

    monkeypatch.setattr(mod, "record_backend_copy_tombstone", _tombstone)
    monkeypatch.setattr(
        mod,
        "slm_vault",
        SimpleNamespace(
            SlmVaultError=_VaultError,
            record_remote_copy_possible=AsyncMock(),
            refusal_http=lambda exc: HTTPException(status_code=503),
        ),
    )
    return mod


def test_the_tombstone_joins_the_deletes_transaction_and_the_helper_never_commits(route):
    db = FakeAsyncSession()

    _run(route._record_possible_remote_copy(db, _KEY, "admin-1"))

    assert [(r.key, r.actor) for r in db.added] == [(_KEY, "admin-1")]
    assert db.commits == 0  # the delete route's single commit makes tombstone and delete durable together


def test_a_failed_audit_rolls_the_tombstone_back_with_the_delete(route):
    route.slm_vault.record_remote_copy_possible = AsyncMock(side_effect=_VaultError("audit store down"))
    db = FakeAsyncSession(assign_ids=True)  # a flushed object is then visible in ``db.rows``

    with pytest.raises(HTTPException):
        _run(route._record_possible_remote_copy(db, _KEY, "admin-1"))

    assert db.rollbacks == 1 and db.commits == 0
    assert db.added  # ``added`` is the double's call record: it keeps the tombstone the route asked to add
    _run(db.commit())  # the rollback discarded it, so committing now persists no tombstone (no delete, no tombstone)
    assert db.rows == {}
