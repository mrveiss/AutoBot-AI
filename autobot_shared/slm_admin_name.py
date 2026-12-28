# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM admin's username default and its resolution from an env mapping, with the standard library only (#22425).

``autobot-admin`` runs under the system interpreter, which has no pydantic, so it cannot import the settings class
in ``ssot_slm_admin``. It resolves the name here from the service's own secrets, and ``ssot_slm_admin`` takes its
field default from this module: one definition of the default and of the variable name.
"""

from __future__ import annotations

from collections.abc import Mapping

SLM_ADMIN_USERNAME_ENV = "SLM_ADMIN_USERNAME"
DEFAULT_SLM_ADMIN_USERNAME = "admin"


def resolve_slm_admin_username(env: Mapping[str, str]) -> str:
    """The SLM admin's username as the service would see it in *env*; the default when unset or blank."""
    return (env.get(SLM_ADMIN_USERNAME_ENV) or "").strip() or DEFAULT_SLM_ADMIN_USERNAME
