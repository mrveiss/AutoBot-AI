# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""JSON Schema checks of a plugin's ``config_schema`` and configuration (#11522), moved out of ``loader``."""

from typing import TYPE_CHECKING, Any, Dict

from .base import PluginLoadError

if TYPE_CHECKING:
    import jsonschema  # noqa: F401  # forward-ref for string annotations only

# #17138: jsonschema is imported lazily, inside the two functions below, not
# at module level. This module is reached from api/secrets.py's import graph
# (middleware/__init__.py -> plugin_sdk/__init__.py -> loader.py), so a
# module-level `import jsonschema` landed on every caller of ANYTHING in
# `middleware`, whether or not it ever loads or validates a plugin.


def _validate_config_schema(plugin_name: str, config_schema: Dict[str, Any]) -> None:
    """Raise PluginLoadError if config_schema is not a valid JSON Schema Draft 2020-12.

    Issue #11522 — structural validation at load time.
    """
    import jsonschema  # noqa: F811

    try:
        jsonschema.Draft202012Validator.check_schema(config_schema)
    except jsonschema.SchemaError as exc:
        raise PluginLoadError(
            f"Plugin '{plugin_name}': config_schema is not valid JSON Schema " f"(Draft 2020-12): {exc.message}"
        ) from exc


def _validate_config_against_schema(
    plugin_name: str,
    config: Dict[str, Any],
    config_schema: Dict[str, Any],
) -> None:
    """Raise PluginLoadError if config does not conform to config_schema.

    Issue #11522 — field-level error detail on non-conforming config.
    """
    import jsonschema  # noqa: F811

    validator = jsonschema.Draft202012Validator(config_schema)
    errors = list(validator.iter_errors(config))
    if not errors:
        return

    # Value-free, field-level messages: name the field and the violated
    # constraint but never echo the submitted value (#11522 review m-4) —
    # these strings surface in HTTP 422 responses via validate_plugin_config.
    def _fmt(err: "jsonschema.ValidationError") -> str:
        path = ".".join(str(p) for p in err.path) or "<root>"
        if err.validator == "required":
            # 'required' messages name schema-declared fields, never submitted
            # values — keep them for actionable diagnostics.
            return f"  - {path}: {err.message}"
        return f"  - {path}: violates '{err.validator}' constraint"

    field_messages = [_fmt(err) for err in errors]
    raise PluginLoadError(
        f"Plugin '{plugin_name}': config does not conform to config_schema:\n" + "\n".join(field_messages)
    )


def validate_plugin_config(plugin_name: str, config: Dict[str, Any], config_schema: Dict[str, Any]) -> None:
    """Public seam: validate a plugin *config* against its *config_schema*.

    For use outside the SDK (e.g. the plugin-manager API config-update path).
    The schema itself is already structurally validated at plugin load time,
    so only config conformance is checked here.  Raises PluginLoadError with
    field-level, value-free messages.
    """
    if not config_schema:
        return
    _validate_config_against_schema(plugin_name, config, config_schema)
