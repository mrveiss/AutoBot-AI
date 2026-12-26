# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""AUTOBOT_* registrations for the deployment mode and environment (#19187).

The defaults live in ``deployment_profile`` (#19315). ``choices`` is the one definition of the valid
deployment modes: ``DeploymentMode``, the README and the generated table are held to it.
"""

from __future__ import annotations

from autobot_shared import deployment_profile as _profile
from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DEPLOYMENT_MODE",
        type=str,
        default=_profile.DEPLOYMENT_MODE_DEFAULT,
        description="Topology. Unset: auto-detect -- docker_local in a container, else local (#19316).",
        component="system",
        choices=("local", "distributed", "docker_local", "kubernetes"),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ENV",
        type=str,
        default=_profile.ENVIRONMENT_DEFAULT,
        description="Legacy spelling of AUTOBOT_ENVIRONMENT, read only when that is unset (#19315).",
        component="system",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_ENVIRONMENT",
        type=str,
        default=_profile.ENVIRONMENT_DEFAULT,
        description="Deployment environment (production/development/test); profiles in deployment_profile.py.",
        component="system",
    )
)
