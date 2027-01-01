# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Compose names no speech worker by default and never overrides the one a user names (#19866).

The host is set in ``docker/.env.docker`` as its own default. A line in a service's ``environment:`` would replace the
value from that file with a blank one whenever the file is not also passed with ``--env-file``.
"""

from __future__ import annotations

import yaml
from repo_tests._paths import repo_root

_VARIABLE = "AUTOBOT_TTS_WORKER_HOST"


def test_the_docker_env_file_defaults_the_host_to_blank() -> None:
    env = (repo_root() / "docker" / ".env.docker").read_text(encoding="utf-8")
    assert f"\n{_VARIABLE}=${{{_VARIABLE}:-}}\n" in env


def test_every_backend_service_reads_it_from_that_file_only() -> None:
    services = yaml.safe_load((repo_root() / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    backends = [service for service in services.values() if service.get("image") == "autobot/backend:latest"]
    assert backends
    for service in backends:
        assert "docker/.env.docker" in service["env_file"]
        assert not any(str(entry).startswith(_VARIABLE) for entry in service.get("environment") or [])
