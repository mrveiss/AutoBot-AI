# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""VNC desktop AUTOBOT_* environment variable registrations (#22144, #22145).

Split out of ``env_registry_backend_services.py`` so that file stays under its size limit.
Registration contract (import side effect, ordering): see ``env_registry`` (#16415).
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_UPSTREAM_SCHEME",
        type=str,
        default="https",
        description=(
            "Scheme of the upstream noVNC/websockify endpoints the backend probes and proxies "
            "(api/vnc_proxy.py, and the SLM backend proxy in autobot-slm-backend/api/vnc_proxy.py). "
            "websockify runs --ssl-only, so the default is https; the WebSocket scheme "
            "follows (https->wss, http->ws)."
        ),
        component="desktop",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_OBSERVATION_TIMEOUT_S",
        type=int,
        default=1,
        description=(
            "Seconds the VNC proxy waits when it posts an observation event to the MCP bridge "
            "(api/vnc_proxy.py). Fire-and-forget, so short."
        ),
        component="desktop",
        range=(1, 60),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_OBSERVATION_TTL_S",
        type=int,
        default=3600,
        description=(
            "Seconds the recent VNC observations stay in Redis after the last one (services/vnc_observations.py)."
        ),
        component="desktop",
        range=(60, 86400),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_STATUS_PROBE_TIMEOUT_S",
        type=int,
        default=5,
        description=(
            "Seconds the VNC proxy waits for the upstream noVNC page when reporting status (api/vnc_proxy.py)."
        ),
        component="desktop",
        range=(1, 120),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_CLIENT_CONNECT_TIMEOUT_S",
        type=int,
        default=10,
        description=(
            "Seconds to open and authenticate an RFB connection to a /secrets host for a chat Desktop control "
            "(api/vnc_rfb_client.py)."
        ),
        component="desktop",
        range=(1, 120),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_CLIENT_FRAME_TIMEOUT_S",
        type=int,
        default=15,
        description=(
            "Seconds to wait for the framebuffer after a screenshot request to a /secrets host "
            "(api/vnc_rfb_client.py)."
        ),
        component="desktop",
        range=(1, 300),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_CLIENT_MAX_FRAMEBUFFER_BYTES",
        type=int,
        default=67108864,
        description=(
            "Largest framebuffer rectangle, in bytes, a screenshot read accepts before refusing "
            "(api/vnc_rfb_client.py)."
        ),
        component="desktop",
        range=(1048576, 1073741824),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_INPUT_STEP_DELAY_S",
        type=float,
        default=0.02,
        description=(
            "Seconds between synthesised input events (click press/release, drag path points) sent to a "
            "/secrets host, so the remote server applies them in order (api/vnc_host_actions.py)."
        ),
        component="desktop",
        range=(0.0, 5.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_CLIENT_MAX_TEXT_BYTES",
        type=int,
        default=1048576,
        description=(
            "Largest desktop name or server clipboard text, in bytes, an RFB connection to a /secrets host "
            "accepts before refusing it (api/vnc_rfb_client.py)."
        ),
        component="desktop",
        range=(1024, 67108864),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_REGISTRY_TTL_SECONDS",
        type=int,
        default=60,
        description=(
            "Seconds the desktop VM endpoint read from the SLM's registered VNC nodes is reused "
            "(services/slm_vnc_registry.py). The node's password is never cached."
        ),
        component="desktop",
        range=(1, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_AUTH_MAX_REASON_BYTES",
        type=int,
        default=65536,
        description=(
            "Largest failure-reason string, in bytes, an upstream VNC server may send during the RFB security "
            "handshake before the proxy refuses it unread (autobot_shared/vnc_rfb_auth.py)."
        ),
        component="desktop",
        range=(1, 1048576),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_PROXY_CONNECT_TIMEOUT_S",
        type=int,
        default=10,
        description=(
            "Seconds the SLM backend's same-origin VNC proxy waits for a node's websockify handshake "
            "(autobot-slm-backend/api/vnc_proxy.py)."
        ),
        component="desktop",
        range=(1, 120),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_PROXY_MAX_MESSAGE_BYTES",
        type=int,
        default=16777216,
        description=(
            "Largest single websocket message, in bytes, the SLM backend's VNC proxy accepts from a node's "
            "websockify (one framebuffer update). A larger message closes the session."
        ),
        component="desktop",
        range=(65536, 268435456),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_PROXY_SESSION_CHECK_INTERVAL_S",
        type=int,
        default=30,
        description=(
            "Seconds between two checks of the session while the SLM backend's desktop relay runs "
            "(autobot-slm-backend/api/vnc_proxy.py)."
        ),
        component="desktop",
        range=(1, 60),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_PROXY_SESSION_CHECK_TIMEOUT_S",
        type=int,
        default=10,
        description=("Longest one session check of the SLM backend's desktop relay may take, in seconds."),
        component="desktop",
        range=(1, 30),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_PROXY_SESSION_CHECK_RETRY_DELAY_S",
        type=int,
        default=5,
        description=(
            "Seconds after a session check that could not be read until the SLM backend's desktop relay looks "
            "again; when that check fails too, the relay closes."
        ),
        component="desktop",
        range=(1, 30),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_PROXY_CLOSE_TIMEOUT_S",
        type=int,
        default=1,
        description=("Seconds the SLM backend's desktop relay waits for each side to close before it stops waiting."),
        component="desktop",
        range=(1, 10),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_RELAY_HANDSHAKE_TIMEOUT_S",
        type=int,
        default=15,
        description=(
            "Seconds the shared VNC relay allows for the RFB handshake on both legs (the VNC server and the "
            "browser) before it refuses the session as a handshake failure (autobot_shared/vnc_relay.py). "
            "Applies to the user backend and the SLM backend alike."
        ),
        component="desktop",
        range=(1, 300),
    )
)

register_env_var(
    EnvVarSpec(
        name="SLM_PUBLIC_API_PREFIX",
        type=str,
        default="/slm/api",
        description=(
            "Browser-facing prefix of the SLM API behind the reverse proxy (nginx serves it at /slm/api and "
            "strips it to /api). The same-origin VNC proxy path handed to the browser is built on it "
            "(autobot-slm-backend/config.py, services/vnc_proxy_target.py)."
        ),
        component="slm",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_CLIENT_PATH",
        type=str,
        default="/vnc.html",
        description=(
            "Path of the noVNC client page on a websockify host (config.port.vnc_client_path). The backend "
            "proxy route and upstream fetch/probe (api/vnc_proxy.py) and the ssot vnc_url/browser_vnc_url use it; "
            "sync-env.sh maps it to VITE_VNC_CLIENT_PATH for the main frontend (the SLM draws the desktop itself)."
        ),
        component="desktop",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_VNC_SECURITY_TYPES",
        type=str,
        default="VncAuth,TLSVnc",
        description=(
            "Login methods a VNC server is started with (TigerVNC -SecurityTypes; config.misc.vnc_login_methods). "
            "It must name VncAuth and no method without a password, or no server is started. "
            "The Ansible role vnc adds X509Vnc, because it installs the certificate that needs."
        ),
        component="desktop",
    )
)
