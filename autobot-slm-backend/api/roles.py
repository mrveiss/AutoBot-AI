# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Roles API Routes (Issue #779, #1129, #1243).

CRUD endpoints for role definitions, fleet health status, role migration,
and post-sync action badges (build, restart, schema).
"""

import asyncio
import logging
import re
from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import Annotated

from api._post_sync_plan import ordered_post_sync_plan
from api._role_procedure_vars import role_procedure_extra_vars
from autobot_shared.subprocess_reap import communicate_or_kill
from models.database import Node, NodeRole, Role, RoleStatus, SyncType
from services.auth import get_current_user, get_current_user_or_registry_service
from services.database import get_db
from services.role_nodes import RoleNodeHealth, get_role_owners, get_roles_with_nodes_down, with_nodes_down
from services.role_registry import MULTI_NODE_ROLES, get_role_definitions, list_roles
from services.service_restart import build_service_ssh_base_cmd, build_service_ssh_cmd, run_systemctl_over_ssh

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/roles", tags=["roles"])


class RoleDefinitionResponse(BaseModel):
    """Role response schema."""

    name: str
    display_name: str | None = None
    sync_type: str | None = None
    source_paths: list
    target_path: str
    systemd_service: list[str] | None = None
    auto_restart: bool
    health_check_port: int | None = None
    health_check_path: str | None = None
    pre_sync_cmd: str | None = None
    post_sync_cmd: str | None = None
    required: bool = False
    degraded_without: list = Field(default_factory=list)
    ansible_playbook: str | None = None

    model_config = ConfigDict(from_attributes=True)


class RoleDefinitionCreate(BaseModel):
    """Role creation schema."""

    name: str = Field(..., min_length=1, max_length=50)
    display_name: str | None = None
    sync_type: str = SyncType.COMPONENT.value
    source_paths: list = Field(default_factory=list)
    target_path: str = Field(..., min_length=1)
    systemd_service: list[str] | None = None
    auto_restart: bool = False
    health_check_port: int | None = None
    health_check_path: str | None = None
    pre_sync_cmd: str | None = None
    post_sync_cmd: str | None = None
    required: bool = False
    degraded_without: list = Field(default_factory=list)
    ansible_playbook: str | None = None


class RoleDefinitionUpdate(BaseModel):
    """Role update schema."""

    display_name: str | None = None
    sync_type: str | None = None
    source_paths: list | None = None
    target_path: str | None = None
    systemd_service: list[str] | None = None
    auto_restart: bool | None = None
    health_check_port: int | None = None
    health_check_path: str | None = None
    pre_sync_cmd: str | None = None
    post_sync_cmd: str | None = None
    required: bool | None = None
    degraded_without: list | None = None
    ansible_playbook: str | None = None


class MigrateRequest(BaseModel):
    """Role migration request schema."""

    target_node_id: str = Field(..., min_length=1)


class FleetHealthResponse(BaseModel):
    """Fleet health status response."""

    health: str  # healthy | degraded | critical
    required_down: List[str]
    optional_down: List[str]
    detail: str
    roles_with_nodes_down: List[RoleNodeHealth] = []  # #19706: multi-node roles


# ---- Post-sync action models (Issue #1243) ----


class PostSyncAction(BaseModel):
    """Single post-sync action for a node role."""

    role_name: str
    display_name: str
    category: str  # build | restart | schema | install | optional
    label: str
    command: str | None = None
    systemd_service: str | None = None


class NodeActionsResponse(BaseModel):
    """All post-sync actions available for a node."""

    node_id: str
    actions: List[PostSyncAction]


class ExecuteActionRequest(BaseModel):
    """Request to execute a post-sync action."""

    role_name: str = Field(..., min_length=1)
    category: str = Field(..., min_length=1)


_SSH_ACTION_TIMEOUT_S = 120.0  # kept as-is: unifying the restart timeouts is the owner decision on #17455
_ROLES_LIST_TIMEOUT = 10.0  # seconds; guards against slow DB / detection hangs (#11360)


@router.get("", response_model=List[RoleDefinitionResponse])
async def get_roles(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> List[RoleDefinitionResponse]:
    """List all role definitions."""
    try:
        roles = await asyncio.wait_for(list_roles(db), timeout=_ROLES_LIST_TIMEOUT)
    except asyncio.TimeoutError:
        logger.warning("GET /roles timed out after %.0fs (#11360)", _ROLES_LIST_TIMEOUT)
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Role listing timed out — DB may be under heavy load",
        )
    return [RoleDefinitionResponse.model_validate(r) for r in roles]


@router.get("/definitions")
async def get_definitions_for_agents() -> List[dict]:
    """
    Get lightweight role definitions for agents.

    No authentication required - agents use this to know what to detect.
    """
    return await get_role_definitions()


@router.get("/owners")
async def get_role_owners_endpoint(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user_or_registry_service)],
) -> dict:
    """Role -> node ids, and which roles may hold several (#1389, #19706); the internal key too (#23533)."""
    return {"owners": await get_role_owners(db), "multi_node_roles": sorted(MULTI_NODE_ROLES)}


@router.get("/fleet-health", response_model=FleetHealthResponse)
async def get_fleet_health(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> FleetHealthResponse:
    """
    Compute fleet health status based on required vs optional role availability.

    Returns Critical if any required role has no active node,
    Degraded if all required roles are up but optional roles are down,
    Healthy if all required roles are active.
    Issue #1129.
    """
    roles_result = await db.execute(select(Role))
    all_roles = list(roles_result.scalars().all())

    active_roles = await _get_active_role_names(db)
    return with_nodes_down(_classify_fleet_health(all_roles, active_roles), await get_roles_with_nodes_down(db))


async def _get_active_role_names(db: AsyncSession) -> set:
    """Return role names that are active in the fleet (#11360).

    A role counts as active when EITHER:
    - It has an ACTIVE NodeRole row on any node, OR
    - It is listed in Node.roles for an ONLINE self-managed node (these nodes
      are heartbeated locally and confirmed up, so their assigned roles are
      available even before a code-sync run creates ACTIVE NodeRole rows).
    """
    from services.compose_fleet import _SELF_MANAGED_NODE_IDS

    active: set[str] = set()

    nr_result = await db.execute(
        select(NodeRole.role_name).where(NodeRole.status == RoleStatus.ACTIVE.value).distinct()
    )
    active.update(nr_result.scalars().all())

    if _SELF_MANAGED_NODE_IDS:
        node_result = await db.execute(
            select(Node.roles).where(
                Node.node_id.in_(_SELF_MANAGED_NODE_IDS),
                Node.status == "online",
            )
        )
        for (roles,) in node_result.all():
            if roles:
                active.update(roles)

    return active


def _classify_fleet_health(all_roles: list, active_role_names: set) -> FleetHealthResponse:
    """Classify fleet health from role list and set of active role names."""
    required_down = []
    optional_down = []
    for role in all_roles:
        if role.name not in active_role_names:
            if role.required:
                required_down.append(role.name)
            else:
                optional_down.append(role.name)

    if required_down:
        detail = f"Critical: required roles offline: {', '.join(required_down)}"
        return FleetHealthResponse(
            health="critical",
            required_down=required_down,
            optional_down=optional_down,
            detail=detail,
        )
    if optional_down:
        detail = f"Degraded: optional roles offline: {', '.join(optional_down)}"
        return FleetHealthResponse(
            health="degraded",
            required_down=[],
            optional_down=optional_down,
            detail=detail,
        )
    return FleetHealthResponse(health="healthy", required_down=[], optional_down=[], detail="All roles active")


@router.get("/{role_name}", response_model=RoleDefinitionResponse)
async def get_role_by_name(
    role_name: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> RoleDefinitionResponse:
    """Get a specific role by name."""
    result = await db.execute(select(Role).where(Role.name == role_name))
    role = result.scalar_one_or_none()

    if not role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Role not found: {role_name}",
        )

    return RoleDefinitionResponse.model_validate(role)


@router.post("", response_model=RoleDefinitionResponse)
async def create_role(
    role_data: RoleDefinitionCreate,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> RoleDefinitionResponse:
    """Create a new role definition."""
    result = await db.execute(select(Role).where(Role.name == role_data.name))
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Role already exists: {role_data.name}",
        )

    role = Role(**role_data.model_dump())
    db.add(role)
    await db.commit()
    await db.refresh(role)

    logger.info("Created role: %s", role.name)
    return RoleDefinitionResponse.model_validate(role)


@router.put("/{role_name}", response_model=RoleDefinitionResponse)
async def update_role(
    role_name: str,
    role_data: RoleDefinitionUpdate,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> RoleDefinitionResponse:
    """Update a role definition."""
    result = await db.execute(select(Role).where(Role.name == role_name))
    role = result.scalar_one_or_none()

    if not role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Role not found: {role_name}",
        )

    for field, value in role_data.model_dump(exclude_unset=True).items():
        setattr(role, field, value)

    await db.commit()
    await db.refresh(role)

    logger.info("Updated role: %s", role.name)
    return RoleDefinitionResponse.model_validate(role)


@router.delete("/{role_name}")
async def delete_role(
    role_name: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> dict:
    """Delete a role definition."""
    result = await db.execute(select(Role).where(Role.name == role_name))
    role = result.scalar_one_or_none()

    if not role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Role not found: {role_name}",
        )

    await db.delete(role)
    await db.commit()

    logger.info("Deleted role: %s", role_name)
    return {"success": True, "message": f"Role '{role_name}' deleted"}


@router.post("/{role_name}/migrate")
async def migrate_role(
    role_name: str,
    migrate_req: MigrateRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> dict:
    """
    Migrate a role to a target node by running its Ansible playbook.

    Looks up the role's ansible_playbook, then executes it limited to
    the target node. Returns execution output.
    Issue #1129 Phase 4.
    """
    result = await db.execute(select(Role).where(Role.name == role_name))
    role = result.scalar_one_or_none()
    if not role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Role not found: {role_name}",
        )
    if not role.ansible_playbook:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Role '{role_name}' has no ansible_playbook configured",
        )
    result = await run_role_full_procedure(role, migrate_req.target_node_id)
    if result.get("error") == "playbook_not_found":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Ansible playbook not found",
        )
    if result.get("error") == "execution_error":
        # #12096 review: run_role_full_procedure never raises — an infra failure
        # (git update, secrets fetch, ...) before ansible even started surfaces
        # here as a handled 500, not an unhandled trace. The raw exception text
        # stays server-side (logged in run_role_full_procedure) — never in the
        # client-facing detail (codeql[py/stack-trace-exposure]).
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Role migration failed to execute — see server logs",
        )
    return result


