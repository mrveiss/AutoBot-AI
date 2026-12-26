# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SLM Infrastructure API Routes

Issue #786: Endpoints that run infrastructure setup playbooks (database, monitoring, other).
"""

import asyncio
import logging
import os
import uuid
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from typing_extensions import Annotated

from api.infrastructure_command import build_playbook_command
from autobot_shared.async_compat import fire_and_forget
from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT
from autobot_shared.ssot_config import config
from autobot_shared.subprocess_reap import kill_and_reap
from services.ansible_utils import _extract_failure_summary, ansible_config_env, ansible_run_failure
from services.auth import get_current_user
from services.code_tree_lock import CodeTreeBusy, playbook_vars, reader_argv, sync_failure_result
from services.pending_role_provisioning import provision_before_raw_update
from services.playbook_output_stream import PIPE_LINE_LIMIT, iter_pipe_lines
from services.process_group import KILL_GRACE_S
from services.rollback_target import FLEET_UPDATE_PLAYBOOK

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/infrastructure", tags=["infrastructure"])
# Playbooks resolve through _ansible_dir() (the executor's directory, #14351); #18094 retired PLAYBOOKS_DIR.


class PlaybookCategory(str, Enum):
    """Categories of infrastructure playbooks."""

    DATABASE = "database"
    MONITORING = "monitoring"
    SECURITY = "security"
    NETWORKING = "networking"
    STORAGE = "storage"
    OPERATIONS = "operations"


class PlaybookStatus(str, Enum):
    """Status of a playbook execution."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PlaybookInfo(BaseModel):
    """Information about an available infrastructure playbook."""

    id: str
    name: str
    description: str
    category: PlaybookCategory
    playbook_file: str
    target_hosts: list[str]
    variables: dict = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    estimated_duration: str = "5-10 minutes"
    requires_confirmation: bool = True


class PlaybookExecution(BaseModel):
    """Model for tracking playbook execution."""

    execution_id: str
    playbook_id: str
    status: PlaybookStatus
    started_at: datetime | None = None
    completed_at: datetime | None = None
    output: list[str] = Field(default_factory=list)
    error: str | None = None
    triggered_by: str


class ExecutePlaybookRequest(BaseModel):
    """Request model for executing a playbook."""

    playbook_id: str
    variables: dict = Field(default_factory=dict)
    limit_hosts: list[str] | None = None


class PlaybookListResponse(BaseModel):
    """Response model for listing playbooks."""

    playbooks: list[PlaybookInfo]


class ExecutionResponse(BaseModel):
    """Response model for playbook execution."""

    execution: PlaybookExecution


