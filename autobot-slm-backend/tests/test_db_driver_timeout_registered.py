# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The SLM engine bounds the asyncpg driver with the one registered setting, not a literal (#23391)."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from autobot_shared.env_registry import REGISTRY

sys.path.insert(0, str(Path(__file__).resolve().parent / "api"))
from _real_orm_import import SLM_ROOT, import_modules_with_real_orm  # noqa: E402

_LOAD_BY_PATH = (
    "models.auth_revocation",
    "models.backend_copy_tombstone",
    "models.pending_backend_copy_delete",
    "models.slm_vault_secret",
    "services.database",
)

_ENV_TIMEOUT = 3.25


@pytest.fixture(scope="module")
def real_database():
    """The real services/database.py against the real ORM, imported with the registered env var set.

    The root conftest binds ``services``, ``models`` and ``sqlalchemy`` to stubs, so each is loaded by file and
    the helper restores ``sys.modules``. Loaded once: a second load would declare the same tables twice (#17455).
    The env var is set around the import, so the module-level constant is read from it.
    """
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("AUTOBOT_DB_DRIVER_TIMEOUT_SECONDS", str(_ENV_TIMEOUT))
        *_, module = import_modules_with_real_orm(
            import_names=(),
            path_loaded={name: SLM_ROOT.joinpath(*name.split(".")).with_suffix(".py") for name in _LOAD_BY_PATH},
        )
    return module


class _Stop(Exception):
    """Raised by the fake engine factory once the connect arguments are captured."""


@pytest.mark.asyncio
async def test_slm_engine_uses_the_registered_driver_timeout(monkeypatch, real_database):
    slm_database = real_database
    seen = {}

    def _fake_create(url, **kwargs):
        seen.update(kwargs)
        raise _Stop

    monkeypatch.setattr(slm_database, "require_chain_key", lambda: None)
    monkeypatch.setattr(slm_database, "create_async_engine", _fake_create)
    monkeypatch.setattr(slm_database, "_DRIVER_TIMEOUT_SECONDS", 7.5)
    service = slm_database.DatabaseService()
    with pytest.raises(_Stop):
        await service.initialize()
    assert seen["connect_args"] == {"timeout": 7.5, "command_timeout": 7.5}


@pytest.mark.asyncio
async def test_driver_timeout_is_read_from_its_registered_env_var(monkeypatch, real_database):
    assert REGISTRY["AUTOBOT_DB_DRIVER_TIMEOUT_SECONDS"].default != _ENV_TIMEOUT
    slm_database = real_database
    assert slm_database._DRIVER_TIMEOUT_SECONDS == _ENV_TIMEOUT
    seen = {}

    def _fake_create(url, **kwargs):
        seen.update(kwargs)
        raise _Stop

    monkeypatch.setattr(slm_database, "require_chain_key", lambda: None)
    monkeypatch.setattr(slm_database, "create_async_engine", _fake_create)
    with pytest.raises(_Stop):
        await slm_database.DatabaseService().initialize()
    assert seen["connect_args"] == {"timeout": _ENV_TIMEOUT, "command_timeout": _ENV_TIMEOUT}


@pytest.mark.asyncio
async def test_the_slm_database_is_waited_for_before_its_tables_are_created(monkeypatch, real_database):
    """#23429: it is the first database the SLM reaches, so the retry has to start here."""
    engine, verified = MagicMock(), []

    async def _verify(asked):
        verified.append(asked)
        raise _Stop

    monkeypatch.setattr(real_database, "require_chain_key", lambda: None)
    monkeypatch.setattr(real_database, "create_async_engine", lambda *_a, **_k: engine)
    monkeypatch.setattr(real_database, "async_sessionmaker", MagicMock())
    monkeypatch.setattr(real_database, "verify_engine", _verify)
    monkeypatch.setitem(sys.modules, "services.password_epoch_store", SimpleNamespace(install=lambda: None))
    with pytest.raises(_Stop):
        await real_database.DatabaseService().initialize()
    assert verified == [engine]
    engine.begin.assert_not_called()
