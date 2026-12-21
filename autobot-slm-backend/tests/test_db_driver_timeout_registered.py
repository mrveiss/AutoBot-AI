# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The SLM engine bounds the asyncpg driver with the one registered setting, not a literal (#23391)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "api"))
from _real_orm_import import SLM_ROOT, import_modules_with_real_orm  # noqa: E402

_LOAD_BY_PATH = (
    "models.auth_revocation",
    "models.backend_copy_tombstone",
    "models.pending_backend_copy_delete",
    "models.slm_vault_secret",
    "services.database",
)

# The root conftest binds ``services`` and ``sqlalchemy`` to stubs; the shared helper loads the real
# services/database.py against the real ORM and puts ``sys.modules`` back exactly as it found it.
*_, slm_database = import_modules_with_real_orm(
    import_names=(),
    path_loaded={
        name: SLM_ROOT.joinpath(*name.split(".")).with_suffix(".py")
        for name in _LOAD_BY_PATH  # ``models`` is a stub, not a package: its submodules load by file
    },
)


class _Stop(Exception):
    """Raised by the fake engine factory once the connect arguments are captured."""


@pytest.mark.asyncio
async def test_slm_engine_uses_the_registered_driver_timeout(monkeypatch):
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
