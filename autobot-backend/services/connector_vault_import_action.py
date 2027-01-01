# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Moves legacy-store credentials into the vault, only behind an approved request (#22629, #17038).

The vault is the canonical credential store. A credential saved before that lives only in the legacy SQLite
store and is still served from there (vault first, legacy as the fallback). Copying it into the vault is a
human decision: a proposal is an ordinary approval-gate request (``destructive_action``) whose ``context`` names
this action, and approving it runs :func:`execute_connector_vault_import`. The import only ADDS vault rows (it
skips every credential already imported) and never deletes or rewrites a legacy row, so the legacy store keeps
working as the fallback and a rollback loses nothing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from autobot_shared import secrets_envelope
from services import secrets_service, sqlite_secrets_importer  # module imports: resolved at call time (patchable)
from services.approval_execution import register_post_approval_action
from services.kb_cleanup_proposals import record_cleanup_outcome

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

#: The ``context["action"]`` value a proposal names to route here.
ACTION = "connector_vault_import"
#: The one target of this action: the whole legacy credential store, so one proposal may be open at a time.
SCOPE_KEY, SCOPE = "scope", "legacy_credential_store"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "api.admin_connector_credentials"
RESOURCE = "credential_store:legacy"


async def import_legacy_credentials(session: "AsyncSession") -> tuple[bool, str]:
    """Add every not-yet-imported legacy credential to the vault; ``(done, reason)`` with counts only."""
    try:
        root_key = secrets_envelope.load_root_key()
    except RuntimeError:
        return False, "the vault root key is not configured on this deployment"
    legacy = secrets_service.get_secrets_service()
    report = await sqlite_secrets_importer.import_sqlite_secrets(
        session, sqlite_path=legacy.db_path, fernet=legacy.cipher, root_key=root_key
    )
    await session.commit()
    # Counts and legacy row ids only: the per-row failure text can carry decrypt errors, so it is never copied out.
    reason = f"{report.imported} added, {report.skipped_existing} already in the vault, {len(report.failed)} failed"
    return not report.failed, reason + _left_out(report)


def _left_out(report) -> str:
    """The legacy rows not copied because their name is taken, by id only (#21899); empty when there are none."""
    note = f"; {len(report.held_already)} held already under the same name" if report.held_already else ""
    if report.clashes:
        ids = " | ".join(", ".join(clash.source_ids) for clash in report.clashes)
        note += f"; {report.clashed} share a name and wait for a person (legacy ids: {ids})"
    return note


async def execute_connector_vault_import(approval: "Approval", session: "AsyncSession") -> None:
    """Run the approved import and record what happened on the approval and in the audit log."""
    done, reason = await import_legacy_credentials(session)
    await record_cleanup_outcome(
        approval,
        session,
        operation="connector_credentials.vault_import",
        done=done,
        resource=RESOURCE,
        summary="Legacy credential import into the vault",
        reason=reason,
    )


def register_connector_vault_import() -> None:
    """Idempotent. Server-only and admin-decided: this approves copying stored credentials."""
    register_post_approval_action(
        ACTION, execute_connector_vault_import, proposed_by=PROPOSED_BY, server_only=True, admin_only=True
    )


__all__ = ["ACTION", "PROPOSED_BY", "execute_connector_vault_import", "register_connector_vault_import"]
