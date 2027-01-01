# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Where the services answer: the host and port settings of ``VMConfig``, ``PortConfig`` and ``TLSSettings`` (#16554).

They are read through ``alias=`` in those settings classes, which hold the working default. A default here
that differs fails ``repo_tests/env_planes_agree_on_defaults_17419_test.py``.

Registration contract (import side effect, ordering): see ``env_registry`` (#16415).
"""

from __future__ import annotations

from autobot_shared.env_registry_core import REGISTRY, EnvVarSpec, register_env_var
from autobot_shared.service_url import service_url

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_FRONTEND_HOST",
        type=str,
        default="127.0.0.1",
        description="Host the frontend is served from.",
        component="network",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_FRONTEND_PORT",
        type=int,
        default=5173,
        description="Port of the Vite development server; nginx uses AUTOBOT_FRONTEND_HTTP_PORT or the TLS port.",
        component="network",
        range=(1, 65535),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_NPU_WORKER_HOST",
        type=str,
        default="127.0.0.1",
        description="Host clients dial to reach the NPU worker.",
        component="network",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_NPU_WORKER_PORT",
        type=int,
        default=8081,
        description="Port clients dial to reach the NPU worker.",
        component="network",
        range=(1, 65535),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AI_STACK_HOST",
        type=str,
        default="127.0.0.1",
        description="Host clients dial to reach the AI Stack.",
        component="network",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_AI_STACK_PORT",
        type=int,
        default=8080,
        description="Port clients dial to reach the AI Stack.",
        component="network",
        range=(1, 65535),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_OLLAMA_HOST",
        type=str,
        default="127.0.0.1",
        description="Host of the Ollama server: a name or address, not a URL.",
        component="network",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_OLLAMA_PORT",
        type=int,
        default=11434,
        description="Port of the Ollama server.",
        component="network",
        range=(1, 65535),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BACKEND_TLS_ENABLED",
        type=bool,
        default=False,
        description="Clients reach the backend over https and wss instead of http and ws.",
        component="network",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BACKEND_TLS_PORT",
        type=int,
        default=8443,
        description="Port of the backend's TLS listener; used with AUTOBOT_BACKEND_TLS_ENABLED.",
        component="network",
        range=(1, 65535),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHROMADB_HOST",
        type=str,
        default="127.0.0.1",
        description=(
            "ChromaDB host. Blank in the settings: the local store. The SLM service registry reads it blank when "
            "unset."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TTS_WORKER_HOST",
        type=str,
        default="127.0.0.1",
        description="Host of the text-to-speech worker. The SLM service registry reads it blank when unset.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_OLLAMA_ENDPOINT",
        type=str,
        default=service_url(REGISTRY["AUTOBOT_OLLAMA_HOST"].default, REGISTRY["AUTOBOT_OLLAMA_PORT"].default),
        description="URL of the Ollama server.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHROMADB_PORT",
        type=int,
        default=8100,
        description="Port of the ChromaDB server.",
        component="network",
        range=(1, 65535),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_TTS_WORKER_PORT",
        type=int,
        default=8083,
        description="Port of the text-to-speech worker.",
        component="network",
        range=(1, 65535),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_FRONTEND_TLS_PORT",
        type=int,
        default=443,
        description="Port of the frontend over HTTPS.",
        component="network",
        range=(1, 65535),
    )
)