# Available infrastructure playbooks
AVAILABLE_PLAYBOOKS: list[PlaybookInfo] = [
    PlaybookInfo(
        id="user-management-db",
        name="User Management Database Setup",
        description="Deploy PostgreSQL databases for user management on SLM Server "
        "and Redis VM. Sets up slm, slm_users, and autobot_users databases "
        "with secure authentication and cross-VM connectivity.",
        category=PlaybookCategory.DATABASE,
        playbook_file="playbooks/deploy-user-management-db.yml",
        target_hosts=["slm", "redis"],
        variables={
            "postgresql_version": "16",
            "db_pool_size": 20,
        },
        estimated_duration="10-15 minutes",
        requires_confirmation=True,
    ),
    PlaybookInfo(
        id="redis-stack",
        name="Redis Stack Deployment",
        description="Deploy Redis Stack server with RediSearch, RedisJSON, "
        "RedisGraph, and RedisTimeSeries modules for high-performance data operations.",
        category=PlaybookCategory.DATABASE,
        # #12095: deploy-redis-stack.yml never existed; setup-redis-stack.yml is the
        # real Redis Stack provisioning playbook (same file the setup-redis-stack entry uses).
        playbook_file="setup-redis-stack.yml",
        target_hosts=["redis"],
        variables={
            "redis_maxmemory": "4gb",
        },
        estimated_duration="5-10 minutes",
        requires_confirmation=True,
    ),
    PlaybookInfo(
        id="monitoring-stack",
        name="Monitoring Stack Setup",
        description="Deploy Prometheus, Grafana, and Alertmanager for " "comprehensive fleet monitoring and alerting.",
        category=PlaybookCategory.MONITORING,
        playbook_file="playbooks/deploy-slm-manager.yml",
        target_hosts=["slm_server"],
        variables={
            "prometheus_port": 9090,
            "grafana_port": 3000,
        },
        tags=["monitoring"],
        estimated_duration="10-15 minutes",
        requires_confirmation=True,
    ),
    PlaybookInfo(
        id="postgresql-db",
        name="PostgreSQL Database Setup",
        description="Deploy PostgreSQL 16 database server for SLM " "backend data persistence.",
        category=PlaybookCategory.DATABASE,
        playbook_file="playbooks/deploy-slm-manager.yml",
        target_hosts=["slm_server"],
        variables={
            "postgresql_version": "16",
            "postgresql_port": 5432,
        },
        tags=["postgresql"],
        estimated_duration="5-10 minutes",
        requires_confirmation=True,
    ),
    PlaybookInfo(
        id="tls-certificates",
        name="TLS Certificate Setup",
        description="Generate and deploy TLS certificates for secure "
        "communication between fleet nodes using internal CA.",
        category=PlaybookCategory.SECURITY,
        # #12095: deploy-tls.yml never existed; enable-tls.yml is the canonical
        # fleet TLS enablement playbook. (Mapping pending owner confirmation.)
        playbook_file="enable-tls.yml",
        target_hosts=["all"],
        variables={
            "cert_validity_days": 365,
            "key_size": 4096,
        },
        estimated_duration="5-10 minutes",
        requires_confirmation=True,
    ),
    PlaybookInfo(
        id="provision-fleet",
        name="Auto-Provision Fleet Nodes",
        description="Provision all fleet nodes with their assigned roles. "
        "Deploys common baseline, SLM agent, and role-specific "
        "configuration (redis, backend, frontend, AI, NPU, browser) "
        "in dependency order.",
        category=PlaybookCategory.NETWORKING,
        playbook_file="playbooks/provision-fleet-roles.yml",
        target_hosts=["slm_nodes"],
        variables={},
        estimated_duration="20-30 minutes",
        requires_confirmation=True,
    ),
    PlaybookInfo(
        id="deploy-slm-agent",
        name="Redeploy SLM Agent",
        description="Redeploy the SLM agent on selected nodes — code, "
        "agent-secrets.env and a restart. This is the remedy the agent's own "
        "401 log line names when its X-Internal-API-Key stops matching the "
        "server's, and it was previously unreachable from the builtin (#14351).",
        category=PlaybookCategory.NETWORKING,
        playbook_file="playbooks/deploy-slm-agent.yml",
        target_hosts=["slm_nodes"],
        variables={},
        estimated_duration="1-2 minutes",
        # Confirmation required: deploy-slm-agent.yml has `hosts: slm_nodes`
        # and NO `serial:`, unlike the fleet-update playbook (`serial: 3`). With
        # limit_hosts omitted, one click restarts every agent in the fleet
        # concurrently with no rolling or health-gated pacing (#14351 review).
        requires_confirmation=True,
    ),
    PlaybookInfo(
        id="seed-fleet",
        name="Seed Fleet Nodes",
        description="Register all inventory nodes in the SLM database "
        "via the REST API. Assigns roles for heartbeat acceptance "
        "and fleet dashboard visibility.",
        category=PlaybookCategory.NETWORKING,
        playbook_file="playbooks/seed-fleet-nodes.yml",
        target_hosts=["localhost"],
        variables={},
        estimated_duration="1-2 minutes",
        requires_confirmation=False,
    ),
    PlaybookInfo(
        id="full-slm-deploy",
        name="Full SLM Deployment",
        description="Complete SLM setup pipeline: PostgreSQL, backend, "
        "frontend, nginx, TLS, monitoring, seed nodes, and "
        "auto-provision all fleet roles.",
        category=PlaybookCategory.NETWORKING,
        playbook_file="playbooks/deploy-slm-manager.yml",
        target_hosts=["slm_server", "slm_nodes"],
        variables={},
        estimated_duration="30-45 minutes",
        requires_confirmation=True,
    ),
    # =========================================================================
    # NODE SETUP PLAYBOOKS (Fresh provisioning from blank Ubuntu 22.04)
    # =========================================================================
    PlaybookInfo(
        id="setup-npu-worker",
        name="Setup NPU Worker Node",
        description="Provision NPU worker from scratch with OpenVINO, "
        "hardware acceleration drivers, and systemd service. "
        "Auto-migrates from old directory structure.",
        category=PlaybookCategory.NETWORKING,
        playbook_file="setup-npu-worker.yml",
        target_hosts=["npu_worker"],
        variables={"npu_worker_port": config.port.npu},
        estimated_duration="6 minutes",
        requires_confirmation=True,
    ),
    PlaybookInfo(
        id="setup-user-backend",
        name="Setup User Backend Node",
        description="Provision main AutoBot backend with FastAPI, "
        "VNC server, database migrations, and TLS certificates.",
        category=PlaybookCategory.NETWORKING,
        playbook_file="setup-user-backend.yml",
        target_hosts=["main"],
        variables={"backend_port": config.port.backend},
        estimated_duration="8 minutes",
        requires_confirmation=True,
    ),
    PlaybookInfo(
        id="setup-user-frontend",
        name="Setup User Frontend Node",
        description="Provision user frontend with nginx HTTPS, Vue "
        "production build, API proxy, and WebSocket support.",
        category=PlaybookCategory.NETWORKING,
        playbook_file="setup-user-frontend.yml",
        target_hosts=["frontend"],
        variables={"frontend_tls_port": 443},
        estimated_duration="5 minutes",
        requires_confirmation=True,
    ),
    PlaybookInfo(
        id="setup-browser-worker",
        name="Setup Browser Worker Node",
        description="Provision browser automation worker with Playwright, "
        "Chromium, and systemd service for GUI automation tasks.",
        category=PlaybookCategory.NETWORKING,
        playbook_file="setup-browser-worker.yml",
        target_hosts=["browser_worker"],
        variables={"browser_port": config.port.browser},  # #19324: was Grafana's 3000
        estimated_duration="7 minutes",
        requires_confirmation=True,
    ),
    PlaybookInfo(
        id="setup-redis-stack",
        name="Setup Redis Stack Node",
        description="Provision Redis Stack with modules (Search, JSON, "
        "Graph, TimeSeries), persistence, TLS, and memory optimization.",
        category=PlaybookCategory.DATABASE,
        playbook_file="setup-redis-stack.yml",
        target_hosts=["redis"],
        variables={"redis_maxmemory": "4gb"},
        estimated_duration="3 minutes",
        requires_confirmation=True,
    ),
    PlaybookInfo(
        id="setup-ai-stack",
        name="Setup AI Stack Node",
        description="Provision ChromaDB vector database with optional "
        "Ollama integration for LLM model storage and inference.",
        category=PlaybookCategory.DATABASE,
        playbook_file="setup-ai-stack.yml",
        target_hosts=["ai_stack"],
        variables={"chromadb_port": config.port.chromadb},  # #19321: was 8080, the AI-stack port
        estimated_duration="4 minutes",
        requires_confirmation=True,
    ),
    # =========================================================================
    # FLEET UPDATE PLAYBOOKS (Fast code-only updates)
    # =========================================================================
    PlaybookInfo(
        id="update-all-nodes",
        name="Update All Nodes (Code Only)",
        description="Fast code synchronization across entire fleet. "
        "Syncs latest code, restarts services gracefully (3 nodes at a time). "
        "NO system package updates or configuration changes. ~30s per node.",
        category=PlaybookCategory.NETWORKING,
        playbook_file=FLEET_UPDATE_PLAYBOOK,
        target_hosts=["infrastructure"],
        variables={},
        estimated_duration="2 minutes (fleet-wide)",
        requires_confirmation=False,
    ),
    # =========================================================================
    # MIGRATION PLAYBOOKS (Node migration workflow)
    # =========================================================================
    PlaybookInfo(
        id="pre-migration-check",
        name="Pre-Migration Validation",
        description="Validates disk space, network connectivity, and "
        "dependencies before migration. Ensures destination has enough "
        "space (data + 20% buffer) and minimum 10GB free remains. "
        "FAILS migration if insufficient resources.",
        category=PlaybookCategory.STORAGE,
        playbook_file="pre-migration-check.yml",
        target_hosts=["all"],
        variables={
            "source_host": "",
            "required_space_gb": 100,
            "buffer_percent": 20,
            "min_free_gb": 10,
        },
        estimated_duration="1-2 minutes",
        requires_confirmation=False,
    ),
    PlaybookInfo(
        id="backup-node-data",
        name="Comprehensive Node Backup",
        description="Creates timestamped backup of ALL critical data: "
        "PostgreSQL (pg_dumpall), Prometheus (56GB TSDB), Grafana, "
        "Redis (RDB+AOF), ChromaDB, SQLite databases, LLM models, "
        "configs, and TLS certs. Generates SHA256 checksums for verification.",
        category=PlaybookCategory.STORAGE,
        playbook_file="backup-node-data.yml",
        target_hosts=["all"],
        variables={
            "backup_dir": f"{FLEET_INSTALL_ROOT}/backups",
            "include_models": True,
        },
        estimated_duration="10-30 minutes (depends on data size)",
        requires_confirmation=True,
    ),
    # =========================================================================
    # SYSTEM UPDATE PLAYBOOKS (Package updates)
    # =========================================================================
    PlaybookInfo(
        id="check-system-updates",
        name="Check System Updates",
        description="Check for available system package updates across fleet. "
        "Reports total updates, security updates, kernel status, and "
        "whether reboot is required. Generates JSON report per node.",
        category=PlaybookCategory.MONITORING,
        playbook_file="check-system-updates.yml",
        target_hosts=["all"],
        variables={
            "check_security_only": False,
            "output_format": "json",
        },
        estimated_duration="1-2 minutes",
        requires_confirmation=False,
    ),
    PlaybookInfo(
        id="apply-system-updates",
        name="Apply System Updates",
        description="Safely apply system package updates with rollback capability. "
        "Supports update types: all, security, specific packages. "
        "Optional auto-reboot, rolling updates (3 nodes at a time), "
        "pre-update backups, and service verification.",
        category=PlaybookCategory.SECURITY,
        playbook_file="apply-system-updates.yml",
        target_hosts=["all"],
        variables={
            "update_type": "security",
            "auto_reboot": False,
            "backup_before_update": True,
            "dry_run": False,
            "update_batch_size": 3,
        },
        estimated_duration="10-30 minutes (depends on update count)",
        requires_confirmation=True,
    ),
    PlaybookInfo(
        id="reboot-node",
        name="Reboot Node",
        description="Safely reboot a fleet node and wait for it to come back online. "
        "Uses Ansible's reboot module with configurable timeout and delays. "
        "Verifies node is responsive after reboot completes.",
        category=PlaybookCategory.OPERATIONS,
        playbook_file="reboot-node.yml",
        target_hosts=["all"],
        variables={
            "reboot_timeout": 300,
            "pre_reboot_delay": 5,
            "post_reboot_delay": 30,
        },
        estimated_duration="5-10 minutes",
        requires_confirmation=True,
    ),
]

