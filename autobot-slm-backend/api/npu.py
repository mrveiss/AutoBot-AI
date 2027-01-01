# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
NPU Worker API Routes (Issue #255 - NPU Fleet Integration).

Endpoints for managing NPU worker nodes and load balancing.
"""

import asyncio
import logging

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import Annotated

from autobot_shared.security.failure_description import describe_failure
from autobot_shared.service_url import service_url
from autobot_shared.ssot_config import config as _ssot_config
from autobot_shared.time_utils import utc_timestamp
from models.database import Node, Setting
from models.npu_schemas import (
    NPUCapabilities,
    NPUDetectionRequest,
    NPUDetectionResponse,
    NPUFleetMetricsResponse,
    NPULoadBalancingConfig,
    NPUNodeListResponse,
    NPUNodeStatusResponse,
    NPURoleAssignResponse,
    NPUWorkerConfig,
    NPUWorkerConfigResponse,
    NPUWorkerMetrics,
)
from services.auth import get_current_user
from services.database import get_db
from services.npu_worker_figures import detected_worker, fleet_metrics, worker_metrics

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/npu", tags=["npu"])

# Settings keys for NPU configuration
NPU_LB_STRATEGY_KEY = "npu_load_balancing_strategy"
NPU_MODEL_AFFINITY_KEY = "npu_model_affinity"


async def _get_npu_nodes(db: AsyncSession) -> list:
    """Get all nodes with npu-worker role."""
    result = await db.execute(select(Node))
    all_nodes = result.scalars().all()
    return [n for n in all_nodes if n.roles and "npu-worker" in n.roles]


async def _update_npu_data(db: AsyncSession, node: Node, updates: dict) -> None:
    """Merge updates into node.extra_data['npu'] and commit (Issue #813).

    The column gets a new dict: SQLAlchemy does not see a change inside the one it loaded.
    """
    extra = node.extra_data or {}
    node.extra_data = {**extra, "npu": {**(extra.get("npu") or {}), **updates}}
    await db.commit()


async def _ask_worker(ip_address: str) -> tuple[dict | None, str]:
    """The worker's ``/health`` answer, or None and the reason (Issue #813, #24126)."""
    port = _ssot_config.port.npu
    try:
        async with httpx.AsyncClient(timeout=_ssot_config.timeout.health_check) as client:
            resp = await client.get(service_url(ip_address, port, path="/health"))
        answer = resp.json() if resp.status_code == status.HTTP_200_OK else None
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        logger.debug("NPU worker at %s:%s gave no answer: %s", ip_address, port, describe_failure(exc))
        return None, f"The NPU worker does not answer on port {port}."
    except ValueError:
        return None, "The NPU worker's answer could not be read."
    if resp.status_code != status.HTTP_200_OK:
        return None, f"The NPU worker answered with status {resp.status_code}."
    return (answer, "") if isinstance(answer, dict) else (None, "The NPU worker's answer could not be read.")


async def _detect_worker(db: AsyncSession, node: Node) -> tuple[NPUCapabilities | None, str]:
    """Ask the node's worker and keep what it said on the node; the reason when it gave no answer."""
    answer, reason = await _ask_worker(node.ip_address)
    if answer is None:
        found = {"detection_status": "failed", "capabilities": None, "loaded_models": [], "queue_depth": None}
    else:
        found = {"detection_status": "detected", **detected_worker(answer)}
    await db.refresh(node, ["extra_data"])  # a heartbeat may have written the column while the worker was asked
    await _update_npu_data(db, node, {**found, "detection_error": reason or None, "last_health_check": utc_timestamp()})
    logger.info("NPU detection for %s: %s", node.node_id, reason or "success")
    capabilities = found["capabilities"]
    return (NPUCapabilities(**capabilities) if capabilities else None), reason


async def _get_node_npu_status(node: Node) -> NPUNodeStatusResponse:
    """Build NPU status response for a node."""
    npu_data = (node.extra_data or {}).get("npu") or {}
    detection_status = npu_data.get("detection_status", "pending")
    # Only what the detection of #24126 stored: an older record has 0 for whatever the worker did not send.
    found = npu_data if detection_status == "detected" else {}
    capabilities = found.get("capabilities")

    return NPUNodeStatusResponse(
        node_id=node.node_id,
        capabilities=NPUCapabilities(**capabilities) if capabilities else None,
        loaded_models=found.get("loaded_models", []),
        queue_depth=found.get("queue_depth"),
        last_health_check=npu_data.get("last_health_check"),
        detection_status="detected" if detection_status == "completed" else detection_status,
        detection_error=npu_data.get("detection_error"),
    )


@router.get("/nodes", response_model=NPUNodeListResponse)
async def list_npu_nodes(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> NPUNodeListResponse:
    """
    List all nodes with NPU worker role.

    Returns nodes that have the 'npu-worker' role assigned,
    along with their NPU capabilities and status.
    """
    npu_nodes = await _get_npu_nodes(db)

    nodes_status = []
    for node in npu_nodes:
        node_status = await _get_node_npu_status(node)
        nodes_status.append(node_status)

    return NPUNodeListResponse(
        nodes=nodes_status,
        total=len(nodes_status),
    )


@router.get("/nodes/{node_id}/status", response_model=NPUNodeStatusResponse)
async def get_npu_node_status(
    node_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> NPUNodeStatusResponse:
    """
    Get NPU status for a specific node.

    Returns detailed NPU capabilities, loaded models, and health status.
    """
    result = await db.execute(select(Node).where(Node.node_id == node_id))
    node = result.scalar_one_or_none()

    if not node:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Node not found",
        )

    if not node.roles or "npu-worker" not in node.roles:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Node does not have npu-worker role",
        )

    return await _get_node_npu_status(node)


@router.post("/nodes/{node_id}/detect", response_model=NPUDetectionResponse)
async def trigger_npu_detection(
    node_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
    request: NPUDetectionRequest | None = None,
) -> NPUDetectionResponse:
    """
    Trigger NPU capability detection for a node.

    This queries the NPU worker service on the node to detect
    available hardware, models, and capabilities.
    """
    result = await db.execute(select(Node).where(Node.node_id == node_id))
    node = result.scalar_one_or_none()

    if not node:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Node not found",
        )

    if not node.roles or "npu-worker" not in node.roles:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Node does not have npu-worker role",
        )

    capabilities, error_msg = await _detect_worker(db, node)

    return NPUDetectionResponse(
        success=capabilities is not None,
        message="NPU detection completed." if capabilities else error_msg,
        node_id=node_id,
        capabilities=capabilities,
    )


