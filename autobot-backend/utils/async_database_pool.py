# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Async Database Connection Pool Manager
Provides async connection pooling for SQLite and other databases using aiosqlite
to improve performance and prevent blocking operations.

Pool sizes are coordinated via SSOT config (#2860).
"""

import asyncio
import functools
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

import aiosqlite

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.sql_identifier import validate_sql_identifier
from autobot_shared.single_flight import SHUTDOWN_SETUP_WAIT_SECONDS, SingleFlight
from autobot_shared.sqlite_connection import apply_sqlite_pragmas_async

# Import shared database helpers (Issue #292 - Eliminate duplicate code)
from constants.threshold_constants import TimingConstants
from utils.database_helpers import join_results  # noqa: F401 - re-export

logger = get_logger(__name__)


def _get_sqlite_pool_size() -> int:
    """Get SQLite pool size from SSOT config (#2860)."""
    try:
        from autobot_shared.ssot_config import get_config

        return get_config().database_pool.sqlite_pool_size
    except Exception:
        return 10


@dataclass
class PoolStats:
    """Connection pool statistics"""

    connections_created: int = 0
    connections_reused: int = 0
    total_wait_time: float = 0.0
    active_connections: int = 0
    max_connections_reached: int = 0


class AsyncSQLiteConnectionPool:
    """Async SQLite connection pool with proper resource management."""

    def __init__(
        self,
        db_path: str,
        pool_size: int | None = None,
        timeout: float = TimingConstants.SHORT_TIMEOUT,
    ):
        """
        Initialize async SQLite connection pool.

        Args:
            db_path: Path to SQLite database file
            pool_size: Maximum number of connections in pool.
                       Defaults to SSOT config sqlite_pool_size (#2860).
            timeout: Timeout for acquiring connection from pool
        """
        self.db_path = db_path
        self.pool_size = pool_size if pool_size is not None else _get_sqlite_pool_size()
        self.timeout = timeout
        #: One place per connection in use; a waiting caller gets it however the last one ended (#18456).
        self._places = asyncio.Semaphore(self.pool_size)
        self._idle: list[aiosqlite.Connection] = []
        self._created_connections = 0
        self._closings = 0
        self._stats = PoolStats()

    async def _close_connection_safely(self, conn: aiosqlite.Connection) -> None:
        """Close connection with error suppression. (Issue #315 - extracted)"""
        self._created_connections -= 1
        try:
            await conn.close()
        except Exception:
            logger.debug("Suppressed exception in try block", exc_info=True)

    async def _create_connection(self) -> aiosqlite.Connection:
        """Create a new async SQLite connection with optimized settings."""
        try:
            conn = await aiosqlite.connect(self.db_path, timeout=self.timeout)
            self._created_connections += 1
            try:
                await apply_sqlite_pragmas_async(conn)  # the one canonical pragma set (#22328)
            except BaseException:  # a cancelled caller must not leave the file open either
                await self._close_connection_safely(conn)
                raise
        except aiosqlite.Error as e:
            logger.error("Failed to create async SQLite connection: %s", e)
            raise RuntimeError(f"Failed to create database connection: {e}") from e
        self._stats.connections_created += 1
        logger.debug("Created new async SQLite connection #%s", self._created_connections)
        return conn

    async def _acquire_connection(self) -> aiosqlite.Connection:
        """Take a place, then an idle connection or a new one (Issue #315: extracted).

        Returns:
            aiosqlite.Connection from pool or newly created

        Raises:
            asyncio.TimeoutError if no place becomes free in time
        """
        if self._places.locked():
            self._stats.max_connections_reached += 1
            logger.warning("Async connection pool exhausted, waiting...")
        await asyncio.wait_for(self._places.acquire(), timeout=self.timeout)
        try:
            if self._idle:
                self._stats.connections_reused += 1
                return self._idle.pop()
            return await self._create_connection()
        except BaseException:
            self._places.release()
            raise

    async def _return_connection(self, conn: aiosqlite.Connection, *, usable: bool, closings: int) -> None:
        """Keep a usable connection for the next caller, close any other, and free the place either way.

        Args:
            conn: Connection to return
            usable: False after an error, when the connection may be broken
            closings: Value of ``_closings`` when it was handed out; ``close_all()`` since then closes it
        """
        kept = False
        try:
            if usable:
                await conn.rollback()  # Reset any uncommitted transactions
                kept = closings == self._closings
        except Exception as e:
            logger.error("Error returning connection to pool: %s", e)
        finally:
            try:
                if kept:
                    self._idle.append(conn)
                else:
                    await self._close_connection_safely(conn)
            finally:
                self._places.release()

    @asynccontextmanager
    async def get_connection(self):
        """
        Get an async connection from the pool.

        Yields:
            aiosqlite.Connection: Async database connection
        """
        start_time = datetime.now(tz=timezone.utc)
        conn = await self._acquire_connection()
        closings = self._closings
        self._stats.total_wait_time += (datetime.now(tz=timezone.utc) - start_time).total_seconds()
        self._stats.active_connections += 1
        usable = True
        try:
            # Test connection is alive
            await conn.execute("SELECT 1")

            yield conn

        except Exception as e:
            logger.error("Error with async database connection: %s", e)
            usable = False  # Connection is bad, don't return it to pool
            raise
        finally:
            self._stats.active_connections -= 1
            await self._return_connection(conn, usable=usable, closings=closings)

    async def close_all(self):
        """Close the idle connections; one still in use is closed when it comes back.

        Cancelled halfway, it leaves the ones it did not reach idle, so that a second call closes them.
        """
        self._closings += 1
        idle, self._idle = self._idle, []
        found = len(idle)
        try:
            while idle:
                await self._close_connection_safely(idle.pop())
        finally:
            self._idle.extend(idle)
        logger.info("Closed %s async connections from pool", found)

    def get_stats(self) -> Dict[str, Any]:
        """Get pool usage statistics."""
        return {
            "connections_created": self._stats.connections_created,
            "connections_reused": self._stats.connections_reused,
            "total_wait_time": self._stats.total_wait_time,
            "active_connections": self._stats.active_connections,
            "max_connections_reached": self._stats.max_connections_reached,
            "current_pool_size": len(self._idle),
            "total_connections_created": self._created_connections,
            "average_wait_time": (
                self._stats.total_wait_time / max(1, self._stats.connections_reused + self._stats.connections_created)
            ),
        }


# Global async connection pools per database
_async_connection_pools: Dict[str, AsyncSQLiteConnectionPool] = {}
_pool_flight: SingleFlight[str, AsyncSQLiteConnectionPool] = SingleFlight()
_pool_teardown: SingleFlight[None, None] = SingleFlight()  # a lookup that finds no pool waits for it


async def get_async_connection_pool(db_path: str, pool_size: int | None = None) -> AsyncSQLiteConnectionPool:
    """
    Get or create an async connection pool for a database.

    Args:
        db_path: Path to database file
        pool_size: Maximum pool size. Defaults to SSOT config (#2860).

    Returns:
        AsyncSQLiteConnectionPool: Async connection pool instance
    """
    # Normalize path
    db_path = str(Path(db_path).resolve())

    # Check if pool exists
    if db_path in _async_connection_pools:
        return _async_connection_pools[db_path]

    while teardown := _pool_teardown.live(None):  # a pool made now would be closed and dropped with the others
        await _pool_teardown.wait(teardown)
    return await _pool_flight.run(db_path, functools.partial(_create_pool, db_path, pool_size))


async def _create_pool(db_path: str, pool_size: int | None) -> AsyncSQLiteConnectionPool:
    """Create and publish the pool of *db_path*; the size of the first caller counts."""
    if db_path in _async_connection_pools:
        return _async_connection_pools[db_path]

    # Create new pool
    pool = AsyncSQLiteConnectionPool(db_path, pool_size)
    _async_connection_pools[db_path] = pool
    logger.info(
        "Created async connection pool for %s with size %s",
        db_path,
        pool.pool_size,
    )
    return pool


async def close_all_async_pools():
    """Close all async connection pools, those still being created included."""
    await _pool_teardown.run(None, _close_pools)


async def _close_pools() -> None:
    closed: set = set()
    while True:
        await _pool_flight.drain(SHUTDOWN_SETUP_WAIT_SECONDS)
        found = [(path, pool) for path, pool in _async_connection_pools.items() if pool not in closed]
        if not found:  # no await between the drain and the clear
            break
        for db_path, pool in found:
            logger.info("Closing async pool for %s", db_path)
            closed.add(pool)
            await pool.close_all()
    _async_connection_pools.clear()


# Async N+1 Query Prevention Helpers


class AsyncEagerLoader:
    """Helper class to prevent N+1 queries with async eager loading patterns."""

    @staticmethod
    async def batch_load_related(
        conn: aiosqlite.Connection,
        main_query: str,
        main_params: tuple,
        related_queries: Dict[str, tuple],
    ) -> Dict[str, Any]:
        """
        Execute main query and related queries efficiently with async.

        Args:
            conn: Async database connection
            main_query: Main SELECT query
            main_params: Parameters for main query
            related_queries: Dict of {name: (query, params, join_key)}

        Returns:
            Dict with 'main' results and related data
        """
        # Execute main query
        cursor = await conn.execute(main_query, main_params)
        main_results = await cursor.fetchall()

        result = {"main": [dict(row) for row in main_results]}

        # Execute related queries
        for name, (query, params, join_key) in related_queries.items():
            cursor = await conn.execute(query, params)
            related_results = await cursor.fetchall()

            # Group by join key for efficient lookup
            grouped = {}
            for row in related_results:
                key = row[join_key]
                if key not in grouped:
                    grouped[key] = []
                grouped[key].append(dict(row))

            result[name] = grouped

        return result

    # join_results moved to src/utils/database_helpers.py (Issue #292)
    # Re-exported at module level for backward compatibility


# Example usage for async knowledge base optimization
async def optimize_async_knowledge_base_queries():
    """Example of optimizing knowledge base queries to prevent N+1 with async."""
    db_path = "data/knowledge_base.db"
    pool = await get_async_connection_pool(db_path)

    async with pool.get_connection() as conn:
        # Use async batch loading to prevent N+1
        eager_loader = AsyncEagerLoader()
        results = await eager_loader.batch_load_related(
            conn,
            "SELECT * FROM entries WHERE category = ?",
            ("docs",),
            {
                "tags": (
                    "SELECT * FROM tags WHERE entry_id IN " "(SELECT id FROM entries WHERE category = ?)",
                    ("docs",),
                    "entry_id",
                ),
                "metadata": (
                    "SELECT * FROM metadata WHERE entry_id IN " "(SELECT id FROM entries WHERE category = ?)",
                    ("docs",),
                    "entry_id",
                ),
            },
        )

        # Join results
        entries = results["main"]
        eager_loader.join_results(entries, results["tags"], "id", "tags")
        eager_loader.join_results(entries, results["metadata"], "id", "metadata")

        return entries


# Context manager for transaction handling
@asynccontextmanager
async def async_transaction(pool: AsyncSQLiteConnectionPool):
    """
    Context manager for async database transactions.

    Args:
        pool: Async connection pool

    Yields:
        aiosqlite.Connection: Connection with transaction started
    """
    async with pool.get_connection() as conn:
        try:
            await conn.execute("BEGIN")
            yield conn
            await conn.commit()
        except Exception:
            await conn.rollback()
            raise


# Batch operation helpers
class AsyncBatchOperations:
    """Helper class for efficient batch database operations."""

    @staticmethod
    async def batch_insert(
        conn: aiosqlite.Connection,
        table: str,
        columns: list,
        data: list,
        batch_size: int = 1000,
    ):
        """
        Perform batch insert operations with async.

        Args:
            conn: Async database connection
            table: Table name
            columns: List of column names
            data: List of tuples with data to insert
            batch_size: Number of records per batch
        """
        validate_sql_identifier(table, "table name")
        for col in columns:
            validate_sql_identifier(col, "column name")
        placeholders = ", ".join(["?" for _ in columns])
        column_names = ", ".join(columns)
        query = f"INSERT INTO {table} ({column_names}) VALUES ({placeholders})"  # nosec B608

        for i in range(0, len(data), batch_size):
            batch = data[i : i + batch_size]
            await conn.executemany(query, batch)
            logger.debug("Inserted batch %s: %s records", i // batch_size + 1, len(batch))

    @staticmethod
    async def batch_update(
        conn: aiosqlite.Connection,
        table: str,
        set_columns: list,
        where_column: str,
        data: list,
        batch_size: int = 1000,
    ):
        """
        Perform batch update operations with async.

        Args:
            conn: Async database connection
            table: Table name
            set_columns: List of columns to update
            where_column: Column for WHERE clause
            data: List of tuples with (set_values..., where_value)
            batch_size: Number of records per batch
        """
        validate_sql_identifier(table, "table name")
        for col in set_columns:
            validate_sql_identifier(col, "column name")
        validate_sql_identifier(where_column, "column name")
        set_clause = ", ".join([f"{col} = ?" for col in set_columns])
        query = f"UPDATE {table} SET {set_clause} WHERE {where_column} = ?"  # nosec B608

        for i in range(0, len(data), batch_size):
            batch = data[i : i + batch_size]
            await conn.executemany(query, batch)
            logger.debug("Updated batch %s: %s records", i // batch_size + 1, len(batch))
