# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SLM API Package

FastAPI routers for the SLM backend.
"""

from .agent_ledger import router as agent_ledger_router
from .agents import router as agents_router
from .api_keys import router as api_keys_router
from .app_logs import router as app_logs_router
from .auth import router as auth_router
from .autobot_teams import router as autobot_teams_router
from .autobot_users import router as autobot_users_router
from .blue_green import router as blue_green_router
from .browser import router as browser_router
from .capability_profile import router as capability_profile_router
from .code_rollback import router as code_rollback_router
from .code_sync import router as code_sync_router
from .config import node_config_router
from .config import router as config_router
from .deployments import router as deployments_router
from .discovery import router as discovery_router
from .errors import router as errors_router
from .events import router as events_router
from .external_agents import router as external_agents_router
from .first_admin_internal import router as first_admin_internal_router
from .gpu import router as gpu_router
from .health import router as health_router
from .infrastructure import router as infrastructure_router
from .legacy_email_internal import router as legacy_email_internal_router
from .llm_config import router as llm_config_router
from .maintenance import router as maintenance_router
from .mfa import router as mfa_router
from .monitoring import router as monitoring_router
from .node_post_sync import router as node_post_sync_router
from .node_post_sync import runs_router as post_sync_runs_router
from .nodes import router as nodes_router
from .nodes_execution import router as nodes_execution_router
from .nodes_redis_cli import router as nodes_redis_cli_router
from .npu import router as npu_router
from .orchestration import router as orchestration_router
from .rdp import node_rdp_router, rdp_router
from .redis_service import router as redis_service_router
from .scim import router as scim_router
from .secrets import router as secrets_router
from .secrets_backup_status import router as secrets_backup_status_router
from .security import router as security_router
from .self_model import router as self_model_router
from .services import fleet_router as fleet_services_router
from .services import read_router as services_read_router
from .services import router as services_router
from .settings import router as settings_router
from .setup_wizard import router as setup_wizard_router
from .slm_users import router as slm_users_router
from .sso import router as sso_router
from .sso_auth import router as sso_auth_router
from .stale_sync_files import router as stale_sync_files_router
from .stale_sync_files_internal import router as stale_sync_files_internal_router
from .stateful import router as stateful_router
from .tls import node_tls_router, tls_router
from .tts_worker_config import router as tts_worker_config_router
from .update_report import router as update_report_router
from .updates import router as updates_router
from .vnc import node_vnc_router, vnc_router
from .vnc_proxy import ws_router as vnc_proxy_ws_router
from .websocket import router as websocket_router

# #22144: the VNC proxy websocket rides ``websocket_router`` (``/ws/vnc/{id}``): the same unguarded-by-dependency
# mount, and the handler authenticates and authorizes itself.
websocket_router.include_router(vnc_proxy_ws_router)

# #16281: a node's GPU state belongs to the monitoring surface, so it is served as
# /api/monitoring/gpu/nodes. Its guard is NOT inherited from monitoring_router,
# which declares no dependencies of its own: it is the include-level
# `dependencies=_SM` (require_service_management) main.py attaches when it
# includes monitoring_router, plus the route's own get_current_user. A route
# mounted here gets exactly that and nothing more. Mounted here because
# api/monitoring.py and main.py are both at their file-size ceilings.
monitoring_router.include_router(gpu_router)

# #18391: the agent ledger is install-wide monitoring, so it is served as
# /api/monitoring/agent-ledger/*. Guard = main.py's include-level `_SM` on
# monitoring_router, plus the router's own admin-only `ADMIN_SYSTEM` dependency
# on every route. Mounted here because main.py is at its file-size ceiling.
monitoring_router.include_router(agent_ledger_router)

# #11302, #22159: the application logs of a node, served as /api/monitoring/app-logs. Guard = main.py's include-level
# `_SM` on monitoring_router, plus `ADMIN_SYSTEM` on every route of the router.
monitoring_router.include_router(app_logs_router)

# #15495: a node's capability profile belongs on the node resource itself, so
# it is served as /api/nodes/{node_id}/capability-profile, inheriting
# nodes_router's own include-level auth from main.py. Mounted here rather
# than added to api/nodes.py because that file is at its file-size ceiling.
nodes_router.include_router(capability_profile_router)
# #22277: the connected self-model, served as /api/nodes/self-model/... (same reason: api/nodes.py is at its ceiling).
nodes_router.include_router(self_model_router)
# #10200: on the unauthenticated health router because the route checks the internal key itself.
health_router.include_router(first_admin_internal_router)
# #18395: the legacy-email listing and approved rewrite; same router, same reason (the routes check the key).
health_router.include_router(legacy_email_internal_router)

# #17455: node-level post-sync (POST /api/nodes/{node_id}/sync) and the recorded-run
# read (GET /api/code-sync/post-sync-runs/{run_id}) are mounted on the routers that
# carry POST /api/code-sync/roles/{role_name}/sync's include-level auth (main.py:
# _SM_OR_AGENT on both). Mounted here, not added to api/nodes.py or api/code_sync.py,
# which sit at their file-size ceilings.
nodes_router.include_router(node_post_sync_router)
nodes_execution_router.include_router(nodes_redis_cli_router)  # #23853: same permission, node check and audit
code_sync_router.include_router(post_sync_runs_router)
code_sync_router.include_router(update_report_router)
code_sync_router.include_router(code_rollback_router)  # #20214: rollback to a chosen commit
code_sync_router.include_router(stale_sync_files_router)  # #22033: stale old-target files, admin trigger
# #22033: the backend's approved-removal call; the router checks the internal key itself (as the first-admin one does)
health_router.include_router(stale_sync_files_internal_router)

__all__ = [
    "agents_router",
    "browser_router",
    "api_keys_router",
    "auth_router",
    "nodes_router",
    "nodes_execution_router",
    "deployments_router",
    "settings_router",
    "errors_router",
    "events_router",
    "external_agents_router",
    "health_router",
    "llm_config_router",
    "secrets_backup_status_router",
    "stateful_router",
    "updates_router",
    "websocket_router",
    "services_router",
    "services_read_router",
    "fleet_services_router",
    "maintenance_router",
    "mfa_router",
    "monitoring_router",
    "blue_green_router",
    "node_rdp_router",
    "rdp_router",
    "node_vnc_router",
    "vnc_proxy_ws_router",
    "vnc_router",
    "node_tls_router",
    "tls_router",
    "tts_worker_config_router",
    "security_router",
    "code_sync_router",
    "orchestration_router",
    "config_router",
    "node_config_router",
    "discovery_router",
    "npu_router",
    "infrastructure_router",
    "slm_users_router",
    "autobot_users_router",
    "autobot_teams_router",
    "sso_router",
    "scim_router",
    "secrets_router",
    "setup_wizard_router",
    "sso_auth_router",
    "redis_service_router",
]