async def run_role_full_procedure(role: Role, target_node_id: str) -> dict:
    """Run *role*'s COMPLETE ansible procedure against *target_node_id* (#12083).

    Canonical entrypoint for a role's full deploy — code + deps + env/systemd
    render + build + schema migrate + restart + health — via its ansible
    playbook. Shared by BOTH the interactive per-role Migrate/Redeploy endpoint
    (this module) and update-all's co-located managed-role pass
    (api/code_sync.py _resolve_colocated_managed_services) so the two paths can
    never drift apart (#11820 design: "per-role update runs ALL procedures").

    Never raises: a missing playbook surfaces as success=False with
    error="playbook_not_found" (or error="no_playbook" when the role has none
    configured) so callers choose their own handling — an HTTP 422 for the
    interactive endpoint above, or a logged skip for update-all's fail-safe
    per-role loop. #12096 review: execute_playbook() runs pre-flight steps
    (_update_code_source, fetch_deploy_secrets) BEFORE its own try/except, so
    infra failures there can still propagate past a narrower `except
    FileNotFoundError` — the whole call is wrapped so ANY exception becomes
    success=False, error="execution_error" instead of an unhandled trace.
    """
    if not role.ansible_playbook:
        return _role_procedure_result(role, target_node_id, success=False, error="no_playbook")

    from services.playbook_executor import PlaybookExecutor

    executor = PlaybookExecutor()
    logger.info(
        "Running full role procedure: %s -> %s via %s",
        role.name,
        target_node_id,
        role.ansible_playbook,
    )
    try:
        result = await executor.execute_playbook(
            playbook_name=role.ansible_playbook,
            # deploy_role.yml needs `role_name` (not `deploy_role` alone, #11782); the
            # slm-agent playbook also gets slm_agent_run_common=false (#19040).
            limit=[target_node_id],
            extra_vars=role_procedure_extra_vars(role, target_node_id),
        )
    except FileNotFoundError as exc:
        logger.exception("Playbook not found: %s", role.ansible_playbook)
        return _role_procedure_result(role, target_node_id, success=False, error="playbook_not_found", output=str(exc))
    except Exception as exc:
        logger.exception("Full role procedure %s -> %s failed before completion: %s", role.name, target_node_id, exc)
        return _role_procedure_result(role, target_node_id, success=False, error="execution_error", output=str(exc))

    logger.info(
        "Full role procedure %s -> %s: success=%s",
        role.name,
        target_node_id,
        result["success"],
    )
    return _role_procedure_result(
        role,
        target_node_id,
        success=result["success"],
        output=result["output"],
        returncode=result["returncode"],
    )


