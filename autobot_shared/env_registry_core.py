# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Lowest layer of the env-var registry: the spec type, the store and the registrar (#17586).

``env_registry.py`` imports every ``env_registry_<component>.py`` registration module, and each of
those registers through this module instead of through ``env_registry`` -- so the registration
modules sit below the module that imports them and the import graph has no cycle."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class EnvVarSpec:
    """Specification for a single AUTOBOT_* environment variable.

    ``env()`` enforces ``type``, ``range`` and ``choices``: a value that breaks one is refused with a warning and the
    default applies. A name the settings classes read instead is checked there, a port by ``PortNumberSettings``.
    The other fields describe and enforce nothing (#15576).
    """

    name: str  # e.g. "AUTOBOT_REDIS_HOST"
    type: type  # int, float, str, bool
    default: Any  # default value when not set
    description: str  # human-readable description
    component: str  # "redis", "auth", "otel", etc.
    range: tuple | None = None  # (min, max) for numeric vars
    deprecated_since: str | None = None
    replaces: list = field(default_factory=list)
    choices: tuple[str, ...] | None = None  # the only valid values, when the set is closed


REGISTRY: dict[str, EnvVarSpec] = {}


def register_env_var(spec: EnvVarSpec) -> None:
    """Add a spec to the global registry."""
    REGISTRY[spec.name] = spec
