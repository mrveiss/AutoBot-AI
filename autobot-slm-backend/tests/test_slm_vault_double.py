# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM vault with its rows in memory and its REAL envelope (#22630).

``services/slm_vault.py`` seals every value with ``autobot_shared.secrets_envelope`` and reaches its rows
only through ``_find`` / ``_list`` / ``_add`` / ``_remove`` / ``_scoped``. ``install`` loads the real
module, replaces just those five and the audit writer (and records the rotation lock), and returns a
:class:`Double`: what a test reads back is what the vault would store (sealed JSON, by key name) and what it
audited. Nothing here fakes the crypto, so a test that sets a key, rotates it and reads it back proves
the envelope round trip.

Shared by the per-surface tests (system secrets route, LLM keys, SSO secrets); ``tests/conftest.py`` puts
``tests/`` on ``sys.path`` (the importlib import mode adds none), so a test file imports this by name.
"""

from __future__ import annotations

import base64
import copy
import importlib.util
import os
import sys
import types
from contextlib import ExitStack, asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from autobot_shared.testkit.module_loader import load_module_from_path
from testkit.fake_async_session import FakeAsyncSession

_BACKEND = Path(__file__).resolve().parents[1]
_REPO = _BACKEND.parent
# Packages the real vault and its consumers import from, as a stand-in test file may have left them in
# sys.modules without a search path: name -> the directory the real package lives in.
_PACKAGE_DIRS = {
    "autobot_shared": _REPO / "autobot_shared",
    "user_management": _BACKEND / "user_management",
    "user_management.services": _BACKEND / "user_management" / "services",
}
# What a stubbed ``vault_client`` still needs for the vault's consumers to import from it.
_CLIENT_NAMES = ("delete_backend_copy", "vault_rewrap_kek", "vault_read", "vault_list", "VaultSecretNotFound")
# Modules that hold the vault as a module attribute (``from services import slm_vault``), by import name.
_CONSUMERS = (
    "services.system_secrets_vault",
    "services.ansible_secrets",
    "user_management.services.sso_secrets",
    "user_management.services.llm_secrets",
    "user_management.services.sso_rotation",
)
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
        self.attempt_sessions: list = []  # per intent entry, the session whose end writes its finished entry
        self.locks: list[tuple[str, bool]] = []  # (what, exclusive): the rotation advisory locks taken
        self.name_locks: list[str] = []  # the names whose stage/save/promote advisory lock was taken
        self.rotation = None  # the loaded ``services.slm_vault_rotation`` (set by ``install``)

    def names(self) -> list[str]:
        return sorted(self.rows)


def _make_packages_importable(monkeypatch) -> None:
    """Self-contained about sys.path and stubs: a stand-in package left without a search path is given its real one."""
    for entry in (str(_REPO), str(_BACKEND)):
        monkeypatch.syspath_prepend(entry)
    for name, directory in _PACKAGE_DIRS.items():
        package = sys.modules.get(name)
        if package is not None and not getattr(package, "__path__", None):
            monkeypatch.setattr(package, "__path__", [str(directory)], raising=False)


def _complete_client_stub(vault_client) -> None:
    """A stubbed ``vault_client`` gets the names the vault's consumers import, so each import resolves."""
    for name in _CLIENT_NAMES:
        if not hasattr(vault_client, name):
            setattr(vault_client, name, type(name, (Exception,), {}) if name[0].isupper() else AsyncMock())


def _stub_dependencies(monkeypatch, double_holder: list) -> None:
    models = types.ModuleType("models.slm_vault_secret")
    models.SlmVaultSecret = Row
    monkeypatch.setitem(sys.modules, "models.slm_vault_secret", models)

    audit = types.ModuleType("services.rollback_audit")
    audit.SUCCESS, audit.PHASE_FINISHED = "success", "finished"
    audit.AuditRowUnavailable = AuditFailure

    async def record_audit_step(**kwargs):
        if double_holder[0].audit_fails:
            raise AuditFailure("audit store down")
        double_holder[0].audit.append(kwargs)

    async def record_attempt(db, *, phase, **step):
        # The finished entry needs a real session: tests/services/test_slm_vault_finished_row_22656.py runs it.
        await record_audit_step(**step, outcome="attempted", phase=phase)
        double_holder[0].attempt_sessions.append(db)

    audit.record_audit_step, audit.record_attempt = record_audit_step, record_attempt
    monkeypatch.setitem(sys.modules, "services.rollback_audit", audit)
    vault_client = sys.modules.get("user_management.services.vault_client")
    if vault_client is None or not hasattr(vault_client, "VaultClientError"):
        stub = vault_client or types.ModuleType("user_management.services.vault_client")
        stub.VaultClientError = type("VaultClientError", (Exception,), {})
        monkeypatch.setitem(sys.modules, "user_management.services.vault_client", stub)
        vault_client = stub
    _complete_held_client(vault_client)


