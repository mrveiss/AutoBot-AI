# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM's own vault: sealed storage by key name, rotation resolved on use, audit without values (#22630).

Runs the real ``services/slm_vault.py`` and its real envelope over in-memory rows
(``tests/test_slm_vault_double.py``): a value is checked by the KEY NAME it is stored under and by what the
sealed row holds, never by printing it, and the audit entries are read back for the key name, the actor and
the operation.
"""

import asyncio
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_slm_vault_double import ROOT_KEY_ENV, install  # noqa: E402

from testkit.fake_async_session import FakeAsyncSession  # noqa: E402

_TYPE_SYSTEM = "system-secret"
_TYPE_SSO = "sso-credential"

KEY, FIRST, SECOND = "hf_token", "first-value-0123", "second-value-4567"  # pragma: allowlist secret


@pytest.fixture()
def vault(monkeypatch):
    return install(monkeypatch)


def _run(coro):
    return asyncio.run(coro)


def test_a_key_set_is_in_the_vault_by_name_and_sealed(vault):
    _run(
        vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE_SYSTEM, actor="admin-1")
    )  # pragma: allowlist secret
    assert vault.names() == [KEY]
    stored = json.dumps([vault.rows[KEY].sealed_value, vault.rows[KEY].wrapped_dek])
    assert FIRST not in stored
    assert _run(vault.module.get_secret(None, KEY)) == FIRST


def test_a_rotated_key_is_resolved_on_the_next_read(vault):
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE_SYSTEM, actor="admin-1"))
    sealed_before = dict(vault.rows[KEY].sealed_value)
    operation = _run(vault.module.set_secret(None, KEY, SECOND, secret_type=_TYPE_SYSTEM, actor="admin-1"))
    assert operation == "rotate"
    assert vault.rows[KEY].sealed_value != sealed_before
    assert _run(vault.module.get_secret(None, KEY)) == SECOND
    assert vault.names() == [KEY]


def test_a_rotation_keeps_the_entrys_stored_type(vault):
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE_SSO, actor="admin-1"))
    _run(vault.module.set_secret(None, KEY, SECOND, secret_type=_TYPE_SYSTEM, actor="admin-1"))
    assert vault.rows[KEY].secret_type == _TYPE_SSO


def test_a_rewrap_moves_the_dek_to_a_new_root_key_and_the_value_opens_under_it(vault, monkeypatch):
    import base64
    import os

    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE_SYSTEM, actor="admin-1"))
    before = dict(vault.rows[KEY].wrapped_dek)
    new_root = base64.urlsafe_b64encode(os.urandom(32)).decode()

    assert _run(vault.rotation.rewrap_secret(None, KEY, new_root, actor="admin-2")) is True
    assert _run(vault.rotation.rewrap_secret(None, "absent", new_root)) is False

    assert vault.rows[KEY].wrapped_dek != before
    assert (vault.audit[-1]["actor"], vault.audit[-1]["operation"]) == ("admin-2", "rewrap")
    monkeypatch.setenv(ROOT_KEY_ENV, new_root)
    assert _run(vault.module.get_secret(None, KEY)) == FIRST
    with pytest.raises(vault.module.SlmVaultError) as refused:
        _run(vault.rotation.rewrap_secret(None, KEY, "not-32-bytes"))
    assert new_root not in repr(vault.audit) and new_root not in str(refused.value)


def test_a_rewrap_retried_after_it_landed_succeeds_and_changes_nothing(vault, monkeypatch):
    import base64
    import os

    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE_SYSTEM, actor="admin-1"))
    new_root = base64.urlsafe_b64encode(os.urandom(32)).decode()
    assert _run(vault.rotation.rewrap_secret(None, KEY, new_root, actor="admin-2")) is True
    landed, audited = dict(vault.rows[KEY].wrapped_dek), len(vault.audit)

    assert _run(vault.rotation.rewrap_secret(None, KEY, new_root, actor="admin-2")) is True  # the retry

    assert vault.rows[KEY].wrapped_dek == landed and len(vault.audit) == audited
    assert new_root not in repr(vault.audit)
    monkeypatch.setenv(ROOT_KEY_ENV, new_root)
    assert _run(vault.module.get_secret(None, KEY)) == FIRST


def test_a_rewrap_of_a_tampered_row_still_fails_and_never_names_the_new_key(vault):
    import base64
    import os

    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE_SYSTEM, actor="admin-1"))
    other = base64.urlsafe_b64encode(os.urandom(32)).decode()
    _run(vault.module.set_secret(None, "other", SECOND, secret_type=_TYPE_SYSTEM, actor="admin-1"))
    vault.rows[KEY].wrapped_dek = dict(vault.rows["other"].wrapped_dek)  # a DEK bound to another secret
    with pytest.raises(vault.module.SlmVaultError) as refused:
        _run(vault.rotation.rewrap_secret(None, KEY, other))
    assert other not in str(refused.value) and other not in repr(vault.audit)


def test_set_rotate_and_delete_each_audit_one_entry_without_the_value(vault):
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE_SYSTEM, actor="admin-1"))
    _run(vault.module.set_secret(None, KEY, SECOND, secret_type=_TYPE_SYSTEM, actor="admin-2"))
    assert _run(vault.module.delete_secret(None, KEY, actor="admin-3")) is True
    events = [(e["resource"], e["actor"], e["operation"]) for e in vault.audit]
    assert events == [(KEY, "admin-1", "set"), (KEY, "admin-2", "rotate"), (KEY, "admin-3", "delete")]
    assert FIRST not in repr(vault.audit) and SECOND not in repr(vault.audit)
    assert vault.names() == []


def test_every_vault_write_is_an_attempt_bound_to_the_session_it_commits_in(vault):
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE_SYSTEM, actor="admin-1"))
    _run(vault.module.delete_secret(None, KEY, actor="admin-1"))
    assert [e["phase"] for e in vault.audit] == ["intent", "intent"]
    assert {e["outcome"] for e in vault.audit} == {"attempted"}  # never a completion claim
    assert len(vault.attempt_sessions) == 2 and None not in vault.attempt_sessions


def test_deleting_an_absent_key_audits_nothing(vault):
    assert _run(vault.module.delete_secret(None, KEY, actor="admin-1")) is False
    assert vault.audit == []


def test_a_write_the_audit_cannot_record_is_refused(vault):
    vault.audit_fails = True
    with pytest.raises(vault.module.SlmVaultError):
        _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE_SYSTEM, actor="admin-1"))


def test_a_refused_create_leaves_no_row(vault):
    vault.audit_fails = True
    with pytest.raises(vault.module.SlmVaultError):
        _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE_SYSTEM, actor="admin-1"))
    assert vault.names() == []


def test_a_refused_rotation_keeps_the_previous_value(vault):
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE_SYSTEM, actor="admin-1"))
    sealed_before = dict(vault.rows[KEY].sealed_value)
    vault.audit_fails = True
    with pytest.raises(vault.module.SlmVaultError):
        _run(vault.module.set_secret(None, KEY, SECOND, secret_type=_TYPE_SYSTEM, actor="admin-1"))
    vault.audit_fails = False
    assert vault.rows[KEY].sealed_value == sealed_before
    assert _run(vault.module.get_secret(None, KEY)) == FIRST


def test_a_failure_on_a_callers_session_is_not_rolled_back_by_the_vault(vault):
    """Like the real _scoped: only an owned session rolls back, so a caller's session must roll back itself."""
    vault.audit_fails = True
    caller_session = FakeAsyncSession()
    with pytest.raises(vault.module.SlmVaultError):
        _run(vault.module.set_secret(caller_session, KEY, FIRST, secret_type=_TYPE_SYSTEM, actor="admin-1"))
    assert vault.names() == [KEY]  # the flushed row stays: the caller's rollback, not the vault, removes it


