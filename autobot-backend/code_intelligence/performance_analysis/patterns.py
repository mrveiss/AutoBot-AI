# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Performance Pattern Detection Constants

Issue #381: Extracted from performance_analyzer.py god class refactoring.
Contains pattern dictionaries for blocking I/O, database operations, and HTTP operations.
"""

from typing import FrozenSet

# Issue #380: Module-level frozenset for legacy DB operation fallback
LEGACY_DB_OPERATIONS: FrozenSet[str] = frozenset({"execute", "executemany", "fetchone", "fetchall", "fetchmany"})

# Issue #380: Module-level frozenset for DB context object names
DB_OBJECTS: FrozenSet[str] = frozenset(
    {
        "cursor",
        "conn",
        "connection",
        "session",
        "db",
        "redis_client",
        "collection",
    }
)


# Issue #385: Context-aware blocking I/O detection with confidence scoring
# HIGH confidence (0.9+): Exact module.method matches - definitely blocking
# MEDIUM confidence (0.6-0.8): Likely blocking based on pattern
# LOW confidence (0.3-0.5): Potential match - flag as needs_review
#
# Structure: { pattern: (recommendation, confidence, is_exact_match) }
# The call name must equal the pattern exactly.

BLOCKING_IO_PATTERNS_HIGH_CONFIDENCE = {
    # HTTP - These are definitely blocking when from requests/urllib
    "requests.get": ("Use httpx.AsyncClient() or aiohttp", 0.95, True),
    "requests.post": ("Use httpx.AsyncClient() or aiohttp", 0.95, True),
    "requests.put": ("Use httpx.AsyncClient() or aiohttp", 0.95, True),
    "requests.delete": ("Use httpx.AsyncClient() or aiohttp", 0.95, True),
    "requests.patch": ("Use httpx.AsyncClient() or aiohttp", 0.95, True),
    "requests.head": ("Use httpx.AsyncClient() or aiohttp", 0.95, True),
    "requests.request": ("Use httpx.AsyncClient() or aiohttp", 0.95, True),
    "urllib.request.urlopen": ("Use aiohttp for async HTTP", 0.95, True),
    "urllib.urlopen": ("Use aiohttp for async HTTP", 0.95, True),
    # Sleep - definitely blocking
    "time.sleep": ("Use await asyncio.sleep() instead", 0.98, True),
    # File I/O - builtin open is blocking
    "builtins.open": ("Use aiofiles.open() for async file I/O", 0.90, True),
    # Subprocess - blocking
    "subprocess.run": ("Use asyncio.create_subprocess_exec()", 0.92, True),
    "subprocess.call": ("Use asyncio.create_subprocess_exec()", 0.92, True),
    "subprocess.check_output": ("Use asyncio.create_subprocess_exec()", 0.92, True),
    "subprocess.check_call": ("Use asyncio.create_subprocess_exec()", 0.92, True),
    "subprocess.Popen": ("Use asyncio.create_subprocess_exec()", 0.88, True),
    # Database - sync drivers
    "sqlite3.connect": ("Use aiosqlite for async SQLite", 0.90, True),
    "psycopg2.connect": ("Use asyncpg for async PostgreSQL", 0.90, True),
    "pymysql.connect": ("Use aiomysql for async MySQL", 0.90, True),
    "redis.Redis": ("Use redis.asyncio.Redis for async Redis", 0.88, True),
}

# Issue #371: Refined database operation patterns with context-aware matching
# Split into HIGH confidence (definitely DB) and contextual patterns
# Pattern format: (pattern, requires_prefix, prefix_patterns)
#   - requires_prefix: if True, must have a known DB-related prefix
#   - prefix_patterns: prefixes that indicate database context

# HIGH CONFIDENCE: Definitely database operations regardless of context
DB_OPERATIONS_HIGH_CONFIDENCE = {
    "cursor.execute",
    "cursor.executemany",
    "cursor.fetchone",
    "cursor.fetchall",
    "cursor.fetchmany",
    "conn.execute",
    "connection.execute",
    "session.execute",
    "session.query",
    "db.execute",
    "db.query",
    "collection.find",
    "collection.find_one",
    "collection.insert",
    "collection.insert_one",
    "collection.insert_many",
    "collection.update",
    "collection.update_one",
    "collection.update_many",
    "collection.delete",
    "collection.delete_one",
    "collection.delete_many",
    # Redis operations (high confidence when prefixed)
    "redis_client.get",
    "redis_client.set",
    "redis_client.hget",
    "redis_client.hset",
    "redis_client.hgetall",
    "redis_client.mget",
    "redis_client.mset",
    "redis_client.delete",
    # SQLAlchemy patterns
    "session.commit",
    "session.refresh",
    # Async DB patterns
    "await cursor.execute",
    "await conn.execute",
    "await session.execute",
}

# CONTEXTUAL: These operations need prefix validation
# They're only DB operations when called on database objects
DB_OPERATIONS_CONTEXTUAL = {
    "execute": {"cursor", "conn", "connection", "session", "db", "database"},
    "executemany": {"cursor"},
    "fetchone": {"cursor", "result"},
    "fetchall": {"cursor", "result"},
    "fetchmany": {"cursor", "result"},
    "query": {"session", "db", "database", "engine"},
    "find": {"collection", "model", "db"},
    "find_one": {"collection", "model", "db"},
    "insert": {"collection", "db"},
    "insert_one": {"collection"},
    "insert_many": {"collection"},
    "update": {"collection", "model", "db"},
    "update_one": {"collection"},
    "update_many": {"collection"},
    "delete": {"collection", "model", "db"},
    "delete_one": {"collection"},
    "delete_many": {"collection"},
}

# FALSE POSITIVE patterns - NEVER flag these as N+1
# These look like DB ops but are actually safe in-memory operations
DB_OPERATIONS_FALSE_POSITIVES = {
    # Dict/object access
    "dict.get",
    "result.get",  # Getting values from dict results
    "data.get",
    "item.get",
    "msg.get",
    "message.get",
    "config.get",
    "settings.get",
    "metadata.get",
    "results.get",
    "response.get",
    "params.get",
    "kwargs.get",
    "args.get",
    "options.get",
    "by_severity.get",
    "severity_emoji.get",
    "fact.get",
    # Python builtins
    "getattr",
    "setattr",
    "set",  # Python set() constructor
    # Regex operations
    "re.findall",
    "re.finditer",
    "re.find",
    "pattern.findall",
    "pattern.finditer",
    "pattern.find",
    # Inspect module
    "inspect.getsource",
    "inspect.getmembers",
    "inspect.getfile",
    # String operations
    "str.find",
    "text.find",
    # List/set operations
    "list.append",
    "findings.append",
    "results.append",
    # OS operations (not I/O in loop context)
    "os.path.getsize",
    "os.path.exists",
    "os.path.isfile",
    "os.path.isdir",
}

# Legacy compatibility - keep for backward compatibility
DB_OPERATIONS = {
    "execute",
    "executemany",
    "fetchone",
    "fetchall",
    "fetchmany",
    "query",
    "find",
    "find_one",
    "insert",
    "update",
    "delete",
    "select",
    "get",
    "set",
    "hget",
    "hset",
    "mget",
    "mset",
}

# HTTP operations
HTTP_OPERATIONS = {
    "get",
    "post",
    "put",
    "patch",
    "delete",
    "request",
    "urlopen",
    "fetch",
}
