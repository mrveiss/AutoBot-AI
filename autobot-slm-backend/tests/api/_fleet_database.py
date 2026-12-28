# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A small fleet in a database file, for tests of runs that change a node's roles (#24076).

The services are loaded against the real ORM; ``fleet`` is the database, and what a person does on the node page.
"""

from __future__ import annotations

import sys
import tempfile
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _real_orm_import import (  # noqa: E402
    REAL_MODULES,
    SLM_ROOT,
    import_modules_with_real_orm,
    real_modules_swapped,
)

_SERVICES = ("node_run", "deployment", "blue_green", "reconciler")


def _load() -> tuple:
    """The four modules against the real ORM. Two of them make a path of ``settings.ansible_dir`` at import."""
    settings = sys.modules["config"].settings
    before = settings.ansible_dir
    settings.ansible_dir = str(Path(tempfile.gettempdir()) / "autobot-slm-test-ansible")
    try:
        files = {f"services.{name}": SLM_ROOT / "services" / f"{name}.py" for name in _SERVICES}
        return import_modules_with_real_orm((), files)
    finally:
        settings.ansible_dir = before


node_run, deployment, blue_green, reconciler = _load()
db_models = REAL_MODULES["models.database"]
with real_modules_swapped():
    from sqlalchemy import select
    from sqlalchemy.dialects import postgresql  # noqa: F401 -- for the tests that read a statement
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


class Fleet:
    """The database, with the two things a person does on the node page."""

    def __init__(self, maker) -> None:
        self.session = maker

    async def store(self, *rows) -> None:
        async with self.session() as db:
            db.add_all(rows)
            await db.commit()

    async def roles(self, node_id: str) -> list[str]:
        async with self.session() as db:
            return sorted((await read_node(db, node_id)).roles)

    async def set_roles(self, node_id: str, *roles: str) -> None:
        async with self.session() as db:
            (await read_node(db, node_id)).roles = list(roles)
            await db.commit()


async def read_node(db, node_id: str):
    return (await db.execute(select(db_models.Node).where(db_models.Node.node_id == node_id))).scalar_one()


def node_row(node_id: str, *roles: str):
    return db_models.Node(node_id=node_id, hostname=node_id, ip_address=f"{node_id}.example.test", roles=list(roles))


@pytest.fixture(name="fleet")
async def fleet_fixture(tmp_path, monkeypatch):
    with real_modules_swapped():
        url = f"sqlite+aiosqlite:///{tmp_path / 'slm.db'}"
        engine = create_async_engine(url)  # canonical: ignore py-adhoc-db-engine (test-local engine)
        async with engine.begin() as conn:
            await conn.run_sync(db_models.Base.metadata.create_all)
        maker = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local factory)
            engine, expire_on_commit=False
        )
        database = types.ModuleType("services.database")
        database.db_service = types.SimpleNamespace(session=maker)
        monkeypatch.setitem(sys.modules, "services.database", database)
        yield Fleet(maker)
        await engine.dispose()


def deployment_row(deployment_id: str, *roles: str, status: str = "pending"):
    return db_models.Deployment(deployment_id=deployment_id, node_id="one", roles=list(roles), status=status)


def blue_green_row(**changed):
    row = {"bg_deployment_id": "bg", "blue_node_id": "blue", "green_node_id": "green"}
    row |= {"blue_roles": ["frontend"], "green_original_roles": ["redis"], "borrowed_roles": ["frontend"]}
    return db_models.BlueGreenDeployment(**(row | changed))
