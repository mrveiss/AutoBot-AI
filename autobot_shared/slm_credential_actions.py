# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The contract between the SLM and the backend for a stored credential an agent may only PROPOSE to change.

One table, one proposal route, one claim (#17038, #20046, #20750). The SLM, or the updater it runs,
proposes a change to the backend's one approval queue; a human approves or rejects it there; the side
that applies the change first claims the approval, which verifies a human decided it and spends it
once. Each action differs only in what it changes and how it is applied:

- ``SSH_PASSWORD_DELETE`` (#20046): the backend's executor asks the SLM to delete a node's stored SSH
  password, and the SLM claims before it deletes.
- ``INTERNAL_KEY_REALIGN`` (#20750): an update re-renders the backend's AUTOBOT_INTERNAL_API_KEY to
  the SLM's. The two keys differ in this case, so neither service can call the other with its own
  key; the updater proposes, claims and reports with the backend's CURRENT key, and applies the
  change itself at the node's next update.

- ``SLM_SECRET_MIGRATE`` (#22630): the SLM proposes moving N legacy ``system_secrets`` rows (system and
  ``sso:provider:*`` keys) into its own vault in ONE approval. The key NAMES travel in the proposal's
  ``keys`` payload (never a value, never in ``node_id``); ``node_id`` is ``batch_id(keys)``, a digest of
  them, so a claim is bound to exactly that key set. Once a human approved, the SLM claims it and does
  the copy itself when an admin runs the migration. N = 1 is the single-key case.
- ``SLM_SECRET_REMOTE_COPY_REMOVE`` (#23199, option B): the SLM deleted a secret while it could not reach
  the main backend's vault, so an earlier copy may survive there. It proposes, naming the key (``keys``,
  ``node_id`` = ``batch_id(keys)``), that a human acknowledges forgetting that copy; approving records the
  possible copy in the approval's audit trail for cleanup from a node that can reach it. Nothing is deleted
  on approval (#17038).
- ``SLM_SSO_CONFIG_RESEAL`` (#20744): after a secrets root-key rotation the SLM proposes re-sealing the
  credentials in ``sso_providers.config`` (``node_id`` is ``sso_reseal_subject``). Once a human approved,
  the SLM claims it and re-seals its own rows when an admin runs the re-seal.

Both services read the route paths and the action names from here, so the two ends cannot drift.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class SlmApprovalAction:
    """One kind of SLM-proposed change: what an approval names, and who proposed it.

    Named neutrally (#22033): it first described only credential changes (#20046, #20750), and the stale
    code-sync file cleanup (``autobot_shared.slm_stale_file_actions``) reuses it unchanged for its claim.
    """

    #: The ``context["action"]`` an approval names to route to its executor.
    name: str
    #: The kind of thing changed that a proposal names (a credential kind, never its value).
    credential_kind: str
    #: ``requested_by_agent`` is ``<prefix>:<node_id>``; with the action it makes a node's proposal findable.
    proposer_prefix: str
    #: Whether a re-proposal returns an APPROVED, not yet spent approval instead of a new one. True only
    #: where the applying side claims it later (the realign's next update). An action whose executor runs
    #: inside approve() must not: if that executor failed, reusing the approval would block every retry.
    reuse_approved: bool = False

    def proposer_id(self, node_id: str) -> str:
        return f"{self.proposer_prefix}:{node_id}"


SSH_PASSWORD_DELETE = SlmApprovalAction(
    name="slm_node_ssh_password_delete",
    credential_kind="ssh_password",  # nosec B106  # pragma: allowlist secret -- a kind label, not a password
    proposer_prefix="slm-enrollment",
)
INTERNAL_KEY_REALIGN = SlmApprovalAction(
    name="slm_backend_internal_key_realign",
    credential_kind="internal_api_key",  # nosec B106  # pragma: allowlist secret -- a kind label, not a key
    proposer_prefix="slm-update",
    reuse_approved=True,  # the node's next update claims it
)
SLM_SECRET_MIGRATE = SlmApprovalAction(
    name="slm_secret_vault_migrate",
    credential_kind="slm_system_secret",  # nosec B106  # pragma: allowlist secret -- a kind label, not a secret
    proposer_prefix="slm-vault",
    reuse_approved=True,  # the SLM claims it when an admin runs the migration, after the decision
)
SLM_SECRET_REMOTE_COPY_REMOVE = SlmApprovalAction(
    name="slm_secret_remote_copy_remove",
    credential_kind="slm_secret_remote_copy",  # nosec B106  # pragma: allowlist secret -- a kind label, not a secret
    proposer_prefix="slm-vault",
)
SLM_SSO_CONFIG_RESEAL = SlmApprovalAction(
    name="slm_sso_config_reseal",
    credential_kind="slm_sso_provider_credential",  # nosec B106  # pragma: allowlist secret -- a kind label
    proposer_prefix="slm-sso",
    reuse_approved=True,  # the SLM claims it when an admin runs the re-seal, after the decision
)
#: What a re-seal approval names: every SSO provider row, under one root key (see ``sso_reseal_subject``).
SSO_RESEAL_SUBJECT = "sso-providers"


def sso_reseal_subject(root_key_id: str) -> str:
    """The ``node_id`` of a re-seal approval, bound to the root key it re-seals under.

    *root_key_id* is ``audit_chain.key_id`` of the current key: public, so an approval left unused across a
    later rotation names another subject and cannot be claimed.
    """
    return f"{SSO_RESEAL_SUBJECT}.{root_key_id}"


def is_sso_reseal_subject(node_id: str) -> bool:
    """Whether *node_id* has the shape :func:`sso_reseal_subject` builds."""
    return re.fullmatch(rf"{SSO_RESEAL_SUBJECT}\.[0-9a-f]{{16}}", node_id) is not None


#: Every action, by its approval ``context["action"]`` name.
ACTIONS = {
    action.name: action
    for action in (
        SSH_PASSWORD_DELETE,
        INTERNAL_KEY_REALIGN,
        SLM_SECRET_MIGRATE,
        SLM_SECRET_REMOTE_COPY_REMOVE,
        SLM_SSO_CONFIG_RESEAL,
    )
}
#: The actions whose proposal names key NAMES (``keys``) and whose ``node_id`` is ``batch_id(keys)``.
KEYED_ACTIONS = frozenset({SLM_SECRET_MIGRATE.name, SLM_SECRET_REMOTE_COPY_REMOVE.name})

#: What a migrated key name may look like (system and ``sso:provider:<uuid>:<field>`` keys); names only.
MIGRATION_KEY_PATTERN = r"^[A-Za-z0-9_][A-Za-z0-9._:/@+-]{0,254}$"
#: The most keys one migration approval may name.
MIGRATION_MAX_KEYS = 200


def batch_id(keys: "list[str] | tuple[str, ...]") -> str:
    """The ``node_id`` of a migration approval: a digest of the sorted, de-duplicated key names.

    Both ends compute it, and the backend refuses a proposal or claim whose ``node_id`` is not the
    digest of its ``keys``, so an approval for one key set can never be spent on another.
    """
    digest = hashlib.sha256("\n".join(sorted(set(keys))).encode("utf-8")).hexdigest()
    return f"batch-{digest[:32]}"


#: The backend path a proposal is POSTed to (internal key only).
PROPOSAL_PATH = "/api/internal/slm/credential-proposals"
#: The backend path that verifies and spends an approval, before the change is applied (internal key only).
CLAIM_PATH_TEMPLATE = "/api/internal/slm/credential-approvals/{approval_id}/claim"
#: The backend path the applying side reports the outcome to, for the audit trail (internal key only).
OUTCOME_PATH_TEMPLATE = "/api/internal/slm/credential-approvals/{approval_id}/outcome"

# --- SSH_PASSWORD_DELETE's apply step: the backend calls the SLM -------------------------------------
#: The SLM path template the backend DELETEs through once approved (internal key only).
DELETE_PATH_TEMPLATE = "/api/internal/nodes/{node_id}/ssh-password"  # nosec B105  # pragma: allowlist secret
#: The SLM's 404 detail for a node it does not know; any other 404 means the call reached the wrong place.
NODE_NOT_FOUND_DETAIL = "Node not found"
#: Query parameter that carries the approval id on the SLM delete route.
APPROVAL_QUERY = "approval_id"


class PlainHttpToRemoteSlmError(ValueError):
    """The internal key would cross the network in clear text to a non-loopback SLM (#20899, option A)."""


#: The user-facing refusal when SLM and backend run on different machines without SLM TLS (#20899).
SPLIT_DEPLOYMENT_MESSAGE = (
    "Stored SSH password deletion is unavailable when the SLM and the backend run on different machines "
    "without TLS on the SLM: the internal key would be sent unencrypted. Enable SLM TLS or run both on one machine."
)


def is_loopback_host(host: str) -> bool:
    """Whether *host* is a literal loopback address or ``localhost``; any other name or address is remote."""
    if host.strip().lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip().strip("[]")).is_loopback
    except ValueError:
        return False


def is_split_without_tls() -> bool:
    """Whether the SLM is on a non-loopback host with TLS off, so the flow cannot run safely (#20899)."""
    from autobot_shared.ssot_config import config  # noqa: PLC0415  (this module is imported by the SLM too)

    return not config.tls.slm_tls_enabled and not is_loopback_host(config.vm.slm)


def slm_direct_url() -> str:
    """The SLM's own uvicorn URL, scheme and port from the SSOT TLS config, never the nginx edge ``SLM_URL`` names.

    The edge denies ``/api/internal/`` (#20046), and uvicorn has no ``/slm`` prefix, so the backend's call
    to the SLM's internal route goes here directly. Raises ``PlainHttpToRemoteSlmError`` rather than return
    a plain-http URL for a non-loopback SLM: the internal key is never sent in clear text over the network.
    """
    from autobot_shared.ssot_config import config  # noqa: PLC0415

    if config.tls.slm_tls_enabled:
        return f"https://{config.vm.slm}:{config.tls.slm_tls_port}"
    if not is_loopback_host(config.vm.slm):
        raise PlainHttpToRemoteSlmError(SPLIT_DEPLOYMENT_MESSAGE)
    return f"http://{config.vm.slm}:{config.port.slm}"


def claim_path(approval_id: str) -> str:
    """The backend path that verifies and spends *approval_id*."""
    return CLAIM_PATH_TEMPLATE.format(approval_id=approval_id)


def outcome_path(approval_id: str) -> str:
    """The backend path that records how applying *approval_id* went."""
    return OUTCOME_PATH_TEMPLATE.format(approval_id=approval_id)


def delete_path(node_id: str) -> str:
    """The SLM path that deletes *node_id*'s stored SSH password fields."""
    return DELETE_PATH_TEMPLATE.format(node_id=node_id)
