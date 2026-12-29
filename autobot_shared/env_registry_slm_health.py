# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""SLM node-health AUTOBOT_* environment variable registrations (#19292).

A sibling of ``env_registry_slm.py``, imported from its end: that module has
too little room under the 600-line limit for these five, and
``env_registry.py`` sits at its grandfathered ceiling, so it cannot take
another sibling import line either.

Registration contract (import side effect, ordering): see ``env_registry``.
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var


def _register(name: str, default: int, description: str, range_: tuple) -> None:
    register_env_var(
        EnvVarSpec(name=name, type=int, default=default, description=description, component="slm", range=range_)
    )


_register(
    "AUTOBOT_NODE_RESOURCE_DEGRADED_PCT",
    80,
    "CPU, memory or disk percent above which a heartbeat sample counts as resource "
    "pressure (node DEGRADED, reason resource_pressure) once the dwell below is met "
    "(autobot-slm-backend/services/node_health_status.py, #19292).",
    (1, 100),
)

_register(
    "AUTOBOT_NODE_RESOURCE_ERROR_PCT",
    95,
    "CPU, memory or disk percent above which a heartbeat sample counts toward node "
    "ERROR once the dwell below is met. Clamped to at least the degraded level "
    "(autobot-slm-backend/services/node_health_status.py, #19292).",
    (1, 100),
)

_register(
    "AUTOBOT_NODE_RESOURCE_ENTER_SAMPLES",
    3,
    "Consecutive heartbeat samples worse than a node's current resource level before "
    "its status worsens. 1 restores the old follow-one-sample behaviour that let a "
    "single CPU burst flap the node (autobot-slm-backend/services/node_health_status.py, #19292).",
    (1, 1000),
)

_register(
    "AUTOBOT_NODE_RESOURCE_EXIT_SAMPLES",
    3,
    "Consecutive heartbeat samples better than a node's current resource level before "
    "its status recovers, so recovery is damped too "
    "(autobot-slm-backend/services/node_health_status.py, #19292).",
    (1, 1000),
)

_register(
    "AUTOBOT_SELF_HEARTBEAT_STANDDOWN_BEATS",
    2,
    "The agent's own heartbeat intervals (as it reports them, else the fleet's) that a real "
    "slm-agent's last beat on a self-managed node (the SLM "
    "manager) keeps the SLM's local self-heartbeat stood down, so the node has one "
    "heartbeat source. 2 tolerates one missed agent beat; the local loop resumes after "
    "that (autobot-slm-backend/services/compose_fleet.py, #19292).",
    (1, 1000),
)

_register(
    "AUTOBOT_SELF_HEARTBEAT_AGENT_INTERVAL_MAX_S",
    3600,
    "Largest heartbeat interval, in seconds, the SLM accepts from a real slm-agent's own "
    "report when sizing the self-heartbeat stand-down window; a larger, zero or non-integer "
    "report falls back to the fleet's interval, so a misreporting agent cannot freeze the "
    "manager node's status (autobot-slm-backend/services/compose_fleet.py, #19292).",
    (1, 86400),
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DOCKER_PROXY_URL",
        type=str,
        default=None,
        description="Where the SLM reaches the limited Docker proxy on a compose stack (#20629).",
        component="slm",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DOCKER_PROXY_TOKEN",
        type=str,
        default=None,
        description="What the SLM presents to the limited Docker proxy, from docker/generate-secrets.sh (#20629).",
        component="slm",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DOCKER_SLM_HTTP_PORT",
        type=int,
        default=8080,
        description="Host port the compose SLM GUI publishes plain HTTP on; the frontend holds 80 (#20620).",
        component="slm",
        range=(1, 65535),
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DOCKER_SLM_BIND_ADDRESS",
        type=str,
        default="127.0.0.1",
        description="Host address the compose SLM GUI publishes on. Use TLS before opening it to the network (#20620).",
        component="slm",
    )
)
register_env_var(
    EnvVarSpec(
        name="SLM_UPDATE_PROGRESS_STALL_SECONDS",
        type=int,
        default=600,
        description="Seconds a live self-update's log may stay still before the page reports it as quiet (#20254).",
        component="slm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SLM_REFUSED_SESSION_AUDIT_WINDOW_S",
        type=int,
        default=300,
        description="Seconds between audit records of one person's refused non-admin SLM sessions (#20664).",
        component="slm",
        range=(1, 86400),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SLM_KEY_FINDING_CHECK_INTERVAL_S",
        type=float,
        default=60.0,
        description=(
            "Seconds between database checks when the backend refuses the SLM's internal API key: a burst "
            "of refused calls records the one key-mismatch finding without a query per call (#20750)."
        ),
        component="slm",
        range=(1, 86400),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SERVICE_RESTART_SETTLE_S",
        type=int,
        default=600,
        description=(
            "Seconds of continuous uptime (running or completed on every heartbeat) before the reconciler "
            "clears a service's restart count. A unit that fails, crash-loops or restarts within this period "
            "keeps counting toward MAX_SERVICE_RESTART_ATTEMPTS, so a crash loop ends in the exhaustion event "
            "instead of restarting forever. Clamped to 60-86400: one healthy heartbeat is never enough (#20796)."
        ),
        component="slm",
        range=(60, 86400),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_UNIT_SETTLE_SECONDS",
        type=float,
        default=30.0,
        description=(
            "Seconds a just-restarted service without a health URL must keep running before code sync "
            "calls it confirmed. Raising it catches a later crash; each resolve then takes that much longer "
            "(autobot-slm-backend/services/restart_outcome.py, #24021)."
        ),
        component="slm",
        range=(1.0, 600.0),
    )
)
