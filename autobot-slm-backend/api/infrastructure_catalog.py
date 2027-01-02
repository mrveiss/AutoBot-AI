# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the infrastructure routes offer and answer with: the playbook catalogue and the models (#15552).

``api/infrastructure.py`` runs them. An entry's ``playbook_file`` is relative to the ansible directory.
"""

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field

from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT
from autobot_shared.ssot_config import config
from services.rollback_target import FLEET_UPDATE_PLAYBOOK


class PlaybookCategory(str, Enum):
    """Categories of infrastructure playbooks."""

    DATABASE = "database"
    MONITORING = "monitoring"
    SECURITY = "security"
    NETWORKING = "networking"
    STORAGE = "storage"
    OPERATIONS = "operations"


class PlaybookStatus(str, Enum):  # noqa: status-shape  (moved verbatim from api/infrastructure.py)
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
        variables={},  # #23883: the limit is redis_memory_limit; a default here would override the inventory's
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
        variables={},  # the ports are the role's and the inventory's; a value here would override both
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
        },
        tags=["postgresql"],
        estimated_duration="5-10 minutes",
        requires_confirmation=True,
    ),
    PlaybookInfo(
        id="tls-certificates",
        name="TLS Certificate Setup",
        description="Turn on TLS for the fleet's services with the certificates already distributed to the nodes.",
        category=PlaybookCategory.SECURITY,
        # #12095: deploy-tls.yml never existed; enable-tls.yml is the canonical
        # fleet TLS enablement playbook. (Mapping pending owner confirmation.)
        playbook_file="enable-tls.yml",
        target_hosts=["all"],
        variables={},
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
        variables={"frontend_tls_port": config.tls.frontend_tls_port},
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
        variables={},  # #23883: as in "redis-stack" above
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
            "backup_space_estimate_percent": 100,  # the share the space warning counts; 0 skips the check
        },
        estimated_duration="10-30 minutes (depends on data size)",
        requires_confirmation=True,
    ),
    PlaybookInfo(
        id="restore-transcriber-store",
        name="Restore Transcriber Store",
        description="Puts the transcriber's database and recordings back from a node backup, only where "
        "nothing is stored. Stops the backend and its worker while it does.",
        category=PlaybookCategory.STORAGE,
        playbook_file="restore-transcriber-store.yml",
        target_hosts=["all"],
        variables={"target_host": "", "backup_path": ""},
        estimated_duration="5-30 minutes (depends on data size)",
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
        variables={},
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
            "pre_reboot_delay": 5,
            "post_reboot_delay": 30,
        },
        estimated_duration="5-10 minutes",
        requires_confirmation=True,
    ),
]
