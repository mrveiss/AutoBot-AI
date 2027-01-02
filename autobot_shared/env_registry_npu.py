# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Env vars that are read under their live, un-prefixed names (#18094).

NPU worker, SLM and image-generation provider variables predate the
``AUTOBOT_`` prefix and are consumed by deployables that cannot import the
backend (the NPU worker container, the SLM agent). They are registered under
their live names, with no renames, so the registry describes what the code
actually reads. Split out of ``env_registry.py`` for the size-ceiling reason
``env_registry_slm.py`` records.

Registration contract (import side effect, ordering): see ``env_registry``.
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var
from autobot_shared.fleet_constants import FLEET_CODE_SOURCE_DIR
from autobot_shared.network_constants import NetworkConstants


def _register(name: str, type_: type, default, description: str, component: str) -> None:
    register_env_var(EnvVarSpec(name=name, type=type_, default=default, description=description, component=component))


# --- NPU worker --------------------------------------------------------------

_register(
    "NPU_WORKER_PORT",
    int,
    8081,
    "Port the NPU worker listens on (worker) and that `autobot doctor` probes. "
    "AUTOBOT_NPU_WORKER_PORT is the ssot alias and wins in doctor; this bare name "
    "is still honoured so existing deployments keep working.",
    "npu",
)
_register(
    "NPU_WORKER_BIND_HOST",
    str,
    NetworkConstants.BIND_ALL_INTERFACES,
    "Address the NPU worker binds its listener to. Read first by the worker; "
    "falls back to the legacy NPU_WORKER_HOST. Never used to CONNECT to a worker.",
    "npu",
)
_register(
    "NPU_WORKER_HOST",
    str,
    NetworkConstants.BIND_ALL_INTERFACES,
    "Legacy, ambiguous name. In the worker it is the BIND address, used only when "
    "NPU_WORKER_BIND_HOST is unset. Connect-side readers use AUTOBOT_NPU_WORKER_HOST "
    "(ssot); `autobot doctor` still honours this name as a connect host when that is "
    "unset, mapping a 0.0.0.0 bind value to loopback.",
    "npu",
)

# --- SLM ---------------------------------------------------------------------

_register(
    "SLM_NODE_ID",
    str,
    None,
    "This node's own SLM agent id, set per host by slm-agent.service (slm/agent/agent.py also "
    "accepts --node-id); the agent refuses to start without one, so there is no default. "
    "Deprecated as the SLM manager's id (#19322): that is AUTOBOT_SLM_NODE_ID "
    "(MiscConfig.slm_node_id); the backend still honours this name when that one is unset.",
    "slm",
)
_register(
    "SLM_SECRET_KEY",
    str,
    "",
    "SLM JWT signing secret. Empty and unset are equivalent (both mean not configured).",
    "slm",
)
_register(
    "SLM_SERVICE_KEY",
    str,
    "",
    "Key the SLM signs its requests to the backend's internal routes with; Redis holds the same one. "
    "The installer or the builtin updater creates it in slm-secrets.env, once, and never replaces it. "
    "Empty means the SLM refuses to send those requests (#20750).",
    "slm",
)
_register(
    "SLM_SERVICE_ID",
    str,
    "slm-backend",
    "Service id the SLM signs as; the name its key is stored under in Redis (#20750).",
    "slm",
)
_register(
    "SLM_SECRETS_FILE",
    str,
    "",
    "The secrets file the SLM's unit loads, set by the unit itself, so a signing key created while the "
    "SLM runs is found without a restart. Empty means only the environment is read (#20750).",
    "slm",
)
_register(
    "SLM_JWT_SECRET_FILE",
    str,
    "",
    "Path to a file holding the SLM JWT signing secret (the hardened compose overlay's mounted "
    "secret). When set it wins over SLM_SECRET_KEY and the persisted key; set but unreadable or "
    "empty stops startup with an error. Tokens signed with a different key stop verifying (#19368).",
    "slm",
)
_register(
    "AUTOBOT_JWT_SECRET_FILE",
    str,
    "",
    "Path to a file holding the backend JWT signing secret (the hardened compose overlay mounts the same "
    "secret for the SLM's SLM_JWT_SECRET_FILE). When set it wins over AUTOBOT_JWT_SECRET; set but "
    "unreadable or empty stops startup with an error (#19368).",
    "backend",
)
_register(
    "SLM_ENCRYPTION_KEY",
    str,
    "",
    "Key for SLM data-at-rest encryption. Empty and unset are equivalent (not configured).",
    "slm",
)
_register(
    "SLM_ADMIN_PASSWORD",
    str,
    "",
    "SLM admin password, the one name for it (#19318). Its home is SLM_ADMIN_PASSWORD in "
    "slm-secrets.env (install.sh or the slm_manager role generates it). Empty means the SLM "
    "creates the admin with a random password and never resets an existing one. No default "
    "password. AUTOBOT_SLM_ADMIN_PASSWORD is a deprecated alias that only install.sh and "
    "the shared ansible reader honour.",
    "slm",
)
_register(
    "SLM_ADMIN_USERNAME",
    str,
    "admin",
    "Username of the SLM's own admin account (slm_users) that startup creates or finds (#22425). Not "
    "AUTOBOT_ADMIN_USERNAME, which names the backend's autobot_users admin. A reserved name is refused at creation.",
    "slm",
)
_register(
    "SLM_ADMIN_PASSWORD_FILE",
    str,
    "",
    "Path to a file holding the SLM admin password (the hardened compose overlay's mounted "
    "secret). Seeds a fresh install only; an existing admin keeps its stored password (#19368). "
    "Set but unreadable or empty stops the first start with an error.",
    "slm",
)
_register(
    "SLM_AUTH_LOOKUP_CACHE_TTL",
    float,
    60.0,
    "Seconds an SLM process reuses its resolved API-key hashing setting (#19120); other workers follow within it.",
    "slm",
)
_register(
    "SLM_HMAC_API_KEY_SECRET",
    str,
    "",
    (
        "One-time import source for the API-key pepper (#16299, #19120). The pepper lives in "
        "the SLM secrets store (secret slm_hmac_api_key_secret); this value is imported into it "
        "when the store has none. No default: with neither set, creating a key fails closed."
    ),
    "slm",
)
_register(
    "SLM_USERS_DATABASE_URL",
    str,
    None,
    "SQLAlchemy DSN of the SLM admin-users database. Unset falls back to the "
    "slm_users database on the colocated PostgreSQL.",
    "slm",
)
_register(
    "SLM_REPO_PATH",
    str,
    FLEET_CODE_SOURCE_DIR,
    "The SLM's code_source git CHECKOUT (the directory holding .git), never the install root that "
    "contains it (default: fleet_constants.FLEET_CODE_SOURCE_DIR). Read once, in services/git_tracker.py "
    "as DEFAULT_REPO_PATH; drift checks, packaging "
    "and the python-provision playbook path all resolve under it. The provision sudoers rule does not "
    "follow an override (#19204), so leave it at the default unless that rule is changed too (#15708).",
    "slm",
)

