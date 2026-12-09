# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM vault with its rows in memory and its REAL envelope (#22630).

``services/slm_vault.py`` seals every value with ``autobot_shared.secrets_envelope`` and reaches its rows
only through ``_find`` / ``_list`` / ``_add`` / ``_remove`` / ``_scoped``. ``install`` loads the real
module, replaces just those five and the audit writer, and returns a :class:`Double`: what a test reads
back is what the vault would store (sealed JSON, by key name) and what it audited. Nothing here fakes the
crypto, so a test that sets a key, rotates it and reads it back proves the envelope round trip.

Shared by the per-surface tests (system secrets route, LLM keys, SSO secrets); ``tests/`` is added to
``sys.path`` by each importing test file.
"""

from __future__ import annotations

import base64
import copy
import importlib.util
import os
import sys
import types
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from testkit.fake_async_session import FakeAsyncSession

_BACKEND = Path(__file__).resolve().parents[1]
ROOT_KEY_ENV = "AUTOBOT_SECRETS_ROOT_KEY"  # pragma: allowlist secret -- the env var's name


class Row(SimpleNamespace):
    """A stand-in ``SlmVaultSecret``: the same attributes, held in a dict."""

    def __init__(self, **kwargs):
        now = datetime.now(timezone.utc)
        defaults = {"id": None, "category": None, "description": None, "created_at": now, "updated_at": now}
        super().__init__(**{**defaults, **kwargs})


class AuditFailure(Exception):
    """What the fake audit writer raises when told to fail."""


class Double:
    """The in-memory rows and the audit entries the real vault module produced."""

    def __init__(self, module) -> None:
        self.module = module
        self.rows: dict[str, Row] = {}
        self.audit: list[dict] = []
        self.audit_fails = False

    def names(self) -> list[str]:
        return sorted(self.rows)


def _stub_dependencies(monkeypatch, double_holder: list) -> None:
    models = types.ModuleType("models.slm_vault_secret")
    models.SlmVaultSecret = Row
    monkeypatch.setitem(sys.modules, "models.slm_vault_secret", models)

    audit = types.ModuleType("services.rollback_audit")
    audit.SUCCESS = "success"
    audit.AuditRowUnavailable = AuditFailure

    async def record_audit_step(**kwargs):
        if double_holder[0].audit_fails:
            raise AuditFailure("audit store down")
        double_holder[0].audit.append(kwargs)

    audit.record_audit_step = record_audit_step
    monkeypatch.setitem(sys.modules, "services.rollback_audit", audit)
    vault_client = sys.modules.get("user_management.services.vault_client")
    if vault_client is None or not hasattr(vault_client, "VaultClientError"):
        stub = vault_client or types.ModuleType("user_management.services.vault_client")
        stub.VaultClientError = type("VaultClientError", (Exception,), {})
        monkeypatch.setitem(sys.modules, "user_management.services.vault_client", stub)
        vault_client = stub
    if not hasattr(vault_client, "copy_id_or_none"):  # a stubbed client keeps the one real parser
        vault_client.copy_id_or_none = _real_copy_id_or_none()


def _real_copy_id_or_none():
    spec = importlib.util.spec_from_file_location("_vault_copy_id", _BACKEND / "vault_copy_id.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return lambda raw, *, label: module.parse_copy_id(raw, label=label)


def _load_module():
    spec = importlib.util.spec_from_file_location("services.slm_vault", _BACKEND / "services" / "slm_vault.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _patch_rows(monkeypatch, double: Double) -> None:
    module = double.module

    async def find(_db, name):
        return double.rows.get(name)

    async def list_(_db):
        return [double.rows[n] for n in sorted(double.rows)]

    def add(_db, row):
        row.id = len(double.rows) + 1
        double.rows[row.name] = row

    async def remove(_db, row):
        del double.rows[row.name]

    @asynccontextmanager
    async def scoped(db):
        # A failure leaving the scope is the caller's session rolling back, which the real vault relies on
        # (a refused audit leaves the flushed row to be rolled back): the rows return to what they were.
        before = {name: copy.copy(row) for name, row in double.rows.items()}
        try:
            yield db or FakeAsyncSession()
        except BaseException:
            double.rows.clear()
            double.rows.update(before)
            raise

    for name, fn in (("_find", find), ("_list", list_), ("_add", add), ("_remove", remove), ("_scoped", scoped)):
        monkeypatch.setattr(module, name, fn)


def install(monkeypatch) -> Double:
    """Load the real ``services.slm_vault`` over in-memory rows, bind it where consumers import it; return it."""
    monkeypatch.setenv(ROOT_KEY_ENV, base64.urlsafe_b64encode(os.urandom(32)).decode())
    holder: list = [None]
    _stub_dependencies(monkeypatch, holder)
    module = _load_module()
    double = holder[0] = Double(module)
    _patch_rows(monkeypatch, double)
    monkeypatch.setitem(sys.modules, "services.slm_vault", module)
    package = sys.modules.get("services") or types.ModuleType("services")
    monkeypatch.setitem(sys.modules, "services", package)
    monkeypatch.setattr(package, "slm_vault", module, raising=False)
    return double
