# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM waits for its users database at startup, and only reports AutoBot's (#23429, #23431)."""

from __future__ import annotations

import ast
import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from autobot_shared.paths import project_root

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_orm_import import SLM_ROOT, import_modules_with_real_orm  # noqa: E402

_shared, users_db = import_modules_with_real_orm(
    import_names=(),
    path_loaded={
        "autobot_shared.user_management.database": project_root() / "autobot_shared/user_management/database.py",
        "user_management.database": SLM_ROOT / "user_management" / "database.py",
    },
)


class _Engine:
    """Records what ran on it."""

    def __init__(self):
        self.ran: list = []

    @asynccontextmanager
    async def begin(self):
        async def run_sync(call):
            self.ran.append(call)

        yield SimpleNamespace(run_sync=run_sync)


@pytest.fixture()
def engines(monkeypatch):
    """Both databases on a recording engine; ``verified`` lists what was checked, ``fault`` makes the check fail."""
    state = SimpleNamespace(slm=_Engine(), autobot=_Engine(), verified=[], fault=None)

    async def _verify(engine, **_options):
        state.verified.append(engine)
        if state.fault:
            raise state.fault

    monkeypatch.setattr(users_db, "get_slm_engine", lambda: state.slm)
    monkeypatch.setattr(users_db, "get_autobot_engine", lambda: state.autobot)
    monkeypatch.setattr(users_db, "verify_engine", _verify)
    return state


def test_the_tables_are_created_after_the_database_answered(engines):
    metadata = SimpleNamespace(create_all=object())
    asyncio.run(users_db.prepare_slm_users_database(metadata))
    assert engines.verified == [engines.slm] and engines.slm.ran == [metadata.create_all]


def test_an_unusable_slm_users_database_stops_the_startup(engines):
    engines.fault = RuntimeError("unreachable")
    with pytest.raises(RuntimeError, match="unreachable"):
        asyncio.run(users_db.prepare_slm_users_database(SimpleNamespace(create_all=object())))
    assert engines.slm.ran == []


def test_an_unusable_autobot_users_database_does_not(engines):
    """The SLM manages a fleet before AutoBot is installed on it."""
    engines.fault = RuntimeError("unreachable")
    asyncio.run(users_db.verify_autobot_users_database())
    assert engines.verified == [engines.autobot]


def test_the_application_waits_for_its_own_database_and_checks_autobots_in_the_background():
    """The two functions above do nothing unless ``main.py`` calls them, each in its own way."""
    tree = ast.parse((SLM_ROOT / "main.py").read_text(encoding="utf-8"))
    init = next(n for n in ast.walk(tree) if getattr(n, "name", None) == "_init_user_management_tables")
    awaited = [ast.unparse(n.value.func) for n in ast.walk(init) if isinstance(n, ast.Await)]
    launched = [
        ast.unparse(n.args[0])
        for n in ast.walk(init)
        if isinstance(n, ast.Call) and ast.unparse(n.func) == "fire_and_forget"
    ]
    assert awaited == ["prepare_slm_users_database"]
    assert launched == ["verify_autobot_users_database()"]


def test_both_databases_are_checked_and_told_apart(monkeypatch):
    async def _health(get_engine, _name):
        return {
            "status": "healthy" if get_engine is users_db.get_slm_engine else "unhealthy",
            "error": None,
            "pool": {},
        }

    monkeypatch.setattr(users_db, "users_database_health", _health)
    found = asyncio.run(users_db.users_databases_health())
    assert {name: health["status"] for name, health in found.items()} == {
        "slm_users": "healthy",
        "autobot_users": "unhealthy",
    }


def test_both_session_makers_use_the_shared_options(monkeypatch):
    """#23430: the SLM flushed on every query while the backend did not."""
    seen = {}
    monkeypatch.setattr(users_db._slm, "session_maker", lambda _build, **options: seen.setdefault("slm", options))
    monkeypatch.setattr(
        users_db._autobot, "session_maker", lambda _build, **options: seen.setdefault("autobot", options)
    )
    users_db.get_slm_session_maker()
    users_db.get_autobot_session_maker()
    assert seen == {"slm": {}, "autobot": {}}