def _role_procedure_result(
    role: Role,
    target_node_id: str,
    *,
    success: bool,
    error: str | None = None,
    output: str = "",
    returncode: int = -1,
) -> dict:
    """Build the standard run_role_full_procedure() return shape."""
    result = {
        "success": success,
        "role": role.name,
        "target_node_id": target_node_id,
        "playbook": role.ansible_playbook,
        "output": output,
        "returncode": returncode,
    }
    if error:
        result["error"] = error
    return result


# =========================================================================
# Post-Sync Action Badges  (Issue #1243)
# =========================================================================

# Patterns to classify post_sync_cmd segments
_BUILD_PATTERNS = re.compile(r"npm run build|webpack|vite build|build-publish-slm-frontend", re.IGNORECASE)
_SCHEMA_PATTERNS = re.compile(r"alembic upgrade|migrate|db upgrade", re.IGNORECASE)
_INSTALL_PATTERNS = re.compile(r"pip install|npm install|yarn install", re.IGNORECASE)


def _classify_post_sync(role: Role) -> List[PostSyncAction]:
    """Parse a role's post_sync_cmd into categorised actions."""
    actions: List[PostSyncAction] = []
    cmd = role.post_sync_cmd or ""
    display = role.display_name or role.name

    if _SCHEMA_PATTERNS.search(cmd):
        actions.append(
            PostSyncAction(
                role_name=role.name,
                display_name=display,
                category="schema",
                label=f"Run migrations ({display})",
                command=cmd,
            )
        )

    if _BUILD_PATTERNS.search(cmd):
        actions.append(
            PostSyncAction(
                role_name=role.name,
                display_name=display,
                category="build",
                label=f"Build ({display})",
                command=cmd,
            )
        )

    if _INSTALL_PATTERNS.search(cmd) and not actions:
        actions.append(
            PostSyncAction(
                role_name=role.name,
                display_name=display,
                category="install",
                label=f"Install deps ({display})",
                command=cmd,
            )
        )

    if role.systemd_service and role.auto_restart:  # #16025: a role can own >1 unit; restart all of them
        actions.append(
            PostSyncAction(
                role_name=role.name,
                display_name=display,
                category="restart",
                label=f"Restart {' '.join(role.systemd_service)}",
                systemd_service=" ".join(role.systemd_service),
            )
        )

    return actions


