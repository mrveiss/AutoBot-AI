# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The tables of ``service_port_homes_test.py``: the numbers it forbids, and where each may still stand."""

from __future__ import annotations

from typing import NamedTuple

_SSOT_HOME = "autobot_shared/ssot_config.py"
_WIN = "autobot-npu-worker/resources/windows-npu-worker"
_ANSIBLE = "autobot-slm-backend/ansible"


_CONFIG = "autobot-infrastructure/shared/config"
_SCRIPTS = "autobot-infrastructure/shared/scripts"
_NPU_DOCKER = "autobot-infrastructure/autobot-npu-worker/docker"
_TRACKER_TS = "autobot-infrastructure/shared/mcp/tools/mcp-autobot-tracker/src/constants/network.ts"
_GENERATED_TS = "autobot-frontend/src/types/_generated/ssotConstants.ts"
_SLM_GENERATED_TS = "autobot-slm-frontend/src/types/_generated/ssotConstants.ts"
_NPU_UNIT = "autobot-infrastructure/autobot-npu-worker/templates/autobot-npu-worker.service"
#: The ``port:`` of a ``npu-worker:`` block in a deployment file.
_SERVICE_BLOCK = r"^  npu-worker:\n(?:    .*\n)*?    port: (\d+)$"
#: The default of the registered variable ``{}``.
_REGISTERED = r'name="{}",\n(?:.*\n)*?\s+default=(\d+),'


class Pin(NamedTuple):
    """One non-importing copy: the concept it restates, where, how to find each site, and how many."""

    field: str
    rel: str
    pattern: str
    floor: int


def _shell_defaults(field: str, pattern: str, floors: dict[str, int]) -> list[Pin]:
    """One pin per file for a shell ``${NAME:-port}`` default; *floors* is ``{file: sites}``."""
    return [Pin(field, rel, pattern, floor) for rel, floor in floors.items()]


#: Shell scripts that restate a port as the default of its variable.
_NPU_SHELL = {
    f"{_SCRIPTS}/distributed/check-health.sh": 2,
    f"{_SCRIPTS}/distributed/distributed-status.sh": 2,
    f"{_SCRIPTS}/distributed/start-coordinator.sh": 3,
    f"{_SCRIPTS}/lib/ssot-config.sh": 1,
    f"{_SCRIPTS}/native-vm/_native_common.sh": 1,
    f"{_SCRIPTS}/native-vm/start_autobot_native.sh": 1,
    f"{_SCRIPTS}/network/network-config.sh": 1,
    f"{_SCRIPTS}/vm-management/fix-architecture-issues.sh": 5,
    f"{_ANSIBLE}/deploy-autobot-native.sh": 1,
    f"{_ANSIBLE}/utils/health-check.sh": 1,
}
_VNC_SHELL = {
    f"{_SCRIPTS}/distributed/check-health.sh": 1,
    f"{_SCRIPTS}/distributed/distributed-status.sh": 1,
    f"{_SCRIPTS}/distributed/start-coordinator.sh": 1,
    f"{_SCRIPTS}/network/network-config.sh": 1,
    f"{_SCRIPTS}/utilities/enable-phase4-enterprise.sh": 1,
    f"{_ANSIBLE}/deploy-autobot-native.sh": 1,
}