@router.get("/load-balancing", response_model=NPULoadBalancingConfig)
async def get_load_balancing_config(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> NPULoadBalancingConfig:
    """
    Get NPU load balancing configuration.

    Returns the current load balancing strategy and model affinity settings.
    """
    import json

    # Get strategy
    strategy_result = await db.execute(select(Setting).where(Setting.key == NPU_LB_STRATEGY_KEY))
    strategy_setting = strategy_result.scalar_one_or_none()
    strategy = strategy_setting.value if strategy_setting else "round-robin"

    # Get model affinity
    affinity_result = await db.execute(select(Setting).where(Setting.key == NPU_MODEL_AFFINITY_KEY))
    affinity_setting = affinity_result.scalar_one_or_none()
    model_affinity = {}
    if affinity_setting and affinity_setting.value:
        try:
            model_affinity = json.loads(affinity_setting.value)
        except json.JSONDecodeError:
            logger.warning("Invalid model affinity JSON, using empty dict")

    return NPULoadBalancingConfig(
        strategy=strategy,
        model_affinity=model_affinity,
    )


@router.post("/load-balancing", response_model=NPULoadBalancingConfig)
async def update_load_balancing_config(
    config: NPULoadBalancingConfig,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> NPULoadBalancingConfig:
    """
    Update NPU load balancing configuration.

    Sets the load balancing strategy and model affinity mappings.
    """
    import json

    # Validate strategy
    valid_strategies = ["round-robin", "least-loaded", "model-affinity"]
    if config.strategy not in valid_strategies:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid strategy. Must be one of: {valid_strategies}",
        )

    # Update or create strategy setting
    strategy_result = await db.execute(select(Setting).where(Setting.key == NPU_LB_STRATEGY_KEY))
    strategy_setting = strategy_result.scalar_one_or_none()

    if strategy_setting:
        strategy_setting.value = config.strategy
    else:
        strategy_setting = Setting(
            key=NPU_LB_STRATEGY_KEY,
            value=config.strategy,
            value_type="string",
            description="NPU load balancing strategy",
        )
        db.add(strategy_setting)

    # Update or create model affinity setting
    affinity_result = await db.execute(select(Setting).where(Setting.key == NPU_MODEL_AFFINITY_KEY))
    affinity_setting = affinity_result.scalar_one_or_none()

    affinity_json = json.dumps(config.model_affinity)
    if affinity_setting:
        affinity_setting.value = affinity_json
    else:
        affinity_setting = Setting(
            key=NPU_MODEL_AFFINITY_KEY,
            value=affinity_json,
            value_type="json",
            description="NPU model affinity mappings",
        )
        db.add(affinity_setting)

    await db.commit()

    logger.info("NPU load balancing config updated: strategy=%s", config.strategy)

    return config


@router.post(
    "/nodes/{node_id}/assign-role",
    response_model=NPURoleAssignResponse,
)
async def assign_npu_role(
    node_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> NPURoleAssignResponse:
    """
    Assign the npu-worker role to a node.

    This adds the npu-worker role and triggers capability detection.
    """
    result = await db.execute(select(Node).where(Node.node_id == node_id))
    node = result.scalar_one_or_none()

    if not node:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Node not found",
        )

    # Check if already has role
    current_roles = node.roles or []
    if "npu-worker" in current_roles:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Node already has npu-worker role",
        )

    # Add the role
    node.roles = current_roles + ["npu-worker"]

    node.extra_data = {**(node.extra_data or {}), "npu": {"detection_status": "pending"}}

    await db.commit()

    logger.info("NPU role assigned to node %s", node_id)
    _capabilities, reason = await _detect_worker(db, node)

    return NPURoleAssignResponse(
        success=True,
        message=" ".join(filter(None, ("NPU worker role assigned.", reason))),
        node_id=node_id,
        detection_triggered=True,
    )


