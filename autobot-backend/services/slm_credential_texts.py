# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What each SLM credential-action proposal tells the person deciding it, and its audit trail (#20046, #20750).

A proposal is approved in the Approvals inbox by someone who has to know what the change does, when it
happens and what depends on the credential. So each action's text names all three; none names a value.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from autobot_shared.secret_redaction import redact_text
from autobot_shared.slm_credential_actions import (
    INTERNAL_KEY_REALIGN,
    SLM_SECRET_MIGRATE,
    SLM_SECRET_REMOTE_COPY_REMOVE,
    SLM_SSO_CONFIG_RESEAL,
    SSH_PASSWORD_DELETE,
    SlmApprovalAction,
)
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log

if TYPE_CHECKING:
    from models.approval import Approval

_REALIGN_DESCRIPTION = (
    "The backend's AUTOBOT_INTERNAL_API_KEY on node {node} differs from the SLM's, so the backend refuses "
    "every call the SLM makes with its key. Approving re-aligns the backend's key to the SLM's.\n\n"
    "When: at this node's NEXT update through the builtin updater. Nothing changes when you approve; the "
    "update applies it, restarts the backend and its celery workers, then checks the backend accepts the "
    "new key and records the result here.\n\n"
    "Fixed by it (they send the SLM's key and fail today): the System vault (SSO and LLM secrets, the VNC "
    "password registration), and the SLM's voice, personality and memory proxies.\n\n"
    "Still on the old key until then, and changed by it: the backend and its celery workers, which load "
    "the same env file. The SLM agent role falls back to the backend's env file only when the SLM's own "
    "secrets file has no key, so an agent installed that way keeps the old key until its next deploy.\n\n"
    "Rejecting keeps the backend's current key; the mismatch stays and is reported on every update (#20750)."
)

_SSH_DESCRIPTION = (
    "Node {node} enrolled and now uses key authentication, so its stored SSH password is no longer "
    "needed. Approving deletes the stored password for good; rejecting keeps it."
)

_MIGRATE_DESCRIPTION = (
    "The SLM holds these secrets in its legacy store: {node}. Approving lets an SLM admin move them into "
    "the SLM's own vault: the copy is made when the admin runs the migration, the legacy rows are kept, and "
    "no value passes through the backend. Rejecting leaves them where they are (#22630)."
)
_REMOTE_COPY_DESCRIPTION = (
    "The SLM deleted these secrets while it could not reach the main backend's System vault: {node}. An "
    "earlier copy of each may still be stored there. Approving records that the possible copy is to be removed "
    "from a node that can reach that vault; nothing is deleted by approving. Rejecting closes this request; the "
    "SLM's own audit log still lists the possible copy (#23199)."
)
_SSO_RESEAL_DESCRIPTION = (
    "After a rotation of the secrets root key, the sealed SSO provider credentials in the SLM's provider config "
    "do not open. Sign-in reads the stored secrets (the SLM vault first), not these config fields. Approving lets "
    "an SLM admin re-seal the fields under the current key: nothing changes when you approve, only when the admin "
    "runs it, and no value passes through the backend. A value that opens under neither key is left as it is and "
    "recorded in the SLM audit. Rejecting leaves them as they are (#20744)."
)
#: How many key names a migration approval's text lists before it says "and N more".
_LISTED_KEYS = 20

_TEXTS = {
    SLM_SSO_CONFIG_RESEAL.name: ("Re-seal the SLM's SSO provider credentials", _SSO_RESEAL_DESCRIPTION),
    SLM_SECRET_MIGRATE.name: ("Move {node} SLM secret(s) into the SLM vault", _MIGRATE_DESCRIPTION),
    SLM_SECRET_REMOTE_COPY_REMOVE.name: (
        "Acknowledge a possible main-vault copy of {node} deleted SLM secret(s)",
        _REMOTE_COPY_DESCRIPTION,
    ),
    SSH_PASSWORD_DELETE.name: ("Delete the stored SSH password of node {node}", _SSH_DESCRIPTION),
    INTERNAL_KEY_REALIGN.name: ("Re-align node {node}'s backend internal API key to the SLM's", _REALIGN_DESCRIPTION),
}

_REALIGN_AUDIT = {
    "proposed": AuditAction.INTERNAL_KEY_REALIGN_PROPOSED,
    "claimed": AuditAction.INTERNAL_KEY_REALIGN_CLAIMED,
    "applied": AuditAction.INTERNAL_KEY_REALIGN_APPLIED,
    "apply_failed": AuditAction.INTERNAL_KEY_REALIGN_APPLY_FAILED,
    "proposal_failed": AuditAction.INTERNAL_KEY_REALIGN_PROPOSAL_FAILED,
}


def _key_list(keys: list[str]) -> str:
    listed = sorted(set(keys))
    shown = ", ".join(listed[:_LISTED_KEYS])
    return (
        shown
        if len(listed) <= _LISTED_KEYS
        else f"{shown} and {len(listed) - _LISTED_KEYS} more (full list in the approval context)"
    )


def proposal_text(action: SlmApprovalAction, node_id: str, keys: list[str] | None = None) -> tuple[str, str]:
    """The approval's title and description for *action* on *node_id*; a migration lists its key names."""
    title, description = _TEXTS[action.name]
    if keys:
        return title.format(node=len(set(keys))), description.format(node=_key_list(keys))
    return title.format(node=node_id), description.format(node=node_id)


async def _write_step(
    step: str, approval_id: object, node_id: object, user_id: object, result: str, detail: str
) -> bool:
    details = {"approval_id": str(approval_id), "credential_kind": INTERNAL_KEY_REALIGN.credential_kind}
    if detail:
        details["detail"] = detail
    return await audit_log(
        _REALIGN_AUDIT[step].value,
        result=result,
        durable=True,
        user_id=user_id,
        resource=f"node:{node_id}",
        details=details,
    )


async def record_realign_step(step: str, approval: "Approval", result: str, detail: str = "") -> bool:
    """One durable audit entry per realign step: proposed, claimed, applied, apply-failed. Never a key value."""
    node_id = (approval.context or {}).get("node_id")
    user_id = approval.decided_by_user or approval.requested_by_agent
    return await _write_step(step, approval.id, node_id, user_id, result, detail)


async def record_realign_proposal(approval_id: uuid.UUID, node_id: str, proposer: str) -> bool:
    """The "proposed" row, written BEFORE the approval exists, so it names the id the approval will take."""
    return await _write_step("proposed", approval_id, node_id, proposer, "success", "")


_REASON_CAP = 200


def _safe_reason(exc: BaseException) -> str:
    """The failure's class and a redacted, one-line, capped message -- never a traceback or a raw dump."""
    text = redact_text(" ".join(f"{type(exc).__name__}: {exc}".split()))
    return text[:_REASON_CAP]


async def record_realign_proposal_failed(
    approval_id: uuid.UUID, node_id: str, proposer: str, exc: BaseException
) -> bool:
    """Compensates "proposed" when the approval was never created: same approval_id, plus why."""
    return await _write_step("proposal_failed", approval_id, node_id, proposer, "failure", _safe_reason(exc))