#: Every copy that cannot import its home. Each pattern has ONE capture group: the port number.
PINNED: tuple[Pin, ...] = (
    Pin("npu_windows", f"{_WIN}/app/utils/config_bootstrap.py", r"^DEFAULT_WORKER_PORT = (\d+)$", 1),
    Pin("npu_windows", f"{_WIN}/gui/utils/app_config.py", r"^DEFAULT_WORKER_PORT = (\d+)$", 1),
    Pin("npu_windows", f"{_WIN}/config/npu_worker.yaml", r"^service:\n(?:  .*\n)*?  port: (\d+)", 1),
    Pin("npu_windows", f"{_WIN}/installer/installer.iss", r"(?:-LocalPort |localhost:)(\d+)", 2),
    Pin("npu_windows", f"{_WIN}/scripts/install.ps1", r"(?:-LocalPort |localhost:|allow port |port: )(\d+)", 6),
    Pin("npu_windows", f"{_WIN}/scripts/check-health.ps1", r"\[int\]\$Port = (\d+)", 1),
    Pin("npu_windows", f"{_WIN}/scripts/update.ps1", r"localhost:(\d+)", 1),
    Pin("npu_windows", f"{_WIN}/scripts/start-service.ps1", r"localhost:(\d+)", 1),
    Pin("npu_windows", f"{_WIN}/scripts/restart-service.ps1", r"localhost:(\d+)", 1),
    Pin("npu_windows", f"{_WIN}/scripts/uninstall.ps1", r"rules for port (\d+)", 1),
    Pin("npu_windows", f"{_WIN}/installer/build.ps1", r"localhost:(\d+)", 1),
    Pin(
        "npu_windows",
        f"{_WIN}/PACKAGE_INFO.txt",
        r"(?:localhost:|<windows-ip>:|findstr :|\"port\": |service\.port:\s+|(?<![.-])[Pp]ort[:(]?\s+\(?)(\d{4})\b",
        19,
    ),
    Pin("npu_windows", "autobot-infrastructure/shared/config/npu_workers.yaml", r"AUTOBOT_BACKEND_HOST\}:(\d+)", 1),
    Pin(
        "npu_windows",
        "autobot-infrastructure/shared/config/npu_workers.example.yaml",
        r'id: "windows-npu-1"\n(?:.*\n)*?\s+port: (\d+)',
        1,
    ),
    Pin(
        "npu_windows",
        "autobot-infrastructure/shared/mcp/tools/mcp-autobot-tracker/src/constants/network.ts",
        r"'NPU_WORKER_WINDOWS_PORT', '(\d+)'",
        1,
    ),
    Pin(
        "npu_windows",
        "autobot-infrastructure/shared/scripts/lib/ssot-config.sh",
        r"AUTOBOT_NPU_WORKER_WINDOWS_PORT:=(\d+)",
        1,
    ),
    Pin("vnc", ".env.example", r"^AUTOBOT_VNC_PORT=(\d+)$", 1),
    Pin("vnc", ".env.example", r"^VITE_(?:DESKTOP|TERMINAL|PLAYWRIGHT)_VNC_PORT=(\d+)$", 3),
    Pin("vnc", "autobot-infrastructure/shared/scripts/lib/ssot-config.sh", r"AUTOBOT_VNC_PORT:=(\d+)", 1),
    Pin(
        "vnc",
        "autobot-infrastructure/shared/scripts/infrastructure/browser-vnc-websockify.service",
        r"0\.0\.0\.0:(\d+)",
        1,
    ),
    Pin(
        "vnc",
        "autobot-infrastructure/shared/docker/compose/docker-compose.playwright-vnc.yml",
        r':(\d+):\d+"\s+# noVNC',
        1,
    ),
    Pin("vnc", f"{_ANSIBLE}/inventory/group_vars/all.yml", r"^novnc_port: (\d+)$", 1),
    # #19487: the Linux NPU worker (``npu``) and the noVNC web port (``vnc``).
    *_shell_defaults("npu", r"AUTOBOT_NPU_WORKER_PORT:[-=](\d+)\}", _NPU_SHELL),
    *_shell_defaults("vnc", r"AUTOBOT_VNC(?:_WEB)?_PORT:-(\d+)\}", _VNC_SHELL),
    Pin("npu", ".env.example", r"^AUTOBOT_NPU_WORKER_PORT=(\d+)$", 1),
    Pin("npu", ".env.example", r"^VITE_NPU_WORKER_PORT=(\d+)$", 1),
    Pin("npu", ".env.example", r"^AUTOBOT_NPU_WORKER_URL=http://YOUR_NPU_WORKER_IP:(\d+)$", 1),
    Pin("npu", _GENERATED_TS, r"^\s+npu: (\d+),$", 1),
    Pin("vnc", _GENERATED_TS, r"^\s+vnc: (\d+),$", 1),
    Pin("npu", _SLM_GENERATED_TS, r"^\s+npu: (\d+),$", 1),
    Pin("vnc", _SLM_GENERATED_TS, r"^\s+vnc: (\d+),$", 1),
    # #19487: the unit template, the root script and the environment templates cannot import.
    Pin("npu", _NPU_UNIT, r"^\s*--port (\d+) \\$", 1),
    Pin("npu", "run_agent.sh", r"localhost:(\d+)/health", 1),
    Pin("npu", ".env.base", r"^AUTOBOT_NPU_WORKER_PORT=(\d+)$", 1),
    Pin("vnc", ".env.base", r"^AUTOBOT_VNC_PORT=(\d+)$", 1),
    Pin("npu", ".env.localhost", r"^AUTOBOT_NPU_WORKER_URL=\S+:(\d+)$", 1),
    Pin("npu", _TRACKER_TS, r"'NPU_WORKER_PORT', '(\d+)'", 1),
    Pin("vnc", _TRACKER_TS, r"'VNC_PORT', '(\d+)'", 1),
    Pin("vnc", "autobot-frontend/vite.config.js", r"VITE_DESKTOP_VNC_PORT \|\| '(\d+)'", 1),
    Pin("npu", f"{_NPU_DOCKER}/npu_inference_server.py", r'os\.getenv\("NPU_WORKER_PORT", (\d+)\)', 1),
    Pin("npu", f"{_NPU_DOCKER}/npu_worker_main.py", r'os\.getenv\("NPU_WORKER_PORT", (\d+)\)', 1),
    Pin("npu", "autobot-infrastructure/autobot-npu-worker/manifest.yml", r"(?:port: |localhost:|binds :)(\d+)", 4),
    Pin(
        "vnc",
        "autobot-infrastructure/autobot-vnc/manifest.yml",
        r"^\s*- port: (\d+)\n(?=(?:    .*\n)*?    description: \"Browser client)",
        1,
    ),
    Pin("npu", "autobot-infrastructure/autobot-npu-worker/templates/npu-start.sh", r"^HEALTH_PORT=(\d+)$", 1),
    Pin("npu", "autobot-infrastructure/autobot-npu-worker/templates/npu-status.sh", r"^HEALTH_PORT=(\d+)$", 1),
    Pin("npu", f"{_CONFIG}/complete.yaml", r"^\s*npu_worker: (\d+)$", 1),
    Pin("vnc", f"{_CONFIG}/complete.yaml", r"^\s*vnc: (\d+)$", 1),
    Pin("npu", f"{_CONFIG}/deployment.yml", _SERVICE_BLOCK, 1),
    Pin("npu", f"{_CONFIG}/deployment/distributed.yml", _SERVICE_BLOCK, 1),
    Pin("npu", f"{_CONFIG}/deployment/kubernetes.yml", _SERVICE_BLOCK, 1),
    Pin("npu", f"{_CONFIG}/deployment/local.yml", _SERVICE_BLOCK, 1),
    Pin("npu", f"{_CONFIG}/deployment/local.yml", r"^\s+NPU_WORKER_PORT: (\d+)\b", 1),
    Pin("npu", f"{_CONFIG}/distributed.yaml", r"^    npu_worker:\n(?:      .*\n)*?      port: (\d+)$", 1),
    Pin("npu", f"{_CONFIG}/hyperv-deployment.yaml", r'name: "npu-service"\n\s+port: (\d+)$', 1),
    Pin("npu", f"{_CONFIG}/npu_workers.example.yaml", r'id: "vm-npu-1"\n(?:.*\n)*?\s+port: (\d+)', 1),
    Pin("npu", f"{_CONFIG}/npu_workers.yaml", r"AUTOBOT_NPU_WORKER_HOST\}:(\d+)", 1),
    Pin("npu", f"{_ANSIBLE}/deploy-autobot-native.sh", r"^\s*NPU_WORKER_PORT=(\d+)$", 1),
    Pin("vnc", f"{_ANSIBLE}/deploy-autobot-native.sh", r"^\s*NOVNC_PORT=(\d+)$", 1),
    Pin("npu", f"{_ANSIBLE}/inventory/production.yml", r"^\s*npu_worker_port: (\d+)$", 2),
    Pin("npu", f"{_ANSIBLE}/roles/distributed_setup/defaults/main.yml", r"^\s*npu_worker_port: (\d+)$", 1),
    Pin("npu", f"{_ANSIBLE}/setup-npu-worker.yml", r"^\s*npu_worker_port: (\d+)$", 1),
    Pin("npu", f"{_ANSIBLE}/setup-user-backend.yml", r"^\s*npu_worker_port: (\d+)$", 1),
    Pin("npu", f"{_ANSIBLE}/inventory/group_vars/infrastructure.yml", r"^\s*npu_worker: (\d+)$", 1),
    Pin("vnc", f"{_ANSIBLE}/inventory/group_vars/infrastructure.yml", r"^\s*vnc: (\d+)$", 1),
    Pin("npu", f"{_ANSIBLE}/roles/common/defaults/main.yml", r"^\s*npu_worker: (\d+)$", 1),
    Pin("npu", f"{_ANSIBLE}/roles/npu-worker/defaults/main.yml", r"^npu_port: (\d+)$", 1),
    Pin("npu", f"{_ANSIBLE}/roles/npu-worker/templates/npu-worker.py.j2", r'os\.getenv\("NPU_PORT", "(\d+)"\)', 1),
    Pin("npu", "autobot_shared/env_registry_npu.py", r'"NPU_WORKER_PORT",\n\s+int,\n\s+(\d+),', 1),
    Pin("npu", "autobot_shared/env_registry_service_endpoints.py", _REGISTERED.format("AUTOBOT_NPU_WORKER_PORT"), 1),
    Pin("vnc", "autobot_shared/env_registry_backend_services.py", _REGISTERED.format("AUTOBOT_VNC_PORT"), 1),
)

