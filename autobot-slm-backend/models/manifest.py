# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Role Manifest Schema (Issue #926 Phase 2).

Pydantic models that define and validate role manifest.yml files.
Every autobot-infrastructure/autobot-<role>/manifest.yml must conform to this schema.
"""

from enum import Enum
from typing import Any, Dict, List

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT
from autobot_shared.ssot_constants import ProtocolDefaults


class UpdatePolicy(str, Enum):
    """System update policy for apt packages."""

    FULL = "full"
    SECURITY = "security"
    MANUAL = "manual"


class RebootStrategy(str, Enum):
    """When to reboot after system updates."""

    IMMEDIATE = "immediate"
    SCHEDULED = "scheduled"
    MANUAL = "manual"
    NEVER = "never"


class ServiceType(str, Enum):
    """Systemd unit type."""

    SYSTEMD = "systemd"
    ONESHOT = "oneshot"
    TIMER = "timer"


class ProtocolType(str, Enum):
    """Network protocol for ports."""

    HTTP = ProtocolDefaults.HTTP  # #19730
    HTTPS = ProtocolDefaults.HTTPS
    TCP = ProtocolDefaults.TCP
    UDP = "udp"
    UNIX = "unix"


class PortConflictSeverity(str, Enum):
    """Port/resource conflict severity."""

    HARD = "hard"  # SLM blocks assignment
    SOFT = "soft"  # SLM warns but allows


class ManifestDeploy(BaseModel):
    """Deployment configuration."""

    source: str = Field(description="Repo dir to sync (e.g. autobot-backend/)")
    destination: str = Field(description=f"Target path on node (e.g. {FLEET_INSTALL_ROOT}/autobot-backend/)")
    shared: bool = Field(default=True, description="Also deploy autobot_shared/ to node")
    infrastructure: bool = Field(
        default=True,
        description="Also deploy autobot-infrastructure/autobot-<role>/ to node",
    )
    extra_sources: List[str] = Field(
        default_factory=list,
        description="Additional source dirs to sync (e.g. autobot-ollama/)",
    )
    sync: bool = Field(
        default=True,
        description=(
            "Whether the SLM code-sync ships `source` to nodes (#16025). False for a role that is provisioned "
            "(packages, units) but has no repo code of its own to rsync."
        ),
    )
    sync_target: str = Field(
        default="",
        description=(
            "Directory the SLM code-sync rsyncs `source` INTO, and the path the role detector probes (#16025). "
            "Equals `destination` since #21974. `{base_dir}` and `{agent_dir}` are filled in by "
            "`role_registry` from AUTOBOT_BASE_DIR / SLM_AGENT_DIR, so the environment override stays the one "
            "place those roots are decided; empty for a role with no sync target."
        ),
    )
    files: List[str] = Field(
        default_factory=list,
        description=(
            "Files of `source` that the shell deploy paths copy one by one (#21852); empty ships the whole directory. "
            "No SLM consumer reads this yet: the SLM and Ansible paths ship the whole `source` directory."
        ),
    )

    @field_validator("destination")
    @classmethod
    def destination_has_no_dot_segments(cls, value: str) -> str:
        """A dot or empty segment would let a role removal reach the install root or outside it (#22030)."""
        segments = value.rstrip("/").split("/")
        if not value.strip("/") or any(seg in (".", "..") for seg in segments) or "//" in value:
            raise ValueError(f"deploy.destination {value!r} must be a plain path with no '.', '..' or empty segment")
        return value

    @model_validator(mode="after")
    def syncing_manifest_names_a_sync_target(self) -> "ManifestDeploy":
        """``sync: true`` needs a ``sync_target``: an empty one is an rsync into the filesystem root (#16025)."""
        if self.sync and not self.sync_target:
            raise ValueError(
                "deploy.sync is true but deploy.sync_target is empty; name the directory or set sync: false"
            )
        return self


class ManifestService(BaseModel):
    """A systemd service managed by this role."""

    name: str = Field(description="systemd unit name (without .service suffix)")
    type: ServiceType = Field(default=ServiceType.SYSTEMD)
    system_service: str | None = Field(default=None, description="Underlying system service (e.g. nginx, postgresql)")
    start_order: int = Field(default=1, description="Start order (lower = starts first)")
    optional: bool = Field(
        default=False,
        description=(
            "Not every node with the role has this unit (#16025). The role detector does not ask for it; it is "
            "restarted and stopped with the role."
        ),
    )
    exec_start: str | None = Field(default=None, description="Override ExecStart command")
    user: str | None = Field(default=None, description="Override service user (default: autobot-<role>)")
    environment_file: str | None = Field(default=None, description="Override environment file path")
    #: #16025: which `role_registry.DEFAULT_ROLES` name(s) this service belongs
    #: to, when that is narrower than -- or different from -- the manifest's own
    #: `role`. A manifest that models one independently-deployable unit (e.g.
    #: `autobot-database`) can still back several separately-assignable SLM
    #: registry roles (`redis`, `postgres`, `chromadb`); one manifest service
    #: can also back more than one hardware-variant registry role (`ollama`
    #: backs both `autobot-llm-cpu` and `autobot-llm-gpu`). Empty means the
    #: service is reached only through its manifest's own `role` (the direct
    #: match in `role_registry._find_role_manifest`), never through this
    #: narrower lookup.
    slm_roles: List[str] = Field(default_factory=list)
    #: #16025: overrides the manifest's `deploy.sync_target` for the registry role(s) this service narrows to, when
    #: that role's detected path differs from its siblings' (`postgres` probes its data directory; `redis` has none).
    sync_target: str | None = None


class ManifestPort(BaseModel):
    """A network port this role binds."""

    port: int
    protocol: ProtocolType = ProtocolType.HTTPS
    public: bool = Field(default=False, description="Exposed through firewall to external traffic")
    loopback_only: bool = Field(default=False, description="Bind 127.0.0.1 only (no external access)")
    description: str | None = None


class ManifestHealth(BaseModel):
    """Health check configuration. The manifests spell ``probe_retries`` as ``retries``."""

    model_config = ConfigDict(populate_by_name=True)

    endpoint: str = Field(
        description="Full health URL (e.g. https://localhost:8443/api/health)"  # canonical: ignore py-hardcoded-url
    )
    interval: str = Field(default="30s")
    timeout: str = Field(default="10s")
    probe_retries: int = Field(default=3, alias="retries")
    expected_status: int = Field(default=200)


class RoleHealthCheck(BaseModel):
    """How one SLM registry role's health is checked, declared explicitly (#22032).

    ``checked: false`` is the explicit "this role has no health check" and carries no port or path. A role served
    by a shared manifest (``autobot-database``, the celery roles of ``autobot-backend``) states its own entry:
    the manifest's one ``health.endpoint`` is not each role's.
    """

    checked: bool = Field(description="Whether the role is health-checked at all; false is an explicit 'none'")
    port: int | None = Field(default=None, ge=1, le=65535, description="TCP port the check dials")
    path: str | None = Field(default=None, description="HTTP path the check requests; starts with '/'")

    @model_validator(mode="after")
    def port_and_path_match_checked(self) -> "RoleHealthCheck":
        """A checked role names a port and an absolute path; an unchecked one names neither."""
        if not self.checked:
            if self.port is not None or self.path is not None:
                raise ValueError("a role with checked: false must not declare a port or path")
            return self
        if self.port is None or not self.path:
            raise ValueError("a role with checked: true must declare both port and path")
        if not self.path.startswith("/"):
            raise ValueError(f"health path {self.path!r} must start with '/'")
        return self


class ManifestSecrets(BaseModel):
    """Secrets this role owns vs borrows."""

    own: List[str] = Field(
        default_factory=list,
        description="Secrets this role generates and owns (e.g. tls_cert, tls_key)",
    )
    shared: List[str] = Field(
        default_factory=list,
        description="Shared secrets this role reads (e.g. redis_password, service_auth_token)",
    )


class ManifestTLS(BaseModel):
    """TLS certificate configuration."""

    auto_rotate: bool = Field(default=True)
    rotate_days_before: int = Field(default=14, description="Rotate cert N days before expiry")
    reload_command: str = Field(default="systemctl reload nginx")
    #: #15523: ``reconciler._check_cert_expiry`` has always read ``tls.cert`` for
    #: the PEM to inspect, but the field was never declared — so every role with
    #: ``auto_rotate: true`` raised ``'ManifestTLS' object has no attribute
    #: 'cert'`` on every reconcile cycle and the expiry check never once ran.
    #: Optional: a role that terminates TLS elsewhere declares no path, and the
    #: caller's existing ``if not cert_path: continue`` skips it.
    cert: str | None = Field(default=None, description="Path to the PEM certificate to watch for expiry")


class ManifestSystemUpdates(BaseModel):
    """System (apt) update policy."""

    policy: UpdatePolicy = UpdatePolicy.SECURITY
    reboot_strategy: RebootStrategy = RebootStrategy.SCHEDULED


class ManifestCoexistence(BaseModel):
    """Port/resource conflict declarations."""

    conflicts_with: List[str] = Field(
        default_factory=list,
        description="Roles that CANNOT coexist on the same node (hard block)",
    )
    warns_with: List[str] = Field(
        default_factory=list,
        description="Roles that trigger a warning if assigned to same node",
    )
    compatible_with: List[str] = Field(
        default_factory=list,
        description="Roles explicitly known to coexist safely",
    )


class RoleManifest(BaseModel):
    """Complete role manifest — single source of truth for SLM deployment."""

    role: str = Field(description="Role identifier (e.g. autobot-backend)")
    description: str
    version: str = Field(default="1.0.0")

    # Node targeting
    target_node: str | None = Field(
        default=None,
        description="Canonical target node name. None means 'all nodes' (e.g. slm-agent, shared).",
    )
    deploy_to_all: bool = Field(
        default=False,
        description="Deploy this role to every node in the fleet (used for slm-agent, shared).",
    )

    # Deployment
    deploy: ManifestDeploy

    # System requirements
    system_dependencies: List[str] = Field(default_factory=list, description="apt packages required on the node")
    python_version: str | None = Field(default=None, description="Required Python version (e.g. 3.10)")

    # Services
    services: List[ManifestService] = Field(default_factory=list)

    # Network
    ports: List[ManifestPort] = Field(default_factory=list)

    # Health
    health: ManifestHealth | None = None
    #: #22032: the health check of each SLM registry role this manifest serves, keyed by registry role name (the
    #: manifest's own role and every ``slm_roles`` tag). ``role_registry`` reads a role's health only from here.
    role_health: Dict[str, RoleHealthCheck] | None = Field(
        default=None,
        description="Absent in a manifest older than the SLM code (#22032); when present it covers every slm_roles tag",
    )

    # Secrets
    secrets: ManifestSecrets = Field(default_factory=ManifestSecrets)

    # Security
    tls: ManifestTLS | None = None
    service_account: str | None = Field(
        default=None,
        description="Linux service account. Defaults to autobot-<role> if unset.",
    )

    # Updates
    system_updates: ManifestSystemUpdates = Field(default_factory=ManifestSystemUpdates)

    # Coexistence
    coexistence: ManifestCoexistence = Field(default_factory=ManifestCoexistence)

    # Dependencies
    depends_on: List[str] = Field(
        default_factory=list,
        description="Roles this role needs to be healthy before starting",
    )

    # Extra metadata
    ansible_role: str | None = Field(
        default=None,
        description="Ansible role name (defaults to last segment of role, e.g. 'backend')",
    )
    notes: str | None = None

    @model_validator(mode="after")
    def every_tagged_role_declares_its_health(self) -> "RoleManifest":
        """A PRESENT ``role_health`` covers every ``slm_roles`` tag (#22032); an absent one is a stale manifest."""
        if self.role_health is None:
            return self
        tagged = {role for svc in self.services for role in svc.slm_roles}
        missing = sorted(tagged - set(self.role_health))
        if missing:
            raise ValueError(f"role_health declares nothing for the slm_roles {missing}; state checked: false if none")
        return self

    @field_validator("role")
    @classmethod
    def role_must_have_prefix(cls, v: str) -> str:
        """Validate role follows autobot-<name> convention.

        #15523 settles the spelling once, because it was forked: manifest role
        names are HYPHENATED (``autobot-shared``) — that is the manifest
        directory, the Ansible role, and the service account this class derives.
        Only the Python package keeps the underscore (``autobot_shared/``),
        because an import name cannot contain a hyphen. Path -> underscore,
        role -> hyphen; nothing else. ``autobot-shared/manifest.yml`` declared
        ``role: autobot_shared`` and so failed this validator on every load.
        """
        if not v.startswith("autobot-"):
            raise ValueError(f"Role name must start with 'autobot-': {v!r}")
        return v

    def get_service_account(self) -> str:
        """Return the Linux service account for this role."""
        if self.service_account:
            return self.service_account
        return self.role  # e.g. autobot-backend

    def get_ansible_role(self) -> str:
        """Return the Ansible role name for this role."""
        if self.ansible_role:
            return self.ansible_role
        # Strip 'autobot-' prefix: autobot-browser-worker → browser-worker → browser
        name = self.role.removeprefix("autobot-")
        # Map compound names
        _map = {
            "browser-worker": "browser",
            "npu-worker": "npu-worker",
            "slm-backend": "slm_manager",
            "slm-agent": "slm_agent",
            "slm-database": "postgresql",
            "ai-stack": "ai-stack",
        }
        return _map.get(name, name)

    def get_env_file(self) -> str:
        """Return the expected environment file path on the node."""
        return f"/etc/autobot/{self.role}.env"

    def port_numbers(self) -> List[int]:
        """Return list of port numbers this role binds."""
        return [p.port for p in self.ports]

    def hard_conflicts(self) -> List[str]:
        """Return roles that cannot coexist with this role."""
        return self.coexistence.conflicts_with

    def metadata(self) -> Dict[str, Any]:
        """Return lightweight metadata for SLM DB storage."""
        return {
            "role": self.role,
            "description": self.description,
            "target_node": self.target_node,
            "deploy_to_all": self.deploy_to_all,
            "ports": self.port_numbers(),
            "services": [s.name for s in self.services],
            "health_endpoint": self.health.endpoint if self.health else None,
            "conflicts_with": self.coexistence.conflicts_with,
            "depends_on": self.depends_on,
        }