@router.get(
    "/node-actions/{node_id}",
    response_model=NodeActionsResponse,
)
async def get_node_actions(
    node_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> NodeActionsResponse:
    """Return post-sync actions for a node based on its roles.

    Issue #1243 — surfaces build, schema, install, and restart
    actions in the per-node orchestration view.
    """
    nr_result = await db.execute(
        select(NodeRole.role_name).where(
            NodeRole.node_id == node_id,
            NodeRole.status == RoleStatus.ACTIVE.value,
        )
    )
    role_names = set(nr_result.scalars().all())

    if not role_names:
        return NodeActionsResponse(node_id=node_id, actions=[])

    roles_result = await db.execute(select(Role).where(Role.name.in_(role_names)))
    node_roles = list(roles_result.scalars().all())

    actions = [action for role in node_roles for action in _classify_post_sync(role)]
    return NodeActionsResponse(node_id=node_id, actions=ordered_post_sync_plan(actions))


async def _resolve_node_and_role(
    db: AsyncSession,
    node_id: str,
    role_name: str,
) -> tuple:
    """Look up Node and Role or raise 404. Issue #1243 helper."""
    node_res = await db.execute(select(Node).where(Node.node_id == node_id))
    node = node_res.scalar_one_or_none()
    if not node:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Node not found: {node_id}",
        )
    role_res = await db.execute(select(Role).where(Role.name == role_name))
    role = role_res.scalar_one_or_none()
    if not role:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Role not found: {role_name}",
        )
    return node, role


