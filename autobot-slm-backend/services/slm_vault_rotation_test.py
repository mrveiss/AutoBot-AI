# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Vault writes wait out a root-key rotation (#23198) and a new value stays pending until promoted (#23201).

Real ``services/slm_vault.py`` and envelope over in-memory rows (``tests/test_slm_vault_double.py``).
"""

import asyncio
import base64
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_slm_vault_double import ROOT_KEY_ENV, install  # noqa: E402

_TYPE = "system-secret"
KEY, FIRST, SECOND = "hf_token", "first-value-0123", "second-value-4567"  # pragma: allowlist secret


@pytest.fixture()
def vault(monkeypatch):
    return install(monkeypatch)


def _run(coro):
    return asyncio.run(coro)


def _new_root() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


def _rotating(vault):
    """A vault holding KEY whose rewrap pass has run; returns the new root key (not yet loaded)."""
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"))
    new_root = _new_root()
    assert _run(vault.module.rewrap_secret(None, KEY, new_root, actor="admin-2")) is True
    return new_root


def test_a_write_during_a_rotation_is_refused_and_leaves_the_entry_as_it_was(vault):
    _rotating(vault)
    sealed = dict(vault.rows[KEY].sealed_value)
    with pytest.raises(vault.module.SlmVaultRotationInProgress):
        _run(vault.module.set_secret(None, KEY, SECOND, secret_type=_TYPE, actor="admin-1"))
    with pytest.raises(vault.module.SlmVaultRotationInProgress):
        _run(vault.module.set_secret(None, "fresh", SECOND, secret_type=_TYPE, actor="admin-1"))
    with pytest.raises(vault.module.SlmVaultRotationInProgress):
        _run(vault.module.delete_secret(None, KEY, actor="admin-1"))
    assert vault.rows[KEY].sealed_value == sealed and "fresh" not in vault.rows


def test_the_refusal_maps_to_503_with_a_detail_that_names_the_rotation(vault):
    _rotating(vault)
    try:
        _run(vault.module.set_secret(None, KEY, SECOND, secret_type=_TYPE, actor="admin-1"))
    except vault.module.SlmVaultError as exc:
        refused = vault.module.refusal_http(exc)
    assert refused.status_code == 503 and "rotation is in progress" in refused.detail


def test_a_write_after_the_cutover_succeeds_and_the_entry_opens_under_the_new_key(vault, monkeypatch):
    new_root = _rotating(vault)
    monkeypatch.setenv(ROOT_KEY_ENV, new_root)  # the cutover: the process now runs with the new root key
    _run(vault.module.set_secret(None, KEY, SECOND, secret_type=_TYPE, actor="admin-1"))
    assert _run(vault.module.get_secret(None, KEY)) == SECOND
    assert vault.module.ROTATION_MARKER not in vault.rows  # the cutover removed the marker (#23198)


def test_an_abandoned_rotation_is_lifted_by_abort_and_audited(vault):
    _rotating(vault)
    assert _run(vault.module.abort_rotation(None, actor="admin-3")) is True
    assert _run(vault.module.abort_rotation(None, actor="admin-3")) is False
    _run(vault.module.set_secret(None, KEY, SECOND, secret_type=_TYPE, actor="admin-1"))
    assert vault.audit[-2]["operation"] == "rotation-abort"
    assert _run(vault.module.get_secret(None, KEY)) == SECOND


def test_the_marker_name_is_reserved_for_every_entry_api_and_maps_to_422(vault):
    marker = vault.module.ROTATION_MARKER
    calls = (
        lambda: vault.module.set_secret(None, marker, SECOND, secret_type=_TYPE),
        lambda: vault.module.delete_secret(None, marker),
        lambda: vault.module.get_entry(None, marker),
        lambda: vault.module.update_metadata(None, marker, category="x", description=None),
    )
    for call in calls:
        with pytest.raises(vault.module.SlmVaultReservedName) as refused:
            _run(call())
    http = vault.module.refusal_http(refused.value)
    assert http.status_code == 422 and http.detail == vault.module.RESERVED_NAME_DETAIL


def test_a_pending_value_leaves_the_active_one_served_until_promoted(vault):
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"))
    assert _run(vault.module.set_pending(None, KEY, SECOND, secret_type=_TYPE, actor="admin-1")) == "pending"
    assert _run(vault.module.get_secret(None, KEY)) == FIRST
    _run(vault.module.promote_pending(None, KEY, actor="admin-1"))
    assert _run(vault.module.get_secret(None, KEY)) == SECOND
    assert vault.names() == [KEY]
    assert vault.audit[-1]["operation"] == "promote"
    assert FIRST not in repr(vault.audit) and SECOND not in repr(vault.audit)


def test_promoting_with_nothing_pending_is_a_no_op_so_a_retry_is_safe(vault):
    _run(vault.module.set_secret(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"))
    assert _run(vault.module.promote_pending(None, KEY, actor="admin-1")) is None
    assert _run(vault.module.get_secret(None, KEY)) == FIRST


def test_a_first_value_promotes_into_a_new_entry(vault):
    _run(vault.module.set_pending(None, KEY, FIRST, secret_type=_TYPE, actor="admin-1"))
    assert _run(vault.module.get_secret(None, KEY)) is None
    assert _run(vault.module.promote_pending(None, KEY, actor="admin-1")) is not None
    assert _run(vault.module.get_secret(None, KEY)) == FIRST


def test_a_promotion_during_a_rotation_is_refused(vault):
    _rotating(vault)
    with pytest.raises(vault.module.SlmVaultRotationInProgress):
        _run(vault.module.promote_pending(None, KEY, actor="admin-1"))