def test_a_refused_delete_keeps_the_row(vault):
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE_SYSTEM, actor="admin-1"))
    vault.audit_fails = True
    with pytest.raises(vault.module.SlmVaultError):
        _run(vault.module.delete_secret(None, KEY, actor="admin-1"))
    vault.audit_fails = False
    assert vault.names() == [KEY]
    assert _run(vault.module.get_secret(None, KEY)) == FIRST


def test_create_only_never_replaces_a_stored_value(vault):
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE_SYSTEM, actor="admin-1"))
    audited = len(vault.audit)
    with pytest.raises(vault.module.SlmVaultEntryExists):
        _run(vault.module.set_secret(None, KEY, SECOND, secret_type=_TYPE_SYSTEM, actor="svc", create_only=True))
    assert _run(vault.module.get_secret(None, KEY)) == FIRST  # the newer value is untouched
    assert len(vault.audit) == audited


def test_without_a_root_key_nothing_is_sealed(vault, monkeypatch):
    monkeypatch.delenv(ROOT_KEY_ENV)
    assert vault.module.root_key_usable() is False
    with pytest.raises(vault.module.SlmVaultUnavailable):
        _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE_SYSTEM, actor="admin-1"))


def test_an_unusable_root_key_is_said_once_when_readers_fall_back_never_per_read(vault, monkeypatch, caplog):
    from autobot_shared.logging_once import reset_log_once

    reset_log_once()
    monkeypatch.delenv(ROOT_KEY_ENV)
    with caplog.at_level("WARNING"):
        assert [vault.module.vault_readable() for _ in range(3)] == [False, False, False]
    assert caplog.text.count("root key is unset or unusable") == 1
    fallback = [r.getMessage() for r in caplog.records if "legacy copies" in r.getMessage()]
    assert len(fallback) == 1 and ROOT_KEY_ENV not in fallback[0]  # the envelope's own diagnostic may name the variable


