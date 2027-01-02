# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Workflow Secret Service

Provides workflow-scoped credential storage and ${secrets.NAME} resolution for
workflow step commands. Wraps the existing SecretsService — no duplicate
encryption logic.

Issue #2153 — Secret management for workflow credentials.
"""

import re
import sqlite3
from typing import Dict, FrozenSet, Iterable, List, Mapping, NoReturn

from cryptography.fernet import InvalidToken

from autobot_shared.logging_manager import get_logger
from autobot_shared.secret_redaction import LOG_MASK
from autobot_shared.singleton_factory import lazy_singleton
from services.secrets_audit_store import REASON_NOT_FOUND
from services.secrets_service import SecretsService, get_secrets_service
from services.workflow_secret_row import NewSecret, claim_name, stored_secret_metadata

logger = get_logger(__name__)

# Pattern: ${secrets.SOME_KEY_NAME}
_SECRET_REF_RE = re.compile(r"\$\{secrets\.([A-Za-z0-9_\-\.]+)\}")

# Scope value stored in the secrets table for workflow-scoped secrets.
WORKFLOW_SCOPE = "workflow"

# Placeholder used in logs/responses in place of a resolved secret value.
REDACTED = LOG_MASK  # the one in-text mask (#19337)


#: What reading a secret can raise: opening or querying the secrets database (``sqlite3.Error``), its data
#: directory or key file (``OSError``), a stored row that does not parse (``ValueError``, which covers
#: ``json.JSONDecodeError`` and ``UnicodeDecodeError``) and a value its key cannot decrypt (``InvalidToken``).
#: Anything else is a defect, not an unreadable store, and propagates.
SECRET_STORE_ERRORS = (sqlite3.Error, OSError, ValueError, InvalidToken)


class SecretNameAmbiguous(LookupError):
    """A change by name fits secrets of more than one workflow, and the caller named none.

    *workflow_ids* are those of the caller's own entries; the list cannot show them when all have expired.
    """

    def __init__(self, workflow_ids: Iterable[str]) -> None:
        self.public_detail = (
            "More than one of your secrets has this name. Give the workflow_id of the one to change, "
            "or an empty workflow_id for the one used by all workflows. "
            f"It is stored for: {', '.join(sorted(workflow_id or 'all workflows' for workflow_id in workflow_ids))}."
        )
        super().__init__(self.public_detail)


class StepSecrets:
    """The secret values injected into one workflow step: in memory, scoped to the step.

    Never logged, serialised or persisted -- ``repr`` and ``str`` show the names only, and
    pickling is refused. Only :meth:`WorkflowSecretService.redact_secrets` reads the values.
    """

    __slots__ = ("_injected",)

    def __init__(self, injected: Mapping[str, str] | None = None) -> None:
        self._injected: Dict[str, str] = {name: value for name, value in (injected or {}).items() if value}

    @property
    def names(self) -> FrozenSet[str]:
        """The names injected, which are not sensitive."""
        return frozenset(self._injected)

    def __bool__(self) -> bool:
        return bool(self._injected)

    def __repr__(self) -> str:
        return f"StepSecrets(names={sorted(self._injected)})"

    __str__ = __repr__

    def __reduce__(self) -> NoReturn:
        raise TypeError("StepSecrets holds live credential values and must not be serialised")

    def values_longest_first(self) -> List[str]:
        """Values to mask; the longest first, so one containing another is masked whole."""
        return sorted(self._injected.values(), key=len, reverse=True)


class WorkflowSecretService:
    """
    Workflow-scoped secret CRUD and ${secrets.NAME} resolution.

    All encryption is delegated to SecretsService (Fernet). This service adds:
    - Workflow-scoped create / list / delete / update
    - resolve_secrets(): substitutes ${secrets.NAME} patterns in command strings
    - redact_secrets(): masks exactly the values resolve_secrets() injected into the step

    Issue #2153.
    """

    def __init__(self, secrets_service: SecretsService | None = None) -> None:
        """Initialise service, lazily obtaining the SecretsService singleton."""
        self._secrets_service = secrets_service
        logger.info("WorkflowSecretService initialised")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @property
    def _svc(self) -> SecretsService:
        """Lazy accessor for SecretsService singleton."""
        if self._secrets_service is None:
            self._secrets_service = get_secrets_service()
        return self._secrets_service

    def _build_chat_id(self, workflow_id: str | None) -> str | None:
        """
        Map workflow_id to the chat_id column used by SecretsService.

        SecretsService uses chat_id for sub-scope isolation; we store the
        workflow_id there when scope=workflow. (Issue #2153)
        An empty id is no workflow: the secret is for all of them.
        """
        return workflow_id or None

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    def create_secret(
        self,
        name: str,
        value: str,
        owner_id: str,
        secret_type: str = "api_key",  # nosec B107  # secret_type category, not a password
        workflow_id: str | None = None,
        description: str | None = None,
        workflow_owner_id: str | None = None,
    ) -> Dict:
        """
        Store an encrypted workflow secret.

        A deleted or expired row of this name and workflow is set aside, unchanged but for its name, when
        *owner_id* stored it or owns the workflow; ``set_aside_id`` in the answer is then that row's id.

        Args:
            name: Identifier used in ${secrets.NAME} references.
            value: Plaintext credential value — encrypted before storage.
            owner_id: ID of the user creating the secret.
            secret_type: Category (api_key, token, password, etc.).
            workflow_id: If provided, the secret is scoped to that workflow.
            description: Optional human-readable description.
            workflow_owner_id: The owner the stored workflow records, never the request's claim; None is nobody.

        Returns:
            Metadata dict (no value field — never returned after creation).

        Raises ``ValueError`` when *owner_id* already has an unexpired secret of this name and workflow, and
        ``SecretNameHeld`` (a ``ValueError``) when another stored row holds the name for the workflow.

        Issue #2153.
        """
        chat_id = self._build_chat_id(workflow_id)
        new = NewSecret(name, WORKFLOW_SCOPE, chat_id, owner_id)
        result = self._svc.create_secret(
            name=name,
            secret_type=secret_type,
            value=value,
            scope=WORKFLOW_SCOPE,
            chat_id=chat_id,
            description=description,
            created_by=owner_id,
            claim=lambda cursor: claim_name(cursor, new, workflow_owner_id),
        )
        logger.info(
            "Workflow secret created: owner=%s workflow=%s",
            owner_id,
            workflow_id or "global",
        )
        return result

    def list_secrets(
        self,
        owner_id: str,
        workflow_id: str | None = None,
    ) -> List[Dict]:
        """
        Return secret metadata for the given owner (never includes values).

        Only secrets whose ``created_by`` column matches *owner_id* are
        returned — preventing cross-owner exposure.  (Issue #2321)

        Args:
            owner_id: Filter to secrets created by this user.
            workflow_id: If provided, only return secrets for that workflow.

        Returns:
            List of metadata dicts (name, id, secret_type, scope, created_at, …).

        Issue #2153, #2321.
        """
        rows = self._svc.list_secrets(
            scope=WORKFLOW_SCOPE,
            chat_id=self._build_chat_id(workflow_id),
        )
        return self._owned(rows, owner_id)

    @staticmethod
    def _owned(rows: List[Dict], owner_id: str) -> List[Dict]:
        """The one ownership rule (#2321): a row belongs to the principal id in ``created_by``, or to nobody."""
        return [row for row in rows if owner_id and row.get("created_by") == owner_id]

    def _mine(self, name: str, owner_id: str, *, include_expired: bool) -> List[Dict]:
        """*owner_id*'s stored secrets called *name*, newest first, as the store lists them.

        Of several for one workflow a run and an update both take the last one, the oldest, on purpose: a later
        duplicate must not change which value a workflow runs with.
        """
        rows = self._svc.list_secrets(scope=WORKFLOW_SCOPE, include_expired=include_expired)
        return [row for row in self._owned(rows, owner_id) if row["name"] == name]

    def _of_workflow(self, rows: List[Dict], workflow_id: str | None) -> List[Dict]:
        """The rows stored for exactly this workflow; no id means the rows for all workflows."""
        return [row for row in rows if self._build_chat_id(row["chat_id"]) == self._build_chat_id(workflow_id)]

    def _for_change(self, rows: List[Dict], workflow_id: str | None) -> List[Dict]:
        """The rows a change by name means: *workflow_id*'s (empty: the ones for all workflows).

        ``None`` is a caller who named no workflow: fine for a name stored once, else ``SecretNameAmbiguous``.
        """
        if workflow_id is not None:
            return self._of_workflow(rows, workflow_id)
        if len(stored_for := {row["chat_id"] or "" for row in rows}) > 1:
            raise SecretNameAmbiguous(stored_for)
        return rows

    def _for_run(self, name: str, owner_id: str, workflow_id: str | None) -> Dict | None:
        """The row a run of *workflow_id* uses: the one stored for it, else the one for all workflows."""
        # With none unexpired, an expired one is still found, so the store records why it was refused.
        for include_expired in (False, True):
            mine = self._mine(name, owner_id, include_expired=include_expired)
            if fitting := self._of_workflow(mine, workflow_id) or self._of_workflow(mine, None):
                return fitting[-1]
        return None

    def get_secret_value(self, name: str, owner_id: str, workflow_id: str | None = None) -> str | None:
        """
        Retrieve and decrypt the secret value a run uses: its workflow's own secret, else the one for all workflows.

        SECURITY: this result must NEVER be logged or returned in API responses.

        Args:
            name: Secret name.
            owner_id: Principal id of the person the secret must belong to.
            workflow_id: The running workflow. Another workflow's secret is never used.

        Returns:
            Plaintext secret value, or None when that person has no such secret.

        Issue #2153.
        """
        accessed_by = f"workflow_resolver:{owner_id}"
        row = self._for_run(name, owner_id, workflow_id)
        if row is None:
            self._svc.record_access_failure(
                REASON_NOT_FOUND,
                name=name,
                scope=WORKFLOW_SCOPE,
                chat_id=self._build_chat_id(workflow_id),
                accessed_by=accessed_by,
            )
            return None
        secret = self._svc.get_secret(secret_id=row["id"], include_value=True, accessed_by=accessed_by)
        return secret["value"] if secret and self._owned([secret], owner_id) else None

    def update_secret(self, name: str, new_value: str, owner_id: str, workflow_id: str | None = None) -> bool:
        """
        Replace the encrypted value of an existing secret.

        Args:
            name: Secret name to update.
            new_value: New plaintext value — encrypted before storage.
            owner_id: Principal id of the person the secret must belong to.
            workflow_id: The workflow the secret was stored for; empty for the one used by all workflows.

        Returns:
            True if that person's secret was updated, False when they have none of that name.

        Raises ``SecretNameAmbiguous`` when no workflow is named and the name is stored for more than one.

        Issue #2153.
        """
        existing = self._for_change(self._mine(name, owner_id, include_expired=False), workflow_id)
        if not existing:
            logger.warning("update_secret: secret not found owner=%s", owner_id)
            return False
        updated = self._svc.update_secret(
            secret_id=existing[-1]["id"],
            value=new_value,
            updated_by=owner_id,
            owned_by=owner_id,
        )
        if updated:
            logger.info("Workflow secret updated: owner=%s", owner_id)
        return updated

    def delete_secret(self, name: str, owner_id: str, workflow_id: str | None = None) -> bool:
        """
        Deactivate the person's secret of this name for one workflow, with that workflow's expired entries.

        The store records each one. An entry of another workflow stays.

        Args:
            name: Secret name.
            owner_id: Principal id of the person the secret must belong to.
            workflow_id: The workflow the secret was stored for; empty for the one used by all workflows.

        Returns:
            True if that person's secret was deleted, False when they have none of that name.

        Raises ``SecretNameAmbiguous`` when no workflow is named and the name is stored for more than one.

        Issue #2153.
        """
        mine = self._mine(name, owner_id, include_expired=True)
        if workflow_id is None:  # the unexpired ones decide which workflow is meant, else the expired ones
            judged = self._for_change(self._mine(name, owner_id, include_expired=False) or mine, None)
            workflow_id = judged[0]["chat_id"] if judged else None
        mine = self._of_workflow(mine, workflow_id)
        if not mine:
            self._svc.record_access_failure(REASON_NOT_FOUND, name=name, scope=WORKFLOW_SCOPE, accessed_by=owner_id)
            return False
        deleted = sum(
            self._svc.delete_secret(secret_id=row["id"], deleted_by=owner_id, owned_by=owner_id) for row in mine
        )
        if deleted:
            logger.info("Workflow secret deleted: owner=%s count=%d", owner_id, deleted)
        return deleted > 0

    # ------------------------------------------------------------------
    # Administrator view (the caller has checked the role)
    # ------------------------------------------------------------------

    def list_for_administrator(self) -> List[Dict]:
        """Metadata of every stored workflow secret, whoever owns it; never a value."""
        return stored_secret_metadata(self._svc.db_path, WORKFLOW_SCOPE)

    def find_for_administrator(self, secret_id: str) -> Dict | None:
        """The metadata of one workflow secret, or ``None`` when the id is not one."""
        return next(iter(stored_secret_metadata(self._svc.db_path, WORKFLOW_SCOPE, secret_id)), None)

    def deactivate_for_administrator(self, secret_id: str, administrator_id: str) -> bool:
        """Deactivate one workflow secret by id; the row stays. False when it is not one or already inactive."""
        if self.find_for_administrator(secret_id) is None:
            return False
        return self._svc.delete_secret(secret_id=secret_id, deleted_by=administrator_id)

    # ------------------------------------------------------------------
    # Secret resolution
    # ------------------------------------------------------------------

    def _collect_referenced_names(self, text: str) -> List[str]:
        """Return all unique secret names referenced in text. Issue #2153."""
        return list(dict.fromkeys(_SECRET_REF_RE.findall(text)))

    def resolve_secrets(self, text: str, owner_id: str, workflow_id: str = "") -> tuple[str, StepSecrets]:
        """
        Replace every ${secrets.NAME} token in *text* with its plaintext value.

        Only *owner_id*'s own secrets are used: the one stored for *workflow_id*, else the one for all workflows.
        Tokens that reference an unknown or expired secret are left unchanged
        so that downstream execution fails visibly rather than silently.

        SECURITY: the resolved string contains live credential values -- it must
        NEVER be logged or stored.

        Args:
            text: Command string potentially containing ${secrets.NAME} tokens.
            owner_id: Principal id of the person the run belongs to.
            workflow_id: The running workflow; also named in the log line about tokens left in place.

        Returns:
            Tuple of (resolved_text, step_secrets). ``step_secrets`` holds the values
            that were injected, in memory and scoped to this step; pass it to
            :meth:`redact_secrets`, which masks exactly those values. A secret rotated
            or deleted after this call is still masked, because nothing is re-read.

        Issue #2153, #2321, #20868.
        """
        injected: Dict[str, str] = {}
        resolved = text
        names = self._collect_referenced_names(text)
        for name in names:
            value = self.get_secret_value(name, owner_id, workflow_id)
            if value is None:
                continue
            resolved = resolved.replace(f"${{secrets.{name}}}", value)
            injected[name] = value
        if left := len(names) - len(injected):
            logger.warning(
                "Workflow %s: %d secret reference(s) left in place, the workflow's owner has no usable secret for it",
                workflow_id or "unknown",
                left,
            )
        return resolved, StepSecrets(injected)

    def redact_secrets(self, text: str, secrets: StepSecrets) -> str:
        """
        Replace the values injected into one step with ***.

        The one redaction path for every caller (the step result, the executor result,
        the command policy): it masks exactly the values ``resolve_secrets`` returned
        for the step and never reads the secret store, so a secret rotated or deleted
        mid-step cannot leak its old value and another owner's secrets are never loaded.

        Issue #2153, #2321, #20868.
        """
        redacted = text
        for value in secrets.values_longest_first():
            redacted = redacted.replace(value, REDACTED)
        return redacted


# ---------------------------------------------------------------------------
# Thread-safe singleton
# ---------------------------------------------------------------------------

get_workflow_secret_service = lazy_singleton(WorkflowSecretService)