@router.post("/node-actions/{node_id}/execute")
async def execute_node_action(
    node_id: str,
    req: ExecuteActionRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[dict, Depends(get_current_user)],
) -> dict:
    """Execute a post-sync action on a node via SSH.

    Issue #1243 — one-click execution of build / schema / restart
    actions from the per-node orchestration view.
    """
    node, role = await _resolve_node_and_role(db, node_id, req.role_name)

    if req.category == "restart":
        if not role.systemd_service:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Role has no systemd_service",
            )
        success, output = await _reported(
            _restart_over_ssh(build_service_ssh_base_cmd(node), role.systemd_service)
        )  # #16025: >1 unit, one call
    else:
        cmd = role.post_sync_cmd
        if not cmd:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Role has no post_sync_cmd",
            )
        success, output = await _run_ssh_cmd(node, cmd)

    logger.info("Executed %s action for role %s on %s: success=%s", req.category, req.role_name, node_id, success)
    return {
        "success": success,
        "node_id": node_id,
        "role_name": req.role_name,
        "category": req.category,
        "output": output,
    }


async def _run_ssh_cmd(node: Node, remote_cmd: str) -> tuple:
    """Run a command on a node via SSH. Returns (success, output)."""
    return await _reported(_spawn_ssh(build_service_ssh_cmd(node, remote_cmd)))


async def _spawn_ssh(ssh_cmd: list) -> tuple:
    """Run *ssh_cmd*; returns (returncode, stdout, stderr)."""
    process = await asyncio.create_subprocess_exec(
        *ssh_cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    out = await communicate_or_kill(process, timeout=_SSH_ACTION_TIMEOUT_S)
    return process.returncode, *out


async def _restart_over_ssh(ssh_base_cmd: list, units: List[str]) -> tuple:
    """Restart *units* in one `sudo -n systemctl` call; returns (returncode, stdout, stderr)."""
    done = await run_systemctl_over_ssh(
        ssh_base_cmd, "restart", units, use_noninteractive_sudo=True, timeout=_SSH_ACTION_TIMEOUT_S
    )
    return done.returncode, done.stdout, done.stderr


async def _reported(call) -> tuple:
    """Await *call* (an ssh run) and report it to the user as (success, output capped at 2000)."""
    try:
        returncode, stdout, stderr = await call
        combined = stdout.decode("utf-8", errors="replace") + stderr.decode("utf-8", errors="replace")
        return returncode == 0, combined[:2000]
    except asyncio.TimeoutError:
        return False, f"Timeout after {_SSH_ACTION_TIMEOUT_S:g} seconds"
    except Exception as e:
        logger.exception("SSH command error: %s", e)
        return False, getattr(e, "operator_message", "Error: SSH command failed")
