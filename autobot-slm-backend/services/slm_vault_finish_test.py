# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``finish_rotation`` refuses while the rotation is not really complete (#23198).

Real ``services/slm_vault.py`` and ``services/slm_vault_rotation.py`` over in-memory rows
(``tests/test_slm_vault_double.py``).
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


@pytest.fixture()
def vault(monkeypatch):
    return install(monkeypatch)


def _run(coro):
    return asyncio.run(coro)


def _two_entries_one_rewrapped(vault):
    """Entries ``a`` and ``b``; only ``a`` is rewrapped to the returned new root key (not yet loaded)."""
    for name in ("a", "b"):
        _run(vault.module.set_secret(None, name, f"value-{name}-0123", secret_type=_TYPE, actor="admin-1"))
    new_root = base64.urlsafe_b64encode(os.urandom(32)).decode()
    _run(vault.rotation.rewrap_secret(None, "a", new_root, actor="admin-2"))
    return new_root


def test_finish_is_refused_while_this_process_still_runs_the_old_key(vault):
    new_root = _two_entries_one_rewrapped(vault)
    _run(vault.rotation.rewrap_secret(None, "b", new_root, actor="admin-2"))  # every entry moved, key not loaded
    with pytest.raises(vault.module.SlmVaultRotationKeyNotLoaded) as refused:
        _run(vault.rotation.finish_rotation(None, new_root, actor="admin-3"))
    assert vault.module.refusal_http(refused.value).status_code == 409
    assert new_root not in str(refused.value) and vault.module.ROTATION_MARKER in vault.rows


def test_finish_is_refused_and_lists_entries_still_sealed_under_another_key(vault, monkeypatch):
    new_root = _two_entries_one_rewrapped(vault)
    monkeypatch.setenv(ROOT_KEY_ENV, new_root)  # this process has cut over, but ``b`` was never rewrapped
    with pytest.raises(vault.module.SlmVaultRotationNotFinishable) as refused:
        _run(vault.rotation.finish_rotation(None, new_root, actor="admin-3"))
    assert refused.value.names == ["b"] and "b" in str(refused.value) and new_root not in str(refused.value)
    assert vault.module.ROTATION_MARKER in vault.rows


def test_finish_succeeds_once_the_key_is_loaded_and_every_entry_moved(vault, monkeypatch):
    new_root = _two_entries_one_rewrapped(vault)
    _run(vault.rotation.rewrap_secret(None, "b", new_root, actor="admin-2"))
    monkeypatch.setenv(ROOT_KEY_ENV, new_root)
    assert _run(vault.rotation.finish_rotation(None, new_root, actor="admin-3")) is True
    assert vault.module.ROTATION_MARKER not in vault.rows