# In-memory storage for executions (in production, use database)
_executions: dict[str, PlaybookExecution] = {}
#: The running task of each execution, so that a cancel can stop it (#23955).
_tasks: dict[str, asyncio.Task] = {}


@router.get("/playbooks", response_model=PlaybookListResponse)
async def list_playbooks(
    _: Annotated[dict, Depends(get_current_user)],
    category: PlaybookCategory | None = None,
) -> PlaybookListResponse:
    """List available infrastructure playbooks."""
    playbooks = AVAILABLE_PLAYBOOKS
    if category:
        playbooks = [p for p in playbooks if p.category == category]
    return PlaybookListResponse(playbooks=playbooks)


@router.get("/playbooks/{playbook_id}", response_model=PlaybookInfo)
async def get_playbook(playbook_id: str, _: Annotated[dict, Depends(get_current_user)]) -> PlaybookInfo:
    """Get details of a specific playbook."""
    for playbook in AVAILABLE_PLAYBOOKS:
        if playbook.id == playbook_id:
            return playbook
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Playbook '{playbook_id}' not found")


@router.post("/execute", response_model=ExecutionResponse)
async def execute_playbook(
    request: ExecutePlaybookRequest,
    current_user: Annotated[dict, Depends(get_current_user)],
) -> ExecutionResponse:
    """Execute an infrastructure playbook."""
    # Find the playbook
    playbook = next((p for p in AVAILABLE_PLAYBOOKS if p.id == request.playbook_id), None)
    if not playbook:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Playbook '{request.playbook_id}' not found")

    # Create execution record
    execution_id = str(uuid.uuid4())
    execution = PlaybookExecution(
        execution_id=execution_id,
        playbook_id=request.playbook_id,
        status=PlaybookStatus.PENDING,
        triggered_by=current_user.get("sub", "unknown"),
    )
    _executions[execution_id] = execution

    run = _run_playbook(execution_id, playbook, request.variables, request.limit_hosts)
    _tasks[execution_id] = fire_and_forget(run, name=execution_id)
    _tasks[execution_id].add_done_callback(lambda _task: _tasks.pop(execution_id, None))
    logger.info("Infrastructure playbook started: %s (%s) by %s", playbook.name, execution_id, execution.triggered_by)

    return ExecutionResponse(execution=execution)


