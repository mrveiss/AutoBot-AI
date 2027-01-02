# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Workflow Secrets API

REST endpoints for managing workflow-scoped credentials.

Secrets are stored encrypted (Fernet via SecretsService).
Values are NEVER returned in list or detail responses.

Routes:
    POST   /api/workflow-secrets          — create a secret
    GET    /api/workflow-secrets          — list secret names/metadata
    PUT    /api/workflow-secrets/{name}   — update secret value
    DELETE /api/workflow-secrets/{name}   — delete a secret
    GET    /api/workflow-secrets/admin    — administrators: metadata of every stored secret
    POST   /api/workflow-secrets/admin/{secret_id}/deactivate — administrators: deactivate one by id

A name stored for more than one workflow is updated and deleted with ``workflow_id`` (empty: the secret used by
all workflows); without it the change is refused.

Issue #2153 — Secret management for workflow credentials.
"""

from typing import Annotated, Any, Callable, List

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from api.schemas_system import _validate_secret_name
from api.schemas_workflow_secret_admin import WorkflowSecretAdminEntry
from api.schemas_workflows import (
    WorkflowSecretCreateRequest,
    WorkflowSecretMetadata,
    WorkflowSecretUpdateRequest,
)
from api.secrets_audit import audit_secret_op
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.http_refusal import fixed_refusal, http_refusal
from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import require_audit_actor_id, require_principal_id
from autobot_shared.security.failure_description import describe_failure
from services.audit_logger import AuditResult
from services.workflow_automation.owner_record import recorded_workflow_owner
from services.workflow_automation.routes import get_workflow_manager
from services.workflow_automation.workflow_ownership import holds_workflow, recorded_owner
from services.workflow_secret_row import SecretNameHeld
from services.workflow_secret_service import (
    SecretNameAmbiguous,
    WorkflowSecretService,
    get_workflow_secret_service,
)

logger = get_logger(__name__)

router = APIRouter()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _svc() -> WorkflowSecretService:
    """Dependency-like helper for the service singleton. Issue #2153."""
    return get_workflow_secret_service()


async def _workflow_owner(workflow_id: str | None) -> str | None:
    """Who owns the workflow; ``None`` is nobody.

    Read from the workflow where this worker holds it, else from the owner its holder recorded. An unreadable record
    is nobody.
    """
    if not workflow_id:
        return None
    manager = get_workflow_manager.peek()
    if manager is not None and holds_workflow(manager, workflow_id):
        return recorded_owner(manager, workflow_id)
    try:
        return await recorded_workflow_owner(workflow_id) or None
    except Exception as exc:
        logger.warning("Reading the owner of a workflow failed: %s", type(exc).__name__)
        return None


def _to_metadata(row: dict) -> WorkflowSecretMetadata:
    """Convert a SecretsService list row to the safe metadata schema."""
    return WorkflowSecretMetadata(
        id=row.get("id", ""),
        name=row.get("name", ""),
        secret_type=row.get("secret_type", ""),
        scope=row.get("scope", ""),
        workflow_id=row.get("chat_id") or None,
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
        description=row.get("description"),
    )


async def _record(
    operation: str,
    http_request: Request,
    owner_id: str,
    name: str,
    result: AuditResult = "success",
    *,
    secret_id: str | None = None,
    **details: Any,
) -> None:
    """How a workflow-secret write ended, as an audit record: operation, caller and name, never the value (#22627)."""
    await audit_secret_op(operation, secret_id, http_request, result, actor=owner_id, name=name, **details)


