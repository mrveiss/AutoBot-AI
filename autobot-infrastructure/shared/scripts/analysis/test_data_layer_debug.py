#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
AutoBot Data Layer Diagnostic Tool
Analyzes all database connections, data locations, and accessibility issues
"""

import asyncio
import logging
import os
import sqlite3
import sys
import traceback
from pathlib import Path

# Runs from any directory with no PYTHONPATH: put the repository root on the path for
# `autobot_shared` (#18289).
_REPO_ROOT = Path(__file__).resolve().parents[4]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from autobot_shared.redis_client import (  # noqa: E402
    RedisDatabase,
    get_async_redis_client,
    require_redis_client,
    survey_databases,
)
from autobot_shared.runtime_data_paths import chromadb_store_dir  # noqa: E402

logger = logging.getLogger(__name__)

# The async probe visits these named databases (main, knowledge, logs/vectors = DB 0, 1, 8).
_ASYNC_PROBE_DATABASES = (RedisDatabase.MAIN, RedisDatabase.KNOWLEDGE, RedisDatabase.LOGS)


def test_redis_basic():
    """Test basic Redis connectivity to all databases"""
    logger.info("=== REDIS BASIC CONNECTIVITY TEST ===")

    try:
        # Test direct connection
        client = require_redis_client(database="main", decode_responses=True)
        response = client.ping()
        logger.info("✅ Basic Redis connection: %s", response)

        # Check every database the server has, named or not, via the canonical survey (#18553)
        for db_num, _name, db_client in survey_databases(decode_responses=True):
            try:
                key_count = db_client.dbsize()
                if key_count > 0:
                    logger.info("✅ DB %s: %s keys", db_num, key_count)
                    # Show sample keys
                    keys = db_client.keys("*")[:5]
                    for key in keys:
                        key_type = db_client.type(key)
                        logger.info("    - %s (%s)", key, key_type)
                else:
                    logger.info("⚪ DB %s: empty", db_num)
            except Exception as e:
                logger.error("❌ DB %s: %s", db_num, e)

    except Exception as e:
        logger.error("❌ Redis connection failed: %s", e)
        logger.info(traceback.format_exc())


def test_vector_database():
    """Test vector database in Redis knowledge DB (DB 1 per redis-databases.yaml SSOT)"""
    logger.info("\n=== VECTOR DATABASE TEST (Redis knowledge DB) ===")

    try:
        client = require_redis_client(database="knowledge", decode_responses=False)

        # Check for LlamaIndex keys
        keys = client.keys("llama_index:*")
        logger.info("LlamaIndex keys found: %s", len(keys))

        # Check for FT indexes
        try:
            indexes = client.execute_command("FT._LIST")
            logger.info("RedisSearch indexes: %s", indexes)

            # Get index info if any exist
            for index_name in indexes:
                try:
                    info = client.execute_command("FT.INFO", index_name)
                    logger.info("Index %s info: %s", index_name, info)
                except Exception as e:
                    logger.info("Could not get info for index %s: %s", index_name, e)

        except Exception as e:
            logger.info("No RedisSearch indexes found: %s", e)

        # Check for any vector-like keys
        all_keys = client.keys("*")
        logger.info("Total keys in the knowledge DB: %s", len(all_keys))
        for key in all_keys[:10]:  # Show first 10
            key_type = client.type(key)
            logger.info("    - %s (%s)", key, key_type)

    except Exception as e:
        logger.error("❌ Vector database test failed: %s", e)
        logger.info(traceback.format_exc())


def test_sqlite_databases():
    """Test SQLite database files"""
    logger.info("\n=== SQLITE DATABASES TEST ===")

    data_dir = Path("data")
    if not data_dir.exists():
        logger.error("❌ Data directory doesn't exist")
        return

    sqlite_files = list(data_dir.glob("*.db"))
    logger.info("Found %s SQLite files:", len(sqlite_files))

    for db_file in sqlite_files:
        logger.info("\n--- %s ---", db_file.name)
        try:
            conn = sqlite3.connect(str(db_file))
            cursor = conn.cursor()

            # Get tables
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
            tables = cursor.fetchall()

            logger.info("Tables: %s", [t[0] for t in tables])

            # Get row counts for each table
            for (table_name,) in tables:
                try:
                    cursor.execute(f"SELECT COUNT(*) FROM {table_name}")
                    count = cursor.fetchone()[0]
                    logger.info("  %s: %s rows", table_name, count)
                except Exception as e:
                    logger.error("  %s: Error counting - %s", table_name, e)

            conn.close()

        except Exception as e:
            logger.error("❌ Error reading %s: %s", db_file, e)


def _inspect_sqlite_file(file: Path) -> None:
    """Inspect a SQLite file and print tables (Issue #315: extracted helper)."""
    try:
        conn = sqlite3.connect(str(file))
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
        tables = cursor.fetchall()
        logger.info("    SQLite tables: %s", [t[0] for t in tables])
        conn.close()
    except Exception as e:
        logger.error("    SQLite error: %s", e)


def _process_chromadb_file(file: Path, chroma_path: Path) -> None:
    """Process a single ChromaDB file (Issue #315: extracted helper)."""
    size_mb = file.stat().st_size / 1024 / 1024
    logger.info("  %s: %.1f MB", file.relative_to(chroma_path), size_mb)

    if file.name.endswith(".sqlite3"):
        _inspect_sqlite_file(file)


def test_chromadb():
    """Test ChromaDB files (Issue #315: refactored)."""
    logger.info("\n=== CHROMADB TEST ===")

    chromadb_dirs = [str(chromadb_store_dir()), "data/chromadb_kb"]

    for chroma_dir in chromadb_dirs:
        path = Path(chroma_dir)
        if not path.exists():
            logger.info("⚪ %s doesn't exist", chroma_dir)
            continue

        logger.info("\n--- %s ---", chroma_dir)
        files = list(path.rglob("*"))
        for file in files:
            if file.is_file():
                _process_chromadb_file(file, path)


def test_backend_errors():
    """Test for backend configuration errors"""
    logger.info("\n=== BACKEND CONFIGURATION TEST ===")

    try:
        # Test Redis database manager import
        from autobot_shared.paths import project_root

        sys.path.append(str(project_root()))

        # #14518: `utils.redis_database_manager` exists nowhere. RedisDatabaseManager
        # is defined in autobot_shared/redis_client.py (the canonical Redis entry
        # point this repo mandates).
        from autobot_shared.redis_client import RedisDatabaseManager

        manager = RedisDatabaseManager()
        logger.info("✅ RedisDatabaseManager imported successfully")

        # Test database validation
        validation = manager.validate_database_separation()
        logger.error("Database separation validation: %s", "✅" if validation else "❌")

        # Test connections
        try:
            manager.get_connection("main")
            logger.info("✅ Main connection works")
        except Exception as e:
            logger.error("❌ Main connection failed: %s", e)

        try:
            manager.get_connection("vectors")
            logger.info("✅ Vectors connection works")
        except Exception as e:
            logger.error("❌ Vectors connection failed: %s", e)

        # Show database mapping
        db_info = manager.get_database_info()
        logger.info("\nDatabase mapping:")
        for name, config in db_info.items():
            logger.info("  %s: DB %s - %s", name, config.get("db"), config.get("description"))

    except Exception as e:
        logger.error("❌ Backend configuration test failed: %s", e)
        logger.info(traceback.format_exc())


async def _require_async_client(database: RedisDatabase):
    """The canonical async client for *database* (decoded), or ConnectionError when there is none."""
    client = await get_async_redis_client(database=database, decode_responses=True)
    if client is None:
        raise ConnectionError(f"Redis '{database.name.lower()}' unavailable (disabled, unreachable or circuit open)")
    return client


async def test_async_redis():
    """Test async Redis connections"""
    logger.info("\n=== ASYNC REDIS TEST ===")

    try:
        # Test async connection
        redis_client = await _require_async_client(RedisDatabase.MAIN)
        result = await redis_client.ping()
        logger.info("✅ Async Redis ping: %s", result)

        # Test different databases async
        for database in _ASYNC_PROBE_DATABASES:
            try:
                db_client = await _require_async_client(database)
                key_count = await db_client.dbsize()
                logger.info("✅ Async DB %s: %s keys", database.value, key_count)
            except Exception as e:
                logger.error("❌ Async DB %s: %s", database.value, e)

    except Exception as e:
        logger.error("❌ Async Redis test failed: %s", e)
        logger.info(traceback.format_exc())


def test_environment_variables():
    """Test environment variables affecting database connections"""
    logger.info("\n=== ENVIRONMENT VARIABLES TEST ===")

    redis_env_vars = [
        "AUTOBOT_REDIS_HOST",
        "AUTOBOT_REDIS_PORT",
        "AUTOBOT_REDIS_PASSWORD",
        "AUTOBOT_REDIS_DB_MAIN",
        "AUTOBOT_REDIS_DB_VECTORS",
        "AUTOBOT_REDIS_DB_KNOWLEDGE",
    ]

    for var in redis_env_vars:
        value = os.getenv(var)
        if value:
            logger.info("✅ %s=%s", var, value)
        else:
            logger.info("⚪ %s not set", var)

    # Check docker environment detection
    if os.path.exists("/.dockerenv"):
        logger.info("🐳 Running inside Docker container")
    else:
        logger.info("🖥️ Running on host system")


def main():
    """Run all diagnostic tests"""
    logger.info("AutoBot Data Layer Diagnostic Report")
    logger.info("=" * 50)

    test_redis_basic()
    test_vector_database()
    test_sqlite_databases()
    test_chromadb()
    test_backend_errors()
    test_environment_variables()

    # Run async tests
    asyncio.run(test_async_redis())

    logger.info("\n" + "=" * 50)
    logger.info("DIAGNOSIS COMPLETE")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