@router.get("/executions/{execution_id}", response_model=ExecutionResponse)
async def get_execution(execution_id: str, _: Annotated[dict, Depends(get_current_user)]) -> ExecutionResponse:
    """Get the status and output of a playbook execution."""
    execution = _executions.get(execution_id)
    if not execution:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
    return ExecutionResponse(execution=execution)


@router.post("/executions/{execution_id}/cancel")
async def cancel_execution(execution_id: str, _: Annotated[dict, Depends(get_current_user)]) -> ExecutionResponse:
    """Cancel a running playbook execution: stop its whole process group, then answer (#23955)."""
    execution = _executions.get(execution_id)
    if not execution:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")

    if execution.status not in [PlaybookStatus.PENDING, PlaybookStatus.RUNNING]:
        detail = f"Cannot cancel execution in status: {execution.status}"
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)

    execution.status = PlaybookStatus.CANCELLED
    if task := _tasks.get(execution_id):
        task.cancel()
        await asyncio.wait({task}, timeout=3 * KILL_GRACE_S)
        if not task.done():
            execution.output.append("[WARNING] The playbook has not stopped yet; it may go on for a while.")
    execution.completed_at = datetime.now(timezone.utc)
    execution.output.append("[CANCELLED] Stopped by the user. What it did before stays, so nodes may be half changed.")
    execution.output.append("[CANCELLED] An installation of roles that had already begun still runs to its end.")
    logger.info("Infrastructure playbook execution cancelled: %s", execution_id)
    return ExecutionResponse(execution=execution)