async def _audited_change(
    operation: str,
    change: Callable[[], bool],
    http_request: Request,
    owner_id: str,
    name: str,
    *,
    secret_id: str | None = None,
) -> None:
    """Run an UPDATE or DELETE behind its ``attempted`` record, then record how it ended (#22627, #20557).

    The attempt answers 503 when it cannot be stored, so no secret is replaced or removed without a trail.
    Create writes the same attempt in its own route. *secret_id* goes into every record.
    """
    verb = operation.lower()
    await audit_secret_op(
        operation, secret_id, http_request, "attempted", actor=owner_id, name=name, phase="before_write"
    )
    try:
        changed = change()
    except SecretNameAmbiguous as exc:
        await _record(operation, http_request, owner_id, name, "denied", reason="ambiguous_name", secret_id=secret_id)
        raise http_refusal(409, exc, scope="workflow secret") from exc
    except Exception as exc:
        logger.error("Failed to %s a workflow secret owner=%s: %s", verb, owner_id, describe_failure(exc))
        await _record(operation, http_request, owner_id, name, "failed", reason=type(exc).__name__, secret_id=secret_id)
        raise HTTPException(status_code=500, detail=f"Failed to {verb} secret") from exc
    if not changed:
        await _record(operation, http_request, owner_id, name, "denied", reason="not_found", secret_id=secret_id)
        raise fixed_refusal(404)
    await _record(operation, http_request, owner_id, name, phase="completed", secret_id=secret_id)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.post("", status_code=201, response_model=WorkflowSecretMetadata)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="create_workflow_secret",
    error_code_prefix="WORKFLOW_SECRETS",
)
async def create_workflow_secret(
    request: WorkflowSecretCreateRequest,
    http_request: Request,
    current_user: dict = Depends(get_current_user),
) -> WorkflowSecretMetadata:
    """
    Store an encrypted workflow credential.

    The plaintext **value** is encrypted with Fernet before persistence and
    is never stored in plaintext. It cannot be retrieved via any API endpoint.

    Issue #2153, #2303.
    """
    owner_id = require_principal_id(current_user)
    await audit_secret_op(  # answers 503 when it cannot be stored
        "CREATE", None, http_request, "attempted", actor=owner_id, name=request.name, phase="before_write"
    )
    try:
        result = _svc().create_secret(
            name=request.name,
            value=request.value,
            owner_id=owner_id,
            secret_type=request.secret_type,
            workflow_id=request.workflow_id,
            description=request.description,
            workflow_owner_id=await _workflow_owner(request.workflow_id),
        )
    except Exception as exc:
        outcome = "denied" if isinstance(exc, ValueError) else "failed"  # a ValueError is a refused duplicate
        await _record("CREATE", http_request, owner_id, request.name, outcome, reason=type(exc).__name__)
        if isinstance(exc, SecretNameHeld):
            raise http_refusal(409, exc, scope="workflow secret") from exc
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=409, detail="Request failed") from exc
        logger.error("Failed to create a workflow secret owner=%s: %s", owner_id, describe_failure(exc))
        raise HTTPException(status_code=500, detail="Failed to store secret") from exc

    aside = {"set_aside_id": result["set_aside_id"]} if result.get("set_aside_id") else {}
    await _record(
        "CREATE", http_request, owner_id, request.name, secret_id=result.get("id"), phase="completed", **aside
    )
    return WorkflowSecretMetadata(
        id=result.get("id", ""),
        name=result.get("name", request.name),
        secret_type=result.get("secret_type", request.secret_type),
        scope=result.get("scope", "workflow"),
        workflow_id=result.get("chat_id"),
        created_at=result.get("created_at"),
        description=request.description,
    )


@router.get("", response_model=List[WorkflowSecretMetadata])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_workflow_secrets",
    error_code_prefix="WORKFLOW_SECRETS",
)
async def list_workflow_secrets(
    workflow_id: str | None = Query(default=None, max_length=128),
    current_user: dict = Depends(get_current_user),
) -> List[WorkflowSecretMetadata]:
    """
    List workflow secret names and metadata.

    Secret **values are never returned**. Use the ${secrets.NAME} syntax in
    workflow step commands to reference secrets at execution time.

    Issue #2153, #2303.
    """
    owner_id = require_principal_id(current_user)
    try:
        rows = _svc().list_secrets(owner_id=owner_id, workflow_id=workflow_id)
    except Exception as exc:
        logger.error("Failed to list workflow secrets owner=%s: %s", owner_id, describe_failure(exc))
        raise HTTPException(status_code=500, detail="Failed to list secrets") from exc

    return [_to_metadata(row) for row in rows]


