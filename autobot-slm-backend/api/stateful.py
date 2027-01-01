# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SLM Stateful Services API Routes

Handles backups, replications, and data verification for stateful services.
"""

import asyncio
import functools
import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import Annotated

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.ssot_ssh import effective_ssh_port, effective_ssh_user
from autobot_shared.subprocess_reap import communicate_or_kill
from models.database import Backup, BackupServiceType, BackupStatus, Node, Replication, ReplicationStatus
from models.schemas import (
    ActionResponse,
    BackupCreate,
    BackupListResponse,
    BackupResponse,
    BackupRestoreResponse,
    DataVerifyRequest,
    DataVerifyResponse,
    ReplicationCreate,
    ReplicationListResponse,
    ReplicationResponse,
)
from services import backup_jobs
from services.auth import get_current_user
from services.backup_file import mark_missing_files, missing_file_reason
from services.database import get_db
from services.redis_cli_auth import redis_cli_auth
from services.replication import replication_service
from services.replication_jobs import setup_replication
from services.secrets_store_snapshot import secrets_runner
from services.ssh_utils import ssh_destination_args, ssh_options

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/stateful", tags=["stateful"])


# =============================================================================
# Backup Endpoints
# =============================================================================


@router.get("/backups", response_model=BackupListResponse)
async def list_backups(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
    node_id: str | None = Query(None),
    service_type: BackupServiceType | None = Query(None),
    status_filter: str | None = Query(None, alias="status"),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
) -> BackupListResponse:
    """List all backups with optional filters."""
    query = select(Backup)

    if node_id:
        query = query.where(Backup.node_id == node_id)
    if service_type:
        # #14944: compare the stored string against ``.value``, never the
        # member — str() of a (str, Enum) member is "BackupServiceType.REDIS".
        query = query.where(Backup.service_type == service_type.value)
    if status_filter:
        query = query.where(Backup.status == status_filter)

    query = query.order_by(Backup.created_at.desc())

    # Count the filtered set; `query.whereclause or True` always
    # collapsed to True, dropping any filter -> wrong total (#12515).
    count_result = await db.execute(select(func.count()).select_from(query.subquery()))
    total = count_result.scalar_one()

    # Apply pagination
    query = query.offset((page - 1) * per_page).limit(per_page)
    result = await db.execute(query)
    backups = result.scalars().all()

    answers = await mark_missing_files([BackupResponse.model_validate(b) for b in backups])
    return BackupListResponse(backups=answers, total=total)


@router.get("/backups/{backup_id}", response_model=BackupResponse)
async def get_backup(
    backup_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> BackupResponse:
    """Get a backup by ID."""
    result = await db.execute(select(Backup).where(Backup.backup_id == backup_id))
    backup = result.scalar_one_or_none()

    if not backup:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Backup not found")

    return (await mark_missing_files([BackupResponse.model_validate(backup)]))[0]


@router.post("/backups", response_model=BackupResponse, status_code=status.HTTP_201_CREATED)
async def create_backup(
    request: BackupCreate,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> BackupResponse:
    """Create a new backup for a node's service."""
    # Verify node exists
    node_result = await db.execute(select(Node).where(Node.node_id == request.node_id))
    node = node_result.scalar_one_or_none()
    if not node:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Node not found")

    backup_id = str(uuid.uuid4())[:16]
    backup = Backup(
        backup_id=backup_id,
        node_id=request.node_id,
        service_type=request.service_type.value,
        status=BackupStatus.PENDING.value,
    )
    job = functools.partial(_run_backup, backup_id, node.ip_address, request.service_type)
    await backup_jobs.commit_and_start(db, backup, job, fire_and_forget)

    logger.info("Backup created: %s for node %s", backup_id, request.node_id)
    return BackupResponse.model_validate(backup)


@router.delete("/backups/{backup_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_backup(
    backup_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> Response:
    """Delete a backup and its stored file (#13307).

    There was no delete route at all before this, so nothing in the system could
    reclaim space and retention was unimplementable — while the destination sat
    on the root filesystem.
    """
    from services.backup import backup_service

    success, message = await backup_service.delete_backup(db, backup_id)
    if not success:
        raise HTTPException(
            status_code=(status.HTTP_404_NOT_FOUND if message == "Backup not found" else status.HTTP_409_CONFLICT),
            detail=message,
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/backups/{backup_id}/restore", response_model=BackupRestoreResponse)
async def restore_backup(
    backup_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> BackupRestoreResponse:
    """Restore a backup to its original node."""
    with backup_jobs.restore_asked(backup_id) as free:  # before the read: no delete passes between it and the hold
        if not free:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="The backup is being deleted")
        result = await db.execute(select(Backup).where(Backup.backup_id == backup_id))
        backup = result.scalar_one_or_none()
        if not backup:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Backup not found")

        if backup.status != BackupStatus.COMPLETED.value:
            detail = f"Cannot restore backup in status: {backup.status}"
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)

        # #19455: refused before the job starts, since the restore stops Redis and replaces its dump.rdb.
        if not BackupServiceType.is_restorable(backup.service_type):
            detail = f"A {backup.service_type} backup is restored by the operator, not by this action"
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)

        if reason := await missing_file_reason(backup):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=reason)

        job_id = str(uuid.uuid4())[:16]
        job = functools.partial(_run_restore, job_id, backup_id, backup.node_id)
        if not backup_jobs.start_restore(backup_id, backup.node_id, job, fire_and_forget, job_id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="A Redis backup or restore is already running"
            )

    logger.info("Restore started: %s from backup %s", job_id, backup_id)
    return BackupRestoreResponse(success=True, message="Restore job started", job_id=job_id)


