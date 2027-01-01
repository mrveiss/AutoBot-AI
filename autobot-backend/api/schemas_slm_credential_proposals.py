# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Schemas for the SLM credential-action routes: propose, claim, report (#20046, #20750)."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from autobot_shared.slm_credential_actions import KEYED_ACTIONS, MIGRATION_KEY_PATTERN, MIGRATION_MAX_KEYS, batch_id

# Never "." or "..": URL normalisation would drop such a segment from the SLM delete path (#20046).
NODE_ID_PATTERN = r"^([A-Za-z0-9_-][A-Za-z0-9._-]*|\.[A-Za-z0-9_-][A-Za-z0-9._-]*|\.\.[A-Za-z0-9._-]+)$"

#: The actions a proposal may name; autobot_shared.slm_credential_actions.ACTIONS holds their specs.
CredentialActionName = Literal[
    "slm_node_ssh_password_delete",
    "slm_backend_internal_key_realign",
    "slm_secret_vault_migrate",
    "slm_secret_remote_copy_remove",
    "slm_sso_config_reseal",
]
_NODE_ID = Field(min_length=1, max_length=64, pattern=NODE_ID_PATTERN)
#: The key names a keyed approval covers (#22630, #23199): names only, never values; ``node_id`` is their digest.
_KEYS = Field(default=None, min_length=1, max_length=MIGRATION_MAX_KEYS)
_KEY_NAME = Field(pattern=MIGRATION_KEY_PATTERN)


def _check_keys(action: str, node_id: str, keys: list[str] | None) -> None:
    """A keyed action (a migration, a remote-copy removal) names its keys and its ``node_id`` is their digest.

    No other action carries keys.
    """
    if action not in KEYED_ACTIONS:
        if keys is not None:
            raise ValueError("keys are only part of a migration or remote-copy removal proposal")
        return
    if not keys or node_id != batch_id(keys):
        raise ValueError("this action names its keys, and node_id must be their batch id")


class CredentialProposal(BaseModel):
    """What is proposed: an action and a node (or, for a migration, a batch of key names), never a value."""

    action: CredentialActionName
    node_id: str = _NODE_ID
    keys: list[Annotated[str, _KEY_NAME]] | None = _KEYS

    @model_validator(mode="after")
    def _keys_match_action(self) -> "CredentialProposal":
        _check_keys(self.action, self.node_id, self.keys)
        return self


class CredentialProposalResponse(BaseModel):
    """The node's open approval for the action, and whether this call created it."""

    approval_id: str
    status: str
    created: bool


class CredentialClaim(BaseModel):
    """The applying side names the action and node it is about to change; the approval must name the same."""

    action: CredentialActionName
    node_id: str = _NODE_ID
    keys: list[Annotated[str, _KEY_NAME]] | None = _KEYS

    @model_validator(mode="after")
    def _keys_match_action(self) -> "CredentialClaim":
        _check_keys(self.action, self.node_id, self.keys)
        return self


class CredentialClaimResponse(BaseModel):
    """The approval was valid and is now spent."""

    approval_id: str
    node_id: str


class CredentialOutcome(BaseModel):
    """How applying a claimed approval went, for its audit trail and its comment thread."""

    action: CredentialActionName
    node_id: str = _NODE_ID
    result: Literal["applied", "apply_failed"]
    #: What the applying side saw, never a credential value.
    detail: str = Field(default="", max_length=500)
