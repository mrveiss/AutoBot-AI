# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Let the SLM's login role use the user tables it manages.

Run AFTER ``alembic upgrade head``, by the role that owns the tables::

    python -m migrations.slm_access

The SLM's pages for AutoBot users and teams open the user-management database with the SLM's OWN role
(``autobot_shared/postgres_identity.py``). Provisioning gives that role the database and the schema. The
tables are created later, by the backend's role, and a table belongs to its creator alone. So every read of
them was refused ("permission denied for table users") wherever the two roles differ.

Only the tables those pages use are named, each with the rights their services need. The SLM hides users and
teams and removes none, so it gets no DELETE on them, and no right on any other table. Each run may repeat
the grants. Where both programs use one role (docker compose), or the SLM's role does not exist on this
server, there is nothing to grant.

Exit codes: 0 done or nothing to do, 2 operational error, 5 a right is still missing (each one is named).
"""

import asyncio
import logging
import sys

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from autobot_shared import postgres_identity
from autobot_shared.env_utils import env_str
from migrations.db_url import as_async_url, get_url

logger = logging.getLogger("migrations.slm_access")

EXIT_OK = 0
EXIT_ERROR = 2
EXIT_INCOMPLETE = 5

#: Table -> the rights the SLM's user and team services need on it.
SLM_TABLE_RIGHTS: dict[str, tuple[str, ...]] = {
    "users": ("SELECT", "INSERT", "UPDATE"),
    "roles": ("SELECT",),
    "user_roles": ("SELECT", "INSERT"),
    "teams": ("SELECT", "INSERT", "UPDATE"),
    "team_memberships": ("SELECT", "INSERT", "DELETE"),
    # Each change writes its audit record, which continues the hash chain of this database.
    "audit_logs": ("SELECT", "INSERT"),
    "audit_chain_anchors": ("SELECT", "INSERT"),
}


def _slm_role() -> str:
    return env_str("SLM_POSTGRES_USER", postgres_identity.SLM_DB_ROLE) or postgres_identity.SLM_DB_ROLE


async def _needs_grants(conn: AsyncConnection, role: str) -> bool:
    """Whether *role* is a login of its own on this server."""
    if (await conn.execute(text("SELECT current_user"))).scalar_one() == role:
        logger.info("The SLM uses the backend's own database role: nothing to grant.")
        return False
    known = await conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role})
    if known.first() is None:
        logger.info("The SLM's database role does not exist on this server: nothing to grant.")
        return False
    return True


async def _grant(conn: AsyncConnection, role: str, table: str) -> None:
    """Grant the rights on one table. A refusal is logged and leaves the other tables' grants in place."""
    quote = conn.dialect.identifier_preparer.quote
    rights = ", ".join(SLM_TABLE_RIGHTS[table])
    try:
        async with conn.begin_nested():
            await conn.execute(text(f"GRANT {rights} ON TABLE public.{quote(table)} TO {quote(role)}"))
    except DBAPIError as exc:
        logger.warning("The rights on %s could not be granted: %s", table, type(exc.orig).__name__)


async def _missing_rights(conn: AsyncConnection, role: str) -> list[str]:
    """The rights *role* does not have, as ``table: RIGHT``; a table that is not there lacks all of them."""
    missing = []
    for table, rights in SLM_TABLE_RIGHTS.items():
        for right in rights:
            held = await conn.execute(
                text(
                    "SELECT has_table_privilege("
                    "CAST(:role AS name), to_regclass(CAST(:name AS text)), CAST(:right AS text))"
                ),
                {"role": role, "name": f"public.{table}", "right": right},
            )
            if not held.scalar_one():
                missing.append(f"{table}: {right}")
    return missing


async def grant_slm_rights(url: str, role: str) -> list[str]:
    """Give *role* its rights in the database at *url*; returns those it still lacks."""
    engine = create_async_engine(as_async_url(url))
    try:
        async with engine.begin() as conn:
            if not await _needs_grants(conn, role):
                return []
            for table in SLM_TABLE_RIGHTS:
                await _grant(conn, role, table)
            return await _missing_rights(conn, role)
    finally:
        await engine.dispose()


def main() -> int:
    """Grant the rights and say what is still missing."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)-5.5s [%(name)s] %(message)s")
    try:
        missing = asyncio.run(grant_slm_rights(get_url(), _slm_role()))
    except Exception as exc:
        logger.error("The SLM's rights on the user tables could not be settled: %s", type(exc).__name__)
        return EXIT_ERROR
    if missing:
        logger.warning(
            "The SLM cannot use all of AutoBot's user tables; the tables' owner must grant: %s", "; ".join(missing)
        )
        return EXIT_INCOMPLETE
    logger.info("The SLM's rights on the user tables are in place.")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
