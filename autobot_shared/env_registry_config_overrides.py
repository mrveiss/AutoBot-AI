# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""AUTOBOT_* variables the config loader applies over config.yaml, through its ENV_VAR_MAPPINGS table (#15719)."""

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var
from autobot_shared.log_dir import DEFAULT_LOG_LEVEL

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BACKEND_TIMEOUT",
        type=int,
        default=None,
        description="Backend request timeout. Overrides the same setting of config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BACKEND_MAX_RETRIES",
        type=int,
        default=None,
        description="Backend retry count. Overrides the same setting of config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_BACKEND_STREAMING",
        type=bool,
        default=None,
        description="Stream backend answers. Overrides the same setting of config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_OLLAMA_MODEL",
        type=str,
        default=None,
        description="Deprecated name of AUTOBOT_DEFAULT_LLM_MODEL, only reported by the model reference validator.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHROMADB_PATH",
        type=str,
        default="",
        description="Directory of the local vector store. Blank: config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHROMADB_COLLECTION",
        type=str,
        default="",
        description="Vector store collection. Blank: config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_HNSW_SPACE",
        type=str,
        default="",
        description="Vector index distance measure. Blank: config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_HNSW_CONSTRUCTION_EF",
        type=str,
        default="",
        description="Vector index construction_ef. Blank: config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_HNSW_SEARCH_EF",
        type=str,
        default="",
        description="Vector index search_ef. Blank: config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_HNSW_M",
        type=str,
        default="",
        description="Vector index M. Blank: config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_UI_THEME",
        type=str,
        default=None,
        description="UI theme. Overrides the same setting of config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_UI_FONT_SIZE",
        type=str,
        default=None,
        description="UI font size. Overrides the same setting of config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_UI_LANGUAGE",
        type=str,
        default=None,
        description="UI language. Overrides the same setting of config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_UI_ANIMATIONS",
        type=bool,
        default=None,
        description="UI animations. Overrides the same setting of config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_MAX_MESSAGES",
        type=int,
        default=None,
        description="Most messages a chat keeps. Overrides the same setting of config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_AUTO_SCROLL",
        type=bool,
        default=None,
        description="Scroll chats to the newest message. Overrides the same setting of config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHAT_RETENTION_DAYS",
        type=int,
        default=0,
        description="Days chat conversations are kept; 0 turns retention off.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_LEVEL",
        type=str,
        default=DEFAULT_LOG_LEVEL,
        description="Log level.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_TO_FILE",
        type=bool,
        default=None,
        description="Write the log to a file. Overrides the same setting of config.yaml.",
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LOG_FILE_PATH",
        type=str,
        default=None,
        description="Log file. Overrides the same setting of config.yaml.",
        component="backend",
    )
)
