# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``AUTOBOT_AI_STACK_ENABLED`` is on by default, and off where docker-compose.yml ships no AI Stack (#19826).

The two values differ on purpose. A change to either one fails here, so they cannot drift apart unnoticed.
"""

from __future__ import annotations

import yaml
from repo_tests._paths import repo_root

from autobot_shared.ssot_config import MiscConfig

_VARIABLE = "AUTOBOT_AI_STACK_ENABLED"


def compose_values(text: str) -> dict[str, str]:
    """``{service: value}`` for every compose service that sets the variable."""
    services = yaml.safe_load(text)["services"]
    found = {}
    for name, service in services.items():
        environment = service.get("environment") or []
        entries = environment if isinstance(environment, list) else [f"{k}={v}" for k, v in environment.items()]
        found.update({name: entry.split("=", 1)[1] for entry in entries if entry.startswith(f"{_VARIABLE}=")})
    return found


def test_the_default_is_on() -> None:
    field = next(f for f in MiscConfig.model_fields.values() if f.alias == _VARIABLE)
    assert field.default is True


def test_every_compose_service_that_sets_it_defaults_to_off() -> None:
    values = compose_values((repo_root() / "docker-compose.yml").read_text(encoding="utf-8"))
    assert len(values) == 3, f"expected the three backend services, found {sorted(values)}"
    assert set(values.values()) == {f"${{{_VARIABLE}:-false}}"}, values


def test_a_changed_compose_value_is_seen() -> None:
    text = f"services:\n  backend:\n    environment:\n      - {_VARIABLE}=true\n"
    assert compose_values(text) == {"backend": "true"}
