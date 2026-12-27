# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A node's stored SSH password: propose its deletion, and delete it once a human approved (#20046, #17038).

Enrollment keeps the encrypted password (#19483). After a proven enrollment this proposes its deletion to
the backend's approval queue; the backend calls ``delete_stored_password`` through the internal route only
after a human approved. Nothing else in the SLM deletes it. Enrollment never depends on the backend being
up (ADR-012): a failed proposal is logged and enrollment carries on.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared import node_proxy
from autobot_shared.http_egress_guard import EgressBlockedError, assert_egress_policy
from autobot_shared.logging_manager import get_logger
from autobot_shared.slm_credential_actions import (
    NODE_NOT_FOUND_DETAIL,
    PROPOSAL_PATH,
    SPLIT_DEPLOYMENT_MESSAGE,
    SSH_PASSWORD_DELETE,
    claim_path,
    is_split_without_tls,
)
from autobot_shared.slm_service_key import SigningKeyMissing
from config import settings
from models.database import Node
from services.node_ssh_key_probe import key_auth_and_sudo_work

logger = get_logger(__name__)

#: The ``extra_data`` keys that hold the password and the flag describing it.
_PASSWORD_KEYS = ("ssh_password", "ssh_password_encrypted")  # nosec B105  # pragma: allowlist secret


def has_stored_password(node: Node) -> bool:
    """Whether *node* holds an SSH password; reads the key's presence, never the value."""
    return bool((node.extra_data or {}).get("ssh_password"))


async def propose_password_deletion(node: Node) -> bool:
    """Ask the backend's approval queue to propose deleting *node*'s stored password; never raises.

    Returns True when the backend accepted it (a repeat for a node with a pending proposal is accepted
    and creates no second one). A node with no stored password proposes nothing. Not retried by a timer:
    a later enrollment of the node proposes again, and the backend de-duplicates.
    """
    if not has_stored_password(node):
        return False
    if is_split_without_tls():  # #20899 option A: never offer the deletion where its key would cross in clear text
        logger.warning(
            "Deletion of node %s's stored SSH password not proposed: %s", node.node_id, SPLIT_DEPLOYMENT_MESSAGE
        )
        return False
    if node.auth_method != "key" or not await key_auth_and_sudo_work(node):
        logger.warning(
            "Deletion of node %s's stored SSH password not proposed: key access is not proven; "
            "a later enrollment proposes again",
            node.node_id,
        )
        return False
    base_url = node_proxy.resolve_node_url(settings.authority_base_url)
    if not base_url or not node_proxy.can_call_internal_routes():
        logger.warning(
            "Deletion of node %s's stored SSH password not proposed: backend URL or a key unset", node.node_id
        )
        return False
    body: dict[str, Any] = {"action": SSH_PASSWORD_DELETE.name, "node_id": node.node_id}
    url = f"{base_url}{PROPOSAL_PATH}"
    try:
        await assert_egress_policy(url)  # #17576: the backend's address comes from config, still checked
        async with node_proxy.node_client() as client:
            response = await client.post(
                url, json=body, headers=node_proxy.signed_internal_headers("POST", PROPOSAL_PATH)
            )
        response.raise_for_status()
    except (
        httpx.HTTPError,
        EgressBlockedError,
        SigningKeyMissing,
    ) as exc:  # enrollment has committed: this never raises out
        if isinstance(exc, EgressBlockedError):
            reason = "the backend's address is refused by the egress policy"
        elif isinstance(exc, SigningKeyMissing):  # gone since the check above; the request was not sent
            reason = "the signing key is unset"
        elif isinstance(exc, httpx.HTTPStatusError):
            reason = f"backend answered HTTP {exc.response.status_code}"
        else:
            reason = node_proxy.classify_transport_error(exc).reason
        logger.error(
            "Deletion of node %s's stored SSH password not proposed (%s); a later enrollment proposes again",
            node.node_id,
            reason,
        )
        return False
    logger.info(
        "Proposed %s for node %s: the stored SSH password awaits a human decision",
        SSH_PASSWORD_DELETE.name,
        node.node_id,
    )
    return True


class DeletionRefused(Exception):
    """The deletion may not proceed; ``status_code`` is what the route answers."""

    def __init__(self, status_code: int, reason: str):
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


async def _claim_approval(approval_id: uuid.UUID, node_id: str) -> None:
    """Have the backend verify the approval is a human's, for this node, and unused -- and spend it."""
    base_url = node_proxy.resolve_node_url(settings.authority_base_url)
    if not base_url or not node_proxy.can_call_internal_routes():
        raise DeletionRefused(503, "the backend cannot be asked to verify the approval")
    path = claim_path(str(approval_id))
    url = f"{base_url}{path}"
    try:
        await assert_egress_policy(url)  # #17576
        async with node_proxy.node_client() as client:
            response = await client.post(
                url,
                json={"action": SSH_PASSWORD_DELETE.name, "node_id": node_id},
                headers=node_proxy.signed_internal_headers("POST", path),
            )
    except SigningKeyMissing as exc:  # gone since the check above; the request was not sent
        raise DeletionRefused(503, "the backend cannot be asked to verify the approval") from exc
    except EgressBlockedError as exc:
        raise DeletionRefused(503, "the backend's address is refused by the egress policy") from exc
    except httpx.HTTPError as exc:
        reason = node_proxy.classify_transport_error(exc).reason
        raise DeletionRefused(503, f"the backend could not be reached to verify the approval ({reason})")
    if response.status_code != 200:
        raise DeletionRefused(
            403 if response.status_code == 403 else 503, "the approval does not authorize this deletion"
        )


async def _audit(db: AsyncSession, node_id: str, approval_id: uuid.UUID, phase: str, success: bool = True) -> None:
    """Commit an audit row naming the node and the approval; never a value."""
    from api.security import create_audit_log

    await create_audit_log(
        db,
        category="node_management",
        action="node.ssh_password.delete",
        resource_type="node",
        resource_id=node_id,
        description=f"Stored SSH password deletion ({phase}) under approval {approval_id}",
        success=success,
        extra_data={
            "approval_id": str(approval_id),
            "credential_kind": SSH_PASSWORD_DELETE.credential_kind,
            "phase": phase,
        },
    )
    await db.commit()


async def _audit_best_effort(db: AsyncSession, node_id: str, approval_id: uuid.UUID, phase: str, success: bool) -> bool:
    """Record what happened after the intent row; a failure here is logged loudly, never raised over the outcome."""
    try:
        await _audit(db, node_id, approval_id, phase, success)
    except Exception:
        await db.rollback()
        logger.error(
            "Audit row '%s' for node %s under approval %s could not be written; the intent row stands",
            phase,
            node_id,
            approval_id,
        )
        return False
    return True


async def _stage_password_removal(db: AsyncSession, node_id: str) -> bool:
    """Stage (flush, not commit) the removal from the row's CURRENT value, which stays locked until commit.

    Locking and re-reading means a heartbeat written since the node was first loaded is kept, not
    overwritten from a stale snapshot. Returns whether any field was staged for removal.
    """
    locked = select(Node).where(Node.node_id == node_id).with_for_update().execution_options(populate_existing=True)
    node = (await db.execute(locked)).scalar_one_or_none()
    if node is None:
        raise DeletionRefused(404, NODE_NOT_FOUND_DETAIL)
    extra = dict(node.extra_data or {})
    removed = any([extra.pop(key, None) is not None for key in _PASSWORD_KEYS])
    if removed:
        node.extra_data = extra  # reassigned: an in-place edit of a JSON column is not tracked
        await db.flush()
    return removed


async def delete_stored_password(db: AsyncSession, node_id: str, approval_id: uuid.UUID) -> bool:
    """Delete only *node_id*'s stored SSH password fields after a spent human approval; raises DeletionRefused.

    Order: key access is proven again, the intent audit row commits, the removal is staged on the locked
    row, the backend verifies and spends the approval, the removal commits, then a completion row records
    the outcome. A failed intent row or a failed staging means nothing was spent or deleted, so the
    approval stays usable for a retry; a refused claim rolls the staged removal back.
    Once the fields are gone the deletion stands: a failed completion row is logged, not raised,
    so the caller is told what happened. Returns True if any field was removed.
    """
    node = (await db.execute(select(Node).where(Node.node_id == node_id))).scalar_one_or_none()
    if node is None:
        raise DeletionRefused(404, NODE_NOT_FOUND_DETAIL)
    if node.auth_method != "key":
        raise DeletionRefused(409, "the node does not use key authentication")
    if not await key_auth_and_sudo_work(node):
        raise DeletionRefused(409, "key access to the node is not proven")
    await _audit(db, node_id, approval_id, "intent")
    try:
        removed = await _stage_password_removal(db, node_id)  # before the spend: a failure here costs nothing
    except Exception:
        await db.rollback()
        await _audit_best_effort(db, node_id, approval_id, "failed", False)
        raise
    try:
        await _claim_approval(approval_id, node_id)
    except DeletionRefused:
        await db.rollback()  # the staged removal is dropped: a refused claim deletes nothing
        await _audit_best_effort(db, node_id, approval_id, "refused", False)
        raise
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        logger.error("Approval %s was spent but the removal for node %s did not commit", approval_id, node_id)
        await _audit_best_effort(db, node_id, approval_id, "failed", False)
        raise
    await _audit_best_effort(db, node_id, approval_id, "completed", True)
    if removed:
        logger.info("Stored SSH password of node %s deleted under approval %s", node_id, approval_id)
    else:
        logger.info("Node %s had no stored SSH password left to delete (approval %s)", node_id, approval_id)
    return removed
