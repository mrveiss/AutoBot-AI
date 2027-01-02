# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM's one client for the backend's approval queue (#22630, #22653, #17038, #20046).

Proposing, claiming and reporting all POST to the backend with the internal key, through the egress guard.
Every SLM flow that applies a human-approved change (a stored SSH password's deletion, a secret's move into
the SLM vault, a legacy email rewrite, a stale file cleanup) claims its approval with ``claim_at_queue`` and no
other way; the kinds differ only in the path and the body. ``ApprovalRefused`` is the one refusal.
Bodies name an action, a node (or a key batch) and key NAMES, never a value.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx

from autobot_shared import node_proxy
from autobot_shared.http_egress_guard import EgressBlockedError, assert_egress_policy
from autobot_shared.logging_manager import get_logger
from autobot_shared.slm_credential_actions import CLAIM_PATH_TEMPLATE, outcome_path
from autobot_shared.slm_service_key import SigningKeyMissing
from config import settings
from services.main_backend_client import note_refused_key

logger = get_logger(__name__)


class ApprovalRefused(Exception):
    """The approved change may not proceed; ``status_code`` is what the route answers.

    ``answer`` is the backend's own response when it gave one, for a flow that reads its fixed refusal text.
    """

    def __init__(self, status_code: int, reason: str, answer: httpx.Response | None = None):
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason
        self.answer = answer


async def post_to_queue(path: str, body: dict[str, Any]) -> httpx.Response:
    """POST *body* to the backend's approval queue, key and signature included; ``ApprovalRefused`` if unreachable."""
    base_url = node_proxy.resolve_node_url(settings.authority_base_url)
    if not base_url or not node_proxy.can_call_internal_routes():
        raise ApprovalRefused(503, "the backend's approval queue cannot be reached: its URL or a key is unset")
    url = f"{base_url}{path}"
    try:
        await assert_egress_policy(url)  # #17576: the backend's address comes from config, still checked
        async with node_proxy.node_client() as client:
            response = await client.post(url, json=body, headers=node_proxy.signed_internal_headers("POST", path))
    except SigningKeyMissing as exc:  # gone since the check above; the request was not sent
        raise ApprovalRefused(503, "the backend's approval queue cannot be asked: the signing key is unset") from exc
    except EgressBlockedError as exc:
        raise ApprovalRefused(503, "the backend's address is refused by the egress policy") from exc
    except httpx.HTTPError as exc:
        reason = node_proxy.classify_transport_error(exc).reason
        raise ApprovalRefused(503, f"the backend's approval queue could not be reached ({reason})") from exc
    note_refused_key(path, response, "Approval queue")
    return response


async def claim_at_queue(
    action: str, approval_id: uuid.UUID | str, body: dict[str, Any], path_template: str = CLAIM_PATH_TEMPLATE
) -> httpx.Response:
    """Have the backend verify the approval is a human's, for *action* and *body*'s subject, and spend it.

    Returns the backend's 200 answer. Any other answer, or none, raises ``ApprovalRefused``: nothing may change.
    """
    response = await post_to_queue(path_template.format(approval_id=approval_id), {"action": action, **body})
    if response.status_code != 200:
        status_code = 403 if response.status_code == 403 else 503
        raise ApprovalRefused(status_code, "the approval does not authorize this change", answer=response)
    return response


async def report(action: str, approval_id: uuid.UUID, body: dict[str, Any], applied: bool, detail: str) -> None:
    """Tell the queue how applying went, for the approval's audit trail; best-effort, the change stands."""
    outcome = {"action": action, **body, "result": "applied" if applied else "apply_failed", "detail": detail}
    try:
        response = await post_to_queue(outcome_path(str(approval_id)), outcome)
        if response.status_code >= 400:
            logger.error("Outcome for approval %s was rejected: HTTP %s", approval_id, response.status_code)
    except ApprovalRefused as exc:
        logger.error("Outcome for approval %s was not reported: %s", approval_id, exc.reason)