#: number -> the PortConfig field a reader should use instead. A number equal to its field's value
#: is forbidden outside that field's homes and pins; a RETIRED number (no host serves it) everywhere.
FORBIDDEN: dict[int, str] = {
    8082: "npu_windows",  # #19325
    6081: "vnc",  # #19327: retired -- the browser host's noVNC is port.vnc; nothing listens on 6081
    8081: "npu",  # #19487
    6080: "vnc",  # #19487
}

#: Reasons shared by several KNOWN entries.
_BANNER = "a literal probe or banner in a script that sources no shared library"
_PLAY = "a play literal: Ansible cannot import PortConfig, and no variable for it is declared in the file"
_REPAIR = "literals of a one-off VNC repair script that sources no shared library"
_FIREWALL = "a firewall rule literal"

#: number -> {file: (how many sites, reason)} for a forbidden number that legitimately stays.
#: Shrink-only and per occurrence: a new site in a listed file fails, and so does a stale count.
KNOWN: dict[int, dict[str, tuple[int, str]]] = {
    8082: {
        "autobot-slm-backend/ansible/fix-slm-env-ports.yml": (
            4,
            "a one-off fixer that rewrites a Linux worker env still set to the old wrong 8082 -- "
            "it names the bad value it removes, it does not define the Windows port",
        ),
    },
    8081: {
        f"{_SCRIPTS}/analysis/dns-cache-service.py": (1, "standalone analysis script, no autobot_shared on its path"),
        f"{_SCRIPTS}/deployment/start_all_containers.sh": (2, _BANNER),
        f"{_SCRIPTS}/setup/setup_repair.sh": (4, _BANNER),
        f"{_ANSIBLE}/fix-slm-env-ports.yml": (5, "a one-off fixer naming the value it writes back"),
        f"{_ANSIBLE}/inventory/group_vars/aiml.yml": (5, "firewall rules, service and health entries of the NPU node"),
        f"{_ANSIBLE}/inventory/hosts.yml": (1, "the static inventory's service list"),
        f"{_ANSIBLE}/playbooks/deploy-hybrid-docker.yml": (
            3,
            "the container side of a port published as npu_worker_port",
        ),
        f"{_ANSIBLE}/playbooks/deploy-native-services.yml": (5, _PLAY),
        f"{_ANSIBLE}/playbooks/enroll-node.yml": (1, "the play's own role-to-ports table"),
        f"{_ANSIBLE}/playbooks/health-check.yml": (3, "the fallback of npu_port where no inventory supplies it"),
        f"{_ANSIBLE}/playbooks/system-update.yml": (1, _PLAY),
        f"{_ANSIBLE}/roles/dependency_patching/vars/main.yml": (1, "the role's own health-port table"),
    },
    6080: {
        f"{_CONFIG}/.pre-commit-config.yaml": (1, "a hardcoded-port detector's own pattern"),
        "autobot-infrastructure/shared/docker/compose/docker-compose.playwright-vnc.yml": (
            3,
            "container side of the published port: mapping, listener and its health check",
        ),
        f"{_SCRIPTS}/utilities/fix-vnc-wsl.sh": (3, _REPAIR),
        f"{_ANSIBLE}/inventory/group_vars/backend.yml": (1, _FIREWALL),
        f"{_ANSIBLE}/inventory/group_vars/browser.yml": (1, _FIREWALL),
        f"{_ANSIBLE}/playbooks/enroll-node.yml": (1, "the play's own role-to-ports table"),
    },
}
