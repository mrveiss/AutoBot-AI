# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Env vars for the kept results of the code analyses (utils/last_analysis_results.py, #20491).

A sibling of ``env_registry_analytics.py``, which is at the file-size ceiling.
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LAST_ANALYSIS_RESULT_TTL_SECONDS",
        type=int,
        default=7_776_000,
        component="analytics",
        range=(3600, 31_536_000),
        description="Seconds the last finished result of each code analysis is kept; each run renews it (#20491).",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LAST_ANALYSIS_RESULT_MAX_BYTES",
        type=int,
        default=33_554_432,
        component="analytics",
        range=(1024, 268_435_456),
        description="An analysis result above this size (as JSON) is not kept; the reader is told (#20491).",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_LAST_ANALYSIS_RESULT_WRITE_TIMEOUT_SECONDS",
        type=float,
        default=5.0,
        component="analytics",
        range=(0.1, 60.0),
        description="Longest one write of a kept analysis result may take before it is given up (#20491).",
    )
)
