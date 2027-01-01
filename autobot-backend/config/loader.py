#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Configuration loading and merging logic.
"""

import json
import logging  # stdlib: avoids deadlock — config is on the logging-manager init path (GH#7765 pattern)
import os
from pathlib import Path
from typing import Any, Dict, List, Tuple

import yaml

from autobot_shared.pass_through import PassThroughError
from config.defaults import get_default_config
from constants.threshold_constants import StringParsingConstants

logger = logging.getLogger(__name__)

# Module-level constants for O(1) lookups (Issue #326)
YAML_FILE_EXTENSIONS = {".yaml", ".yml"}

# Issue #665: Environment variable mappings extracted as module-level constant
# for apply_env_overrides function to reduce function length
ENV_VAR_MAPPINGS = {
    # Backend configuration
    # bind address; AUTOBOT_BACKEND_HOST is the dialed host, not a bind setting (#18810)
    "AUTOBOT_BACKEND_BIND_HOST": ["backend", "server_host"],
    "AUTOBOT_BACKEND_PORT": ["backend", "server_port"],
    "AUTOBOT_BACKEND_TIMEOUT": ["backend", "timeout"],
    "AUTOBOT_BACKEND_MAX_RETRIES": ["backend", "max_retries"],
    "AUTOBOT_BACKEND_STREAMING": ["backend", "streaming"],
    # LLM configuration
    "AUTOBOT_OLLAMA_HOST": ["backend", "llm", "local", "providers", "ollama", "host"],
    "AUTOBOT_DEFAULT_LLM_MODEL": [
        "backend",
        "llm",
        "local",
        "providers",
        "ollama",
        "selected_model",
    ],
    "AUTOBOT_OLLAMA_ENDPOINT": [
        "backend",
        "llm",
        "local",
        "providers",
        "ollama",
        "endpoint",
    ],
    # Redis configuration
    "AUTOBOT_REDIS_HOST": ["memory", "redis", "host"],
    "AUTOBOT_REDIS_PORT": ["memory", "redis", "port"],
    "AUTOBOT_REDIS_DB_MAIN": ["memory", "redis", "db"],
    "AUTOBOT_REDIS_PASSWORD": ["memory", "redis", "password"],
    # Knowledge base vector store (#23767); knowledge/chroma_settings.py refuses a value that hides existing vectors
    "AUTOBOT_CHROMADB_PATH": ["memory", "chromadb", "path"],
    "AUTOBOT_CHROMADB_COLLECTION": ["memory", "chromadb", "collection_name"],
    "AUTOBOT_HNSW_SPACE": ["memory", "chromadb", "hnsw", "space"],
    "AUTOBOT_HNSW_CONSTRUCTION_EF": ["memory", "chromadb", "hnsw", "construction_ef"],
    "AUTOBOT_HNSW_SEARCH_EF": ["memory", "chromadb", "hnsw", "search_ef"],
    "AUTOBOT_HNSW_M": ["memory", "chromadb", "hnsw", "M"],
    # UI configuration
    "AUTOBOT_UI_THEME": ["ui", "theme"],
    "AUTOBOT_UI_FONT_SIZE": ["ui", "font_size"],
    "AUTOBOT_UI_LANGUAGE": ["ui", "language"],
    "AUTOBOT_UI_ANIMATIONS": ["ui", "animations"],
    # Chat configuration
    "AUTOBOT_CHAT_MAX_MESSAGES": ["chat", "max_messages"],
    "AUTOBOT_CHAT_AUTO_SCROLL": ["chat", "auto_scroll"],
    "AUTOBOT_CHAT_RETENTION_DAYS": ["chat", "message_retention_days"],
    # Logging configuration
    "AUTOBOT_LOG_LEVEL": ["logging", "log_level"],
    "AUTOBOT_LOG_TO_FILE": ["logging", "log_to_file"],
    "AUTOBOT_LOG_FILE_PATH": ["logging", "log_file_path"],
}


#: Config files whose last load failed -> the error's type name. Such a layer is NOT applied, so
#: api/config_layers_health.py reports it in health (#18843).
_LAYER_FAILURES: Dict[str, str] = {}


def config_layer_failures() -> Dict[str, str]:
    """``{file path: error type}`` for every config file whose most recent load failed (#18843)."""
    return dict(_LAYER_FAILURES)


def unshared(node: Any) -> Any:
    """A copy of *node* in which no two keys hold the same object: YAML aliases are written out apart.

    A shared mapping changed or removed at one key would silently change the other, and ``deepcopy`` keeps sharing.
    """
    if isinstance(node, dict):
        return {key: unshared(value) for key, value in node.items()}
    if isinstance(node, list):
        return [unshared(item) for item in node]
    return node


#: Settings removed on purpose, mapped to the issue that retired them. A file that still has one is told once.
RETIRED_CONFIG_KEYS: Dict[Tuple[str, ...], int] = {("memory", "redis", "enabled"): 23734, ("redis", "enabled"): 23734}
_WARNED_RETIRED: set[Tuple[str, Tuple[str, ...]]] = set()


def warn_retired_keys(settings: Any, source: Path) -> None:
    """Warn, once per file and key, that *source* still carries a retired setting. The value is ignored."""
    for path, issue in RETIRED_CONFIG_KEYS.items():
        node = settings
        for key in path[:-1]:
            node = node.get(key) if isinstance(node, dict) else None
        seen = (str(source), path)
        if isinstance(node, dict) and path[-1] in node and seen not in _WARNED_RETIRED:
            _WARNED_RETIRED.add(seen)
            logger.warning(
                "Setting '%s' is retired (#%s) and ignored; remove it from %s", ".".join(path), issue, source
            )


def load_yaml_config(config_file: Path) -> Dict[str, Any]:
    """Load base configuration from YAML file and merge with defaults.

    Always starts with default config and merges the YAML on top.
    This ensures all required config keys have sensible defaults even
    if they're not present in the YAML file (Issue #9232).
    """
    defaults = get_default_config()

    if not config_file.exists():
        logger.info("Base configuration file not found: %s, using defaults", config_file)
        _LAYER_FAILURES.pop(str(config_file), None)
        return defaults

    try:
        with open(config_file, "r", encoding="utf-8") as f:
            yaml_config = yaml.safe_load(f) or {}
        _validate_depth(yaml_config, MAX_CONFIG_DEPTH, 0)  # an alias to itself must not reach the copy
        yaml_config = unshared(yaml_config)
        warn_retired_keys(yaml_config, config_file)
        logger.info("Base configuration loaded from %s", config_file)
        # Merge YAML config on top of defaults (YAML overrides defaults)
        merged = deep_merge(defaults, yaml_config)
        _LAYER_FAILURES.pop(str(config_file), None)
        return merged
    except Exception as e:
        _LAYER_FAILURES[str(config_file)] = type(e).__name__
        logger.error("Failed to load YAML configuration %s, its settings are NOT applied: %s", config_file, e)
        return defaults


def _check_settings(settings: Any, settings_file: Path) -> None:
    """Raise ValueError naming *settings_file* when its content cannot be merged (#18843).

    Raised, not skipped: a load that went on without the user's settings would let the next
    settings save overwrite the file with defaults.
    """
    try:
        if not isinstance(settings, dict):
            raise ValueError(f"the top level is a {type(settings).__name__}, not a mapping")
        _validate_depth(settings, MAX_CONFIG_DEPTH, 0)
    except ValueError as e:
        _LAYER_FAILURES[str(settings_file)] = type(e).__name__
        raise ValueError(f"User settings file {settings_file} cannot be used: {e}") from e


def load_json_settings(settings_file: Path) -> Dict[str, Any]:
    """Load user settings from JSON file.

    Raises:
        ValueError: valid JSON that cannot be merged (not a mapping, or nested too deeply)
    """
    if not settings_file.exists():
        logger.debug("Settings file not found: %s", settings_file)
        _LAYER_FAILURES.pop(str(settings_file), None)
        return {}

    try:
        with open(settings_file, "r", encoding="utf-8") as f:
            settings = json.load(f)
    except Exception as e:
        _LAYER_FAILURES[str(settings_file)] = type(e).__name__
        logger.error("Failed to load JSON settings %s, they are NOT applied: %s", settings_file, e)
        return {}
    _check_settings(settings, settings_file)
    warn_retired_keys(settings, settings_file)
    _LAYER_FAILURES.pop(str(settings_file), None)
    logger.info("User settings loaded from %s", settings_file)
    return settings


class ConfigFileUnloadableError(PassThroughError, ValueError):
    """A write refused because the file on disk cannot be loaded. The message is safe to show a client."""

    def __init__(
        self, path: Path, problem: str = "cannot be loaded, so it was not changed. Repair the file, then save again."
    ) -> None:
        super().__init__(f"{path.name} {problem}")


#: A write whose content was built before the repaired file was loaded.
REPAIRED_SINCE_LOAD = "was repaired after it was loaded, so it was not changed. Reload, then save again."


def require_loadable(path: Path) -> Dict[str, Any]:
    """What the config file *path* holds now, ``{}`` when there is none; every writer calls this first (#23738).

    Reads the file rather than ``_LAYER_FAILURES``: another process may have repaired or broken it since the
    last load here. BLOCKING; call under the file lock.

    Raises:
        ConfigFileUnloadableError: the file is there and a load would not apply it
    """
    try:
        with open(path, encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {} if path.suffix.lower() in YAML_FILE_EXTENSIONS else json.load(handle)
        if not isinstance(data, dict):
            raise ValueError(f"the top level is a {type(data).__name__}, not a mapping")
        _validate_depth(data, MAX_CONFIG_DEPTH, 0)
        data = unshared(data)
    except FileNotFoundError:
        return {}
    except ConfigTooDeepError as e:  # names keys only, so a person knows what to repair
        logger.error("%s: %s", path, e)
        raise ConfigFileUnloadableError(path, f"was not changed. {e}. Repair the file, then save again.") from e
    except Exception as e:
        # The type only: a parser's message quotes the offending line, which may hold a secret.
        logger.error("%s cannot be loaded, so nothing is written over it: %s", path, type(e).__name__)
        raise ConfigFileUnloadableError(path) from e
    return data


#: Nesting a config layer may have (#3931 DoS guard).
MAX_CONFIG_DEPTH = 10


class ConfigTooDeepError(ValueError):
    """A config layer nests deeper than ``MAX_CONFIG_DEPTH``."""


def _too_deep(max_depth: int, key_path: Tuple[str, ...]) -> ConfigTooDeepError:
    """The depth error, naming the key path that went over the limit (#18843)."""
    return ConfigTooDeepError(
        f"Config nesting depth exceeds maximum of {max_depth} at {'.'.join(key_path) or '<root>'}"
    )


def deep_merge(
    base: Dict[str, Any],
    override: Dict[str, Any],
    max_depth: int = MAX_CONFIG_DEPTH,
    current_depth: int = 0,
    key_path: Tuple[str, ...] = (),
) -> Dict[str, Any]:
    """Deep merge two dictionaries with depth protection, override taking precedence.

    Args:
        base: Base dictionary to merge into
        override: Dictionary with override values
        max_depth: Maximum nesting depth allowed (default: 10)
        current_depth: Current recursion depth (internal use)
        key_path: Keys leading to ``override`` (internal use, for the error)

    Raises:
        ValueError: If nesting depth exceeds max_depth
    """
    if current_depth > max_depth:
        raise _too_deep(max_depth, key_path)

    result = base.copy()

    for key, value in override.items():
        path = (*key_path, str(key))
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge(result[key], value, max_depth, current_depth + 1, path)
        else:
            # #11834: the DoS guard (#3931) only fired on overlapping-key
            # recursion — a deeply nested override inserted under a new key
            # bypassed it entirely. Validate inserted dicts too.
            if isinstance(value, dict):
                _validate_depth(value, max_depth, current_depth + 1, path)
            result[key] = value

    return result


def _validate_depth(value: Dict[str, Any], max_depth: int, current_depth: int, key_path: Tuple[str, ...] = ()) -> None:
    """Raise ValueError when a nested dict exceeds max_depth (#3931 DoS guard)."""
    if current_depth > max_depth:
        raise _too_deep(max_depth, key_path)
    for key, child in value.items():
        if isinstance(child, dict):
            _validate_depth(child, max_depth, current_depth + 1, (*key_path, str(key)))


def _convert_env_value(env_value: str) -> Any:
    """Issue #665: Extracted from apply_env_overrides to reduce function length.

    Convert environment variable string values to appropriate Python types.

    Args:
        env_value: Raw string value from environment variable

    Returns:
        Converted value (bool, int, or original string)
    """
    if env_value.lower() in StringParsingConstants.BOOL_STRING_VALUES:
        return env_value.lower() == "true"
    elif env_value.isdigit():
        return int(env_value)
    return env_value


def apply_env_overrides(config: Dict[str, Any]) -> Dict[str, Any]:
    """Apply environment variable overrides using AUTOBOT_ prefix.

    Uses ENV_VAR_MAPPINGS module constant for configuration path mappings.
    """
    env_overrides = {}

    for env_var, config_path in ENV_VAR_MAPPINGS.items():
        env_value = os.getenv(env_var)  # ssot-config-exempt: dynamic config key mapped from ENV_VAR_MAPPINGS
        if env_value is not None:
            converted_value = _convert_env_value(env_value)
            set_nested_value(env_overrides, config_path, converted_value)
            # Name and target path only, never the value: a mapped var can carry a secret (#23427).
            logger.info("Applied environment override: %s -> %s", env_var, ".".join(config_path))

    if env_overrides:
        return deep_merge(config, env_overrides)

    return config


def set_nested_value(config: Dict[str, Any], path: List[str], value: Any) -> None:
    """Set a nested value in a dictionary using a path list"""
    current = config
    for key in path[:-1]:
        if key not in current:
            current[key] = {}
        current = current[key]
    current[path[-1]] = value


def merge_layers(base_config: Dict[str, Any], user_settings: Dict[str, Any]) -> Dict[str, Any]:
    """The effective configuration: *user_settings* over *base_config* (defaults and config.yaml), environment last."""
    return apply_env_overrides(deep_merge(base_config, user_settings))


def load_configuration(config_dir: Path, base_config_file: Path, settings_file: Path) -> Dict[str, Any]:
    """Load and merge all configuration sources (synchronous)

    IMPORTANT: Configuration precedence order:
    1. config.yaml (base configuration)
    2. settings.json (user settings override base config)
    3. Environment variables (override both)

    WARNING: settings.json completely overrides matching sections from config.yaml.
    For example, if config.yaml has 10 CORS origins and settings.json has 4,
    only the 4 from settings.json will be used.
    """
    try:
        # Load base configuration from YAML
        base_config = load_yaml_config(base_config_file)

        # Load user settings from JSON (if exists)
        user_settings = load_json_settings(settings_file)

        config = merge_layers(base_config, user_settings)

        logger.info("Unified configuration loaded successfully")
        return config

    except Exception as e:
        logger.error("Failed to load configuration: %s", e)
        raise
