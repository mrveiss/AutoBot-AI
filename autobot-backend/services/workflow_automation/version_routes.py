# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""List, diff and restore routes for workflow versions (#20711).

Mounted on the workflow-automation router (``routes.py`` includes ``router`` below), so they sit
under the same prefix and use the same ``get_current_user`` dependency and the same
``find_workflow`` owner-or-admin check as every other route there; there is no second auth path.
Versions are append-only: a restore writes a NEW version equal to the restored one.
"""

from contextlib import contextmanager
from typing import Any, Dict, Iterator, List

from fastapi import APIRouter, Depends, HTTPException, Path, Query

from auth_middleware import get_current_user
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import QueryDefaults
from services.workflow_versioning import WorkflowVersionStore

from . import response_models as rm
from .command_step import require_command_permission
from .versioning import (
    RESTORE_FINISHED_CODE,
    RESTORE_RUNNING_CODE,
    InvalidSnapshot,
    RestoreRefused,
    VersionStoreUnavailable,
    restore_definition,
    run_state,
)
from .workflow_ownership import find_workflow

logger = get_logger(__name__)

router = APIRouter(tags=["workflow_automation"])

_ERR_VERSION_NOT_FOUND = "Workflow version not found"
_ERR_STORE_UNAVAILABLE = "Workflow version store is unavailable"
_ERR_SNAPSHOT_INVALID = "That version cannot be restored: its saved definition is incomplete"
# The 409 text per refusal code; the refusal's own text (it names the workflow id) stays in the log (#17601).
_REFUSAL_MESSAGES = {
    RESTORE_RUNNING_CODE: "A restore needs an unstarted workflow; this workflow's run is running",
    RESTORE_FINISHED_CODE: "A restore needs an unstarted workflow; this workflow's run is finished",
}
_MAX_PAGE_SIZE = 200


@contextmanager
def _storage_503() -> Iterator[None]:
    """An unreachable version store is 503, never an empty list or a 404 (confirmed absence)."""
    try:
        yield
    except VersionStoreUnavailable:
        logger.exception("Workflow version store unavailable")
        raise HTTPException(status_code=503, detail=_ERR_STORE_UNAVAILABLE)


def _workflow(workflow_id: str, current_user: dict):
    """The workflow, or 404/403 (owner or admin only)."""
    from .routes import get_workflow_manager  # here: routes.py includes this router

    return find_workflow(get_workflow_manager(), workflow_id, current_user)


@router.get(
    "/workflow_versions/{workflow_id}",
    response_model=rm.WorkflowVersionListResponse,
    responses=rm.VERSION_ERRORS,
)
async def list_workflow_versions(
    workflow_id: str,
    limit: int = Query(default=QueryDefaults.DEFAULT_PAGE_SIZE, ge=1, le=_MAX_PAGE_SIZE),
    offset: int = Query(default=0, ge=0),
    current_user: dict = Depends(get_current_user),
):
    """Versions of a workflow, newest first, without their payloads."""
    workflow = _workflow(workflow_id, current_user)
    with _storage_503():
        versions: List[Dict[str, Any]] = await WorkflowVersionStore().list_versions(workflow_id, strict=True)
    return {
        "success": True,
        "workflow_id": workflow_id,
        "total": len(versions),
        "versions": versions[offset : offset + limit],
        "restorable": run_state(workflow) == "not_started",
    }


@router.get(
    "/workflow_versions/{workflow_id}/diff",
    response_model=rm.WorkflowVersionDiffResponse,
    responses=rm.VERSION_ERRORS,
)
async def diff_workflow_versions(
    workflow_id: str,
    from_version: int = Query(ge=1),
    to_version: int = Query(ge=1),
    current_user: dict = Depends(get_current_user),
):
    """Structured diff of two versions: added, removed and modified steps, plus changed fields."""
    _workflow(workflow_id, current_user)
    with _storage_503():
        diff = await WorkflowVersionStore().diff_versions(workflow_id, from_version, to_version, strict=True)
    if diff is None:
        raise HTTPException(status_code=404, detail=_ERR_VERSION_NOT_FOUND)
    return {"success": True, "workflow_id": workflow_id, "from_version": from_version, "to_version": to_version, **diff}


@router.post(
    "/workflow_versions/{workflow_id}/restore/{version}",
    response_model=rm.WorkflowVersionRestoreResponse,
    responses=rm.VERSION_RESTORE_ERRORS,
)
async def restore_workflow_version(
    workflow_id: str,
    version: int = Path(ge=1),
    current_user: dict = Depends(get_current_user),
):
    """Make a past version the workflow's definition again, as a new version.

    409 while a run is in progress (or finished): the step list is never swapped under a run. The
    body is ``{"detail": {"code", "message"}}`` (``WORKFLOW_RESTORE_RUNNING`` / ``..._FINISHED``).
    """
    # By design (#19807) the command-permission check precedes the owner lookup: a non-admin gets 403
    # whether or not the workflow exists, so the route does not reveal which workflow ids are real.
    require_command_permission(current_user)  # the snapshot carries shell commands, as create does
    workflow = _workflow(workflow_id, current_user)
    with _storage_503():
        snapshot = await WorkflowVersionStore().get_version(workflow_id, version, strict=True)
    if snapshot is None:
        raise HTTPException(status_code=404, detail=_ERR_VERSION_NOT_FOUND)
    try:
        new_version = await restore_definition(workflow, snapshot.data, version)
    except RestoreRefused as exc:
        logger.info("Workflow %s restore of version %s refused: %s", workflow_id, version, exc)
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": _REFUSAL_MESSAGES[exc.code]})
    except InvalidSnapshot:
        logger.warning("Workflow %s version %s holds an invalid snapshot", workflow_id, version, exc_info=True)
        raise HTTPException(status_code=422, detail=_ERR_SNAPSHOT_INVALID)  # the validation text stays in the log
    except VersionStoreUnavailable:
        logger.exception("Workflow version store unavailable during restore")
        raise HTTPException(status_code=503, detail=_ERR_STORE_UNAVAILABLE)
    return {"success": True, "workflow_id": workflow_id, "restored_from": version, "new_version": new_version}
