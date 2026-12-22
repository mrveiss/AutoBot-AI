# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""OpenTelemetry environment variable registrations.

Moved out of ``env_registry.py`` (#18056) so that module stays under its size ceiling after the code-sync registry
sibling was wired in.
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

# --- otel -------------------------------------------------------------------

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_OTEL_ENABLED",
        type=bool,
        default=False,
        description="Enable OpenTelemetry tracing when truthy.",
        component="otel",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_OTEL_ENDPOINT",
        type=str,
        default=None,
        description="OTLP collector endpoint URL; falls back to AUTOBOT_JAEGER_ENDPOINT when unset.",
        component="otel",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_OTEL_PROTOCOL",
        type=str,
        default="grpc",
        description="OTLP export protocol: 'grpc' or 'http/protobuf'.",
        component="otel",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_OTEL_SAMPLE_RATE",
        type=float,
        default=0.1,
        description="Fraction of traces to sample (0.0–1.0).",
        component="otel",
        range=(0.0, 1.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_OTEL_SERVICE_VERSION",
        type=str,
        default="",
        description="Service version tag attached to all OTel spans; unset omits `service.version` (#17821).",
        component="otel",
    )
)
