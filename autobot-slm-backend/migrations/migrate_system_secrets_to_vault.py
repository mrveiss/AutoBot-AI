# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Operator entry point: move legacy ``system_secrets`` rows into the SLM vault, by human approval (#22630, #17038).

There is ONE migration path, ``services.slm_secret_migration``: one approved action covers N named keys
(system keys and ``sso:provider:*`` keys). This script is only its command line (and
``migrate_sso_to_unified_vault.py`` is the same call limited to SSO keys). Two runs:

1. ``python -m migrations.migrate_system_secrets_to_vault [db_url]`` PROPOSES the move: it lists the legacy
   key NAMES, sends them to the backend's approval queue and prints the approval id. No value is read.
2. A human approves it in the Approvals inbox.
3. ``python -m migrations.migrate_system_secrets_to_vault [db_url] --approval-id <id>`` CLAIMS the approval
   (the backend verifies a human decided it, for exactly this key set, once) and copies the values into the
   SLM vault, one audit entry per key. Run it with the same legacy key set that was proposed.

It adds only: a legacy row is never deleted or changed, and a key already in the vault is skipped, so a
rerun copies nothing twice. Not part of the schema ``migrations.runner`` list: it changes no table.

Prerequisites: AUTOBOT_INTERNAL_API_KEY (the approval queue), SLM_ENCRYPTION_KEY or SLM_SECRET_KEY (legacy
decryption), the SLM vault root key (to copy), and SLM_AUTHORITY_BASE_URL pointing at the backend.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import uuid
from typing import Any

from autobot_shared.logging_manager import get_logger
from autobot_shared.slm_credential_actions import MIGRATION_MAX_KEYS

logger = get_logger(__name__)

#: The actor recorded on each migrated key's audit entry when an operator runs this script.
CLI_ACTOR = "operator-cli"


# CLI entry point (``python -m migrations.migrate_system_secrets_to_vault``): the function-local imports below keep
# ``--help`` and the missing-configuration check free of sqlalchemy and the SLM services, loaded only when a run starts.
def _require_env() -> None:
    """Abort with a clear message when required env vars are missing."""
    missing = []
    from autobot_shared.node_proxy import internal_api_key

    if not internal_api_key():
        missing.append("AUTOBOT_INTERNAL_API_KEY — approval queue (vault auth)")
    if not any(os.getenv(v) for v in ("SLM_ENCRYPTION_KEY", "SLM_SECRET_KEY")):
        missing.append("SLM_ENCRYPTION_KEY or SLM_SECRET_KEY (legacy decryption)")
    if missing:
        msg = "Migration aborted — missing configuration:\n" + "\n".join(f"  - {m}" for m in missing)
        raise RuntimeError(msg)


def _async_url(db_url: str):
    """The URL with the asyncpg driver for the async engine, whichever PostgreSQL spelling it arrived in."""
    from sqlalchemy.engine import make_url

    url = make_url(db_url)
    return url.set(drivername="postgresql+asyncpg") if url.drivername == "postgresql" else url


async def _run(db_url: str, approval_id: uuid.UUID | None, key_prefix: str | None) -> dict[str, Any]:
    """Propose the move of every eligible legacy key, or (with *approval_id*) apply the approved one."""
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker

    from models.database import SystemSecret
    from services.slm_secret_migration import apply_migration, propose_migration
    from services.system_secrets_vault import is_migratable

    engine = create_async_engine(_async_url(db_url), echo=False)
    try:
        async with sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)() as session:
            rows = await session.execute(select(SystemSecret.key).order_by(SystemSecret.key))
            keys = [k for (k,) in rows.all() if is_migratable(k) and k.startswith(key_prefix or "")]
            logger.info("Found %d legacy secrets eligible for the SLM vault", len(keys))
            if not keys:
                return {"keys": 0}
            if len(keys) > MIGRATION_MAX_KEYS:
                raise RuntimeError(
                    f"{len(keys)} eligible keys exceed the {MIGRATION_MAX_KEYS} one approval covers; "
                    "narrow the run with --key-prefix (one approved batch per prefix)"
                )
            if approval_id is None:
                return {"keys": len(keys), "proposal": await propose_migration(keys)}
            return {"keys": len(keys), **await apply_migration(session, keys, approval_id, CLI_ACTOR)}
    finally:
        await engine.dispose()


def migrate(db_url: str, *, approval_id: uuid.UUID | None = None, key_prefix: str | None = None) -> dict[str, Any]:
    """Synchronous entry point: propose (no *approval_id*) or apply the approved migration; returns the result."""
    _require_env()
    return asyncio.run(_run(db_url, approval_id, key_prefix))


def _default_db_url() -> str:
    try:
        from migrations.runner import get_db_url

        return get_db_url()
    except ImportError:
        from config import settings

        return settings.database_url


def main(argv: list[str] | None = None, *, key_prefix: str | None = None) -> None:
    """Command line shared by both entry-point scripts."""
    parser = argparse.ArgumentParser(description="Propose or apply the approved move of legacy secrets")
    parser.add_argument("db_url", nargs="?", default=None, help="database URL (default: the SLM's own)")
    parser.add_argument("--approval-id", type=uuid.UUID, default=None, help="the human-approved proposal to apply")
    parser.add_argument("--key-prefix", default=key_prefix, help="only the keys starting with this prefix")
    args = parser.parse_args(argv)
    result = migrate(args.db_url or _default_db_url(), approval_id=args.approval_id, key_prefix=args.key_prefix)
    logger.info("Migration result: %s", result)


if __name__ == "__main__":
    main()