@router.delete("/nodes/{node_id}/role")
async def remove_npu_role(
    node_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> dict:
    """
    Remove the npu-worker role from a node.

    This removes the role and clears NPU-specific data.
    """
    result = await db.execute(select(Node).where(Node.node_id == node_id))
    node = result.scalar_one_or_none()

    if not node:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Node not found",
        )

    # Check if has role
    current_roles = node.roles or []
    if "npu-worker" not in current_roles:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Node does not have npu-worker role",
        )

    # Remove the role
    node.roles = [r for r in current_roles if r != "npu-worker"]

    # Clear NPU data from extra_data
    node.extra_data = {key: value for key, value in (node.extra_data or {}).items() if key != "npu"} or None

    await db.commit()

    logger.info("NPU role removed from node %s", node_id)

    return {
        "success": True,
        "message": "NPU worker role removed",
        "node_id": node_id,
    }


# --- Metrics & Configuration Endpoints (Issue #590) ---


async def _node_metrics(node: Node) -> NPUWorkerMetrics:
    """What the node's worker measures now (Issue #590)."""
    answer, _reason = await _ask_worker(node.ip_address)
    return worker_metrics(node.node_id, answer)


@router.get("/metrics", response_model=NPUFleetMetricsResponse)
async def get_fleet_metrics(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> NPUFleetMetricsResponse:
    """
    Get aggregate performance metrics for all NPU workers.

    Queries live health data from each NPU worker and returns
    fleet-wide aggregated metrics (Issue #590).
    """
    npu_nodes = await _get_npu_nodes(db)
    return fleet_metrics(list(await asyncio.gather(*(_node_metrics(node) for node in npu_nodes))))


@router.get("/nodes/{node_id}/metrics", response_model=NPUWorkerMetrics)
async def get_node_metrics(
    node_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> NPUWorkerMetrics:
    """
    Get live performance metrics for a specific NPU worker (Issue #590).
    """
    result = await db.execute(select(Node).where(Node.node_id == node_id))
    node = result.scalar_one_or_none()

    if not node:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Node not found")
    if not node.roles or "npu-worker" not in node.roles:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Node does not have npu-worker role",
        )

    return await _node_metrics(node)


@router.get("/nodes/{node_id}/config", response_model=NPUWorkerConfig)
async def get_worker_config(
    node_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> NPUWorkerConfig:
    """Get worker-level configuration (priority, weight, models) (Issue #590)."""
    result = await db.execute(select(Node).where(Node.node_id == node_id))
    node = result.scalar_one_or_none()

    if not node:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Node not found")
    if not node.roles or "npu-worker" not in node.roles:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Node does not have npu-worker role",
        )

    npu_data = (node.extra_data or {}).get("npu") or {}
    return NPUWorkerConfig(**npu_data.get("config", {}))


@router.put(
    "/nodes/{node_id}/config",
    response_model=NPUWorkerConfigResponse,
)
async def update_worker_config(
    node_id: str,
    config: NPUWorkerConfig,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> NPUWorkerConfigResponse:
    """Update worker-level configuration (Issue #590)."""
    valid_actions = ["retry", "failover", "skip", "alert"]
    if config.failure_action not in valid_actions:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid failure_action. Must be one of: {valid_actions}",
        )

    result = await db.execute(select(Node).where(Node.node_id == node_id))
    node = result.scalar_one_or_none()

    if not node:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Node not found")
    if not node.roles or "npu-worker" not in node.roles:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Node does not have npu-worker role",
        )

    await _update_npu_data(db, node, {"config": config.model_dump()})

    logger.info("NPU worker config updated for %s", node_id)

    return NPUWorkerConfigResponse(
        success=True,
        message="Worker configuration updated",
        node_id=node_id,
        config=config,
    )
