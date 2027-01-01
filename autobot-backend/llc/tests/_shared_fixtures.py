# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fixture bodies the LLC tests share (#22193): an in-memory database, and a controlled tool registry.

A test module keeps its own ``session_factory`` fixture, because only it knows which tables it needs.
"""

from __future__ import annotations

import contextlib
from typing import Any, AsyncIterator, Iterable

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# Fully qualified, as the tool services import it (#14373): the bare ``tool_sdk`` path is another singleton.
from autobot_shared.tool_sdk.registry import get_tool_registry
from llc.tests import _e2e_harness as harness
from user_management.models.base import Base


@contextlib.asynccontextmanager
async def table_session_factory(
    tables: Iterable[Any], *, rebind_enums: bool = False
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A session factory over an in-memory SQLite database holding *tables* only."""
    tables = list(tables)
    engine = create_async_engine(  # canonical: ignore py-adhoc-db-engine (test-local engine)
        "sqlite+aiosqlite:///:memory:"
    )
    try:
        for table in tables:
            harness._scrub_pg_server_defaults(table)
            if rebind_enums:
                harness._rebind_enums_by_value(table)
            harness._clientside_timestamps(table)
        async with engine.begin() as conn:
            await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=tables))
        yield async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local factory)
            engine, expire_on_commit=False, class_=AsyncSession
        )
    finally:
        await engine.dispose()


class ToolMeta:
    """The three registry fields the LLC tool services read."""

    def __init__(self, name: str, description: str = "", tags: tuple = ()) -> None:
        self.name = name
        self.description = description
        self.tags = list(tags)


def list_tools_as(monkeypatch: pytest.MonkeyPatch, metas: list[ToolMeta]) -> list[ToolMeta]:
    """Make the live tool registry report *metas*, read on every call so a test may change the list.

    Patches ``list_tools`` on the live singleton rather than swapping the accessor, so the service
    exercises the same object it uses in production.
    """
    monkeypatch.setattr(get_tool_registry(), "list_tools", lambda **_: list(metas))
    return metas
