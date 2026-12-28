# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM's one client for the backend's credential-approval queue (#22630, #17038, #20046).

Proposing, claiming and reporting all POST to the backend with the internal key, through the egress guard.
Each SLM flow that applies a human-approved change (a stored SSH password's deletion, a secret's move into
the SLM vault) used to carry its own copy of that call; they share this one, and one ``ApprovalRefused``.
Bodies name an action, a node (or a key batch) and key NAMES, never a value.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx

from autobot_shared import node_proxy
from autobot_shared.http_egress_guard import EgressBlockedError, assert_egress_policy
from autobot_shared.logging_manager import get_logger
from autobot_shared.slm_credential_actions import claim_path, outcome_path
from autobot_shared.slm_service_key import SigningKeyMissing
from config import settings

logger = get_logger(__name__)


class ApprovalRefused(Exception):
    """The approved change may not proceed; ``status_code`` is what the route answers."""

    def __init__(self, status_code: int, reason: str):
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


async def post_to_queue(path: str, body: dict[str, Any]) -> httpx.Response:
    """POST *body* to the backend's approval queue, key and signature included; ``ApprovalRefused`` if unreachable."""
    base_url = node_proxy.resolve_node_url(settings.authority_base_url)
    if not base_url or not node_proxy.can_call_internal_routes():
        raise ApprovalRefused(503, "the backend's approval queue cannot be reached: its URL or a key is unset")
    url = f"{base_url}{path}"
    try:
        await assert_egress_policy(url)  # #17576: the backend's address comes from config, still checked
        async with node_proxy.node_client() as client:
            return await client.post(url, json=body, headers=node_proxy.signed_internal_headers("POST", path))
    except SigningKeyMissing as exc:  # gone since the check above; the request was not sent
        raise ApprovalRefused(503, "the backend's approval queue cannot be asked: the signing key is unset") from exc
    except EgressBlockedError as exc:
        raise ApprovalRefused(503, "the backend's address is refused by the egress policy") from exc
    except httpx.HTTPError as exc:
        reason = node_proxy.classify_transport_error(exc).reason
        raise ApprovalRefused(503, f"the backend's approval queue could not be reached ({reason})") from exc


async def claim_at_queue(action: str, approval_id: uuid.UUID, body: dict[str, Any]) -> None:
    """Have the backend verify the approval is a human's, for *action* and *body*'s subject, and spend it."""
    response = await post_to_queue(claim_path(str(approval_id)), {"action": action, **body})
    if response.status_code != 200:
        raise ApprovalRefused(
            403 if response.status_code == 403 else 503, "the approval does not authorize this change"
        )


async def report(action: str, approval_id: uuid.UUID, body: dict[str, Any], applied: bool, detail: str) -> None:
    """Tell the queue how applying went, for the approval's audit trail; best-effort, the change stands."""
    outcome = {"action": action, **body, "result": "applied" if applied else "apply_failed", "detail": detail}
    try:
        response = await post_to_queue(outcome_path(str(approval_id)), outcome)
        if response.status_code >= 400:
            logger.error("Outcome for approval %s was rejected: HTTP %s", approval_id, response.status_code)
    except ApprovalRefused as exc:
        logger.error("Outcome for approval %s was not reported: %s", approval_id, exc.reason)