def _ansible_dir() -> Path:
    """The repo ansible directory this stack must run from (#14351).

    Same directory ``services/playbook_executor.py`` uses as its cwd. Resolved
    through the executor rather than rebuilt so the two stacks cannot drift
    apart on where "the ansible directory" is.
    """
    from services.playbook_executor import get_playbook_executor

    return Path(get_playbook_executor().ansible_dir)


def _get_ansible_environment():
    """Environment for the Ansible subprocess.

    #14351: this pointed ANSIBLE_CONFIG at ``/opt/autobot/.ansible.cfg``, which
    is **empty** on a deployed host. An empty config is not a neutral one — it
    overrides discovery, so ansible fell back to built-in defaults and lost
    every setting the repo's ``ansible/ansible.cfg`` provides:

        roles_path       = roles      <- `import_role: slm_agent` could not resolve
        remote_user      = autobot
        private_key_file = /etc/autobot/ssh/autobot_key
        timeout / forks

    The symptom was ``ERROR! the role 'slm_agent' was not found``, with a search
    path missing the one directory that contains it. The canonical executor
    sets no ANSIBLE_CONFIG at all and lets cwd discovery find the repo file;
    this now names it explicitly, which is the same result without depending on
    the process's working directory being right.
    """
    env = os.environ.copy()
    env.update(
        {
            **ansible_config_env(_ansible_dir()),
            "ANSIBLE_HOME": f"{FLEET_INSTALL_ROOT}/.ansible",
            "ANSIBLE_LOCAL_TEMP": f"{FLEET_INSTALL_ROOT}/.ansible/tmp",
        }
    )
    return env


async def _stream_process_output(process, execution):
    """Stream subprocess output to execution log.

    Helper for _run_playbook (Issue #665). Reads through the shared
    ``iter_pipe_lines``: ``readline`` destroys the oversized ``fatal:`` line
    this endpoint's own playbooks produce (#17317).
    """
    async for decoded in iter_pipe_lines(process):
        execution.output.append(decoded)


def _fail_execution(execution: PlaybookExecution, message: str, record_error: bool = False) -> None:
    """Mark a playbook execution FAILED with an [ERROR] line (and ``error`` when asked)."""
    execution.status = PlaybookStatus.FAILED
    execution.completed_at = datetime.now(timezone.utc)
    if record_error:
        execution.error = message
    execution.output.append(f"[ERROR] {message}")


