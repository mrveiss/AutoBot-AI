#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Configuration validation for unified config manager.

Issue #3398: enhanced validation — startup warnings, conflict detection,
             invalid-value fast-fail, and startup summary log.
"""

import logging  # stdlib: avoids deadlock — config is on the logging-manager init path (GH#7765 pattern)
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List

from config.config_removal import is_secret_setting
from config.loader import ENV_VAR_MAPPINGS
from config.model_drift import warn_on_selected_model_drift

logger = logging.getLogger(__name__)

# Minimum/maximum valid port range.
_PORT_MIN = 1
_PORT_MAX = 65535

# Closed value sets for config keys that only accept a fixed vocabulary.
# Issue #12750: these two checks were the one capability the orphaned
# models/settings.py held that the canonical surface did not -- its
# OrchestratorSettings.validate_transport and BackendSettings.validate_log_level
# rejected out-of-vocabulary values, while the live config tree accepted
# anything.  Consolidated here, on the surface that already validates ports and
# is reached at startup from initialization.lifespan, and re-expressed in the
# canonical UPPERCASE log-level convention that logging_manager uses rather than
# the orphan's lowercase one.
_VALID_TASK_TRANSPORTS = ("local", "redis")
_VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

# Config keys that must resolve to a non-None value before serving requests.
# Each entry is a dot-notation path checked via get_nested().
# GH#9232: backend.server_host removed — defaults to 0.0.0.0 in config/defaults.py
_REQUIRED_CONFIG_KEYS: List[str] = []

# Config keys required only when a feature flag is enabled.
# Each tuple is (required_key, guard_path, guard_enabled_value).
# When the guard key is absent the default is to treat the feature as enabled
# (backward-compatible behaviour for configs that predate the flag).
_CONDITIONAL_REQUIRED_CONFIG_KEYS: List[tuple] = [
    ("memory.redis.host", ["memory", "redis", "enabled"], True),
]


@dataclass
class ConfigValidationResult:
    """Structured result of startup configuration validation.

    ``valid`` is False when at least one error is present.  Warnings do not
    cause ``valid`` to be False but are logged at WARNING level.
    """

    valid: bool = True
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    overrides: Dict[str, Any] = field(default_factory=dict)

    def add_error(self, message: str) -> None:
        """Record a fatal validation error and mark result as invalid."""
        self.errors.append(message)
        self.valid = False

    def add_warning(self, message: str) -> None:
        """Record a non-fatal validation warning."""
        self.warnings.append(message)

    def add_override(self, env_var: str, key: str, values: Dict[str, Any]) -> None:
        """Record that an env var overrides the file-based value of *key*; *values* is empty for a credential."""
        self.overrides[env_var] = {"key": key, **values}


def _get_nested_value(config: Dict[str, Any], path: List[str]) -> Any:
    """Walk ``config`` following ``path`` list; return ``None`` if missing."""
    current: Any = config
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _shown(value: Any, path: List[str]) -> str:
    """*value* as a message may carry it: never a credential's (#23716)."""
    return "a value not shown" if is_secret_setting(tuple(path), value) else repr(value)


def _validate_port(value: Any, label: str, result: ConfigValidationResult) -> None:
    """Fail fast when *value* is not a valid TCP port number."""
    try:
        port = int(value)
    except (TypeError, ValueError):
        shown = _shown(value, label.split("."))
        result.add_error(f"Config key '{label}' is not a valid integer (got {shown})")
        return
    if not (_PORT_MIN <= port <= _PORT_MAX):
        result.add_error(f"Config key '{label}' has invalid port value {port} " f"(must be {_PORT_MIN}–{_PORT_MAX})")


# Keys whose values must be valid TCP ports.
_PORT_CONFIG_PATHS: List[tuple] = [
    (["backend", "server_port"], "backend.server_port"),
    (["memory", "redis", "port"], "memory.redis.port"),
]

