# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The systemd units of a role, read from the role manifests (#16025).

Code sync (what to restart), the service orchestrator (what to operate) and blue/green with its purge playbook (what to
stop) each held their own table of unit names, and the tables disagreed: two still named the SLM agent's unit
``autobot-agent``, which ``roles/slm_agent`` removes. They ask this module instead. It reads the manifests only, so it
loads without the database models ``role_registry`` needs.
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Tuple

from autobot_shared.logging_manager import get_logger
from models.manifest import RoleManifest
from services.manifest_loader import get_manifest_loader
from services.role_manifest_shape import find_role_manifest, systemd_units

logger = get_logger(__name__)

#: Role names only blue/green still accepts -> the registry role whose units they run.
_ROLE_ALIASES = {"browser-automation": "browser-service", "llm": "autobot-llm-cpu"}

#: Units an earlier release installed for a role. No manifest declares them, because no role installs them any more; a
#: node provisioned back then can still run them, so releasing the role stops them too.
_LEGACY_UNITS = {
    "slm-agent": ["autobot-agent"],
    "backend": ["autobot"],
    "frontend": ["autobot-frontend"],
    "redis": ["redis-server", "redis"],
    "browser-automation": ["playwright-server", "browser-automation"],
}

#: Units several roles share on one node: nginx also serves the SLM's own pages, postgresql also holds its database.
#: Releasing one role never stops them. Named here and not worked out from the manifests, because a manifest that is
#: missing or old would then make the unit look unshared; a test holds this to what the manifests declare.
_HOST_UNITS = frozenset({"nginx", "postgresql"})

#: Code-sync component -> the roles whose units load its files, in restart order.
_COMPONENT_ROLES = {
    "autobot-backend": ["backend"],
    "autobot-slm-backend": ["slm-backend"],
    "autobot-frontend": ["frontend"],
    "autobot-slm-frontend": ["slm-frontend"],
    # #10248: every Python service imports autobot_shared, so a sync of it restarts them all.
    # The browser worker's egress proxy runs it too (#16562); its optional VNC unit does not, see _LIBRARY.
    # #11496: slm-backend is LAST. Its restart ends this process (#11460); nothing listed after it would restart.
    "autobot_shared": ["backend", "ai-stack", "celery", "scheduler", "npu-worker", "browser-service", "slm-backend"],
    # chromadb runs from the ai-stack venv (MVA-79) and starts first, as in roles/ai-stack/handlers/main.yml.
    "autobot-ai-stack": ["chromadb", "ai-stack"],
    "autobot-npu-worker": ["npu-worker"],
    "autobot-browser-worker": ["browser-service"],
    "autobot-slm-agent": ["slm-agent"],
}


#: Not a role's own tree but a library in it. The optional units (VNC, exporters) load none of our Python code.
_LIBRARY = "autobot_shared"


class RoleUnitsUnknownError(ValueError):
    """No loaded manifest names the role, so which units it runs is unknown -- not "none"."""


def _own_units(role_name: str, manifests: Dict[str, RoleManifest], optional: bool = True) -> List[str]:
    """The role's own units, the optional ones included unless ``optional`` is false.

    A manifest can serve several roles: ``backend`` owns the whole autobot-backend manifest, but its celery units are
    tagged for the ``celery`` and ``scheduler`` roles and are theirs. ``monitoring`` is the one name with no role of
    its own beside the tag, so it keeps every unit of its manifest.
    """
    manifest, owns_whole = find_role_manifest(role_name, manifests)
    if manifest is None:
        raise RoleUnitsUnknownError(f"no loaded role manifest names {role_name!r}, so its systemd units are unknown")
    if owns_whole and role_name != "monitoring":
        own = [svc for svc in manifest.services if not svc.slm_roles or role_name in svc.slm_roles]
        manifest = manifest.model_copy(update={"services": own})
    return systemd_units(role_name, manifest, owns_whole, include_optional=optional)


def _known_units(role_name: str, manifests: Dict[str, RoleManifest], optional: bool = True) -> List[str]:
    """``_own_units``, or ``[]`` (logged) when no manifest names the role."""
    try:
        return _own_units(role_name, manifests, optional)
    except RoleUnitsUnknownError as exc:
        logger.error("%s", exc)
        return []


def service_unit(role_name: str) -> str:
    """The role's main unit, or ``""`` (logged) when no manifest names one: an unknown unit is never guessed."""
    units = _known_units(role_name, get_manifest_loader().load_all())
    return units[0] if units else ""


def component_restart_table(self_unit: str) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    """(``component -> units to restart``, ``component -> roles whose units are unknown``) for code sync.

    One role without a usable manifest does not cost the others their restart; code sync reports it as failed. The SLM
    backend is always ``self_unit``, the unit the caller runs under, so an SLM whose manifests are broken can still
    take the update that repairs them.
    """
    manifests = get_manifest_loader().load_all()
    table: Dict[str, List[str]] = {}
    gaps: Dict[str, List[str]] = {}
    for component, roles in _COMPONENT_ROLES.items():
        table[component] = []
        for role in roles:
            units = [self_unit] if role == "slm-backend" else _known_units(role, manifests, component != _LIBRARY)
            table[component] += units
            if not units:
                gaps.setdefault(component, []).append(role)
    return table, gaps


def _stopped_with(role_name: str, manifests: Dict[str, RoleManifest]) -> List[str]:
    own = _own_units(_ROLE_ALIASES.get(role_name, role_name), manifests)
    return [unit for unit in own if unit not in _HOST_UNITS] + _LEGACY_UNITS.get(role_name, [])


def released_role_units(role_name: str, kept_roles: Iterable[str] = ()) -> List[str]:
    """The units to stop when a node releases ``role_name``: its own, then those an earlier release installed.

    A unit that one of ``kept_roles``, the roles the node keeps, also runs is left out: both LLM roles run the one
    ``ollama``. Raises ``RoleUnitsUnknownError`` when no manifest names the released role.
    """
    manifests = get_manifest_loader().load_all()
    units = _stopped_with(role_name, manifests)
    kept = {
        unit for role in kept_roles for unit in _known_units(_ROLE_ALIASES.get(role, role), manifests) if unit in units
    }
    return [unit for unit in units if unit not in kept]


def released_units_by_role(role_names: Iterable[str]) -> Dict[str, List[str]]:
    """``released_role_units`` per role, for the purge playbook; a role with no usable manifest is left out (logged)."""
    manifests = get_manifest_loader().load_all()
    found: Dict[str, List[str]] = {}
    for role in sorted(role_names):
        try:
            found[role] = _stopped_with(role, manifests)
        except RoleUnitsUnknownError as exc:
            logger.error("The purge playbook cannot stop %s: %s", role, exc)
    return found
