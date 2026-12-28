# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A staged ``<name>:pending`` row and the root-key rotation / the active-name writes (#22630).

(1) ``rewrap_secret`` moves the staged row with the active one, so ``finish_rotation`` is not stalled by a row a failed
value rotation left behind. (2) A write or delete of the active name removes the stale staged value, so a paused
promote can neither overwrite the later write nor recreate a deleted entry; staging and promote still work.
Real ``services/slm_vault.py`` and envelope over in-memory rows.
"""

from __future__ import annotations

import asyncio
import base64
import os

import pytest
import test_slm_vault_double as _slm_double  # tests/ is on sys.path via tests/conftest.py

_NAME = "sso/provider-1/client_secret"  # pragma: allowlist secret -- a vault entry name
_TYPE = "sso-credential"


def _run(coro):
    return asyncio.run(coro)


def _new_root() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


@pytest.fixture()
def vault(monkeypatch):
    return _slm_double.install(monkeypatch)


def _stage(vault, name=_NAME, value="staged-value-0123"):
    return _run(vault.module.set_pending(None, name, value, secret_type=_TYPE))


def _finish(vault, monkeypatch, new_root):
    monkeypatch.setenv(_slm_double.ROOT_KEY_ENV, new_root)  # this process has cut over
    return _run(vault.rotation.finish_rotation(None, new_root))


def test_a_staged_row_is_rewrapped_with_the_active_one_so_finish_succeeds(vault, monkeypatch):
    _run(vault.module.set_secret(None, _NAME, "active-value-0123", secret_type=_TYPE))
    _stage(vault)
    new_root = _new_root()

    assert _run(vault.rotation.rewrap_secret(None, _NAME, new_root)) is True

    assert _finish(vault, monkeypatch, new_root) is True  # on the old code: SlmVaultRotationNotFinishable (409)
    assert _run(vault.module.get_secret(None, _NAME)) == "active-value-0123"
    rewrapped = [e["resource"] for e in vault.audit if e["operation"] == "rewrap"]
    assert sorted(rewrapped) == sorted([_NAME, _NAME + ":pending"])


def test_without_a_staged_row_the_rewrap_and_finish_are_as_before(vault, monkeypatch):
    _run(vault.module.set_secret(None, _NAME, "active-value-0123", secret_type=_TYPE))
    new_root = _new_root()

    assert _run(vault.rotation.rewrap_secret(None, _NAME, new_root)) is True

    assert _finish(vault, monkeypatch, new_root) is True
    assert [e["resource"] for e in vault.audit if e["operation"] == "rewrap"] == [_NAME]


def test_an_absent_active_entry_is_false_and_a_staged_row_alone_is_still_rewrapped(vault, monkeypatch):
    new_root = _new_root()
    assert _run(vault.rotation.rewrap_secret(None, _NAME, new_root)) is False
    _stage(vault)

    assert _run(vault.rotation.rewrap_secret(None, _NAME, new_root)) is False

    assert _finish(vault, monkeypatch, new_root) is True


def test_a_later_set_removes_the_stale_staged_value(vault):
    _run(vault.module.set_secret(None, _NAME, "active-value-0123", secret_type=_TYPE))
    _stage(vault)

    _run(vault.module.set_secret(None, _NAME, "newer-value-0123", secret_type=_TYPE))

    assert _NAME + ":pending" not in vault.rows
    assert _run(vault.module.promote_pending(None, _NAME)) is None  # nothing left to overwrite the later write
    assert _run(vault.module.get_secret(None, _NAME)) == "newer-value-0123"


def test_a_delete_removes_the_staged_value_so_a_promote_cannot_recreate_the_entry(vault):
    _run(vault.module.set_secret(None, _NAME, "active-value-0123", secret_type=_TYPE))
    _stage(vault)

    assert _run(vault.module.delete_secret(None, _NAME)) is True

    assert vault.names() == []
    assert _run(vault.module.promote_pending(None, _NAME)) is None
    assert _run(vault.module.get_secret(None, _NAME)) is None
    assert ("delete", _NAME + ":pending") in [(e["operation"], e["resource"]) for e in vault.audit]


def test_a_delete_of_an_absent_active_name_still_removes_a_staged_only_value(vault):
    _stage(vault)
    assert vault.names() == [_NAME + ":pending"]

    assert _run(vault.module.delete_secret(None, _NAME)) is True  # on the old code: False, the staged row survived

    assert vault.names() == []
    assert _run(vault.module.promote_pending(None, _NAME)) is None  # cannot recreate the deleted name
    assert _run(vault.module.get_secret(None, _NAME)) is None
    assert [(e["operation"], e["resource"]) for e in vault.audit if e["operation"] == "delete"] == [
        ("delete", _NAME + ":pending")
    ]


def test_a_delete_of_a_name_with_nothing_active_or_staged_is_false_and_audits_nothing(vault):
    assert _run(vault.module.delete_secret(None, _NAME)) is False
    assert vault.audit == []


def test_staging_still_leaves_the_active_value_and_a_restage_replaces_the_staged_one(vault):
    _run(vault.module.set_secret(None, _NAME, "active-value-0123", secret_type=_TYPE))
    _stage(vault, value="first-staged-0123")
    _stage(vault, value="second-staged-0123")

    assert _run(vault.module.get_secret(None, _NAME)) == "active-value-0123"
    assert _run(vault.module.delete_pending(None, _NAME)) is True
    assert vault.names() == [_NAME]


def test_promote_still_makes_the_staged_value_current_and_drops_its_source(vault):
    _run(vault.module.set_secret(None, _NAME, "active-value-0123", secret_type=_TYPE))
    _stage(vault)

    assert _run(vault.module.promote_pending(None, _NAME)) is not None

    assert _run(vault.module.get_secret(None, _NAME)) == "staged-value-0123"
    assert vault.names() == [_NAME]