async def _run_playbook(
    execution_id: str,
    playbook: PlaybookInfo,
    variables: dict,
    limit_hosts: list[str] | None,
) -> None:
    """Execute an Ansible playbook asynchronously."""
    execution = _executions.get(execution_id)
    if not execution:
        return

    execution.status = PlaybookStatus.RUNNING
    execution.started_at = datetime.now(timezone.utc)

    try:
        # #14351: one tree (_ansible_dir(), as services/playbook_executor.py) for the playbook, cwd, ANSIBLE_CONFIG
        # and roles_path; PLAYBOOKS_DIR is the DEPLOYED copy, routinely BEHIND code_source, so an old playbook
        # could run against new roles.
        playbook_path = str(_ansible_dir() / playbook.playbook_file)

        if not os.path.exists(playbook_path):
            _fail_execution(execution, f"Playbook not found: {playbook_path}. Deploy playbooks via Ansible first.")
            logger.error("Playbook file missing: %s", playbook_path)
            return

        # Inject stored SLM secrets as the wizard flow does (#3519, #3778); a refused read fails only a consumer.
        from services.ansible_secrets import DeploySecretUnavailable, refusal_result, resolve_deploy_secrets

        try:
            deploy_secrets = await resolve_deploy_secrets(_ansible_dir(), playbook.playbook_file)
        except DeploySecretUnavailable as exc:
            _fail_execution(execution, refusal_result(exc)["output"], record_error=True)
            return

        # Generate dynamic inventory from DB instead of static file (#2700)
        from api.setup_wizard import _generate_dynamic_inventory

        inventory_path_obj = await _generate_dynamic_inventory()
        if not inventory_path_obj:
            _fail_execution(
                execution, "No nodes registered — cannot build inventory. Register nodes via the setup wizard first."
            )
            logger.error("Dynamic inventory generation failed: no nodes in DB")
            return
        inventory_path = str(inventory_path_obj)
        # #22262: this route runs the fleet-update playbook raw, so its targets' assigned roles are provisioned first
        execution.output.extend(await provision_before_raw_update(playbook.playbook_file, limit_hosts, variables))

        # Caller-supplied variables take precedence over stored secrets (resolved above, before the inventory).
        merged_variables = {**deploy_secrets, **(variables or {})}

        returncode = await _run_on_code_tree(
            execution, playbook, (playbook_path, inventory_path), limit_hosts, merged_variables
        )

        text = "\n".join(execution.output)
        failure = ansible_run_failure(text, None, returncode)
        if not failure:
            execution.status = PlaybookStatus.COMPLETED
            execution.output.append("[SUCCESS] Playbook completed successfully")
        else:
            execution.status = PlaybookStatus.FAILED
            execution.error = _extract_failure_summary(text) or f"Playbook failed: {failure[-300:]}"
            execution.output.append(f"[FAILED] Exit code: {returncode}")

    except Exception:
        execution.status = PlaybookStatus.FAILED
        execution.error = "Internal server error"
        execution.output.append("[ERROR] Playbook execution failed")
        logger.exception("Playbook execution failed: %s", execution_id)

    finally:
        execution.completed_at = datetime.now(timezone.utc)


async def _run_on_code_tree(
    execution: PlaybookExecution, playbook: PlaybookInfo, paths: tuple[str, str], limit_hosts, variables: dict
) -> int | None:
    """Run the playbook at ``paths`` (playbook, inventory) on the checkout, synced and held for it (#14570)."""
    from services.playbook_executor import get_playbook_executor

    name, fleet_update = playbook.playbook_file, Path(playbook.playbook_file).name == FLEET_UPDATE_PLAYBOOK
    try:
        async with get_playbook_executor().code_tree(name) as use:
            if refusal := sync_failure_result(name, fleet_update and use.locked, use.failure):
                execution.output.append(refusal["output"])
                return refusal["returncode"]
            if notice := use.notice():
                execution.output.append(str(notice))
            variables = {**variables, **playbook_vars(use)}
            cmd = build_playbook_command(*paths, playbook, limit_hosts, variables)
            execution.output.append(f"[INFO] Running: {' '.join(cmd)}")
            # cwd matters even with ANSIBLE_CONFIG: `roles_path` in that file is relative, so it resolves here (#14351).
            process = await asyncio.create_subprocess_exec(
                *reader_argv(_ansible_dir(), cmd),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=_get_ansible_environment(),
                cwd=str(_ansible_dir()),
                limit=PIPE_LINE_LIMIT,  # 64 KiB default truncates `fatal:` (#17317)
                start_new_session=True,
            )
            try:
                await _stream_process_output(process, execution)
                return await process.wait()
            except asyncio.CancelledError:  # #23955: ansible and its ssh workers, before the checkout is given back
                await kill_and_reap(process, process_group=True, terminate_first=True, grace=KILL_GRACE_S)
                raise
    except CodeTreeBusy as exc:
        execution.output.append(f"[ERROR] {exc}")
        return exc.returncode