# Keys whose values must come from a closed vocabulary. Issue #12750.
# task_transport.type is the key worker_node.WorkerNode reads to decide whether
# tasks are dispatched over Redis; an unrecognised value silently degraded to
# local dispatch. logging.log_level is the key config/defaults.py publishes.
_ENUM_CONFIG_PATHS: List[tuple] = [
    (["task_transport", "type"], "task_transport.type", _VALID_TASK_TRANSPORTS),
    (["logging", "log_level"], "logging.log_level", _VALID_LOG_LEVELS),
]


def _validate_required_keys(raw_config: Dict[str, Any], result: ConfigValidationResult) -> None:
    """Check _REQUIRED_CONFIG_KEYS and the feature-gated conditional ones."""
    for dotted_key in _REQUIRED_CONFIG_KEYS:
        if _get_nested_value(raw_config, dotted_key.split(".")) is None:
            result.add_error(f"Required config key '{dotted_key}' is missing")

    for required_key, guard_path, guard_enabled_value in _CONDITIONAL_REQUIRED_CONFIG_KEYS:
        guard_value = _get_nested_value(raw_config, guard_path)
        # Default to enabled when the guard key is absent (backward compat).
        feature_enabled = guard_value if guard_value is not None else guard_enabled_value
        if feature_enabled != guard_enabled_value:
            continue
        if _get_nested_value(raw_config, required_key.split(".")) is None:
            result.add_error(
                f"Required config key '{required_key}' is missing "
                f"(required when {'.'.join(str(p) for p in guard_path)} "
                f"is {guard_enabled_value!r})"
            )


def _validate_choice(value: Any, label: str, allowed: tuple, result: ConfigValidationResult) -> None:
    """Fail fast when *value* is outside the closed set *allowed*.

    String comparison is case-insensitive, so a config written as "Redis" or
    "info" is accepted and reported against the canonical spelling -- the
    orphaned validators normalised case before comparing for the same reason.
    """
    candidate = value.casefold() if isinstance(value, str) else value
    if candidate not in {choice.casefold() for choice in allowed}:
        shown = _shown(value, label.split("."))
        result.add_error(f"Config key '{label}' has invalid value {shown} (must be one of: {list(allowed)})")


def _validate_enums(raw_config: Dict[str, Any], result: ConfigValidationResult) -> None:
    """Check every closed-vocabulary config key in _ENUM_CONFIG_PATHS."""
    for path, label, allowed in _ENUM_CONFIG_PATHS:
        value = _get_nested_value(raw_config, path)
        if value is not None:
            _validate_choice(value, label, allowed, result)


def _require_root_key(result: ConfigValidationResult) -> None:
    """A deployment without a usable secrets root key fails here, at startup, not on first credential read (#17981).

    ``load_root_key`` is the one reader; its error names the setting and which check failed, never the value.
    Imported here, not at module level: this module is on the logging-manager init path (GH#7765).
    """
    from autobot_shared.secrets_envelope import load_root_key

    try:
        load_root_key()
    except RuntimeError as exc:
        result.add_error(str(exc))


def _env_typed(raw: str) -> Any:
    """The raw env string as a comparable Python type."""
    if raw.lower() in ("true", "false"):
        return raw.lower() == "true"
    return int(raw) if raw.isdigit() else raw


def _report_env_overrides(raw_config: Dict[str, Any], result: ConfigValidationResult) -> None:
    """Warn for each set env var that differs from the file; a credential is named, its values never (#23716)."""
    for env_var, config_path in ENV_VAR_MAPPINGS.items():
        env_value_raw = os.getenv(env_var)  # ssot-config-exempt: dynamic config key mapped from ENV_VAR_MAPPINGS
        if env_value_raw is None:
            continue  # env var not set — no override
        file_value = _get_nested_value(raw_config, config_path)
        env_value = _env_typed(env_value_raw)
        if file_value is None or file_value == env_value:
            continue
        key_label = ".".join(config_path)
        warning = f"Config override: env var {env_var} overrides file value for '{key_label}'"
        if is_secret_setting(tuple(config_path), file_value, env_value):
            result.add_warning(warning)
            result.add_override(env_var, key_label, {})
        else:
            result.add_warning(f"{warning} (file={file_value!r}, env={env_value!r})")
            result.add_override(env_var, key_label, {"file_value": file_value, "env_value": env_value})