@router.put("/{name}", response_model=WorkflowSecretMetadata)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="update_workflow_secret",
    error_code_prefix="WORKFLOW_SECRETS",
)
async def update_workflow_secret(
    name: str,
    request: WorkflowSecretUpdateRequest,
    http_request: Request,
    current_user: dict = Depends(get_current_user),
    workflow_id: Annotated[str | None, Query(max_length=128)] = None,
) -> WorkflowSecretMetadata:
    """
    Replace the encrypted value of an existing workflow secret.

    The name in the path must match an existing secret owned by the caller. Give ``workflow_id`` when the
    caller stored the name for more than one workflow; empty means the secret used by all workflows.

    Issue #2153, #2303.
    """
    owner_id = require_principal_id(current_user)  # 401 before any input check
    try:
        _validate_secret_name(name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Request failed") from exc

    await _audited_change(
        "UPDATE",
        lambda: _svc().update_secret(name=name, new_value=request.value, owner_id=owner_id, workflow_id=workflow_id),
        http_request,
        owner_id,
        name,
    )
    logger.info("Workflow secret updated via API: owner=%s", owner_id)
    return WorkflowSecretMetadata(
        id="",
        name=name,
        secret_type="",  # nosec B106  # empty string for unset secret_type field, not a credential value
        scope="workflow",
    )


@router.delete("/{name}", status_code=204, response_model=None)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="delete_workflow_secret",
    error_code_prefix="WORKFLOW_SECRETS",
)
async def delete_workflow_secret(
    name: str,
    http_request: Request,
    current_user: dict = Depends(get_current_user),
    workflow_id: Annotated[str | None, Query(max_length=128)] = None,
) -> None:
    """
    Deactivate (soft-delete) a workflow secret; ``workflow_id`` as for an update.

    Issue #2153, #2303.
    """
    owner_id = require_principal_id(current_user)  # 401 before any input check
    try:
        _validate_secret_name(name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Request failed") from exc

    await _audited_change(
        "DELETE",
        lambda: _svc().delete_secret(name=name, owner_id=owner_id, workflow_id=workflow_id),
        http_request,
        owner_id,
        name,
    )
    logger.info("Workflow secret deleted via API: owner=%s", owner_id)


@router.get("/admin", response_model=List[WorkflowSecretAdminEntry], dependencies=[Depends(check_admin_permission)])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_all_workflow_secrets",
    error_code_prefix="WORKFLOW_SECRETS",
)
async def list_all_workflow_secrets(
    http_request: Request,
    current_user: dict = Depends(get_current_user),
) -> List[WorkflowSecretAdminEntry]:
    """Every stored workflow secret with its recorded owner, deleted and expired ones too; never a value."""
    administrator_id = require_audit_actor_id(current_user)
    try:
        rows = _svc().list_for_administrator()
    except Exception as exc:
        logger.error("Failed to list all workflow secrets: %s", describe_failure(exc))
        raise HTTPException(status_code=500, detail="Failed to list secrets") from exc
    await audit_secret_op("LIST", None, http_request, actor=administrator_id, count=len(rows))
    return [WorkflowSecretAdminEntry(**row) for row in rows]


@router.post(
    "/admin/{secret_id}/deactivate",
    status_code=204,
    response_model=None,
    dependencies=[Depends(check_admin_permission)],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="deactivate_workflow_secret",
    error_code_prefix="WORKFLOW_SECRETS",
)
async def deactivate_workflow_secret(
    secret_id: str,
    http_request: Request,
    current_user: dict = Depends(get_current_user),
) -> None:
    """Deactivate one workflow secret by id, whoever owns it; the stored row stays."""
    administrator_id = require_audit_actor_id(current_user)
    entry = _svc().find_for_administrator(secret_id)
    await _audited_change(
        "DELETE",
        lambda: _svc().deactivate_for_administrator(secret_id=secret_id, administrator_id=administrator_id),
        http_request,
        administrator_id,
        entry["name"] if entry else "",
        secret_id=secret_id,
    )
    logger.info("Workflow secret deactivated by an administrator: %s", administrator_id)