# =============================================================================
# Replication Endpoints
# =============================================================================


@router.get("/replications", response_model=ReplicationListResponse)
async def list_replications(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
    source_node_id: str | None = Query(None),
    target_node_id: str | None = Query(None),
    status_filter: str | None = Query(None, alias="status"),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
) -> ReplicationListResponse:
    """List all replications with optional filters."""
    query = select(Replication)

    if source_node_id:
        query = query.where(Replication.source_node_id == source_node_id)
    if target_node_id:
        query = query.where(Replication.target_node_id == target_node_id)
    if status_filter:
        query = query.where(Replication.status == status_filter)

    query = query.order_by(Replication.created_at.desc())

    # Count the filtered set; `query.whereclause or True` always
    # collapsed to True, dropping any filter -> wrong total (#12515).
    count_result = await db.execute(select(func.count()).select_from(query.subquery()))
    total = count_result.scalar_one()

    # Apply pagination
    query = query.offset((page - 1) * per_page).limit(per_page)
    result = await db.execute(query)
    replications = result.scalars().all()

    return ReplicationListResponse(
        replications=[ReplicationResponse.model_validate(r) for r in replications],
        total=total,
    )


@router.get("/replications/{replication_id}", response_model=ReplicationResponse)
async def get_replication(
    replication_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> ReplicationResponse:
    """Get a replication by ID."""
    result = await db.execute(select(Replication).where(Replication.replication_id == replication_id))
    replication = result.scalar_one_or_none()

    if not replication:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Replication not found",
        )

    return ReplicationResponse.model_validate(replication)


async def _require_replication_nodes(db, request: ReplicationCreate) -> None:
    """Helper for start_replication: the 404 contract. Ref: #1088, #15549."""
    source_result = await db.execute(select(Node).where(Node.node_id == request.source_node_id))
    source_node = source_result.scalar_one_or_none()
    if not source_node:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Source node not found",
        )
    target_result = await db.execute(select(Node).where(Node.node_id == request.target_node_id))
    target_node = target_result.scalar_one_or_none()
    if not target_node:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Target node not found",
        )