# --- NPU embedding CPU fallback (prefixed; read by autobot-backend/npu_cpu_fallback.py) -------------

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_NPU_CPU_FALLBACK_ATTEMPTS",
        type=int,
        default=3,
        description=(
            "Tries the CPU embedding fallback makes when the NPU path fails with a transient error; "
            "values below 1 clamp to 1 (autobot-backend/npu_cpu_fallback.py)."
        ),
        component="npu",
        range=(1, 10),
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_NPU_CPU_FALLBACK_RETRY_DELAY",
        type=float,
        default=0.5,
        description=(
            "Base delay in seconds before the first CPU embedding fallback retry; it doubles per retry, with jitter, "
            "capped at 60 s. Clamped to the range, NaN and inf included (autobot-backend/npu_cpu_fallback.py)."
        ),
        component="npu",
        range=(0.0, 60.0),
    )
)

# --- image-generation providers (credentials; prefer the secrets service) -----

for _name, _provider in (
    ("OPENAI_API_KEY", "OpenAI image"),
    ("FLUX_API_KEY", "Flux"),
    ("STABILITY_API_KEY", "Stability AI"),
):
    _register(
        _name,
        str,
        None,
        f"{_provider} API key for the image-generation plugin. Environment fallback only: "
        "credentials belong in the secrets service.",
        "image_generation",
    )

# --- The backend's attempts on NPU workers (#24454) ---------------------------

_register(
    "AUTOBOT_NPU_ATTEMPT_SHARE",
    float,
    2 / 3,
    "Of the time left for a request, the part one NPU worker gets while another waits behind it (0.5 to 0.9); the "
    "last worker gets all that is left (autobot-backend/services/npu_worker_routing.py).",
    "npu",
)
_register(
    "AUTOBOT_NPU_CONNECT_TIMEOUT_SECONDS",
    float,
    5.0,
    "How long a connection to an NPU worker may take, within the request's own limit "
    "(autobot-backend/services/npu_worker_routing.py).",
    "npu",
)
_register(
    "AUTOBOT_NPU_TASK_TYPES_TTL_SECONDS",
    float,
    600.0,
    "How long the task types an NPU worker listed are believed without being read again "
    "(autobot_shared/npu/worker_requests.py).",
    "npu",
)
_register(
    "AUTOBOT_NPU_LOG_LEVEL_TIMEOUT_SECONDS",
    float,
    5.0,
    "How long the backend waits for an NPU worker when it reads or sets its log level "
    "(autobot-backend/services/npu_worker_logging.py).",
    "npu",
)
