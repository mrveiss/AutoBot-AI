# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""SQLite connection pragma AUTOBOT_* environment variable registrations (#22328).

Split out of ``env_registry_backend_services.py`` so that file stays under its size limit.
Registration contract (import side effect, ordering): see ``env_registry`` (#16415).
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SQLITE_CACHE_SIZE",
        type=int,
        default=-64000,
        description=(
            "The cache_size setting for every SQLite connection (autobot_shared/sqlite_connection.py). "
            "Negative is KiB of memory (-64000 is about 64 MB whatever the page size); positive is a page count."
        ),
        component="backend",
        range=(-4194304, 4194304),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SQLITE_MMAP_SIZE",
        type=int,
        default=268435456,
        description="The mmap_size setting in bytes for every SQLite connection; 0 disables memory-mapped I/O.",
        component="backend",
        range=(0, 2147483648),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SQLITE_JOURNAL_MODE",
        type=str,
        default="WAL",
        description="The journal_mode setting for SQLite connections: DELETE, TRUNCATE, PERSIST, MEMORY, WAL or OFF.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SQLITE_JOURNAL_RETRY_MS",
        type=int,
        default=2000,
        description=(
            "How long, in milliseconds, a SQLite connection retries its journal_mode statement when another "
            "connection holds the database; 0 tries once. SQLite can refuse that statement without waiting (#23871)."
        ),
        component="backend",
        range=(0, 60000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SQLITE_SYNCHRONOUS",
        type=str,
        default="NORMAL",
        description="The synchronous setting for every SQLite connection. One of OFF, NORMAL, FULL, EXTRA.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SQLITE_TEMP_STORE",
        type=str,
        default="MEMORY",
        description="The temp_store setting for every SQLite connection. One of DEFAULT, FILE, MEMORY.",
        component="backend",
    )
)