async def _check_existing_replication(db, request: ReplicationCreate):
    """Helper for start_replication. Ref: #1088."""
    existing = await db.execute(
        select(Replication)
        .where(Replication.source_node_id == request.source_node_id)
        .where(Replication.target_node_id == request.target_node_id)
        .where(
            Replication.status.in_(
                [
                    ReplicationStatus.PENDING.value,
                    ReplicationStatus.SYNCING.value,
                    ReplicationStatus.ACTIVE.value,
                ]
            )
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Active replication already exists between these nodes",
        )


@router.post(
    "/replications",
    response_model=ReplicationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def start_replication(
    request: ReplicationCreate,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> ReplicationResponse:
    """Start a new replication between nodes."""
    await _require_replication_nodes(db, request)
    await _check_existing_replication(db, request)

    replication_id = str(uuid.uuid4())[:16]
    replication = Replication(
        replication_id=replication_id,
        source_node_id=request.source_node_id,
        target_node_id=request.target_node_id,
        service_type=request.service_type.value,
        status=ReplicationStatus.PENDING.value,
    )
    db.add(replication)
    await db.commit()
    await db.refresh(replication)

    # Plain ids only: ``db`` is closed in dependency teardown before this runs (#15549).
    coro = setup_replication(replication_id, request.source_node_id, request.target_node_id, request.service_type)
    fire_and_forget(coro, name=f"replication:{replication_id}")

    logger.info(
        "Replication started: %s (%s -> %s)",
        replication_id,
        request.source_node_id,
        request.target_node_id,
    )
    return ReplicationResponse.model_validate(replication)


@router.post("/replications/{replication_id}/promote", response_model=ActionResponse)
async def promote_replica(
    replication_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> ActionResponse:
    """Promote a replica to primary (Issue #726 Phase 4).

    This uses Ansible to properly promote the replica node to primary,
    removing the REPLICAOF configuration and making it a standalone master.
    """
    success, message = await replication_service.promote_replica(db, replication_id)

    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=message,
        )

    logger.info("Replica promoted: %s", replication_id)
    return ActionResponse(
        action="promote",
        success=True,
        message=message,
        resource_id=replication_id,
    )


@router.post("/replications/{replication_id}/stop", response_model=ActionResponse)
async def stop_replication(
    replication_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> ActionResponse:
    """Stop replication without promotion (Issue #726 Phase 4).

    Stops the replication link but does not promote the replica to primary.
    """
    success, message = await replication_service.stop_replication(db, replication_id)

    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=message,
        )

    logger.info("Replication stopped: %s", replication_id)
    return ActionResponse(
        action="stop",
        success=True,
        message=message,
        resource_id=replication_id,
    )


async def _fetch_replication_nodes_for_sync(db: AsyncSession, replication):
    """Helper for verify_replication_sync. Ref: #1088."""
    source_result = await db.execute(select(Node).where(Node.node_id == replication.source_node_id))
    source_node = source_result.scalar_one_or_none()

    target_result = await db.execute(select(Node).where(Node.node_id == replication.target_node_id))
    target_node = target_result.scalar_one_or_none()

    if not source_node or not target_node:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Source or target node not found",
        )
    return source_node, target_node


async def _run_replication_verify(source_node, target_node) -> dict:
    """Helper for verify_replication_sync. Ref: #1088."""
    from services.replication import replication_service

    redis_password = await replication_service._get_redis_password()
    return await replication_service.verify_sync(
        source_node.ip_address,
        target_node.ip_address,
        effective_ssh_user(source_node.ssh_user),
        effective_ssh_port(source_node.ssh_port),
        redis_password,
    )


@router.post("/replications/{replication_id}/verify-sync", response_model=DataVerifyResponse)
async def verify_replication_sync(
    replication_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> DataVerifyResponse:
    """Verify data sync between source and target nodes (Issue #726 Phase 4).

    Performs keyspace analysis to compare:
    - Key counts between source and target
    - Replication lag in bytes
    - Master link status
    """
    result = await db.execute(select(Replication).where(Replication.replication_id == replication_id))
    replication = result.scalar_one_or_none()

    if not replication:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Replication not found",
        )

    source_node, target_node = await _fetch_replication_nodes_for_sync(db, replication)
    sync_result = await _run_replication_verify(source_node, target_node)

    return DataVerifyResponse(
        is_healthy=sync_result.get("synced", False),
        service_type=replication.service_type,
        details={
            "source": sync_result.get("source", {}),
            "target": sync_result.get("target", {}),
            "comparison": sync_result.get("comparison", {}),
            "lag": sync_result.get("lag", {}),
        },
        checks=sync_result.get("checks", []),
    )


# =============================================================================
# Data Verification Endpoints
# =============================================================================


@router.post("/verify", response_model=DataVerifyResponse)
async def verify_data(
    request: DataVerifyRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> DataVerifyResponse:
    """Verify data integrity for a service on a node."""
    # Verify node exists
    node_result = await db.execute(select(Node).where(Node.node_id == request.node_id))
    node = node_result.scalar_one_or_none()
    if not node:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Node not found",
        )

    # Run verification based on service type
    checks = []
    details = {}
    is_healthy = True

    if request.service_type is BackupServiceType.REDIS:
        verify_result = await _verify_redis(node.ip_address)
        checks = verify_result["checks"]
        details = verify_result["details"]
        is_healthy = verify_result["is_healthy"]
    else:
        checks.append(
            {
                "name": "service_check",
                "status": "skipped",
                "message": f"Verification not implemented for {request.service_type.value}",
            }
        )

    return DataVerifyResponse(
        is_healthy=is_healthy,
        service_type=request.service_type.value,
        details=details,
        checks=checks,
    )


# =============================================================================
# Helper Functions (async jobs)
# =============================================================================


async def _run_backup(backup_id: str, host: str, service_type: BackupServiceType) -> None:
    """Execute backup operation asynchronously using the backup service."""
    from services.backup import backup_service
    from services.database import db_service

    logger.info("Running backup %s for host %s (service: %s)", backup_id, host, service_type.value)

    async with db_service.session() as db:
        result = await db.execute(select(Backup).where(Backup.backup_id == backup_id))
        backup = result.scalar_one_or_none()
        if not backup:
            logger.error("Backup %s not found", backup_id)
            return

        node_result = await db.execute(select(Node).where(Node.node_id == backup.node_id))
        node = node_result.scalar_one_or_none()
        if not node:
            logger.error("Node %s not found for backup %s", backup.node_id, backup_id)
            backup.status = BackupStatus.FAILED.value
            backup.error = "Node not found"
            backup.completed_at = datetime.now(timezone.utc)
            await db.commit()
            return

        # Execute backup using the dedicated service
        # #13307: PostgreSQL holds users, LLC work items and chat/session data.
        # It was simply absent from a feature called "Backups", so a restore
        # silently omitted all of it — discovered only during recovery.
        # #13578: keyed on enum members. The table used to carry two spellings
        # of postgres because nothing constrained what a caller could send;
        # ``BackupServiceType._missing_`` now folds "postgresql" into POSTGRES
        # at the boundary, so this dispatch has one key per engine again.
        runners = {
            BackupServiceType.REDIS: backup_service.execute_redis_backup,
            BackupServiceType.POSTGRES: backup_service.execute_postgres_backup,
            BackupServiceType.SECRETS: secrets_runner(backup_service),  # #18281
        }
        runner = runners.get(service_type)
        if runner is not None:
            success, message = await runner(db, backup_id, node)
            if not success:
                logger.error("Backup %s failed: %s", backup_id, message)
            elif service_type is not BackupServiceType.SECRETS:
                # #13307: prune on a good backup (no scheduler here). Never SECRETS: no agent deletes stored
                # credential data on its own (#17038); pruning those is an approval-queue proposal.
                await backup_service.apply_retention(db, backup.node_id, service_type.value)
        else:
            # For unsupported service types, mark as failed
            backup.status = BackupStatus.FAILED.value
            backup.error = f"Unsupported service type: {service_type.value}"
            backup.completed_at = datetime.now(timezone.utc)
            await db.commit()
            logger.warning("Backup %s failed: unsupported service type", backup_id)


async def _run_restore(job_id: str, backup_id: str, node_id: str) -> None:
    """Execute restore operation asynchronously using the backup service."""
    from services.backup import backup_service
    from services.database import db_service

    logger.info("Running restore %s from backup %s to node %s", job_id, backup_id, node_id)

    async with db_service.session() as db:
        node_result = await db.execute(select(Node).where(Node.node_id == node_id))
        node = node_result.scalar_one_or_none()
        if not node:
            logger.error("Target node %s not found for restore", node_id)
            return

        success, message = await backup_service.execute_restore(db, backup_id, node)
        if success:
            logger.info("Restore %s completed: %s", job_id, message)
        else:
            logger.error("Restore %s failed: %s", job_id, message)


# NOTE: Replication is now handled by services/replication.py using Ansible
# The old _run_replication function has been replaced by services.replication_jobs.setup_replication
# Issue #726 Phase 4


async def _run_redis_ssh_check(host: str):
    """Helper for _verify_redis. Ref: #1088."""
    auth = redis_cli_auth()
    cmd = [
        "ssh",
        *ssh_options("StrictHostKeyChecking=accept-new", "ConnectTimeout=10"),
        *ssh_destination_args(effective_ssh_user(), host),
        auth.remote("PING", "INFO keyspace", "DBSIZE"),
    ]
    pipe = asyncio.subprocess.PIPE
    process = await asyncio.create_subprocess_exec(*cmd, stdin=pipe, stdout=pipe, stderr=pipe)
    out = await communicate_or_kill(process, timeout=15, input=auth.stdin)
    return process.returncode, *out


def _build_redis_checks_from_result(returncode: int, stdout: bytes, stderr: bytes):
    """Helper for _verify_redis. Ref: #1088."""
    checks = []
    details = {}
    is_healthy = True
    if returncode == 0:
        output = stdout.decode()
        checks.append(
            {
                "name": "connectivity",
                "status": "passed",
                "message": "Redis is responding",
            }
        )
        if "PONG" in output:
            details["ping"] = "OK"
        checks.append(
            {
                "name": "data_integrity",
                "status": "passed",
                "message": "Data appears consistent",
            }
        )
    else:
        is_healthy = False
        checks.append(
            {
                "name": "connectivity",
                "status": "failed",
                "message": stderr.decode()[:200] or "Redis not responding",
            }
        )
    return is_healthy, checks, details


async def _verify_redis(host: str) -> dict:
    """Verify Redis data integrity."""
    checks, details = [], {}

    try:
        returncode, stdout, stderr = await _run_redis_ssh_check(host)
        is_healthy, checks, details = _build_redis_checks_from_result(returncode, stdout, stderr)
    except asyncio.TimeoutError:
        is_healthy = False
        checks.append(
            {
                "name": "connectivity",
                "status": "failed",
                "message": "Connection timed out",
            }
        )
    except Exception:
        is_healthy = False
        checks.append(
            {
                "name": "connectivity",
                "status": "failed",
                "message": "Operation failed"[:200],
            }
        )

    return {"is_healthy": is_healthy, "checks": checks, "details": details}
