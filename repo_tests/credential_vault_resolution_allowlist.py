# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Data module for ``repo_tests/credential_vault_resolution_guard_test.py``'s ``ALLOWLIST``.

Split out from the guard itself (#15278) so the guard's own detection logic stays
well under the 600-line file-size limit ``check_python_file_size.py`` enforces on
everything else, mirroring how ``scripts/python_file_size_known_large.py`` was split
from ``scripts/check_python_file_size.py`` for the identical reason (#14547).

Every entry is keyed ``(repo-relative file, ssot_config field name) -> reason``, one
of three classifications:

* ``AUTH_BOOTSTRAP`` -- the credential gates the vault/DB itself, or is the
  platform's own internal-auth token, so vaulting it would be a confused-deputy
  cycle. Genuinely irreducible: not ratcheted.
* ``NOT_A_READ`` -- the regex's only match here is prose (a comment or docstring),
  not a real read. Not ratcheted; currently empty because #15280 taught the scanner
  to strip prose before matching, so this class no longer arises there, but the
  classification stays available for a shape that slips past that.
* ``TRACKED_GAP #NNNN`` -- a real gap, same defect class as #15267/#15268, not yet
  migrated through the vault seam. Tracked in #15276, and its live count is
  ratcheted -- see ``repo_tests/credential_vault_resolution_ratchet_test.py`` --
  because unlike the other two, this class is debt, not a durable classification.

No credential values appear anywhere in this table -- only field names and
source-code file paths, neither of which is a secret.
"""

from __future__ import annotations

_AUTH_BOOTSTRAP = "AUTH_BOOTSTRAP"  # gates the vault/DB itself; vaulting it is circular
_NOT_A_READ = "NOT_A_READ"  # the regex's only match here is prose, not code
_TRACKED = "TRACKED_GAP"  # a real gap, same defect class, named issue tracks its fix

#: ``(repo-relative file, ssot_config field name) -> reason``. No credential values
#: appear anywhere in this table -- only field names and source-code file paths.
ALLOWLIST: dict[tuple[str, str], str] = {
    # --- auth-bootstrap: internal/platform authentication, not a third-party
    # --- provider credential. Same classification IRREDUCIBLE_KEYS documents for
    # --- autobot_internal_api_key in autobot-slm-backend/services/system_secrets_vault.py.
    ("autobot-backend/agents/base_agent.py", "mcp_token"): f"{_AUTH_BOOTSTRAP}: internal MCP server shared secret",
    (
        "autobot-backend/mcp_server/autobot_server.py",
        "mcp_token",
    ): f"{_AUTH_BOOTSTRAP}: internal MCP server shared secret",
    ("autobot-backend/services/execution/claude_code_backend.py", "mcp_token"): (
        f"{_AUTH_BOOTSTRAP}: internal MCP server shared secret"
    ),
    ("autobot-backend/auth_middleware.py", "jwt_secret"): (f"{_AUTH_BOOTSTRAP}: platform user-session signing key"),
    ("autobot-backend/services/ai_line_enforcement.py", "jwt_secret"): (
        f"{_AUTH_BOOTSTRAP}: domain-separated HMAC key derived from the platform session-signing secret"
    ),
    ("autobot-backend/services/slm_client.py", "jwt_secret"): (
        f"{_AUTH_BOOTSTRAP}: platform user-session signing key, reused to mint SLM service JWTs"
    ),
    ("autobot-backend/services/run_jwt.py", "run_jwt_secret"): f"{_AUTH_BOOTSTRAP}: run-worker JWT signing key",
    ("autobot-backend/services/mcp_isolated_runtime.py", "run_jwt_secret"): (
        f"{_AUTH_BOOTSTRAP}: run-worker JWT signing key"
    ),
    ("autobot-backend/middleware/service_auth_enforcement.py", "service_auth_override_token"): (
        f"{_AUTH_BOOTSTRAP}: internal service-to-service auth override"
    ),
    ("autobot-backend/orchestration/dag_executor.py", "slm_auth_token"): (
        f"{_AUTH_BOOTSTRAP}: internal backend-to-SLM service auth token"
    ),
    ("autobot-backend/services/command_extraction_service.py", "slm_auth_token"): (
        f"{_AUTH_BOOTSTRAP}: internal backend-to-SLM service auth token"
    ),
    ("autobot-backend/user_management/config.py", "postgres_password"): (
        f"{_AUTH_BOOTSTRAP}: the vault's own Postgres backing store cannot gate itself"
    ),
    ("autobot-backend/initialization/lifespan.py", "slm_auth_token"): (
        f"{_AUTH_BOOTSTRAP}: internal backend-to-SLM service auth token, same as the two siblings above"
    ),
    ("autobot-backend/user_management/services/seed.py", "admin_password"): (
        f"{_AUTH_BOOTSTRAP}: bootstrap admin-account creation, read before any auth subsystem exists"
    ),
    ("autobot_shared/security/password_weakness.py", "admin_password"): (
        f"{_AUTH_BOOTSTRAP}: same bootstrap admin password as seed.py, checked for weakness"
    ),
    # --- auth-bootstrap: internal data-layer service credentials (Redis/ChromaDB),
    # --- same class as the Postgres password above -- the app's own storage
    # --- layer must be reachable before anything, including the vault, can start.
    ("autobot-backend/api/npu_workers.py", "password"): f"{_AUTH_BOOTSTRAP}: Redis connection password",
    ("autobot-backend/config/defaults.py", "password"): f"{_AUTH_BOOTSTRAP}: Redis connection password",
    ("autobot-backend/config/manager_stub.py", "password"): f"{_AUTH_BOOTSTRAP}: Redis connection password",
    ("autobot-backend/config/service_config.py", "password"): f"{_AUTH_BOOTSTRAP}: Redis connection password",
    ("autobot-backend/knowledge/base.py", "password"): f"{_AUTH_BOOTSTRAP}: Redis connection password",
    ("autobot-slm-backend/services/redis_cli_auth.py", "password"): f"{_AUTH_BOOTSTRAP}: Redis connection password",
    ("autobot-slm-backend/services/replication.py", "password"): f"{_AUTH_BOOTSTRAP}: Redis connection password",
    ("autobot-backend/utils/async_chromadb_client.py", "chromadb_auth_token"): (
        f"{_AUTH_BOOTSTRAP}: internal ChromaDB data-layer service credential"
    ),
    ("autobot-backend/utils/chromadb_auth.py", "chromadb_auth_token"): (
        f"{_AUTH_BOOTSTRAP}: internal ChromaDB data-layer service credential"
    ),
    ("autobot-backend/utils/chromadb_client.py", "chromadb_auth_token"): (
        f"{_AUTH_BOOTSTRAP}: internal ChromaDB data-layer service credential"
    ),
    # #16375: the verifier half. The canonical copy is the SLM's SystemSecret
    # (mirrored to the System vault); deploys deliver it into backend.env, and it
    # is compared on every 15s scrape -- a vault read per scrape is not the design.
    # In docker-compose (local/dev) the value is generated by docker/secrets-init.sh,
    # not the SLM: no path delivers SLM secrets into compose containers. Recorded in
    # docs/developer/ARCHITECTURE_EXCEPTIONS.md and THREAT_MODEL.md section 4.
    ("autobot-backend/monitoring/prometheus_scrape_auth.py", "prometheus_scrape_token"): (
        f"{_AUTH_BOOTSTRAP}: internal Prometheus scrape credential, verified per request; "
        "compose-only generation outside the SLM is a recorded exception (local/dev)"
    ),
}
