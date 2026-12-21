# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The SLM engine bounds the asyncpg driver with the one registered setting, not a literal (#23391)."""

import importlib.util
from pathlib import Path

import pytest

_DATABASE_PATH = Path(__file__).resolve().parents[1] / "services" / "database.py"


def _load_real_database_service():
    """The real services/database.py by path: the suite's root conftest binds ``services.database`` to a MagicMock."""
    spec = importlib.util.spec_from_file_location("_slm_database_under_test", _DATABASE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Stop(Exception):
    """Raised by the fake engine factory once the connect arguments are captured."""


@pytest.mark.asyncio
async def test_slm_engine_uses_the_registered_driver_timeout(monkeypatch):
    slm_database = _load_real_database_service()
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