def test_a_legacy_only_delete_is_audited_with_its_store(vault):
    _run(vault.module.record_legacy_delete(KEY, "admin-1", db=FakeAsyncSession()))
    assert [(e["resource"], e["actor"], e["operation"], e["store"]) for e in vault.audit] == [
        (KEY, "admin-1", "delete", "legacy")
    ]


def test_a_row_moved_onto_another_secret_does_not_open(vault):
    _run(vault.module.set_secret(None, "one", FIRST, secret_type=_TYPE_SYSTEM, actor="a"))
    _run(vault.module.set_secret(None, "two", SECOND, secret_type=_TYPE_SYSTEM, actor="a"))
    vault.rows["two"].sealed_value = vault.rows["one"].sealed_value
    vault.rows["two"].wrapped_dek = vault.rows["one"].wrapped_dek
    with pytest.raises(vault.module.SlmVaultError):
        _run(vault.module.get_secret(None, "two"))


def test_the_vault_error_is_a_vault_client_error_so_existing_503_handlers_catch_it(vault):
    from user_management.services.vault_client import VaultClientError

    assert issubclass(vault.module.SlmVaultError, VaultClientError)


def test_a_transaction_whose_second_write_cannot_be_audited_rolls_back_the_first(vault):
    async def two_writes():
        async with vault.module.transaction() as db:
            await vault.module.set_secret(db, "one", FIRST, secret_type=_TYPE_SSO, actor="admin-1")
            vault.audit_fails = True  # the second field's intent entry cannot be stored
            await vault.module.set_secret(db, "two", SECOND, secret_type=_TYPE_SSO, actor="admin-1")

    with pytest.raises(vault.module.SlmVaultError):
        _run(two_writes())
    assert vault.names() == []


def test_a_transaction_whose_second_delete_cannot_be_audited_keeps_the_first_entry(vault):
    for name, value in (("one", FIRST), ("two", SECOND)):
        _run(vault.module.set_secret(None, name, value, secret_type=_TYPE_SSO, actor="admin-1"))

    async def two_deletes():
        async with vault.module.transaction() as db:
            await vault.module.delete_secret(db, "one", actor="admin-2")
            vault.audit_fails = True
            await vault.module.delete_secret(db, "two", actor="admin-2")

    with pytest.raises(vault.module.SlmVaultError):
        _run(two_deletes())
    vault.audit_fails = False
    assert vault.names() == ["one", "two"]


def test_a_completed_transaction_keeps_every_write(vault):
    async def two_writes():
        async with vault.module.transaction() as db:
            await vault.module.set_secret(db, "one", FIRST, secret_type=_TYPE_SSO, actor="admin-1")
            await vault.module.set_secret(db, "two", SECOND, secret_type=_TYPE_SSO, actor="admin-1")

    _run(two_writes())
    assert vault.names() == ["one", "two"]
    assert len(vault.audit) == 2


def test_the_name_limit_is_the_model_column_width():
    """``NAME_MAX_LENGTH`` and the ``name`` column's width are one limit written twice (the conftest stubs the model,
    so the service cannot import it): read both from source and require them equal, so widening one fails here."""
    slm = Path(__file__).resolve().parents[1]
    service = (slm / "services" / "slm_vault.py").read_text(encoding="utf-8")
    model = (slm / "models" / "slm_vault_secret.py").read_text(encoding="utf-8")
    limit = re.search(r"(?m)^NAME_MAX_LENGTH = (\d+)$", service)
    column = re.search(r"(?m)^\s+name = Column\(String\((\d+)\)", model)
    assert limit and column, "NAME_MAX_LENGTH or the name column is no longer where this test reads it"
    assert int(limit.group(1)) == int(column.group(1))
