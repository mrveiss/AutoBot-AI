# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Skills DB engine — the shared local SQLite store, located via SSOT config.

Not "the same as the main backend": the backend's own engine is PostgreSQL,
built from ``config.postgres_url`` in ``user_management/database.py``. This is
the separate ``autobot_data.db`` SQLite store, whose path is ``config.data_db``
-- the same key ``nl_database_service`` and ``conversation_file_manager`` read.
"""

import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from autobot_shared.runtime_data_paths import runtime_data_dir
from autobot_shared.ssot_config import config


class _SkillsEngineManager:
    """Owns the async SQLite engine lifecycle under a single internal lock.

    Supports lazy construction (get) and disposal with reset (close),
    which prevents use of the stateless lazy_singleton primitive.
    """

    def __init__(self) -> None:
        self._lock: threading.Lock = threading.Lock()
        self._engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[AsyncSession] | None = None

    def get(self) -> AsyncEngine:
        """Return the singleton engine, constructing it on first call."""
        if self._engine is None:
            with self._lock:
                if self._engine is None:
                    # The location of autobot_data.db is SSOT config, not a
                    # path reassembled here. `nl_database_service.py:68` and
                    # `conversation_file_manager.py:128` already read
                    # `config.data_db`; this module hand-built the same path and
                    # so could not be repointed with the others.
                    data_dir = runtime_data_dir(Path(config.base_dir) / "data")
                    db_path = config.data_db or str(data_dir / "autobot_data.db")
                    self._engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
        return self._engine

    def get_session_factory(self) -> async_sessionmaker[AsyncSession]:
        """Return the singleton session factory, constructing it on first call.

        Issue #13082: ``self.get()`` performs its own complete, thread-safe
        double-checked-locking construction using this same ``self._lock``.
        Calling it *while already holding* ``self._lock`` (as this method
        previously did, passing it as the ``bind=`` argument from inside the
        ``with self._lock:`` block) re-enters a non-reentrant
        ``threading.Lock`` on the same thread — an unconditional self-deadlock
        the very first time this is called before the engine has been warmed
        up (no other invariant requires the two constructions to be atomic
        with each other; each is already independently safe). Fetching the
        engine *before* acquiring the lock removes the nested acquisition
        entirely instead of papering over it with a reentrant lock.
        """
        if self._session_factory is None:
            engine = self.get()
            with self._lock:
                if self._session_factory is None:
                    self._session_factory = async_sessionmaker(
                        bind=engine,
                        class_=AsyncSession,
                        expire_on_commit=False,
                        autocommit=False,
                        autoflush=False,
                    )
        return self._session_factory

    async def close(self) -> None:
        """Dispose the engine and reset the reference for future reuse."""
        with self._lock:
            engine, self._engine = self._engine, None
            self._session_factory = None
        if engine is not None:
            await engine.dispose()


_manager = _SkillsEngineManager()


def get_skills_engine() -> AsyncEngine:
    """Get or create the async SQLite engine for skills tables.

    Thread-safe singleton. Uses AUTOBOT_BASE_DIR env var for DB path.
    """
    return _manager.get()


async def close_skills_engine() -> None:
    """Dispose the engine on application shutdown."""
    await _manager.close()


@asynccontextmanager
async def skills_session_context() -> AsyncGenerator[AsyncSession, None]:
    """Canonical session context manager for the skills SQLite database.

    Commits on clean exit, rolls back on any exception, and always closes.
    Mirrors db_session_context() from user_management.database for the
    skills subsystem (GH#7441).

    Usage:
        async with skills_session_context() as session:
            session.add(obj)
    """
    session_factory = _manager.get_session_factory()
    async with session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