def _complete_held_client(vault_client) -> None:
    """Give a stubbed ``vault_client`` the names its consumers import and the one real copy-id parser."""
    if not hasattr(vault_client, "__file__"):
        _complete_client_stub(vault_client)
    if not hasattr(vault_client, "copy_id_or_none"):  # a stubbed client keeps the one real parser
        vault_client.copy_id_or_none = _real_copy_id_or_none()


def _real_copy_id_or_none():
    spec = importlib.util.spec_from_file_location("_vault_copy_id", _BACKEND / "vault_copy_id.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return lambda raw, *, label: module.parse_copy_id(raw, label=label)


def _load_rotation(monkeypatch, double: Double) -> None:
    """Load ``services.slm_vault_rotation`` (it imports the loaded vault) and record its advisory lock, which is SQL."""
    spec = importlib.util.spec_from_file_location(
        "services.slm_vault_rotation", _BACKEND / "services" / "slm_vault_rotation.py"
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "services.slm_vault_rotation", module)
    spec.loader.exec_module(module)

    async def lock_rotation(_db, *, exclusive):
        double.locks.append(("rotation", exclusive))

    async def serialise_name(_db, name):
        double.name_locks.append(name.removesuffix(":pending"))

    monkeypatch.setattr(module, "_lock_rotation", lock_rotation)
    monkeypatch.setattr(module, "serialise_name", serialise_name)
    double.rotation = module


def _load_pending(monkeypatch) -> object:
    """Load ``services.slm_vault_pending`` (the staged-value half of the vault; it imports the loaded vault)."""
    spec = importlib.util.spec_from_file_location(
        "services.slm_vault_pending", _BACKEND / "services" / "slm_vault_pending.py"
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "services.slm_vault_pending", module)
    spec.loader.exec_module(module)
    return module


def _patch_rows(monkeypatch, double: Double) -> None:
    module = double.module

    async def find(_db, name, *, lock=False):  # same signature as the real _find; the double has no rows to lock
        return double.rows.get(name)

    async def list_(_db):
        # like the real _list: the rotation marker is a row with no secret, never listed
        return [double.rows[n] for n in sorted(double.rows) if n != double.module.ROTATION_MARKER]

    def add(_db, row):
        row.id = len(double.rows) + 1
        double.rows[row.name] = row

    async def remove(_db, row):
        del double.rows[row.name]

    @asynccontextmanager
    async def scoped(db):
        # Like the real _scoped: only a session the vault owns (db is None) rolls back when a failure leaves the
        # scope. A caller's session is the caller's to roll back, so a route that swallows a vault error and
        # commits keeps the half-written rows (and its test can see that).
        before = {name: copy.copy(row) for name, row in double.rows.items()}
        try:
            yield db or FakeAsyncSession()
        except BaseException:
            if db is None:
                double.rows.clear()
                double.rows.update(before)
            raise

    seams = (("_find", find), ("_list", list_), ("_add", add), ("_remove", remove), ("_scoped", scoped))
    for name, fn in seams:
        monkeypatch.setattr(module, name, fn)


@contextmanager
def import_seams():
    """Let a consumer be loaded by path: its module-level ``from <package> import <name>`` imports resolve.

    The consumers hold the vault as ``from services import slm_vault`` and the legacy client as
    ``from user_management.services import vault_client``. Under the conftest stubs neither package yields the real
    module, so for the load ``services.slm_vault`` is a placeholder (unless a double is installed: ``install`` binds
    it into the loaded consumer per test), ``vault_client`` is what ``sys.modules`` holds for it, and the stubbed
    package gets its real search path so the leaf ``sso_secret_names`` imports. Only attributes are patched.
    """
    services = sys.modules.get("services")
    package = sys.modules.get("user_management.services")
    client = sys.modules.get("user_management.services.vault_client")
    with ExitStack() as stack:
        if services is not None and getattr(services, "slm_vault", None) is None:  # an installed double stays
            stack.enter_context(patch.object(services, "slm_vault", SimpleNamespace(), create=True))
        if package is not None:
            path = [str(_PACKAGE_DIRS["user_management.services"])]
            stack.enter_context(patch.object(package, "__path__", path, create=True))
            if client is not None:
                stack.enter_context(patch.object(package, "vault_client", client, create=True))
        yield


def _bind_consumers(monkeypatch, module, extra) -> None:
    """Point the ``slm_vault`` attribute of every already-loaded consumer (and each of *extra*) at *module*."""
    for consumer in (*(sys.modules.get(name) for name in _CONSUMERS), *extra):
        if consumer is not None and hasattr(consumer, "slm_vault"):
            monkeypatch.setattr(consumer, "slm_vault", module)


def install(monkeypatch, *consumers) -> Double:
    """Load the real ``services.slm_vault`` over in-memory rows, bind it where consumers import it; return it.

    A consumer imports it as ``from services import slm_vault``, so each already-loaded one (the modules in
    ``_CONSUMERS`` plus any passed as *consumers*) gets its ``slm_vault`` attribute patched; one loaded after
    this call finds the double through the ``services`` package.
    """
    monkeypatch.setenv(ROOT_KEY_ENV, base64.urlsafe_b64encode(os.urandom(32)).decode())
    holder: list = [None]
    _make_packages_importable(monkeypatch)
    _stub_dependencies(monkeypatch, holder)
    module = load_module_from_path("services.slm_vault", _BACKEND / "services" / "slm_vault.py", register=False)
    double = holder[0] = Double(module)
    _patch_rows(monkeypatch, double)
    monkeypatch.setitem(sys.modules, "services.slm_vault", module)
    package = sys.modules.get("services") or types.ModuleType("services")
    monkeypatch.setitem(sys.modules, "services", package)
    monkeypatch.setattr(package, "slm_vault", module, raising=False)
    _load_rotation(monkeypatch, double)
    monkeypatch.setattr(package, "slm_vault_rotation", double.rotation, raising=False)
    monkeypatch.setattr(package, "slm_vault_pending", _load_pending(monkeypatch), raising=False)
    _bind_consumers(monkeypatch, module, consumers)
    # A consumer loaded earlier holds the client that was live then, not necessarily the one in sys.modules now.
    for consumer in (*(sys.modules.get(name) for name in _CONSUMERS), *consumers):
        held = getattr(consumer, "vault_client", None)
        if held is not None:
            _complete_held_client(held)
    return double


def load_sso_secrets():
    """The real ``sso_secrets`` module, loaded by path (vault imports bound to the installed double)."""
    path = _PACKAGE_DIRS["user_management.services"] / "sso_secrets.py"
    with import_seams():  # the installed vault stays; the package-attribute imports resolve
        return load_module_from_path("_sso_secrets_under_test", path, register=False)


async def mark_rotation_unmoved(vault, new_root: str) -> None:
    """Put a rotation marker that records no move (the key it names, no ``moved`` flag) into the vault's rows.

    The one shape both ``slm_vault_rotation_test`` and ``test_apply_secrets`` need for "a rotation is marked, nothing
    has moved yet": abort lifts it, finish ends it. ``_mark_rotation(..., moving=True)`` would also set ``moved``.
    """
    target = vault.rotation._kek_fingerprint(vault.rotation._new_kek(new_root))
    marker = vault.module.SlmVaultSecret(
        secret_id="marker-id",
        name=vault.module.ROTATION_MARKER,
        secret_type=vault.module.MARKER_TYPE,
        sealed_value={vault.rotation.TARGET_KEY: target},
        wrapped_dek={},
    )
    async with vault.module._scoped(None) as session:
        vault.module._add(session, marker)