def validate_startup_config(raw_config: Dict[str, Any]) -> ConfigValidationResult:
    """Validate *raw_config* at startup and return a structured result.

    Checks performed (Issue #3398):
    1. Required keys are present and non-empty.
    2. Port values are in the valid TCP range (1–65535).
    2b. Closed-vocabulary keys hold a recognised value (Issue #12750).
    3. Each env var in ``ENV_VAR_MAPPINGS`` that is set is compared against the
       file-based value; a WARNING is emitted for every override so operators
       can see at a glance which values were changed by the environment.

    The function never raises; callers decide how to act on the result.
    """
    result = ConfigValidationResult()

    # --- 1. Required keys, unconditional and feature-gated ---
    _validate_required_keys(raw_config, result)

    # --- 2. Port range validation ---
    for path, label in _PORT_CONFIG_PATHS:
        value = _get_nested_value(raw_config, path)
        if value is not None:
            _validate_port(value, label, result)

    # --- 2b. Closed-vocabulary validation (Issue #12750) ---
    _validate_enums(raw_config, result)

    # --- 3. Env-var override conflict detection ---
    _report_env_overrides(raw_config, result)

    return result


def _summary_value(raw_config: Dict[str, Any], path: List[str]) -> Any:
    """The configured value for the summary line, or a marker where it is a credential."""
    value = _get_nested_value(raw_config, path)
    return "(not shown)" if is_secret_setting(tuple(path), value) else value


def log_startup_config_summary(raw_config: Dict[str, Any]) -> None:
    """Emit a concise startup log of active configuration values.

    Logs at INFO level so operators have a single, scannable record of what
    the backend is actually using (Issue #3398).
    """
    ollama = ["backend", "llm", "local", "providers", "ollama"]
    paths = (
        ["backend", "server_host"],
        ["backend", "server_port"],
        ["memory", "redis", "host"],
        ["memory", "redis", "port"],
        [*ollama, "host"],
        [*ollama, "selected_model"],
        ["logging", "log_level"],
    )
    logger.info(
        "Config summary — backend=%s:%s  redis=%s:%s  ollama=%s  model=%s  log_level=%s",
        *(_summary_value(raw_config, path) for path in paths),
    )


class ValidationMixin:
    """Mixin providing configuration validation"""

    def get_security_config(self) -> Dict[str, Any]:
        """Get security configuration"""
        return self.get_nested(
            "security",
            {"session": {"timeout_minutes": 30}, "encryption": {"enabled": False}},
        )

    def validate_config(self) -> Dict[str, Any]:
        """Validate configuration and return status"""
        status = {
            "config_loaded": True,
            "llm_config": self.get_llm_config(),
            "redis_config": self.get_redis_config(),
            "issues": [],
        }

        # Validate LLM configuration
        llm_config = status["llm_config"]
        if not llm_config.get("ollama", {}).get("selected_model"):
            status["issues"].append("No selected_model specified in LLM config")

        # Validate Redis configuration
        redis_config = status["redis_config"]
        if redis_config.get("enabled", True) and not redis_config.get("host"):
            status["issues"].append("Redis enabled but no host specified")

        return status

    def validate_startup(self) -> ConfigValidationResult:
        """Run full startup validation and log the results.

        Returns the structured result so callers can decide whether to abort.
        Issue #3398.
        """
        raw = self._config if hasattr(self, "_config") else {}
        result = validate_startup_config(raw)
        _require_root_key(result)

        # Log override warnings so operators see them at startup.
        for warning in result.warnings:
            logger.warning("Config warning: %s", warning)

        # #15502: report (never rewrite) a config.yaml model that disagrees with the tier map.
        warn_on_selected_model_drift(raw)

        if result.errors:
            for error in result.errors:
                logger.error("Config error: %s", error)
        else:
            log_startup_config_summary(raw)

        return result
